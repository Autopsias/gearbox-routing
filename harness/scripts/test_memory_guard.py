"""memory_guard: which process it stops, when it acts, and that a stop really stops."""
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

spec = importlib.util.spec_from_file_location("memory_guard", Path(__file__).with_name("memory_guard.py"))
assert spec is not None and spec.loader is not None
mg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mg)

GB = 2**30
ME, UID = 99999, 501


def test_it_stops_the_largest_command_line_job_not_the_larger_app():
    procs = [
        (10, 9 * GB, UID, "/Applications/Visual Studio Code.app/Contents/MacOS/Electron"),
        (11, 8 * GB, UID, "/System/Library/Frameworks/Virtualization.framework/x/VirtualMachine"),
        (12, 6 * GB, UID, "/opt/homebrew/Cellar/python@3.14/3.14.6/Frameworks/Python.framework/Versions/3.14/Resources/Python.app/Contents/MacOS/Python"),
        (13, 7 * GB, 88, "/opt/homebrew/bin/python3"),  # another user
        (14, 1 * GB, UID, "/opt/homebrew/bin/node"),
    ]
    assert mg.pick_victim(procs, UID, ME)[0] == 12


def test_it_never_picks_itself_or_a_non_candidate():
    procs = [(ME, 9 * GB, UID, "/opt/homebrew/bin/python3"),
             (20, 5 * GB, UID, "/Users/x/.local/bin/claude"),
             (21, 4 * GB, UID, "")]
    assert mg.pick_victim(procs, UID, ME) is None


def test_it_acts_only_on_critical_pressure_or_a_very_low_level():
    assert mg.under_pressure(4, 50)
    assert mg.under_pressure(1, 5)
    assert not mg.under_pressure(2, 30)
    assert not mg.under_pressure(1, None)


def test_top_memory_column_parses():
    assert mg._mem_bytes("11G") == 11 * GB
    assert mg._mem_bytes("5161M+") == 5161 * 2**20
    assert mg._mem_bytes("860K") == 860 * 1024
    assert mg._mem_bytes("??") == 0


def test_the_live_readings_are_numbers():
    assert mg.sysctl_int("kern.memorystatus_vm_pressure_level") in (1, 2, 4)
    assert 0 <= mg.sysctl_int("kern.memorystatus_level") <= 100


def test_a_live_hog_is_seen_and_picked_over_a_smaller_job():
    """Known positive on the real process table: a 1 GB python hog must outrank a small python."""
    hog = subprocess.Popen([sys.executable, "-c",
                            "import sys,time; b=bytearray(1<<30); b[::4096]=b'x'*(len(b)//4096); "
                            "print('ok',flush=True); time.sleep(60)"], stdout=subprocess.PIPE, text=True)
    small = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    assert hog.stdout is not None
    try:
        assert hog.stdout.readline().strip() == "ok"
        procs = [p for p in mg.processes() if p[0] in (hog.pid, small.pid)]
        assert [p[0] for p in procs][:1] == [hog.pid], procs
        assert mg.pick_victim(procs, os.getuid(), os.getpid())[0] == hog.pid
    finally:
        hog.kill(), small.kill()


def test_stop_ends_a_process_that_ignores_sigterm(monkeypatch):
    monkeypatch.setattr(mg, "GRACE_SECONDS", 1)
    child = subprocess.Popen([sys.executable, "-c",
                              "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                              "print('ok',flush=True); time.sleep(60)"], stdout=subprocess.PIPE, text=True)
    assert child.stdout is not None
    assert child.stdout.readline().strip() == "ok"
    t0 = time.monotonic()
    assert mg.stop(child.pid) == "SIGKILL"
    child.wait(timeout=5)
    assert time.monotonic() - t0 < 5


def test_disk_free_is_a_live_positive_number():
    assert mg.disk_free_gb() > 0


def test_a_low_disk_warning_notifies_and_logs(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(mg, "notify_disk", sent.append)
    monkeypatch.setattr(mg, "LOG", tmp_path / "memory-guard.log")
    mg.warn_disk(12.34)
    assert len(sent) == 1 and "12 GB free" in sent[0]
    assert '"disk_free_gb": 12.3' in (tmp_path / "memory-guard.log").read_text()


def test_the_disk_notification_really_calls_osascript(monkeypatch):
    """#668 turned the notifier into a no-op and no test saw it."""
    calls = []
    monkeypatch.setattr(mg.subprocess, "run", lambda argv, **kw: calls.append(argv) or mg.subprocess.CompletedProcess(argv, 0))
    mg.notify_disk("Only 12 GB free")
    assert calls[0][0] == "osascript" and "Only 12 GB free" in calls[0][2]


def test_a_disk_warning_repeats_hourly_only_when_critical():
    assert not mg.disk_warning_due(51, 10**6)
    assert mg.disk_warning_due(49, 4 * 3600) and not mg.disk_warning_due(49, 3600)
    assert mg.disk_warning_due(19, 3600) and not mg.disk_warning_due(19, 3599)
