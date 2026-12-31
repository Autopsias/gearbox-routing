"""Alerts + left-behind collector for the fleet snapshot (plan first-mate-fleet-dashboard, col-04).

Gathers every alert the harness already knows how to raise, plus the things
quietly left behind, into snapshot.alerts and snapshot.left_behind. Every
source is READ-ONLY except the job governor's own state/lock bookkeeping and
the mktemp files `gearbox drift` removes on exit — that tool's bookkeeping,
not ours. Each command runs with a timeout and the inherited environment
plus PYTHONDONTWRITEBYTECODE=1 (no .pyc caches written into a repo we only
inspect) and GIT_OPTIONAL_LOCKS=0 (no index refresh of a tree in use).

Contract: "empty output = healthy" for brain and the routing-cadence check is
THEIR convention, honoured rather than re-derived. Those two have no further
structure to demand — for them an empty answer IS a complete one. A source
that cannot run, or that answers only partly, alerts instead: a check that
passes on nothing is not a check.

Three shared judgements, and no per-source copy of any of them. _CmdFailed:
did the command fail. _Ok.parsed: did a source with a FORMAT hand back a
COMPLETE answer — output that merely looks familiar is not one, so a source
declares the lines its parser consumes and a missing line is an alert, never
health. _Ok.fold: what a successful run's stderr means — it is TEXT, folded
into the alert, never treated as failure and never dropped.
"""

import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
CMD_TIMEOUT_S = 10
SLOW_CMD_TIMEOUT_S = 45  # brain and git status took 8 to 11 s on a busy Mac: 10 s gave false alerts
DRIFT_TIMEOUT_S = 120  # drift took 26 to 33 s at load 70, most of it `git status` on ~/.claude
SLOT_STUCK_S = 3600  # govrun ends a test run after 20 to 45 minutes; a slot held for longer is stuck
STALE_LOOKBACK_DAYS = 7
GEARBOX = str(Path.home() / ".claude" / "scripts" / "gearbox")
MISROUTES = Path.home() / ".claude" / "evals" / "routing" / "MISROUTES.md"
CLAUDE_DIR = Path.home() / ".claude"

# gearbox drift's own --text section headers (scripts/gearbox-classify.py emit()).
# Order matters: LIVE-STATE/new must be checked before LIVE-STATE (prefix).
MAIN_CLASS_LABELS = (
    ("TRIAGE", "triage_untracked"),
    ("LIVE-STATE/new", "live_untracked"),
    ("LIVE-STATE", "live_state"),
    ("MACHINE-CHURN", "churn"),
    ("HARNESS-CODE", "harness"),
)
# Classes `gearbox harvest` stages (scripts/gearbox do_harvest, non-routine mode).
HARVEST_STAGES = {"churn", "live_state", "live_untracked", "harness"}
# gearbox-codex.py's drift `kind`s, matched by a substring of their --text label.
CODEX_KIND_SUBSTRINGS = (
    ("modified", "edited in the deploy target"),
    ("unstamped", "provenance cannot be established"),
    ("extra", "present in the target, not rendered by the source"),
)

# The lines each formatted source's PARSER consumes, verified against a real run
# of both commands (govrun_status.cmd_status; gearbox do_drift ->
# gearbox-classify emit + gearbox-codex report). _Ok.parsed refuses to call a
# parser until every one is present: a truncated report is an incomplete answer.
GOVRUN_REQUIRED = (
    ("the `govrun status` header", re.compile(r"^govrun status$", re.M)),
    ("a `slot <name> workers= classes=` line", re.compile(r"^slot \S+ workers=\d+ classes=\S+ \S", re.M)),
    ("the `enforcement:` verdict", re.compile(r"^enforcement:\s*\S", re.M)),
)
DRIFT_REQUIRED = (
    ("the `gearbox drift @` header", re.compile(r"^gearbox drift @", re.M)),
    ("the main-tree verdict (a class header, or `clean — nothing to classify`)",
     re.compile(r"^(?:HARNESS-CODE|MACHINE-CHURN|LIVE-STATE|TRIAGE|clean — nothing to classify)", re.M)),
    # KNOWN, ACCEPTED GAP (s02b): this matches the section HEADING, so a
    # drift report cut off right after it (heading present, content missing) is read
    # as healthy. Follow-up: require content under each declared section, not headings.
    ("the `codex render target:` verdict", re.compile(r"^codex render target:", re.M)),
)


def _env():
    return {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "GIT_OPTIONAL_LOCKS": "0"}


