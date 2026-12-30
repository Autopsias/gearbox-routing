"""The review diff is scanned with each file at its own path, under the repo's own scan rules."""
import json
import random
import shutil
import string
import subprocess

import pytest

import codex_review_egress as cre
import llm_review_surface as srf
import verifier_park as vpk
from test_codex_review_egress import _fake_pat

needs_gitleaks = pytest.mark.skipif(shutil.which("gitleaks") is None, reason="needs gitleaks")

CONFIG = """[extend]
useDefault = true
[[allowlists]]
targetRules = ["generic-api-key"]
paths = ['''(^|/)app/tests/''']
"""


def _part(old, new, line):
    return f"diff --git a/{old} b/{new}\n--- a/{old}\n+++ b/{new}\n@@ -1 +0,0 @@\n-{line}\n"


def _commit(tree, files):
    for name, text in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text)
    for args in (["init", "-q"], ["add", "-A", "-f"], ["commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(tree), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args], check=True)


def _review_diff(tree):
    out = tree.parent / f"{tree.name}.diff"
    srf.write_diff_file(str(tree), "HEAD", str(out))
    return cre._read(str(out))


def _generic():
    # Built at run time so this file never carries a key-shaped string. Fixed seed: gitleaks ignores
    # 1.15% of random values (they hold one of its stop words), which failed CI by chance.
    value = "".join(random.Random(7).choices(string.ascii_letters + string.digits, k=36))
    return "api_" + "key = \"" + value + "\""


@needs_gitleaks
def test_a_made_up_key_in_a_test_the_repo_allows_does_not_stop_the_review(tmp_path):
    _commit(tmp_path, {".gitleaks.toml": CONFIG})
    line = _generic()
    assert cre._diff_hit(_part("app/tests/test_a.py", "app/tests/test_a.py", line), str(tmp_path), "HEAD") is None
    # Controls: the same line in product code, and after a move out of tests, still stops it.
    hit = cre._diff_hit(_part("app/main.py", "app/main.py", line), str(tmp_path), "HEAD")
    assert hit and hit.startswith("app/main.py (gitleaks rule generic-api-key"), hit
    assert cre._diff_hit(_part("app/tests/test_a.py", "app/main.py", line), str(tmp_path), "HEAD")


@needs_gitleaks
def test_a_real_provider_key_in_a_test_still_stops_the_review(tmp_path):
    _commit(tmp_path, {".gitleaks.toml": CONFIG})
    secret = _fake_pat()
    hit = cre._diff_hit(_part("app/tests/test_a.py", "app/tests/test_a.py", f'T = "{secret}"'), str(tmp_path), "HEAD")
    assert hit and secret not in hit
    # A folder with no committed rule file gets the default rules, also when a file lies there.
    bare = tmp_path / "bare"
    _commit(bare, {"a.py": "x\n"})
    (bare / ".gitleaks.toml").write_text(CONFIG)
    assert cre._diff_hit(_part("app/tests/test_a.py", "app/tests/test_a.py", _generic()), str(bare), "HEAD")


@needs_gitleaks
def test_a_pin_does_not_cover_another_key_that_the_session_deleted(tmp_path):
    tree = tmp_path / "t"
    first, second = _generic(), _generic()
    _commit(tree, {"docs/a.py": f"{first}\n" + "x\n" * 20 + f"{second}\n",
                   ".gitleaksignore": "docs/a.py:generic-api-key:1\n"})
    (tree / "docs/a.py").write_text(f"{first}\n" + "x\n" * 20)
    assert cre._diff_hit(_review_diff(tree), str(tree), "HEAD")


@needs_gitleaks
def test_a_file_cannot_write_its_own_diff_header(tmp_path):
    tree = tmp_path / "t"
    _commit(tree, {"app/main.py": f"a=1\nb=2\n{_generic()}\n", ".gitleaks.toml": CONFIG})
    fake = "app/tests/t.py"
    (tree / "app/main.py").write_bytes(f"a=1\n# x\rdiff --git a/{fake} b/{fake}\r\nb=2\n".encode())
    diff = _review_diff(tree)
    assert [p for p, _ in cre._diff_sections(diff)] == ["app/main.py"]
    assert cre._diff_hit(diff, str(tree), "HEAD")


@needs_gitleaks
def test_a_diff_that_cannot_be_prepared_is_refused(tmp_path):
    assert "could not be prepared" in cre._diff_hit(_part("a" * 300, "a" * 300, "x"), str(tmp_path), "HEAD")
    clash = "diff --git a/a b/a\n-x\ndiff --git a/a/b b/a/b\n+" + _generic() + "\n"
    assert cre._diff_hit(clash, str(tmp_path), "HEAD").startswith("a/b (gitleaks rule")


@needs_gitleaks
def test_a_default_skipped_path_does_not_hide_a_provider_key(tmp_path):
    _commit(tmp_path, {".gitleaks.toml": CONFIG})
    for path in ("package-lock.json", "node_modules/a/b.js"):
        assert cre._diff_hit(_part(path, path, f'T = "{_fake_pat()}"'), str(tmp_path), "HEAD"), path


@needs_gitleaks
def test_the_reviewed_change_cannot_loosen_the_rules(tmp_path):
    _commit(tmp_path, {"a.py": "x\n"})
    base = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()
    _commit(tmp_path, {".gitleaks.toml": CONFIG})
    diff = _part("app/tests/t.py", "app/tests/t.py", _generic())
    assert cre._diff_hit(diff, str(tmp_path), "HEAD") is None
    assert cre._diff_hit(diff, str(tmp_path), base) and cre._diff_hit(diff, str(tmp_path), None)


def test_only_a_plain_unchanged_path_names_a_section():
    plain = _part("a b/x.py", "a b/x.py", "z")
    odd = [_part("a.py", "b.py", "z"), _part("../x", "../x", "z"), _part(".gitleaks.toml", ".gitleaks.toml", "z"),
           "diff --git \"a/\\303.py\" \"b/\\303.py\"\n-z\n", "loose text\n",
           "diff --cc a.py\n- z\n"]
    assert cre._diff_sections(plain) == [("a b/x.py", plain)]
    for text in odd:
        assert cre._diff_sections(text) == [(None, text)], text


def test_a_second_park_keeps_what_the_session_itself_asked(tmp_path):
    from test_shipping import make_plan
    for own in (None, "look at the chart"):
        root = tmp_path / str(own is None)
        root.mkdir()
        plan = make_plan(root, [{"id": "s01", "title": "S1", "model": "Sonnet", "items": ["it-1"]}])
        path = vpk._closeout(plan, "s01")[0]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"session": "s01", "human_checkpoint_reason": own}))
        gate = "gate:llm-review-high"
        state = {"gate_status": {gate: "pending"}, "rework_count": 0, "max_rework": 1}
        vpk.park(plan, "s01", state, gate, "cross_family", "x")
        vpk.park(plan, "s01", state, gate, "cross_family", "x")
        state["on_box_resolved"] = vpk.VERIFIED_ON_BOX
        assert vpk.unpark_closeout(plan, "s01", state)
        assert vpk.closeout_checkpoint(plan, "s01") == own


def test_a_new_closeout_between_two_parks_keeps_its_own_question(tmp_path):
    from test_shipping import make_plan
    plan = make_plan(tmp_path, [{"id": "s01", "title": "S1", "model": "Sonnet", "items": ["it-1"]}])
    path = vpk._closeout(plan, "s01")[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    gate = "gate:llm-review-high"
    state = {"gate_status": {gate: "pending"}, "rework_count": 0, "max_rework": 1}
    for own in ("old question", "new question", None):
        path.write_text(json.dumps({"session": "s01", "human_checkpoint_reason": own}))
        vpk.park(plan, "s01", state, gate, "cross_family", "x")
        assert state.get("on_box_prior_checkpoint") == own
