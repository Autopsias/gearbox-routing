"""Correlate ``run.ndjson`` land events by plan and attempt to measure land speed.

Computes, per direct-lane land with a skill gate:
- ``clean_path_s``: ``plan_land_attempt_start`` of the attempt that requested
  the skill gate (``plan_land_review_requested``) to ``plan_land_awaits_review``
  with the same ``review_id``, excluding any review that saw a
  ``plan_land_parked`` event in between (counted separately under
  ``parked_before_awaits`` so idle parked hours are never reported as clean
  land time).
- ``failed_review_s``: ``plan_land_review_requested`` to the
  ``skill-gate-failed`` ``plan_land_parked`` event with the same ``review_id``.
- ``answer_to_park_s``: ``plan_land_gate_recorded`` (``outcome == "fail"``) to
  that ``skill-gate-failed`` park with the same ``review_id``.
- ``review_time_s``: ``plan_land_review_requested`` to
  ``plan_land_gate_recorded`` with the same ``review_id``.

Events from older refs (missing ``attempt_id`` or ``review_id``) are counted as
ineligible rather than guessed.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import sys
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import safe_json as sj  # noqa: E402


def _parse_ts(ts: Any) -> float | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _is_pr_lane(ev: dict[str, Any]) -> bool:
    name = str(ev.get("event") or "")
    return ev.get("lane") == "pr" or name.startswith("plan_land_pr_")


def _load_events(path: Path) -> list[dict[str, Any]]:
    rows, _ = sj.load_rows(path.read_bytes())
    return rows


def _collect_paths(inputs: list[str]) -> list[Path]:
    found: list[Path] = []
    for raw in inputs:
        p = Path(raw)
        if p.is_file():
            found.append(p)
        elif p.is_dir():
            found.extend(sorted(p.rglob("*.ndjson")))
    return found


def _handle_recorded(ev: dict[str, Any], ts: float, reviews: dict[str, dict[str, Any]], metrics: dict[str, list[float]]) -> int:
    rid = ev.get("review_id")
    if not rid or rid not in reviews:
        return 1
    rec = reviews[rid]
    if rec["recorded_ts"] is None:
        rec["recorded_ts"] = ts
        rec["recorded_outcome"] = ev.get("outcome")
        delta = ts - rec["requested_ts"]
        if delta >= 0:
            metrics["review_time_s"].append(round(delta, 3))
    return 0


def _handle_awaits(
    ev: dict[str, Any], ts: float, reviews: dict[str, dict[str, Any]],
    metrics: dict[str, list[float]], counters: dict[str, int],
) -> int:
    rid = ev.get("review_id")
    rec = reviews.get(rid) if rid else None
    if not rec or rec["attempt_start_ts"] is None:
        return 1
    if rec["parked"]:
        if not rec["clean_recorded"]:
            counters["parked_before_awaits"] += 1
            rec["clean_recorded"] = True
        return 0
    if not rec["clean_recorded"]:
        delta = ts - rec["attempt_start_ts"]
        if delta >= 0:
            metrics["clean_path_s"].append(round(delta, 3))
            rec["clean_recorded"] = True
    return 0


def _handle_parked(ev: dict[str, Any], ts: float, reviews: dict[str, dict[str, Any]], metrics: dict[str, list[float]]) -> int:
    rid = ev.get("review_id")
    rec = reviews.get(rid) if rid else None
    if rec is not None:
        rec["parked"] = True
    if ev.get("kind") != "skill-gate-failed":
        return 0
    if not rec:
        return 1
    if not rec["park_recorded"]:
        delta = ts - rec["requested_ts"]
        if delta >= 0:
            metrics["failed_review_s"].append(round(delta, 3))
        if rec["recorded_outcome"] == "fail" and rec["recorded_ts"] is not None:
            a2p = ts - rec["recorded_ts"]
            if a2p >= 0:
                metrics["answer_to_park_s"].append(round(a2p, 3))
        rec["park_recorded"] = True
    return 0


def _process_stream(
    events: list[dict[str, Any]],
    metrics: dict[str, list[float]],
    counters: dict[str, int],
) -> int:
    """Process one ``(file, slug)`` stream; return count of ineligible events."""
    if any(_is_pr_lane(e) for e in events):
        return 0
    ineligible = 0
    attempt_start_ts: float | None = None
    reviews: dict[str, dict[str, Any]] = {}

    for ev in events:
        etype, ts = ev.get("event"), _parse_ts(ev.get("ts"))
        if ts is None:
            continue
        if etype == "plan_land_attempt_start":
            if ev.get("attempt_id"):
                attempt_start_ts = ts
            else:
                ineligible += 1
        elif etype == "plan_land_review_requested":
            rid = ev.get("review_id")
            if not rid:
                ineligible += 1
            else:
                reviews[rid] = {
                    "requested_ts": ts, "attempt_start_ts": attempt_start_ts,
                    "recorded_ts": None, "recorded_outcome": None,
                    "clean_recorded": False, "park_recorded": False, "parked": False,
                }
        elif etype == "plan_land_gate_recorded":
            ineligible += _handle_recorded(ev, ts, reviews, metrics)
        elif etype == "plan_land_awaits_review":
            ineligible += _handle_awaits(ev, ts, reviews, metrics, counters)
        elif etype == "plan_land_parked":
            ineligible += _handle_parked(ev, ts, reviews, metrics)
    return ineligible


def analyze(paths: list[Path]) -> dict[str, Any]:
    """Compute land-speed medians and eligible counts across ``run.ndjson`` files."""
    metrics: dict[str, list[float]] = {
        "clean_path_s": [],
        "failed_review_s": [],
        "answer_to_park_s": [],
        "review_time_s": [],
    }
    counters = {"parked_before_awaits": 0}
    ineligible = 0
    for path in paths:
        by_slug: dict[str, list[dict[str, Any]]] = {}
        for ev in _load_events(path):
            slug = str(ev.get("slug") or "")
            by_slug.setdefault(slug, []).append(ev)
        for stream in by_slug.values():
            ineligible += _process_stream(stream, metrics, counters)

    summary: dict[str, dict[str, Any]] = {}
    for key, vals in metrics.items():
        summary[key] = {
            "median_s": round(statistics.median(vals), 3) if vals else None,
            "eligible": len(vals),
            "values_s": vals,
        }
    return {
        "files_scanned": len(paths),
        "ineligible_events": ineligible,
        "parked_before_awaits": counters["parked_before_awaits"],
        "metrics": summary,
    }


def format_report(report: dict[str, Any]) -> str:
    """Format the speed report as plain text with eligible counts beside each median."""
    lines = [
        "Land speed report (direct-lane lands with a skill gate)",
        (
            f"Files scanned: {report['files_scanned']} | Ineligible events: {report['ineligible_events']} | "
            f"Parked-before-awaits excluded: {report.get('parked_before_awaits', 0)}"
        ),
    ]
    labels = (
        ("clean_path_s", "clean-path time (attempt_start -> awaits_review)"),
        ("failed_review_s", "failed-review time (review_requested -> skill-gate-failed park)"),
        ("answer_to_park_s", "answer-to-park time (gate_recorded fail -> skill-gate-failed park)"),
        ("review_time_s", "review time (review_requested -> gate_recorded)"),
    )
    for key, label in labels:
        entry = report["metrics"][key]
        med = f"{entry['median_s']:.1f} s" if entry["median_s"] is not None else "n/a"
        lines.append(f"- {label}: median={med} (eligible={entry['eligible']})")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", help="run.ndjson files or directories to scan")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    args = parser.parse_args(argv)
    paths = _collect_paths(args.paths)
    report = analyze(paths)
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        sys.stdout.write(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
