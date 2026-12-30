"""Bind a project's verification skill to the executor and the dispatch attempt."""

import re
import sys
from pathlib import Path

import auto_land_test_guard
import closeout_normalize as cn
import gate_files
import plan_scope as ps
import review_context
import safe_json as sj

_BUILDER = Path(__file__).resolve().parents[2] / "plan-builder" / "scripts"
if str(_BUILDER) not in sys.path:
    sys.path.insert(0, str(_BUILDER))

import session_bundle as sb  # noqa: E402


# Match the builder's section, including older wording. Only the generated
# paragraph directly before Implementation notes belongs to the dispatcher.
_SECTION = re.compile(
    r"\n\n## Repo verify skill\n\nThis repo has a verify skill \(`"
    rf"({re.escape(sb.CLAUDE_VERIFY)}|{re.escape(sb.CODEX_VERIFY)})"
    r"`\)\.[^\n]*\n(?=\n+## Implementation notes\n)"
)


_LEGACY_REWORK = re.compile(
    r"^- If a gate \(or the evidence check\) fails, you are re-dispatched with the failure attached "
    r"\(up to (\d+) rework attempts?\), then the session halts\.(?=\n- Do NOT claim )", re.M)


COVERAGES = ("change_exercised", "smoke_only")

# Declared in the Workflow schema, else a structured answer leaves the fields out.
COVERAGE_SCHEMA = {
    "coverage": {"type": ["string", "null"], "enum": [*COVERAGES, "", None]},
    "journey_ids": {"type": ["array", "null"], "items": {"type": "string"}},
    "tested_config": {"type": ["string", "null"]},  # string only: no free-form object in verify_skill
    "blind_spot": {"type": ["string", "null"]},
    "evidence": {},  # legacy evidence is free-form; typed only when coverage is claimed
}


# Format slips that --auto may reprompt once; keep in step with the messages below.
COVERAGE_REPAIRABLE_PREFIXES = (
    *(f"'verify_skill.{key}' must be" for key in COVERAGE_SCHEMA),
    *(f"coverage '{name}' requires" for name in COVERAGES),
)


def without_text_evidence(vs):
    """``verify_skill.evidence`` describes a run; only closeout-level ``evidence`` names paths.

    A nested object or list stays visible to the safety rails.
    """
    ev = vs.get("evidence")
    items = ev if isinstance(ev, list) else [ev]
    if any(isinstance(e, (dict, list)) for e in items):
        return vs
    return {k: v for k, v in vs.items() if k != "evidence"}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _texts(value):
    return isinstance(value, list) and all(map(_text, value))


def _shape_violations(ids, config, blind, evidence):
    """Type rules for the coverage detail fields that were supplied."""
    v = []
    if ids is not None and not _texts(ids):
        v.append("'verify_skill.journey_ids' must be a list of non-empty strings")
    if config is not None and not isinstance(config, str):
        v.append("'verify_skill.tested_config' must be a string")
    if blind is not None and not isinstance(blind, str):
        v.append("'verify_skill.blind_spot' must be a string")
    if evidence is not None and not (_text(evidence) or (evidence and _texts(evidence))):
        v.append("'verify_skill.evidence' must be a non-empty string or list of strings")
    return v


def coverage_violations(data):
    """Type rules for supplied detail fields, then the rules for a claimed ``coverage``."""
    vs = data["verify_skill"]
    coverage = vs.get("coverage")
    ids, config, blind, evidence = (vs.get(k) for k in ("journey_ids", "tested_config", "blind_spot", "evidence"))
    if coverage in (None, ""):
        return _shape_violations(ids, config, blind, None)  # legacy `evidence` stays free-form
    if coverage not in COVERAGES:
        return [f"'verify_skill.coverage' must be one of {list(COVERAGES)}, got {coverage!r}"]
    v = _shape_violations(ids, config, blind, evidence)
    if coverage == "smoke_only":
        if not _text(blind):
            v.append("coverage 'smoke_only' requires a non-empty 'verify_skill.blind_spot'")
        return v
    if vs.get("result") != "pass":
        v.append("coverage 'change_exercised' requires 'verify_skill.result' = 'pass'")
    if not ids:
        v.append("coverage 'change_exercised' requires non-empty 'verify_skill.journey_ids'")
    if not _text(config):
        v.append("coverage 'change_exercised' requires a non-empty 'verify_skill.tested_config'")
    shared = data.get("evidence")
    if not (evidence or (shared and _texts(shared))):
        v.append("coverage 'change_exercised' requires execution evidence in "
                 "'verify_skill.evidence' or the closeout 'evidence'")
    return v


