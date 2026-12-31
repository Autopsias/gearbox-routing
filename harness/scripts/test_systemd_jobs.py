"""The scheduled jobs on Linux: every job file becomes a unit that systemd reads, and nothing is written where systemd does not run.
No test calls the real systemctl."""
import io
import plistlib
from pathlib import Path
from types import SimpleNamespace

import agent_janitor
import orca_path
import pytest
import systemd_jobs as sd

FILES = sorted((Path(sd.__file__).parent / "launchd").glob("*.plist"))


class Ctl:
    """A made-up systemctl. `answers`: first word after --user -> (exit code, output); every other call is good."""

    def __init__(self, **answers):
        self.calls, self.answers = [], answers

    def __call__(self, argv, **_):
        assert argv[:2] == ["systemctl", "--user"]
        self.calls.append(argv[2:])
        code, text = self.answers.get(argv[2].replace("-", "_"), (0, ""))
        return SimpleNamespace(returncode=code, stdout=text, stderr="")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(sd, "FOLDER", tmp_path / "units")
    return tmp_path / "units"


def plist(path):
    return path.read_text(encoding="utf-8").replace("__HOME__", "/home/a b")


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_every_job_file_has_a_linux_form(path):
    job = sd.job_of(plist(path))
    made = sd.units(job)
    service = made[job["Label"] + ".service"]
    assert "caffeinate" not in service and "/home/a b/.claude/" in service
    timed = "StartInterval" in job or "StartCalendarInterval" in job
    assert ((job["Label"] + ".timer") in made) is timed
    assert "[Install]" in "".join(made.values())           # else nothing ever starts it


def test_a_key_that_nobody_translated_stops_the_job():
    with pytest.raises(ValueError, match="WatchPaths"):
        sd.units({"Label": "x", "ProgramArguments": ["a"], "WatchPaths": ["/x"]})


def test_the_words_of_the_command_stay_one_word_each():
    service = sd.units({"Label": "x", "ProgramArguments": ["/bin/a", 'say "hi" $HOME 5%'], "KeepAlive": True})["x.service"]
    assert 'ExecStart="/bin/a" "say \\"hi\\" $$HOME 5%%"\n' in service
    assert "Type=simple" in service and "Restart=always" in service


@pytest.mark.parametrize("when, line", [
    ({"Hour": 3, "Minute": 5}, "OnCalendar=*-*-* 03:05:00"), ({"Weekday": 7, "Hour": 9, "Minute": 0}, "OnCalendar=Sun *-*-* 09:00:00"),
    ([{"Day": 1, "Hour": 0, "Minute": 0}, {"Minute": 30}], "OnCalendar=*-*-01 00:00:00\nOnCalendar=*-*-* *:30:00")])
def test_a_time_of_day_becomes_a_calendar_time_that_is_made_up_for(when, line):
    timer = sd.units({"Label": "x", "ProgramArguments": ["/bin/a"], "StartCalendarInterval": when})["x.timer"]
    assert line + "\nPersistent=true" in timer


def test_install_writes_the_files_and_then_starts_them(folder, tmp_path):
    ctl, log = Ctl(), tmp_path / "logs" / "a.log"
    text = plistlib.dumps({"Label": "x", "ProgramArguments": ["/bin/a"], "StartInterval": 60, "StandardOutPath": str(log)}).decode()
    assert sd.install(text, ctl) is None
    assert sorted(p.name for p in folder.iterdir()) == ["x.service", "x.timer"] and log.parent.is_dir()
    assert [c[0] for c in ctl.calls] == ["show-environment", "stop", "daemon-reload", "enable", "start"]
    assert ctl.calls[-1] == ["start", "--no-block", "x.timer"]
    assert sd.written("x")
    sd.remove("x", ctl)
    assert not list(folder.iterdir()) and not sd.written("x")


def test_without_systemd_nothing_is_written(folder):
    text = plistlib.dumps({"Label": "x", "ProgramArguments": ["/bin/a"], "StartInterval": 60}).decode()
    assert "does not answer" in sd.install(text, Ctl(show_environment=(1, "Failed to connect to bus")))

    def missing(argv, **_):
        raise FileNotFoundError("systemctl")
    assert "systemctl" in sd.install(text, missing)
    assert not folder.exists()


@pytest.mark.parametrize("answer, want", [
    ((0, "LoadState=loaded\nActiveState=active\n"), "loaded"), ((0, "LoadState=loaded\nActiveState=failed\n"), "loaded"),
    ((0, "LoadState=not-found\nActiveState=inactive\n"), "not-loaded"), ((1, "no bus"), "unknown"), ((0, ""), "unknown")])
def test_the_state_comes_from_systemd(answer, want):
    assert sd.state("x", Ctl(show=answer)) == want


def test_the_janitor_installs_only_the_repository_clean_up_on_linux(folder, monkeypatch):
    monkeypatch.setattr(sd, "ON", True)
    monkeypatch.setattr(agent_janitor.systemd, "install", lambda text: made.append(sd.job_of(text)["Label"]))
    made, out = [], io.StringIO()
    assert agent_janitor.cmd_install(None, out) == 0
    assert made == ["com.gearbox.agent-janitor.worktrees"] and out.getvalue().count("works only on a Mac") == 2


@pytest.mark.parametrize("platform, env, want", [
    ("linux", {}, "orca-ide"), ("linux", {"ORCA_TERMINAL_HANDLE": "term_1"}, "orca"), ("linux", {"ORCA_CLI_COMMAND": "orca-dev"}, "orca-dev"),
    ("darwin", {}, orca_path.MAC_APP)])
def test_linux_never_starts_the_screen_reader(platform, env, want, monkeypatch):
    for name in ("ORCA_CLI_COMMAND", "ORCA_TERMINAL_HANDLE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(orca_path.sys, "platform", platform)
    monkeypatch.setattr(orca_path.shutil, "which", lambda name: None)
    assert orca_path.orca_path() == want
