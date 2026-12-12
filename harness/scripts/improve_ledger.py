#!/usr/bin/env python3
"""Add one gap sighting to the /improve evidence ledger in the shape the spec gives.

The ledger (references/improve/evidence-ledger.md) holds two LISTS, `gaps` and
`rejections`. A hand-written write that treats `gaps` as an object keyed by name is
dropped by json.dumps with no error, and a sighting with `date` instead of `seen`
escapes the 90-day expiry (both seen, session 5e08ab4a).

CLI: improve_ledger.py add-sighting --key K --session S --quote Q [--ledger PATH] [--seen YYYY-MM-DD]
Prints the gap's distinct session count after the write (what gate 2 counts).
"""

import argparse
import contextlib
import datetime
import fcntl
import json
import os
import sys
import tempfile
from pathlib import Path
from collections.abc import Generator
from typing import Any

LEDGER = Path.home() / ".claude" / "improve-ledger.json"


@contextlib.contextmanager
def _exclusive(path: Path) -> Generator[None, None, None]:
    """Hold an exclusive flock on <ledger>.lock: other sessions write the same ledger."""
    with open(path.with_name(path.name + ".lock"), "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _load(path: Path) -> dict[str, list[Any]]:
    if not path.exists():
        return {"gaps": [], "rejections": []}
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise SystemExit(f"refused: cannot read {path}: {exc}") from exc
    if not isinstance(data, dict) or not all(isinstance(data.get(k), list) for k in ("gaps", "rejections")):
        raise SystemExit(f"refused: {path} is not {{'gaps': [...], 'rejections': [...]}}")
    return data


def _find(gaps: list[Any], key: str) -> dict[str, Any] | None:
    for g in gaps:
        if isinstance(g, dict) and g.get("key") == key:
            return g
    return None


def add_sighting(path: Path, key: str, session: str, quote: str, seen: str) -> int:
    with _exclusive(path):
        data = _load(path)
        found = _find(data["gaps"], key)
        gap: dict[str, Any] = found if found is not None else {"key": key, "sightings": [], "retired": None}
        if found is None:
            data["gaps"].append(gap)
        if not isinstance(gap.get("sightings"), list):
            gap["sightings"] = []
        sightings = gap["sightings"]
        if not any(s.get("session") == session and s.get("quote") == quote for s in sightings):
            sightings.append({"session": session, "quote": quote, "seen": seen})
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".improve-ledger.")
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
        back = _find(_load(path)["gaps"], key)
    back_s: list[dict[str, Any]] = back.get("sightings", []) if back else []
    if not any(s.get("session") == session and s.get("seen") == seen for s in back_s):
        raise SystemExit(f"write did not persist the sighting for {key}")
    return len({s.get("session") for s in back_s})


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add-sighting")
    a.add_argument("--key", required=True)
    a.add_argument("--session", required=True)
    a.add_argument("--quote", required=True)
    a.add_argument("--ledger", type=Path, default=LEDGER)
    a.add_argument("--seen", default=datetime.date.today().isoformat())
    args = p.parse_args(argv)
    n = add_sighting(args.ledger, args.key, args.session, args.quote, args.seen)
    print(f"{args.key}: {n} distinct session(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
