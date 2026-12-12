"""Pins in vendor.json: shape, the refusal on a wrong tree, and the real copy."""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
FIELDS = {"name", "repo", "path", "pin", "tree", "reviewed", "license", "why", "audit", "caveat"}
# Fields that ui-craft SKILL.md reads from jury's report.json (frozen list).
REPORT_FIELDS = ["a11y", "skipLinkFirst", "noVisibleFocus", "noHoverChange", "colorOnly",
                 "hiddenText", "moving", "vitals", "smallTargets", "contrastNeedsReview"]


def entries():
    return json.loads((SKILL / "vendor.json").read_text())


def git(*a, cwd=None, env=None):
    return subprocess.run(["git", *a], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def test_every_entry_has_the_six_fields():
    for e in entries():
        assert FIELDS <= e.keys(), e["name"]
        assert all(isinstance(e[k], str) and e[k] for k in FIELDS), e["name"]
    assert {"stageshow", "jury"} <= {e["name"] for e in entries()}


def _fake_upstream(tmp: Path):
    """A local bare repo holding jury/scripts/hello.txt, and its real tree hash."""
    work = tmp / "w"
    (work / "jury/scripts").mkdir(parents=True)
    (work / "jury/scripts/hello.txt").write_text("hi\n")
    git("init", "-q", cwd=work)
    git("add", ".", cwd=work)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x", cwd=work)
    bare = tmp / "base/juliobsz/skills.git"
    bare.parent.mkdir(parents=True)
    git("clone", "-q", "--bare", str(work), str(bare))
    return git("rev-parse", "HEAD", cwd=work), git("rev-parse", "HEAD:jury/scripts", cwd=work)


def _run_fetch(tmp, tree, pin):
    copy = tmp / "skill"
    shutil.copytree(SKILL, copy, ignore=shutil.ignore_patterns("jury", "stageshow", "__pycache__"))
    ents = entries()
    for e in ents:
        if e["name"] == "jury":
            e["pin"], e["tree"] = pin, tree
    (copy / "vendor.json").write_text(json.dumps(ents))
    env = {**os.environ, "FETCH_URL_BASE": f"file://{tmp}/base"}
    p = subprocess.run(["bash", str(copy / "scripts/fetch_vendor.sh"), "jury"], env=env, capture_output=True, text=True)
    return p, copy


def test_wrong_tree_is_refused_and_right_tree_is_taken():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        pin, tree = _fake_upstream(tmp)
        bad, copy = _run_fetch(tmp, "0" * 40, pin)
        assert bad.returncode != 0 and "refusing" in bad.stderr, bad.stderr
        assert not (copy / "vendor/jury").exists()
        shutil.rmtree(copy)
        ok, copy = _run_fetch(tmp, tree, pin)  # allow control: same setup, right hash
        assert ok.returncode == 0, ok.stderr
        assert (copy / "vendor/jury/hello.txt").read_text() == "hi\n"


def test_committed_jury_copy_matches_its_pin():
    jury = next(e for e in entries() if e["name"] == "jury")
    root = Path(git("rev-parse", "--show-toplevel", cwd=SKILL))
    rel = (SKILL / "vendor/jury").relative_to(root)
    with tempfile.TemporaryDirectory() as t:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(t) / "index")}
        git("add", "--", str(rel), cwd=root, env=env)
        got = git("write-tree", f"--prefix={rel}/", cwd=root, env=env)
    assert got == jury["tree"]
    assert re.fullmatch(r"[0-9a-f]{40}", jury["pin"])


def test_report_fields_named_in_skill_exist_in_pinned_shoot():
    src = (SKILL / "vendor/jury/shoot.mjs").read_text()
    missing = [f for f in REPORT_FIELDS if not re.search(rf"\b{f}\b", src)]
    assert not missing, f"renamed or dropped upstream: {missing}"
