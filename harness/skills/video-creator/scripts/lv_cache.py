"""One cache contract for every engine step: a per-lesson record of what a step made for each scene and from which inputs.

A run reuses a scene only when the key matches (every declared input, the cache version, the kind's
engine version from engine-version.json and the tool versions) and every
output file still has the recorded size and sha256. Anything unreadable, missing or different means: make the scene again.
Standard library only, so it loads without the engine's venv.
"""

import fcntl
import hashlib
import json
import os
import random
import subprocess
from importlib import metadata
from pathlib import Path

CACHE_VERSION = 1
HERE = Path(__file__).resolve().parent
# Declared inputs per kind. scene_key raises when a call gives a different set: a missing input is never hashed as empty.
KINDS = {
    "narrate": ["id", "narration", "pronounce", "voice", "model", "speed", "gap", "lead_in"],
    "dub": ["narration", "voice", "model", "base", "samples", "gap0", "lead", "max_speed", "pron", "caption_replace"],
    "qa-voice": ["audio_sha256", "model", "lang", "expected", "scoring"],
    # player: one chapter's picture and voice files; package: one reader file (picture.mp4 or voice-<lang>.m4a)
    "chapter": ["chapter", "scenes", "encode", "langs", "slice"],
    "package": ["file", "source", "encode", "lang"],
}
# the per-scene picture piece (lv_render_seg): one kind for the soft-caption pass, one for the burned-caption pass
_RENDER = ["section", "timing", "frames", "position", "burn", "captions", "size", "encoder", "ds", "outside", "assets", "platform"]
KINDS["render-soft"] = KINDS["render-burned"] = _RENDER
# venv packages whose version changes what a kind makes
PACKAGES = {
    "narrate": ["kokoro-onnx", "sherpa-onnx", "onnxruntime", "soundfile", "numpy", "soxr", "edge-tts"],
    "dub": ["kokoro-onnx", "sherpa-onnx", "onnxruntime", "soundfile", "numpy", "soxr", "edge-tts"],
    "qa-voice": ["sherpa-onnx", "onnxruntime", "soundfile", "numpy"],
    "render-soft": ["playwright"],
    "render-burned": ["playwright"],
    "chapter": [],
    "package": [],
}


class StaleEngine(Exception):
    """The engine or toolchain changed while the run was going (a deploy): the run stops, no record names mixed output."""


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _tool_version(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True).stdout.splitlines()[0]
    except (OSError, IndexError, subprocess.SubprocessError):
        return None


def toolchain(kind):
    """Version strings of the tools a kind uses; None for a tool that cannot be read."""
    pw = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / "Library/Caches/ms-playwright")
    v = {"ffmpeg": _tool_version(["ffmpeg", "-version"]), "chromium": sorted(p.name for p in pw.glob("chromium-*")) if pw.is_dir() else []}
    for pkg in PACKAGES[kind]:
        try:
            v[pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            v[pkg] = None
    return v


def engine_version(kind):
    """The render-engine version of a kind, from engine-version.json. Raise it on purpose, and only when a kind's output changes:
    the key never hashes engine code, so a change to lint, tests or docs keeps every scene cached. Read per call, so a deploy that
    raises it while a run goes still stops that run (StaleEngine)."""
    return json.loads((HERE / "engine-version.json").read_text())[kind]


def fingerprint(kind):
    """The kind's engine version plus the tool versions of the kind. Unreadable input: a value no key can match twice."""
    try:
        eng = engine_version(kind)
    except (OSError, ValueError, KeyError):
        eng = "unreadable-" + str(random.random())
    return hashlib.sha256(json.dumps({"engine": eng, "tools": toolchain(kind)}, sort_keys=True).encode()).hexdigest()


def scene_key(kind, inputs, fp=None):
    declared = KINDS[kind]
    if sorted(inputs) != sorted(declared):
        raise ValueError(f"{kind}: inputs {sorted(inputs)} are not the declared {sorted(declared)}")
    body = {"v": CACHE_VERSION, "kind": kind, "fp": fp or fingerprint(kind), "inputs": inputs}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def write_reused(d, scenes, name="reused"):
    """The scenes a run kept (narrate: "reused"; a render kind: "reused-<kind>"), for the stale check of qa (rule 5)."""
    atomic_write(Path(d) / ".lvcache" / f"{name}.json", json.dumps({"scenes": list(scenes)}))


def read_reused(d, name="reused"):
    try:
        return list(json.loads((Path(d) / ".lvcache" / f"{name}.json").read_text())["scenes"])
    except (OSError, ValueError, KeyError, TypeError):
        return []  # no list or an unreadable one: the check is skipped and qa says so


class Run:
    """One engine command on one lesson. Holds the lesson lock for the whole command (an OS lock: a killed run frees it)."""

    def __init__(self, d, kind, scene_ids=(), full=False):
        self.d, self.kind, self.full, self.scene_ids = Path(d), kind, full, list(scene_ids)
        self.dir = self.d / ".lvcache"
        self.stale = False
        self.reused = self.made = 0

    def __enter__(self):
        self.dir.mkdir(exist_ok=True)
        self._lock = open(self.dir / "lock", "a+")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another run holds this lesson's cache; waiting for it to finish", flush=True)
            fcntl.flock(self._lock, fcntl.LOCK_EX)
        self.fp0 = fingerprint(self.kind)
        self.man = self._load()
        return self

    def __exit__(self, *exc):
        self._lock.close()

    def _load(self):
        p = self.dir / "manifest.json"
        if not p.exists():
            return {"cache_version": CACHE_VERSION, "kinds": {}}
        try:
            m = json.loads(p.read_text())
            if m["cache_version"] != CACHE_VERSION or not isinstance(m["kinds"], dict):
                raise ValueError("other cache version")
            return m
        except (OSError, ValueError, KeyError, TypeError):
            print("the cache record of this lesson is unreadable: every scene is made again", flush=True)
            return {"cache_version": CACHE_VERSION, "kinds": {}}

    def check_fresh(self):
        """Stop the run when the engine or toolchain changed since it began (a gearbox deploy)."""
        if self.stale or fingerprint(self.kind) != self.fp0:
            self.stale = True
            write_reused(self.d, self.scene_ids, "reused-" + self.kind if self.kind.startswith("render") else "reused")  # qa then checks every scene, never the list of an earlier run
            raise StaleEngine("the engine changed while this ran (a deploy): nothing more was recorded; run this step again")

    def key(self, inputs):
        return scene_key(self.kind, inputs, self.fp0)

    def lookup(self, scene, inputs):
        """The stored data of a scene when key and every output file match, else None."""
        if self.full:
            return None
        rec = self.man["kinds"].get(self.kind, {}).get(scene)
        try:
            if not rec or rec["key"] != self.key(inputs):
                return None
            for rel, info in rec["files"].items():
                p = self.d / rel
                if not p.is_file() or p.stat().st_size != info["size"] or sha256_file(p) != info["sha256"]:
                    return None
            return rec["data"]
        except (KeyError, TypeError, OSError):
            return None

    def store(self, scene, inputs, files=(), data=None):
        """Record a scene whose output files are complete on disk."""
        self.check_fresh()
        rec = {"key": self.key(inputs), "files": {}, "data": data or {}}
        for rel in files:
            p = self.d / rel
            rec["files"][str(rel)] = {"size": p.stat().st_size, "sha256": sha256_file(p)}
        self.man["kinds"].setdefault(self.kind, {})[scene] = rec
        atomic_write(self.dir / "manifest.json", json.dumps(self.man, indent=1))
