#!/usr/bin/env python3
"""proof_agent.py: runs the agent of the repo-health `correctness` goal in a confined process.

  start <run-dir> --model M --effort E [--max-usd 10]
      sends <run-dir>/prompt.md (plus TEST_FORMS) to `claude -p` with file tools only; the agent writes
      tests/, proof.md and claims.json. Exit 1 on an agent error, a budget stop, or a missing or malformed
      claims.json: such a run is an `error`, never "no defects".
  finish <run-dir>
      after `proof_run.py run`, writes run.json `could_not_test`: {defect id: reason} for every defect that is
      not proven and whose cases are all `missing` or `error` (the test file did not load, or no case ran), and
      `claim_refused`: {defect id: problem} for a claim the verdict refuses as a claim (the agent's fault, never
      could not test). correctness_log counts could-not-test more broadly (any case that could not run, or a
      control that did not pass); its count is the log's, this map is the run's.

This script keeps NO copy of the verdict's claim rules. After the agent call, and in finish, it asks the
verdict itself (claim_refusal: proof_verdict.claim_refusal, then proof_run.resolve_test, the same code a run
uses), so a claim the verdict would refuse ends the agent run as an error, never as ok.

ONE PAID CALL, NO REPAIR (owner decision J1). The agent has no shell, so it cannot run its tests. A
test file that does not load is never sent back for a fix: its defect is reported as could not test. run.json
`rounds` stays 0.

The allowance (--max-usd) is written to run.json and passed as --max-budget-usd, which the CLI treats as a soft
stop: the real cost is recorded and an overrun is reported. A paid call is marked pending in run.json before it
starts; the mark is cleared only after a valid cost is read (an answer with no valid cost is an error and stays
pending), or when the process never started. No new call starts while one is pending or when no allowance is
left. One lock on the run folder covers each check and write. The pending mark and the allowance hold PER RUN
folder only: two run folders are two allowances, and nothing caps the spend across runs.

CONFINEMENT AND ITS LIMIT. The agent runs with `--restricted --strict-mcp-config --tools Read,Grep,Glob,Write,
Edit`, cwd the run folder, and a settings file kept outside it: no shell, no MCP servers, file tools confined
to the run folder, `.env*` reads denied, writes only to tests/, proof.md and claims.json. Probed,
2026-12-03 and 2026-12-06 (_evidence/s08/confinement.txt): reads, searches, symlinks and writes outside the run
folder, and under ~/.claude and $CLAUDE_CONFIG_DIR, were refused. The CLI docs say --restricted still leaves
"some of Claude Code's own files" open and do not list them, so this confinement is NOT complete. When the
installed claude has no --restricted flag the script stops with a named error; it never runs unconfined.
"""
import argparse
import fcntl
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import proof_run as pr  # noqa: E402
import proof_sandbox as sb  # noqa: E402
import proof_verdict as pv  # noqa: E402
from common import loads  # noqa: E402

CALL_TIMEOUT = 3600
TOOLS = "Read,Grep,Glob,Write,Edit"
# results.json and run.json are denied by name too: an un-allowed write is already refused, this says so twice
DENY = ("Read(**/.env*)", "Edit(copy/**)", "Edit(results.json)", "Edit(run.json)")
ALLOW = ("Edit(tests/**)", "Edit(proof.md)", "Edit(claims.json)")
NOT_RUN = ("missing", "error")

# The one statement of the test forms that can prove (proof_verdict decides it); the start prompt sends it.
TEST_FORMS = """TEST FORMS THAT CAN PROVE A DEFECT (any other form ends not_proven):
- pytest: plain test functions, or plain classes (no __init__) with test methods. The defect case fails on a
  bare `assert` that starts in the test function itself (it may call the code under test or a helper).
- No unittest.TestCase: those tests are not collected. The defect case does not use pytest.raises or pytest.fail.
- node: top-level test() or it() only. A node test file with any describe() block (empty or not) or any
  t.test() subtest is refused as a whole and proves nothing. So no assert in a describe() body, and no empty
  describe() as a control.
- Every control case is a real test that runs and passes.
- Name every case exactly as the JUnit report names it: `name` or `classname::name`, a parametrized case with its
  `[id]`.
- Write test_file as a plain path under tests/ (no `./`, no `//`) to a file you wrote, and spell one file one
  way.
YOU CANNOT RUN YOUR TESTS (you have no shell), and nobody sends them back to you. A test file that does not load
(a wrong import, a syntax error) runs no test: its defects are reported as could not test, never as proven."""


