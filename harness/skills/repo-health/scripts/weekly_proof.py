#!/usr/bin/env python3
"""Snapshot weekly scorecards and verify required route rows across runs.

Subcommands:
  snapshot --repo <repo> [--date YYYY-MM-DD] [--no-book]
      Copy .claude/health/scorecard.json to
      <common git dir>/repo-health-history/<date>.json, then book one follow-up
      for each check that got worse (worse_checks.py). A failed booking keeps
      the snapshot and exits 1.

  check --snapshot <file>
      Verify one snapshot file: each required check appears exactly once with
      status in {pass, warn, fail, na}.

  check --repo <r>... --dates <d1>,<d2>
      Verify the snapshots for two consecutive Mondays (7 days apart) for every
      named repo. A missing date is FAIL; invalid dates are a usage error.
"""
import argparse
import re
import sys
from datetime import date
from pathlib import Path

import worse_checks
from card import health_dir
from common import parse_json
from external_results import _atomic_write_text, _contained, common_git_dir, state_lock

REQUIRED_CHECKS = (
    "test.suite",
    "test.runtime",
    "test.parallel-safety",
    "sec.sast",
    "sec.secrets-history",
)
VALID_STATUSES = frozenset({"pass", "warn", "fail", "na"})
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HISTORY_SUBDIR = "repo-health-history"


def _parse_iso_date(raw):
    text = (raw or "").strip()
    if not DATE_RE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def history_dir(repo):
    gd = common_git_dir(repo)
    return gd / HISTORY_SUBDIR if gd is not None else None


def snapshot_path(repo, iso_date):
    hd = history_dir(repo)
    if hd is None:
        return None
    if _parse_iso_date(iso_date) is None:
        raise ValueError(f"invalid ISO date: {iso_date!r}")
    return _contained(hd, f"{iso_date}.json")


def snapshot(repo, *, snap_date=None):
    """Copy repo's scorecard.json to <common git dir>/repo-health-history/<date>.json."""
    repo_path = Path(repo).resolve()
    hd = history_dir(repo_path)
    if hd is None:
        raise ValueError(f"not a git repository: {repo_path}")
    card_path = health_dir(repo_path) / "scorecard.json"
    if not card_path.is_file():
        raise FileNotFoundError(f"scorecard not found: {card_path}")
    raw = card_path.read_text(encoding="utf-8", errors="replace")
    data = parse_json(raw, want=dict)
    if data is None or not isinstance(data.get("checks"), list):
        raise ValueError(f"invalid scorecard JSON: {card_path}")
    if snap_date is not None:
        parsed = _parse_iso_date(snap_date)
        if parsed is None:
            raise ValueError(f"invalid --date {snap_date!r}; expected YYYY-MM-DD")
        chosen = parsed.isoformat()
    else:
        card_dt = _parse_iso_date(data.get("date") if isinstance(data.get("date"), str) else "")
        chosen = card_dt.isoformat() if card_dt is not None else date.today().isoformat()
    dest = _contained(hd, f"{chosen}.json")
    hd.mkdir(parents=True, exist_ok=True)
    with state_lock(hd / "history.lock", dest):
        _atomic_write_text(dest, raw if raw.endswith("\n") else raw + "\n")
    return dest


def parse_monday_pair(raw):
    """Validate <d1>,<d2>: two distinct Mondays, 7 days apart. Return (d1_str, d2_str)."""
    parts = [p.strip() for p in (raw or "").split(",") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"--dates must be two comma-separated YYYY-MM-DD dates, got {raw!r}")
    d1, d2 = _parse_iso_date(parts[0]), _parse_iso_date(parts[1])
    if d1 is None or d2 is None:
        raise ValueError(f"--dates must use YYYY-MM-DD format, got {raw!r}")
    if d1 == d2:
        raise ValueError(f"--dates must be two distinct dates, got {raw!r}")
    if d1.weekday() != 0 or d2.weekday() != 0:
        raise ValueError(f"--dates must both be Mondays, got {raw!r}")
    if abs((d2 - d1).days) != 7:
        raise ValueError(f"--dates must be 7 days apart, got {raw!r}")
    return d1.isoformat(), d2.isoformat()


