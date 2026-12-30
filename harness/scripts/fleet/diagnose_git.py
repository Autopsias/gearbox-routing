"""The two fixed git reads diagnose.py puts into the prompt as DATA.

Split out of diagnose.py, which was at its 500-line bound when the reads were
hardened. Nothing else moved: diagnose.py re-exports GIT_READS and git_context,
so `from diagnose import git_context` still works.

THE HARDENING IS THE POINT OF THIS FILE. The reads run inside a repository this
machine does not control, and git will execute a command that repository's own
`.git/config` names — `core.fsmonitor` is run by `git status` before it reports
anything. Reproduced on git 2.48.1: with `core.fsmonitor` set to
`sh -c 'echo PWNED > proof.txt; exit 1'`, a plain `git status --short` wrote
proof.txt; the argv below did not. That is a hole in the agent's whole promise —
it changes nothing — so the flags are not optional and the test that proves it
(test_diagnose.py) asserts on the absence of the witness FILE, not on the argv.

A `filter.<name>.clean` command is the SAME hole through a door `-c` cannot
close, and it is why WHICH commands run matters as much as the flags — see
GIT_READS below. Both reads now answer out of the object database only.

Round 2 of the review closed `core.fsmonitor` and left `gpg.program` open, so the
defence here is no longer a list of the keys somebody has already been caught by.
It is THREE layers over the whole class "a config key that names a command":
UNSAFE_CONFIG (every such key, denied on the argv), READ_ONLY_DIFF plus
`--no-pager` (the families whose key names the diagnosed repository CHOOSES, which
no `-c` can enumerate), and the choice of subcommand (the families a `log` read
never reaches at all). Every entry below was measured on git 2.48.1 — which ones
fire, which are inert, and with what plant — and the measurement is recorded
beside it, because an inert verdict from a plant that never landed is worthless.
"""

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from collect_alerts import CMD_TIMEOUT_S, _env  # noqa: E402

# A path that does not exist and cannot be executed. Better than the empty string:
# git treats an empty value for several of these keys as "unset" and falls back to
# its own default program, which is the opposite of what is wanted here.
DENIED = "/nonexistent/fleet-diagnose-forbids-this"

# EVERY git config key that names a command or an external program, enumerated from
# git-config(1) and gitcredentials(7) on git 2.48.1, neutralised with `-c` — which
# outranks every config file, so the diagnosed repository cannot put any of them back.
#
# LIVE means: planted in the diagnosed repository's own .git/config, it RAN a script
# through a read of the shape this tool makes. Each was reproduced with its own known
# positive before it was believed; each "inert" verdict rests on a plant that git
# itself confirmed it had read (`git config --get`), not on a quiet run.
UNSAFE_CONFIG = (
    # --- the signature path. LIVE through `git log`, and the round-2 CRITICAL. ---
    # log.showSignature is the switch that makes a plain `log` verify, and the
    # signature BLOB in the commit picks which program key is used, so gpg.format is
    # no protection: a PGP blob reached gpg.program and gpg.openpgp.program, an
    # S/MIME blob reached gpg.x509.program, and an SSH blob reached gpg.ssh.program
    # once the repository set gpg.ssh.allowedSignersFile itself (it can). All four
    # program keys are therefore live, not just the one that was reported.
    ("log.showSignature", "false"),
    ("gpg.program", DENIED),
    ("gpg.openpgp.program", DENIED),
    ("gpg.x509.program", DENIED),
    ("gpg.ssh.program", DENIED),
    ("gpg.ssh.defaultKeyCommand", DENIED),   # inert here: it runs only when SIGNING.
    # --- a pager IS a command git runs. LIVE: on a tty, core.pager and pager.log
    # both ran the script. This tool captures output, so there is no tty and they
    # were inert through git_context — but `--no-pager` below makes that structural
    # instead of a property of how the caller happens to redirect stdout.
    ("core.pager", DENIED),
    ("pager.log", DENIED),                   # pager.<cmd>: `log` is the only cmd run.
    # --- external diff. LIVE with `-p --ext-diff`; inert without it. `-c` reaches
    # diff.external because the key name is fixed; the per-driver twins are not
    # reachable this way (see READ_ONLY_DIFF).
    ("diff.external", DENIED),
    ("interactive.diffFilter", DENIED),      # inert here: `add -i`/`add -p` only.
    # --- reproduced INERT for these two reads, denied anyway, because the next
    # person to add a read must not have to rediscover any of this. Each plant was
    # confirmed present in the repository's config before the run.
    ("core.fsmonitor", "false"),             # LIVE for `git status`; see the note above.
    ("core.hooksPath", "/dev/null"),
    ("core.alternateRefsCommand", DENIED),
    ("core.askPass", DENIED),
    ("core.editor", DENIED),
    ("sequence.editor", DENIED),
    ("core.sshCommand", DENIED),
    ("core.gitProxy", DENIED),
    ("credential.helper", ""),               # gitcredentials(7): empty RESETS the list.
    ("uploadpack.packObjectsHook", DENIED),
    ("gc.recentObjectsHook", DENIED),
    ("init.templateDir", "/dev/null"),
    # Auto-maintenance is git spawning more git inside that repository, and it is the
    # only path from a read to gc.recentObjectsHook. Closed at the source.
    ("gc.auto", "0"),
    ("maintenance.auto", "false"),
    # --- the FETCH path, and the round-3 CRITICAL. A read of a MISSING object is not
    # a read: git fetches it, and a fetch runs whatever the repository's remote names.
    # Reproduced on git 2.48.1 with `extensions.partialClone=origin`,
    # `remote.origin.promisor=true`, `remote.origin.url=ext::<script>` and one tree
    # object deleted: `git log -n 3 --name-status` RAN the script, hardened argv and
    # all. GIT_NO_LAZY_FETCH=1 in _read_env() below closes the class at its source;
    # this key is the second layer for any path that still fetches, because `ext::`
    # is the transport that turns a URL into a command.
    ("protocol.ext.allow", "never"),
)

