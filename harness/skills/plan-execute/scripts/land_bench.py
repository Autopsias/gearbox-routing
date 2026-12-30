"""Benchmark old vs new ``plan-execute`` land wall time using fixed-time stub gates.

Runs 3 sequential lands per arm (``old`` ref vs ``new`` ref) on both the clean
path (``land`` -> ``land-awaits-review``, then untimed ``land-ack`` + push check)
and the failed-review path (``land`` -> ``skill-gate-failed`` / ``gate-failed``
park). Never runs two arms concurrently.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import land_bench_render as lbr  # noqa: E402
import safe_json as sj  # noqa: E402

CAVEAT = lbr.CAVEAT
_build_html = lbr.build_html
render_png = lbr.render_png
evaluate_verdict = lbr.evaluate_verdict

PRE_CHANGE_OLD_REF = "ad638f87b86021acfc9514f7154edacbc5e8adc0"
ALL_GATES = ("adversarial-review", "ci-stub", "llm-review-stub", "local-stub")
ARGV_GATES = ("ci-stub", "llm-review-stub", "local-stub")
_LOAD_RE = re.compile(r"load averages?:\s*([0-9.]+)[,\s]+([0-9.]+)[,\s]+([0-9.]+)")

_STUB_WORKER = (
    "import hashlib, json, sys, time\nfrom pathlib import Path\n"
    "mode, gid, val, trace = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4])\n"
    "with trace.open('a', encoding='utf-8') as f: f.write(json.dumps({'gate': gid, 'event': 'start', 'ts': time.time()}) + '\\n')\n"
    "if mode == 'local':\n"
    "    h = b'land-bench-seed'\n"
    "    for _ in range(int(val)): h = hashlib.sha256(h).digest()\n"
    "else:\n    time.sleep(float(val))\n"
    "with trace.open('a', encoding='utf-8') as f: f.write(json.dumps({'gate': gid, 'event': 'exit', 'exit': 0, 'ts': time.time()}) + '\\n')\n"
    "print(f'{gid}: ok')\n"
)

_STUB_CIRUN = (
    "#!/usr/bin/env python3\nimport json, sys, time\nfrom pathlib import Path\n"
    "if sys.argv[1:2] == ['status']: sys.exit(0)\n"  # the gate asks the AWS cost first: that is not a test run
    "cfg = json.loads((Path(__file__).resolve().parent / 'cirun_cfg.json').read_text(encoding='utf-8'))\n"
    "trace, gid, sleep_s = Path(cfg['trace_file']), cfg['gate_id'], float(cfg['sleep_s'])\n"
    "with trace.open('a', encoding='utf-8') as f: f.write(json.dumps({'gate': gid, 'event': 'start', 'ts': time.time()}) + '\\n')\n"
    "time.sleep(sleep_s)\n"
    "with trace.open('a', encoding='utf-8') as f: f.write(json.dumps({'gate': gid, 'event': 'exit', 'exit': 0, 'ts': time.time()}) + '\\n')\n"
    "print(json.dumps({'reason': 'passed', 'duration_s': sleep_s}))\n"
)


def read_uptime_load() -> dict[str, Any]:
    """Read 1m/5m/15m load averages from ``uptime``."""
    cp = subprocess.run(["uptime"], capture_output=True, text=True, check=False, timeout=15)
    raw = (cp.stdout or "").strip() if cp.returncode == 0 else ""
    m = _LOAD_RE.search(raw)
    if not m:
        return {"raw": raw, "load_1m": None, "load_5m": None, "load_15m": None}
    return {"raw": raw, "load_1m": float(m.group(1)), "load_5m": float(m.group(2)), "load_15m": float(m.group(3))}


def calibrate_cpu_work(target_s: float) -> int:
    """Calibrate a fixed-work SHA-256 loop to take roughly ``target_s`` seconds."""
    probe, t0, h = 50_000, time.monotonic(), b"land-bench-cal"
    for _ in range(probe):
        h = hashlib.sha256(h).digest()
    return max(1000, int((probe / max(time.monotonic() - t0, 1e-4)) * max(0.05, target_s)))


def _git(args: list[str], cwd: Path, timeout: int = 180) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True, timeout=timeout).stdout.strip()


def _json_tail(text: str) -> dict[str, Any] | None:
    lines = text.split("\n")
    for i, ln in enumerate(lines):
        if ln.rstrip() == "{":
            obj = sj.load_dict("\n".join(lines[i:]))
            if obj is not None:
                return obj
    return None


def _run_py(scripts_dir: Path, argv: list[str], env: dict[str, str], timeout: int) -> tuple[int, dict[str, Any], bool]:
    try:
        cp = subprocess.run([sys.executable, str(scripts_dir / "run.py"), *argv], capture_output=True,
                            text=True, cwd=str(scripts_dir), env=env, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return 124, {"action": "timeout", "message": f"timed out after {timeout}s"}, True
    return cp.returncode, (_json_tail(cp.stdout) or {"_stdout": cp.stdout[-1500:], "_stderr": cp.stderr[-1500:]}), False


def _cleanup_worktree(repo_root: Path, wt: Path, base: Path) -> None:
    """Unlock and remove a temporary worktree, even if ``worktree add`` left it locked."""
    unlock = subprocess.run(["git", "worktree", "unlock", str(wt)],
                            cwd=str(repo_root), capture_output=True, text=True, check=False, timeout=60)
    _ = unlock.returncode
    rem = subprocess.run(["git", "worktree", "remove", "--force", "--force", str(wt)],
                         cwd=str(repo_root), capture_output=True, text=True, check=False, timeout=60)
    shutil.rmtree(base, ignore_errors=True)
    if rem.returncode != 0:
        pr = subprocess.run(["git", "worktree", "prune"], cwd=str(repo_root),
                            capture_output=True, text=True, check=False, timeout=60)
        _ = pr.returncode


@contextmanager
def checkout_ref(repo_root: Path, ref: str, label: str):
    """Check out ``skills/plan-execute`` from ``ref`` into a detached git worktree."""
    base = Path(tempfile.mkdtemp(prefix=f"land-bench-{label}-"))
    wt = base / "wt"
    try:
        _git(["worktree", "add", "--no-checkout", "--detach", str(wt), ref], repo_root)
        _git(["sparse-checkout", "set", "--cone", "skills/plan-execute", "skills/plan-builder", "scripts"], wt)
        _git(["checkout", "--quiet", ref], wt)
        yield wt / "skills" / "plan-execute" / "scripts"
    finally:
        _cleanup_worktree(repo_root, wt, base)


def _write_stubs(stub_bin: Path, trace_file: Path, remote_s: float) -> Path:
    stub_bin.mkdir()
    worker = stub_bin / "stub_worker.py"
    worker.write_text(_STUB_WORKER, encoding="utf-8")  # single-writer: fresh temp fixture
    for name, body in (("cirun", _STUB_CIRUN), ("gitleaks", "#!/bin/sh\nexit 0\n")):
        p = (stub_bin / name).resolve()
        if not p.is_relative_to(stub_bin.resolve()):
            raise ValueError(f"stub path escapes stub_bin: {p}")
        p.write_text(body, encoding="utf-8")  # single-writer: fresh temp fixture
        p.chmod(0o755)
    (stub_bin / "cirun_cfg.json").write_text(  # single-writer: fresh temp fixture
        json.dumps({"gate_id": "ci-stub", "sleep_s": remote_s, "trace_file": str(trace_file)}), encoding="utf-8")
    return worker


def _setup_fixture(tmp: Path, scripts_dir: Path, *, remote_s: float, cpu_iters: int, review_gate_s: float) -> dict[str, Any]:
    origin, root = tmp / "origin.git", tmp / "proj"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, timeout=30)
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("A = 1\n", encoding="utf-8")  # single-writer: fresh temp fixture
    (root / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")  # single-writer: fresh temp fixture
    ref = root / "skills" / "plan-execute" / "references"
    ref.mkdir(parents=True)
    (ref / "eval-gates.default.json").write_text("{}\n", encoding="utf-8")  # single-writer: fresh temp fixture

    stub_bin, trace_file = tmp / "bin", tmp / "gate_trace.ndjson"
    worker = _write_stubs(stub_bin, trace_file, remote_s)
    t_gate = max(300, int(max(remote_s, review_gate_s) * 4) + 180)
    gates = {
        "adversarial-review": {"kind": "skill", "skill": "adversarial-review", "args": "Bench stub review.", "at_land": True},
        "ci-stub": {"kind": "argv", "argv": [sys.executable, str(worker), "remote", "ci-stub", str(remote_s), str(trace_file)],
                    "cwd": ".", "timeout": t_gate, "remote": "stub-remote", "at_land": True},
        "llm-review-stub": {"kind": "argv", "argv": [sys.executable, str(worker), "review", "llm-review-stub", str(review_gate_s), str(trace_file)],
                            "cwd": ".", "timeout": t_gate, "at_land": True},
        "local-stub": {"kind": "argv", "argv": [sys.executable, str(worker), "local", "local-stub", str(cpu_iters), str(trace_file)],
                       "cwd": ".", "timeout": t_gate, "at_land": True},
    }
    (root / ".claude").mkdir()
    (root / ".claude" / "eval-gates.json").write_text(json.dumps(gates, indent=2) + "\n", encoding="utf-8")  # single-writer: fresh temp fixture

    plan_dir = root / "_plans" / "bench-plan"
    plan_dir.mkdir(parents=True)
    (plan_dir / "PLAN.html").write_text("<html>base</html>\n", encoding="utf-8")  # single-writer: fresh temp fixture
    (plan_dir / "manifest.json").write_text(  # single-writer: fresh temp fixture
        json.dumps({"plan_schema_version": 7, "sessions": [{"id": "s01", "verify": {"gates": []}}]}) + "\n", encoding="utf-8")
    (plan_dir / "run_state.json").write_text(json.dumps({"sessions": {"s01": {"status": "DONE"}}}) + "\n", encoding="utf-8")  # single-writer: fresh temp fixture

    for cmd in (["init", "-q", "-b", "main", "."], ["config", "user.email", "bench@example.com"],
                ["config", "user.name", "Bench"], ["add", "-A"], ["commit", "-q", "-m", "base"],
                ["remote", "add", "origin", str(origin)], ["push", "-q", "-u", "origin", "main"],
                ["remote", "set-head", "origin", "main"]):
        _git(cmd, root)
    base_sha = _git(["rev-parse", "refs/heads/main"], origin)

    iso_code = (
        "import json, sys; sys.path.insert(0, sys.argv[1]); import plan_worktree as pwt; "
        "print(json.dumps(pwt.ensure_plan_worktree(sys.argv[2], project_root=sys.argv[3])))"
    )
    cp = subprocess.run([sys.executable, "-c", iso_code, str(scripts_dir), str(plan_dir), str(root)],
                        capture_output=True, text=True, check=True, timeout=60)
    tree_path = sj.get_str(sj.load_dict(cp.stdout), "path")
    if not tree_path:
        raise RuntimeError(f"ensure_plan_worktree returned invalid output: {cp.stdout[-300:]}")
    tree = Path(tree_path)
    (tree / "src" / "feature.py").write_text("FEATURE = 1\n", encoding="utf-8")  # single-writer: fresh temp fixture
    _git(["add", "--", "src/feature.py"], tree)
    _git(["commit", "-q", "-m", "session s01 work"], tree)
    feature_sha = _git(["rev-parse", "HEAD"], tree)

    env = dict(os.environ)
    env["PATH"] = f"{stub_bin}{os.pathsep}{env.get('PATH', '')}"
    env["LAND_HOLD_DIR"] = str(tmp / "land-holds")
    return {"root": root, "origin": origin, "plan_dir": plan_dir, "base_sha": base_sha,
            "feature_sha": feature_sha, "trace_file": trace_file, "env": env}


def _read_gate_trace(trace_file: Path, land_state: dict[str, Any], skill_starts: int) -> dict[str, Any]:
    """Build per-gate trace strictly from stub trace file and recorded ``land.json``."""
    starts: dict[str, int] = {g: 0 for g in ARGV_GATES}
    exits: dict[str, int | None] = {g: None for g in ARGV_GATES}
    if trace_file.is_file():
        rows, _ = sj.load_rows(trace_file.read_bytes())
        for ev in rows:
            gid = sj.get_str(ev, "gate")
            etype = sj.get_str(ev, "event")
            if gid in starts and etype == "start":
                starts[gid] += 1
            elif gid in exits and etype == "exit":
                exits[gid] = sj.get_int(ev, "exit")

    accepted_argv = set((land_state.get("argv_gates") or {}).keys()) | {
        r["gate_id"] for r in (land_state.get("gates") or []) if isinstance(r, dict) and r.get("gate_id") in ARGV_GATES
    }
    skill_rec = (land_state.get("skill_gates") or {}).get("adversarial-review")
    outcome = skill_rec.get("outcome") if isinstance(skill_rec, dict) else None
    skill_exit = 0 if outcome == "pass" else (1 if outcome == "fail" else None)
    skill_accepted = "land" if outcome in ("pass", "fail") else "none"
    trace: dict[str, Any] = {
        "adversarial-review": {"started": skill_starts > 0, "exit": skill_exit,
                               "accepted_by": skill_accepted, "start_count": skill_starts},
    }
    for gid in ARGV_GATES:
        trace[gid] = {"started": starts[gid] > 0, "exit": exits[gid],
                      "accepted_by": "land" if gid in accepted_argv else "none", "start_count": starts[gid]}
    return trace


def _gate_ok(g: dict[str, Any], *, started: bool, exit_code: int | None, accepted_by: str, count: int) -> bool:
    return (g.get("started") is started and g.get("exit") == exit_code
            and g.get("accepted_by") == accepted_by and g.get("start_count") == count)


def validate_gate_trace(arm: str, path: str, action: str, kind: str | None, trace: dict[str, Any]) -> list[str]:
    """Validate per-gate trace against the arm/path contract. Returns error strings."""
    errs: list[str] = []
    if path == "clean":
        if action != "land-awaits-review":
            errs.append(f"clean path expected land-awaits-review, got {action!r}")
        for gid in ALL_GATES:
            if not _gate_ok(trace.get(gid) or {}, started=True, exit_code=0, accepted_by="land", count=1):
                errs.append(f"clean gate {gid} invalid trace: {trace.get(gid)}")
        return errs

    if action != "land-parked":
        errs.append(f"failed_review expected land-parked, got {action!r}")
    if not _gate_ok(trace.get("adversarial-review") or {}, started=True, exit_code=1, accepted_by="land", count=1):
        errs.append(f"failed_review skill gate invalid trace: {trace.get('adversarial-review')}")
    expect_run = arm == "old"
    expected_kind = "gate-failed" if expect_run else "skill-gate-failed"
    if kind != expected_kind:
        errs.append(f"{arm} failed_review expected kind={expected_kind!r}, got {kind!r}")
    for gid in ARGV_GATES:
        ok = _gate_ok(trace.get(gid) or {}, started=expect_run, exit_code=(0 if expect_run else None),
                      accepted_by=("land" if expect_run else "none"), count=(1 if expect_run else 0))
        if not ok:
            errs.append(f"{arm} failed_review gate {gid} invalid trace: {trace.get(gid)}")
    return errs


def _verify_push(origin: Path, base_sha: str, feature_sha: str) -> bool:
    """Verify bare remote main advanced and contains ``feature_sha`` as an ancestor."""
    new_main = _git(["rev-parse", "refs/heads/main"], origin)
    if new_main == base_sha:
        return False
    cp = subprocess.run(["git", "merge-base", "--is-ancestor", feature_sha, "refs/heads/main"],
                        cwd=str(origin), capture_output=True, text=True, check=False, timeout=30)
    return cp.returncode == 0


def run_single(
    scripts_dir: Path, *, arm: str, path: str, run_index: int,
    review_s: float, remote_s: float, cpu_iters: int, review_gate_s: float,
    save_ndjson_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute one isolated land benchmark run and return its record."""
    load = read_uptime_load()
    timeout_s = max(300, int(review_s + max(remote_s, review_gate_s) * 4 + 240))
    tmp = Path(tempfile.mkdtemp(prefix=f"land-bench-run-{arm}-{path}-"))
    try:
        fx = _setup_fixture(tmp, scripts_dir, remote_s=remote_s, cpu_iters=cpu_iters, review_gate_s=review_gate_s)
        plan_dir, env = fx["plan_dir"], fx["env"]
        t0 = time.monotonic()
        _, out, timed_out = _run_py(scripts_dir, ["land", str(plan_dir)], env, timeout_s)
        if out.get("action") != "invoke-skill" or out.get("gate") != "adversarial-review":
            act = out.get("action")
            is_real_refusal = (not timed_out) and isinstance(act, str) and act not in ("", "timeout")
            detail = str(out.get("brief") or out.get("message") or json.dumps(out))
            prefix = "fixture refused" if is_real_refusal else ("timed out" if timed_out else "crashed")
            return {"arm": arm, "path": path, "run": run_index, "ok": False, "refused": is_real_refusal,
                    "refusal": detail if is_real_refusal else None, "wall_s": round(time.monotonic() - t0, 3),
                    "load": load, "timed_out": timed_out, "action": act, "kind": out.get("kind"),
                    "gate_trace": {}, "push_verified": None, "errors": [f"{prefix} before invoke-skill: {detail}"]}

        skill_starts = 1
        time.sleep(review_s)
        status = "passed" if path == "clean" else "failed"
        _, out, to2 = _run_py(scripts_dir, ["land-record", str(plan_dir), "--gate", "adversarial-review", "--status", status], env, timeout_s)
        timed_out = timed_out or to2
        if out.get("action") == "land-gate-recorded":
            _, out, to3 = _run_py(scripts_dir, ["land", str(plan_dir)], env, timeout_s)
            timed_out = timed_out or to3
        if out.get("action") == "invoke-skill" and out.get("gate") == "adversarial-review":
            skill_starts += 1
        wall_s = round(time.monotonic() - t0, 3)

        sf = fx["root"] / ".git" / "plan-state" / "bench-plan" / "land.json"
        land_state = (sj.load_dict(sf.read_bytes()) or {}) if sf.is_file() else {}
        trace = _read_gate_trace(fx["trace_file"], land_state, skill_starts)
        errs = validate_gate_trace(arm, path, str(out.get("action") or ""), out.get("kind"), trace)

        push_verified: bool | None = None
        if path == "clean" and not errs:
            ack_rc, ack_out, ack_to = _run_py(scripts_dir, ["land-ack", str(plan_dir), "--note", "bench"], env, timeout_s)
            timed_out = timed_out or ack_to
            push_verified = (ack_rc == 0 and ack_out.get("action") == "landed"
                             and _verify_push(fx["origin"], fx["base_sha"], fx["feature_sha"]))
            if not push_verified:
                errs.append(f"push verification failed: rc={ack_rc} action={ack_out.get('action')!r}")

        if save_ndjson_dir is not None and (plan_dir / "run.ndjson").is_file():
            save_ndjson_dir.mkdir(parents=True, exist_ok=True)
            dest = (save_ndjson_dir / f"{arm}_{path}_run{run_index}.ndjson").resolve()
            if not dest.is_relative_to(save_ndjson_dir.resolve()):
                raise ValueError(f"ndjson destination escapes save dir: {dest}")
            shutil.copy2(plan_dir / "run.ndjson", dest)

        return {"arm": arm, "path": path, "run": run_index, "ok": (not errs and not timed_out), "refused": False,
                "wall_s": wall_s, "load": load, "timed_out": timed_out, "action": out.get("action"),
                "kind": out.get("kind"), "gate_trace": trace, "push_verified": push_verified, "errors": errs}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _load_flags(old_runs: list[dict[str, Any]], new_runs: list[dict[str, Any]], path: str) -> list[dict[str, Any]]:
    flags: list[dict[str, Any]] = []
    for o, n in zip(old_runs, new_runs):
        l1_o, l1_n = (o.get("load") or {}).get("load_1m"), (n.get("load") or {}).get("load_1m")
        if l1_o is None or l1_n is None:
            continue
        base = min(l1_o, l1_n)
        rel = (abs(l1_o - l1_n) / base) if base > 0 else (1.0 if max(l1_o, l1_n) > 0 else 0.0)
        if rel > 0.5:
            flags.append({"path": path, "run": o["run"], "old_load_1m": l1_o, "new_load_1m": l1_n, "rel_diff_pct": round(rel * 100, 1)})
    return flags


