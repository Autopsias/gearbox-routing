#!/usr/bin/env python3
"""governor-hook — PreToolUse(Bash): refuse a heavy command that skipped govrun.

WHY THIS EXISTS. `scripts/govrun.py` caps how many test workers run on this
machine at once, but it only governs jobs that go THROUGH it. A session that
types `pytest -n 8` directly gets the whole machine, which is the incident this
plan exists to stop. This hook is the enforcement half: it sees every Bash tool
call before it runs, and denies a heavy one that is not wrapped, naming the
exact fix so the session can re-issue it.

THE DECISION CONTRACT (docs, https://code.claude.com/docs/en/hooks, verified
2026-08-28). A deny is stdout JSON `hookSpecificOutput.permissionDecision:
"deny"` plus `permissionDecisionReason`, exit 0. An ALLOW here is deliberately
SILENT — exit 0 with no JSON — because a `"deny"`'s opposite, `"allow"`,
"bypasses the permission system entirely" and would auto-approve commands that
should still prompt. Staying silent lets the normal permission flow run.

WHY EVERYTHING SLOW IS OFF THE HOT PATH. The same docs: a command hook that
reaches its timeout "is canceled ... the hook renders no decision", and "don't
count on a stalled hook to act as a gate". A hook that stalls therefore DISARMS
enforcement silently — and it would stall under exactly the swap-thrash this
governor exists to prevent. So: no `sys.path` surgery, no import of govrun, and no
subprocess but the one below. The worker budget is an INLINED LITERAL below, and the only
filesystem read on the decision path is one small `config.json`.

A SMALL TEST WAITS ONLY FOR MEMORY. A pytest run without -n may skip
govrun while this Mac has LIGHT_NEEDS_GB free. Below that it is refused with the
same fix, so it waits in the queue: that day 202 runs of 7.7 hours ran beside the
queue and none in it. The measure is one `vm_stat` (about 10 ms, 2 s at most), only
for a command that leads with pytest; when it cannot be read, the run is allowed.

The ONE import that is not stdlib is `governor_parse`, the sibling this file's
command parsing was extracted into (this file had reached 545
lines against a 500-line ratchet, and the operator chose extraction over an
exceptions entry). It is a sibling in this same directory, imports only stdlib
and reads no file. MEASURED against a monolithic rebuild of the
same code, 40 paired subprocess runs: the split is 1.07 ms FASTER at the paired
median and inside the noise at p95 (see governor_parse's own docstring for why
the sign comes out that way). That is not the class of cost this paragraph
guards against; an unbounded stall is.

THREE ERROR RULES, which are not opposites:
  * config.json unreadable or unparseable is NOT an error. It means the mode is
    unknown, and an unknown mode falls back to the DEFAULT mode, `deny`.
  * `governor_parse` failing to import is NOT a fail-open. Without it this hook
    cannot tell `pytest -n 8` from `git status`, and that is PERMANENT and
    machine-wide until someone restores the file — the opposite of the
    single-command slip the rule below covers. It DENIES every Bash call, says
    why, names the file, and leaves `GOVRUN_BYPASS=1` as the way through. See
    `disarmed`.
  * Any OTHER exception fails OPEN (allow, exit 0) and leaves a trace in
    `<state dir>/hook-errors.log`. A crashing guard must never brick every Bash
    call on the machine; a silently disarmed one must still be visible to
    `govrun --status`, which prints the tail of that log.

WHERE THE COMMAND IS TAKEN APART. Not here, and no longer even in this file:
`governor_parse.py` beside it (except quoted heredoc bodies, which
`strip_quoted_heredocs` drops first). Quoting, grouping, operators and comments all
come from `shlex`, the stdlib's shell lexer, because a hand-written scanner
only knows the constructs someone already thought of and every one it misses is
a silent bypass. That module's `CommandText` is the whole delta from shlex.

COVERAGE BOUNDARY. This hook sees Bash TOOL calls only. It does NOT see
plan-execute's verify gates (they run `subprocess.run(shell=False)` from
verify.py, not through a tool), a human typing in Terminal, or a heavy command
hidden inside a wrapper script — or inside a QUOTED string, e.g.
`bash -c 'pytest -n 8'` — whose visible tokens are not `pytest`/`-n`. That is
the unavoidable price of the precision that lets `grep -rn 'docker build' .`
through. Those paths are governed by WRAPPING (s04), not by this hook.

The heavy command has to LEAD its segment, so a wrapper in front of it hides it
unless the wrapper is on the SHORT, EXPLICIT list in `governor_parse`'s
`TRANSPARENT`. The list is deliberately closed, not a general solution.
RESIDUAL GAP, for s04 to document: `bash -c …`, `sh -c …`, `xargs`, `sudo`,
`make test`, `npm run …`, `just`, `tox`, `stdbuf`, and any project script
that runs pytest or docker internally are all OPAQUE — the hook renders no
decision on them. A transparent wrapper's OWN flags are skipped (`nice -n 10
pytest -n 8` is seen since 2026-09-08; `timeout -s KILL 600 pytest -n 8` and
its DURATION since 2026-10-18), and env's `-S`,
which re-splits ONE quoted string into the command, is put back into words
(`env -S 'pytest -n 8'` is seen). `bash -c '…'` hands its string to a shell,
not to a word split, and stays opaque: that is where the closed list ends.

WIRING (settings.json, hooks.PreToolUse, matcher "Bash"):

    {"type": "command",
     "command": "p=…/governor-hook.py; [ -f \"$p\" ] || exit 0; in=$(cat);
                 <fast path: no pytest/py.test/docker in $in -> exit 0>;
                 printf '%s' \"$in\" | python3 \"$p\"; <non-zero -> exit 2>",
     "timeout": 15, "onFailure": "block"}     (verbatim: settings.json)

A hook TIMEOUT IS AN ALLOW unless `onFailure` is "block" — and,
with the Mac swapping, this hook outran its 5 s and an unwrapped `pytest -n 4`
ran. `"onFailure": "block"` makes a timeout a BLOCK (probed that day on Claude
Code 2.1.302). That is only affordable because of the FAST PATH in front of
Python: a payload that cannot spell `pytest`/`py.test`/`docker` (case-folded,
quotes and backslashes dropped, the same characters shlex removes) exits 0 in
the shell, so `git status` never waits on Python and never times out. Only a
heavy-LOOKING call pays for this file, and a slow verdict on it blocks.
Two consequences, both deliberate: a DISARMED hook now refuses only those
calls, and an over-deep `env -S` nest with no such word in it is allowed —
nothing heavy can hide in text that never spells it.
The timeout is 15 s, not 5: at load 54-75 an ALLOWED `govrun -- pytest` call
took up to 3.5 s here, and a block on a wrapped call is a false one.

The `[ -f "$p" ]` guard stays: a hook that is not installed must not break
Bash. What changed is the case where it IS installed and cannot
run — a syntax error, a missing sibling, no python3. That used to `exec` and
exit non-zero, and the docs (verified) say any non-zero code OTHER
than 2 is a NON-blocking error: "the action proceeds". So the wrapper no longer
execs; it reads the status and re-raises it as exit 2, which "blocks whether or
not you print JSON". Two independent layers now cover the same hole — this one,
and `disarmed` inside the hook — because the wrapper only exists in the
deployed settings.json and the hook is also run directly by `govrun --status`
and by the tests.

ANTIGRAVITY sends its `run_command` calls here too (~/.gemini/config/hooks.json, kept
by `gearbox deploy`: gearbox-classify.py). Its call holds `toolCall` and its deny is
`{"decision": "deny"}`. Probed on agy 1.6.5: a non-zero exit, a timeout and
an empty answer all let the command run.

Self-check: hooks/test_governor_hook.py, test_governor_parse.py, test_governor_agy.py
"""
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# The parsing half, extracted 2026-09-08 (see the docstring). The hook is run as
# a SCRIPT, so `sys.path[0]` is this directory and a plain import finds the
# sibling with no path surgery — verified from three working
# directories, and again from a deploy-shaped directory by
# test_governor_parse.py. The `try` is not defensiveness: an ImportError at
# module level would exit non-zero with ZERO bytes on stdout, and no JSON means
# no decision, which is a machine-wide SILENT ALLOW (measured).
# `fail_open` cannot catch this — it is defined further down this same module,
# so it does not exist yet when the import runs.
try:
    from governor_parse import (ENV_ASSIGNMENT, ENV_S_UNRESOLVED, docker_subcommand,
                                numprocesses, peel, pytest_args, segments)