def _run(cmd, cwd=None, timeout=None):
    """-> CompletedProcess, or None on timeout/OS failure (never raises)."""
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                               timeout=timeout or CMD_TIMEOUT_S, env=_env())
    except (subprocess.TimeoutExpired, OSError):
        return None


class _CmdFailed(Exception):
    """Raised by _run_checked for a timeout, an OS failure to start, or a
    nonzero exit. A caller only ever parses stdout it already knows came from
    a real success; recognisable-looking text never cancels a nonzero exit."""

    def __init__(self, timed_out, returncode, detail):
        self.timed_out = timed_out
        self.returncode = returncode
        self.detail = detail  # folded stdout+stderr tail, "" if both empty
        super().__init__(detail or f"exit {returncode}")


class _Ok:
    """A run that did NOT fail — the other half of the one command contract.

    _CmdFailed answers "did this command fail"; this answers "it succeeded, now
    what do I do with its output" — and answers it HERE, because the per-caller
    versions are the ones that went wrong, once per review round. .parsed asks
    whether the output is a COMPLETE answer, .fold asks what stderr means; no
    caller judges .out's shape or reads .note for itself.

    `gearbox drift` is the documented exception on the EXIT CODE alone (it
    returns 1 to report real drift), so it builds its _Ok from the raw run.
    Everything else about its output is decided here, like everyone else's.
    """

    def __init__(self, proc):
        self.out = proc.stdout or ""
        self.note = (proc.stderr or "").strip()
        self.code = proc.returncode

    def parsed(self, required, parse, source, fix_command):
        """The ONLY route from a formatted source's stdout to its alerts.

        Recognising a format is not receiving a complete answer — an exit 0
        with a familiar header proves the command started, not that it
        finished. So `parse` is not called until every line in `required` is
        present; one missing line makes the run UNPARSEABLE, which raises an
        alert. A dashboard that cannot read a source says so; it never reports
        the source healthy because the half it did read looked fine.
        """
        missing = [label for label, pattern in required if not pattern.search(self.out)]
        if not missing:
            return parse()
        return [alert(source, "act",
                      f"{source} output is INCOMPLETE, so its health is UNKNOWN — missing "
                      f"{'; '.join(missing)}. It exited {self.code} and printed: "
                      f"{self.out.strip()[-300:] or '(nothing)'}", fix_command)]

    def fold(self, found, source, fix_command=None):
        """The caller's alerts, with this run's stderr folded into them. Found
        nothing and stderr said something = NOT healthy, so the stderr becomes
        an alert of its own; found something = it rides on the first alert."""
        if not self.note:
            return found
        if not found:
            return [alert(source, "warn",
                          f"{source} exited 0 but wrote to stderr: {self.note}", fix_command)]
        return [{**found[0], "text": f"{found[0]['text']}\n{self.note}"}, *found[1:]]


def _run_checked(cmd, cwd=None, timeout=None):
    """-> _Ok for a zero exit. Raises _CmdFailed otherwise."""
    r = _run(cmd, cwd=cwd, timeout=timeout)
    if r is None:
        raise _CmdFailed(True, None, "")
    if r.returncode != 0:
        raise _CmdFailed(False, r.returncode, (r.stdout + r.stderr).strip()[-300:])
    return _Ok(r)


def _json_obj(text):
    """json.loads -> the object, or {} for anything that is not one. Three call
    sites caught JSONDecodeError and then called .get() on the result, so a row
    of `null`, `[]` or `12` raised AttributeError and took the whole collector
    down. Guard the parse AND the type, once."""
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def alert(source, severity, text, fix_command=None):
    return {"source": source, "severity": severity, "text": text, "fix_command": fix_command}


def left_behind(source, text, count=None, items=None, fix_command=None):
    rec = {"source": source, "text": text}
    if count is not None:
        rec["count"] = count
    if items is not None:
        rec["items"] = items
    if fix_command is not None:
        rec["fix_command"] = fix_command
    return rec


# --- 1. brain alerts --one-line -------------------------------------------
def brain_alerts():
    binary = None
    for candidate in (os.environ.get("PATH") or "").split(os.pathsep):
        p = Path(candidate) / "brain"
        if p.is_file() and os.access(p, os.X_OK):
            binary = str(p)
            break
    if binary is None:
        return []  # no `brain` tool on this machine
    try:
        ok = _run_checked([binary, "alerts", "--one-line"], timeout=SLOW_CMD_TIMEOUT_S)
    except _CmdFailed as e:
        if e.timed_out:
            text = "vault health is UNKNOWN — `brain alerts --one-line` timed out or would not run"
        else:
            text = f"vault health is UNKNOWN — `brain alerts` failed: {e.detail or f'exit {e.returncode}'}"
        return [alert("brain", "act", text, "brain alerts --one-line")]
    banner = ok.out.strip()
    # empty banner = healthy, your-vault-alerts.sh's own contract. stderr is _Ok's call.
    found = [alert("brain", "warn", banner, "brain alerts --one-line")] if banner else []
    return ok.fold(found, "brain", "brain alerts --one-line")


