#!/usr/bin/env python3
"""git-tree-guard — PreToolUse(Bash): refuse a tree-wide destructive git command
while the working tree carries tracked modifications.

WHY THIS EXISTS. Testing whether a commit could be reverted, a session ran
`git revert --no-commit <sha>` (which writes conflict markers — it is NOT a dry
run), then cleaned up with `git revert --abort ; git reset -q --hard HEAD`. The
reset discarded EVERY tracked modification in the repo, including files that
were already dirty when the session opened and that it did not create. Unstaged
edits never enter the object database, so nothing could bring them back.

`rules/git-safety.md` already forbids deleting pre-existing work you did not
create. That rule is prose, and prose did not stop the command. This hook is the
mechanical half.

WHAT IT BLOCKS: only commands that discard tracked modifications tree-wide, and
only when such modifications actually exist. A clean tree is never blocked, so a
`git reset --hard` after a commit — the ordinary safe case — passes untouched.
Path-scoped forms (`git checkout -- some/file`) are never blocked: scoping is the
fix this hook is steering toward.

CHEAPNESS: the regex runs first and matches nothing on the overwhelming majority
of Bash calls; `git status` is spawned ONLY on a match. The common path is Python
startup and one regex.

KNOWN LIMIT, deliberate: this reads the command TEXT with regexes, so it is a
seatbelt against the careless form, not a sandbox. A git invocation assembled
from shell variables, or reached through an alias or a script file, is not seen.
That is acceptable — the incident this exists for was a plainly-written command,
and a guard cheap enough to run on every Bash call cannot also be a shell parser.
In short: this guard blocks known command shapes only. It is a best-effort safety
net, not a security boundary, and a differently written command can get past it.

FAIL CLOSED (GRD-01). The settings.json entry wraps this file in a shell fast path
and sets "onFailure": "block". The shell reads stdin once; when the payload text,
with quotes and backslashes removed, holds no `git` (case-insensitive) and the raw
text holds no backslash-u (a JSON escape can spell a letter), it exits 0 and Python
never starts. Otherwise it pipes the saved payload here. Exit 0 allows,
exit 2 passes this guard's own refusal through, every other code (crash, missing
python3, a hook timeout) refuses with one line saying the GUARD failed and that
the same command can be tried again.
Paths that still ALLOW: a missing guard file (as on every other hook entry), a
payload that does not parse, a directory that is not a repository, and a
`git status` that ends with an error inside the guard.
Timeouts: each `git status` in here gets 10 s and the hook 60 s. A `git status`
that does not answer in time refuses: nobody knows what the command would discard.
A missing python3 refuses every command with `git` in its text until python3 is
back or the entry is removed by hand.
RECOVERY if the guard refuses every git command: hooks act only on agent-session
tool calls, so the owner reverts the commit in his own terminal and runs
`gearbox deploy`. There is deliberately no switch that bypasses a wrapper
failure: a switch an agent session can reach is a way around it. The
GEARBOX_ALLOW_DIRTY_RESET switch below skips only this guard's dirty-tree check.
Known limit of the fast path (accepted by the owner 2026-11-13): a git command hidden from the text (a variable, an
alias, a script file, a backslash-newline split, ANSI-C quoting) passes it, as it passes the regex.

Escape hatch, for when the discard is genuinely intended:
    GEARBOX_ALLOW_DIRTY_RESET=1 <command>

Wired from settings.json hooks.PreToolUse matcher "Bash".
Self-check: hooks/test_git_tree_guard.py
"""

import json
import os
import re
import subprocess
import sys

# A command POSITION: start of string, or after a separator. Keeps the pattern
# from firing on the same words quoted inside an echo/grep/heredoc body.
_POS = r"(?:^|[\n;&|]|&&|\|\|)\s*"
# `git -C <path>`, `-c k=v`, `--no-pager` ... any number of options, with or
# without their own argument, between `git` and the subcommand.
_OPTS = r"(?:-\S+(?:\s+[^\s-]\S*)?\s+)*"

