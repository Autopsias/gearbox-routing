"""EXE-04 — route-at-dispatch end to end, on a v8 fixture plan with no models.

Authority: ../references/route-at-dispatch-contract.md. The unit suites prove each
part alone (test_route_at_dispatch.py §3-4, test_locked_checks.py §5,
test_usage_ledger.py §6). This file proves the parts MEET: one plan, built by this
tree's build_plan.py, driven by this tree's run.py as a separate process with the
same switches the real harnesses use —

  * anthropic: plain `begin` (the Claude tree);
  * zai:       CLAUDE_CONFIG_DIR ending in `.claude-glm` (the GLM tree);
  * openai:    `begin --harness codex` (the Codex orchestrator).
  * google:    PLAN_EXECUTE_ROUTING_PROVIDER=google (Antigravity).

Everything happens in a throwaway git repository under tmp_path: plan isolation
cuts its branch and worktree THERE. Every command calls this worktree's scripts by
absolute path, with PLAN_EXECUTE_ROUTING_SSOT on a copy of this worktree's
model-routing.yaml, so a test that edits the routing file edits only the copy.
Expected cells are read from that copy through resolve_route.resolve — never
typed in. Nothing here calls a model or the network.

Run: pytest skills/plan-execute/scripts/test_route_at_dispatch_e2e.py -q
"""
import hashlib
import json
import os
import pwd
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
TREE = SCRIPTS.parents[2]
RUN_PY = SCRIPTS / "run.py"
BUILD_PY = TREE / "skills" / "plan-builder" / "scripts" / "build_plan.py"
sys.path.insert(0, str(TREE / "scripts"))

import resolve_route as rr  # noqa: E402
import route_at_dispatch as rad  # noqa: E402
from _land_fixture import json_tail  # noqa: E402
from test_route_at_dispatch import _move_standard_build  # noqa: E402

LOCKED = "tests/test_locked.py"
SLUG = "e2e"
# A real `claude -p --output-format json` result, trimmed (the same shape
# test_usage_ledger.py cuts from evals/routing/s09-fable-effort-canary).
CLAUDE_JSON = {
    "type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
    "total_cost_usd": 0.0123, "result": "done",
    "usage": {"input_tokens": 7, "cache_creation_input_tokens": 0,
              "cache_read_input_tokens": 1200, "output_tokens": 42},
    "modelUsage": {"claude-sonnet-5-5": {
        "inputTokens": 7, "outputTokens": 42, "cacheReadInputTokens": 1200,
        "cacheCreationInputTokens": 0, "costUSD": 0.0123}},
}


@pytest.fixture(autouse=True)
def _uv_root_outside_temp(monkeypatch):
    """conftest.py puts the uv root under the temp folder, which uv_root() refuses,
    and these tests run run.py in a child process that a monkeypatch cannot reach.
    So the child gets a real root outside every temp folder, removed afterwards."""
    root = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".cache" / "plan-execute-tests" / f"uv-{os.getpid()}-{time.time_ns()}"
    root.mkdir(parents=True, mode=0o700)
    root.chmod(0o700)
    monkeypatch.setenv("PLAN_EXECUTE_UV_VENV_ROOT", str(root))
    yield
    shutil.rmtree(root, ignore_errors=True)


def _spec():
    items = [{"id": f"it-{n}", "title": f"IT-{n}", "category": "c", "touches": "src/a.py",
              "prior_art": {"decision": "build", "source": "fixture"}} for n in (1, 2, 3)]
    sess: list[dict] = [
        {"id": "s01", "title": "S1", "task_class": "standard_build", "items": ["it-1"]},
        {"id": "s02", "title": "S2", "task_class": "agentic_build", "items": ["it-2"],
         "peer_triggers": ["architecture_decision"],
         "prompt": "work, then run /adversarial-review on the design"},
        {"id": "s03", "title": "S3", "task_class": "standard_build", "items": ["it-3"],
         "verify": {"gates": ["mark"], "locked": [LOCKED]}},
    ]
    for s in sess:
        s.setdefault("prompt", "work")
        s.update(dispatch={"subagent_type": None, "depends_on": []})
    return {"title": "Route at dispatch e2e", "plan_schema_version": 8,
            "created": "2026-09-29", "categories": [{"key": "c", "label": "C"}],
            "items": items, "sessions": sess,
            "infographic": {"type": "phase-journey",
                            "phases": [{"id": "p1", "label": "P1",
                                        "items": ["it-1", "it-2", "it-3"]}]}}