class AgentError(ValueError):
    """A named refusal or failure: the message says what happened."""


def claim_refusal(run, meta, claims, d):
    """The verdict's own claim-level refusal of defect `d`, or None: proof_verdict.claim_refusal (shape,
    location, invariant, intent) and proof_run.resolve_test (a safe test path to a file under tests/)."""
    ctx = {"invariants": pr._intents(claims), "copy": run / "copy", "paths": meta["paths"]}
    bad = pv.claim_refusal(d, ctx)
    if bad:
        return bad
    try:
        pr.resolve_test(run, d["test_file"])
    except pr.ProofError as e:
        return str(e)
    return None


def load_claims(run):
    """(claims, None) when claims.json has the frozen shape and the verdict refuses none of its defects as a
    claim, else (None, the problem)."""
    try:
        c = pr._load(run, "claims.json", dict)
        meta = pr._load(run, "run.json", dict)
    except pr.ProofError as e:
        return None, str(e)
    bad = pv.file_problem(c)                       # the runner asks the same: start and the verdict cannot differ
    if bad:
        return None, bad
    for d in c["defects"]:
        bad = claim_refusal(run, meta, c, d)
        if bad:
            return None, f"claims.json: defect {str(d.get('id') if isinstance(d, dict) else d)[:80]!r} lacks: {bad}"
    return c, None


