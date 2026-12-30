"""The secret scan before a cirun push (contract section 6, step 5)."""
import os
import shutil
import tempfile
from pathlib import Path

import cirun_lib as L
from cirun_lib import Fail

RULES, PINS = ".gitleaks.toml", ".gitleaksignore"
# remerge: what a person put into a merge commit beyond the two sides. Without it a key that only the merge holds is not shown.
LOG = "--text --no-textconv --diff-merges=remerge"


def _from_default(st, name):
    """`name` as the default branch has it, or "" when it has none."""
    cp = L.run(["git", "show", f"{st.default}:{name}"], cwd=st.top)
    return cp.stdout if cp.returncode == 0 else ""


def scan(st, untracked):
    """Refuse a push that would publish a secret. The tree under test does not choose what the scan forgives:

    - rules and pins come from the default branch (check_judge sets st.default), never from the tree;
    - an inline `gitleaks:allow` does not count;
    - `--text` shows a file that `.gitattributes` marks `-diff` or `binary`;
    - a merge of three or more branches is refused, because git cannot show what it added.

    gitleaks also reads both files from its source folder and its current folder, so the source is the git folder
    and the current folder is a new one. A rule file that extends another file by a relative path then fails: refused.
    """
    exe = shutil.which("gitleaks")
    if not exe:
        if untracked:
            raise Fail(2, "untracked_needs_scanner", "--include-untracked needs gitleaks on PATH")
        raise Fail(75, "scanner_missing", "gitleaks not on PATH: a snapshot is never pushed unscanned")
    gitdir = L.git(st.top, "rev-parse", "--path-format=absolute", "--git-common-dir")
    new = [st.sha, "--not", f"--remotes={L.remote(st.top)}"]
    if L.git(gitdir, "rev-list", "--min-parents=3", *new):
        raise Fail(75, "secret_in_snapshot", "a merge of three or more branches cannot be scanned: test locally")
    # gitleaks exits 0 when its own git call fails (an old git, a bad ref): the same call must work here first.
    log = L.run(["git", "log", "--format=%H", "--name-only", *LOG.split(), *new], cwd=gitdir, merge=True)
    if log.returncode:
        raise Fail(75, "scanner_missing", "git cannot list the commits for the scan: " + log.stdout.strip()[-200:])
    with tempfile.TemporaryDirectory(prefix="cirun-scan-") as d:
        for name, text in ((RULES, _from_default(st, RULES) or "[extend]\nuseDefault = true\n"), (PINS, _from_default(st, PINS))):
            Path(d, name).write_text(  # path-contained: a constant name in our own new folder
                text, encoding="utf-8")  # single-writer: the same folder
        cp = L.run([exe, "git", "--redact", "--no-banner", "--ignore-gitleaks-allow", "--config", os.path.join(d, RULES),
                    "--gitleaks-ignore-path", d, f"--log-opts={LOG} {' '.join(new)}", gitdir],
                   cwd=d, merge=True)
    if cp.returncode:
        raise Fail(75, "secret_in_snapshot", f"gitleaks, with the rules of {st.default}: "
                   + "\n".join(cp.stdout.strip().splitlines()[-5:]))