# --- 2. hooks/routing-cadence-check.py ------------------------------------
def _cadence_text(out):
    """Its last stdout line is a hook JSON payload; anything else is plain text."""
    return _json_obj(out.rstrip().split("\n")[-1]).get("systemMessage") or out


def routing_cadence_alerts():
    script = REPO_ROOT / "hooks" / "routing-cadence-check.py"
    if not script.is_file():
        return [alert("routing-cadence", "act",
                       f"routing-cadence-check.py not found at {script}", None)]
    try:
        ok = _run_checked([sys.executable, str(script)], cwd=str(REPO_ROOT))
    except _CmdFailed as e:
        text = ("routing-cadence-check.py timed out or would not run" if e.timed_out
                 else f"routing-cadence-check.py failed: {e.detail or f'exit {e.returncode}'}")
        return [alert("routing-cadence", "act", text, f"python3 {shlex.quote(str(script))}")]
    out = ok.out.strip()
    # silent stdout = no nudge due, its own documented contract. stderr is _Ok's call.
    found = [alert("routing-cadence", "warn", _cadence_text(out), "/routing-retro")] if out else []
    return ok.fold(found, "routing-cadence", "/routing-retro")


# --- 3. ~/.claude/scripts/gearbox drift -----------------------------------
def _main_class_alert(key, count, header):
    if key == "triage_untracked":
        return alert("gearbox-drift", "warn",
                      f"{count} untracked path(s) outside every known surface, not staged: {header}",
                      "gearbox drift  # then for each named path: git -C ~/.claude add -- <path>, "
                      "or add an ignore rule for it")
    if key in HARVEST_STAGES:
        severity = "act" if key == "harness" else "info"
        return alert("gearbox-drift", severity, f"{count} path(s) dirty ({header})", "gearbox harvest")
    return alert("gearbox-drift", "act", f"{count} path(s) dirty ({header})",
                 f"gearbox drift  # class {key}")


def _codex_kind_alert(kind, count, header):
    if kind == "extra":
        fix = ("gearbox harvest  # stages them, but drift keeps reporting them until you also: "
               "add the file's entry to the render manifest (skills/<port>/codex/manifest.toml's "
               "render list), or remove it from ~/.codex/skills")
    else:
        fix = "gearbox harvest"
    return alert("gearbox-drift", "act", f"codex render target: {count} file(s) {kind} ({header})", fix)


def _parse_main_classes(main_text):
    """Main-tree section of `gearbox drift` -> one alert per class header present."""
    found = []
    for line in main_text.splitlines():
        stripped = line.strip()
        for prefix, key in MAIN_CLASS_LABELS:
            if stripped.startswith(prefix):
                m = re.search(r":\s*(\d+)\s*$", stripped)
                if m:
                    found.append(_main_class_alert(key, int(m.group(1)), stripped))
                else:  # a dirty class whose count we cannot read is still dirt
                    found.append(alert("gearbox-drift", "act",
                                       f"gearbox drift class line this collector could not read: {stripped}",
                                       "~/.claude/scripts/gearbox drift"))
                break
    return found


def _parse_codex_classes(codex_text):
    """Codex render-target section of `gearbox drift` -> one alert per blocking kind."""
    found = []
    if not codex_text or "clean — every rendered file matches its source" in codex_text:
        return found
    for line in codex_text.splitlines():
        stripped = line.strip()
        if not (line.startswith("  ") and not line.startswith("   ")):
            continue
        m = re.match(r"^(.*):\s*(\d+)$", stripped)
        if not m:
            continue
        label, count = m.group(1), int(m.group(2))
        kind = next((k for k, sub in CODEX_KIND_SUBSTRINGS if sub in label), None)
        if kind:
            found.append(_codex_kind_alert(kind, count, stripped))
        else:  # a kind this mapping does not name (stale, missing, a later one)
            found.append(alert("gearbox-drift", "act",
                               f"codex render target: {count} file(s) in a class this collector "
                               f"does not map ({stripped})", f"gearbox drift  # codex class: {label}"))
    return found


