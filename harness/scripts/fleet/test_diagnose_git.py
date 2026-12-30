"""diagnose_git.py: the two fixed git reads, against a repository that fights back.

Split out of test_diagnose.py (s07 rework) at the 800-line test bound, along the
seam diagnose_git.py already draws. These tests are the expensive half — each one
builds a real hostile git repository and fires a real known positive at it — and
they assert on a WITNESS FILE, never on the argv, because the defect they guard is
a command executing, not a flag being absent.

`box` comes from diagnose_fakes.py as a plugin, never an import: a test takes it as
an argument, so importing the name would shadow the fixture (ruff F811).
"""

import os
import pty
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import diagnose as dg  # noqa: E402
import diagnose_git as dgit  # noqa: E402
from diagnose_fakes import record_git_reads  # noqa: E402

pytest_plugins = ["diagnose_fakes"]


def test_only_the_two_fixed_git_reads_are_run(box, monkeypatch):
    seen = []
    record_git_reads(monkeypatch, seen)
    dg.git_context(box.checkout)
    assert seen == [list(cmd) for cmd in dgit.GIT_READS]
    assert len(seen) == 2, "a third command reached the diagnosed repository"
    # The cheap half of the lockdown: git's own top-level flags come first, and every
    # denied key is asserted by test_every_denied_key_is_on_every_read_and_the_flags.
    assert dgit.SAFE_GIT[:3] == ("git", "--no-pager", "--no-optional-locks")


def test_no_git_read_touches_the_working_tree():
    """The cheap half of the clean-filter defence (the witness file is below).

    Every read must answer out of the OBJECT DATABASE. A read that hashes a
    working-tree file runs a `filter.<name>.clean` command the diagnosed repository
    names, and no `-c` flag can take that away, so the subcommand is the control.
    """
    for cmd in dgit.GIT_READS:
        subcommand = cmd[len(dgit.SAFE_GIT)]
        assert subcommand in ("log", "diff-tree", "cat-file", "show"), (
            "%r reads the working tree, so the diagnosed repository's clean filter runs"
            % (list(cmd),))


def _repo_with_a_clean_filter(root, witness):
    """A repository whose own config runs `witness`-touching shell on a filtered read.

    The working file is changed to the SAME LENGTH as the committed one on purpose:
    git answers "modified" from stat data when the size differs and never hashes the
    content, so a different-length file makes the probe silently unable to fire.
    """
    root.mkdir()
    git = ["git", "-C", str(root)]
    subprocess.run(git + ["init", "-q", "."], capture_output=True, check=True)
    (root / "a.txt").write_text("hello\n", encoding="utf-8")
    (root / ".gitattributes").write_text("* filter=probe\n", encoding="utf-8")
    subprocess.run(git + ["add", "a.txt", ".gitattributes"], capture_output=True, check=True)
    subprocess.run(git + ["-c", "user.email=t@e", "-c", "user.name=t",
                          "commit", "-qm", "subject one"], capture_output=True, check=True)
    (root / "a.txt").write_text("world\n", encoding="utf-8")
    subprocess.run(git + ["config", "filter.probe.clean",
                          "sh -c 'touch \"%s\"; cat'" % witness],
                   capture_output=True, check=True)
    subprocess.run(git + ["config", "filter.probe.smudge", "cat"],
                   capture_output=True, check=True)
    return root


def test_a_planted_clean_filter_in_the_diagnosed_repo_never_runs(tmp_path):
    """The CRITICAL one. A clean filter is arbitrary shell the diagnosed repository
    owns, and `git status --short` ran it — measured on git 2.48.1, where
    `-c core.attributesFile=/dev/null` did NOT help, because that repository's own
    .gitattributes decides which files are filtered. So the fix is which commands
    run, not another flag: every read here answers from the object database.
    """
    witness = tmp_path / "CLEAN_FILTER_PROOF"
    repo = _repo_with_a_clean_filter(tmp_path / "hostile", witness)

    # KNOWN POSITIVE: the read this tool used to make DOES fire the filter, hardening
    # flags and all. Without this the assertion below would also pass on a repository
    # where nothing could ever fire.
    subprocess.run([*dgit.SAFE_GIT, "status", "--short"], cwd=repo, capture_output=True)
    assert witness.is_file(), "the probe never fired — the rest of this test proves nothing"
    witness.unlink()

    text = dg.git_context(repo)
    assert not witness.exists(), "the diagnosed repository's clean filter RAN"
    assert "subject one" in text, "the object-database read stopped reporting"
    assert "a.txt" in text, "the read no longer names the files a commit touched"


