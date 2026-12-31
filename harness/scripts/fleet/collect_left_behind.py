"""Second left_behind collector module (plan factory-feedback-loops, s01).

collect_alerts.py is pinned at its 500-line file-size limit with no exception
entry, so these rows live here instead of growing that file. Same
COLLECTOR CONTRACT as every module in snapshot.COLLECTORS: `collect(config) ->
{"left_behind": [...], "alerts": [...]}`, no other key — snapshot.merge()
refuses an unknown key and the whole collector's output is lost.

1. unused_skills_left_behind() — skills/ dirs and commands/*.md that never
   appear in the skill-usage hook log (hooks/skill-usage-log.py). RECON
   (2026-09-19, see _evidence/s01/typed-command-recon.txt): a slash command the
   owner TYPES never reaches PreToolUse(Skill) — the hook log under-counts by
   roughly 6-9x against the transcripts' <command-name> tags for plan-execute
   alone. So "ever fired" is the union of the hook log and a scan of
   ~/.claude/projects/*/*.jsonl for <command-name>/<name></command-name>.

2. agents_md_over_codex_limit_left_behind() — flags every configured repo
   whose AGENTS.md is bigger than Codex's project-instructions budget.

3. diagnosis_failures_left_behind() — makes a silent failure loop in
   `fleet diagnose` visible (plan factory-feedback-loops, s07), including the
   runs that end without ever writing an outcome row.

4. diagnose_not_run_left_behind() — the row the s07 owner waiver promised
   (_verify_state/s07.r2.accepted.json): an unusable fleet config makes
   `diagnose.py` run nothing and write NO ledger row, on purpose, so a stale or
   empty ledger is the only trace of that silent failure. Reads the newest
   `started` row through diagnose_ledger.read_ledger() -- never a second parser
   of the same file -- and emits a row when it is stale or absent.
"""

import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from collect_alerts import CMD_TIMEOUT_S, REPO_ROOT, _env, _json_obj, _parse_ts, alert, left_behind

DEFAULT_USAGE_LOG = Path.home() / ".gearbox-state" / "skills" / "usage.ndjson"
CLAUDE_DIR = Path.home() / ".claude"
SKIP_NEWER_THAN_DAYS = 14
TRANSCRIPT_SCAN_CACHE = Path.home() / ".gearbox-state" / "fleet" / "transcript-scan.json"

# Codex CLI reads AGENTS.md root-down and stops at `project_doc_max_bytes`,
# 32 KiB by default, ONE shared budget for the whole chain, no warning when it
# cuts (developers.openai.com/codex/guides/agents-md; openai/codex issue
# #36371 confirms cumulative, not per file). See memory note
# codex-truncates-agents-md-at-32-kib.md (measured).
CODEX_AGENTS_MD_LIMIT_BYTES = 32768

# Moved from collect_alerts.py (truth-03): that file is pinned at its 500-line
# limit, and these two constants are used only by dispatch_audit_left_behind.
LAST_AGGREGATED = REPO_ROOT / "evals" / "routing" / ".last-aggregated"
DISPATCH_AUDIT = Path.home() / ".gearbox-state" / "routing" / "dispatch-audit.ndjson"

# _shared is gearbox's shared references; synced and anthropic-skills are folder names Claude Code reserves.
RESERVED_SKILL_DIRS = frozenset({"_shared", "synced", "anthropic-skills"})

TYPED_COMMAND_RE = re.compile(r"<command-name>/([-\w]+)</command-name>")


def _hook_log_fired_and_start(log_path):
    """-> (fired names, earliest ts) from the usage log, or (None, None) when
    the log is missing, unreadable, or has no line with a valid timestamp."""
    try:
        raw_lines = log_path.read_text(encoding="utf-8").split("\n")
    except OSError:
        return None, None
    fired = set()
    earliest = None
    for raw in raw_lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        skill = rec.get("skill")
        if isinstance(skill, str) and skill:
            fired.add(skill)
        ts = _parse_ts(rec.get("ts"))
        if ts is not None and (earliest is None or ts < earliest):
            earliest = ts
    if earliest is None:
        return None, None
    return fired, earliest


def _load_transcript_scan_cache(cache_path):
    """-> dict, or {} for a missing, unreadable, or malformed cache. A bad
    cache means a full rescan, never a crash and never an empty result."""
    try:
        raw = cache_path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _save_transcript_scan_cache(cache_path, cache):
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(cache_path.parent), prefix=".transcript-scan-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(cache, f)
            os.replace(tmp_name, str(cache_path))
        except OSError:
            os.unlink(tmp_name)
    except OSError:
        pass  # caching is an optimisation; a write failure must not crash the scan


