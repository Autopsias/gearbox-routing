"""Session-size and convergence lints for plan-builder specs.

Flags oversized sessions (>8 prod files or >12 total files), stacked LLM review
gates on large sessions (>6 files), and non-trivial sessions missing declared
items[].touches so session complexity is bounded at plan-build time.
"""

from pathlib import Path
import re
import subprocess
import sys
from datetime import date, timedelta

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plan-execute" / "scripts"))
import review_scope as scope  # noqa: E402
import safe_json as sj  # noqa: E402


def pin_split_budget(plan_dir, previous, current):
    """Keep the original plan ceilings before publishing more sessions for the same items."""
    count = len(previous.get("sessions") or [])
    if not count or len(current["sessions"]) <= count:
        return
    before = {row["id"] for row in previous.get("items") or []}
    if before != {row["id"] for row in current.get("items") or []}:
        return
    import auto_policy_state as aps
    import run_state_io as rsi

    with aps.state_lock(plan_dir, "run_state.json"):
        state = aps._load_run_state_strict(plan_dir)
        overrides = state.setdefault("auto_overrides", {})
        if not isinstance(overrides, dict):
            raise ValueError("Invalid auto_overrides in run_state.json. Cannot preserve the plan limits.")
        if "budget_session_count" in overrides:
            cap = overrides["budget_session_count"]
            if type(cap) is not int or cap <= count:
                return  # Keep smaller limits and the runner's fail-closed treatment of corrupt limits.
        overrides["budget_session_count"] = count
        rsi.save_state(plan_dir, state)


#: Work sessions in one NEW plan. A plan delivers only when all its sessions are done, so a long
#: plan drifts from main (2026-12-23: 91 of 387 plans had more than 12 sessions).
MAX_PLAN_SESSIONS = 12


def require_deliverable(spec, previous):
    """Refuse a NEW plan too long to deliver soon, unless plan_size_reason says why."""
    n = sum(not (s.get("dispatch") or {}).get("integrates_group") for s in spec["sessions"])
    reason = spec.get("plan_size_reason")
    if previous.get("sessions") or n <= MAX_PLAN_SESSIONS or (isinstance(reason, str) and reason.strip()):
        return
    raise ValueError(
        f"The plan has {n} work sessions; the limit for one plan is {MAX_PLAN_SESSIONS}. Nothing reaches "
        "main before the last session is done. Build one plan per group of sessions, link them with "
        "depends_on_plans, and deliver each one before the next starts. When the work must be delivered "
        "in one piece, say why in plan_size_reason."
    )


_RECORD = re.compile(r"(?i)\bdesign record\b|\bfreez\w+ (?:the |a )?(?:\w+ )?contract\b|\bcontract freeze\b"
                     r"|/adrs?/[^\s\"']+\.md|[\w-]*(?:contract|design)[\w-]*\.md")
_PROOF = re.compile(r"(?i)\blong (?:live |end-to-end )?(?:proof|run)\b|\blive proof\b|\bproof run\b|\bsoak\b")


def record_and_proof(spec, session):
    """True when one session both freezes a design record or contract and runs a long proof.
    Reads the session's prompt and its items; a heuristic, so review_size_reason overrides it.
    2026-12-25: one such session ran 93 minutes, then two reviews sent all of it back."""
    ids = set(session.get("items") or [])
    parts = [session.get("title"), session.get("prompt")]
    for item in spec.get("items") or []:
        if item.get("id") in ids:
            parts += [item.get(k) for k in ("title", "deliverable", "agent_instructions", "touches")]
    text = " ".join(str(p) for p in parts if p)
    return bool(_RECORD.search(text) and _PROOF.search(text))


