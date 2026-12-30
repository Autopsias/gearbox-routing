"""keep_helper.call_helper(): a stop, a kill or a permission that is gone ends the run of the merge helper."""
import os
import signal
import subprocess
import time

import pytest

import keep_helper
import keep_log
import keep_repos

URL = f"https://github.com/{keep_repos.account()}/thing/pull/1"


@pytest.fixture(autouse=True)
def record(tmp_path, monkeypatch):
    monkeypatch.setattr(keep_log, "DIR", tmp_path / "keep")


@pytest.fixture
def seen(tmp_path, monkeypatch):
    """Each started helper; it would work for a minute."""
    helper, started, real = tmp_path / "helper.py", [], subprocess.Popen
    helper.write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setattr(keep_helper, "HELPER", helper)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(real(*a, **k)) or started[-1])
    return started


class FakeCase:
    url, head, tip, key, revert_of, entry = URL, "a" * 40, "b" * 40, ("thing", 1), None, {"default_branch": "main"}
    still_listed = staticmethod(lambda: True)


@pytest.mark.parametrize("stop", [lambda: (keep_log.DIR / "STOP").touch(),
                                  lambda: (keep_log.DIR / "log.ndjson").write_text("not a row")])
def test_a_stop_ends_the_helper(tmp_path, monkeypatch, stop):
    said = tmp_path / "said"
    helper = tmp_path / "helper.py"
    helper.write_text(f"import sys, time\nopen({str(said)!r}, 'w').write(' '.join(sys.argv[1:]))\ntime.sleep(60)\n")
    monkeypatch.setattr(keep_helper, "HELPER", helper)
    keep_log.append("merge_intent", repo="thing", pr=1)

    def wait(seconds):
        time.sleep(0.05)
        if said.exists() and said.read_text():
            stop()

    monkeypatch.setattr(keep_helper, "_sleep", wait)
    begun = time.time()
    keep_helper.call_helper(FakeCase, begun + 300)
    assert time.time() - begun < 50
    assert said.read_text() == (f"{URL} --expect-head {'a' * 40} --expect-base main --expect-base-sha {'b' * 40} "
                                f"--deadline-epoch {begun + 300}")


def test_a_kill_of_this_process_ends_the_helper(seen, monkeypatch):
    monkeypatch.setattr(keep_helper, "_sleep", lambda seconds: os.kill(os.getpid(), signal.SIGTERM))
    with pytest.raises(SystemExit):
        keep_helper.call_helper(FakeCase, time.time() + 300)
    assert seen[0].poll() is not None


@pytest.mark.parametrize("answer", [lambda: False, lambda: time.sleep(20) or True], ids=["gone", "slow"])
def test_a_permission_that_is_gone_or_unknown_ends_the_helper(seen, monkeypatch, answer):
    monkeypatch.setattr(keep_helper, "_sleep", lambda seconds: time.sleep(0.01))
    monkeypatch.setattr(keep_helper, "LIST_EVERY", 0.05)
    monkeypatch.setattr(keep_helper, "LIST_AGE", 1)
    monkeypatch.setattr(FakeCase, "still_listed", answer)
    begun = time.time()
    keep_helper.call_helper(FakeCase, begun + 300)
    assert time.time() - begun < 15
    assert [child.poll() is not None for child in seen] == [True]


def test_no_watcher_is_no_helper(seen, monkeypatch):

    def full(thread):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(keep_helper.threading.Thread, "start", full)
    with pytest.raises(RuntimeError):
        keep_helper.call_helper(FakeCase, time.time() + 300)
    assert seen[0].poll() is not None


def test_a_slow_list_does_not_hold_up_the_stop_file(seen, monkeypatch):
    monkeypatch.setattr(keep_helper, "LIST_EVERY", 0.05)
    monkeypatch.setattr(FakeCase, "still_listed", lambda: (keep_log.DIR / "STOP").touch() or time.sleep(20) or True)
    keep_log.append("merge_intent", repo="thing", pr=1)
    begun = time.time()
    keep_helper.call_helper(FakeCase, begun + 300)
    assert time.time() - begun < 15
    assert [child.poll() is not None for child in seen] == [True]


@pytest.mark.planted("skills/repo-health/scripts/keep_helper.py", "    if _stop_now(case):", "    if False:")
def test_a_stop_before_the_helper_starts_nothing(monkeypatch):
    keep_log.append("stop", repo="other", pr=8)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("started"))
    keep_helper.call_helper(FakeCase, time.time() + 300)
