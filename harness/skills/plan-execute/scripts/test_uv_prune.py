"""uv_prune removal safety (contract §5, "External uv environments", cleanup), s03 rework.

Split from test_plan_teardown.py to keep that file under 800 lines; the fixtures and
helpers are shared from there. Every root here is the private tmp_path root conftest sets
through PLAN_EXECUTE_UV_VENV_ROOT; ``_private`` checks that before any destructive call.

    scripts/pytest-m skills/plan-execute/scripts/test_uv_prune.py -q
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import plan_teardown as pt  # noqa: E402
import run_state_io as rsi  # noqa: E402
import uv_envs as uve  # noqa: E402
import uv_prune as uvp  # noqa: E402
from _land_fixture import build_repo  # noqa: E402
from test_plan_teardown import LATER, _aged_unmarked, _envs  # noqa: E402


@pytest.fixture
def fx(tmp_path):
    return build_repo(tmp_path)


@pytest.fixture
def uvroot(tmp_path, monkeypatch):
    """As in test_plan_teardown: conftest's root is under the temp folder, which uv_root()
    refuses, so no folder counts as temp here."""
    monkeypatch.setattr(uve, "temp_roots", lambda: ())
    return tmp_path / "uv-venvs"


def _private(root):
    """Refuse to run against anything but a tmp_path root (never the real ~/.gearbox-state)."""
    assert uve.uv_root()[1] == root and ".gearbox-state" not in str(root), root
    return root


def test_an_unreadable_subfolder_is_never_treated_as_idle(uvroot):
    """B1: a mode-000 subfolder may hold a file changed just now. fwalk cannot list it, so
    the folder is not known to be idle: --apply keeps it under its own name and says why."""
    _private(uvroot)
    (uvroot / "locks").mkdir(parents=True, mode=0o700)
    d = _aged_unmarked(uvroot, days=30)
    sub = d / "sub"
    sub.mkdir()
    (sub / "new.txt").write_text("changed just now\n")
    old = time.time() - 30 * 86400
    for p in (sub, d):
        os.utime(p, (old, old))
    sub.chmod(0)
    try:
        row = uvp.prune_unmarked(apply=True, now=LATER)["folders"][0]
    finally:   # the old code renamed the folder away: restore the mode wherever it went
        for p in (sub, uvroot / f".{d.name}.deleting" / "sub"):
            if p.exists():
                p.chmod(0o700)
    assert d.is_dir() and (sub / "new.txt").is_file(), row
    assert not (uvroot / f".{d.name}.deleting").exists()
    assert row["old_enough"] is False and row["result"].startswith("kept: cannot read"), row


@pytest.mark.parametrize("copy", ["other-inode", "no-identity"])
def test_a_retry_keeps_a_staged_folder_the_saved_copy_does_not_name(fx, uvroot, copy):
    """B2: a valid saved copy is not enough. other-inode: `.<key>.deleting` holds only
    unrelated.txt and is not the folder the copy names. no-identity: a copy saved before
    identities were kept. Both stay, and so does the key folder (its staging name is taken)."""
    _private(uvroot)
    plan = fx["plans"]["plan-a"]
    base = _envs(plan)
    rec, st = json.loads((base / "owner.json").read_text()), base.stat()
    staged = uvroot / f".{base.name}.deleting"
    if copy == "other-inode":
        rec.update(folder_dev=st.st_dev, folder_ino=st.st_ino)
        staged.mkdir()
        (staged / "unrelated.txt").write_text("not a uv folder\n")
    else:
        base.rename(staged)
    (uvroot / "locks" / f"{base.name}.deleting.json").write_text(json.dumps(rec))
    pt.retire_plan(str(plan))
    out = rsi.load_state(plan)["retired"]
    assert out["uv_cleanup"] == "incomplete" and staged.is_dir(), out
    assert staged.name in [k["folder"] for k in out["uv_cleanup_detail"]["kept"]]
    if copy == "other-inode":
        assert (staged / "unrelated.txt").is_file() and (base / "owner.json").is_file()
    else:
        assert (staged / "owner.json").is_file()


def test_a_folder_swapped_before_the_rename_goes_back_to_its_name(fx, uvroot, tmp_path, monkeypatch):
    """B2: another folder takes the key name after owner.json was read and before the rename.
    The swap check fails, so the swapped folder is renamed back and never left under
    `.<key>.deleting` for a later retry; the checked folder is untouched."""
    _private(uvroot)
    plan = fx["plans"]["plan-a"]
    base = _envs(plan)
    moved = tmp_path / "checked-folder"
    real, done = uvp._read_json, []

    def read_then_swap(name, dir_fd):
        rec = real(name, dir_fd)
        if name == "owner.json" and not done:
            done.append(1)
            base.rename(moved)
            base.mkdir()
            (base / "unrelated.txt").write_text("swapped in\n")
        return rec
    monkeypatch.setattr(uvp, "_read_json", read_then_swap)
    pt.retire_plan(str(plan))
    out = rsi.load_state(plan)["retired"]
    assert out["uv_cleanup"] == "incomplete", out
    assert (base / "unrelated.txt").is_file() and not (uvroot / f".{base.name}.deleting").exists()
    assert (moved / "owner.json").is_file()


def test_a_file_changed_during_the_open_file_check_keeps_the_folder(uvroot, monkeypatch):
    """B3: a file written and closed after the age scan, while lsof runs. The staged folder
    is scanned again under the key lock, renamed back and kept."""
    _private(uvroot)
    (uvroot / "locks").mkdir(parents=True, mode=0o700)
    d = _aged_unmarked(uvroot, days=30)

    def touch_then_idle(path):
        (d / "worker" / "lib" / "x.py").write_text("x = 2\n")
        return True
    monkeypatch.setattr(uvp, "_idle", touch_then_idle)
    row = uvp.prune_unmarked(apply=True, now=LATER)["folders"][0]
    assert row["result"].startswith("kept: something inside changed"), row
    assert d.is_dir() and not (uvroot / f".{d.name}.deleting").exists()


@pytest.mark.parametrize("case", ["old-mtime-new-ctime", "idle"])
def test_a_file_with_an_old_mtime_but_a_new_ctime_is_not_idle(uvroot, case):
    """C3: a file copied with its mtime kept (cp -p, tar, a uv hardlink) has an mtime 30
    days back but a ctime of now: the folder is kept at the first check. KNOWN POSITIVE
    "idle": every mtime and ctime is older than 7 days (clock 40 days ahead): removed."""
    _private(uvroot)
    (uvroot / "locks").mkdir(parents=True, mode=0o700)
    now = time.time() if case == "old-mtime-new-ctime" else LATER
    d = _aged_unmarked(uvroot, days=30)   # every mtime 30 days back, every ctime now
    row = uvp.prune_unmarked(apply=True, now=now)["folders"][0]
    if case == "idle":
        assert row["result"] == "removed" and not d.exists(), row
    else:
        assert row["old_enough"] is False and "result" not in row and d.is_dir(), row


def test_a_ctime_change_during_the_open_file_check_keeps_the_folder(uvroot, monkeypatch):
    """C3: while lsof runs, a file is rewritten and its old mtime put back. Only its ctime
    moved, and the recheck after the staging rename reads ctime too: the folder is renamed
    back and kept."""
    _private(uvroot)
    (uvroot / "locks").mkdir(parents=True, mode=0o700)
    d = _aged_unmarked(uvroot, days=30)
    f = d / "worker" / "lib" / "x.py"

    def rewrite_keep_mtime(path):
        old = f.stat().st_mtime
        time.sleep(0.01)
        f.write_text("x = 3\n")
        os.utime(f, (old, old))
        return True
    monkeypatch.setattr(uvp, "_idle", rewrite_keep_mtime)
    row = uvp.prune_unmarked(apply=True, now=LATER)["folders"][0]
    assert row["result"].startswith("kept: something inside changed during the checks"), row
    assert f.read_text() == "x = 3\n" and not (uvroot / f".{d.name}.deleting").exists()


def test_only_a_finished_sessions_worker_folder_goes_while_the_plan_runs(tmp_path, uvroot):
    """2026-12-22: 35 finished sessions of one unmerged plan held about 70 GB. s01 (DONE) loses
    its worker folder and worker cache; its gate, s02 (DOING) and another plan's session stay. A busy session is left, and a second call finishes it."""
    _private(uvroot)
    plans = build_repo(tmp_path, ("plan-a", "plan-b"))["plans"]
    plan, other = plans["plan-a"], plans["plan-b"]
    done, doing, theirs = _envs(plan, "s01"), _envs(plan, "s02"), _envs(other, "s01")
    (done / "worker" / "f").write_text("x")
    statuses = {"s01": "DONE", "s02": "DOING"}
    with uve.held_lock(f"{done.name}.lock", False, "busy"):
        assert uvp.prune_finished_workers(plan, statuses) == [] and (done / "worker" / "f").exists()
    staged = uvp.prune_finished_workers(plan, statuses)
    assert len(staged) == 2 and not (done / "worker").exists() and not (done / "worker-cache").exists()
    deadline = time.time() + 20
    while any(os.path.exists(p) for p in staged) and time.time() < deadline:
        time.sleep(0.05)
    assert not any(os.path.exists(p) for p in staged)
    assert (done / "gate").is_dir() and (done / "owner.json").is_file()
    assert (doing / "worker").is_dir() and (theirs / "worker").is_dir()
    assert (doing / "worker-cache").is_dir()
    assert uvp.prune_finished_workers(plan, statuses) == []
    uve.ensure_worker_uv_roots(plan, "s01")   # a redispatched session gets a new one
    assert (done / "worker").is_dir()
