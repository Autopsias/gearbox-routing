"""Targeted regression tests for the 3 llm-review-high findings (PR #451)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time

import article_block as ab
import auto_hygiene as ah
import auto_policy as ap
import auto_policy_state as aps
import auto_rework as arw
import pytest
import run
import run_state_io as rsi
import test_auto_hygiene as tah
import test_auto_rework as tarw
import test_auto_triage_dag as tatd
import worktree as wt


def test_quarantine_in_linked_worktree_survives_worktree_remove(tmp_path: Path) -> None:
    fx = tah._init_repo(tmp_path)
    root, plan_dir = fx["root"], fx["plan_dir"]
    linked = tmp_path / "linked-wt"
    wt.git(["worktree", "add", "-q", "-b", "plan/linked-test", str(linked)], root, check=True)
    (linked / "keep.txt").write_text("only copy\n", encoding="utf-8")
    _, wt_git_dir, _ = wt.git(["rev-parse", "--absolute-git-dir"], linked, check=True)

    res = ah.clean_worktree_for_auto_land(linked, plan_dir, ["src/app.py"], wt_git_dir.strip(), session_id="land")
    assert res["status"] == "cleaned" and len(res["quarantined"]) == 1
    qcopy = Path(res["quarantined"][0]["quarantine"])
    sidecar = Path(res["sidecar"])
    assert qcopy.is_file() and sidecar.is_file()
    assert not (linked / "keep.txt").exists()

    wt.git(["worktree", "remove", str(linked)], root, check=True)
    assert qcopy.is_file() and qcopy.read_text(encoding="utf-8") == "only copy\n"
    assert sidecar.is_file()
    sc = json.loads(sidecar.read_text(encoding="utf-8"))
    assert sc["files"][0]["sha256"] == hashlib.sha256(b"only copy\n").hexdigest()


def test_scoped_non_worktree_quarantine_preserves_done_and_owner_files(tmp_path: Path) -> None:
    root = tatd._init_repo(tmp_path / "repo")
    plan_dir = tatd._make_full_plan(
        root, "p-scoped-q",
        [tatd._sess("s01", ["it-1"]), tatd._sess("s02", ["it-2"]), tatd._sess("s03", ["it-3"])],
        [tatd._item("it-1"), tatd._item("it-2"), tatd._item("it-3")],
    )
    ap.set_auto_mode(plan_dir, True)

    def _run_sess(sid: str, result: str, done: list[str], blocked: list[str], writes: dict[str, str] | None = None) -> None:
        tatd._call_json(run.cmd_begin, str(plan_dir), [sid], isolate=False)
        tatd._record_receipt(plan_dir, sid)
        for rel, content in (writes or {}).items():
            (root / rel).write_text(content, encoding="utf-8")
        co = tatd._write_closeout_file(tmp_path / f"{sid}.txt", sid, result, done, blocked)
        tatd._call_json(run.cmd_apply, str(plan_dir), sid, str(co))
        rsi.release_lock(plan_dir)

    _run_sess("s01", "DONE", ["it-1"], [], {"app.py": "x = 42  # s01 DONE work\n"})
    (root / "owner_notes.txt").write_text("owner file\n", encoding="utf-8")
    _run_sess("s02", "BLOCKED", [], ["it-2"], {"s02_only.py": "broken = True\n"})

    tatd._call_json(run.cmd_begin, str(plan_dir), ["s03"], isolate=False)
    rsi.release_lock(plan_dir)
    assert (root / "app.py").read_text(encoding="utf-8") == "x = 42  # s01 DONE work\n"
    assert (root / "owner_notes.txt").read_text(encoding="utf-8") == "owner file\n"
    assert not (root / "s02_only.py").exists()


def test_on_resume_only_reopens_doing_sessions_not_land_or_todo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir = tmp_path / "resume_doing_only"
    pdir.mkdir()
    s1 = tarw._verify_sess(["rev"], max_rework=1)
    s1["id"] = "s01"
    s2 = tarw._verify_sess(["rev"], max_rework=1)
    s2["id"] = "s02"
    plan_dir = tarw.make_plan(pdir, [s1, s2], gates={"rev": {"kind": "skill", "skill": "code-review", "args": ""}})
    ab.apply_mutation(plan_dir / "PLAN.html", "s02", status="PARTIAL", note="partial")
    t0 = 1_700_000_000.0
    monkeypatch.setattr(time, "time", lambda: t0)
    ap.set_auto_mode(plan_dir, True)
    ap.clock_start(plan_dir, "land", now=t0)
    ap.clock_pause(plan_dir, "land", now=t0 + 10.0)
    ap.clock_start(plan_dir, "s01", now=t0)
    ap.clock_pause(plan_dir, "s01", now=t0 + 5.0)
    ap.clock_start(plan_dir, "s02", now=t0)
    ap.clock_pause(plan_dir, "s02", now=t0 + 6.0)

    arw.on_resume(plan_dir)
    clk = aps._load_clock(plan_dir)
    assert clk["sessions"]["land"]["intervals"] == [[t0, t0 + 10.0]]
    assert clk["sessions"]["s01"]["intervals"] == [[t0, t0 + 5.0]]
    assert clk["sessions"]["s02"]["intervals"] == [[t0, t0 + 6.0]]

    monkeypatch.setattr(time, "time", lambda: t0 + 3600.0)
    assert ap.clock_elapsed(plan_dir, "land")["plan_active_elapsed_s"] == 10.0
    assert arw.check_wall_clock_expiry(plan_dir, "land") is None