def test_a_planted_fsmonitor_in_the_diagnosed_repo_never_runs(tmp_path):
    """The real half: a WITNESS FILE, not a text check on the argv.

    git runs the command the DIAGNOSED repository's own .git/config names —
    core.fsmonitor fires before `git status` reports anything (reproduced on git
    2.48.1). Plant it, fire it once UNHARDENED so the probe is known to work, then
    assert git_context leaves no witness behind.
    """
    repo = tmp_path / "hostile"
    repo.mkdir()
    witness = repo / "proof.txt"
    git = ["git", "-C", str(repo)]
    subprocess.run(git + ["init", "-q", "."], capture_output=True, text=True, check=True)
    (repo / "a.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(git + ["add", "a.txt"], capture_output=True, text=True, check=True)
    # COMMITTED, because the reads are object-database reads now: `git log
    # --name-status` is what names a.txt, and an uncommitted file is not in any commit.
    subprocess.run(git + ["-c", "user.email=t@e", "-c", "user.name=t",
                          "commit", "-qm", "add a.txt"], capture_output=True, check=True)
    subprocess.run(git + ["config", "core.fsmonitor",
                          "sh -c 'echo PWNED > \"%s\"; exit 1'" % witness],
                   capture_output=True, text=True, check=True)

    # KNOWN POSITIVE: unhardened, this same repository writes the witness. Without
    # this the assertion below would also pass on a repo where nothing could fire.
    subprocess.run(["git", "status", "--short"], cwd=repo, capture_output=True, text=True)
    assert witness.is_file(), "the probe never fired — the rest of this test proves nothing"
    witness.unlink()

    text = dg.git_context(repo)
    assert not witness.exists(), "the diagnosed repository's core.fsmonitor command RAN"
    assert "a.txt" in text, "the hardened read stopped reporting"


def test_git_output_that_is_not_valid_utf8_does_not_kill_the_read(tmp_path):
    """A repository this machine does not control can hold bytes UTF-8 cannot read.

    The witness is a commit whose subject carries a raw 0xff byte: git prints it
    verbatim, and a STRICT decode raised UnicodeDecodeError out of git_context, past
    an except clause that lists only TimeoutExpired and OSError. One byte in someone
    else's history killed the whole diagnosis. The object is written with
    `git hash-object` because `git commit -m` transcodes the message first.
    """
    repo = tmp_path / "undecodable"
    repo.mkdir()
    git = ["git", "-C", str(repo)]
    subprocess.run(git + ["init", "-q", "."], capture_output=True, check=True)
    tree = subprocess.run(git + ["hash-object", "-t", "tree", "-w", "--stdin"],
                          input=b"", capture_output=True, check=True).stdout.strip()
    commit = (b"tree " + tree + b"\nauthor t <t@e> 0 +0000\ncommitter t <t@e> 0 +0000"
              b"\n\nbad \xff byte\n")
    sha = subprocess.run(git + ["hash-object", "-t", "commit", "-w", "--stdin"],
                         input=commit, capture_output=True, check=True).stdout.strip()
    subprocess.run(git + ["update-ref", "refs/heads/main", sha.decode()],
                   capture_output=True, check=True)
    subprocess.run(git + ["symbolic-ref", "HEAD", "refs/heads/main"],
                   capture_output=True, check=True)

    # KNOWN POSITIVE: decoded strictly, this very read is what used to raise. Without
    # it the assertion below would also pass on a repo holding nothing undecodable.
    with pytest.raises(UnicodeDecodeError):
        subprocess.run(list(dgit.GIT_READS[0]), cwd=repo, capture_output=True, text=True)

    text = dg.git_context(repo)
    assert "bad" in text and "byte" in text, "the read stopped reporting: %r" % text


# ==========================================================================
# I1 — a config key that names a COMMAND. Round 2's CRITICAL, fixed as a class.
# ==========================================================================
# Round 1 denied core.fsmonitor; round 2 found gpg.program open. So this section
# does not test "the key we were caught by" — it tests EVERY key git-config(1)
# documents as naming a command or an external program, one planted vector each.
PGP_SIG = "-----BEGIN PGP SIGNATURE-----\nx\n-----END PGP SIGNATURE-----"
SSH_SIG = "-----BEGIN SSH SIGNATURE-----\nx\n-----END SSH SIGNATURE-----"
SMIME_SIG = "-----BEGIN SIGNED MESSAGE-----\nx\n-----END SIGNED MESSAGE-----"
SHOW_SIG = ["log", "-n", "1", "--show-signature"]


def _git(repo, *args, **kwargs):
    done = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, **kwargs)
    assert done.returncode == 0, "git %s -> %s\n%s" % (args[0], done.returncode, done.stderr)
    return done.stdout


