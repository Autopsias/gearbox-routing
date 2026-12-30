#!/usr/bin/env python3
"""Zero-LLM live production probe runner for First Mate.

Reads `live_probes[]` from fleet.config.json, runs stdlib HTTP checks, writes atomic `<slug>.json` heartbeats under one
verified output root, and appends 90-day date-retained audit lines to
`<slug>.history.jsonl` on scheduled runs.

Options:
  --config PATH     Path to fleet.config.json
  --out-dir PATH    Verified output root directory (default: ~/.gearbox-state/probes)
  --only SLUG       Run only the probe matching this slug or name
  --slot SLOT       Execution slot: scheduled or manual (default: manual)
  --dry-run         Execute probes and print JSON without writing files
"""

from __future__ import annotations

import argparse
import fcntl
import http.client
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PROBES_ROOT = Path.home() / ".gearbox-state" / "probes"
DEFAULT_CONFIG = Path(__file__).resolve().parent / "fleet.config.json"
DEFAULT_TIMEOUT_S = 15.0
RETRY_COUNT = 2
RETRY_BACKOFF_S = 5.0
HISTORY_RETENTION_DAYS = 90
SLEEP = time.sleep
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _http_request(url: str, *, method: str = "GET", data: bytes | None = None, headers: dict[str, str] | None = None, timeout: float = DEFAULT_TIMEOUT_S) -> tuple[int, str, str | None]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    last_err = ""
    for attempt in range(RETRY_COUNT + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace"), None
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", errors="replace"), None
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < RETRY_COUNT:
                SLEEP(RETRY_BACKOFF_S)
    return 0, "", last_err


def _check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "ok": ok, "detail": detail}


def _probe_http(entry: dict[str, Any]) -> list[dict[str, Any]]:
    url = str(entry["url"])
    canaries = [str(c) for c in entry.get("canary_strings", [])]
    status, body, err = _http_request(url, timeout=float(entry.get("timeout_seconds", DEFAULT_TIMEOUT_S)))
    if err:
        return [_check("http_get", False, f"GET {url} failed: {err}")]
    if status != 200 or "<html" not in body.lower():
        reason = f"returned HTTP {status}" if status != 200 else "returned HTTP 200 without <html body"
        return [_check("http_get", False, f"GET {url} {reason}")]
    missing = [c for c in canaries if c not in body]
    if missing:
        return [_check("http_get", False, f"GET {url} missing canary_strings: {missing}")]
    return [_check("http_get", True, f"HTTP 200 with <html and {len(canaries)} canary string(s)")]


def run_probe(entry: dict[str, Any], *, slot: str, now: datetime) -> dict[str, Any]:
    checks = _probe_http(entry)
    failed = [c for c in checks if not c["ok"]]
    summary = f"all {len(checks)} check(s) ok" if not failed else "; ".join(f"{c['name']}: {c['detail']}" for c in failed)
    return {
        "ts": now.isoformat(), "name": str(entry.get("name") or entry.get("slug") or "unknown"),
        "slug": str(entry.get("slug") or ""), "slot": slot,
        "status": "ok" if not failed else "fail", "summary": summary, "checks": checks,
    }


def _prune_history(lines: list[str], cutoff: datetime) -> list[str]:
    kept: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        try:
            ts_dt = datetime.fromisoformat(str(json.loads(line).get("ts", "")).replace("Z", "+00:00"))
            if ts_dt.tzinfo is not None and ts_dt < cutoff:
                continue
        except (ValueError, TypeError, AttributeError):
            pass
        kept.append(line)
    return kept


@contextmanager
def _exclusive(target: Path, probes_root: Path):
    root = probes_root.resolve()
    lock_path = (root / f"{target.name}.lock").resolve()
    if not lock_path.is_relative_to(root) or lock_path == root:
        raise ValueError(f"lock path escapes output root: {lock_path}")
    with open(lock_path, "a", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def write_probe_outputs(root: Path, slug: str, record: dict[str, Any], *, slot: str, now: datetime) -> Path:
    """Atomically write <slug>.json and (on scheduled runs) update <slug>.history.jsonl."""
    if not _SLUG_RE.fullmatch(slug):
        raise ValueError(f"invalid probe slug: {slug!r}")
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    hb_path = (root / f"{slug}.json").resolve()
    if not hb_path.is_relative_to(root) or hb_path == root:
        raise ValueError(f"probe path escapes output root: {hb_path}")
    with _exclusive(hb_path, root):
        fd, tmp = tempfile.mkstemp(dir=root, prefix=f".{hb_path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
            os.replace(tmp, hb_path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
    if slot == "scheduled":
        hist_path = (root / f"{slug}.history.jsonl").resolve()
        if not hist_path.is_relative_to(root) or hist_path == root:
            raise ValueError(f"probe path escapes output root: {hist_path}")
        with _exclusive(hist_path, root):
            existing = hist_path.read_text(encoding="utf-8", errors="replace").split("\n") if hist_path.is_file() else []
            kept = _prune_history(existing, now - timedelta(days=HISTORY_RETENTION_DAYS))
            kept.append(json.dumps({k: record[k] for k in ("ts", "slot", "status", "summary", "checks")}, ensure_ascii=False))
            fd, tmp = tempfile.mkstemp(dir=root, prefix=f".{hist_path.name}.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write("\n".join(kept) + "\n")
                os.replace(tmp, hist_path)
            except BaseException:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise
    return hb_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-LLM live production probe runner for First Mate.")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG), help="Path to fleet.config.json")
    ap.add_argument("--out-dir", default=None, help="Output directory (default: ~/.gearbox-state/probes)")
    ap.add_argument("--only", default=None, help="Run only the probe matching this slug or name")
    ap.add_argument("--slot", default="manual", choices=["scheduled", "manual"], help="Execution slot: scheduled or manual")
    ap.add_argument("--dry-run", action="store_true", help="Run probes without writing files")
    args = ap.parse_args(argv)
    cfg = json.loads(Path(args.config).expanduser().read_text(encoding="utf-8"))
    # kind "heartbeat": another job writes that file (the Mac backup); a probe here would overwrite it.
    probes = [p for p in cfg.get("live_probes", []) if p.get("kind") != "heartbeat"]
    if args.only:
        needle = args.only.strip().lower()
        probes = [p for p in probes if needle in (str(p.get("slug", "")).lower(), str(p.get("name", "")).lower())]
    root = Path(args.out_dir or PROBES_ROOT).expanduser().resolve()
    now = datetime.now(timezone.utc)
    results = []
    for entry in probes:
        slug = str(entry.get("slug") or Path(str(entry.get("heartbeat", ""))).stem)
        try:
            rec = run_probe({**entry, "slug": slug}, slot=args.slot, now=now)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, http.client.HTTPException, urllib.error.URLError) as exc:
            rec = {
                "ts": now.isoformat(), "name": str(entry.get("name") or slug or "unknown"), "slug": slug,
                "slot": args.slot, "status": "fail", "summary": f"probe_exception: {type(exc).__name__}: {exc}",
                "checks": [_check("probe_exception", False, f"{type(exc).__name__}: {exc}")],
            }
        if not args.dry_run:
            write_probe_outputs(root, slug, rec, slot=args.slot, now=now)
        results.append(rec)
    print(json.dumps({"slot": args.slot, "dry_run": args.dry_run, "results": results}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
