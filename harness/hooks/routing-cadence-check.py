#!/usr/bin/env python3
"""SessionStart hook: nudge when routing outcomes have piled up unanalyzed.

STAT-ONLY by design. Reads `.last-aggregated` (a small JSON stamp
written by `aggregate_outcomes.py`: offset/size/mtime/mean_record_size) and
os.stat()'s the ledger — it NEVER opens or reads the ledger's content. An
unbounded read of a growing ndjson file inside a ~200ms SessionStart budget
is exactly the failure mode this avoids.

Threshold is HONESTLY approximate: 30 * the stamp's mean record size, in
bytes — never an exact record count (the ledger can gain/lose bytes per
record; only aggregate_outcomes.py, which actually parses lines, knows a
real count). [HARDENED:codex — an estimated count is not a count]

BOOTSTRAP. The seeded stamp ships `mean_record_size: 0`, and
returning early on that made the nudge impossible to ever fire: the only
thing that writes a real mean is `/routing-retro`, which is the very thing
this nudge exists to prompt. A deadlock, not a safeguard. With no mean yet
the hook falls back to BOOTSTRAP_RECORD_SIZE and says so in the wording;
the first real aggregation replaces the estimate with a measured mean.

Measured: a few tens of ms (python3 subprocess cold-start included) —
comfortably inside the ~200ms
SessionStart budget from CLAUDE.md.

Silent (no output, exit 0) on: missing ledger, missing/unreadable stamp, a
stamp with no usable offset, or growth below threshold — an empty banner is
the all-clear contract.
"""

import datetime
import glob
import json
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
try:
    from dyno_paths import REVIEW_STAMP  # noqa: E402
except ImportError:  # never let the stamp path take the routing nudge down
    REVIEW_STAMP = os.path.expanduser("~/.gearbox-state/last-whole-history-review")

REVIEW_NOTES = os.path.expanduser("~/.claude/reflection-notes.md")
REVIEW_MAX_DAYS = 30
LEDGER = os.path.join(ROOT, "evals", "routing", "outcomes.ndjson")
STAMP = os.path.join(ROOT, "evals", "routing", ".last-aggregated")
DECAY_RESULTS_DIR = os.path.join(ROOT, "evals", "routing", "results")
HARNESS_REVIEW_DIR = os.path.expanduser("~/.gearbox-state/harness-review")
ALWAYS_LOADED_ROOT = ROOT
DECAY_MAX_DAYS = 90
# Warn at 90% of scripts/quality/check_context_size.py COMBINED_BYTE_LIMIT (28,000 B).
COMBINED_BYTE_LIMIT = 28000
COMBINED_BYTE_WARN = 25200
_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PATHS_FM_RE = re.compile(r"^(?:paths|\"paths\"|'paths')\s*:\s*\S", re.M)

GROWTH_MULTIPLE = 30

# Stand-in mean record size, in bytes, for a stamp that has never been written
# by a real aggregation. MEASURED, not guessed, from early ledger records.
# Only used until the first `/routing-retro` writes a real mean.
BOOTSTRAP_RECORD_SIZE = 760


_MESSAGES = []


def _emit(text):
    _MESSAGES.append(text)


def _flush():
    """One JSON object per run (SessionStart expects a single document)."""
    text, _MESSAGES[:] = "\n".join(_MESSAGES), []
    if text:
        print(json.dumps({
            "systemMessage": text,
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": text,
            },
        }))


