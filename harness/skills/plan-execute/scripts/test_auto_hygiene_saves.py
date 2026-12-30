"""The cleaning step saves everything that it takes away, and leaves an open merge conflict alone."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import auto_hygiene as ah
from test_auto_hygiene import _init_repo
import worktree as wt


def test_saved_files_named_like_the_records_survive_beside_them(tmp_path: Path) -> None:
    f = _init_repo(tmp_path)
    root, plan_dir = f["root"], f["plan_dir"]
    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    wt.git(["add", "src/app.py"], root, check=True)
    mine = {"sidecar.json": b"my notes\n", "staged.patch": b"my patch\n"}
    for name, data in mine.items():
        (root / name).write_bytes(data)
    res = ah.quarantine_blocked_session_edits(plan_dir, "s03", root)
    assert res["status"] == "quarantined"
    record = json.loads(Path(res["sidecar"]).read_text(encoding="utf-8"))
    saved = {r["path"]: Path(r["quarantine"]).read_bytes() for r in record["untracked"]}
    assert saved == mine
    assert b"+x = 2" in Path(record["staged_patch"]["path"]).read_bytes()


def test_a_file_taken_out_of_git_but_kept_on_disk_is_saved_before_the_reset(tmp_path: Path) -> None:
    f = _init_repo(tmp_path)
    root, plan_dir = f["root"], f["plan_dir"]
    (root / ".gitignore").write_text("src/other.py\n", encoding="utf-8")
    wt.git(["add", ".gitignore"], root, check=True)
    wt.git(["commit", "-q", "-m", "ignore"], root, check=True)
    wt.git(["rm", "-q", "--cached", "src/other.py"], root, check=True)
    (root / "src" / "other.py").write_text("only on disk\n", encoding="utf-8")
    res = ah.quarantine_blocked_session_edits(plan_dir, "s03", root)
    assert res["status"] == "quarantined"
    record = json.loads(Path(res["sidecar"]).read_text(encoding="utf-8"))
    assert {r["path"]: Path(r["quarantine"]).read_text() for r in record["untracked"]} == {"src/other.py": "only on disk\n"}


def test_clean_worktree_refuses_an_open_merge_conflict(tmp_path: Path) -> None:
    f = _init_repo(tmp_path)
    root, plan_dir = f["root"], f["plan_dir"]
    wt.git(["checkout", "-q", "-b", "side"], root, check=True)
    (root / "src" / "app.py").write_text("x = 'side'\n", encoding="utf-8")
    wt.git(["commit", "-q", "-am", "side"], root, check=True)
    wt.git(["checkout", "-q", "main"], root, check=True)
    (root / "src" / "app.py").write_text("x = 'main'\n", encoding="utf-8")
    wt.git(["commit", "-q", "-am", "main"], root, check=True)
    assert wt.git(["merge", "side"], root)[0] != 0
    before = wt.git(["rev-parse", "HEAD"], root)[1]
    res = ah.clean_worktree_for_auto_land(root, plan_dir, ["src/app.py"], root / ".git", session_id="s03")
    assert (res["status"], res["reason"], res["refused"]) == ("refused", "unmerged_conflicts", ["src/app.py"])
    assert wt.git(["rev-parse", "HEAD"], root)[1] == before
    assert "<<<<<<<" in (root / "src" / "app.py").read_text(encoding="utf-8")


def test_the_restore_command_brings_back_a_script_that_can_run(tmp_path: Path) -> None:
    f = _init_repo(tmp_path)
    root, plan_dir = f["root"], f["plan_dir"]
    script = root / "new folder" / "run me.sh"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\necho ran\n", encoding="utf-8")
    script.chmod(0o755)
    res = ah.clean_worktree_for_auto_land(root, plan_dir, [], root / ".git", session_id="s03")
    assert res["status"] == "cleaned" and not script.exists()
    script.parent.rmdir()
    subprocess.run(["sh", "-c", res["quarantined"][0]["restore_command"]], check=True)
    assert subprocess.run([str(script)], capture_output=True, text=True, check=True).stdout == "ran\n"


def test_the_saved_patch_applies_when_git_colours_its_output(tmp_path: Path) -> None:
    f = _init_repo(tmp_path)
    root, plan_dir = f["root"], f["plan_dir"]
    wt.git(["config", "color.ui", "always"], root, check=True)
    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    res = ah.quarantine_blocked_session_edits(plan_dir, "s03", root)
    record = json.loads(Path(res["sidecar"]).read_text(encoding="utf-8"))
    wt.git(["apply", record["unstaged_patch"]["path"]], root, check=True)
    assert (root / "src" / "app.py").read_text(encoding="utf-8") == "x = 2\n"