def _git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          cwd=root, check=True, capture_output=True, text=True).stdout.strip()


class Fixture:
    """A throwaway repository holding one built v8 plan, and the env to drive it."""

    def __init__(self, tmp_path, spec=None):
        self.spec = spec
        self.tmp = tmp_path
        self.root = tmp_path / "proj"
        self.plan_dir = self.root / "_plans" / SLUG
        self.routing = tmp_path / "model-routing.yaml"
        self.ledger = tmp_path / "ledger" / "outcomes.ndjson"
        self.marker = tmp_path / "gate-ran"
        shutil.copy(TREE / "model-routing.yaml", self.routing)
        egress = tmp_path / "egress"
        egress.mkdir()
        # PLAN_BUILDER_BUILD_CANARY: conftest.py sets it off, so the fixture plan stays unpinned
        keep = ("PATH", "HOME", "PLAN_EXECUTE_MIN_FREE_GB", "TMPDIR", "LANG", "LC_ALL", "USER", "SHELL", "PLAN_BUILDER_BUILD_CANARY",
                "PLAN_EXECUTE_UV_VENV_ROOT")
        self.env = {k: os.environ[k] for k in keep if k in os.environ}
        self.env.update(PLAN_EXECUTE_ROUTING_SSOT=str(self.routing),
                        PLAN_EXECUTE_OUTCOME_LEDGER=str(self.ledger),
                        PLAN_EXECUTE_EGRESS_ROOT=str(egress),
                        PLAN_EXECUTE_SKIP_BROWSER_CHECKS="1",
                        PLAN_EXECUTE_TIER_AGENT_DIR=str(TREE / "agents"))
        self._build()

    def _build(self):
        root = self.root
        (root / "tests").mkdir(parents=True)
        (root / "src").mkdir()
        (root / "src" / "a.py").write_text("A = 1\n")
        (root / LOCKED).write_text("def test_it():\n    assert 1 + 1 == 2\n")
        (root / ".gitignore").write_text("__pycache__/\n")
        cl = root / ".claude"
        cl.mkdir()
        (cl / "deploy-targets.json").write_text("{}")
        (cl / "eval-gates.json").write_text(json.dumps(
            {"mark": {"kind": "argv", "argv": ["sh", "-c", f"touch '{self.marker}'"]}}))
        _git(root, "init", "-q", "-b", "main")
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "fixture: the locked test")   # the EARLIER commit
        spec = self.tmp / "spec.json"
        spec.write_text(json.dumps(self.spec or _spec()))
        self.cli(BUILD_PY, str(spec), str(self.plan_dir), "--register-in", str(root))
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "fixture: the plan")

    def cli(self, script, *args, env=None, check=True):
        p = subprocess.run([sys.executable, str(script), *args], cwd=self.root,
                           env={**self.env, **(env or {})}, capture_output=True, text=True,
                           timeout=120)
        if check and p.returncode:
            raise AssertionError(f"{Path(script).name} {args} exited {p.returncode}:\n"
                                 f"{p.stdout}\n{p.stderr}")
        return p

    def run(self, *args, **kw):
        return self.cli(RUN_PY, args[0], str(self.plan_dir), *args[1:], **kw)

    def begin(self, *sessions, harness_args=(), env=None):
        p = self.run("begin", "--sessions", *sessions, *harness_args, env=env)
        return json_tail(p.stdout), p.stderr

    def json(self, *args, **kw):
        return json_tail(self.run(*args, **kw).stdout)

    def state(self):
        return json.loads((self.plan_dir / "run_state.json").read_text())


HARNESS = {  # provider -> (begin args, env): the switches each real harness uses
    "anthropic": ((), {}),
    "google": ((), {"PLAN_EXECUTE_ROUTING_PROVIDER": "google"}),
    "zai": ((), {"CLAUDE_CONFIG_DIR": "<tmp>/.claude-glm"}),
    "openai": (("--harness", "codex"), {}),
}