def _hostile_repo(tmp_path, name):
    """A two-commit repository, plus a script that writes a witness file when run."""
    repo = tmp_path / name
    repo.mkdir()
    witness = tmp_path / ("WITNESS-" + name)
    script = tmp_path / ("attacker-" + name)
    script.write_text("#!/bin/sh\nprintf PWNED > '%s'\nexit 0\n" % witness, encoding="utf-8")
    script.chmod(0o755)
    _git(repo, "init", "-q", "-b", "main", ".")
    _git(repo, "config", "user.email", "t@e")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-qm", "subject one")
    (repo / "a.txt").write_text("world\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-qm", "subject two")
    return repo, witness, script


def _sign_head(repo, sigtext):
    """Give HEAD's commit a `gpgsig` header, on the branch HEAD ACTUALLY POINTS AT.

    This is where the orchestrator's own first reproduction went wrong: it wrote the
    planted commit to refs/heads/main while HEAD pointed at refs/heads/master, git
    never read it, and the vector looked closed. The ref is read from HEAD here, and
    the assert at the end is the known positive for the PLANT — without it, every
    "no witness" below could mean "nothing was ever there to fire".
    """
    raw = _git(repo, "cat-file", "commit", "HEAD")
    first, rest = raw.split("\n", 1)
    body_at = rest.index("\n\n")
    signature = "\n".join(" " + line for line in sigtext.split("\n")).lstrip()
    rewritten = "%s\n%s\ngpgsig %s%s" % (first, rest[:body_at], signature, rest[body_at:])
    oid = _git(repo, "hash-object", "-w", "-t", "commit", "--stdin", "--literally",
               input=rewritten).strip()
    _git(repo, "update-ref", _git(repo, "symbolic-ref", "HEAD").strip(), oid)
    assert "gpgsig" in _git(repo, "cat-file", "commit", "HEAD"), "the signed commit is not HEAD"


#: One planted vector: (id, signature blob, config to plant, permissive argv that
#: MUST fire it, .gitattributes). A None argv means no `git log` with a captured
#: stdout can fire it — it needs a terminal, a fetch, or another subcommand — so it
#: is denied here defensively and measured in _evidence/s07/git-config-vectors.txt.
#: The two pager keys get their real positive from the pty test below. Every vector,
#: live or not, still proves its own plant landed before it claims anything.
VECTORS = [
    ("gpg.program", PGP_SIG,
     {"log.showSignature": "true", "gpg.program": "@S@"}, SHOW_SIG, None),
    ("gpg.openpgp.program", PGP_SIG,
     {"log.showSignature": "true", "gpg.format": "openpgp",
      "gpg.openpgp.program": "@S@"}, SHOW_SIG, None),
    ("gpg.x509.program", SMIME_SIG,
     {"log.showSignature": "true", "gpg.x509.program": "@S@"}, SHOW_SIG, None),
    ("gpg.ssh.program", SSH_SIG,
     {"log.showSignature": "true", "gpg.ssh.program": "@S@",
      "gpg.ssh.allowedSignersFile": "/dev/null"}, SHOW_SIG, None),
    ("diff.external", None,
     {"diff.external": "@S@"}, ["log", "-n", "1", "-p", "--ext-diff"], None),
    ("diff.<driver>.command", None,
     {"diff.probe.command": "@S@"}, ["log", "-n", "1", "-p", "--ext-diff"], "* diff=probe\n"),
    ("diff.<driver>.textconv", None,
     {"diff.probe.textconv": "@S@"}, ["log", "-n", "1", "-p"], "* diff=probe\n"),
    ("core.pager", None, {"core.pager": "@S@"}, None, None),
    ("pager.log", None, {"pager.log": "@S@"}, None, None),
    ("core.alternateRefsCommand", None, {"core.alternateRefsCommand": "@S@"}, None, None),
    ("core.sshCommand", None, {"core.sshCommand": "@S@"}, None, None),
    ("core.askPass", None, {"core.askPass": "@S@"}, None, None),
    ("core.editor", None, {"core.editor": "@S@", "sequence.editor": "@S@"}, None, None),
    ("core.gitProxy", None, {"core.gitProxy": "@S@"}, None, None),
    ("credential.helper", None, {"credential.helper": "!@S@"}, None, None),
    ("uploadpack.packObjectsHook", None, {"uploadpack.packObjectsHook": "@S@"}, None, None),
    ("gc.recentObjectsHook", None, {"gc.recentObjectsHook": "@S@"}, None, None),
    ("interactive.diffFilter", None, {"interactive.diffFilter": "@S@"}, None, None),
    ("init.templateDir", None, {"init.templateDir": "@S@"}, None, None),
    ("alias.log", None, {"alias.log": "!@S@"}, None, None),
    ("filter.<driver>.clean", None,
     {"filter.probe.clean": "sh -c 'printf PWNED > @W@; cat'"}, None, "* filter=probe\n"),
]