def _arm_median(arm_runs: list[dict[str, Any]], expected_runs: int) -> float | None:
    """Return median ``wall_s`` only when all expected runs exist and succeeded."""
    if expected_runs <= 0 or len(arm_runs) < expected_runs:
        return None
    if not all(r.get("ok") and not r.get("timed_out") for r in arm_runs):
        return None
    return round(statistics.median(r["wall_s"] for r in arm_runs), 3)


def _aggregate_benchmark(
    results: dict[str, dict[str, list[dict[str, Any]]]], *,
    old_ref: str, old_sha: str, new_ref: str, new_sha: str,
    params: dict[str, Any], refusal: str | None,
) -> dict[str, Any]:
    """Build one unified benchmark report from all recorded runs (including on BLOCKED)."""
    runs = int(params["runs"])
    all_runs = [r for p in results.values() for arm_runs in p.values() for r in arm_runs]
    errors = sum(0 if r.get("ok") else 1 for r in all_runs)
    timeouts = sum(1 for r in all_runs if r.get("timed_out"))
    skips = max(0, 4 * runs - len(all_runs))

    clean_old = _arm_median(results["clean"]["old"], runs)
    clean_new = _arm_median(results["clean"]["new"], runs)
    fail_old = _arm_median(results["failed_review"]["old"], runs)
    fail_new = _arm_median(results["failed_review"]["new"], runs)
    clean_delta = round(clean_new - clean_old, 3) if (clean_old is not None and clean_new is not None) else None
    saved_s = round(fail_old - fail_new, 3) if (fail_old is not None and fail_new is not None) else None
    threshold_s = round(max(float(params["C"]), float(params["S"]), float(params["L"])) - 15.0, 3)

    all_ok = (errors == 0 and timeouts == 0 and skips == 0 and clean_delta is not None and saved_s is not None)
    sens_passed = bool(all_ok and saved_s is not None and saved_s >= threshold_s)
    status = "BLOCKED" if refusal is not None else ("OK" if all_ok else "FAILED")
    flags = _load_flags(results["clean"]["old"], results["clean"]["new"], "clean") + _load_flags(
        results["failed_review"]["old"], results["failed_review"]["new"], "failed_review"
    )
    out: dict[str, Any] = {
        "status": status, "old_ref": old_ref, "old_sha": old_sha,
        "new_ref": new_ref, "new_sha": new_sha, "params": params, "caveat": CAVEAT,
        "medians": {
            "clean_old_s": clean_old, "clean_new_s": clean_new, "clean_delta_s": clean_delta,
            "failed_review_old_s": fail_old, "failed_review_new_s": fail_new, "failed_review_saved_s": saved_s,
        },
        "sensitivity": {"threshold_s": threshold_s, "saved_s": saved_s, "passed": sens_passed},
        "load_flags": flags, "counts": {"errors": errors, "skips": skips, "timeouts": timeouts}, "runs": results,
    }
    if refusal is not None:
        out["refusal"] = refusal
    return out


