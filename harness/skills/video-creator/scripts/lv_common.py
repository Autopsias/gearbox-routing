"""Shared constants and small helpers of the video-creator engine."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent  # the skill folder: scripts/ and design/ sit side by side
CACHE = Path(os.environ.get("VIDEO_CREATOR_CACHE", Path.home() / ".cache/video-creator"))
ENGINE_VERSION = "1.2.3"  # was read from the plugin manifest this engine was split from; the skill has none


def _project_format(argv):
    """"format" of the project the command line names (lv.py CMD DIR): read here because W, H are fixed at import."""
    fmt = None
    if len(argv) > 2 and not argv[2].startswith("-") and (Path(argv[2]) / "script.json").is_file():
        fmt = json.loads((Path(argv[2]) / "script.json").read_text()).get("format")
    fmt = fmt or os.environ.get("LV_FORMAT") or "landscape"
    if fmt not in ("landscape", "portrait"):
        raise SystemExit(f'script.json "format" is {fmt!r}: use "landscape" or "portrait"')
    os.environ["LV_FORMAT"] = fmt  # worker processes inherit it: their argv names no project
    return fmt


def pronounce(S):
    """Respellings the voice reads for names: design/pronounce-en.json (English voices only) under the project's own "pronounce"."""
    shared = json.loads((HERE / "design" / "pronounce-en.json").read_text()) if S.get("lang", "en").startswith("en") else {}
    return {**shared, **S.get("pronounce", {})}


# "format": "portrait" in script.json renders 1080x1920 for phones
W, H = (1080, 1920) if _project_format(sys.argv) == "portrait" else (1920, 1080)
SR = 24000  # every voice is resampled to this
GH = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
# default voice per language. pt-PT uses Microsoft's neural voice via edge-tts (needs internet and
# speech.platform.bing.com allowed). If edge-tts fails there is NO fallback voice: the track stays "pending".
VOICES = {
    "en": "kokoro:af_heart",
    "en-gb": "kokoro:bf_emma",
    "pt-PT": "edge:pt-PT-RaquelNeural",
    "pt-PT-accent": "piper:pt_PT-tugao-medium",
    "pt-BR": "kokoro:pf_dora",
    "es": "piper:es_ES-davefx-medium",
    "es-419": "kokoro:ef_dora",
    "es-ES": "piper:es_ES-davefx-medium",
    "fr": "kokoro:ff_siwis",
    "it": "kokoro:if_sara",
}
KOKORO_LANG = {"a": "en-us", "b": "en-gb", "p": "pt-br", "e": "es", "f": "fr-fr", "i": "it", "h": "hi", "j": "ja", "z": "cmn"}


class EdgeFailed(Exception):
    pass


def sh(cmd, **kw):
    return subprocess.run(cmd, check=True, text=True, capture_output=True, **kw)


def load(d):
    return json.loads((Path(d) / "script.json").read_text())


def read_json(p):
    """A JSON file of the project, or a stop that names the file."""
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError) as e:
        raise SystemExit(f"{p} cannot be read: {e}") from e


def put(folder, name, text):
    """Writes one text file of a project. A scene id or a language code from film.json never leads outside the folder."""
    folder = Path(folder).resolve()
    p = (folder / name).resolve()
    if not p.is_relative_to(folder):
        raise SystemExit(f"{name!r} leads outside {folder}")
    p.write_text(text)  # single-writer: one run owns its project folder


def ebur(f):
    """(integrated LUFS, true peak dBTP) the way qa measures them."""
    e = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(f), "-af", "ebur128=peak=true", "-f", "null", "-"], capture_output=True, text=True, check=True).stderr
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", e)[-1]), float(re.findall(r"Peak:\s+(-?[\d.]+) dBFS", e)[-1])


LANG_NAMES = {
    "en": "English",
    "pt-PT": "Português (Portugal)",
    "pt-BR": "Português (Brasil)",
    "es": "Español",
    "es-ES": "Español (España)",
    "fr": "Français",
    "it": "Italiano",
}


def probe(f):
    j = json.loads(sh(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", f]).stdout)
    return j