def _harness(fx, provider):
    args, env = HARNESS[provider]
    return args, {k: v.replace("<tmp>", str(fx.tmp)) for k, v in env.items()}


def _cell(fx, task_class, provider):
    got = rr.resolve(task_class, provider, ssot_path=str(fx.routing))
    assert isinstance(got, dict), got
    return got["model_id"], got["native_effort"] or ""


def _ran(member):
    if member["backend"] == "codex":
        return member["codex_model"], member["codex_effort"]
    return member["model_arg"], member["reasoning"]


@pytest.fixture
def fx(tmp_path):
    return Fixture(tmp_path)


def _receipt_line(fx, sid, task_class, member, why="class default"):
    model, effort = _ran(member)
    mech = "codex_cli" if member["backend"] == "codex" else member["effort_mechanism"]
    version = rad.routing_version(fx.routing.read_text())
    return f"route: {sid} {task_class} -> {model}@{effort} [{mech}] ({why}, routing v{version}"


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# --------------------------------------------------------------------------
# 1-2. Built with no models; each harness resolves every session to its SSOT
#      cell, prints the cell and its effort_mechanism, and isolates in tmp_path
# --------------------------------------------------------------------------
@pytest.mark.parametrize("provider", list(HARNESS))
def test_each_harness_resolves_every_session_to_its_ssot_cell(fx, provider):
    man = json.loads((fx.plan_dir / "manifest.json").read_text())
    assert man["plan_schema_version"] == 8
    assert [(s["model"], s.get("reasoning", "")) for s in man["sessions"]] == [("", "")] * 3
    args, env = _harness(fx, provider)
    out, err = fx.begin("s01", "s02", "s03", harness_args=args, env=env)
    assert out["active_provider"] == ("anthropic" if provider == "openai" else provider)
    by_id = {m["id"]: m for m in out["batch"]}
    frozen = fx.state()["resolved_cell"]
    records = [json.loads(line) for line in (fx.plan_dir / "run.ndjson").read_text().splitlines()]
    families = [r["families"] for r in records if r["event"] == "dispatch_families"][-1]
    for sid, tc in (("s01", "standard_build"), ("s02", "agentic_build"),
                    ("s03", "standard_build")):
        want = _cell(fx, tc, provider)
        m = by_id[sid]
        assert m["executor_family"] == families[sid] == provider
        assert _ran(m) == want, (sid, provider)
        f = frozen[sid]
        assert (f["model"], f["reasoning"], f["provider"], f["task_class"]) == \
            (*want, provider, tc)
        # The begin receipt: the resolved cell and how its effort binds.
        assert _receipt_line(fx, sid, tc, m) in err, err
        if provider == "google":
            assert m["backend"] == "agy" and m["effort_mechanism"] == "agy_cli"
            assert m["argv"][:8] == ["agy", "--dangerously-skip-permissions", "--output-format", "json", "--model", "-".join(want), "--effort", want[1]]
            assert m["argv"][-1] == "-p"
            assert "--add-dir" in m["argv"] and m["worktree"] in m["argv"]
            assert m["prompt_text"] and m["executor_family"] == "google"
        elif provider == "openai":
            assert m["backend"] == "codex"
            argv = shlex.split(m["dispatch_cmd"].split("&& codex exec ")[1])
            assert argv[argv.index("-m") + 1] == want[0]
            assert f"model_reasoning_effort={want[1]}" in argv
        else:
            assert m["backend"] == "claude" and m["effort_mechanism"] == "tier_agent"
            assert m["subagent_type"] == f"tier-{want[0]}-{want[1]}"
            header = (TREE / "agents" / f"{m['subagent_type']}.md").read_text().split("---", 2)[1]
            assert f"model: {want[0]}" in header.splitlines()
            assert f"effort: {want[1]}" in header.splitlines()
    # Plan isolation cut its branch and worktree in the THROWAWAY repository.
    tree = Path(by_id["s01"]["worktree"])
    assert tree == fx.root / ".plan-worktrees" / SLUG and tree.is_dir()
    assert _git(fx.root, "branch", "--list", f"plan/{SLUG}") != ""
    assert _git(TREE, "branch", "--list", f"plan/{SLUG}") == ""