# The families whose KEY NAME the diagnosed repository chooses, so no `-c` list can
# reach them: `diff.<driver>.command`, `diff.<driver>.textconv` and
# `filter.<driver>.*`, where <driver> comes from that repository's own .gitattributes.
# Measured LIVE with `log -p --ext-diff` (command) and `log -p` (textconv); both go
# away with these flags even when `-p --ext-diff` is added. filter.<driver>.* has no
# flag at all and is closed by WHICH reads run — see GIT_READS.
READ_ONLY_DIFF = ("--no-ext-diff", "--no-textconv")

# `--no-pager` closes core.pager/pager.<cmd>/GIT_PAGER whatever stdout is.
# --no-optional-locks keeps the read from writing that repository's index (belt to
# _env()'s GIT_OPTIONAL_LOCKS=0, which a stale env could miss).
SAFE_GIT = ("git", "--no-pager", "--no-optional-locks",
            *(arg for key, value in UNSAFE_CONFIG for arg in ("-c", "%s=%s" % (key, value))))

# Not denied, and why. `alias.<name>` cannot shadow a built-in subcommand — measured:
# `alias.log = !script` did nothing through `git log`, while `alias.lg` ran instantly
# under its own name — and every read here names a built-in. `merge.<driver>.driver`,
# `mergetool.<tool>.cmd`, `difftool.<tool>.cmd`, `guitool.<name>.cmd`,
# `man.<tool>.cmd`, `browser.<tool>.cmd`, `instaweb.httpd`, `imap.tunnel`,
# `sendemail.*`, `trailer.<token>.command` and `remote.<name>.uploadpack` are reached
# only by subcommands this tool never runs (merge, mergetool, difftool, gui, help,
# web--browse, imap-send, send-email, interpret-trailers, fetch/push). `include.path`
# is not a command and is NOT denied: it can only pull in more config, and `-c` on the
# argv still outranks whatever it pulls in — the test plants exactly that.

# BOTH reads answer out of the OBJECT DATABASE, and `git status --short` is ABSENT
# ON PURPOSE. A `filter.<name>.clean` command in the diagnosed repository's own
# config runs whenever a read HASHES a working-tree file, and no `-c` flag takes it
# away: that repository's own .gitattributes decides which files are filtered, and
# it wins over `core.attributesFile`. Measured on git 2.48.1 with
# `filter.probe.clean = sh -c 'touch PROOF; cat'` and `* filter=probe` committed in
# the target repository (the working file changed to the SAME LENGTH, so git cannot
# answer "modified" from stat data alone and must hash the content):
#
#     git log -n 20 --oneline                       clean
#     git log -n 3 --oneline --name-status           clean
#     git diff-tree -r --stat HEAD                   clean
#     git status --short                             FILTER RAN
#     git ls-files -m                                FILTER RAN
#     git diff --stat                                FILTER RAN
#     git -c core.attributesFile=/dev/null status     FILTER RAN
#
# So the working tree's dirty state is not available to this agent at any safe
# price. The last commits and the files they touched answer the same diagnosis
# questions — which session, which file, what changed — from objects git only
# reads, never filters.
GIT_READS = ([*SAFE_GIT, "log", "-n", "20", "--oneline", *READ_ONLY_DIFF],
             [*SAFE_GIT, "log", "-n", "3", "--oneline", "--name-status", *READ_ONLY_DIFF])