def require_reviewable(spec, previous):
    """Do not impose a new authoring rule on existing session IDs during a rebuild."""
    require_deliverable(spec, previous)
    existing = {s["id"] for s in previous.get("sessions") or []}
    missing, mixed = [], []
    for session in spec["sessions"]:
        sid = session["id"]
        if sid in existing and "review_from" not in session:
            continue
        row = scope.preview(spec, sid)
        reason = session.get("review_size_reason")
        if not (isinstance(reason, str) and reason.strip()) and row["oversized"]:
            missing.append(sid)
        if not (isinstance(reason, str) and reason.strip()) and record_and_proof(spec, session):
            mixed.append(sid)
    if mixed:
        raise ValueError(
            f"Split session(s) {', '.join(mixed)} in two: each freezes a design record or contract AND "
            "runs a long proof. Write and review the record in the first session; run the proof in a "
            "second one that depends on it. If the words are only a mention, say so in review_size_reason."
        )
    if missing:
        raise ValueError(
            f"Split oversized sessions {', '.join(missing)} or give each a review_size_reason "
            "explaining why the changes must stay together and how to verify them. "
            "Use session_size_lint.py to preview serial groups."
        )


def warn_oversized_session(spec):
    """Print actionable stderr warnings for sessions likely to stall in review rework."""
    oversized, stacked, untraceable = [], [], []
    for s in spec.get("sessions") or []:
        sid = s["id"]
        row = scope.preview(spec, sid)
        total, prod = row["declared_files"], row["production_files"]
        if sid in row["missing_sessions"]:
            untraceable.append(f"{sid} ({s.get('task_class') or 'group member'})")
        if row.get("review_size_reason") and (row["oversized"] or row["stacked_reviews"]):
            print(f"Review size for {sid} ({prod} prod / {total} total files) documented. Retain all gates.", file=sys.stderr)
            continue
        if row["oversized"]:
            oversized.append(f"{sid} ({prod} prod / {total} total files)")
        if row["stacked_reviews"]:
            stacked.append(f"{sid} ({', '.join(row['review_gates'])} on {total} files)")
    if oversized:
        print(
            f"WARNING: oversized session(s) {', '.join(oversized)} exceed the convergence budget "
            f"(>{scope.MAX_SESSION_PROD_FILES} prod or >{scope.MAX_SESSION_TOTAL_FILES} total files). Split "
            "at an item or group boundary, or document why the work must stay together.",
            file=sys.stderr,
        )
    if stacked:
        print(
            f"WARNING: session(s) {', '.join(stacked)} stack multiple LLM review gates on a "
            f"large diff (>{scope.STACKED_REVIEW_MAX_FILES} files). Split the session and retain "
            "all mandatory review gates.",
            file=sys.stderr,
        )
    if untraceable:
        print(
            f"WARNING: non-trivial session(s) {', '.join(untraceable)} declare no items[].touches "
            "paths, so session size cannot be checked at build time. Declare items[].touches to "
            "keep implementation slices bounded.",
            file=sys.stderr,
        )