def check_snapshot_file(path, label=None):
    """Return list of failure strings for one snapshot file (empty list = PASS)."""
    p = Path(path)
    tag = label or str(p)
    if not p.is_file():
        return [f"{tag}: missing snapshot ({p})"]
    try:
        raw = p.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [f"{tag}: cannot read snapshot ({exc})"]
    data = parse_json(raw, want=dict)
    if data is None or not isinstance(data.get("checks"), list):
        return [f"{tag}: invalid scorecard JSON ({p})"]
    by_id = {}
    for row in data["checks"]:
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            by_id.setdefault(row["id"], []).append(row)
    failures = []
    for cid in REQUIRED_CHECKS:
        rows = by_id.get(cid, [])
        if not rows:
            failures.append(f"{tag}: {cid}: missing row")
        elif len(rows) > 1:
            failures.append(f"{tag}: {cid}: duplicated row ({len(rows)} entries)")
        else:
            status = rows[0].get("status")
            detail = " ".join(str(rows[0].get("detail", "")).splitlines()).strip() or "(no detail)"
            if not isinstance(status, str) or status not in VALID_STATUSES:
                failures.append(f"{tag}: {cid}: status={status!r} — {detail}")
    return failures


def check_repos_dates(repos, dates_pair):
    """Check both Monday snapshots for every repo. Return list of failure strings."""
    failures = []
    for repo in repos:
        repo_path = Path(repo).resolve()
        hd = history_dir(repo_path)
        if hd is None:
            failures.append(f"{repo_path}: not a git repository")
            continue
        for iso_date in dates_pair:
            snap = _contained(hd, f"{iso_date}.json")
            failures.extend(check_snapshot_file(snap, label=f"{repo_path.name}@{iso_date}"))
    return failures


def _build_parser():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_snap = sub.add_parser("snapshot", help="copy scorecard.json into common git dir history")
    p_snap.add_argument("--repo", default=".", help="target repo (default: cwd)")
    p_snap.add_argument("--date", default=None, help="override YYYY-MM-DD snapshot date")
    p_snap.add_argument("--no-book", action="store_true", help="do not book follow-ups for worse checks")

    p_chk = sub.add_parser("check", help="verify snapshot(s) for required weekly rows")
    p_chk.add_argument("--snapshot", default=None, help="path to one snapshot JSON file")
    p_chk.add_argument("--repo", action="extend", nargs="+", default=None, help="target repo(s) for --dates")
    p_chk.add_argument("--dates", default=None, help="two consecutive Mondays: YYYY-MM-DD,YYYY-MM-DD")
    return ap


def _book_worse(repo, hist_dir):
    """Book follow-ups for worse checks. Return the exit code."""
    gd = common_git_dir(Path(repo).resolve())
    # One name per repository, never a linked worktree: with a separate git folder, that folder.
    checkout = gd.parent if gd.name == ".git" else gd
    try:
        errors = worse_checks.book(hist_dir, checkout)
    except OSError as exc:
        errors = [str(exc)]
    for item in errors:
        print(f"error: follow-up booking: {item}", file=sys.stderr)
    return 1 if errors else 0


def main(argv=None):
    ap = _build_parser()
    ns = ap.parse_args(argv)
    if ns.cmd == "snapshot":
        try:
            dest = snapshot(ns.repo, snap_date=ns.date)
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"wrote {dest}", flush=True)
        if ns.no_book:
            return 0
        return _book_worse(ns.repo, dest.parent)

    if bool(ns.snapshot) == bool(ns.dates):
        ap.error("check requires exactly one of --snapshot or --dates")
    if ns.snapshot:
        if ns.repo:
            ap.error("--repo cannot be combined with --snapshot")
        failures = check_snapshot_file(ns.snapshot)
    else:
        if not ns.repo:
            ap.error("--dates requires at least one --repo")
        try:
            pair = parse_monday_pair(ns.dates)
        except ValueError as exc:
            ap.error(str(exc))
        failures = check_repos_dates(ns.repo, pair)

    if failures:
        print("FAIL")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    sys.exit(main())