# --------------------------------------------------------------------------
# 3-4. A one-byte edit to the locked check fails verify-begin before any gate;
#      the rework's ledger record carries the receipt's usage
# --------------------------------------------------------------------------
def _closeout(fx, sid, item):
    path = fx.tmp / f"{sid}.closeout.md"
    path.write_text("<plan-execute-closeout>\n" + json.dumps(
        {"session": sid, "result": "DONE", "items_completed": [item], "items_blocked": [],
         "notes": {item: "done"}, "dispatch_next": True, "human_checkpoint_reason": None})
        + "\n</plan-execute-closeout>\n")
    return path


def _attempt(fx, n, *, edit):
    """One real attempt at s03: begin, the worker's (optional) one-byte edit to the
    locked check in the plan worktree, record-receipt, apply, verify-begin."""
    out, err = fx.begin("s03")
    member = out["batch"][0]
    locked = Path(member["worktree"]) / LOCKED
    if edit and n == 1:
        locked.write_text(locked.read_text().replace("2\n", "3\n"))   # one byte
    transcript = fx.tmp / "result.json"
    transcript.write_text(json.dumps(CLAUDE_JSON))
    fx.run("record-receipt", "--session", "s03", "--agent-id", f"agent-{n}",
           "--transcript", str(transcript))
    fx.run("apply", "--session", "s03", "--output-file", str(_closeout(fx, "s03", "it-3")))
    return member, err, fx.json("verify-begin", "--session", "s03")


def _ledger(fx):
    return [json.loads(ln) for ln in fx.ledger.read_text().splitlines() if ln.strip()]


def test_a_one_byte_edit_to_a_locked_check_is_refused_and_the_ledger_carries_usage(fx):
    member, _, out = _attempt(fx, 1, edit=True)
    snap = json.loads((fx.plan_dir / "_verify_state" / "s03.locked.json").read_text())
    assert snap["repo_root"] == member["worktree"]        # hashed where the worker writes
    assert out["action"] == "rework" and out["refusal"] == "LOCKED_CHECK_EDITED"
    assert out["edited"] == [[LOCKED, "changed", "locked check"]]
    gates = json.loads((fx.plan_dir / "_verify_state" / "s03.json").read_text())["gate_status"]
    assert gates["locked-checks"] == "LOCKED_CHECK_EDITED"
    assert gates["gate:mark"] == "pending"
    assert not fx.marker.exists()                         # no gate ran
    (rec,) = _ledger(fx)
    usage = rec["usage"]
    assert usage["source"] == "claude-json" and usage["scope"] == "worker"
    assert all(usage[k] is not None for k in ("input_tokens", "output_tokens",
                                              "cache_read_tokens", "cache_creation_tokens"))
    assert (usage["input_tokens"], usage["output_tokens"], usage["cost_usd"]) == (7, 42, 0.0123)
    assert (rec["result"], rec["gates_failed"], rec["routing_provenance"]) == \
        ("rework", ["locked-checks"], "default_resolved")
    assert (rec["model_authored"], rec["reasoning_authored"]) == \
        _cell(fx, "standard_build", "anthropic")


def test_an_untouched_locked_check_lets_the_same_gate_run(fx):
    """The control: without the edit the same verify-begin runs the gate, so "the
    marker is absent" above is not true of a gate that never could run."""
    _, _, out = _attempt(fx, 1, edit=False)
    assert out["action"] == "run-argv"
    assert fx.json("verify-run", "--session", "s03", "--gate", "gate:mark")["action"] == "passed"
    assert fx.marker.exists()


# --------------------------------------------------------------------------
# Hardened cases
# --------------------------------------------------------------------------
def test_a_routing_file_edit_between_two_begins_leaves_the_frozen_cell_unchanged(fx):
    worktree_file = _sha(TREE / "model-routing.yaml")
    first, _ = fx.begin("s01")
    fx.run("release")
    before = _ran(first["batch"][0])
    old, new = _move_standard_build(fx.routing)           # edits the tmp copy only
    moved = _cell(fx, "standard_build", "anthropic")
    assert moved != before, "known positive: the edit really moves the class default"
    second, err = fx.begin("s01")
    assert _ran(second["batch"][0]) == before
    assert fx.state()["resolved_cell"]["s01"]["routing_version"] == old
    assert f"from routing v{old}; the routing file is now v{new}" in err
    assert _sha(TREE / "model-routing.yaml") == worktree_file


