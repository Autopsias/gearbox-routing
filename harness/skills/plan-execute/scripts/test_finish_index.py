"""FIN-01 — guarded keep-through-fast-forward for ``_plans_index.md``.

Real bare-origin git fixtures (no mocks of git).

    scripts/pytest-m -q -p no:cacheprovider skills/plan-execute/scripts/test_finish_index.py
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import finish  # noqa: E402
import finish_index as fi  # noqa: E402
import finish_notes as fn  # noqa: E402
import finish_record as fr  # noqa: E402
import test_finish as tf  # noqa: E402
from _land_fixture import local_main, main_side  # noqa: E402
from test_finish import _arm, _dirty_record  # noqa: E402
from worktree import git  # noqa: E402

fx, ci = tf.fx, tf.ci
REL = "_plans/plan-a"


def _row(slug, note="running"):
    return f"- [{slug}](_plans/{slug}/PLAN.html) — {note}\n"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _checkout(ctx, target, *, apply=True, lease_ok=lambda: True, proposed=None):
    return fr.checkout(ctx, REL, target, lambda p: fr.blob(ctx["root"], target, p),
                       apply=apply, lease_ok=lease_ok, proposed=proposed)


def _push_index(fx, content, msg="origin index"):
    sha = main_side(fx, fr.INDEX, content)
    git(["fetch", "origin", "main"], fx["root"], check=True)
    return sha


def _sidecars(fx, slug="plan-a"):
    return fi._load_sidecars(fx["root"], slug)


def test_index_keep_preserves_other_plans_rows_and_quarantines(fx, ci):
    """(i) 3 other plans' rows in local index, origin adds line local already has."""
    ctx = _arm(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    added = _row("plan-a", "A, complete")
    origin_text = base.replace(_row("plan-a", "A, running"), added)
    target = _push_index(fx, origin_text)
    local_text = origin_text + _row("p1") + _row("p2") + _row("p3")
    idx = fx["root"] / fr.INDEX
    idx.write_text(local_text)
    want_bytes = idx.read_bytes()
    co = _checkout(ctx, target)
    assert co["status"] == "fast-forwarded", co
    assert (co["kept"], co["kept_failed"], co["index_overlap"], co["index_outcome"]) == (
        [fr.INDEX], [], True, "kept")
    assert local_main(fx) == target
    assert idx.read_bytes() == want_bytes
    scs = _sidecars(fx)
    assert len(scs) == 1
    sc = scs[0][1]
    assert sc["status"] == "done" and _sha(Path(sc["quarantine"]).read_bytes()) == _sha(want_bytes)


def test_index_keep_blocks_when_origin_adds_line_local_lacks(fx, ci):
    """(ii) origin adds a line the local file lacks -> blocked, untouched."""
    ctx = _arm(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    target = _push_index(fx, base + _row("from-origin"))
    idx = fx["root"] / fr.INDEX
    local_text = base + _row("p1")
    idx.write_text(local_text)
    before = local_main(fx)
    co = _checkout(ctx, target)
    assert co["status"] == "blocked" and co["index_outcome"] == "blocked"
    assert idx.read_text() == local_text and local_main(fx) == before


def test_index_keep_blocks_when_origin_deletes_row(fx, ci):
    """(ii-b) origin deletes another plan's row that local still holds -> blocked."""
    ctx = _arm(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    target = _push_index(fx, base.replace(_row("other", "O, running"), ""))
    idx = fx["root"] / fr.INDEX
    local_text = base + _row("p1")
    idx.write_text(local_text)
    co = _checkout(ctx, target)
    assert co["status"] == "blocked" and idx.read_text() == local_text


def test_index_keep_reports_kept_failed_when_concurrent_writer_edits_after_merge(
        fx, ci, monkeypatch):
    """(ii-c) another writer rewrites index after merge before write-back -> kept_failed."""
    ctx = _arm(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    origin_text = base + _row("landed")
    target = _push_index(fx, origin_text)
    idx = fx["root"] / fr.INDEX
    local_text = origin_text + _row("p1")
    idx.write_text(local_text)
    real_wb = fi.write_back_kept

    def concurrent_write(owner, tsha, path, saved, exe):
        (Path(owner) / path).write_text(origin_text + _row("concurrent-writer"))
        return real_wb(owner, tsha, path, saved, exe)

    monkeypatch.setattr(fi, "write_back_kept", concurrent_write)
    co = _checkout(ctx, target)
    assert co["status"] == "fast-forwarded" and co["index_outcome"] == "kept_failed"
    assert co["kept"] == [] and len(co["kept_failed"]) == 1
    kf = co["kept_failed"][0]
    assert kf["path"] == fr.INDEX and Path(kf["quarantine"]).read_text() == local_text
    assert idx.read_text() == origin_text + _row("concurrent-writer")


@pytest.mark.parametrize("case,head_t,target_t,local_t,expect", [
    ("reorder", "A\nB\n", "A\nB\nC\n", "B\nA\nC\nD\n", "blocked"),
    ("out-of-order-above", "A\n", "A\nB\n", "B\nA\n", "blocked"),
    ("missing-dup", "base\n", "base\nnew\nnew\n", "base\nnew\nother\n", "blocked"),
    ("extra-new-dup", "base\n", "base\nnew\n", "base\nnew\nnew\n", "blocked"),
    ("extra-existing-dup", "A\nB\nA\n", "A\nB\nA\nA\n", "A\nB\nA\nA\nA\n", "blocked"),
    ("valid-repeated-insert", "A\nA\nA\n", "A\nB\nB\nA\nA\n", "A\nB\nB\nA\nA\nC\n", "fast-forwarded"),
])
def test_index_keep_rejects_reorder_and_missing_duplicate(
        fx, ci, case, head_t, target_t, local_t, expect):
    """(ii-d) subsequence and per-line count checks."""
    ctx = _arm(fx)
    idx = fx["root"] / fr.INDEX
    idx.write_text(head_t)
    git(["commit", "-qam", f"head-{case}"], fx["root"], check=True)
    git(["push", "-q", "origin", "main"], fx["root"], check=True)
    target = _push_index(fx, target_t)
    idx.write_text(local_t)
    co = _checkout(ctx, target)
    assert co["status"] == expect, (case, co)
    assert idx.read_text() == local_t


def test_checkout_keeps_index_when_origin_replaces_own_row(fx, ci):
    """(ii-e) HEAD has old row for this plan, origin replaces it, local has new + 3 others."""
    ctx = _arm(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    origin_text = base.replace(_row("plan-a", "A, running"), _row("plan-a", "A, done"))
    target = _push_index(fx, origin_text)
    local_text = origin_text + _row("p1") + _row("p2") + _row("p3")
    idx = fx["root"] / fr.INDEX
    idx.write_text(local_text)
    co = _checkout(ctx, target)
    assert co["status"] == "fast-forwarded" and co["kept"] == [fr.INDEX]
    assert idx.read_text() == local_text


def test_index_keep_blocks_local_executable_bit_change(fx, ci):
    """(ii-f) chmod +x on local index blocks with no change."""
    ctx = _arm(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    origin_text = base + _row("landed")
    target = _push_index(fx, origin_text)
    idx = fx["root"] / fr.INDEX
    local_text = origin_text + _row("p1")
    idx.write_text(local_text)
    idx.chmod(0o755)
    co = _checkout(ctx, target)
    assert co["status"] == "blocked" and (idx.stat().st_mode & 0o100)
    assert idx.read_text() == local_text


def test_checkout_blocks_when_index_is_staged_after_classification(fx, ci):
    """(ii-g) staging index after classification and before restore blocks cleanly."""
    ctx = _arm(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    origin_text = base + _row("landed")
    target = _push_index(fx, origin_text)
    idx = fx["root"] / fr.INDEX
    local_text = origin_text + _row("p1")
    idx.write_text(local_text)
    before = local_main(fx)

    def stage_then_ok():
        git(["add", fr.INDEX], fx["root"], check=True)
        return True

    co = _checkout(ctx, target, lease_ok=stage_then_ok)
    assert co["status"] == "blocked" and co["blocking"][0]["why"] == "staged"
    assert local_main(fx) == before and idx.read_text() == local_text
    assert any(xy[0] == "M" and p == fr.INDEX for xy, p in fr._porcelain(fx["root"]))


@pytest.mark.parametrize("mode", ["existing-attr", "incoming-attr", "autocrlf-true", "autocrlf-yes"])
def test_checkout_blocks_crlf_converted_index(fx, ci, mode):
    """(ii-h) all four CRLF/EOL conversion triggers block before any mutation."""
    ctx = _arm(fx)
    if mode == "existing-attr":
        (fx["root"] / ".gitattributes").write_text("_plans_index.md text eol=crlf\n")
        git(["add", ".gitattributes"], fx["root"], check=True)
        git(["commit", "-qm", "attr"], fx["root"], check=True)
        git(["push", "-q", "origin", "main"], fx["root"], check=True)
    elif mode == "autocrlf-true":
        git(["config", "core.autocrlf", "true"], fx["root"], check=True)
    elif mode == "autocrlf-yes":
        git(["config", "core.autocrlf", "yes"], fx["root"], check=True)
    base = (fx["root"] / fr.INDEX).read_text()
    origin_text = base + _row("landed")
    if mode == "incoming-attr":
        main_side(fx, ".gitattributes", "_plans_index.md text eol=crlf\n")
    target = _push_index(fx, origin_text)
    idx = fx["root"] / fr.INDEX
    local_text = origin_text + _row("p1")
    idx.write_text(local_text)
    before = local_main(fx)
    co = _checkout(ctx, target)
    assert co["status"] == "blocked" and co["kept_failed"] == []
    assert local_main(fx) == before and idx.read_text() == local_text


def test_differing_non_index_file_still_blocks(fx, ci):
    """(iii) a differing non-index file blocks."""
    ctx = _arm(fx)
    target = main_side(fx, "shared.txt", "origin\n")
    git(["fetch", "origin", "main"], fx["root"], check=True)
    (fx["root"] / "shared.txt").write_text("local\n")
    co = _checkout(ctx, target)
    assert co["status"] == "blocked" and (fx["root"] / "shared.txt").read_text() == "local\n"


def test_failed_index_merge_preserves_newer_edit_and_original_backup(fx, ci, monkeypatch):
    """(iv) TimeoutExpired: (a) HEAD unchanged rolls back; (b) HEAD moved enters write-back."""
    ctx = _arm(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    origin_text = base + _row("landed")
    target = _push_index(fx, origin_text)
    idx = fx["root"] / fr.INDEX
    local_text = origin_text + _row("p1")
    idx.write_text(local_text)
    real_git = fi.git

    def timeout_before_move(argv, cwd, **kw):
        if argv[:2] == ["merge", "--ff-only"]:
            raise subprocess.TimeoutExpired(argv, 600)
        return real_git(argv, cwd, **kw)

    monkeypatch.setattr(fi, "git", timeout_before_move)
    co = _checkout(ctx, target)
    assert (co["status"], co["index_outcome"]) == ("ff-failed", "blocked")
    assert idx.read_text() == local_text
    assert Path(_sidecars(fx)[-1][1]["quarantine"]).read_text() == local_text

    def timeout_after_move(argv, cwd, **kw):
        if argv[:2] == ["merge", "--ff-only"]:
            real_git(argv, cwd, **kw)
            raise subprocess.TimeoutExpired(argv, 600)
        return real_git(argv, cwd, **kw)

    monkeypatch.setattr(fi, "git", timeout_after_move)
    co2 = _checkout(ctx, target)
    assert (co2["status"], co2["kept"], co2["index_outcome"]) == ("fast-forwarded", [fr.INDEX], "kept")
    assert local_main(fx) == target and idx.read_text() == local_text


def _seed_pending(fx, old_head, target, saved_bytes, status="pending", reported=False):
    sc_path, sc = fi._create_quarantine(
        fx["root"], "plan-a", old_head, target, fr.INDEX, saved_bytes, 0o644, False)
    if status != "pending" or reported:
        sc = fi._set_status(sc_path, sc, status, reported=reported)
    return sc_path, sc


@pytest.mark.parametrize("boundary", ["b1-pre-mutate", "b2-post-restore", "b3-post-ff",
                                      "b4-post-replace", "b5-done-before-save", "b6-kept-failed"])
def test_checkout_retry_recovers_interrupted_index_keep(fx, ci, boundary):
    """(iv-b) all 6 interruption boundaries."""
    ctx = _arm(fx)
    old_head = local_main(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    origin_text = base + _row("landed")
    target = _push_index(fx, origin_text)
    local_bytes = (origin_text + _row("p1")).encode()
    idx = fx["root"] / fr.INDEX
    if boundary == "b1-pre-mutate":
        idx.write_bytes(local_bytes)
        sc_path, _ = _seed_pending(fx, old_head, target, local_bytes)
        co = _checkout(ctx, target)
        assert co["status"] == "fast-forwarded" and co["kept"] == [fr.INDEX]
        assert json.loads(sc_path.read_text())["status"] == "aborted"
        assert idx.read_bytes() == local_bytes
    elif boundary == "b2-post-restore":
        sc_path, _ = _seed_pending(fx, old_head, target, local_bytes)
        co = _checkout(ctx, target)
        assert co["status"] == "fast-forwarded" and co["kept"] == [fr.INDEX]
        assert json.loads(sc_path.read_text())["status"] == "rolled_back"
        assert idx.read_bytes() == local_bytes
    elif boundary == "b3-post-ff":
        git(["merge", "--ff-only", target], fx["root"], check=True)
        sc_path, _ = _seed_pending(fx, old_head, target, local_bytes)
        co = _checkout(ctx, target)
        assert (co["status"], co["kept"], co["index_outcome"]) == ("fast-forwarded", [fr.INDEX], "kept")
        assert json.loads(sc_path.read_text())["status"] == "done" and idx.read_bytes() == local_bytes
    elif boundary == "b4-post-replace":
        git(["merge", "--ff-only", target], fx["root"], check=True)
        idx.write_bytes(local_bytes)
        sc_path, _ = _seed_pending(fx, old_head, target, local_bytes)
        co = _checkout(ctx, target)
        assert (co["status"], co["kept"], co["index_outcome"]) == ("fast-forwarded", [fr.INDEX], "kept")
        assert json.loads(sc_path.read_text())["status"] == "done"
    elif boundary == "b5-done-before-save":
        git(["merge", "--ff-only", target], fx["root"], check=True)
        idx.write_bytes(local_bytes)
        _seed_pending(fx, old_head, target, local_bytes, status="done")
        co = _checkout(ctx, target)
        assert (co["status"], co["kept"], co["index_overlap"], co["index_outcome"]) == (
            "fast-forwarded", [fr.INDEX], True, "kept")
    else:
        git(["merge", "--ff-only", target], fx["root"], check=True)
        sc_path, sc = _seed_pending(fx, old_head, target, local_bytes, status="kept_failed", reported=False)
        out = finish.finish(fx["plan"], timeout_s=0)
        assert out["checkout"]["status"] == "fast-forwarded"
        assert out["checkout"]["index_outcome"] == "kept_failed"
        assert sc["quarantine"] in out["brief"]
        assert json.loads(sc_path.read_text())["reported"] is True
        ev = [json.loads(ln) for ln in (fx["plan"] / "run.ndjson").read_text().splitlines()]
        assert any(e["event"] == "plan_finish" and e["index_outcome"] == "kept_failed"
                   and e["target_sha"] == target for e in ev)


def test_recovery_guards_staged_newer_target_and_report_only(fx, ci, monkeypatch):
    """(iv-b) extras: staged MM blocks, newer target preserves failed recovery, apply=False is RO."""
    ctx = _arm(fx)
    old_head = local_main(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    origin_text = base + _row("landed")
    t1 = _push_index(fx, origin_text)
    local_bytes = (origin_text + _row("p1")).encode()
    idx = fx["root"] / fr.INDEX
    # (c) apply=False leaves worktree, index, and sidecar untouched
    sc_path, _ = _seed_pending(fx, old_head, t1, local_bytes)
    before_sc = sc_path.read_text()
    co_ro = _checkout(ctx, t1, apply=False)
    assert co_ro["status"] == "blocked" and co_ro["blocking"][0]["why"] == "pending-quarantine"
    assert sc_path.read_text() == before_sc and idx.read_text() == base
    # (a) staged MM blocks with worktree and staged blob unchanged
    idx.write_text(base + "staged-line\n")
    git(["add", fr.INDEX], fx["root"], check=True)
    idx.write_text(base + "worktree-line\n")
    co_mm = _checkout(ctx, t1)
    assert co_mm["status"] == "blocked" and co_mm["blocking"][0]["why"] == "staged"
    assert idx.read_text() == base + "worktree-line\n"
    assert git(["show", f":{fr.INDEX}"], fx["root"], strip=False)[1] == base + "staged-line\n"
    git(["reset", "-q", "HEAD", "--", fr.INDEX], fx["root"], check=True)
    git(["checkout", "HEAD", "--", fr.INDEX], fx["root"], check=True)
    # (b) newer target T2 while recovery for T1 fails -> both preserved across crash & restart
    git(["merge", "--ff-only", t1], fx["root"], check=True)
    t2 = main_side(fx, "unrelated.txt", "hello\n")
    git(["fetch", "origin", "main"], fx["root"], check=True)
    real_wb = fi.write_back_kept
    monkeypatch.setattr(fi, "write_back_kept", lambda *a, **k: (False, "injected"))
    co_t2 = _checkout(ctx, t2)
    monkeypatch.setattr(fi, "write_back_kept", real_wb)
    assert co_t2["status"] == "fast-forwarded" and local_main(fx) == t2
    assert co_t2["target_sha"] == t2 and co_t2["index_outcome"] == "kept_failed"
    assert len(co_t2["kept_failed"]) == 1 and json.loads(sc_path.read_text())["reported"] is False
    # Simulate restart after crash before steps_done_at/event: reset HEAD to t1 and re-run finish
    git(["reset", "-q", "--hard", t1], fx["root"], check=True)
    out = finish.finish(fx["plan"], timeout_s=0)
    assert out["checkout"]["status"] == "fast-forwarded" and local_main(fx) == t2
    assert json.loads(sc_path.read_text())["quarantine"] in out["brief"]
    assert json.loads(sc_path.read_text())["reported"] is True
    ev = [json.loads(ln) for ln in (fx["plan"] / "run.ndjson").read_text().splitlines()]
    assert any(e["event"] == "plan_finish" and e["target_sha"] == t1
               and e["index_outcome"] == "kept_failed" for e in ev)


def test_report_only_preview_reports_would_keep_and_changes_nothing(fx, ci):
    """(v) report-only preview with dirty index and HEAD == origin_sha."""
    _dirty_record(fx)
    idx = fx["root"] / fr.INDEX
    idx.write_text(idx.read_text() + _row("concurrent"))
    before_bytes, before_head = idx.read_bytes(), local_main(fx)
    out = finish.finish(fx["plan"], timeout_s=0)
    assert out["mode"] == "report-only"
    assert out["checkout"]["status"] == "would-fast-forward"
    assert out["checkout"]["index_overlap"] is True
    assert out["checkout"]["index_outcome"] == "none"
    assert "Would keep: ['_plans_index.md']" in out["brief"]
    assert idx.read_bytes() == before_bytes and local_main(fx) == before_head


def test_second_kept_finish_with_identical_inputs_keeps_both_quarantine_copies(fx, ci):
    """(vi) identical bytes & commits on retry create two distinct quarantine copies."""
    ctx = _arm(fx)
    old_head = local_main(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    origin_text = base + _row("landed")
    target = _push_index(fx, origin_text)
    local_bytes = (origin_text + _row("p1")).encode()
    idx = fx["root"] / fr.INDEX
    idx.write_bytes(local_bytes)
    assert _checkout(ctx, target)["status"] == "fast-forwarded"
    git(["reset", "-q", "--hard", old_head], fx["root"], check=True)
    idx.write_bytes(local_bytes)
    assert _checkout(ctx, target)["status"] == "fast-forwarded"
    scs = _sidecars(fx)
    assert len(scs) == 2
    assert len({s["quarantine"] for _, s in scs}) == 2
    assert all(Path(s["quarantine"]).read_bytes() == local_bytes for _, s in scs)


@pytest.mark.parametrize("fail_fn", ["replace", "copymode"])
def test_checkout_reports_kept_failed_when_replace_raises(fx, ci, monkeypatch, fail_fn):
    """(vii) os.replace or shutil.copymode raising leaves no temp file and reports kept_failed."""
    ctx = _arm(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    origin_text = base + _row("landed")
    target = _push_index(fx, origin_text)
    idx = fx["root"] / fr.INDEX
    idx.write_text(origin_text + _row("p1"))
    real_replace = os.replace

    def boom_replace(src, dst):
        if Path(dst).name == fr.INDEX:
            raise OSError("replace failed")
        return real_replace(src, dst)

    if fail_fn == "replace":
        monkeypatch.setattr(os, "replace", boom_replace)
    else:
        monkeypatch.setattr(shutil, "copymode", lambda *a: (_ for _ in ()).throw(OSError("chmod")))
    co = _checkout(ctx, target)
    assert (co["status"], co["index_outcome"]) == ("fast-forwarded", "kept_failed")
    assert len(co["kept_failed"]) == 1 and Path(co["kept_failed"][0]["quarantine"]).is_file()
    assert not list(fx["root"].glob(".finish-index-*"))


def test_checkout_preserves_executable_index_mode(fx, ci):
    """(viii) executable index keeps mode 100755 after write-back."""
    ctx = _arm(fx)
    idx = fx["root"] / fr.INDEX
    idx.chmod(0o755)
    git(["add", fr.INDEX], fx["root"], check=True)
    git(["commit", "-qm", "exec index"], fx["root"], check=True)
    git(["push", "-q", "origin", "main"], fx["root"], check=True)
    base = idx.read_text()
    origin_text = base + _row("landed")
    target = _push_index(fx, origin_text)
    idx.write_text(origin_text + _row("p1"))
    idx.chmod(0o755)
    co = _checkout(ctx, target)
    assert co["status"] == "fast-forwarded" and co["kept"] == [fr.INDEX]
    assert (idx.stat().st_mode & 0o777) == 0o755


def test_brief_prints_kept_and_kept_failed_lines():
    """finish_notes.brief prints kept and kept_failed lines."""
    out = {"plan": "plan-a", "mode": "apply", "action": "finished", "plan_dir": "/p",
           "checkout": {"owner": "/repo", "status": "fast-forwarded", "blocking": [],
                        "command": None, "kept": ["_plans_index.md"],
                        "kept_failed": [{"path": "_plans_index.md", "quarantine": "/q/_plans_index.md",
                                         "command": "cp /q/_plans_index.md /repo/_plans_index.md"}]}}
    text = fn.brief(out, [])
    assert "kept your edits to _plans_index.md" in text
    assert "/q/_plans_index.md" in text and "cp /q/_plans_index.md /repo/_plans_index.md" in text


def test_checkout_blocks_late_index_write_during_restore_loop(fx, ci, monkeypatch):
    """Recheck runs after the restore loop, so a late index write blocks instead of being lost."""
    ctx = _arm(fx)
    base = (fx["root"] / fr.INDEX).read_text()
    origin_text = base + _row("plan-a")
    _push_index(fx, origin_text)
    plan_file = f"{REL}/PLAN.html"
    target = main_side(fx, plan_file, "<html>updated</html>\n")
    git(["fetch", "origin", "main"], fx["root"], check=True)
    (fx["root"] / plan_file).write_text("<html>updated</html>\n")
    idx = fx["root"] / fr.INDEX
    idx.write_text(origin_text + _row("p1"))
    real_unchanged = fr._unchanged

    def _hook(owner, sha, target_bytes, path):
        ok = real_unchanged(owner, sha, target_bytes, path)
        if path == plan_file:
            idx.write_text(idx.read_text() + _row("late-writer"))
        return ok

    monkeypatch.setattr(fr, "_unchanged", _hook)
    old_head = local_main(fx)
    co = _checkout(ctx, target)
    assert co["status"] == "blocked"
    assert co["blocking"] == [{"path": fr.INDEX, "why": "differs-from-origin", "plan": None}]
    assert local_main(fx) == old_head
    assert "late-writer" in idx.read_text()
    assert _sidecars(fx)[-1][1]["status"] == "aborted"
