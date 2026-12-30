"""worse_checks: one follow-up per worse check, retried after a failure, never twice."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import weekly_proof  # noqa: E402
import worse_checks  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    ledger = tmp_path / "ledger.json"
    monkeypatch.setenv("FOLLOWUP_LEDGER", str(ledger))
    repo = tmp_path / "demo"
    (repo / ".claude" / "health").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    real = worse_checks.FOLLOWUP
    broken = tmp_path / "broken.py"
    broken.write_text("import sys\nif sys.argv[1] == 'list': print('[]')\nelse: sys.exit('disk is full')\n")

    def week(day, status, *, fail=False, extra=()):
        card = {"date": day, "checks": [{"id": "a.b", "status": status, "detail": "private words"}, *extra]}
        (repo / ".claude" / "health" / "scorecard.json").write_text(json.dumps(card))
        monkeypatch.setattr(worse_checks, "FOLLOWUP", broken if fail else real)
        return weekly_proof.main(["snapshot", "--repo", str(repo)])

    def items():
        return json.loads(ledger.read_text()) if ledger.exists() else []

    return week, items, repo


def test_failed_booking_survives_a_pending_week(env, capsys):
    week, items, repo = env
    assert week("2026-12-07", "pass") == 0
    assert week("2026-12-14", "fail", fail=True) == 1
    assert "disk is full" in capsys.readouterr().err
    assert (repo / ".git" / "repo-health-history" / "2026-12-14.json").is_file()
    assert week("2026-12-21", "pending", fail=True) == 1
    assert week("2026-12-28", "fail") == 0
    [item] = items()
    assert item["key"] == f"health-worse:{repo.resolve()}:a.b:2026-12-14"
    assert "was pass and fail" in item["check"]
    assert "private words" not in json.dumps(item)


def test_closed_entry_and_flapping_add_nothing(env):
    week, items, _ = env
    week("2026-12-07", "pass")
    week("2026-12-14", "warn")
    assert len(items()) == 1
    ledger_item = items()[0]
    subprocess.run([sys.executable, str(worse_checks.FOLLOWUP), "close", ledger_item["id"], "--result", "seen"],
                   check=True, capture_output=True)
    for day, status in (("2026-12-21", "pass"), ("2026-12-28", "warn"), ("2027-01-04", "pass"),
                        ("2027-01-11", "warn")):
        assert week(day, status) == 0
    assert len(items()) == 1
    week("2027-01-18", "pass")
    week("2027-01-25", "warn")  # more than 28 days after the first event
    assert len(items()) == 2


def test_retry_after_a_booking_adds_nothing(env):
    week, items, _ = env
    week("2026-12-07", "pass")
    assert week("2026-12-14", "warn", fail=True) == 1
    assert week("2026-12-21", "fail") == 0
    assert week("2026-12-21", "fail") == 0
    assert len(items()) == 1


def test_new_id_and_no_book_add_nothing(env):
    week, items, repo = env
    week("2026-12-07", "pass")
    week("2026-12-14", "pass", extra=[{"id": "new.one", "status": "fail"}])
    (repo / ".claude" / "health" / "scorecard.json").write_text(
        json.dumps({"date": "2026-12-21", "checks": [{"id": "a.b", "status": "fail"}]}))
    assert weekly_proof.main(["snapshot", "--repo", str(repo), "--no-book"]) == 0
    assert items() == []


def test_same_folder_name_in_another_repo_does_not_suppress(env, tmp_path):
    week, items, repo = env
    week("2026-12-07", "pass")
    week("2026-12-14", "fail")
    other = tmp_path / "elsewhere" / repo.name
    (other / ".claude" / "health").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    for day, status in (("2026-12-07", "pass"), ("2026-12-14", "fail")):
        (other / ".claude" / "health" / "scorecard.json").write_text(
            json.dumps({"date": day, "checks": [{"id": "a.b", "status": status}]}))
        assert weekly_proof.main(["snapshot", "--repo", str(other)]) == 0
    assert sorted(i["repo"] for i in items()) == sorted([str(repo.resolve()), str(other.resolve())])


def test_measured_row_with_a_bad_id_is_an_error(env, capsys):
    week, _, _ = env
    assert week("2026-12-07", "pass", extra=[{"id": "bad id", "status": "fail"}]) == 1
    assert "bad check id 'bad id'" in capsys.readouterr().err


def _write_card(repo, day, status):
    (repo / ".claude" / "health").mkdir(parents=True, exist_ok=True)
    (repo / ".claude" / "health" / "scorecard.json").write_text(
        json.dumps({"date": day, "checks": [{"id": "a.b", "status": status}]}))
    assert weekly_proof.main(["snapshot", "--repo", str(repo)]) == 0


def test_separate_git_dir_books_once_across_worktrees(env, tmp_path):
    _, items, _ = env
    main, tree = tmp_path / "split", tmp_path / "split-tree"
    subprocess.run(["git", "init", "-q", f"--separate-git-dir={tmp_path / 'store'}", str(main)], check=True)
    subprocess.run(["git", "-C", str(main), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "-c", "core.hooksPath=/dev/null", "commit", "-q", "--allow-empty", "-m", "start"], check=True)
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(tree)], check=True)
    _write_card(main, "2026-12-07", "pass")
    _write_card(main, "2026-12-14", "fail")
    _write_card(tree, "2026-12-14", "fail")
    assert [i["repo"] for i in items()] == [str((tmp_path / "store").resolve())]


def test_row_command_runs_from_a_path_with_quote_and_space(env, tmp_path):
    _, items, _ = env
    repo = tmp_path / "it's a repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _write_card(repo, "2026-12-07", "pass")
    _write_card(repo, "2026-12-14", "fail")
    [command] = [line for line in items()[0]["check"].splitlines() if line.startswith("jq ")]
    out = subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout)["status"] == "fail"
