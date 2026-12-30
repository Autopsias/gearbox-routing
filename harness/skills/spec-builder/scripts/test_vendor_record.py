"""Verify the vendor pins of skills/spec-builder against the vendored files (grill-with-ui and dagre)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
PIN_FILE = SKILL_DIR / "vendor-pin.json"
REQUIRED_KEYS = {"name", "repo", "path", "pin", "tree", "reviewed", "license", "why", "files"}


def _hash_object(path: Path) -> str:
    r = subprocess.run(["git", "hash-object", str(path)], capture_output=True, text=True, check=True)
    return r.stdout.strip()


def verify_vendor_pin(pin_path: Path, vendor_dir: Path) -> list[str]:
    """Return a list of errors if vendor-pin.json or its files do not match."""
    data = json.loads(pin_path.read_text())
    errs: list[str] = []
    missing = sorted(REQUIRED_KEYS - set(data.keys()))
    if missing:
        errs.append(f"missing keys in {pin_path.name}: {missing}")
    files = data.get("files") or {}
    if not isinstance(files, dict) or not files:
        return errs + ["files map is empty or missing"]
    actual = sorted(p.name for p in vendor_dir.iterdir() if p.is_file()) if vendor_dir.is_dir() else []
    if actual != sorted(files.keys()):
        errs.append(f"vendored file set {actual} != pinned {sorted(files.keys())}")
    for fname, want_sha in files.items():
        fpath = vendor_dir / fname
        if not fpath.is_file():
            errs.append(f"missing vendored file: {fname}")
            continue
        got_sha = _hash_object(fpath)
        if got_sha != want_sha:
            errs.append(f"{fname}: sha {got_sha} != pinned {want_sha}")
    return errs


def test_vendor_pin_matches_files():
    vendor_dir = SKILL_DIR / "vendor" / "grill-with-ui"
    assert PIN_FILE.is_file(), f"missing {PIN_FILE}"
    errs = verify_vendor_pin(PIN_FILE, vendor_dir)
    assert errs == [], errs


def test_dagre_pin_matches_files():
    errs = verify_vendor_pin(SKILL_DIR / "vendor-pin-dagre.json", SKILL_DIR / "vendor" / "dagre")
    assert errs == [], errs


def test_vendor_pin_fails_on_changed_byte(tmp_path):
    """Planted fault: mutating one byte in a vendored file must fail verification."""
    copy_dir = tmp_path / "grill-with-ui"
    shutil.copytree(SKILL_DIR / "vendor" / "grill-with-ui", copy_dir)
    target = copy_dir / "page.html"
    raw = bytearray(target.read_bytes())
    raw[-1] = (raw[-1] + 1) % 256
    target.write_bytes(bytes(raw))
    errs = verify_vendor_pin(PIN_FILE, copy_dir)
    assert any("page.html" in e and "!=" in e for e in errs), errs
