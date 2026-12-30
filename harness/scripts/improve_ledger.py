#!/usr/bin/env python3
"""Add one gap sighting to the /improve evidence ledger in the shape the spec gives.

The ledger (references/improve/evidence-ledger.md) holds two LISTS, `gaps` and
`rejections`. A hand-written write that treats `gaps` as an object keyed by name is
dropped by json.dumps with no error, and a sighting with `date` instead of `seen`
escapes the 90-day expiry (both seen, session 5e08ab4a).

CLI: improve_ledger.py add-sighting --key K --session S --quote Q [--ledger PATH] [--seen YYYY-MM-DD]
Counts distinct sessions in the 90-day window ending on --seen, without removing older evidence.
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
VALID_LAYERS = ("shape", "check", "text")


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


def _valid_date(value: object) -> datetime.date | None:
    if not isinstance(value, str):
        return None
    try:
        day = datetime.date.fromisoformat(value)
    except ValueError:
        return None
    return day if day.isoformat() == value else None


def _normalize_dates(gaps: list[Any]) -> None:
    for gap in gaps:
        if not isinstance(gap, dict):
            continue
        ret = gap.get("retired")
        if isinstance(ret, dict) and _valid_date(ret.get("date")):
            gap["retired"] = ret["date"]
        if not isinstance(gap.get("sightings"), list):
            continue
        for row in gap["sightings"]:
            if isinstance(row, dict) and "seen" not in row and _valid_date(row.get("date")):
                row["seen"] = row.pop("date")


def _find(gaps: list[Any], key: str) -> dict[str, Any] | None:
    for g in gaps:
        if isinstance(g, dict) and g.get("key") == key:
            return g
    return None


def add_sighting(path: Path, key: str, session: str, quote: str, seen: str) -> int:
    today = _valid_date(seen)
    if today is None:
        raise SystemExit("refused: --seen must be YYYY-MM-DD")
    with _exclusive(path):
        data = _load(path)
        _normalize_dates(data["gaps"])
        found = _find(data["gaps"], key)
        gap: dict[str, Any] = found if found is not None else {"key": key, "sightings": [], "retired": None}
        if found is None:
            data["gaps"].append(gap)
        if not isinstance(gap.setdefault("sightings", []), list):
            raise SystemExit(f"refused: invalid sightings for {key}")
        sightings = gap["sightings"]
        # A second quote from the same session must not restart the 90-day window.
        record = next((s for s in sightings if isinstance(s, dict) and s.get("session") == session
                       and s.get("quote") and _valid_date(s.get("seen"))), None)
        if record is None:
            record = {"session": session, "quote": quote, "seen": seen}
            sightings.append(record)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".improve-ledger.")
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
        back = _find(_load(path)["gaps"], key)
    back_s: list[dict[str, Any]] = back.get("sightings", []) if back else []
    rows = [s for s in back_s if isinstance(s, dict)]
    if record not in rows:
        raise SystemExit(f"write did not persist the sighting for {key}")
    return len({
        s["session"] for s in rows
        if isinstance(s.get("session"), str) and s["session"] and s.get("quote")
        and (day := _valid_date(s.get("seen"))) and 0 <= (today - day).days <= 90
    })


def retire_gap(path: Path, key: str, layer: str, retired: str, built: str | None = None) -> dict[str, Any]:
    if layer not in VALID_LAYERS:
        raise SystemExit(f"refused: --layer must be one of {', '.join(VALID_LAYERS)}")
    if _valid_date(retired) is None:
        raise SystemExit("refused: --retired must be YYYY-MM-DD")
    with _exclusive(path):
        data = _load(path)
        _normalize_dates(data["gaps"])
        found = _find(data["gaps"], key)
        gap: dict[str, Any] = found if found is not None else {"key": key, "sightings": [], "retired": None}
        if found is None:
            data["gaps"].append(gap)
        gap["retired"] = retired
        gap["layer"] = layer
        if built:
            gap["built"] = built
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".improve-ledger.")
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
        back = _find(_load(path)["gaps"], key)
    if not back or back.get("retired") != retired or back.get("layer") != layer:
        raise SystemExit(f"write did not persist retirement for {key}")
    return back


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add-sighting")
    a.add_argument("--key", required=True)
    a.add_argument("--session", required=True)
    a.add_argument("--quote", required=True)
    a.add_argument("--ledger", type=Path, default=LEDGER)
    a.add_argument("--seen", default=datetime.date.today().isoformat())
    r = sub.add_parser("retire")
    r.add_argument("--key", required=True)
    r.add_argument("--layer", choices=VALID_LAYERS, required=True)
    r.add_argument("--retired", default=datetime.date.today().isoformat())
    r.add_argument("--built", default=None)
    r.add_argument("--ledger", type=Path, default=LEDGER)
    args = p.parse_args(argv)
    if args.cmd == "add-sighting":
        n = add_sighting(args.ledger, args.key, args.session, args.quote, args.seen)
        print(f"{args.key}: {n} distinct session(s)")
    else:
        retire_gap(args.ledger, args.key, args.layer, args.retired, args.built)
        print(f"{args.key}: retired {args.retired} ({args.layer})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