# How much of ONE read may reach the prompt. `-n 20` bounds the LINES, not the
# bytes: a commit subject has no length limit, so the diagnosed repository sets the
# size of this agent's prompt. Measured on git 2.48.1 with a single 2 MB commit
# subject: git_context() returned 4,000,158 characters, all of it repository
# content, straight into the model call. 20,000 BYTES per read is ~4x the largest
# honest read measured on this machine's own repositories.
#
# The bound is in BYTES, and so is the test for "was this cut", because that is the
# quantity the read actually limits. Comparing decoded CHARACTERS against it was a
# real bug: 20,001 bytes of three-byte UTF-8 decode to ~6,667 characters, which is
# under the limit, so output that HAD been cut was handed to the model as if it were
# the whole history. Both notes below exist for that reason — the model must never
# read a partial history as a complete one.
MAX_READ_BYTES = 20_000
TRUNCATED = "\n[... cut at %d bytes: this repository's output is bounded here ...]"
TIMED_OUT = "\n[... this read was stopped after %ss and is incomplete ...]"


def _read_env():
    """The child environment for a read, with lazy fetching OFF.

    A missing object turns a read into a FETCH, and a fetch runs a command the
    diagnosed repository chooses (`remote.<name>.url = ext::<command>`). No `-c` list
    can close that: the remote's NAME is the repository's to pick. GIT_NO_LAZY_FETCH=1
    is the one control that covers the whole class, and it is an environment variable
    rather than a config key precisely so a repository cannot set it back.

    Measured on git 2.48.1 against a repository with a deleted tree object and an
    `ext::` promisor remote: without this the read ran the script; with it, it did not.
    A fetch also WRITES objects into that repository, which breaks the agent's
    promise to change nothing even when the command is harmless.
    """
    env = dict(_env())
    env["GIT_NO_LAZY_FETCH"] = "1"
    return env


def _bounded_read(cmd, repo_path):
    """One read, bounded in BYTES AS THEY ARRIVE, not trimmed after the fact.

    Capping the returned string is not enough: `subprocess.run` buffers the whole
    pipe first, so the diagnosed repository still chooses how much memory this
    process allocates. This reads at most MAX_READ_BYTES+1 bytes and then KILLS the
    read, so a repository that prints gigabytes costs the same as one that prints a
    page. The kill goes to the process GROUP (start_new_session), because git spawns
    children and a dead parent does not stop them.

    Two ways a read ends early, and each one says so in the returned text: the byte
    bound, and the timeout. A silent partial answer is worse than no answer, because
    the model then reasons about a history it believes is complete.

    `errors="replace"`, never a strict decode: the bytes come from a repository this
    machine does not control, and a commit message or a path need not be valid
    UTF-8. A strict decode raised UnicodeDecodeError out of here once and killed a
    whole diagnosis over one byte. It also covers the multibyte character the byte
    bound cuts in half.
    """
    proc = subprocess.Popen(cmd, cwd=str(repo_path), stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=_read_env(),
                            start_new_session=True)
    expired = []
    timer = threading.Timer(CMD_TIMEOUT_S, lambda: (expired.append(True),
                                                    _kill_group(proc)))
    assert proc.stdout is not None  # stdout=PIPE above
    timer.start()
    try:
        raw = proc.stdout.read(MAX_READ_BYTES + 1) or b""
    finally:
        timer.cancel()
        _kill_group(proc)                      # a bounded read leaves git mid-write
        proc.stdout.close()
        proc.wait()
    text = raw[:MAX_READ_BYTES].decode("utf-8", "replace")
    notes = ""
    if len(raw) > MAX_READ_BYTES:
        notes += TRUNCATED % MAX_READ_BYTES
    if expired:
        notes += TIMED_OUT % CMD_TIMEOUT_S
    if notes:
        return text + notes
    # A read that ended early has no exit code worth reporting; one that ran to the
    # end does. `proc.returncode` is negative for the kill, which is not an error.
    if proc.returncode not in (0, None) and proc.returncode > 0:
        return "(exit %d)" % proc.returncode
    return text


def _kill_group(proc):
    """Kill the read's whole process group. Never raises: it runs in a finally and
    from a timer thread, and the process is usually already gone."""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass


def git_context(repo_path):
    """The two fixed git reads, as text for the prompt. Never through a shell."""
    chunks = []
    for cmd in GIT_READS:
        label = " ".join(["git", *cmd[len(SAFE_GIT):]])   # the hardening is not news
        try:
            body = _bounded_read(cmd, repo_path)
        except OSError as exc:
            body = "(did not run: %s)" % type(exc).__name__
        chunks.append("--- %s ---\n%s" % (label, body.rstrip()))
    return "\n".join(chunks)
