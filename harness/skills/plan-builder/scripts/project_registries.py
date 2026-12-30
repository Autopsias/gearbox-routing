#!/usr/bin/env python3
"""Project registry resolution for build-time validation: which project's
.claude/{deploy-targets,eval-gates}.json a build reads, merged over the
skill-bundled defaults.

Split out of build_plan.py when registry_root() pushed it past its size
baseline. These functions read files and return dicts; they call nothing
else in the builder.
"""
import json
import sys
from pathlib import Path

_PE_SCRIPTS = Path(__file__).resolve().parents[2] / "plan-execute" / "scripts"

# Single-sourced project root: /plan-execute resolves a plan's
# registries from the plan directory (shipping.find_project_root ->
# plan_scope.project_root), so a build without --register-in resolves them the
# same way instead of reading no project registry at all.
try:
    if str(_PE_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_PE_SCRIPTS))
    import plan_scope as _pscope
except ImportError:
    _pscope = None


def registry_root(project_root, out_path):
    """The project whose .claude/ registries a build validates against:
    --register-in when given, else derived from the plan directory exactly as
    /plan-execute derives it at run time. Without the fallback, a --rebuild
    without --register-in never read .claude/eval-gates.json and refused every
    project-only gate as "not in the project's .claude/eval-gates.json"."""
    if project_root or _pscope is None:
        return project_root
    plan_dir = Path(out_path)
    if plan_dir.suffix == ".html":  # legacy `<dir>/PLAN.html` output form
        plan_dir = plan_dir.parent
    return str(_pscope.project_root(plan_dir))


def load_project_registries(project_root):
    """Load .claude/{deploy-targets,eval-gates}.json from the project (if any)."""
    reg = {"deploy": {}, "gates": {}}
    if not project_root:
        return reg
    base = Path(project_root) / ".claude"
    for key, fname in (("deploy", "deploy-targets.json"), ("gates", "eval-gates.json")):
        p = base / fname
        if p.is_file():
            try:
                reg[key] = json.loads(p.read_text())
            except (json.JSONDecodeError, OSError) as e:
                raise ValueError(f"{p} is not valid JSON: {e}") from e
    return reg


def _bundled_gate_ids():
    p = _PE_SCRIPTS.parent / "references" / "eval-gates.default.json"
    if p.is_file():
        try:
            return set(json.loads(p.read_text()))
        except (json.JSONDecodeError, OSError):
            return set()
    return set()


def _bundled_registries():
    """Load the skill-bundled default registries (deploy-targets + eval-gates).

    Mirrors the merge order in plan-execute/scripts/shipping.py: bundled defaults
    are the floor; project-local files win when present (but here we only load the
    bundled floor for probe-flag access during build-time validation).
    """
    result = {"deploy": {}, "gates": {}}
    base = _PE_SCRIPTS.parent / "references"
    for key, fname in (("deploy", "deploy-targets.default.json"),
                       ("gates", "eval-gates.default.json")):
        p = base / fname
        if p.is_file():
            try:
                result[key] = json.loads(p.read_text())
            except (json.JSONDecodeError, OSError):
                pass
    return result


def _merged_registries(project_root):
    """Project-local registries merged OVER the bundled defaults (project wins)."""
    merged = _bundled_registries()
    local = load_project_registries(project_root)
    merged["deploy"].update(local["deploy"])
    merged["gates"].update(local["gates"])
    return merged


def _touch_paths(session, items_by_id):
    """Repo-relative touch paths declared on items owned by session."""
    paths = set()
    for iid in session.get("items") or []:
        raw = (items_by_id.get(iid) or {}).get("touches")
        if isinstance(raw, str):
            tokens = raw.replace(";", ",").split(",")
        elif isinstance(raw, (list, tuple)):
            tokens = [t for t in raw if isinstance(t, str)]
        else:
            tokens = []
        for tok in tokens:
            clean = tok.strip()
            if clean:
                paths.add(clean)
    return paths


def _transitive_depends_on(sid, sessions_by_id):
    """All transitive depends_on ancestor session ids of sid."""
    seen, stack = set(), list((sessions_by_id[sid].get("dispatch") or {}).get("depends_on") or [])
    while stack:
        dep = stack.pop()
        if dep in sessions_by_id and dep not in seen:
            seen.add(dep)
            stack.extend((sessions_by_id[dep].get("dispatch") or {}).get("depends_on") or [])
    return seen