def format_reviewability_table(spec):
    """Return a markdown table summarizing per-session reviewability and size signals."""
    import spec_warnings as sw

    lines = [
        "| session | brief chars | distinct files | prod files | items | signal |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for s in spec.get("sessions") or []:
        sid = s.get("id", "?")
        chars = len(s.get("prompt") or "")
        n_items = len(s.get("items") or [])
        row = scope.preview(spec, sid)
        total, prod = row["declared_files"], row["production_files"]
        signals = []
        if row["missing_sessions"]:
            signals.append("missing-touches")
        if row["oversized"]:
            signals.append("oversized")
        if row["stacked_reviews"]:
            signals.append("stacked-reviews")
        if row.get("review_size_reason"):
            signals.append("documented")
        if row["split_groups"]:
            signals.append("split " + " then ".join("+".join(ids) for ids in row["split_groups"]))
        if n_items > 1:
            signals.append("multi-item")
        if chars > sw._SESSION_PROMPT_P90:
            signals.append("hint:brief>6400")
        if total > scope.HINT_FILES_P90 and "oversized" not in signals:
            signals.append("hint:files>6")
        sig = ", ".join(signals) if signals else "ok"
        lines.append(f"| {sid} | {chars:,} | {total} | {prod} | {n_items} | {sig} |")
    return "\n".join(lines)


_INDEX_LINE = re.compile(r"^- \*\*\[[^\]]+\]\(_plans/([^/)]+)/PLAN\.html\)")


#: An open plan older than this is treated as abandoned: it would fill the report with noise.
_OPEN_PLAN_DAYS = 30


def _plan_files(manifest):
    items = {it["id"]: it for it in manifest.get("items") or []}
    return set().union(*(scope._session_scope(s, items)[0] for s in manifest.get("sessions") or []), set())


def _indexed_plans(roots):
    """Names of the plans that the index files list and do not mark COMPLETE."""
    names = []
    for root in roots:
        index = root / "_plans_index.md"
        if index.is_file():
            for line in index.read_text(encoding="utf-8", errors="replace").split("\n"):
                match = _INDEX_LINE.match(line)
                if match and "COMPLETE" not in line:
                    names.append(match.group(1))
    return list(dict.fromkeys(names))


def _open_plan_files(dirs):
    """Files of the first plan directory found; False when finished, None when unreadable."""
    import article_block as ab

    other = next((d for d in dirs if (d / "manifest.json").is_file()), None)
    if other is None:
        return None
    try:
        manifest = sj.load_dict((other / "manifest.json").read_bytes())
        html = other / "PLAN.html"
        status = ab.read_all_statuses(html.read_text(encoding="utf-8", errors="replace")) if html.is_file() else {}
        sessions = manifest.get("sessions") or []
        if sessions and all(status.get(s["id"]) in ("DONE", "WONTFIX") for s in sessions):
            return False
        return _plan_files(manifest)
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        return None


def shared_with_open_plans(spec, spec_path):
    """Say which other open plans of this repo change the same files as this one."""
    here = Path(spec_path).resolve().parent
    try:
        listed = subprocess.run(["git", "-C", str(here), "worktree", "list", "--porcelain"],
                                capture_output=True, text=True, timeout=30, check=True).stdout
        top = subprocess.run(["git", "-C", str(here), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=30, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return f"Shared files with other open plans: NOT CHECKED ({exc.__class__.__name__})."
    primary = Path(listed.split("\n", 1)[0].removeprefix("worktree "))
    roots = list(dict.fromkeys([Path(top), primary]))
    mine, rows, compared, unread, old = _plan_files(spec), [], 0, [], 0
    oldest = (date.today() - timedelta(days=_OPEN_PLAN_DAYS)).isoformat()
    for name in _indexed_plans(roots):
        if name == here.name:
            continue
        if re.search(r"\d{4}-\d{2}-\d{2}$", name) and name[-10:] < oldest:
            old += 1
            continue
        # A running plan keeps its live statuses in its own plan worktree.
        files = _open_plan_files(
            [primary / ".plan-worktrees" / name / "_plans" / name, *(r / "_plans" / name for r in roots)])
        if files is None:
            unread.append(name)
        elif files is not False:
            compared += 1
            if mine & files:
                rows.append(f"- {name}: {', '.join(sorted(mine & files))}")
    head = f"Shared files with other open plans ({compared} compared):" if rows else (
        f"No other open plan changes the same files ({compared} compared).")
    tail = [f"Not read: {', '.join(unread)}"] if unread else []
    if old:
        tail.append(f"Not compared: {old} plan(s) older than {_OPEN_PLAN_DAYS} days.")
    return "\n".join([head, *rows, *tail])


def main(argv=None):
    """CLI: print the per-session reviewability table and convergence warnings for a plan."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or args[0] in ("-h", "--help"):
        print("Usage: python3 session_size_lint.py <plan-dir-or-spec.json>", file=sys.stderr)
        return 0 if args and args[0] in ("-h", "--help") else 2
    target = Path(args[0])
    spec_path = target / "spec.json" if target.is_dir() else target
    if not spec_path.is_file():
        print(f"error: spec file not found: {spec_path}", file=sys.stderr)
        return 2
    try:
        spec = sj.load_dict(spec_path.read_bytes())
    except OSError as exc:
        print(f"error: failed to read {spec_path}: {exc}", file=sys.stderr)
        return 2
    if spec is None:
        print(f"error: invalid JSON object in {spec_path}", file=sys.stderr)
        return 2
    from build_plan import with_integration_sessions

    spec = with_integration_sessions(spec)
    print(format_reviewability_table(spec))
    warn_oversized_session(spec)
    print(shared_with_open_plans(spec, spec_path))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
