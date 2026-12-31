"""Fail-closed disjoint-path review carry engine for two-lane PR and Local land.
Carries only allowlisted settled review passes when every review input is unchanged; test gates and PR CI always run fresh.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import auto_land as al
import land_answer as la
import land_gate as lgt
import land_state as lst
import review_context as rvs
import run_state_io as rsi
import safe_json as sj
import shipping as shp
import verifier_park as vpk
from worktree import git

CARRY_VERSION, MODE_ENV, VERIFIED_ON_BOX = 1, "PLAN_EXECUTE_PR_REVIEW_CARRY", lgt.VERIFIED_ON_BOX
REVIEW_ARGV_PREFIXES = ("llm-review-", "cross-family-review-")
ALLOWED_REVIEW_SKILLS = frozenset({"adversarial-review", "review-adversarial-general"})
_MODE_MAP = {"on": "on", "1": "on", "shadow": "shadow", "off": "off", "0": "off"}
_CLAUDE_SUBDIRS = frozenset({"commands", "skills", "agents"})
_FORCE_PATHS = frozenset(
    "scripts/gearbox-classify.py scripts/deploy.pathspec scripts/codex_supervised.py scripts/codex_watchdog.py "
    "scripts/resolve_route.py scripts/model_prices.py scripts/resolve_route_demo.py skills/_shared/grill-adversarial-review.md "
    "scripts/agent_janitor.py scripts/janitor_codex_broker.py scripts/janitor_lima.py scripts/janitor_paths.py "
    "scripts/_improve_evidence_store.py scripts/improve_evidence.py scripts/improve_focus.py "
    "scripts/improve_focus_evidence.py scripts/improve_ledger.py "
    "scripts/govrun_room.py scripts/govrun_config.py scripts/govrun_errors.py "  # via dispatch_limits
    "scripts/worktree_archive.py scripts/worktree_facts.py scripts/orca_path.py scripts/systemd_jobs.py "
    "scripts/cirun_lib.py scripts/cirun_only.py scripts/cirun_result.py".split())  # via land_broker, plan_improve_handoff & start_check
_FORCE_DIRS = (
    ".github/workflows", ".github/actions", "githooks", "scripts/quality", "references/adversarial-review", "commands", "agents", "_bmad",
    "skills/adversarial-review", "skills/review-adversarial-general", "skills/code-review", "skills/plan-execute/scripts", "skills/plan-execute/references")
_FORCE_NAMES = frozenset(
    "makefile gnumakefile conftest.py pyproject.toml pytest.ini setup.cfg package-lock.json npm-shrinkwrap.json pnpm-lock.yaml "
    "go.sum model-routing.yaml claude.md claude.local.md agents.md .review-exclude "
    "codex_review_backend.py scoped_claude_review.py verifier_park.py review_context.py review_size_check.py review_finding_lines.py specialist_review.py "
    "untrusted_block.py egress.py ssot_policy.py gitleaks_run.py empty_surface.py review_surface_guard.py proc_group.py "
    "safe_json.py latest_by_key.py gate_timing.py land_pr_carry.py land_answer.py auto_land.py".split())
_FORCE_NAME_GLOBS = ("requirements*.txt", "*.lock", ".gitleaks*", "settings*.json", "eval-gates*.json", "llm_review_*.py", "codex_review_*")
_SHELL_CMDS = frozenset({"sh", "bash"})
_PY_CMD_RE, _PY_SAFE_FLAG_RE = re.compile(r"\Apython(?:3(?:\.\d+)?)?\Z"), re.compile(r"\A-[BEIOsSuP]+\Z")
_SH_PATH = (r'''(?:"(?:\$HOME/|\$\{HOME\}/)?(?:[a-zA-Z0-9_./~-]+/)?llm_review_gate\.py"|'''
            r"""'(?:[a-zA-Z0-9_./~-]+/)?llm_review_gate\.py'|(?:\$HOME/|\$\{HOME\}/)?(?:[a-zA-Z0-9_./~-]+/)?llm_review_gate\.py)""")
_SH_FLAGS = r"(?:[ \t]+--?[a-zA-Z0-9_-]+(?:=[a-zA-Z0-9_./:@+-]+|[ \t]+[a-zA-Z0-9_./:@+][a-zA-Z0-9_./:@+-]*)?)*"
_SH_DIRECT_RE = re.compile(rf"\A(?:exec[ \t]+)?python3?(?:\.\d+)?[ \t]+(?:-[BEIOsSuP]+[ \t]+)*{_SH_PATH}{_SH_FLAGS}\Z")
_SH_FALLBACK_RE = re.compile(rf'\Ap={_SH_PATH};[ \t]*\[[ \t]*-f[ \t]+"\$p"[ \t]*\][ \t]*\|\|[ \t]*p={_SH_PATH};'
                             rf'[ \t]*exec[ \t]+python3?(?:\.\d+)?[ \t]+(?:-[BEIOsSuP]+[ \t]+)*"\$p"{_SH_FLAGS}\Z')
_STR_KEYS = ("base_sha", "reviewed_sha", "gate_key", "plan_tree_id", "gate_set_digest", "land_harness", "routing_ssot_digest", "outer_registry_digest")


class _GitError(Exception):
    """Any git failure while evaluating carry inputs — always fails closed."""

def mode() -> str:
    """Carry mode: 'on' (default), 'shadow', or 'off'; unknown values fail closed to 'off'."""
    raw = os.environ.get(MODE_ENV)
    return "on" if raw is None else _MODE_MAP.get(raw.strip().lower(), "off")

def _g(args: list[str], cwd: str | Path) -> str:
    rc, out, err = git(args, cwd, strip=False)
    if rc != 0:
        raise _GitError(f"git {' '.join(args[:3])}: {(err or out).strip()[:200]}")
    return out

def _is_dirty(cwd: str | Path) -> bool:
    return bool(_g(["status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"], cwd).strip())

def _base_excludes(cwd: str | Path, base: str) -> list[str]:
    ls_out = _g(["ls-tree", base, "--", ".review-exclude"], cwd).strip()
    if not ls_out:
        return []
    parts = ls_out.split()
    if len(parts) < 2 or parts[1] != "blob" or parts[0] == "120000":
        raise _GitError("non-regular .review-exclude in base")
    return [ln.strip() for ln in _g(["show", f"{base}:.review-exclude"], cwd).splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")]

def _diff_pathspec(excludes: list[str]) -> list[str]:
    items = list(dict.fromkeys(e.rstrip("/") for e in excludes if e.rstrip("/")))
    if bad := next((x for x in items if x.startswith(":")), None):
        raise _GitError(f"unsupported exclude pathspec: {bad}")
    return ["--", ".", *(f":(exclude){x}" for x in items)]

def _patch_id(cwd: str | Path, base: str, reviewed: str, pathspec: list[str]) -> str:
    diff = subprocess.run(["git", "diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color", "--no-relative",
                           "--ignore-submodules=none", base, reviewed, *pathspec], cwd=str(cwd), capture_output=True, check=False, timeout=120)
    if diff.returncode != 0:
        raise _GitError(f"git diff failed (rc={diff.returncode})")
    pid = subprocess.run(["git", "patch-id", "--stable"], cwd=str(cwd), input=diff.stdout, capture_output=True, check=False, timeout=120)
    if pid.returncode != 0:
        raise _GitError(f"git patch-id failed (rc={pid.returncode})")
    return (pid.stdout.decode("utf-8", errors="strict").strip().split() or [""])[0]

def _range_paths(cwd: str | Path, old_base: str, new_base: str) -> list[str]:
    lines = _g(["rev-list", "--parents", f"{old_base}..{new_base}"], cwd).splitlines()
    if not lines:
        raise _GitError(f"empty rev-list for {old_base[:12]}..{new_base[:12]}")
    touched, common = set(), ["--no-renames", "--no-relative", "--ignore-submodules=none", "--name-only", "-z"]
    for commit, *parents in (ln.split() for ln in lines):
        cmds = ([["diff-tree", "-r", "--root", "--no-commit-id", *common, commit]] if not parents
                else [["diff", *common, p, commit] for p in parents])
        for cmd in cmds:
            touched.update(p for p in _g(cmd, cwd).split("\0") if p)
    return sorted(touched)

def _routing_ssot_digest() -> str | None:
    try:
        return hashlib.sha256(Path(vpk._ssot_path()).read_bytes()).hexdigest()
    except OSError:
        return None

def _outer_registry_digest(plan_dir: str | Path) -> str | None:
    merged: dict[str, Any] = {}
    for path, opt in ((shp._bundled_default("eval-gates.default.json"), False),
                      (shp.find_project_root(plan_dir) / ".claude" / "eval-gates.json", True)):
        try:
            path.lstat()
        except OSError as exc:
            if opt and isinstance(exc, FileNotFoundError):
                continue
            return None
        try:
            if (data := sj.load_dict(path.read_bytes())) is None:
                return None
        except OSError:
            return None
        merged.update(data)
    return hashlib.sha256(json.dumps(merged, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

def force_reset_hits(paths: list[str]) -> list[str]:
    """Return sorted subset of `paths` that always force a full review reset."""
    def hit(p: str) -> bool:
        pl, parts = p.lower(), p.lower().split("/")
        return (pl in _FORCE_PATHS or parts[-1] in _FORCE_NAMES or "rules" in parts
                or any(parts[i] == ".claude" and parts[i + 1] in _CLAUDE_SUBDIRS for i in range(len(parts) - 1))
                or any(pl == d or pl.startswith(d + "/") for d in _FORCE_DIRS)
                or any(fnmatchcase(parts[-1], pat) for pat in _FORCE_NAME_GLOBS))
    return sorted(p for p in paths if hit(p))

def _strip_env(argv: list[str]) -> list[str] | None:
    for i, tok in enumerate(argv[1:], 1):
        if tok == "--" or tok.startswith("-"):
            return (argv[i + 1:] or None) if tok == "--" else None
        if not ("=" in tok and tok.split("=", 1)[0].isidentifier()):
            return argv[i:]
    return None

def _is_llm_review_argv(argv: Any) -> bool:
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return False
    cmd0 = argv[0].rsplit("/", 1)[-1].lower()
    if cmd0 == "env":
        return (rest := _strip_env(argv)) is not None and _is_llm_review_argv(rest)
    if cmd0 in _SHELL_CMDS:
        return (len(argv) == 3 and argv[1] == "-c" and "\n" not in argv[2] and "\r" not in argv[2]
                and bool(_SH_DIRECT_RE.match(argv[2]) or _SH_FALLBACK_RE.match(argv[2])))
    if not _PY_CMD_RE.match(cmd0):
        return False
    for tok in argv[1:]:
        if tok.startswith("-"):
            if not _PY_SAFE_FLAG_RE.match(tok):
                return False
            continue
        return tok == "llm_review_gate.py" or tok.endswith("/llm_review_gate.py")
    return False

def is_carryable_review_gate(gid: str, g: dict[str, Any]) -> bool:
    """Strict positive allowlist of review gates eligible to carry across a disjoint base move."""
    if not isinstance(gid, str) or not isinstance(g, dict):
        return False
    kind = g.get("kind")
    if kind == "skill":
        skill = g.get("skill")
        return isinstance(skill, str) and skill in ALLOWED_REVIEW_SKILLS and (gid == skill or gid.startswith(f"{skill}-"))
    if kind == "argv":
        allow = g.get("env_allowlist")
        return (isinstance(allow, list) and all(isinstance(x, str) for x in allow) and gid.startswith(REVIEW_ARGV_PREFIXES)
                and _is_llm_review_argv(g.get("argv")) and {rvs.BASE_ENV, rvs.EXCLUDE_ENV} <= set(allow))
    return False

def _invalid_basis(b: Any) -> bool:
    return (not isinstance(b, dict) or b.get("carry_version") != CARRY_VERSION
            or not isinstance(b.get("patch_id"), str) or not isinstance(b.get("claude_verifier_allowed"), bool)
            or not all(isinstance(b.get(k), str) and bool(b[k]) for k in _STR_KEYS)
            or not all(isinstance(b.get(k), list) and all(isinstance(x, str) for x in b[k]) for k in ("plan_paths", "excludes"))
            or not all(isinstance(b.get(k), dict) for k in ("plan_blobs_head", "plan_blobs_base")))

def _prior_basis_reason(st: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    old_b, prior_key = st.get("carry_basis"), st.get("gate_key")
    if old_b is None or _invalid_basis(old_b):
        return None, ("no-basis" if old_b is None else "legacy-state")
    if not (isinstance(prior_key, str) and bool(prior_key) and old_b["gate_key"] == prior_key):
        return old_b, "stale-basis"
    return old_b, None

def _ls_tree(cwd: str, rev: str) -> tuple[list[str], dict[str, list[str]]]:
    rows = [r for r in _g(["ls-tree", "-r", "-z", "--full-tree", rev], cwd).split("\0") if r]
    return rows, {p: [m.split()[0], m.split()[2]] for m, p in (r.split("\t", 1) for r in rows)}

def basis(plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any], gates: list[tuple[str, dict[str, Any]]],
          base: str, tree: str | Path | None, key: str) -> dict[str, Any]:
    """Snapshot every input that determines whether review passes remain valid."""
    cwd, slug = str(tree or ctx["plan_tree"]), ctx["slug"]
    base_rev = _g(["rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"], cwd).strip()
    head_rev = _g(["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], cwd).strip()
    reviewed = st.get("reviewed_sha") or head_rev
    if reviewed != head_rev or git(["merge-base", "--is-ancestor", base_rev, reviewed], cwd)[0] != 0:
        raise _GitError(f"invalid HEAD/base relation ({base_rev[:12]}..{str(reviewed)[:12]})")
    excludes = [f"_plans/{slug}", *_base_excludes(cwd, base_rev)]
    pathspec = _diff_pathspec(excludes)
    plan_paths = sorted(p for p in _g(["diff", "--no-renames", "--no-relative", "--ignore-submodules=none",
                                       "--name-only", "-z", base_rev, reviewed, *pathspec], cwd).split("\0") if p)
    head_rows, head_map = _ls_tree(cwd, reviewed)
    _, base_map = _ls_tree(cwd, base_rev)
    own = f"\t_plans/{slug}/"
    tree_id = hashlib.sha256("\0".join([*(r for r in head_rows if own not in r), ""]).encode()).hexdigest()
    return {
        "carry_version": CARRY_VERSION, "base_sha": base_rev, "reviewed_sha": reviewed, "gate_key": key,
        "plan_tree_id": tree_id, "plan_paths": plan_paths, "excludes": excludes,
        "plan_blobs_head": {p: head_map.get(p) for p in plan_paths}, "plan_blobs_base": {p: base_map.get(p) for p in plan_paths},
        "patch_id": _patch_id(cwd, base_rev, reviewed, pathspec), "gate_set_digest": lgt._gate_set_digest(gates),
        "land_harness": rvs.land_harness(plan_dir), "claude_verifier_allowed": bool(al.claude_verifier_allowed(cwd)),
        "routing_ssot_digest": _routing_ssot_digest(), "outer_registry_digest": _outer_registry_digest(plan_dir),
    }

def _check_range(cwd: str, slug: str, old_b: dict[str, Any], new_b: dict[str, Any], out: dict[str, Any]) -> str | None:
    old_base, new_base = old_b["base_sha"], new_b["base_sha"]
    if old_base == new_base:
        return "base-unmoved"
    if (rc := git(["merge-base", "--is-ancestor", old_base, new_base], cwd)[0]) not in (0, 1):
        raise _GitError("git merge-base --is-ancestor failed")
    if rc != 0:
        return "not-ancestor"
    out["moved_paths"] = moved = _range_paths(cwd, old_base, new_base)
    out["force_reset_hits"] = hits = force_reset_hits(moved)
    if hits:
        return "force-reset-path"
    targets = (*old_b["plan_paths"], *new_b["plan_paths"], f"_plans/{slug}")
    return "plan-path-touched" if any(p == t or p.startswith(t + "/") or t.startswith(p + "/") for p in moved for t in targets) else None

def _check_invariants(old_b: dict[str, Any], new_b: dict[str, Any]) -> str | None:
    if not old_b["plan_paths"] or not new_b["plan_paths"]:
        return "empty-plan-paths"
    pairs = (("plan-paths", "plan_paths"), ("patch-id", "patch_id"), ("blob-head", "plan_blobs_head"),
             ("blob-base", "plan_blobs_base"), ("gate-set-digest", "gate_set_digest"), ("excludes", "excludes"),
             ("land-harness", "land_harness"), ("claude-verifier-allowed", "claude_verifier_allowed"))
    if bad := next((r for r, k in pairs if new_b[k] != old_b[k]), None):
        return bad
    return next((r for r, k in (("routing-ssot", "routing_ssot_digest"), ("outer-registry", "outer_registry_digest"))
                 if not new_b[k] or new_b[k] != old_b[k]), None)

def decide(plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any], gates: list[tuple[str, dict[str, Any]]],
           base: str, tree: str | Path | None, key: str) -> dict[str, Any]:
    """Decide 'carry' or 'reset' fail-closed by comparing `st['carry_basis']` with the current candidate."""
    cur_mode, cwd = mode(), str(tree or ctx["plan_tree"])
    out: dict[str, Any] = {"decision": "reset", "reason": None, "mode": cur_mode, "carry_version": CARRY_VERSION,
                           "moved_paths": [], "force_reset_hits": [], "basis": None}
    if cur_mode == "off":
        return {**out, "reason": "mode-off"}
    try:
        reason: str | None = "dirty-tree" if _is_dirty(cwd) else None
        if reason is None:
            out["basis"] = new_b = basis(plan_dir, ctx, st, gates, base, cwd, key)
            old_b, reason = _prior_basis_reason(st)
            if reason is None and old_b is not None:
                reason = _check_range(cwd, ctx["slug"], old_b, new_b, out) or _check_invariants(old_b, new_b)
    except Exception as exc:  # noqa: BLE001 — fail closed: any error resets carry
        out["basis"], out["error"], reason = None, str(exc)[:300], "git-error"
    if cur_mode == "shadow":
        out["shadow"] = {"decision": "reset" if reason else "carry", "reason": reason,
                         **({"error": out.pop("error")} if "error" in out else {})}
        return {**out, "decision": "reset", "reason": "mode-shadow"}
    return {**out, "decision": "reset" if reason else "carry", "reason": reason}

def _keep_record(rec: Any, old_key: str | None, new_key: str, expected_outcome: str) -> dict[str, Any] | None:
    if not isinstance(rec, dict) or not old_key or rec.get("gate_key") != old_key:
        return None
    fc, bf, cn = rec.get("findings_count"), rec.get("blocking_findings"), rec.get("carried_n")
    if ((fc is not None and (type(fc) is not int or fc != 0)) or (bf is not None and (type(bf) is not int or bf != 0))
            or (cn is not None and (type(cn) is not int or cn < 0)) or la.effective_gate_outcome(rec) != expected_outcome):
        return None
    return {**rec, "gate_key": new_key, "carried_from": old_key, "carried_n": (cn or 0) + 1}

def _collect_carried(st: dict[str, Any], by_id: dict[str, dict[str, Any]], old_key: str | None, key: str) -> dict[str, dict[str, Any]]:
    specs = (("skill_gates", "pass", "skill"), ("argv_gates", "pass", "argv"), ("on_box_gates", VERIFIED_ON_BOX, None))
    return {f: {gid: c for gid, rec in (st.get(f) or {}).items()
                if (g := by_id.get(gid)) and (not rk or g.get("kind") == rk)
                and is_carryable_review_gate(gid, g) and (c := _keep_record(rec, old_key, key, s)) is not None} for f, s, rk in specs}

def _preserve_on_box_hold(st: dict[str, Any], kept_on_box: dict[str, Any]) -> None:
    prior = st.get("on_box_gates")
    dropped = [k for k in (prior if isinstance(prior, dict) else ()) if isinstance(k, str) and k not in kept_on_box]
    if dropped:
        cur = st.get("on_box_hold")
        st["on_box_hold"] = sorted({*(x for x in (cur if isinstance(cur, list) else ()) if isinstance(x, str)), *dropped})

def apply_carry(plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any],
                gates: list[tuple[str, dict[str, Any]]], key: str, verdict: dict[str, Any]) -> dict[str, Any]:
    """Apply `verdict`, preserve on-box holds verbatim, save atomically, and log `land_pr_carry`."""
    by_id, (old_basis, prior_err) = dict(gates), _prior_basis_reason(st)
    if verdict.get("decision") == "carry" and prior_err is not None:
        verdict = {**verdict, "decision": "reset", "reason": verdict.get("reason") or prior_err}
    old_key, from_base = (old_basis["gate_key"], old_basis["base_sha"]) if old_basis is not None else (None, None)
    to_base = (verdict.get("basis") or {}).get("base_sha") or st.get("base_sha")
    kept = (_collect_carried(st, by_id, old_key, key) if verdict.get("decision") == "carry" and prior_err is None
            else {"skill_gates": {}, "argv_gates": {}, "on_box_gates": {}})
    _preserve_on_box_hold(st, kept["on_box_gates"])
    cset = {gid for recs in kept.values() for gid in recs}
    carried, rerun = sorted(cset), sorted(set(by_id) - cset)
    extra = {k: verdict[k] for k in ("shadow", "error") if verdict.get(k) is not None}
    summary = {"decision": verdict["decision"], "reason": verdict.get("reason"), "mode": verdict.get("mode"),
               "moved_paths": verdict.get("moved_paths") or [], "force_reset_hits": verdict.get("force_reset_hits") or [], **extra}
    st.update({"gate_key": key, **kept, "last_pr_carry": summary, "carried_gates": carried, "ran_gates": rerun, "carried_from_base": from_base if carried else None})
    st.pop("carry_basis", None)
    if verdict.get("basis"):
        st["carry_basis"] = verdict["basis"]
    lst.save(plan_dir, ctx, st)
    rsi.log_event(plan_dir, "land_pr_carry", session_ids=[], slug=ctx["slug"], decision=verdict["decision"], reason=verdict.get("reason"),
                  mode=verdict.get("mode"), carry_version=CARRY_VERSION, from_key=old_key, to_key=key, from_base=from_base, to_base=to_base,
                  moved_paths=summary["moved_paths"], force_reset_hits=summary["force_reset_hits"], carried=carried, rerun=rerun, **extra)
    return {**verdict, "carried": carried, "rerun": rerun}

def prepare_gates(plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any], gates: list[tuple[str, dict[str, Any]]],
                  base: str, view: dict[str, Any] | None, key: str) -> dict[str, Any]:
    """Single-line entry hook for `land_pr._gates` (shared by PR Lane and Local Lane)."""
    tree, cur_mode = (view or {}).get("land_path") or ctx["plan_tree"], mode()
    if st.get("gate_key") != key:
        return apply_carry(plan_dir, ctx, st, gates, key, decide(plan_dir, ctx, st, gates, base, tree, key))
    cur = st.get("carry_basis")
    if not isinstance(cur, dict) or _invalid_basis(cur) or cur.get("gate_key") != key:
        if cur_mode == "off" or any(bool(st.get(f)) for f in ("skill_gates", "argv_gates", "on_box_gates")):
            if "carry_basis" in st:
                st.pop("carry_basis", None)
                lst.save(plan_dir, ctx, st)
        else:
            st.pop("carry_basis", None)
            try:
                if not _is_dirty(tree):
                    st["carry_basis"] = basis(plan_dir, ctx, st, gates, base, tree, key)
            except Exception:  # noqa: BLE001 — fail closed: unreadable or dirty basis is omitted
                st.pop("carry_basis", None)
            lst.save(plan_dir, ctx, st)
    return {"decision": "noop", "reason": "same-key", "mode": cur_mode,
            "carried": list(st.get("carried_gates") or []), "rerun": list(st.get("ran_gates") or [])}