def review_reminder():
    """One stat-only line when the whole-history review is overdue (stamp, else notes file)."""
    try:
        age = time.time() - os.stat(REVIEW_STAMP).st_mtime
    except OSError:
        if not os.path.exists(REVIEW_NOTES):
            return
        age = None  # no stamp but notes exist: overdue, age unknown
    if age is not None and age <= REVIEW_MAX_DAYS * 86400:
        return
    when = "never recorded" if age is None else "%d days ago" % (age // 86400)
    _emit("last whole-history review: %s — run /insights, then /myusage-self-assessment" % when)


def _dir_or_mtime_age_days(paths, date_part_index, today=None):
    """Newest age in whole days from a YYYY-MM-DD path segment (git checkout resets mtime), else mtime."""
    today = today or datetime.date.today()
    best = None
    for p in paths:
        parts = os.path.normpath(p).split(os.sep)
        seg = parts[date_part_index] if len(parts) >= -date_part_index else ""
        days = None
        if _DATE_DIR_RE.match(seg):
            try:
                days = (today - datetime.date.fromisoformat(seg)).days
            except ValueError:
                days = None
        if days is None:
            try:
                days = int((time.time() - os.stat(p).st_mtime) // 86400)
            except OSError:
                continue
        if best is None or days < best:
            best = days
    return best


def _has_paths_frontmatter(head_bytes):
    text = head_bytes.decode("utf-8", errors="ignore")
    if not text.startswith("---\n"):
        return False
    end = text.find("\n---", 4)
    return end != -1 and bool(_PATHS_FM_RE.search(text[4:end]))


def decay_and_cleanup_reminder(today=None):
    """Warn when instruction-decay (>90d), harness cleanup (>90d), or always-loaded budget (>90%) needs action."""
    retired = glob.glob(os.path.join(DECAY_RESULTS_DIR, "*", "RETIRED-RULES.md"))
    decay_age = _dir_or_mtime_age_days(retired, -2, today=today)
    if decay_age is not None and decay_age > DECAY_MAX_DAYS:
        _emit("last instruction-decay pass: %d days ago — run /routing-update decay pass" % decay_age)

    packets = glob.glob(os.path.join(HARNESS_REVIEW_DIR, "*", "packet", "YOUR-AI-SETUP.html"))
    cleanup_age = _dir_or_mtime_age_days(packets, -3, today=today)
    if cleanup_age is not None and cleanup_age > DECAY_MAX_DAYS:
        _emit("last harness cleanup review: %d days ago — type /clean-my-ai-harness" % cleanup_age)

    claude_md = os.path.join(ALWAYS_LOADED_ROOT, "CLAUDE.md")
    if not os.path.isfile(claude_md):
        return
    try:
        total = os.path.getsize(claude_md)
        for p in sorted(glob.glob(os.path.join(ALWAYS_LOADED_ROOT, "rules", "*.md"))):
            with open(p, "rb") as f:
                head = f.read(1024)
            if not _has_paths_frontmatter(head):
                total += os.path.getsize(p)
        for p in sorted(glob.glob(os.path.join(ALWAYS_LOADED_ROOT, "output-styles", "*.md"))):
            total += os.path.getsize(p)
    except OSError:
        return
    if total > COMBINED_BYTE_WARN:
        pct = total * 100 // COMBINED_BYTE_LIMIT
        _emit("always-loaded instructions at %d/%d B (%d%%) — run /routing-update decay pass or type /clean-my-ai-harness"
              % (total, COMBINED_BYTE_LIMIT, pct))


def new_model_line(raw):
    """One line when the session runs on a Claude model with no price row: an alias moved and nobody recorded it."""
    try:
        import model_prices
        model = json.loads(raw).get("model")
        table = model_prices.load(os.path.join(ROOT, "model-routing.yaml"))
    except (ImportError, ValueError, AttributeError, OSError):
        return
    if isinstance(model, str) and model.startswith("claude-") and table and model_prices.rates(table, model) is None:
        _emit("new model %s has no record in model-routing.yaml — run /routing-update" % model)


def main(raw=""):
    new_model_line(raw)
    review_reminder()
    routing_nudge()
    decay_and_cleanup_reminder()
    _flush()


def routing_nudge():
    try:
        current_size = os.path.getsize(LEDGER)
    except OSError:
        return  # no ledger yet — nothing to say

    try:
        with open(STAMP, "r", encoding="utf-8") as f:
            stamp = json.load(f)
    except (OSError, ValueError):
        return  # no stamp yet — first aggregation run establishes it

    offset = stamp.get("offset")
    mean_record_size = stamp.get("mean_record_size")
    if not isinstance(offset, (int, float)):
        return

    # Truncation/rotation/test override: the ledger is now smaller than the
    # last analyzed boundary. Fires every session until a re-aggregation
    # advances the stamp past the new (smaller) size — that re-aggregation
    # IS the natural "warn once per event" reset, no extra state file needed.
    if current_size < offset:
        _emit("ledger rotated or truncated — re-run aggregation")
        return

    estimated = not isinstance(mean_record_size, (int, float)) or mean_record_size <= 0
    if estimated:
        mean_record_size = BOOTSTRAP_RECORD_SIZE

    growth = current_size - offset
    if growth >= GROWTH_MULTIPLE * mean_record_size:
        _emit("roughly 30+ routing outcomes unanalyzed — run /routing-retro"
              + (" (estimated: this ledger has never been aggregated)" if estimated else ""))


if __name__ == "__main__":
    main("" if sys.stdin.isatty() else sys.stdin.read())