except Exception as exc:  # noqa: BLE001 — a broken sibling is not only ImportError
    PARSE_IMPORT_ERROR = exc
else:
    PARSE_IMPORT_ERROR = None

# The per-slot worker budget, INLINED (see the module docstring: importing
# govrun would put an unbounded stall on the decision path). It must equal the
# `workers` in govrun_config.DEFAULT_SLOTS; `test_the_inlined_budget_matches_govrun`
# pins that, and `govrun --status` prints both and marks them AGREE/DIVERGED.
# CONTRACT with scripts/govrun_status.py: this must stay a module-level
# `SLOT_WORKERS = <int>` line — that file reads it back with a regex.
SLOT_WORKERS = 4

REMEDY = (
    "machine worker budget: run via `~/.claude/scripts/govrun --remote-ok --max-wait 0 "
    "<your command>` with run_in_background, and set this Bash call's timeout "
    "to 600000 — govrun may queue behind another job. Without --max-wait 0 an "
    "interactive job gives up after 120 s whatever the Bash timeout is: exit 75 "
    "means queue timeout, not a test failure."
)
OVER_BUDGET = (
    "machine worker budget: govrun reserves {budget} workers per slot, so a "
    "hardcoded `-n {asked}` overruns it even when wrapped. Use `-n auto` — "
    "govrun sets the worker count itself."
)
BYPASS_TOKEN = "GOVRUN_BYPASS=1"


