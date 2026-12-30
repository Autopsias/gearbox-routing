"""The session time limit and the machine check that `run.py begin` adds to a dispatch."""

from pathlib import Path

import pytest

import dispatch_limits as dl


def test_stamp_gives_the_worker_a_deadline_and_the_orchestrator_a_timer(monkeypatch):
    monkeypatch.delenv("PLAN_EXECUTE_SESSION_LIMIT_MIN", raising=False)
    member = {"id": "s01", "backend": "claude", "prompt_text": "Do the work."}
    dl.stamp(member, now=1000)
    assert member["deadline_epoch"] == 1000 + 60 * 60
    assert member["limit_cmd"].endswith(f"dispatch_limits.py\" {member['deadline_epoch']} s01")
    assert member["prompt_text"].startswith("TIME LIMIT") and "PARTIAL" in member["prompt_text"]
    assert member["prompt_text"].endswith("Do the work.")


def test_a_codex_member_gets_the_timer_and_keeps_its_prompt(monkeypatch):
    monkeypatch.delenv("PLAN_EXECUTE_SESSION_LIMIT_MIN", raising=False)
    wrapper = {"id": "s01", "backend": "codex", "prompt_text": "Relay."}
    bare = {"id": "s02", "backend": "codex"}
    dl.stamp(wrapper)
    dl.stamp(bare)
    assert wrapper["prompt_text"] == "Relay." and wrapper["limit_cmd"]
    assert "prompt_text" not in bare and bare["limit_cmd"]


def test_limit_zero_leaves_the_member_alone(monkeypatch):
    monkeypatch.setenv("PLAN_EXECUTE_SESSION_LIMIT_MIN", "0")
    member = {"id": "s01", "prompt_text": "Do the work."}
    dl.stamp(member)
    assert member == {"id": "s01", "prompt_text": "Do the work."}


def _probe(swap, most, procs):
    out = {"vm.swapusage": swap, "kern.maxprocperuid": str(most), "uid=": f"{dl.os.getuid()}\n" * procs}
    return lambda argv: out[argv[-1]]


def test_machine_warning_names_each_overload():
    text = dl.machine_warning(
        run=_probe("total = 13619.20M  used = 12185.60M  free = 1433.60M  (encrypted)", 100, 90),
        cpu=lambda: (0.97, 0.90))
    assert "97% busy (limit 90%)" in text and "11.9 of 13.3 GB" in text and "90 of 100" in text


def test_machine_warning_is_quiet_on_a_healthy_machine_and_loud_on_a_failed_fork():
    healthy = _probe("total = 2048.00M  used = 100.00M  free = 1948.00M", 2000, 500)
    assert dl.machine_warning(run=healthy, cpu=lambda: (0.3, 0.90)) is None

    def no_fork(argv):
        raise BlockingIOError

    assert "cannot start" in dl.machine_warning(run=no_fork, cpu=lambda: None)


@pytest.mark.parametrize("ticks,warns", [
    ([(1000, 2000), (1580, 3000)], False),     # 58% busy: the case of 2026-12-28, at load 52
    ([(1000, 2000), (1950, 3000)], True),      # 95% busy
    ([(1000, 2000), (1000, 2000)], False),     # the counter did not move
    ([(1000, 2000), None], False), ([None], False)])      # it cannot be read
def test_the_warning_reads_the_busy_share_and_never_the_load_average(monkeypatch, ticks, warns):
    monkeypatch.delenv("GOVRUN_CPU_BUSY", raising=False)
    monkeypatch.setattr(dl.os, "getloadavg", lambda: (52.0, 52.0, 52.0))
    monkeypatch.setattr(dl.time, "sleep", lambda s: None)
    monkeypatch.syspath_prepend(str(Path(dl.__file__).resolve().parents[3] / "scripts"))
    import govrun_room
    left = iter(ticks)
    monkeypatch.setattr(govrun_room, "_ticks", lambda: next(left))
    text = dl.machine_warning(run=_probe("total = 2048.00M  used = 100.00M  free = 1948.00M", 2000, 500))
    print(f"load average 52, ticks {ticks}: {text}")
    assert ("processor is 95% busy" in text) if warns else text is None
