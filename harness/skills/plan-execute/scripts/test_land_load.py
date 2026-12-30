"""LND-01 (land_load.run_with_retry) — a land test gate that hit its OWN time limit runs once
more as a fresh attempt with a raised limit, when its registry entry says `retry_on_timeout`.

Real git, real `run.py`, on the shared `_land_fixture`; the gate helpers come from test_land_repair.py.
A timed-out gate is a script that `exec sleep`s (so the kill leaves no pipe holder behind); the
limits are small and the retry limit (factor x limit) is wide, so load cannot fail a retry that should pass.

    pytest skills/plan-execute/scripts/test_land_load.py -q
"""

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land_load as lld  # noqa: E402
import review_context as rvs  # noqa: E402
import ship_locks as sl  # noqa: E402
from _land_fixture import build_repo, isolate, work  # noqa: E402
from land_test_support import _inproc_session  # noqa: E402,F401
from test_land_repair import _gate, _land, _state  # noqa: E402

RETRY = {"factor": 3}
HANG = "exec sleep 600"


def _setup(tmp_path, body, timeout=3, **kw):
    gate = {**_gate(tmp_path, body, **kw), "timeout": timeout}
    iso = isolate(build_repo(tmp_path, gates={"ci-gate": gate}, built=True), "plan-a")
    work(iso["tree"], "f.txt", "x\n")
    return iso


def _runs(tmp_path):
    p = Path(tmp_path) / "runs.txt"
    return len(p.read_text().splitlines()) if p.exists() else 0


def _hang_once(tmp_path):
    flag = Path(tmp_path) / "slow"
    flag.touch()
    return f"if [ -f {flag} ]; then rm {flag}; {HANG}; fi"


def _ci(iso):
    return {g["gate_id"]: g for g in _state(iso)["gates"]}["ci-gate"]


def test_timeout_then_full_pass_is_pass_with_the_retry_in_the_history(tmp_path):
    iso = _setup(tmp_path, _hang_once(tmp_path), retry_on_timeout=RETRY)
    rc, out = _land(iso)
    assert out.get("kind") != "gate-indeterminate" and out.get("action") == "land-awaits-review", out
    rec = _ci(iso)
    assert rec["outcome"] == "pass" and _runs(tmp_path) == 2
    first, second = rec["attempts"]
    assert (first["outcome"], first["timed_out"], first["limit_s"]) == ("skipped", True, 3)
    assert (second["outcome"], second["limit_s"]) == ("pass", 9)   # a fresh attempt, 3 x the limit
    assert _state(iso)["argv_gates"]["ci-gate"]["outcome"] == "pass"   # cached: the verdict word stays "pass"


def test_timeout_twice_is_gate_indeterminate_and_a_hung_retry_stops_at_the_raised_limit(tmp_path):
    iso = _setup(tmp_path, HANG, timeout=2, retry_on_timeout={"factor": 2})
    rc, out = _land(iso)
    assert out.get("kind") == "gate-indeterminate", out
    first, second = _ci(iso)["attempts"]
    assert (first["limit_s"], second["limit_s"]) == (2, 4)
    assert second["timed_out"] and second["wall_s"] < 60, second   # killed at 4 s, not 600 s of sleep
    assert _runs(tmp_path) == 2                                      # retried once, never twice
    assert "argv_gates" not in _state(iso) or "ci-gate" not in _state(iso)["argv_gates"]


def test_the_queue_wait_is_read_from_both_start_messages():
    """A gate of one process takes cores and no slot, so govrun names cores there."""
    for said in ("govrun: acquired shared after 7s", "govrun: acquired 1 cores after 7s"):
        assert lld._WAITED.findall(said) == ["7"]


def test_a_real_failure_is_not_retried(tmp_path):
    iso = _setup(tmp_path, 'echo "FAILED tests/t.py::test_a - boom"; exit 1', retry_on_timeout=RETRY)
    rc, out = _land(iso)
    assert out.get("action") != "land-awaits-review", out
    assert _ci(iso)["outcome"] == "fail" and "attempts" not in _ci(iso)


def test_non_timeout_skip_is_not_retried(tmp_path):
    iso = _setup(tmp_path, "exit 2", retry_on_timeout=RETRY, indeterminate_exit=2)
    rc, out = _land(iso)
    assert out.get("kind") == "gate-indeterminate", out
    assert _ci(iso)["outcome"] == "skipped" and not _ci(iso)["timed_out"]
    assert _runs(tmp_path) == 1


def test_review_gate_timeout_is_not_retried(tmp_path):
    # Declaring retry_on_timeout on a review gate (the exclude var marks one) changes nothing.
    iso = _setup(tmp_path, HANG, timeout=2, retry_on_timeout=RETRY, env_allowlist=[rvs.EXCLUDE_ENV])
    rc, out = _land(iso)
    assert out.get("kind") == "gate-indeterminate", out
    assert _ci(iso)["outcome"] == "skipped" and _ci(iso)["timed_out"] and "attempts" not in _ci(iso)
    assert _runs(tmp_path) == 1


def test_retry_respects_fixed_hold_expiry_during_queue_wait(tmp_path, monkeypatch):
    # The lease runs 12 s from each renewal. The first attempt (stuck in the queue, then killed)
    # leaves about 7 s. The retry needs 10 s, so it parks, although a renewal would give it 12 s:
    # the cutoff is the expiry read BEFORE the retry renews, never the renewed one.
    monkeypatch.setattr(sl, "_lease_seconds", lambda guarded: 12)
    monkeypatch.setattr(lld, "GRACE_S", 0)
    iso = _setup(tmp_path, HANG, timeout=5, retry_on_timeout={"factor": 2})
    rc, out = _land(iso)
    assert out.get("kind") == "gate-indeterminate", out
    assert _runs(tmp_path) == 1
    assert "not retried" in _ci(iso)["excerpt"]


def test_unreadable_lease_expiry_parks_even_with_a_phase2_deadline_open(tmp_path, monkeypatch):
    # No readable lease means no proof the retry fits: park. The phase-2 deadline is only an extra bound.
    monkeypatch.setattr(lld, "_lease_left", lambda plan_dir, ctx: None)
    monkeypatch.setattr(lld.lst, "remaining", lambda: 5000.0)
    iso = _setup(tmp_path, HANG, timeout=2, retry_on_timeout={"factor": 2})
    rc, out = _land(iso)
    assert out.get("kind") == "gate-indeterminate", out
    assert _runs(tmp_path) == 1
    assert "not retried" in _ci(iso)["excerpt"]