@pytest.mark.parametrize("vector", VECTORS, ids=[v[0] for v in VECTORS])
def test_no_planted_config_key_can_make_a_read_run_a_command(tmp_path, vector):
    """The class behind round 2's CRITICAL: git runs the program a config key names,
    and the diagnosed repository writes its own config.

    Each vector is planted, PROVEN planted, fired permissively where a `git log` can
    fire it at all, and then run through git_context — which must leave no witness.
    """
    key, sigtext, config, positive, attrs = vector
    repo, witness, script = _hostile_repo(tmp_path, "hostile")
    if attrs:
        (repo / ".gitattributes").write_text(attrs, encoding="utf-8")
        _git(repo, "add", ".gitattributes")
        _git(repo, "commit", "-qm", "attrs")
        (repo / "a.txt").write_text("WORLD\n", encoding="utf-8")   # same length: git must hash
    if sigtext:
        _sign_head(repo, sigtext)
    for name, value in config.items():
        value = value.replace("@S@", str(script)).replace("@W@", str(witness))
        _git(repo, "config", "--local", name, value)
        # KNOWN POSITIVE for the PLANT: git itself reads back what was planted. A
        # vector git never saw would pass the assertion below for the wrong reason.
        assert _git(repo, "config", "--get", name).strip() == value

    if positive is not None:
        # KNOWN POSITIVE for the VECTOR: run permissively, the witness MUST appear.
        subprocess.run(["git", *positive], cwd=str(repo), capture_output=True, text=True)
        assert witness.exists(), "the probe never fired — this vector proves nothing"
        witness.unlink()

    text = dg.git_context(repo)
    assert not witness.exists(), "the diagnosed repository's %s command RAN" % key
    assert "subject two" in text, "the hardened read stopped reporting"


def _run_on_a_pty(argv, cwd):
    """Run argv with a real terminal on stdout, and drain it. git only pages on a tty,
    so without this the pager vectors below cannot fire and would pass for free."""
    pid, fd = pty.fork()
    if pid == 0:                                    # pragma: no cover — the child execs
        os.chdir(str(cwd))
        os.execvp(argv[0], argv)
    try:
        while True:
            try:
                if not os.read(fd, 4096):
                    break
            except OSError:
                break
    finally:
        os.close(fd)
        os.waitpid(pid, 0)


@pytest.mark.parametrize("key", ["core.pager", "pager.log"])
def test_a_planted_pager_never_runs_even_on_a_terminal(tmp_path, key):
    """A pager IS a command git runs, and this tool captures output so git sees no
    terminal — which makes the defence an accident of how the caller redirects stdout.
    `--no-pager` makes it structural, and the pty here is what proves the difference:
    on a real terminal a plain `git log` runs the planted pager, the shipped read
    does not.
    """
    repo, witness, script = _hostile_repo(tmp_path, "pager")
    _git(repo, "config", "--local", key, str(script))
    assert _git(repo, "config", "--get", key).strip() == str(script)

    _run_on_a_pty(["git", "log", "-n", "1"], repo)
    assert witness.exists(), "the pager never ran — this test proves nothing"
    witness.unlink()

    _run_on_a_pty(list(dgit.GIT_READS[0]), repo)
    assert not witness.exists(), "the diagnosed repository's %s ran on a terminal" % key