DISARMED = (
    "governor-hook is DISARMED: its command parser `governor_parse.py` did not "
    "import ({detail}), so it cannot tell a heavy command from a harmless one. "
    "It refuses every Bash call rather than waving all of them through. FIX: "
    "restore hooks/governor_parse.py beside hooks/governor-hook.py — a normal "
    "`gearbox deploy` carries both, since ~/.claude is a clone of the repo. To "
    "run one command anyway, prefix it with "
) + BYPASS_TOKEN + "."

LIGHT = (
    "this Mac has {free:.1f} GB of free memory, too little for one more test beside "
    "the queue. Nothing ran. The queue starts it when there is memory: {remedy}"
)
LIGHT_NEEDS_GB = 2.5  # govrun_room: RESERVE_GB + GB_SINGLE; test_the_light_limit_and_the_measure_match_govrun pins it

LONG = (
    "this test run is long and AWS can take it, so it must not load this Mac. Nothing ran. Put "
    "`~/.claude/scripts/govrun --max-wait 0` before the same pytest command (no `timeout` in front of it), with "
    "run_in_background and this call's timeout at 600000. It goes to AWS at once; when AWS cannot take it, it "
    "waits in the queue here. Long means: {many} or more test files, or a folder in `long_runs` of "
    ".claude/cirun-targets.json. One to {few} files need no govrun. Tests that need this Mac: put GOVRUN_LOCAL=1 before govrun."
)
AGY_NOTE = (
    " In Antigravity there is no run_in_background and no timeout to set: use WaitMsBeforeAsync 500 and "
    "NotificationTimeoutSeconds 600. The command goes on in the background; wait for its result."
)
MANY_FILES = 5  # govrun_overflow.MANY_FILES; test_the_file_count_matches_govrun pins it

PYTEST_NAMES = {"pytest", "py.test"}