def test_an_unpinned_session_climbs_from_its_resolved_cell_after_two_same_signature_failures(fx):
    """Two real LOCKED_CHECK_EDITED refusals (the edit stays in the worktree), then
    the third begin climbs one rung from the cell begin resolved — not from any
    authored model, which this session never had."""
    base = _cell(fx, "standard_build", "anthropic")
    for n in (1, 2):
        member, _, out = _attempt(fx, n, edit=True)
        assert _ran(member) == base and not member.get("escalated_from")   # same rung first
        assert out["refusal"] == "LOCKED_CHECK_EDITED"
    assert out["stuck_protocol"]["consecutive"] == 2
    nxt = rr.escalate("standard_build", "anthropic",
                      current={"model_id": base[0], "native_effort": base[1] or None},
                      ssot_path=str(fx.routing))
    assert isinstance(nxt, dict), nxt
    out, err = fx.begin("s03")
    m = out["batch"][0]
    assert m["escalated_from"]["authored"] == {"model": base[0], "reasoning": base[1]}
    assert m["escalated_from"]["rung"] == 1
    assert _ran(m) == (nxt["model_id"], nxt["native_effort"]) != base
    assert f"escalated rung 1 from {base[0]}@{base[1]}" in err


def test_zai_provider_env_under_the_codex_harness_resolves_for_openai(fx):
    out, _ = fx.begin("s02", harness_args=("--harness", "codex"),
                      env={"PLAN_EXECUTE_ROUTING_PROVIDER": "zai"})
    want = _cell(fx, "agentic_build", "openai")
    assert want != _cell(fx, "agentic_build", "zai")      # the cases really differ
    assert _ran(out["batch"][0]) == want
    assert fx.state()["resolved_cell"]["s02"]["provider"] == "openai"


# --------------------------------------------------------------------------
# Build canary: plan-builder marks, `begin` picks. The tag is on
# the manifest either way; only `begin` decides whether the canary cell runs.
# --------------------------------------------------------------------------
CANARY = {"kind": "canary", "proposal_id": "sonnet-low-std-20261010"}


def _canary_fx(tmp_path):
    spec = _spec()
    for s in spec["sessions"]:
        if s["id"] in ("s01", "s03"):          # both standard_build, as plan-builder marks them
            s["routing_experiment"] = dict(CANARY)
    fx = Fixture(tmp_path, spec)
    man = json.loads((fx.plan_dir / "manifest.json").read_text())
    assert [s["model"] for s in man["sessions"]] == [""] * 3   # the builder pinned nothing
    return fx, man


CANARY_ON = any(c["active"] for c in json.loads(
    (TREE / "skills/plan-builder/references/build-canaries.json").read_text())["canaries"])


@pytest.mark.skipif(not CANARY_ON, reason="begin reads the shipped config, and its canaries are off")
def test_begin_picks_the_canary_cell_for_a_marked_session(tmp_path):
    fx, man = _canary_fx(tmp_path)
    out, err = fx.begin("s01", "s02", "s03", env={"PLAN_BUILDER_BUILD_CANARY": ""})
    by_id = {m["id"]: m for m in out["batch"]}
    frozen = fx.state()["resolved_cell"]
    for sid in ("s01", "s03"):
        assert _ran(by_id[sid]) == ("sonnet", "low"), sid
        assert by_id[sid]["effort_mechanism"] == "tier_agent", sid   # else the retro drops it
        assert frozen[sid]["canary"] == CANARY["proposal_id"]
        assert f"route: {sid} standard_build -> sonnet@low" in err
        assert rad.experiment(fx.plan_dir, man, man["sessions"][int(sid[-1]) - 1]) == CANARY
    assert f"(routing canary {CANARY['proposal_id']}, routing v" in err
    # control: the unmarked session in the same batch keeps its class default
    assert _ran(by_id["s02"]) == _cell(fx, "agentic_build", "anthropic")
    assert "canary" not in frozen["s02"]