# Each entry: (regex, short name). `git reset --hard` is the one that caused the
# incident; the others discard tracked modifications the same way.
PATTERNS = [
    (re.compile(_POS + r"git\s+" + _OPTS + r"reset\s+(?:[^\n;&|]*\s)?--hard\b"),
     "git reset --hard"),
    (re.compile(_POS + r"git\s+" + _OPTS + r"checkout\s+(?:--\s+)?\.(?:\s|$)"),
     "git checkout ."),
    (re.compile(_POS + r"git\s+" + _OPTS + r"restore\s+(?:[^\n;&|]*\s)?\.(?:\s|$)"),
     "git restore ."),
    (re.compile(_POS + r"git\s+" + _OPTS + r"clean\s+[^\n;&|]*-\S*f"),
     "git clean -f"),
]


# The opener may carry more of the command after the delimiter — `<<'EOF' 2>&1 |
# tail -2` is ordinary. Requiring a newline immediately after it left the body
# unstripped, and the guard refused a `git commit` whose MESSAGE described the
# command (observed live).
_HEREDOC = re.compile(r"<<-?\s*[\"']?(\w+)[\"']?[^\n]*\n(.*?)^\s*\1\s*$",
                      re.S | re.M)


def strip_heredocs(command):
    """A heredoc body is DATA the command writes, not a command line. Documenting
    `git reset --hard` in a file must never trip the guard — a guard that fires on
    prose gets switched off, and then it protects nothing."""
    return _HEREDOC.sub(lambda m: m.group(0).split("\n", 1)[0] + "\n", command)


_OPT_OUT = re.compile(_POS + r"GEARBOX_ALLOW_DIRTY_RESET=\S*\s+(?=\S)")
# `bash -c '<payload>'` — the payload is a command line, so it is scanned too.
_WRAPPED = re.compile(r"(?:ba|z|k)?sh\s+-c\s+(['\"])(.*?)\1", re.S)


def opted_out(command):
    """The escape hatch counts only as a real environment-assignment PREFIX to a
    command, or as an actual exported variable — never as the token appearing
    anywhere in the text, which `echo GEARBOX_ALLOW_DIRTY_RESET=1 && git reset
    --hard` would have satisfied."""
    if os.environ.get("GEARBOX_ALLOW_DIRTY_RESET"):
        return True
    return bool(_OPT_OUT.search(command))


def matched(command):
    command = strip_heredocs(command)
    for _, payload in _WRAPPED.findall(command):
        for rx, name in PATTERNS:
            if rx.search("\n" + payload):
                return name
    for rx, name in PATTERNS:
        if rx.search(command):
            return name
    return None


_CD = re.compile(_POS + r"cd\s+(?:--\s+)?([^\s;&|]+)")
_GIT_C = re.compile(r"git\s+(?:-\S+\s+)*-C\s+([^\s;&|]+)")


_CD_IN = re.compile(r"(?:^|[\n;&|(])\s*cd\s+(?:--\s+)?([^\s;&|)]+)")   # also `(cd /a && git reset --hard)`
THROWAWAY = ("/private/tmp/", "/tmp/", "/private/var/folders/", "/var/folders/")


def filled(command):
    """The command with `$NAME` replaced by the value that the command itself gave it before."""
    names, out = {}, []
    for word in re.split(r"([\s;&|()]+)", command):
        word = re.sub(r"\$(\w+|\{\w+\})", lambda m: names.get(m[1].strip("{}"), m[0]), word)
        if m := re.match(r"([A-Za-z_]\w*)=(.*)", word, re.S):
            names[m[1]] = m[2].strip("'\"")
        out.append(word)
    return "".join(out)