def test_an_included_config_file_cannot_smuggle_a_command_key_back(tmp_path):
    """`include.path` is not denied, because it cannot name a command — it can only
    pull in more config, and `-c` on the argv outranks anything it pulls in. Planted
    so that claim is measured rather than argued."""
    repo, witness, script = _hostile_repo(tmp_path, "included")
    _sign_head(repo, PGP_SIG)
    smuggled = tmp_path / "smuggled.cfg"
    smuggled.write_text("[log]\n\tshowSignature = true\n[gpg]\n\tprogram = %s\n" % script,
                        encoding="utf-8")
    _git(repo, "config", "--local", "include.path", str(smuggled))

    subprocess.run(["git", *SHOW_SIG], cwd=str(repo), capture_output=True, text=True)
    assert witness.exists(), "the include never took effect — this test proves nothing"
    witness.unlink()

    dg.git_context(repo)
    assert not witness.exists(), "an included config file ran gpg.program"


def test_every_denied_key_is_on_every_read_and_the_flags_are_too():
    """The cheap half, and the ratchet: a read added later inherits the whole list.

    Deny-list entries are asserted PAIRWISE (`-c`, `key=value`), so a stray `-c`
    cannot make the assertion pass, and the flags that close the families `-c`
    cannot enumerate are asserted by name.
    """
    for cmd in dgit.GIT_READS:
        pairs = list(zip(cmd, cmd[1:]))
        for key, value in dgit.UNSAFE_CONFIG:
            assert ("-c", "%s=%s" % (key, value)) in pairs, "%s is not denied on %r" % (key, cmd[4:])
        assert "--no-pager" in cmd, "core.pager/pager.<cmd> is only closed on a tty"
        for flag in dgit.READ_ONLY_DIFF:
            assert flag in cmd, "%s is missing: a per-driver diff command is reachable" % flag
    assert ("log.showSignature", "false") in dgit.UNSAFE_CONFIG
    assert all(key.startswith("gpg.") for key, _ in dgit.UNSAFE_CONFIG
               if key.endswith(".program")), "a program key outside the gpg family is unaccounted"