def claude_exe():
    """The claude program, refused unless its --help lists --restricted."""
    exe = shutil.which("claude")
    if not exe:
        raise AgentError("claude is not on PATH")
    try:
        p = subprocess.run([exe, "--help"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise AgentError(f"claude --help failed: {e}") from None
    if p.returncode != 0:
        raise AgentError(f"claude --help exited {p.returncode}")
    if "--restricted" not in p.stdout:
        raise AgentError("this claude has no --restricted flag: the proof agent never runs unconfined; "
                         "update Claude Code")
    return exe


@contextmanager
def locked_meta(run):
    """run.json under an exclusive lock on the run folder; written back only when the block ends cleanly."""
    fd = sb.folder_fd(run)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        meta = pr._load(run, "run.json", dict)
        yield meta
        sb.write_file(run / "run.json", json.dumps(meta, indent=2).encode())
    finally:
        os.close(fd)


def read_prompt(run):
    """prompt.md, opened without following a link and checked to be a regular file (sb.read_file)."""
    try:
        raw = sb.read_file(run / "prompt.md")
    except sb.SandboxError as e:
        raise AgentError(f"prompt.md refused: {e}") from None
    if raw is None:
        raise AgentError("prompt.md is missing")
    return raw.decode("utf-8", "replace")


def agent_argv(exe, settings, meta, budget):
    return [exe, "-p", "--restricted", "--strict-mcp-config", "--tools", TOOLS, "--settings", str(settings),
            "--model", meta["model"], "--effort", meta["effort"], "--max-budget-usd", budget,
            "--output-format", "json"]


def _cost(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x >= 0 else None


def read_answer(out):
    """The JSON answer of `claude -p --output-format json` as a dict, or None."""
    try:
        ans = loads(out)
    except ValueError:
        return None
    return ans if isinstance(ans, dict) else None


def served_model(ans):
    usage = ans.get("modelUsage")
    if not isinstance(usage, dict) or not usage:
        return None
    return max(usage, key=lambda m: _cost((usage[m] or {}).get("costUSD")) or 0 if isinstance(usage[m], dict) else 0)


def call_problem(rc, ans):
    """None for a clean answer, else why the call is an error."""
    if ans is None:
        return f"no JSON answer from claude (exit {rc})"
    if ans.get("subtype") == "error_max_budget_usd":
        return "budget stop: the allowance ran out before the agent finished"
    if rc != 0 or ans.get("is_error") or ans.get("subtype") != "success":
        return f"agent error: exit {rc}, {ans.get('subtype')!r}, {str(ans.get('result') or ans.get('errors'))[:300]}"
    return None


def paid_call(run, text, kind, exe=None):
    """One confined `claude -p` call charged to the run's allowance; None or the problem."""
    exe = exe or claude_exe()
    with locked_meta(run) as meta:                 # a refusal raises here, and run.json is not written
        if meta.get("agent_pending"):
            raise AgentError(f"a paid call is still pending ({meta['agent_pending']}): its cost was never read, "
                             "so no new call starts; a person must check it and clear agent_pending")
        spent = _cost(meta.get("usd")) or 0
        budget = math.floor(round((meta["max_usd"] - spent) * 100, 6)) / 100
        if budget <= 0:
            raise AgentError(f"no allowance left: ${spent:.2f} spent of ${meta['max_usd']:.2f}")
        meta["agent_pending"] = {"kind": kind, "at": datetime.now().isoformat(timespec="seconds")}
    tmp = Path(tempfile.mkdtemp(prefix="proof-agent-"))      # the settings file lives outside the run folder
    rc, out, never = None, "", None
    t0 = time.monotonic()
    try:
        settings = tmp / "settings.json"
        rules = {"permissions": {"deny": list(DENY), "allow": list(ALLOW)}}
        settings.write_text(json.dumps(rules))  # single-writer: own run folder, under locked_meta
        argv = agent_argv(exe, settings, meta, f"{budget:.2f}") + ["--", text.replace("\0", "")]
        p = subprocess.run(argv, cwd=run, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                           errors="replace", timeout=CALL_TIMEOUT)
        rc, out = p.returncode, p.stdout
    except subprocess.TimeoutExpired:
        out = ""
    except (OSError, ValueError) as e:             # no process ran, so nothing was paid
        never = f"the agent never started: {e}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if never:
        with locked_meta(run) as meta:
            meta.pop("agent_pending", None)
        return never
    ans = read_answer(out)
    cost = _cost(ans.get("total_cost_usd")) if ans else None
    with locked_meta(run) as meta:
        meta["minutes"] = round((_cost(meta.get("minutes")) or 0) + (time.monotonic() - t0) / 60, 2)
        if cost is not None:                       # only a valid cost clears the pending mark
            meta["usd"] = round((_cost(meta.get("usd")) or 0) + cost, 6)
            meta.pop("agent_pending", None)
            if cost > budget:
                meta["budget_overrun"] = round(meta["usd"] - meta["max_usd"], 6)
                print(f"proof_agent: the call cost ${cost:.4f}, over its ${budget:.2f} stop", file=sys.stderr)
        if ans:
            meta["model_served"] = served_model(ans) or meta.get("model_served")
            if isinstance(ans.get("session_id"), str):
                meta["session_id"] = ans["session_id"]
            denied = ans.get("permission_denials")
            meta["denials"] = (meta.get("denials") or []) + [
                {"tool": d.get("tool_name"), "input": json.dumps(d.get("tool_input"))[:300]}
                for d in (denied if isinstance(denied, list) else []) if isinstance(d, dict)]
    problem = "the call timed out" if rc is None else call_problem(rc, ans)
    if problem or cost is not None:
        return problem
    return "the answer has no valid total_cost_usd: the call stays pending until a person checks its cost"


def _end(run, problem):
    with locked_meta(run) as meta:
        meta["agent_status"] = "error" if problem else "ok"
        meta["agent_error"] = problem
    if problem:
        print(f"proof_agent: {problem}", file=sys.stderr)
    return 1 if problem else 0


def _open_run(run):
    run = Path(run).resolve()
    meta = pr._load(run, "run.json", dict)
    pr.check_outside(run, meta["repo"])
    return run, meta


def start(run, model, effort, max_usd=10.0):
    run, _ = _open_run(run)
    if not (_cost(max_usd) and max_usd > 0):
        raise AgentError("--max-usd must be a positive number")
    exe = claude_exe()
    text = read_prompt(run) + "\n\n" + TEST_FORMS
    with locked_meta(run) as meta:
        if "max_usd" in meta:
            raise AgentError("the agent already started on this run: a run gets one start")
        if os.path.lexists(run / "claims.json"):   # else an old file would pass as this call's output
            raise AgentError("claims.json already exists: a start needs a run folder with no claims.json")
        meta.update(model=model, effort=effort, max_usd=float(max_usd), usd=0, minutes=0, denials=[], rounds=0,
                    agent_status="running", refuted=meta.get("refuted") or [])
    try:                                           # after the start mark every refusal ends through _end
        problem = paid_call(run, text, "start", exe) or load_claims(run)[1]
    except Exception as e:                         # noqa: BLE001 - nothing after the start mark leaves it running
        problem = str(e) or type(e).__name__
    return _end(run, problem)


def could_not_test(claims, results, refuse):
    """({id: reason} could not test, {id: problem} claim refused). results.json rows follow claims.json defects
    one for one, in order (proof_run.run_all). refuse(d): the verdict's claim refusal or None. Claim refused:
    refused, or no case judged although the harness ran (run_all writes `cases: []` only for a refused claim
    or a sandbox that could not run, verdict not_run). Could not test: not proven, and every case or a control case missing or
    errored."""
    rows, defs = results.get("defects"), claims.get("defects")
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("cases"), list) for r in rows):
        raise AgentError("results.json has a defect with no list of cases")
    if not isinstance(defs, list) or len(defs) != len(rows):
        raise AgentError("results.json does not hold one row per claims.json defect")
    found, refused = {}, {}
    for d, r in zip(defs, rows):
        bad = refuse(d) or (None if r["cases"] or r.get("verdict") == "not_run" else str(r.get("reason")))
        if bad:
            refused[str(r.get("id"))] = bad
        elif r.get("verdict") != "proven" and (
                all(isinstance(c, dict) and c.get("outcome") in NOT_RUN for c in r["cases"])
                or any(isinstance(c, dict) and c.get("name") in (d.get("control_cases") or [])
                       and c.get("outcome") in NOT_RUN for c in r["cases"])):
            found[str(r.get("id"))] = str(r.get("reason") or "no case ran")
    return found, refused


def finish(run):
    """Writes run.json could_not_test and claim_refused from the current results.json (ProofError when it is
    missing or stale; results.json carries the hash of claims.json, so the two match)."""
    run, meta = _open_run(run)
    if meta.get("agent_status") != "ok":           # an agent error is the run's outcome, never could not test
        raise AgentError(f"agent_status is {meta.get('agent_status')!r}: finish only follows an ok start")
    results = pr.read_results(run)
    claims = pr._load(run, "claims.json", dict)
    found, refused = could_not_test(claims, results, lambda d: claim_refusal(run, meta, claims, d))
    with locked_meta(run) as m:
        m["could_not_test"], m["claim_refused"] = found, refused
    for i, why in found.items():
        print(f"proof_agent: could not test {i}: {why}", file=sys.stderr)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("run_dir")
    s.add_argument("--model", required=True)
    s.add_argument("--effort", required=True)
    s.add_argument("--max-usd", type=float, default=10.0)
    sub.add_parser("finish").add_argument("run_dir")
    a = ap.parse_args(argv)
    try:
        return start(a.run_dir, a.model, a.effort, a.max_usd) if a.cmd == "start" else finish(a.run_dir)
    except (AgentError, pr.ProofError, sb.SandboxError) as e:
        print(f"proof_agent: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