# --- state -------------------------------------------------------------------

def state_dir():
    """govrun's state dir. Never created here — this path only reads."""
    return Path(os.environ.get("GOVRUN_STATE_DIR")
                or Path.home() / ".machine-governor")


# --- quoted heredocs ---------------------------------------------------------

# A quoted-delimiter heredoc body (`<<'EOF'`, `<<"EOF"`) is DATA: bash runs no
# backtick or `$(…)` in it (probed), yet the lexer splits its
# backticks and newlines into commands, so a doc that MENTIONS `pytest -n 8` was
# refused (16 refusals in 10 sessions, 30 days to 2026-11-25). An UNQUOTED
# delimiter keeps its body: bash substitutes there. Two rules keep the strip from
# hiding a real command: the body ends at the FIRST delimiter line, never later
# than bash ends it, and an opener inside an open quote is not an opener.
_QUOTED_HEREDOC = re.compile(
    r"(?<!<)<<(?!<)-?[ \t]*(['\"])(\w+)\1[^\n]*\n(.*?)^[ \t]*\2[ \t]*$", re.S | re.M)


def _quote_open(text):
    """True when `text` ends inside a '…' or "…" string (an odd quote in a comment
    reads as open too, which keeps the body: the safe direction)."""
    quote, i = None, 0
    while i < len(text):
        c = text[i]
        if quote == "'":
            quote = None if c == "'" else quote
        elif c == "\\":
            i += 1
        elif c == quote:
            quote = None
        elif quote is None and c in "'\"":
            quote = c
        i += 1
    return quote is not None


# Text around an opener that this scan does not model ends all stripping: a
# comment (`# <<'X'`), an escape (`\<<'X'`), `$'…'`, `${…}`, a substitution, or
# any other `<<` (an unquoted heredoc's body can hold a quoted opener), before
# the opener OR after it on its line (`cat <<'A' <<B`). Fail closed.
_UNMODELED = re.compile(r"#|\\|\$[{'\"(]|`|<<")


def strip_quoted_heredocs(command):
    """`command` with each quoted-delimiter heredoc body and its end line removed."""
    out, at = [], 0
    for m in _QUOTED_HEREDOC.finditer(command):
        gap, tail = command[at:m.start()], command[m.end(2) + 1:m.start(3)]
        if _UNMODELED.search(gap + " " + tail) or _quote_open("".join(out) + gap) or _quote_open(tail):
            break  # keep this body and every later one
        out.append(command[at:m.start(3) - 1])  # the opener line; the end line's newline follows
        at = m.end()
    return "".join(out) + command[at:]


# --- decision ----------------------------------------------------------------

def heavy(segment, index, earlier=()):
    """`(what, workers)` if the command at `index` is a heavy job, else None.

    `workers` is an int, `"auto"`, or None (docker). BOTH patterns demand the
    real COMMAND TOKEN, never a token found anywhere in the segment: a looser
    test calls `grep -rn 'docker build' .` a build and `echo pytest -n 8` a test
    run, and refuses them with no way out.
    """
    if index is None:
        return None
    command = os.path.basename(segment[index])
    if command == "docker" and docker_subcommand(segment[index + 1:]) == "build":
        return "`docker build`", None
    if command in PYTEST_NAMES:
        workers = numprocesses(pytest_args(segment, index, earlier))
        if workers is not None and workers != 0:  # xdist -n 0 runs in one process
            return "`pytest` with -n/--numprocesses", workers
    return None


def free_gb():
    """Memory that a new process can take without a swap, or None (govrun_room.available_gb, without its import)."""
    if given := os.environ.get("GOVRUN_FREE_GB"):
        return float(given)
    try:
        out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=2, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    pages = re.findall(r"^Pages (?:free|inactive|speculative|purgeable):\s+(\d+)\.", out, re.M)
    size = re.search(r"page size of (\d+) bytes", out)
    return sum(map(int, pages)) * int(size[1]) / 2**30 if size and len(pages) == 4 else None