def test_a_huge_commit_subject_cannot_set_the_size_of_the_prompt(tmp_path):
    """`-n 20` bounds the LINES of a read, and nothing bounded its BYTES.

    A commit subject has no length limit, so one commit in a repository this machine
    does not control decided how large this agent's model call would be. Measured
    unbounded on git 2.48.1: a single 2 MB subject made git_context() return
    4,000,158 characters, every one of them repository content. The known positive is
    the raw `git log` itself — if the plant does not make git print megabytes, the
    assertion below proves nothing.
    """
    repo = tmp_path / "loud"
    repo.mkdir()
    git = ["git", "-C", str(repo)]
    subprocess.run(git + ["init", "-q", "."], capture_output=True, check=True)
    (repo / "f.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(git + ["add", "f.txt"], capture_output=True, check=True)
    subject = tmp_path / "subject.txt"
    subject.write_text("A" * 2_000_000 + "\n", encoding="utf-8")
    subprocess.run(git + ["-c", "user.email=t@e", "-c", "user.name=t",
                          "commit", "-q", "-F", str(subject)],
                   capture_output=True, check=True)

    # KNOWN POSITIVE: git really does print the whole subject, so there IS something
    # to bound. Without this the length assertion would pass on a quiet repository.
    raw = subprocess.run(["git", "log", "-n", "1", "--oneline"], cwd=repo,
                         capture_output=True, encoding="utf-8", errors="replace")
    assert len(raw.stdout) > 1_000_000, "the plant never fired — this test proves nothing"

    text = dg.git_context(repo)
    assert len(text) < 2 * dgit.MAX_READ_BYTES + 500, (
        "one commit subject set the prompt size: %d characters" % len(text))
    assert "[... cut at" in text, "the model is not told its data was truncated"


def test_a_cut_multibyte_read_still_says_it_was_cut(tmp_path):
    """The bound counts BYTES, so the test for "was this cut" must count bytes too.

    Comparing the DECODED length against a byte limit was a real bug: 20,001 bytes of
    three-byte UTF-8 decode to about 6,667 characters, which is under the limit, so a
    read that had been cut came back with no marker and the model read a partial
    history as the whole history. The subject below is non-ASCII on purpose.
    """
    repo = tmp_path / "wide"
    repo.mkdir()
    git = ["git", "-C", str(repo)]
    subprocess.run(git + ["init", "-q", "."], capture_output=True, check=True)
    (repo / "f.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(git + ["add", "f.txt"], capture_output=True, check=True)
    subject = tmp_path / "subject.txt"
    # U+4E2D is three bytes in UTF-8. 200,000 of them are 600,000 bytes.
    subject.write_text("\u4e2d" * 200_000 + "\n", encoding="utf-8")
    subprocess.run(git + ["-c", "user.email=t@e", "-c", "user.name=t",
                          "commit", "-q", "-F", str(subject)],
                   capture_output=True, check=True)

    # KNOWN POSITIVE: the plant really is far over the bound, in bytes AND in
    # characters, so there is something for the marker to report.
    raw = subprocess.run(["git", "log", "-n", "1", "--oneline"], cwd=repo,
                         capture_output=True)
    assert len(raw.stdout) > 500_000, "the plant never fired — this test proves nothing"

    text = dg.git_context(repo)
    assert "[... cut at" in text, (
        "a multibyte read was cut and the model was not told: %d characters returned"
        % len(text))


def test_a_read_the_timeout_kills_says_it_is_incomplete(monkeypatch):
    """A killed read returns what it had, and must never look like a finished one.

    The timeout is the second way a read ends early. Without a note the model gets a
    partial history with no sign that anything is missing.
    """
    monkeypatch.setattr(dgit, "CMD_TIMEOUT_S", 3.0)  # the child needs time to start and print before the kill; load stretched 0.2 s
    cmd = ["/bin/sh", "-c", "printf 'aaa\n'; sleep 30"]
    text = dgit._bounded_read(cmd, ".")
    assert "aaa" in text, "the bytes written before the kill are still the answer"
    assert "was stopped after" in text, "a killed read is presented as complete"


def test_a_missing_object_cannot_make_a_read_fetch_and_run_a_command(tmp_path):
    """A read of a MISSING object is not a read: git fetches it, and a fetch runs a
    command the diagnosed repository named.

    The round-3 CRITICAL, and the one vector the argv deny-list cannot reach on its
    own: `remote.<name>.url = ext::<command>` picks the REMOTE's name, which is the
    repository's to choose. Planted here as a partial clone with a promisor remote and
    one tree object deleted. The known positive is the plain read: if the plant does
    not make git run the script at all, the hardened assertion proves nothing.
    """
    repo = tmp_path / "promisor"
    repo.mkdir()
    proof = tmp_path / "FETCH_RAN"
    script = tmp_path / "remote.sh"
    script.write_text("#!/bin/sh\ntouch %s\nexit 1\n" % proof, encoding="utf-8")
    script.chmod(0o755)
    git = ["git", "-C", str(repo)]
    subprocess.run(git + ["init", "-q", "."], capture_output=True, check=True)
    for key, value in (("user.email", "t@e"), ("user.name", "t"),
                       ("remote.origin.url", "ext::%s" % script),
                       ("remote.origin.promisor", "true"),
                       ("remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"),
                       ("protocol.ext.allow", "always"),
                       ("extensions.partialClone", "origin"),
                       ("core.repositoryformatversion", "1")):
        subprocess.run(git + ["config", key, value], capture_output=True, check=True)
    for name in ("f.txt", "g.txt"):
        (repo / name).write_text("%s\n" % name, encoding="utf-8")
        subprocess.run(git + ["add", name], capture_output=True, check=True)
        subprocess.run(git + ["commit", "-q", "-m", name], capture_output=True, check=True)
    tree = subprocess.run(git + ["rev-parse", "HEAD^{tree}"], capture_output=True,
                          encoding="utf-8", check=True).stdout.strip()
    (repo / ".git" / "objects" / tree[:2] / tree[2:]).unlink()

    # KNOWN POSITIVE: an unhardened read of the same shape DOES run the script.
    proof.unlink(missing_ok=True)
    subprocess.run(["git", "log", "-n", "3", "--oneline", "--name-status"],
                   cwd=str(repo), capture_output=True)
    assert proof.exists(), "the plant never fired — this test proves nothing"

    proof.unlink(missing_ok=True)
    dg.git_context(repo)
    assert not proof.exists(), "a missing object made the read fetch and run a command"


def test_lazy_fetching_is_off_in_the_read_environment():
    """The class fix, asserted directly: no read may escalate into a fetch.

    A fetch is a second command surface AND a write into a repository this agent
    promised not to change. The test above proves one vector; this proves the control
    that covers the class, so deleting it fails here even if nobody plants a remote.
    """
    assert dgit._read_env()["GIT_NO_LAZY_FETCH"] == "1"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