def _fired_in_file(fp):
    """Line by line, never a whole-file read: each line is one JSONL record,
    and a matched <command-name> tag never spans a line (embedded newlines in
    a JSON string are escaped as \\n, not literal)."""
    names = set()
    with fp.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            names.update(m.group(1) for m in TYPED_COMMAND_RE.finditer(line))
    return names


def _fired_from_transcripts(claude_dir, cache_path=None):
    """Names ever typed as a slash command, per the recon: this is a REAL gap
    in the hook log, not a nice-to-have. Cached per file by (size, mtime_ns)
    in cache_path (default TRANSCRIPT_SCAN_CACHE): a file whose stat matches
    its cache entry is not read again; every other file is read line by line.
    A path no longer on disk drops out of the cache on the next write.
    ponytail: a changed file restored with the same size and mtime as before
    is not re-read — a known, accepted gap, not a design flaw to fix here."""
    cache_path = cache_path or TRANSCRIPT_SCAN_CACHE
    cache = _load_transcript_scan_cache(cache_path)
    names = set()
    new_cache = {}
    for fp in claude_dir.glob("projects/*/*.jsonl"):
        key = str(fp)
        try:
            st = fp.stat()
        except OSError:
            continue
        entry = cache.get(key)
        if (isinstance(entry, list) and len(entry) == 3
                and entry[0] == st.st_size and entry[1] == st.st_mtime_ns
                and isinstance(entry[2], list)):
            names.update(entry[2])
            new_cache[key] = entry
            continue
        try:
            fired = _fired_in_file(fp)
        except OSError:
            continue
        names.update(fired)
        new_cache[key] = [st.st_size, st.st_mtime_ns, sorted(fired)]
    _save_transcript_scan_cache(cache_path, new_cache)
    return names


