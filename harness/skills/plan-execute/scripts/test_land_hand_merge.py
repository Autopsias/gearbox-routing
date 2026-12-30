"""A pull request merged by hand before the plan's gates vouched for it can close (issue 892).
Real git; only `gh` is faked (the test_land_pr fixtures)."""
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land  # noqa: E402
import land_hand_merge as lhm  # noqa: E402
import land_state as lst  # noqa: E402

HEAD, OLD = "a" * 40, "b" * 40


def answer(monkeypatch, tmp_path, checks=("SUCCESS",), note="main CI green", decision="verified-on-box", **st):
    saved = []
    pr = {"state": "MERGED", "headRefOid": HEAD, "baseRefName": "main",
          "statusCheckRollup": [{"conclusion": c} for c in checks]}
    monkeypatch.setattr(lhm.lpm, "gh_object", lambda *_a: pr)
    monkeypatch.setattr(lst, "save", lambda _d, _c, s: saved.append(s))
    monkeypatch.setattr(lhm.rsi, "log_event", lambda *_a, **_k: None)
    state = {"state": "parked", "park": {"kind": "pr-merged-unexpected"}, "pr_url": "u", "pr_head": HEAD, **st}
    return lhm.answer(tmp_path, {"root": str(tmp_path), "default": "main", "slug": "p"}, state, decision, note), saved


@pytest.mark.parametrize("extra", [{}, {"pr_head": OLD, "pr_gated": {"head": OLD, "red": ["g"], "gate_key": "k"}}],
                         ids=["no-finished-run", "commits-after-the-checked-one"])
def test_the_owner_note_and_green_ci_accept_a_hand_merge(monkeypatch, tmp_path, extra):
    out, saved = answer(monkeypatch, tmp_path, **extra)
    assert out["action"] == "land-verified" and saved[0]["hand_merge"]["head"] == HEAD, out


@pytest.mark.parametrize("bad", [{"checks": ("SUCCESS", "FAILURE")}, {"checks": ()}, {"note": " "},
                                 {"decision": "blocked"}], ids=["red-ci", "no-ci", "no-note", "blocked"])
def test_a_hand_merge_is_refused_without_green_ci_and_a_note(monkeypatch, tmp_path, bad):
    out, saved = answer(monkeypatch, tmp_path, **bad)
    assert out["action"] == "error" and not saved, out


def test_red_gates_on_the_checked_head_keep_their_own_answer(monkeypatch, tmp_path):
    out, saved = answer(monkeypatch, tmp_path, pr_gated={"head": HEAD, "red": ["g"], "gate_key": "k"})
    assert out is None and not saved
    assert land.lhm is lhm