def light(segment, index):
    return index is not None and os.path.basename(segment[index]) in PYTEST_NAMES | {"pytest-m"}


def aws_takes(segment, index, earlier, cwd):
    """True when govrun would send this direct run to AWS at once. govrun_overflow.plan decides, so the rule has no copy
    here. Its import takes 0.1 s: a run of a few files, or in a repository without AWS, returns before it."""
    names = {}  # `W=/a/b; cd $W/api; pytest`: this check failed on it 13 times and 29
    for words in earlier:
        for word in words:
            word = re.sub(r"\$(\w+|\{\w+\})", lambda m: names.get(m[1].strip("{}"), m[0]), word)
            if ENV_ASSIGNMENT.match(word):
                name, _, value = word.partition("=")
                names[name] = value
        if words[0] == "cd" and len(words) == 2:
            cwd = os.path.join(cwd, os.path.expanduser(word))
    if not any((p / ".claude" / "cirun-targets.json").is_file() for p in (Path(cwd), *Path(cwd).parents)):
        return False
    start = next(i for i, word in enumerate(segment) if i == index or re.fullmatch(r"(python[\d.]*|uv)", os.path.basename(word)))
    cmd = []
    for word in segment[start:]:
        if word[:1] in "<>" or word[:2] in ("2>", "1>"):
            break
        cmd += sorted(str(p.relative_to(cwd)) for p in Path(cwd).glob(word)) if "*" in word and word[0] != "/" else [word]
    if 0 < sum(word.split("::")[0].endswith(".py") for word in cmd) < MANY_FILES:
        return False
    sys.path.append(str(Path(__file__).resolve().parent.parent / "scripts"))
    from govrun_overflow import LOCAL_ENV, plan
    if any(word.split("=")[0] in (*LOCAL_ENV, "GOVRUN_LOCAL") for words in (*earlier, segment[:start]) for word in words if "=" in word):
        return False
    os.chdir(cwd)
    job = plan(cmd, "interactive", False, {})
    return job is not None and job.long_run


def decide(command, cwd="."):
    """`("deny", reason)`, `("bypass", command)`, or None to stay silent."""
    segs = segments(strip_quoted_heredocs(command))
    if not segs:
        return None
    if segs[0][0] == BYPASS_TOKEN:
        return "bypass", command
    for position, segment in enumerate(segs):
        if segment == [ENV_S_UNRESOLVED]:
            return "deny", ("`env -S` nested too deep to resolve; refusing "
                            f"(fail closed, not an opaque allow). {REMEDY}")
        index, govrun_leads = peel(segment)
        hit = heavy(segment, index, segs[:position])
        if hit is None:
            if light(segment, index) and not govrun_leads:
                if (free := free_gb()) is not None and free < LIGHT_NEEDS_GB:
                    return "deny", LIGHT.format(free=free, remedy=REMEDY)
                try:
                    if aws_takes(segment, index, segs[:position], cwd):
                        return "deny", LONG.format(many=MANY_FILES, few=MANY_FILES - 1)
                except Exception as exc:  # noqa: BLE001 — only this check fails open; the next segment is still checked
                    fail_open(exc)
            continue
        what, workers = hit
        if not govrun_leads:
            return "deny", f"{what} is a heavy job and is not wrapped. {REMEDY}"
        if isinstance(workers, int) and workers > SLOT_WORKERS:
            return "deny", OVER_BUDGET.format(budget=SLOT_WORKERS, asked=workers)
    return None


def hook_mode():
    """`"deny"` (the default) or `"warn"`, from `<state dir>/config.json`.

    A file we cannot read or parse is not an error — it leaves the mode UNKNOWN,
    and an unknown mode falls back to the default. Only read/parse failures are
    swallowed here; anything else propagates to the fail-open handler.
    """
    try:
        config = json.loads((state_dir() / "config.json").read_text())
    except (OSError, ValueError):
        return "deny"
    if isinstance(config, dict) and config.get("hook_mode") == "warn":
        return "warn"
    return "deny"


