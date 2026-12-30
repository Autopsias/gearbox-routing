"""A finished worktree goes when only rebuildable files are left, and stays for one unknown file."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import worktree as wt  # noqa: E402
import worktree_leftovers as wl  # noqa: E402
from test_worktree import group  # noqa: E402,F401  (fixture)


def test_cleanup_removes_rebuildable_files_and_keeps_an_unknown_one(group):  # noqa: F811
    """2026-12-24: 9 GB stayed in folders of merged plans for a .venv, tool caches and a test database."""
    for sid in ("s01", "s02"):
        path = Path(group["paths"][sid])
        (path / ".gitignore").write_text(".venv/\n.import_linter_cache/\ndata/\n")
        wt.git(["add", "-A"], path, check=True)
        wt.git(["commit", "-q", "-m", "ignore rule"], path, check=True)
        for name in (".venv/lib.py", ".import_linter_cache/a.json", "data/app.db"):
            (path / name).parent.mkdir(exist_ok=True)
            (path / name).write_text("x")
    kept = wt.cleanup_group(group["plan_dir"], "g")["preserved"]
    assert [p["content"] for p in kept] == [["!! data/"]] * 2, "an unlisted file keeps the folder"
    wt.git(["config", "--add", wl.REBUILDABLE_KEY, "data/app.db"], group["root"], check=True)
    (Path(group["paths"]["s02"]) / "data" / "notes.md").write_text("real\n")
    res = wt.cleanup_group(group["plan_dir"], "g")
    assert res["removed"] == ["s01"] and [p["session"] for p in res["preserved"]] == ["s02"], res


def test_an_unreadable_folder_or_a_link_is_kept(tmp_path):
    shut = tmp_path / "data"
    shut.mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "elsewhere")
    assert wl.rebuildable(tmp_path, "data", set()), "an empty folder holds nothing"
    shut.chmod(0)
    try:
        assert not wl.rebuildable(tmp_path, "data", set())
    finally:
        shut.chmod(0o755)
    assert not wl.rebuildable(tmp_path, "link", set())