def test_a_canary_that_is_off_at_begin_runs_the_class_default_untagged(tmp_path):
    fx, man = _canary_fx(tmp_path)
    out, err = fx.begin("s01")                 # conftest's PLAN_BUILDER_BUILD_CANARY=off
    assert _ran(out["batch"][0]) == _cell(fx, "standard_build", "anthropic")
    assert "canary" not in fx.state()["resolved_cell"]["s01"]
    assert "(class default, routing v" in err
    # the manifest still carries the tag, but the ledger must not count this cohort
    assert man["sessions"][0]["routing_experiment"] == CANARY
    assert rad.experiment(fx.plan_dir, man, man["sessions"][0]) is None


def test_legacy_or_restricted_agy_dispatch_is_refused(tmp_path):
    import provider_lane as pl
    import ssot_policy as sp

    with pytest.raises(SystemExit, match="unpinned"):
        pl.agy_spec({}, None, ".", None)
    with pytest.raises(SystemExit, match="restricted"):
        pl.agy_spec({}, {"provider": "google"}, ".", lambda _: {"restricted_hit": "file", "opted_in": True})
    assert pl.agy_spec(
        {}, {"provider": "google"}, ".", lambda _: {"restricted_hit": "file", "opted_in": False, "google_opted_in": True}
    ) == {"backend": "agy", "cwd": "."}
    ssot = (
        "data_sensitivity_guard:\n"
        "  egress_opt_ins:\n"
        f'    - {{ repo_path: "{tmp_path}", approved_by: "the operator", date: 2026-12-13, expiry: 2099-01-01 }}\n'
        "  google_egress_opt_ins:\n"
        '    - { repo_path: "/expired", approved_by: "the operator", date: 2020-01-01, expiry: 2020-01-02 }\n'
    )
    assert sp._egress_opt_in(ssot, tmp_path) is True
    assert sp._google_egress_opt_in(ssot, tmp_path) is False
    ssot_google = (
        "data_sensitivity_guard:\n"
        "  google_egress_opt_ins:\n"
        f'    - {{ repo_path: "{tmp_path}", approved_by: "the operator", date: 2026-12-13, expiry: 2099-01-01 }}\n'
    )
    assert sp._google_egress_opt_in(ssot_google, tmp_path) is True
    assert sp._egress_opt_in(ssot_google, tmp_path) is False


def test_agy_receipt_survives_apply_on_another_client(fx):
    fx.begin("s01", env=HARNESS["google"][1])
    transcript = fx.tmp / "result.json"
    transcript.write_text(json.dumps({"conversation_id": "worker", "status": "SUCCESS",
                                      "usage": {"input_tokens": 20, "output_tokens": 7, "cache_read_tokens": 0}}))
    receipt = fx.json("record-receipt", "--session", "s01", "--backend", "agy", "--agent-id", "worker",
                      "--transcript", str(transcript))
    assert receipt["recorded"] and not receipt["attested"]
    fx.run("apply", "--session", "s01", "--output-file", str(_closeout(fx, "s01", "it-1")))
    (row,) = _ledger(fx)
    assert row["backend"] == "agy" and row["model_authored"] == "gemini-4-neon"
    assert row["usage"]["output_tokens"] == 7 and row["usage"]["cost_usd"] is None


def test_resuming_an_old_google_plan_replaces_carbon_before_dispatch(fx):
    env = HARNESS["google"][1]
    fx.begin("s01", "s02", env=env)
    fx.run("release")
    state = fx.state()
    for cell in state["resolved_cell"].values():
        cell.update(model="gemini-4-carbon", routing_version=48)
    (fx.plan_dir / "run_state.json").write_text(json.dumps(state))
    out, _ = fx.begin("s01", "s02", env=env)
    for member in out["batch"]:
        effort = {"s01": "low", "s02": "medium"}[member["id"]]
        assert _ran(member) == ("gemini-4-neon", effort)
        assert f"gemini-4-neon-{effort}" in member["argv"]
        assert fx.state()["resolved_cell"][member["id"]]["model"] == "gemini-4-neon"