def run_benchmark(
    repo_root: Path, old_ref: str, new_ref: str, *, runs: int = 3,
    review_s: float = 60.0, remote_s: float = 120.0, local_s: float = 60.0, review_gate_s: float = 30.0,
    save_ndjson_dir: Path | None = None,
) -> dict[str, Any]:
    """Run the full sequential benchmark (old then new) for clean and failed-review paths."""
    old_sha, new_sha = _git(["rev-parse", old_ref], repo_root), _git(["rev-parse", new_ref], repo_root)
    cpu_iters = calibrate_cpu_work(local_s)
    params = {"R": review_s, "C": remote_s, "S": local_s, "L": review_gate_s, "runs": runs, "cpu_iters": cpu_iters}
    results: dict[str, dict[str, list[dict[str, Any]]]] = {"clean": {"old": [], "new": []}, "failed_review": {"old": [], "new": []}}
    refusal: str | None = None

    with checkout_ref(repo_root, old_sha, "old") as old_scripts, checkout_ref(repo_root, new_sha, "new") as new_scripts:
        for path in ("clean", "failed_review"):
            for i in range(1, runs + 1):
                rec = run_single(old_scripts, arm="old", path=path, run_index=i,
                                 review_s=review_s, remote_s=remote_s, cpu_iters=cpu_iters, review_gate_s=review_gate_s)
                results[path]["old"].append(rec)
                if rec.get("refused"):
                    refusal = str(rec.get("refusal") or "old ref refused fixture")
                    break
            if refusal is not None:
                break
            for i in range(1, runs + 1):
                results[path]["new"].append(run_single(
                    new_scripts, arm="new", path=path, run_index=i, review_s=review_s, remote_s=remote_s,
                    cpu_iters=cpu_iters, review_gate_s=review_gate_s, save_ndjson_dir=save_ndjson_dir))

    return _aggregate_benchmark(
        results, old_ref=old_ref, old_sha=old_sha, new_ref=new_ref, new_sha=new_sha,
        params=params, refusal=refusal,
    )