# --- output ------------------------------------------------------------------

def emit(payload):
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def deny(reason, agy=False):
    emit({"decision": "deny", "reason": reason + AGY_NOTE} if agy else
         {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                 "permissionDecision": "deny",
                                 "permissionDecisionReason": reason}})


def warn(reason):
    """Burn-in mode: allow, but say the same thing a deny would have said.

    `systemMessage` is a TOP-LEVEL universal field (docs, verified);
    inside `hookSpecificOutput` it is an unknown key and the operator sees
    nothing. stderr is kept only as a debug-log breadcrumb — the same docs say
    an exit-0 hook's stderr never reaches the transcript, so it is not the
    channel that carries the warning.
    """
    message = f"governor (warn mode, would DENY): {reason}"
    emit({"systemMessage": message})
    print(f"governor-hook: {message}", file=sys.stderr)


def log(line):
    """Append to the log `govrun --status` tails. Never raises."""
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    try:
        path = state_dir()
        path.mkdir(parents=True, exist_ok=True)
        with open(path / "hook-errors.log", "a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {line}\n")
    except Exception:  # noqa: BLE001 — fail open: a full disk must not turn the log into a crash
        pass


def fail_open(exc):
    """Allow, and leave a trace. An invisible fail-open is indistinguishable
    from a healthy hook, which is how enforcement dies unnoticed."""
    detail = f"fail-open {type(exc).__name__}: {exc}"
    print(f"governor-hook: {detail}", file=sys.stderr)
    log(detail)


# --- entry point -------------------------------------------------------------

def read_command(raw):
    """The Bash command in this hook payload, or None if it isn't one; then its folder, and if Antigravity sent it."""
    event = json.loads(raw or "{}")
    if not isinstance(event, dict):
        return None, ".", False
    call = event.get("toolCall")
    if agy := isinstance(call, dict):
        shell, args, key = call.get("name") == "run_command", call.get("args"), "CommandLine"
    else:
        shell, args, key = event.get("tool_name") == "Bash", event.get("tool_input"), "command"
    command = args.get(key) if shell and isinstance(args, dict) else None
    if not isinstance(command, str) or not command.strip():
        command = None
    return command, event.get("cwd") or ".", agy


def disarmed(command, agy=False):
    """Refuse, loudly, because the parser is gone. See the docstring's three
    error rules: this is the one failure that is permanent and machine-wide, so
    it is the one that denies instead of failing open. `GOVRUN_BYPASS=1` is
    still honoured — recognising a literal prefix needs no parser, and a guard
    with no way out is a guard someone deletes."""
    detail = f"{type(PARSE_IMPORT_ERROR).__name__}: {PARSE_IMPORT_ERROR}"
    log(f"DISARMED governor_parse did not import - {detail}")
    if command.lstrip().startswith(BYPASS_TOKEN):
        print(f"governor-hook: DISARMED ({detail}) but {BYPASS_TOKEN} leads the "
              "command - allowing it", file=sys.stderr)
        return 0
    print(f"governor-hook: DISARMED - {detail}", file=sys.stderr)
    deny(DISARMED.format(detail=detail), agy)
    return 0


def main():
    try:
        command, cwd, agy = read_command(sys.stdin.read())
        if command is None:
            return 0
        if PARSE_IMPORT_ERROR is not None:
            return disarmed(command, agy)
        verdict = decide(command, cwd)
        if verdict is None:
            return 0
        action, reason = verdict
        if action == "bypass":
            log(f"bypass {BYPASS_TOKEN}: {reason}")
            print(f"governor-hook: {BYPASS_TOKEN} — heavy-command check skipped",
                  file=sys.stderr)
            return 0
        if hook_mode() == "warn":
            warn(reason)
            return 0
        deny(reason, agy)
    except Exception as exc:  # noqa: BLE001 — deliberate: see fail_open
        fail_open(exc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