def _drift_alerts(out, returncode):
    """Alerts from a drift report _Ok.parsed has already attested COMPLETE.

    Reached only with both verdict sections present, so an empty parse means
    both said clean, not that the report stopped early — which is what the exit
    code used to stand in for, badly. The exit code is the one thing that is NOT
    a failure signal here (drift returns 1 to report real classified dirt, see
    do_drift in ~/.claude/scripts/gearbox), so parsed dirt stands on its own and
    an exit 1 that named no class is a disagreement worth an alert. stdout ONLY:
    whether stderr matters is _Ok.fold's call, as for the other four sources.
    """
    main_text, _, codex_text = out.partition("codex render target:")
    found = _parse_main_classes(main_text) + _parse_codex_classes(codex_text)
    if found or returncode == 0:
        return found
    detail = out.strip()[-300:]
    return [alert("gearbox-drift", "act",
                   f"gearbox drift exited {returncode} but named no dirty class"
                   + (f": {detail}" if detail else ""), "~/.claude/scripts/gearbox drift")]


def gearbox_drift_alerts():
    fix = "~/.claude/scripts/gearbox drift"
    if not Path(GEARBOX).is_file():
        return [alert("gearbox-drift", "act", f"{GEARBOX} not found", None)]
    r = _run([GEARBOX, "drift"], timeout=DRIFT_TIMEOUT_S)
    if r is None:
        return [alert("gearbox-drift", "act", "gearbox drift timed out or would not run", fix)]
    # Built from the raw run: a nonzero exit is this source's documented way of
    # reporting real drift, so _run_checked's failure judgement does not apply.
    # Its OUTPUT still has to be a complete report before anything is parsed.
    ok = _Ok(r)
    found = ok.parsed(DRIFT_REQUIRED, lambda: _drift_alerts(ok.out, r.returncode),
                      "gearbox-drift", fix)
    return ok.fold(found, "gearbox-drift", fix)


# --- 4. scripts/govrun.py --status ----------------------------------------
def _at_work(state):
    """True for a slot whose living holder took it less than SLOT_STUCK_S ago: a normal test run."""
    m = re.match(r"HELD pid=\d+ alive .*?\bsince=(\S+)", state)
    since = _parse_ts(m.group(1)) if m else None
    return since is not None and (datetime.now(timezone.utc) - since).total_seconds() < SLOT_STUCK_S


def _govrun_status_alerts(out, fix):
    """Recognised `govrun --status` stdout -> one alert per slot that is neither FREE nor at work,
    and one per disarmed enforcement. stdout only; stderr is _Ok.fold's call."""
    found = []
    for line in out.splitlines():
        m = re.match(r"^slot (\S+) workers=(\d+) classes=(\S+) (.*)$", line)
        if m and not m.group(4).startswith("FREE") and not _at_work(m.group(4)):
            held = m.group(4).startswith("HELD")
            what = "is blocked" if held else "reports a state this page does not know"
            found.append(alert("govrun", "act" if held else "warn",
                                f"govrun slot {m.group(1)} {what}: {m.group(4)}",
                                f"{fix}  # {'investigate the holder' if held else 'read the slot line'}"))
        status = line[len("enforcement:"):].strip() if line.startswith("enforcement:") else ""
        if status.startswith("DISARMED"):
            found.append(alert("govrun", "act", f"job governor enforcement is {status}",
                                f"{fix}  # see hook: wired=/exists=/executable= for what is missing"))
    return found


def govrun_alerts():
    script = REPO_ROOT / "scripts" / "govrun.py"
    if not script.is_file():
        return [alert("govrun", "act", f"{script} not found", None)]
    fix = f"python3 {shlex.quote(str(script))} --status"
    try:
        ok = _run_checked([sys.executable, str(script), "--status"], cwd=str(REPO_ROOT))
    except _CmdFailed as e:
        return [alert("govrun", "act", "govrun --status is UNKNOWN — it timed out or would not run"
                      if e.timed_out else f"govrun --status is UNKNOWN — it exited "
                      f"{e.returncode}: {e.detail or 'no output'}", fix)]
    # A real success, and every line the parser below reads is present — the
    # header alone proved only that the command STARTED. fold still has the
    # last word on the run as a whole.
    found = ok.parsed(GOVRUN_REQUIRED, lambda: _govrun_status_alerts(ok.out, fix), "govrun", fix)
    return ok.fold(found, "govrun", fix)