def _root(plan_dir, sid, worktree=None):
    return worktree or ps.plan_cwd(plan_dir, sid) or ps.project_root(plan_dir)


def prepare(plan_dir, sid, worktree, prompt_file, *, codex):
    """Return a runtime-only replacement (if needed) and the matching dispatch record.

    A skill that disappeared since build still requires an explanation. Replace
    only the generated section, never the owner's mentions of a skill elsewhere.
    """
    original = prompt_file.read_text() if prompt_file.is_file() else ""
    before, heading, rest = original.rpartition("\n## Verification gates (run by /plan-execute, NOT by you)\n")
    source = before + heading + _LEGACY_REWORK.sub(lambda m: sb.rework_instruction(int(m[1])), rest, count=1) if heading else original
    root = _root(plan_dir, sid, worktree)
    selected = sb.repo_verify_path(root, codex=codex)
    section = _SECTION.search(source)
    if section:
        selected = selected or section.group(1)
        updated = _SECTION.sub(sb.render_repo_verify(selected), source, count=1)
    elif selected:
        # A skill installed after build, or an older prompt without the section.
        marker = "\n## Implementation notes\n"
        before, sep, after = source.rpartition(marker)
        block = sb.render_repo_verify(selected)
        updated = before + block + sep + after if sep else source + block
    else:
        return (source if source != original else None), None
    receipt = {"path": selected, "base": review_context.head_sha(root)}
    return updated if original != updated else None, receipt


def dispatch_fields(plan_dir, by_id, specs, worktrees):
    """Codex freezes its prompt when building the command. Claude reads it at batch emission."""
    checks = {}
    for sid, spec in specs.items():
        if spec["backend"] != "codex":
            prompt = Path(plan_dir) / by_id[sid].get("prompt_file", f"sessions/{sid}.prompt.md")
            spec["verify_prompt"], spec["verify_skill"] = prepare(
                plan_dir, sid, worktrees.get(sid), prompt, codex=False)
        if spec.get("verify_skill"):
            checks[sid] = spec["verify_skill"]
    return {"verify_skills": checks} if checks else {}


def _non_code_only(plan_dir, sid, receipt):
    """Exempt only known documentation/test changes and plan bookkeeping."""
    base = sj.get_str(receipt, "base", "")
    if not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", base):
        return False
    root = _root(plan_dir, sid)
    # Include both names of a rename, even when code was committed as a doc.
    dirty = gate_files.status_entries(root)
    committed = gate_files.diff_files(root, f"{base}..HEAD")
    if dirty is None or committed is None:
        return False
    paths = {path for _, path in dirty} | set(committed)
    return all(
        path.startswith("_plans/") or Path(path).suffix.lower() in {".md", ".rst"}
        or auto_land_test_guard._is_test_file(path)
        for path in paths
    )


def closeout_error(plan_dir, sid, data):
    """After ordinary shape and waiver checks, enforce the dispatched requirement."""
    from apply_guards import last_dispatch

    if data["result"] != "DONE":
        return None
    record = last_dispatch(plan_dir, sid)
    receipt = sj.get_dict(sj.get_dict(record, "verify_skills"), sid)
    if not receipt:
        return None  # pre-feature attempt, or no project check
    if "verify_skill" in data:
        vs = data["verify_skill"]
        if vs["result"] == "not_run" and vs.get("reason", "").strip() == cn.DEFAULT_NOT_RUN_REASON:
            return "verify_skill.reason must explain why the dispatched project check did not run"
        return None
    if _non_code_only(plan_dir, sid, receipt):
        return None
    return (f"DONE requires verify_skill for {receipt.get('path')}. Report the result "
            "or give the explicit reason the check did not run.")
