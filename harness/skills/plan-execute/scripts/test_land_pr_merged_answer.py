"""land-verify answers a local gate left red on a PR head that then merged on green CI.
Real git; only `gh` and the merge helper are faked (the test_land_pr fixtures)."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace


SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land  # noqa: E402
import land_hand_merge as lhm  # noqa: E402
import land_pr  # noqa: E402
import _land_fixture as fix  # noqa: E402
import plan_mutate as pm  # noqa: E402
import test_land_pr as tp  # noqa: E402
import test_land_pr_repair as tr  # noqa: E402
from land_test_support import inproc_cli  # noqa: E402


def test_the_owner_answers_a_red_gate_after_the_pr_merged_on_green_ci(tmp_path, monkeypatch):
    """A local gate failed (a load flake), the PR merged on green CI: land-verify takes the owner's
    answer for that head only, with a note, and the plan then closes. Seen on PR 517, 2026-12-09."""
    fx, iso, edge = tp.make(tmp_path, monkeypatch, gates={"z-test": tp.gate("exit 1")}, plan_gates=("z-test",))
    land_pr.land_pr(iso["plan_dir"], auto=True)
    edge.merged = "c" * 40
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out.get("kind") == "pr-merged-unexpected" and "z-test" in out["brief"], out
    verify = land.CLI["land-verify"]
    assert verify(str(iso["plan_dir"]), SimpleNamespace(decision="verified-on-box", note=" "))["action"] == "error"
    out = verify(str(iso["plan_dir"]), SimpleNamespace(decision="verified-on-box", note="main CI green"))
    assert out["action"] == "landed", out   # the answer continues the land, which now closes


def test_a_hand_merge_with_a_repair_commit_closes_the_plan(tmp_path, monkeypatch):
    """The whole path: park, `land-verify`, landed."""
    fx, iso, edge = tp.make(tmp_path, monkeypatch, gates={"z-test": tp.gate("exit 1")}, plan_gates=("z-test",))
    land_pr.land_pr(iso["plan_dir"], auto=True)
    edge.merged = "c" * 40
    edge.head = "d" * 40   # a repair pushed by hand after the gates
    seen = edge.pr
    edge.pr = lambda **kw: seen(**{**kw, "statusCheckRollup": [{"conclusion": "SUCCESS"}]})   # green CI
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out.get("kind") == "pr-merged-unexpected", out
    out = land.CLI["land-verify"](str(iso["plan_dir"]), SimpleNamespace(decision="verified-on-box", note="main CI green"))
    assert out["action"] == "landed", out


def test_in_repo_rejects_unreachable_dangling_blob(tmp_path):
    import subprocess
    import land_ff_lines

    subprocess.run(["git", "init", "-q"], cwd=str(tmp_path), check=True)
    blob = b"unreachable-only-copy\n"
    subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=str(tmp_path), input=blob, check=True)
    assert land_ff_lines.in_repo(tmp_path, blob) is False


def test_restore_saved_catches_owner_of_default_timeout(tmp_path, monkeypatch):
    import subprocess
    import land_pr_merged

    saved = tmp_path / "ff-saved"
    saved.mkdir()
    ctx = {"root": str(tmp_path), "slug": "demo", "default": "main"}
    monkeypatch.setattr(land_pr_merged, "_saved_dir", lambda _ctx: saved)

    def boom(*_a, **_kw):
        raise subprocess.TimeoutExpired(["git"], 1)

    monkeypatch.setattr(land_pr_merged.lb, "owner_of_default", boom)
    land_pr_merged._restore_saved(ctx, deadline=10.0, now_fn=lambda: 0.0)


def test_the_owner_accepts_a_failed_review_before_the_merge(tmp_path, monkeypatch):
    """PR 1076, 2026-12-30: the repair rounds ran out, the owner said "merge anyway" and no
    command could record it. The review stays as it is; the test behind it runs now."""
    review = tp.gate("exit 1", env_allowlist=tr.REVIEW_ENV, at_land=True)
    review["argv"].append("llm_review_gate.py")
    ran = tmp_path / "ran"
    fx, iso, edge = tr.built(tmp_path, monkeypatch, gates={"llm-review-high": review, "code-review-gate": tp.gate("true"), "z-test": tp.gate(f"echo x >> {ran}", at_land=True)},
                             plan_gates=("llm-review-high", "z-test"))
    plan_dir = iso["plan_dir"]
    for n in (1, 2, 3, 4):
        fix.work(iso["tree"], "src/feature.py", f"F = {n}0\n", msg=f"a repair that does not help {n}")
        out = tr.land(iso)
        if out["action"] != "land-repair":
            break
        add = out["add_session"]
        pm.add_session(plan_dir, **{**add, "new_items": [json.dumps(i) for i in add["new_items"]]})
        assert inproc_cli("retire-session", plan_dir, "--session", add["sid"], "--reason", "done")[0] == 0
    assert out.get("kind", "").startswith("repair-") and "land-verify" in out.get("accept_with", ""), out
    assert not ran.exists()                                  # a failed review stops before the tests
    verify = land.CLI["land-verify"]
    assert verify(str(plan_dir), SimpleNamespace(decision="verified-on-box", note=" "))["action"] == "error"
    out = verify(str(plan_dir), SimpleNamespace(decision="verified-on-box", note="merge it anyway"))
    assert out["action"] == "pr-ready" and ran.exists(), out  # the test that never ran has now run
    assert tp.state(iso["state"])["pr_gated"]["red"] == []    # what the merge helper reads
    assert edge.merged is None                                # the merge stays a separate step


def test_a_review_result_of_an_older_tree_is_never_accepted():
    st = {"state": "parked", "park": {"kind": "gate-failed", "failed": ["llm-review-high"]}, "gate_key": "new",
          "gates_key": "new", "gates": [{"gate_id": "llm-review-high", "outcome": "fail"}]}
    assert lhm.red_reviews(st) == (["llm-review-high"], "new")
    assert lhm.red_reviews({**st, "gates_key": "old"}) is None
    assert lhm.red_reviews({**st, "park": {"kind": "gate-failed", "failed": ["z-test"]}}) is None


def test_a_failed_test_cannot_be_accepted(tmp_path, monkeypatch):
    fx, iso, edge = tp.make(tmp_path, monkeypatch, gates={"z-test": tp.gate("exit 1")}, plan_gates=("z-test",))
    out = land_pr.land_pr(iso["plan_dir"], auto=False)
    assert out["action"] == "land-parked" and "accept_with" not in out, out
    out = land.CLI["land-verify"](str(iso["plan_dir"]), SimpleNamespace(decision="verified-on-box", note="merge it"))
    assert out["action"] == "error", out


def test_the_owner_accepts_a_failed_review_while_the_repair_session_has_not_started(tmp_path, monkeypatch):
    """2026-12-30: the owner's "merge anyway" was refused because a new repair round was announced."""
    review = tp.gate("exit 1", env_allowlist=tr.REVIEW_ENV, at_land=True)
    review["argv"].append("llm_review_gate.py")
    fx, iso, edge = tr.built(tmp_path, monkeypatch, gates={"llm-review-high": review, "code-review-gate": tp.gate("true")},
                             plan_gates=("llm-review-high",))
    assert tr.land(iso)["action"] == "land-repair"
    out = land.CLI["land-verify"](str(iso["plan_dir"]), SimpleNamespace(decision="verified-on-box", note="merge it anyway"))
    assert out["action"] == "pr-ready", out


def test_a_started_repair_or_a_failed_test_is_not_accepted_while_a_repair_waits(monkeypatch):
    st = {"state": "repairing", "gate_key": "k", "gates_key": "k",
          "repair": {"rounds": [{"directive": {"add_session": {"sid": "lr1"}}}]},
          "gates": [{"gate_id": g, "outcome": "fail"} for g in ("llm-review-high", "z-test")]}
    status = {"now": "TODO"}
    monkeypatch.setattr(lhm.lsg, "_status", lambda *_a: status["now"])
    assert lhm.red_reviews(st, "p") == (["llm-review-high"], "k")   # the red test stays red
    assert lhm.red_reviews({**st, "gates_key": "old"}, "p") is None
    for status["now"] in ("DOING", "DONE", "BLOCKED"):
        assert lhm.red_reviews(st, "p") is None, status