# --- 5. left behind -------------------------------------------------------
def stale_plans_left_behind(snapshot_plans):
    stale = [p for p in snapshot_plans if p.get("stale")]
    if not stale:
        return []
    items = [f"{p['repo']}/{p['plan']}" for p in stale]
    return [left_behind("stale-plans",
                         f"{len(stale)} active plan(s) have not run in over 14 days",
                         count=len(stale), items=items)]


def memory_notes_left_behind():
    # --untracked-files=all: a wholly-untracked directory otherwise collapses to
    # one "?? projects/" line and every note inside it goes uncounted.
    # The pathspec keeps git out of the rest of ~/.claude, which is most of the walk.
    try:
        ok = _run_checked(["git", "-C", str(CLAUDE_DIR), "status", "--porcelain", "--untracked-files=all",
                           "--", ":(glob)projects/*/memory/**"], timeout=SLOW_CMD_TIMEOUT_S)
    except _CmdFailed as e:
        detail = "git status timed out" if e.timed_out else (e.detail or f"exit {e.returncode}")
        return [], [alert("collector", "act", f"could not check untracked memory notes: {detail}", None)]
    names = []
    for line in ok.out.splitlines():
        if line.startswith("?? "):
            path = line[3:].strip()
            if re.match(r"^projects/[^/]+/memory/", path):
                names.append(path)
    behind = [left_behind("memory-notes", f"{len(names)} untracked memory note(s) not yet harvested",
                           count=len(names), items=names, fix_command="gearbox harvest")] if names else []
    # A left_behind, not an alert — so fold gets an empty alert list, and a
    # warning `git status` wrote on a zero exit still becomes an alert.
    return behind, ok.fold([], "memory-notes", "gearbox harvest")


def _entry_age_days(date_str, now):
    try:
        d = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (now - d).total_seconds() / 86400


def misroutes_left_behind(now):
    if not MISROUTES.is_file():
        return []
    lines = []
    for raw in MISROUTES.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^[#\-\s]*(\d{4}-\d{2}-\d{2})", raw)
        if not m:
            continue
        age = _entry_age_days(m.group(1), now)
        if age is not None and 0 <= age <= STALE_LOOKBACK_DAYS:
            lines.append(raw.strip().lstrip("#- ").strip())
    if not lines:
        return []
    return [left_behind("misroutes", f"{len(lines)} MISROUTES.md entr{'y' if len(lines) == 1 else 'ies'} "
                         f"in the last {STALE_LOOKBACK_DAYS} days", count=len(lines), items=lines)]


def _parse_ts(value):
    """ISO 8601 (Z or offset) -> an aware UTC datetime, or None if unparsable.
    A naive result is stamped UTC: comparing aware and naive raises TypeError,
    and a bad row must be skipped, never crash the whole collector."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _not_installed(config):
    """The names of the parts that this computer does not have, when `modules_only` says that it has only some
    modules of Gearbox. Without that key a missing part is a fault, and each source below reports it."""
    if not config.get("modules_only"):
        return set()
    parts = {"routing-cadence": REPO_ROOT / "hooks" / "routing-cadence-check.py", "gearbox-drift": Path(GEARBOX),
             "govrun": REPO_ROOT / "scripts" / "govrun.py", "memory-notes": CLAUDE_DIR / ".git"}
    return {name for name, path in parts.items() if not path.exists()}


def collect(config):
    """-> {alerts, left_behind} (a partial snapshot)."""
    from collect_failed_jobs import failed_job_alerts
    from collect_live_probes import live_probe_alerts

    now = datetime.now(timezone.utc)
    alerts = []
    alerts += brain_alerts()
    absent = _not_installed(config)
    alerts += [] if "routing-cadence" in absent else routing_cadence_alerts()
    alerts += [] if "gearbox-drift" in absent else gearbox_drift_alerts()
    # The hook of the queue is an optional step of its module: "no hook file" is no fault there.
    alerts += [a for a in ([] if "govrun" in absent else govrun_alerts())
               if not (config.get("modules_only") and "DISARMED (no hook file" in a["text"])]
    alerts += live_probe_alerts(config, now=now)
    alerts += failed_job_alerts(config)

    behind = []
    behind += stale_plans_left_behind(config.get("snapshot", {}).get("plans", []))
    notes, notes_alerts = ([], []) if "memory-notes" in absent else memory_notes_left_behind()
    behind += notes
    alerts += notes_alerts
    behind += misroutes_left_behind(now)

    return {"alerts": alerts, "left_behind": behind}


if __name__ == "__main__":
    print(json.dumps(collect({"snapshot": {"plans": []}}), indent=2, ensure_ascii=False))
