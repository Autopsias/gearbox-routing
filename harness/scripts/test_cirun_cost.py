"""The AWS cost of the month and the limit for session runs (cirun_cost.py, contract section 12)."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

import cirun
import cirun_cost as C
import cirun_lib as L
from cirun_testkit import Env, sh

REPO = "acme/widget"


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    monkeypatch.delenv("CIRUN_RUN_KIND", raising=False)
    e.clock.t = e.clock.t.replace(month=6, day=15, hour=12)  # mid month, so "days ago" stays in the month
    return e


def aws(env, total=None, fail=False):
    """A fake `aws` that answers Cost Explorer and counts the questions."""
    groups = [{"Keys": ["runs-on-repo-full-name$" + (w and "acme/widget"), "runs-on-workflow-name$" + w],
               "Metrics": {"UnblendedCost": {"Amount": str(total * share)}}}
              for w, share in (("cirun", 0.6), ("verify", 0.25), ("", 0.1), ("links", 0.05))] if total is not None else []
    (env.tmp / "answer.json").write_text(json.dumps({"ResultsByTime": [{"Groups": groups}]}))
    body = "exit 1" if fail else f'/bin/cat "{env.tmp}/answer.json"'
    (env.bin / "aws").write_text(f'#!/bin/sh\necho asked >> "{env.tmp}/asked"\n{body}\n')
    (env.bin / "aws").chmod(0o755)


def asked(env):
    p = env.tmp / "asked"
    return len(p.read_text().split()) if p.exists() else 0


def attempt(n):
    return SimpleNamespace(attempt=f"a{n}", slug=REPO, run_id=None)


def total():
    with C.state_lock() as s:
        return round(sum(C.month_so_far(s)), 4)


def one(capsys, n, label):
    """One attempt asks for a run: ("go" or "stop", what it printed)."""
    capsys.readouterr()
    try:
        C.hold(attempt(n))
        got = "go"
    except L.Fail as e:
        assert (e.code, e.reason) == (75, "cost_limit")
        got = "stop"
    err = capsys.readouterr().err.strip()
    with capsys.disabled():
        print(f"\n[{label}] {got}; month so far ${total():.2f}; {err or 'no warning'}", end="")
    return got, err


@pytest.mark.parametrize("kind", ["session", "land"])
@pytest.mark.parametrize("name,spent,want,warns", [
    ("below", 100.0, "go", ""), ("80 percent", 241.0, "go", "of the $300 limit"),
    ("100 percent", 300.0, "stop", "of the $300 limit"), ("no data", None, "go", "no AWS cost answer")])
def test_each_level_for_each_kind_of_run(env, monkeypatch, capsys, name, spent, want, warns, kind):
    monkeypatch.setenv("CIRUN_RUN_KIND", kind)
    if spent:
        aws(env, spent)
        C.refresh()
    got, err = one(capsys, 1, f"{name}, {kind} run")
    assert got == ("go" if kind == "land" else want) and (warns in err if warns else not err)
    assert one(capsys, 2, f"{name}, {kind} run, same day")[1] == "" or got == "go" and not warns, "one warning a day"


def test_two_starts_at_the_same_moment_see_each_other(env, capsys):
    aws(env, 299.95)
    C.refresh()
    with C.state_lock() as s:  # the other start has reserved and not yet read the sum
        s["starts"]["other"] = {"repo": REPO, "at": L.iso(L.now()), "started": False}
    assert one(capsys, 1, "second of two starts at the same moment")[0] == "stop"
    env.clock.t += timedelta(minutes=31)
    assert one(capsys, 2, "31 minutes later, a reservation without a start does not count")[0] == "go"


def test_an_answer_of_last_month_counts_nothing_and_old_starts_too(env, capsys):
    env.clock.t = env.clock.t.replace(month=5, day=31, hour=23)
    aws(env, 400.0)
    C.refresh()
    assert one(capsys, 1, "end of May, over the limit")[0] == "stop"
    with C.state_lock() as s:
        s["starts"]["may"] = {"repo": REPO, "at": L.iso(L.now()), "started": True}
    env.clock.t += timedelta(hours=2)
    assert total() == 0
    assert one(capsys, 2, "1 June, saved answer of May")[0] == "go" and total() == C.PRICES.get(REPO, C.PRICE)


def test_a_failed_refresh_keeps_the_answer_and_the_sum_does_not_fall(env, capsys):
    aws(env, 100.0)
    C.refresh()
    for n in (1, 2, 3):
        C.hold(attempt(n))
        C.started(attempt(n))
    before = total()
    env.clock.t += timedelta(hours=30)
    aws(env, 1.0, fail=True)
    C.refresh()
    with capsys.disabled():
        print(f"\n[failed refresh, starts 30 h old] before ${before:.2f}, after ${total():.2f}", end="")
    assert asked(env) == 2 and total() == before == round(100 + 3 * C.PRICE, 4)


def test_ten_refused_runs_do_not_raise_the_sum(env, capsys):
    aws(env, 300.0)
    C.refresh()
    seen = [(one(capsys, n, f"refused run {n + 1} of 10")[0], total()) for n in range(10)]
    assert seen == [("stop", 300.0)] * 10


def test_one_question_in_20_hours_and_zero_is_no_data(env, capsys):
    aws(env, 50.0)
    C.refresh()
    C.refresh()
    env.clock.t += timedelta(hours=19)
    C.refresh()
    assert asked(env) == 1
    env.clock.t += timedelta(hours=2)
    aws(env, None)  # the tag is off
    C.refresh()
    assert asked(env) == 2 and total() == 50.0 and "$0" in capsys.readouterr().err
    env.clock.t += timedelta(days=4)
    assert "no AWS cost answer" in one(capsys, 1, "answer older than 3 days")[1]


def test_a_newer_answer_replaces_the_starts_it_covers(env):
    aws(env, 10.0)
    C.refresh()
    C.hold(attempt(1))
    C.started(attempt(1))
    env.clock.t += timedelta(days=1)
    aws(env, 11.0)
    C.refresh()
    assert total() == round(11 + C.PRICE, 4), "yesterday is not complete at AWS yet"
    env.clock.t += timedelta(days=1)
    C.refresh()
    assert total() == 11.0


def test_status_and_the_limit_the_owner_sets(env, monkeypatch, capsys):
    aws(env, 250.0)
    assert cirun.main(["status", "--refresh"]) == 0
    out = capsys.readouterr().out
    assert "about $250.00 of the $300 limit" in out and "forecast for the month: $5" in out and "warning: over 80%" in out
    assert out.index("acme/widget cirun") < out.index("acme/widget verify") < out.index("(no repository tag)") and "links" not in out
    (env.tmp / "gitconfig").write_text("[cirun]\n\tcostLimit = 500\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(env.tmp / "gitconfig"))
    assert C.limit() == 500.0


def test_a_run_over_the_limit_leaves_the_older_run_and_pushes_nothing(env, capsys, monkeypatch):
    env.pass_run(run_attempt=1)
    env.view({**env.done(), "attempt": 1})
    assert env.cirun(capsys)[0] == 0
    assert total() == C.PRICE, "the accepted run is a start"
    aws(env, 300.0)
    C.refresh()
    calls = len(env.log())
    assert env.cirun(capsys)[1]["reused_from"], "an earlier pass costs nothing, so it is used at the limit"
    env.write("a.txt", "two\n")
    code, out, err = env.cirun(capsys)
    assert (code, out["reason"], out["cleanup"]) == (75, "cost_limit", "not_needed"), err
    assert not [c for c in env.log()[calls:] if c[:2] in (["workflow", "run"], ["run", "cancel"])]
    assert not env.origin_refs() and total() == round(300 + C.PRICE, 4)
    monkeypatch.setenv("CIRUN_RUN_KIND", "land")
    assert env.cirun(capsys)[0] == 0


@pytest.mark.parametrize("label,code", [("ubuntu-latest", 0), ("runs-on=1/cpu=8", 75)])
def test_the_aws_limit_stops_only_a_run_on_aws(env, capsys, label, code):
    text = (env.top / ".github/workflows/cirun.yml").read_text().replace("jobs: {}\n", f"jobs:\n  shard:\n    runs-on: {label}\n")
    env.write(".github/workflows/cirun.yml", text)
    for cmd in (("add", "-A"), ("commit", "-qm", "lane"), ("push", "-q", "origin", "main")):
        sh(env.top, "git", *cmd)
    aws(env, 300.0)
    C.refresh()
    env.pass_run()
    got, _, err = env.cirun(capsys)
    assert (got, total()) == (code, 300.0), err


def test_a_damaged_state_folder_never_fails_a_test_run(env, capsys):
    (env.state / "cirun_cost").write_text("a file where the folder belongs")
    C.hold(attempt(1))
    C.started(attempt(1))
    C.settle(attempt(1))
    assert "cost limit not checked" in capsys.readouterr().err