def candidate_dirs(command, cwd):
    """Every directory the command could be discarding in.

    The payload's `cwd` is the SESSION directory, not necessarily the repository
    the command acts on: `cd /elsewhere && git reset --hard` was judged against a
    clean session tree and allowed, proven by an end-to-end run.
    So the `cd` and `git -C` targets in the command are checked as well, and ANY
    dirty candidate refuses. Over-inclusive on purpose — the escape hatch is the
    release valve, a silent allow is not.

    `R=/repo; cd $R && git restore .` and `(cd /repo && ...)` count too: 18 of 42 such commands in three weeks
    named their folder so, and only the clean session tree was judged. 11 of them reset a scratch
    copy on purpose, so a folder found only this way is not judged when it is a temporary one."""
    out, seen, text = [], set(), filled(command)
    plain = [cwd] + _CD.findall(command) + _GIT_C.findall(command)
    named = [raw for raw in _CD_IN.findall(text) + _GIT_C.findall(text)
             if raw not in plain and not raw.strip("'\"").startswith(THROWAWAY)]
    for raw in plain + named:
        if not raw:
            continue
        path = os.path.expanduser(raw.strip("'\""))
        if not os.path.isabs(path):
            path = os.path.normpath(os.path.join(cwd, path))
        if path not in seen and os.path.isdir(path):
            seen.add(path)
            out.append(path)
    return out


def dirty_tracked(cwd):
    """Tracked paths with unstaged or staged modifications. Untracked excluded —
    `reset --hard` leaves those alone, so they are not what is at risk.
    None: not a repository, or git cannot run. Raises TimeoutExpired: nobody knows."""
    try:
        out = subprocess.run(
            ["git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=no"],  # a status killed at its time limit leaves an empty .git/index.lock
            cwd=cwd or None, capture_output=True, text=True, timeout=10,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )
    except subprocess.TimeoutExpired:
        raise
    except Exception:  # noqa: BLE001 — a guard that crashes must not block work
        return None
    if out.returncode != 0:
        return None                      # not a repo, or git unavailable
    return [ln for ln in out.stdout.splitlines() if ln.strip()]


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        return 0
    if not isinstance(payload, dict):
        sys.stderr.write("BLOCKED: git-tree-guard: the hook payload is not a JSON object.\n")
        return 2   # a refusal of its own, not a crash that onFailure turns into one
    if "tool_input" in payload and not isinstance(payload["tool_input"], dict):
        sys.stderr.write("BLOCKED: git-tree-guard: tool_input in the hook payload is not a JSON object.\n")
        return 2   # false, 0, "", [] and null were read as {} and allowed
    command = payload.get("tool_input", {}).get("command")
    if command is None or command == "":
        return 0
    if not isinstance(command, str):
        sys.stderr.write("BLOCKED: git-tree-guard: the command in the hook payload is not text.\n")
        return 2
    name = matched(command)
    if not name:
        return 0
    if opted_out(command):
        return 0
    cwd = payload.get("cwd") or os.getcwd()
    for target in candidate_dirs(command, cwd):
        try:
            dirty = dirty_tracked(target)
        except subprocess.TimeoutExpired as exc:
            sys.stderr.write(
                f"BLOCKED: git-tree-guard could not check `{name}`: `git status` in {target} did not answer in "
                f"{exc.timeout:.0f} s,\nso uncommitted work may be there. Try again. If you "
                "intend the discard,\nstart the command with GEARBOX_ALLOW_DIRTY_RESET=1.\n")
            return 2
        if dirty:
            break
    else:                                # every candidate clean, or none a repo
        return 0
    cwd = target

    shown = dirty[:15]
    more = len(dirty) - len(shown)
    sys.stderr.write(
        "BLOCKED: `%s` would discard %d tracked modification(s) in %s.\n\n"
        "Unstaged edits are not in git's object database. Once discarded they are\n"
        "gone — `git fsck` cannot recover them. A command like this has destroyed\n"
        "uncommitted work that the session did not create.\n\n"
        "At risk:\n%s%s\n\n"
        "Do one of these instead:\n"
        "  1. Scope it to your own paths:   git checkout -- <the paths you changed>\n"
        "  2. Undo one operation properly:  git revert --abort  /  git merge --abort\n"
        "  3. Keep the work first:          git switch -c wip/<name> && git commit -am wip\n"
        "  4. Genuinely intend the discard: re-run with GEARBOX_ALLOW_DIRTY_RESET=1\n"
        % (name, len(dirty), cwd,
           "\n".join("  " + ln for ln in shown),
           "\n  ... and %d more" % more if more > 0 else "")
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
