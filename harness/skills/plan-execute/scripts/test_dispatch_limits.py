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


def test_stamp_relative_uses_minutes_timer_and_keeps_codex_prompt(monkeypatch):
    monkeypatch.delenv("PLAN_EXECUTE_SESSION_LIMIT_MIN", raising=False)
    claude = {"id": "s02", "backend": "claude", "prompt_text": "Do the work."}
    codex = {"id": "s03", "backend": "codex", "prompt_text": "Relay."}
    dl.stamp(claude, now=1000, relative=True)
    dl.stamp(codex, now=1000, relative=True)
    assert claude["limit_cmd"].endswith(f'dispatch_limits.py" --minutes 60 s02 {claude["deadline_epoch"]}')
    assert "60 minutes from when you start" in claude["prompt_text"]
    assert f"(dispatch s02-{claude['deadline_epoch']})" in claude["prompt_text"]
    assert codex["limit_cmd"].endswith(f'dispatch_limits.py" --minutes 60 s03 {codex["deadline_epoch"]}')
    assert codex["prompt_text"] == "Relay."


def test_main_minutes_starts_countdown_at_invocation_time(monkeypatch, capsys):
    now = [10_000.0]
    slept = []

    def fake_sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(dl.time, "time", lambda: now[0])
    monkeypatch.setattr(dl.time, "sleep", fake_sleep)
    monkeypatch.setattr(dl.agent_silence.Watch, "silent", lambda self: False)
    assert dl.main(["--minutes", "60", "s02", "4600"]) == 0
    assert sum(slept) == 3600
    assert "SESSION LIMIT reached for s02" in capsys.readouterr().out


@pytest.mark.parametrize("sessions,warning,expect_relative", [
    (["s01", "s02"], "MACHINE OVERLOADED: swap is high.", True),
    (["s01", "s02"], None, False),
    (["s01"], "MACHINE OVERLOADED: swap is high.", False),
])
def test_begin_switches_to_relative_timer_only_on_overloaded_multi_session_batch(
    tmp_path, monkeypatch, capsys, sessions, warning, expect_relative
):
    import json
    import run
    from test_shipping import make_plan

    monkeypatch.delenv("PLAN_EXECUTE_SESSION_LIMIT_MIN", raising=False)
    monkeypatch.setattr(dl, "machine_warning", lambda: warning)
    plan_dir = make_plan(tmp_path, [
        {"id": "s01", "title": "S1", "items": ["i1"], "model": "Sonnet"},
        {"id": "s02", "title": "S2", "items": ["i2"], "model": "Sonnet"},
    ])
    run.cmd_begin(plan_dir, sessions)
    out = json.loads(capsys.readouterr().out)
    run.cmd_release(plan_dir)
    for member in out["batch"]:
        if expect_relative:
            assert f' --minutes 60 {member["id"]} {member["deadline_epoch"]}' in member["limit_cmd"]
        else:
            assert f' {member["deadline_epoch"]} {member["id"]}' in member["limit_cmd"]