def _session_gates(session, phases_by_id, resolve_verify, resolve_post_session):
    """Combined verify.gates and post_session.pre_deploy_gates for one session."""
    gates = list((resolve_verify(session, phases_by_id) or {}).get("gates") or [])
    if resolve_post_session is not None:
        ps = resolve_post_session(session, phases_by_id) or {}
    else:
        ps = session.get("post_session") or {}
    for gate in ps.get("pre_deploy_gates") or []:
        if gate not in gates:
            gates.append(gate)
    return gates


def _sensitive_hits_for_sessions(sessions, items_by_id, project_root):
    """Session ids whose declared touches trigger sensitive_paths runtime injection."""
    try:
        if str(_PE_SCRIPTS) not in sys.path:
            sys.path.insert(0, str(_PE_SCRIPTS))
        import sensitive_paths as sp  # noqa: PLC0415
    except ImportError:
        return [], False
    patterns = sp.load_patterns(project_root) if project_root else sp.SENSITIVE
    if patterns is None:
        return [s["id"] for s in sessions], True
    return [
        s["id"] for s in sessions if sp.hits(_touch_paths(s, items_by_id), patterns)
    ], False


def validate_project_gate_traps(
    spec, project_gates, phases_by_id, resolve_verify, route_hint,
    resolve_post_session=None, project_root=None,
):
    """Build-time refusal for two silent eval-gate confinement and worktree traps.

    1. Project overrides any llm-review-* or cross-family-review-* gate in
       .claude/eval-gates.json (e.g. closed-Codex confinement) but omits
       adversarial-review while a session either declares adversarial-review
       (verify.gates or post_session.pre_deploy_gates), declares peer_triggers,
       or touches a sensitive path that causes sensitive_paths.raise_gates to
       inject adversarial-review at runtime.
    2. In an isolated plan (plan_schema_version >= 7), an upstream session declares
       .claude/eval-gates.json in touches and names a gate G used downstream
       (in verify.gates or post_session.pre_deploy_gates) when G is not yet in
       project .claude/eval-gates.json.
    """
    sessions = [s for s in spec.get("sessions") or [] if isinstance(s, dict) and "id" in s]
    by_id = {s["id"]: s for s in sessions}
    items_by_id = {
        it["id"]: it for it in spec.get("items") or [] if isinstance(it, dict) and "id" in it
    }
    gates_by_sid = {
        s["id"]: _session_gates(s, phases_by_id, resolve_verify, resolve_post_session)
        for s in sessions
    }

    overrides_review = any(
        k.startswith(("llm-review-", "cross-family-review-")) for k in project_gates
    )
    if sessions and overrides_review and "adversarial-review" not in project_gates:
        declared = [
            s["id"] for s in sessions
            if "adversarial-review" in gates_by_sid[s["id"]] or s.get("peer_triggers")
        ]
        runtime_hits, policy_failed = _sensitive_hits_for_sessions(sessions, items_by_id, project_root)
        bad = list(dict.fromkeys([*declared, *runtime_hits]))
        if bad:
            why = (
                "unreadable sensitive-paths policy can inject 'adversarial-review'"
                if policy_failed and not declared
                else f"Session(s) {', '.join(bad)} trigger 'adversarial-review' (declared or via sensitive_paths)"
            )
            raise ValueError(
                f"{why}, which is missing from this project's .claude/eval-gates.json even though "
                "the project overrides llm-review-* or cross-family-review-* gates. Without an "
                "override, 'adversarial-review' silently falls back to the bundled skill default. "
                "Add 'adversarial-review' to .claude/eval-gates.json on main first "
                "(with land_covered_by='llm-review-high' and no at_land: true). "
                f"{route_hint}"
            )

    version = spec.get("plan_schema_version")
    if not (isinstance(version, int) and not isinstance(version, bool) and version >= 7):
        return
    editors = [s for s in sessions if ".claude/eval-gates.json" in _touch_paths(s, items_by_id)]
    for ed in editors:
        ed_text = " ".join([
            str(ed.get("prompt") or ""),
            *(
                str(line)
                for iid in (ed.get("items") or [])
                for line in ((items_by_id.get(iid) or {}).get("agent_instructions") or [])
            ),
        ])
        for s in sessions:
            if ed["id"] not in _transitive_depends_on(s["id"], by_id):
                continue
            for gate in gates_by_sid[s["id"]]:
                if gate not in project_gates and gate in ed_text:
                    raise ValueError(
                        f"Session {ed['id']} edits .claude/eval-gates.json for gate {gate!r} "
                        f"used downstream by {s['id']}, but {gate!r} is not in this project's "
                        f".claude/eval-gates.json yet. {route_hint}"
                    )

