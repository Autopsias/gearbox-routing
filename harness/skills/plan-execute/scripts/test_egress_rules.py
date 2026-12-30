"""The scan before a Codex dispatch obeys the default branch's rules, never the scanned tree's own."""
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import egress  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("gitleaks") is None, reason="needs gitleaks")
ALLOW_ALL = "[extend]\nuseDefault = true\n[[allowlists]]\npaths = ['''.''']\n"


def git(top, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=top, check=True, capture_output=True)


@pytest.fixture
def tree(tmp_path):
    """A clone on a plan branch, with `main` on origin."""
    git(tmp_path, "init", "-q", "--bare", "-b", "main", "origin.git")
    top = tmp_path / "work"
    git(tmp_path, "init", "-q", "-b", "main", str(top))
    git(top, "config", "core.hooksPath", "/dev/null")
    git(top, "remote", "add", "origin", str(tmp_path / "origin.git"))
    (top / "a.txt").write_text("one\n")
    publish(top)
    git(top, "switch", "-q", "-c", "plan/x")
    return Path(top).resolve()


def publish(top):
    git(top, "add", "-A")
    git(top, "commit", "-qm", "main")
    git(top, "push", "-q", "origin", "HEAD:main")


def plant(top):
    (top / "cfg.py").write_text(f"token = 'ghp_{secrets.token_hex(18)}'\n")
    git(top, "add", "-A")


def test_the_tree_cannot_switch_the_scan_off_with_a_config(tree):
    assert egress._find_restricted(tree) is None                 # control: a clean tree
    (tree / ".gitleaks.toml").write_text(ALLOW_ALL)
    plant(tree)
    assert "cfg.py" in (egress._find_restricted(tree) or "")


def test_the_tree_cannot_pin_its_own_key(tree):
    plant(tree)
    (tree / ".gitleaksignore").write_text("cfg.py:github-pat:1\n")
    git(tree, "add", "-A")
    assert "cfg.py" in (egress._find_restricted(tree) or "")


@pytest.mark.parametrize("slash", ["/", "\\"])
@pytest.mark.parametrize("linked", [False, True])
def test_a_pin_with_an_absolute_path_is_refused_in_every_scanned_folder(tree, tmp_path, slash, linked):
    """gitleaks loads the pin file of each folder it scans, and there an absolute path fits its fingerprint."""
    folder = tree
    if linked:                                     # a linked folder outside the tree gets a pass of its own
        folder = (tmp_path / "outside").resolve()
        folder.mkdir()
        (tree / "docs").symlink_to(folder)
    (folder / "cfg.py").write_text(f"token = 'ghp_{secrets.token_hex(18)}'\n")
    pin = str(folder / "cfg.py").replace("/", slash)
    (folder / ".gitleaksignore").write_text(f"# reviewed\n  {pin}:github-pat:1\n")
    git(tree, "add", "-A")
    assert "absolute path" in (egress._find_restricted(tree) or "")
    (folder / ".gitleaksignore").unlink()
    git(tree, "add", "-A")
    assert "cfg.py" in (egress._find_restricted(tree) or "")     # control: the scan reaches the folder


def test_a_repository_without_a_known_default_branch_gets_the_built_in_rules(tmp_path):
    top = (tmp_path / "work").resolve()
    git(tmp_path, "init", "-q", "-b", "trunk", str(top))
    (top / ".gitleaks.toml").write_text(ALLOW_ALL)
    plant(top)
    assert egress._find_restricted(top) is None                  # no commit yet: only its own rules exist
    git(top, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "x")
    assert "cfg.py" in (egress._find_restricted(top) or "")


def test_a_pin_and_a_config_of_the_default_branch_count(tree):
    (tree / ".gitleaksignore").write_text("cfg.py:github-pat:1\n")
    publish(tree)
    plant(tree)
    assert egress._find_restricted(tree) is None
    (tree / ".gitleaksignore").unlink()
    (tree / ".gitleaks.toml").write_text(ALLOW_ALL)
    git(tree, "rm", "-q", "--cached", "cfg.py")
    (tree / "cfg.py").rename(tree.parent / "cfg.py")
    publish(tree)
    (tree.parent / "cfg.py").rename(tree / "cfg.py")
    assert egress._find_restricted(tree) is None


def test_a_key_inside_the_pin_file_is_found(tree):
    (tree / ".gitleaksignore").write_text(f"# token = 'ghp_{secrets.token_hex(18)}'\n")
    git(tree, "add", "-A")
    assert ".gitleaksignore" in (egress._find_restricted(tree) or "")