def _add_dates(repo_root):
    """-> {path: earliest 'YYYY-MM-DD' it was added}, from ONE git log call,
    or None if the call fails. `--diff-filter=A` can list the same path more
    than once (deleted and re-added); the earliest wins."""
    try:
        r = subprocess.run(
            ["git", "log", "--diff-filter=A", "--name-only", "--format=%as", "--", "skills", "commands"],
            cwd=str(repo_root), capture_output=True, text=True, timeout=CMD_TIMEOUT_S, env=_env(),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if r.returncode != 0:
        return None
    dates = {}
    current_date = None
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        if re.match(r"^\d{4}-\d{2}-\d{2}$", line):
            current_date = line
            continue
        if current_date is None:
            continue
        prior = dates.get(line)
        if prior is None or current_date < prior:
            dates[line] = current_date
    return dates


def _is_skill_dir(d):
    """True for a visible, non-reserved folder (or symlink to one) that holds
    a top-level SKILL.md. An entry that cannot be probed is not a skill."""
    if d.name.startswith(".") or d.name.lower() in RESERVED_SKILL_DIRS:
        return False
    try:
        return d.is_dir() and (d / "SKILL.md").is_file()
    except OSError:
        return False


def _skill_and_command_universe(repo_root, now):
    """-> sorted, unique list of names of skill folders under skills/ (see
    _is_skill_dir) and commands/*.md, excluding anything whose earliest
    git-add date is under SKIP_NEWER_THAN_DAYS old. The age filter runs per
    source, so a new skill does not hide an older command of the same name.
    A name git-log cannot date (e.g. history was rewritten) is treated as old
    enough to include — silently excluding it would hide a real never-fired
    skill."""
    add_dates = _add_dates(repo_root) or {}
    candidates = []  # (name, [paths under it])
    skills_dir = repo_root / "skills"
    if skills_dir.is_dir():
        for d in sorted(skills_dir.iterdir()):
            if _is_skill_dir(d):
                candidates.append((d.name, f"skills/{d.name}/"))
    commands_dir = repo_root / "commands"
    if commands_dir.is_dir():
        for f in sorted(commands_dir.glob("*.md")):
            candidates.append((f.stem, f"commands/{f.stem}.md"))

    universe = []
    for name, prefix in candidates:
        matching = [d for p, d in add_dates.items() if p == prefix or p.startswith(prefix)]
        if not matching:
            universe.append(name)
            continue
        age_days = (now - datetime.strptime(min(matching), "%Y-%m-%d").replace(tzinfo=timezone.utc)).days
        if age_days >= SKIP_NEWER_THAN_DAYS:
            universe.append(name)
    return sorted(set(universe))


def unused_skills_left_behind(now=None, usage_log_path=None, claude_dir=None, repo_root=None,
                               transcript_cache_path=None):
    now = now or datetime.now(timezone.utc)
    usage_log_path = usage_log_path or DEFAULT_USAGE_LOG
    claude_dir = claude_dir or CLAUDE_DIR
    repo_root = repo_root or REPO_ROOT

    fired, earliest = _hook_log_fired_and_start(usage_log_path)
    if fired is None:
        return [], [alert("skills", "info",
                           f"unused-skill window is unknown — {usage_log_path} is missing, "
                           "unreadable, or has no line with a valid timestamp", None)]

    fired = fired | _fired_from_transcripts(claude_dir, transcript_cache_path)
    universe = _skill_and_command_universe(repo_root, now)
    never_fired = sorted(name for name in universe if name not in fired)
    if not never_fired:
        return [], []

    window_days = (now - earliest).days
    return [left_behind("skills", f"Claude Code recorded no use of {len(never_fired)} skills "
                         f"in {window_days} days. Codex usage is unknown.",
                         count=len(never_fired), items=never_fired)], []


def agents_md_over_codex_limit_left_behind(config):
    behind = []
    for repo in config.get("repos", []):
        path = Path(repo.get("path", "")).expanduser()
        agents_md = path / "AGENTS.md"
        try:
            size = agents_md.stat().st_size
        except OSError:
            continue  # missing file is not a finding
        if size > CODEX_AGENTS_MD_LIMIT_BYTES:
            behind.append(left_behind(
                "agents-md-codex-limit",
                f"{repo.get('name', path.name)}: AGENTS.md is {size} bytes; Codex loads the first "
                f"{CODEX_AGENTS_MD_LIMIT_BYTES} and cuts the rest without a warning",
                items=[repo.get("name", path.name)]))
    return behind

# The rows about the PAID job live in collect_paid_jobs.py, which this module
# imports back so collect() below stays the one entry point. They moved out at the
# 500-line bound, along the seam the land gate kept finding: they are the rows whose
# claims are about the owner's money.
from collect_paid_jobs import (diagnose_not_run_left_behind,  # noqa: E402
                               diagnosis_failures_left_behind)


def _rows_after(path, marker_dt):
    count = 0
    with path.open(encoding="utf-8") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            ts_dt = _parse_ts(_json_obj(raw).get("ts"))
            if ts_dt is not None and ts_dt > marker_dt:
                count += 1
    return count


def dispatch_audit_left_behind(now):
    """Moved from collect_alerts.py (truth-03). An unreadable marker must not
    silence this row: a marker that cannot be read, is not a JSON object, or
    has a missing/unparsable `stamped_at` all count as one unreadable marker,
    reported as a row rather than dropped -- an unreadable row looked exactly
    like "nothing to do", which is the wrong default for a silent failure."""
    if not LAST_AGGREGATED.is_file() or not DISPATCH_AUDIT.is_file():
        return []
    try:
        raw = LAST_AGGREGATED.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raw = None
    marker_dt = _parse_ts(_json_obj(raw).get("stamped_at")) if raw is not None else None
    if marker_dt is None:
        return [left_behind(
            "dispatch-audit",
            f"{LAST_AGGREGATED} is unreadable — its 'stamped_at' date is missing or does not "
            "parse, so dispatch-audit rows since the last aggregation are not counted; "
            "running /routing-retro writes the marker again", fix_command="/routing-retro")]
    count = _rows_after(DISPATCH_AUDIT, marker_dt)
    if not count:
        return []
    return [left_behind("dispatch-audit",
                         f"{count} dispatch-audit row(s) since the last routing-retro aggregation",
                         count=count, fix_command="/routing-retro")]


def collect(config):
    behind = []
    alerts = []

    # The hook that writes this log is an optional module: with `modules_only`, a missing log is no fault.
    no_hook = config.get("modules_only") and not DEFAULT_USAGE_LOG.exists()
    unused, unused_alerts = ([], []) if no_hook else unused_skills_left_behind()
    behind += unused
    alerts += unused_alerts

    behind += agents_md_over_codex_limit_left_behind(config)
    behind += diagnosis_failures_left_behind()
    behind += diagnose_not_run_left_behind()
    behind += dispatch_audit_left_behind(datetime.now(timezone.utc))

    return {"left_behind": behind, "alerts": alerts}


if __name__ == "__main__":
    print(json.dumps(collect({"repos": []}), indent=2, ensure_ascii=False))
