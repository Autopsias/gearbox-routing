"""Land round tracking, directive/park stamping, and fail-fast skill-gate briefs.

A land round is one review of the plan's work:
  round N = 1 + number of distinct ``gate_key`` values whose skill-gate record
  was FAILED in this land (stored in
  ``st['land_rounds'] = [{gate_key, failed_at, plan_head, root}]``).

A main-only merge (which changes ``plan_head`` in ``step_sync``), ``land-resume``,
a crash restart, a passed review, and a repeated failed answer for the same
``gate_key`` all add no round.

From round 2 onward, ``stamp(st, out)`` adds ``round`` and
``minutes_since_round_1`` to every land directive and park, and prepends
``Land round N, M min since round 1.`` to its text. Round 1 shows nothing. From
round 3 the line also counts the lines the fixes added and asks to offer cutting them.
"""

from datetime import datetime, timezone
import subprocess
import time
import uuid

import run_state_io as rsi

STOP_ON_FAIL_SKILL = "adversarial-review"


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _parse_ts(ts):
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def new_review_id():
    return uuid.uuid4().hex[:12]


def round_number(st):
    """1 + number of distinct failed skill-gate keys in this land."""
    return 1 + len((st or {}).get("land_rounds") or [])


def _head(st):
    """The plan branch commit under review (the PR lane keeps it in ``reviewed_sha``)."""
    return st.get("reviewed_sha" if st.get("lane") == "pr" else "plan_head")


def record_failed_round(st, gate_key, now_ts=None, root=None):
    """Record ``gate_key`` as a failed land round if not already recorded.

    Returns True when a new round entry was appended, False otherwise.
    """
    if not gate_key:
        return False
    rounds = st.setdefault("land_rounds", [])
    if any(isinstance(r, dict) and r.get("gate_key") == gate_key for r in rounds):
        return False
    rounds.append({"gate_key": gate_key, "failed_at": now_ts or _now(),
                   "plan_head": _head(st), "root": root})
    return True


def minutes_since_round_1(st, now_ts=None):
    """Whole minutes elapsed since the first failed round entry, or the first review request."""
    rounds = (st or {}).get("land_rounds") or []
    first = rounds[0] if rounds and isinstance(rounds[0], dict) else None
    origin = (first.get("failed_at") if first else None) or (st or {}).get("first_review_at")
    t0 = _parse_ts(origin)
    if t0 is None:
        return 0
    t1 = _parse_ts(now_ts) if now_ts is not None else time.time()
    if t1 is None:
        t1 = time.time()
    return max(0, int(round((t1 - t0) / 60.0)))


def fix_lines_added(st):
    """Lines added by the plan's own commits since the round-1 head, or None when unknown.

    Sums every commit, so a line rewritten twice counts twice. Commits that came from
    the default branch and the plan's ``_plans`` records are left out.
    """
    first = ((st or {}).get("land_rounds") or [{}])[0]
    base, root, head = first.get("plan_head"), first.get("root"), _head(st or {})
    default, remote = (st or {}).get("default_branch"), (st or {}).get("remote")
    if not (base and root and head and default):
        return None
    try:
        r = subprocess.run(
            ["git", "log", "--no-merges", "--numstat", "--format=", f"{base}..{head}",
             "--not", f"{remote}/{default}" if remote else default, "--", ".", ":(exclude)_plans"],
            cwd=root, capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode:
        return None
    added = (row.split("\t")[0] for row in r.stdout.split("\n"))
    return sum(int(a) for a in added if a.isdigit())   # "-" marks a binary file


def _line(st, n, now_ts=None):
    line = f"Land round {n}, {minutes_since_round_1(st, now_ts=now_ts)} min since round 1."
    if n >= 3:
        added = fix_lines_added(st)
        line += (f" Fixes added {'an unknown number of' if added is None else added} lines since the "
                 "round-1 head: the next decision card must offer to cut the added code, checked "
                 "against the session acceptance text.")
    return line


def stamp_text(st, text, sep="\n\n", now_ts=None):
    """From round 2, prepend ``Land round N, M min since round 1.`` to ``text``."""
    n = round_number(st)
    if n < 2 or not isinstance(text, str):
        return text
    if text.startswith("Land round "):
        return text
    line = _line(st, n, now_ts=now_ts)
    return f"{line}{sep}{text}" if text else line


def stamp(st, out, now_ts=None):
    """From round 2, attach the land round, ``minutes_since_round_1``, and the leading
    ``Land round N, M min since round 1.`` line to ``out``. Round 1 is unchanged.

    On ``land-repair`` directives ``out['round']`` holds the repair round (read by
    ``land_repair._pending``), so the land round is written to ``land_round`` instead.
    """
    if not isinstance(out, dict):
        return out
    n = round_number(st)
    if n < 2:
        return out
    m = minutes_since_round_1(st, now_ts=now_ts)
    if out.get("action") == "land-repair":
        out["land_round"] = n
    else:
        out["round"] = n
    out["minutes_since_round_1"] = m
    for field, sep in (("brief", "\n\n"), ("args", "\n\n"), ("message", " ")):
        if isinstance(out.get(field), str):
            out[field] = stamp_text(st, out[field], sep=sep, now_ts=now_ts)
            return out
    out["brief"] = _line(st, n, now_ts=now_ts)
    return out


def note_round_start(plan_dir, ctx, st, gate_key):
    """Emit ``plan_land_round_start`` once when a land round begins.

    Returns True when ``st`` was updated.
    """
    n = round_number(st)
    if st.get("last_round_started") == n:
        return False
    st["last_round_started"] = n
    st.setdefault("first_review_at", _now())
    rsi.log_event(plan_dir, "plan_land_round_start", session_ids=[],
                  slug=(ctx or {}).get("slug"), round=n, gate_key=gate_key)
    return True


def skill_fail_brief(plan_dir, gid, rec):
    """Park brief for a failed ``adversarial-review`` skill gate."""
    rf = (rec or {}).get("result_file")
    rf_line = f"Result file: {rf}\n\n" if rf else "Result file: (none recorded)\n\n"
    return (
        f"LAND PARKED — skill gate `{gid}` FAILED. No further land gates were run "
        "and nothing was pushed.\n\n"
        f"{rf_line}"
        "Next step: fix the findings on the plan branch, commit, and run:\n\n"
        f"  run.py land {plan_dir}\n\n"
        "The new commit gives a new gate key and triggers a fresh review."
    )