@pytest.mark.parametrize("provider", list(HARNESS))
def test_client_plan_recovery_and_completion(fx, provider):
    """Use real build, lint, dispatch and verification with a local worker reply."""
    import review_context as review

    args, env = _harness(fx, provider)
    lint = TREE / "skills/plan-harden/codex/fixtures/lint.py"
    report = fx.cli(lint, str(fx.plan_dir), str(fx.routing), str(TREE / "scripts"), env=env)
    assert not json.loads(report.stdout)["flags"]
    first, _ = fx.begin("s03", harness_args=args, env=env)
    fx.run("release", env=env)
    resumed, _ = fx.begin("s03", harness_args=args, env=env)
    member = resumed["batch"][0]
    assert _ran(member) == _ran(first["batch"][0]) == _cell(fx, "standard_build", provider)
    tree = Path(member["worktree"])
    assert tree == Path(first["batch"][0]["worktree"])
    context = review.gate_env(str(fx.plan_dir), "s03", str(tree))
    assert context[review.HARNESS_ENV] == ("codex" if provider == "openai" else "claude")
    (tree / "src/a.py").write_text("A = 2\n")
    output = _closeout(fx, "s03", "it-3")
    if provider == "openai":
        output = Path(shutil.copyfile(output, member["last_message_file"]))
    transcript = fx.tmp / "reply.json"
    reply = {"google": {"conversation_id": "worker", "status": "SUCCESS", "response": output.read_text()},
             "openai": {"type": "thread.started", "thread_id": "worker"}}.get(provider, CLAUDE_JSON)
    transcript.write_text(json.dumps(reply) + "\n")
    receipt = fx.json("record-receipt", "--session", "s03", "--backend", member["backend"],
                      "--agent-id", "worker", "--transcript", str(transcript), env=env)
    assert receipt["recorded"]
    fx.run("apply", "--session", "s03", "--output-file", str(output), env=env)
    assert fx.json("verify-begin", "--session", "s03", env=env)["action"] == "run-argv"
    assert fx.json("verify-run", "--session", "s03", "--gate", "gate:mark", env=env)["action"] == "passed"
    assert fx.marker.exists()
    assert fx.json("verify-finalize", "--session", "s03", env=env)["final_status"] == "DONE"
    assert _git(tree, "show", "HEAD:src/a.py") == "A = 2"
    assert _git(fx.root, "show", "main:src/a.py") == "A = 1"
    assert _ledger(fx)[-1]["backend"] == member["backend"]


def test_agy_member_includes_add_dir_for_worktree_git_common_and_plan_dir(fx):
    """2026-12-14: agy --sandbox inside a linked git worktree needs --add-dir for
    the worktree (first, so default pwd stays there), git common dir, and plan dir."""
    payload, _ = fx.begin("s01", env=HARNESS["google"][1])
    member = payload["batch"][0]
    argv = member["argv"]
    assert argv[-1] == "-p"
    add_dirs = [argv[i + 1] for i in range(len(argv) - 1) if argv[i] == "--add-dir"]
    assert add_dirs[0] == member["worktree"]
    git_common = _git(Path(member["worktree"]), "rev-parse", "--git-common-dir")
    common_abs = str((Path(member["worktree"]) / git_common).resolve())
    assert common_abs in add_dirs
    assert str(fx.plan_dir.resolve()) in add_dirs


def test_agy_member_appends_rework_feedback_when_present(fx):
    """agy rework dispatches inline _verify_state/<sid>.feedback.md into prompt_text."""
    fb_dir = fx.plan_dir / "_verify_state"
    fb_dir.mkdir(parents=True, exist_ok=True)
    fb_file = fb_dir / "s01.feedback.md"
    fb_text = "# Verification feedback — s01 (attempt 1)\n\nFix finding X."
    fb_file.write_text(fb_text, encoding="utf-8")
    payload, _ = fx.begin("s01", env=HARNESS["google"][1])
    member = payload["batch"][0]
    assert member["prompt_text"].endswith(fb_text)
    assert member["prompt_text"].count(fb_text) == 1
