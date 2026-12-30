"""verify_proof from a linked worktree, and the collect form of a `cd x && uv run pytest` recipe."""
import json
import subprocess

import pytest

import probes

LINE = 'cd apps/api && $(if $(GOVRUN),"$(GOVRUN)" --max-wait 0 --) uv run --all-extras pytest tests/unit -n 4 -q'


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.mark.parametrize("right_hash,expected", [(True, "proven"), (False, "stale")])
def test_linked_worktree_reads_main_checkout_receipts(tmp_path, monkeypatch, right_hash, expected):
    main, linked = tmp_path / "Project", tmp_path / "some-worktree"
    skill = main / probes.VERIFY_SKILL
    skill.parent.mkdir(parents=True)
    skill.write_text("the verify skill\n")
    git(tmp_path, "init", "-q", str(main))
    git(main, "add", "-A")
    git(main, "commit", "-q", "-m", "skill", "--no-gpg-sign")
    git(main, "worktree", "add", "-q", str(linked))
    receipts = tmp_path / "proofs" / "Project"
    receipts.mkdir(parents=True)
    digest = git(main, "hash-object", probes.VERIFY_SKILL) if right_hash else "0" * 40
    (receipts / "1.json").write_text(json.dumps({"verdict": "PROVEN", "skill_hash": digest}))
    monkeypatch.setenv("REPLAY_PROOF_ROOT", str(tmp_path / "proofs"))
    assert probes.verify_proof(linked, "text") == expected


def collect(tmp_path, line):
    (tmp_path / "Makefile").write_text(f"test:\n\t{line}\n")
    return probes.collect_command(tmp_path, "make test", [], ["Makefile"])


@pytest.mark.parametrize("line", [
    LINE,
    "cd apps/api && uv run --all-extras pytest tests/unit -n 4 -q",
])
def test_cd_and_uv_run_lines_have_a_collect_form(tmp_path, line):
    assert collect(tmp_path, line) == (
        "cd apps/api && uv run --all-extras pytest tests/unit -n 4 -q --collect-only -q", "")


@pytest.mark.parametrize("tail", ["&& rm -rf build", "; echo done", "| tee log", "> log", "$(rm x)", "\\"])
def test_a_line_with_more_than_the_test_is_refused(tmp_path, tail):
    assert collect(tmp_path, f"{LINE} {tail}") == ("", "no collect form")