def _exit_code(data: dict[str, Any]) -> int:
    """Exit 0 only on OK or a clean BLOCKED refusal with no prior errors/timeouts."""
    status = data.get("status")
    if status == "OK":
        return 0
    if status == "BLOCKED":
        cnt = data.get("counts") or {}
        all_runs = [r for p in (data.get("runs") or {}).values() for arm_runs in p.values() for r in arm_runs]
        refusals = sum(1 for r in all_runs if r.get("refused"))
        non_refusal_errors = sum(1 for r in all_runs if not r.get("ok") and not r.get("refused"))
        if int(cnt.get("timeouts", 0)) == 0 and non_refusal_errors == 0 and int(cnt.get("errors", 0)) <= max(1, refusals):
            return 0
    return 1


def _default_old_ref(repo_root: Path) -> str:
    """Return the pinned pre-change baseline commit when present in ``repo_root``."""
    pinned = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{PRE_CHANGE_OLD_REF}^{{commit}}"],
                            cwd=str(repo_root), capture_output=True, text=True, check=False, timeout=30)
    if pinned.returncode == 0 and pinned.stdout.strip():
        return PRE_CHANGE_OLD_REF
    cp = subprocess.run(["git", "merge-base", "origin/main", "HEAD"], cwd=str(repo_root),
                        capture_output=True, text=True, check=False, timeout=30)
    return cp.stdout.strip() if cp.returncode == 0 and cp.stdout.strip() else "origin/main"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo-root", default=None, help="Git repository root (default: current toplevel)")
    parser.add_argument("--old-ref", default=None, help="Baseline git ref to benchmark")
    parser.add_argument("--new-ref", default="HEAD", help="Candidate git ref to benchmark")
    parser.add_argument("--runs", type=int, default=3, help="Sequential runs per arm and path")
    parser.add_argument("-R", dest="review_s", type=float, default=60.0, help="Simulated review wait seconds")
    parser.add_argument("-C", dest="remote_s", type=float, default=120.0, help="Remote CI stub seconds")
    parser.add_argument("-S", dest="local_s", type=float, default=60.0, help="Local CPU stub seconds")
    parser.add_argument("-L", dest="review_gate_s", type=float, default=30.0, help="LLM review stub seconds")
    parser.add_argument("--out-json", required=True, help="Output path for benchmark JSON report")
    parser.add_argument("--out-png", required=True, help="Output path for rendered PNG (or HTML fallback)")
    parser.add_argument("--save-ndjson-dir", default=None, help="Optional directory to save new-arm run.ndjson files")
    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root).resolve() if args.repo_root else Path(_git(["rev-parse", "--show-toplevel"], Path.cwd()))
    data = run_benchmark(
        repo_root, args.old_ref or _default_old_ref(repo_root), args.new_ref, runs=args.runs,
        review_s=args.review_s, remote_s=args.remote_s, local_s=args.local_s,
        review_gate_s=args.review_gate_s, save_ndjson_dir=Path(args.save_ndjson_dir) if args.save_ndjson_dir else None,
    )
    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")  # single-writer: CLI output path
    render_png(data, Path(args.out_png))
    return _exit_code(data)


if __name__ == "__main__":
    raise SystemExit(main())
