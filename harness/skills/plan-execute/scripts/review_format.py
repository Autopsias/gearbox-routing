"""One bounded correction of a failed review report, without a new code revision."""

import hashlib

import adversarial_ledger as advl
from adversarial_parser_json import has_nonempty_halt_key, load_json_value
from adversarial_scan import is_halt_field_line, scan_fences
from adversarial_vocab import is_empty_token, is_halt_key, norm_key, parse_labeled_line
import auto_policy as ap
import auto_rework as arw
import llm_review_ledger as lrl
import rework
import run_state_io as rsi
import verify_query as vq
from verify_paths import GATE_FAILED, _feedback_path, _save_state


def _decision_key(key):
    return is_halt_key(key, allow_prefix=True) and any(word in key for word in ("owner", "conflict", "disagreement"))


def _json_decision(value):
    if isinstance(value, dict):
        return any((_decision_key(norm_key(k)) and has_nonempty_halt_key({k: v})) or _json_decision(v)
                   for k, v in value.items())
    return isinstance(value, list) and any(_json_decision(v) for v in value)


def _protected_report(raw):
    """A missing field in a reformatted report cannot resolve an explicit owner call or conflict."""
    lines, blocks, _ = scan_fences(raw.splitlines())
    if any(_json_decision(load_json_value(body)) for body in [raw, *(b[1] for b in blocks)]):
        return True
    awaiting_value = False
    for _, _, text in lines:
        if not text:
            continue
        label = parse_labeled_line(text)
        if _decision_key(label.key):
            if is_halt_field_line(text):
                return True
            awaiting_value = not label.inline_val
        elif awaiting_value:
            if not label.heading_level and not is_empty_token(text):
                return True
            awaiting_value = False
    return False


def _block(plan_dir, sid, state, gate, excerpt, *, protected=False):
    kind = "review_decision_required" if protected else "review_format_exhausted"
    why = "with an unresolved owner call or conflict" if protected else "after one format correction"
    reason = f"{gate} wrote no complete ledger attempt {why}. No code revision was charged."
    state.setdefault("review_format_pending", {})[gate] = None
    state["gate_status"][gate] = GATE_FAILED
    state["failures"][gate] = excerpt
    fb = _feedback_path(plan_dir, sid)
    rsi._atomic_write(fb, reason)  # single-writer: per-session verify feedback file
    event = "verify_review_decision_required" if protected else "verify_format_exhausted"
    rsi.log_event(plan_dir, event, session_ids=[sid], gate=gate)
    arw.pause_clock(plan_dir, sid)
    return rework._halted(plan_dir, sid, state, gate, excerpt, fb, {"triggered": False},
                          stop_info={"kind": kind, "reason": reason})


def _unknown_resolved(plan_dir, sid, spec, raw):
    """A `resolved` entry that names no finding id would be ignored, and the finding would stay open."""
    parsed = advl.parse_adversarial_result(raw) if raw.strip() else None
    key = advl.resolve_ledger_key(sid, spec["name"], spec)
    if parsed is None or not key:
        return None
    prior = lrl.load(plan_dir, key)
    if not prior:
        return None
    latest = lrl.latest_by_id(prior)
    unknown = sorted({advl._redact_text(fid)[0] for fid in parsed[1]} - set(latest))
    if not unknown:
        return None
    open_ids = sorted(f for f, r in latest.items() if r.get("status", "open") in ("open", "unverifiable"))
    return {"action": "error", "message": (
        f"{sid} {spec['name']}: result not recorded -- `resolved` names no known finding id: {', '.join(unknown)}. "
        f"Open ids: {', '.join(open_ids) or 'none'}. Name the id, not the title.")}


def check(plan_dir, sid, state, spec, status, raw, excerpt, args):
    gate = spec["name"]
    if not advl.is_adversarial_skill_gate(gate, spec):
        return None
    if refusal := _unknown_resolved(plan_dir, sid, spec, raw):
        return refusal
    pending = state.get("review_format_pending", {})
    if gate in pending:
        if refusal := vq.correction_refusal(plan_dir, sid, gate, state, status):
            return refusal
    elif status != "failed" or not raw.strip() or not ap.get_auto_mode(plan_dir, args):
        return None
    if not arw.classify_gate_safety(gate, raw, 1)["allowed_auto"]:
        if gate in pending:
            pending[gate] = None
        return None
    parsed = advl.parse_adversarial_result_detailed(raw)
    if parsed is None and _protected_report(raw):
        return _block(plan_dir, sid, state, gate, excerpt, protected=True)
    if gate in pending:
        if not parsed or parsed[3] or not any(
                not r.get("non_blocking") and r.get("status", "open") == "open" for r in parsed[0]):
            return _block(plan_dir, sid, state, gate, excerpt)
        del pending[gate]
        return None
    if parsed is not None or state.get("on_fail") != "rework":
        return None
    return _request(plan_dir, sid, state, spec, raw, args)


def _request(plan_dir, sid, state, spec, raw, args):
    gate = spec["name"]
    cfg = arw.build_breaker_config(plan_dir, args, session_id=sid)
    counts = ap.get_auto_action_counts(plan_dir, sid)
    if (state["rework_count"] >= cfg.max_rework or counts["plan_auto_actions"] >= cfg.max_plan_auto_actions
            or counts["session_auto_actions"] >= cfg.max_session_auto_actions):
        return None
    if stop := arw.check_wall_clock_expiry(plan_dir, sid, state, args=args):
        return stop
    revision = vq.correction_revision(plan_dir, sid)
    if not revision:
        return None
    digest = hashlib.sha256(raw.encode()).hexdigest()
    state.setdefault("review_format_revision", {})[gate] = revision
    state.setdefault("review_format_pending", {})[gate] = digest
    _save_state(plan_dir, sid, state)
    rsi.log_event(plan_dir, "verify_format_retry", session_ids=[sid], gate=gate,
                  source_sha256=digest, rework_count=state["rework_count"])
    return vq.next_directive(plan_dir, sid, spec, state)
