"""Closeout pipeline: extract -> parse -> schema -> semantic verify -> persist.

The subagent ends its final message with a <plan-execute-closeout>...JSON...
</plan-execute-closeout> block. This module turns that raw text into a durable,
verified `_closeouts/<sid>.json` write-ahead record BEFORE any PLAN.html edit
(P3). Three failure states are distinguished (P4/H6): missing, json_error,
schema_error/semantic_error — all halt, with distinct diagnostics.

The parser is hardened (P4):
  * takes the LAST closeout block (not the first)
  * rejects fenced fakes — a block inside a ``` code fence is ignored
  * the real block must be the last non-whitespace content
  * the `session` field must match the dispatched session id
"""

import hashlib
import html
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import closeout_normalize as cn
import safe_json as sj
from decision_brief import (  # noqa: F401 - re-exported: callers read these from here
    DECISION_BRIEF_MIN_SCHEMA, MAX_BRIEF_OPTIONS, OWNER_CALL_MIN_SCHEMA, OWNER_CALLS,
    decision_brief_violations, format_decision_brief,
)

OPEN_TAG = "<plan-execute-closeout>"
CLOSE_TAG = "</plan-execute-closeout>"
VALID_RESULTS = {"DONE", "BLOCKED", "PARTIAL"}

# The manifest `plan_schema_version` at which `plan_impact` becomes a REAL field
# (validated here, acted on by run.cmd_apply's REPLAN park). Below it the key is
# ignored entirely — a plan built before this schema never gains a new refusal
# mode retroactively, which is the whole point of gating on a version stamp
# instead of on "the code is newer now".
PLAN_IMPACT_MIN_SCHEMA = 3

# Operator kill switch for the `closeout_schema` that `begin` emits: `off` turns emission off.
CLOSEOUT_SCHEMA_ENV = "PLAN_EXECUTE_CLOSEOUT_SCHEMA"


def _now():
    return datetime.now(UTC).isoformat()


# --------------------------------------------------------------------------
# 1. Extraction (P4)
# --------------------------------------------------------------------------
def _strip_code_fences(text):
    """Remove fenced code blocks so a fake closeout demoed inside ``` is ignored."""
    return re.sub(r"```.*?```", "", text, flags=re.DOTALL)


def extract(raw):
    """Return {'status': 'ok', 'json_text': ...} or a failure dict.

    Failure dicts: {'status': 'missing'} | {'status': 'multiple'} ...
    """
    # A notification can hand the closeout over HTML-escaped (&lt;plan-execute-closeout&gt;).
    # Decode it only when no literal tag exists, so a real block is never touched.
    if OPEN_TAG not in raw and "&lt;plan-execute-closeout&gt;" in raw:
        raw = html.unescape(raw)
    defenced = _strip_code_fences(raw)
    opens = [m.start() for m in re.finditer(re.escape(OPEN_TAG), defenced)]
    closes = [m.start() for m in re.finditer(re.escape(CLOSE_TAG), defenced)]
    if not opens and not closes:
        # An agent told to write its closeout to a file can write the bare JSON with no tags
        # (example-site s187). The whole text being one object with a "session" key is
        # the closeout itself: take it, and let the schema and scope checks judge it.
        bare = defenced.strip()
        if bare.startswith("{"):
            try:
                obj = json.loads(bare)
            except json.JSONDecodeError:
                obj = None
            if isinstance(obj, dict) and "session" in obj:
                return {"status": "ok", "json_text": bare}
        return {"status": "missing"}
    if not opens or not closes:
        return {"status": "missing"}

    # Pair each OPEN with the next CLOSE after it; take the LAST complete block.
    blocks = []
    for o in opens:
        after = [c for c in closes if c > o]
        if after:
            c = after[0]
            inner = defenced[o + len(OPEN_TAG) : c]
            blocks.append((o, c, inner.strip()))
    if not blocks:
        return {"status": "missing"}

    # The real block must be the LAST non-whitespace content of the message.
    last_o, last_c, inner = blocks[-1]
    tail = defenced[last_c + len(CLOSE_TAG) :].strip()
    if tail:
        recovered = cn.try_strip_tail(blocks, inner, tail)
        if recovered is not None:
            return recovered
        return {
            "status": "json_error",
            "raw": inner,
            "error": "closeout block must be the LAST content of the message; "
            f"found trailing text: {tail[:120]!r}",
        }
    return {"status": "ok", "json_text": inner}


# --------------------------------------------------------------------------
# 2. Parse + 3. Schema
# --------------------------------------------------------------------------
_NO_CHECKPOINT = frozenset({"", "null", "none"})


def _no_duplicate_keys_hook(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate JSON key {k!r}")
        out[k] = v
    return out


def _load_closeout_json(json_text):
    try:
        return json.loads(json_text, object_pairs_hook=_no_duplicate_keys_hook), None
    except json.JSONDecodeError as e:
        return None, {"status": "json_error", "raw": json_text, "error": str(e)}
    except ValueError as e:
        return None, {"status": "json_error", "raw": json_text, "error": str(e), "retryable_schema_error": False}


def parse_and_validate_schema(json_text):
    data, err = _load_closeout_json(json_text)
    if err is not None:
        return err
    if not isinstance(data, dict):
        return {
            "status": "schema_error",
            "parsed": data,
            "violations": ["closeout is not an object"],
        }

    violations = []
    if isinstance(data.get("notes"), str) and isinstance(data.get("session"), str):
        # agents often write one line of text; the format allows the session id as a notes key
        data["notes"] = {data["session"]: data["notes"]}
    # A member that writes the TEXT "null" (or "None", or "") asks for nothing: a
    # non-empty string here parks the session for the owner (verify.py reads it after
    # the gates pass). Measured, s01 of a-correctness-goal-for-repo-health:
    # two closeouts carried "null" and the orchestrator dropped it by hand both times.
    hc = data.get("human_checkpoint_reason")
    if isinstance(hc, str) and hc.strip().lower() in _NO_CHECKPOINT:
        data["human_checkpoint_reason"] = None
    warnings = cn.normalize_schema_fields(data)
    required = {
        "session": str,
        "result": str,
        "items_completed": list,
        "items_blocked": list,
        "notes": dict,
    }
    for key, typ in required.items():
        if key not in data:
            violations.append(f"missing required field {key!r}")
        elif not isinstance(data[key], typ):
            violations.append(f"{key!r} must be {typ.__name__}, got {type(data[key]).__name__}")
    if data.get("result") not in VALID_RESULTS:
        violations.append(
            f"result must be one of {sorted(VALID_RESULTS)}, got {data.get('result')!r}"
        )
    for k in ("items_completed", "items_blocked"):
        v = data.get(k, [])
        if isinstance(v, list) and not all(isinstance(x, str) for x in v):
            violations.append(f"{k!r} must be a list of strings")
    if violations:
        return {"status": "schema_error", "parsed": data, "violations": violations}
    return {"status": "ok", "parsed": data, **({"warnings": warnings} if warnings else {})}


# --------------------------------------------------------------------------
# 4. Semantic verification (H2)
# --------------------------------------------------------------------------
def plan_impact_violations(data, session_id, all_session_ids):
    """Schema + reference check for the optional ``plan_impact`` block (RP-05).

    Shape: ``{"invalidates": ["s07", ...], "reason": "<one line>"}``. Every id
    must name a session that EXISTS in the manifest, and must not be the
    reporting session itself (a session cannot invalidate its own finished
    work — that is what `redispatch` is for).

    A bad id is a LOUD closeout error, never a silent drop: this field parks the
    whole plan, and silently ignoring the half of it that did not resolve would
    let the plan carry on past work the session just declared invalid.
    """
    pi = data.get("plan_impact")
    if pi is None:
        return []
    if not isinstance(pi, dict):
        return [f"'plan_impact' must be an object, got {type(pi).__name__}"]
    v = []
    inv = pi.get("invalidates")
    if not isinstance(inv, list) or not inv:
        v.append("'plan_impact.invalidates' must be a non-empty list of session ids")
    elif not all(isinstance(x, str) for x in inv):
        v.append("'plan_impact.invalidates' must be a list of strings")
    else:
        known = set(all_session_ids or ())
        unknown = [x for x in inv if x not in known]
        if unknown:
            v.append(
                f"plan_impact.invalidates names session(s) that are in no manifest: "
                f"{sorted(unknown)} (known: {sorted(known)})"
            )
        if session_id in inv:
            v.append(
                f"plan_impact.invalidates names the reporting session {session_id!r} — a "
                "session cannot invalidate its own finished work; use `redispatch` for that"
            )
    reason = pi.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        v.append("'plan_impact.reason' must be a non-empty string saying WHAT was learned")
    extra = sorted(set(pi) - {"invalidates", "reason"})
    if extra:
        v.append(f"unknown key(s) in plan_impact: {extra} (allowed: invalidates, reason)")
    return v


VERIFY_SKILL_RESULTS = ("pass", "fail", "not_run")


def verify_skill_violations(data):
    """Shape check for the optional ``verify_skill`` object. Absent is fine."""
    if "verify_skill" not in data:
        return []
    vs = data["verify_skill"]
    if not isinstance(vs, dict):
        return [f"'verify_skill' must be an object, got {type(vs).__name__}"]
    v = []
    result = vs.get("result")
    if result not in VERIFY_SKILL_RESULTS:
        v.append(f"'verify_skill.result' must be one of {list(VERIFY_SKILL_RESULTS)}, got {result!r}")
    reason = vs.get("reason")
    if result in ("not_run", "fail") and not (isinstance(reason, str) and reason.strip()):
        v.append("'verify_skill.reason' must be a non-empty string when result is not_run or fail")
    elif reason is not None and not isinstance(reason, str):
        v.append("'verify_skill.reason' must be a string")
    waiver = vs.get("waiver")
    if waiver is not None and not (isinstance(waiver, str) and waiver.strip()):
        v.append("'verify_skill.waiver' must be a non-empty string when present")
    # Owner decision (C1): a failed verify blocks a DONE close. 7 fails closed before it, 6 as DONE.
    elif result == "fail" and data.get("result") == "DONE" and not waiver:
        v.append("verify_skill.result is 'fail' with result=DONE: fix and re-run the verify skill until it "
                 "passes, or report BLOCKED. Only when the SAME failure reproduces on the unchanged base "
                 "commit (or the owner waived it), add 'verify_skill.waiver' naming that base commit and "
                 "the failing check")
    import repo_verify
    return v + repo_verify.coverage_violations(data)


def _plan_impact_schema(all_ids):
    """The `plan_impact` shape `plan_impact_violations` enforces; nullable because `apply` takes null."""
    return {"type": ["object", "null"], "additionalProperties": False, "required": ["invalidates", "reason"],
            "properties": {"invalidates": {"type": "array", "minItems": 1,
                                           "items": {"type": "string", "enum": all_ids}},
                           "reason": {"type": "string", "minLength": 1}}}


def _decision_brief_schema():
    """The `decision_brief` shape; nothing `decision_brief_violations` lets through is refused.
    The BLOCKED rules (brief required, v9 owner_call required, wait needs wait_for) stay in `apply`."""
    return {"type": ["object", "null"], "additionalProperties": False,
            "required": ["attempts", "findings", "options", "recommendation"],
            "properties": {
                "attempts": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                "findings": {"type": "array", "minItems": 1, "items": {
                    "type": "object", "required": ["source", "takeaway"],
                    "properties": {"source": {"type": "string"}, "takeaway": {"type": "string"}}}},
                "options": {"type": "array", "minItems": 1, "items": {"type": ["string", "object"]}},
                "recommendation": {"type": "string"},
                "owner_call": {"type": ["string", "null"], "enum": [*OWNER_CALLS, None]},
                "wait_for": {"description": "the date or event; required when owner_call is wait"}}}


def build_closeout_schema(manifest, sessions):
    """The JSON Schema a Workflow member's final answer must satisfy, shared by the whole batch.

    `sessions` are the batch's claude members (manifest dicts). The schema checks batch membership only
    (session id and item ids are the union over the batch); per-member scope stays with `semantic_verify`.
    It never refuses a closeout `run_pipeline` accepts, except a string `notes` or a wrongly typed
    contract field (a string `evidence`), and the root stays open so other optional fields remain legal. Returns None when the kill switch is `off` or there is
    no claude member. Output is deterministic: sorted enums, fixed key order, no per-member const."""
    if os.environ.get(CLOSEOUT_SCHEMA_ENV, "").strip().lower() == "off" or not sessions:
        return None
    import repo_verify
    version = manifest.get("plan_schema_version") or 0
    items = sorted({i for s in sessions for i in s.get("items", [])})
    item_list = {"type": "array", "items": {"type": "string", "enum": items} if items else {"type": "string"}}
    props = {
        "session": {"type": "string", "enum": sorted(s["id"] for s in sessions)},
        "result": {"type": "string", "enum": sorted(VALID_RESULTS)},
        "items_completed": item_list,
        "items_blocked": item_list,
        "notes": {"type": "object"},
        "verify_skill": {"type": "object", "required": ["result"], "properties": {
            "result": {"type": "string", "enum": sorted(VERIFY_SKILL_RESULTS)},
            "reason": {"type": ["string", "null"]},
            "waiver": {"type": ["string", "null"]}, **repo_verify.COVERAGE_SCHEMA}},
        # Declared because a structured answer follows the declared properties, not the prompt text:
        # an undeclared `evidence` was left out or nested in notes (2 reworks).
        "evidence": {"type": ["array", "null"]},
        "deviations": {"type": ["array", "null"]},
        "dispatch_next": {"type": ["boolean", "null"]},
        "human_checkpoint_reason": {"type": ["string", "null"]},
    }
    if version >= PLAN_IMPACT_MIN_SCHEMA:
        props["plan_impact"] = _plan_impact_schema(sorted(s["id"] for s in manifest["sessions"]))
    if version >= DECISION_BRIEF_MIN_SCHEMA:
        props["decision_brief"] = _decision_brief_schema()
    return {"type": "object", "required": ["session", "result", "items_completed", "items_blocked", "notes"],
            "properties": props}


def closeout_schema_digest(schema):
    """sha256 of the schema's canonical text: the marker of which batches carried one."""
    return hashlib.sha256(json.dumps(schema, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def semantic_verify(data, session_id, session_items, all_session_ids=None,
                    plan_schema_version=None):
    """items_completed/blocked subset of session.items, no overlap, every item
    completed for DONE, session-id match — plus ``plan_impact`` on v3+ plans and
    the BLOCKED ``decision_brief`` on v5+ plans."""
    violations = []
    if data["session"] != session_id:
        violations.append(
            f"closeout session {data['session']!r} != dispatched session {session_id!r}"
        )
    scope = set(session_items)
    warnings, norm_violations = cn.normalize_item_ids(data, session_items)
    violations.extend(norm_violations)
    completed = set(data["items_completed"])
    blocked = set(data["items_blocked"])

    extra_c = completed - scope
    if extra_c:
        violations.append(f"items_completed not in session scope: {sorted(extra_c)}")
    extra_b = blocked - scope
    if extra_b:
        violations.append(f"items_blocked not in session scope: {sorted(extra_b)}")
    overlap = completed & blocked
    if overlap:
        violations.append(f"items both completed and blocked: {sorted(overlap)}")

    if data["result"] == "DONE":
        # A blocked item is unfinished work: land reads session statuses only, so DONE would publish without it.
        if blocked & scope:
            violations.append(f"result=DONE but items are blocked: {sorted(blocked & scope)}; use PARTIAL or BLOCKED")
        if missing := scope - completed - blocked:
            violations.append(
                f"result=DONE but items not all accounted for; uncovered: {sorted(missing)}"
            )

    violations += verify_skill_violations(data)

    if (plan_schema_version or 0) >= PLAN_IMPACT_MIN_SCHEMA:
        violations += plan_impact_violations(data, session_id, all_session_ids)

    if (plan_schema_version or 0) >= DECISION_BRIEF_MIN_SCHEMA:
        violations += decision_brief_violations(
            data, require_owner_call=(plan_schema_version or 0) >= OWNER_CALL_MIN_SCHEMA)

    out = {"status": "semantic_error", "parsed": data, "violations": violations} if violations else {"status": "ok", "parsed": data}
    if warnings:
        out["warnings"] = warnings
    return out


# --------------------------------------------------------------------------
# Full pipeline + persist (P3)
# --------------------------------------------------------------------------
def run_pipeline(raw, session_id, session_items, all_session_ids=None,
                 plan_schema_version=None, *, plan_dir=None, schema_repair_attempts=0, args=None):
    """extract -> parse -> schema -> semantic. Returns a dict whose 'status'
    is 'ok' (with 'parsed') or one of the failure states with diagnostics."""
    step = extract(raw)
    if step["status"] != "ok":
        return cn.mark_retryable_schema(
            step, session_id, plan_dir, schema_repair_attempts, args=args, raw=raw,
        )
    warnings = list(step.get("warnings", ()))
    step = parse_and_validate_schema(step["json_text"])
    if step["status"] != "ok":
        return cn.mark_retryable_schema(
            step, session_id, plan_dir, schema_repair_attempts, args=args, raw=raw,
        )
    warnings.extend(step.get("warnings", ()))
    warnings.extend(cn.normalize_auto_fields(step["parsed"], plan_dir, args=args))
    out = semantic_verify(step["parsed"], session_id, session_items,
                          all_session_ids=all_session_ids, plan_schema_version=plan_schema_version)
    if plan_dir and out["status"] == "ok":
        import repo_verify

        if problem := repo_verify.closeout_error(plan_dir, session_id, out["parsed"]):
            out.update(status="semantic_error", violations=[problem])
    warnings.extend(out.get("warnings", ()))
    if warnings:
        out = {**out, "warnings": warnings}
    if out["status"] != "ok":
        return cn.mark_retryable_schema(
            out, session_id, plan_dir, schema_repair_attempts, args=args, raw=raw,
        )
    return out


def closeout_digest(parsed):
    """Stable sha256 over a closeout's *semantic* payload (session, result,
    completed/blocked item sets, notes) — excluding volatile fields like
    ``_persisted_at``/``replayed`` AND the optional audit fields ``evidence``
    (Vista ③) / ``degraded_from`` (reactive degradation) / ``deviations`` /
    ``plan_impact`` (RP-05) / ``decision_brief`` (RS-04), which ``persist`` carries
    through verbatim but which
    must never affect the digest — every plan already on disk was digested
    without them, so folding one in would read as state-drift. Used to digest-bind
    ``_shipping_state`` to ``_closeouts`` so a re-applied identical closeout does NOT
    look like drift, but a genuinely different one does (Codex CRITICAL — state
    divergence)."""
    payload = {
        "session": parsed.get("session"),
        "result": parsed.get("result"),
        "items_completed": sorted(parsed.get("items_completed", [])),
        "items_blocked": sorted(parsed.get("items_blocked", [])),
        "notes": parsed.get("notes", {}),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def persist(plan_dir, session_id, parsed):
    """Atomic write-ahead record. Written BEFORE PLAN.html mutation."""
    co_dir = Path(plan_dir) / "_closeouts"
    co_dir.mkdir(exist_ok=True)
    record = dict(parsed)
    record["_persisted_at"] = _now()
    record["_closeout_digest"] = closeout_digest(parsed)
    record["replayed"] = False
    record["replayed_at"] = None
    target = sj.resolve_inside(co_dir, f"{session_id}.json")
    fd, tmp = tempfile.mkstemp(dir=str(co_dir), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(record, indent=2, ensure_ascii=False))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    if record.get("result") == "BLOCKED":
        import rework  # local: rework -> outcomes -> this module is a cycle at import time
        rework.settle_blocked_closeout(plan_dir, session_id, record)
    return target


def mark_replayed(plan_dir, session_id):
    target = sj.resolve_inside(Path(plan_dir) / "_closeouts", f"{session_id}.json")
    if not target.exists():
        return
    rec = sj.as_dict(json.loads(target.read_text()))
    if rec is None:
        return
    rec["replayed"] = True
    rec["replayed_at"] = _now()
    target.write_text(json.dumps(rec, indent=2, ensure_ascii=False))


def load_closeout(plan_dir, session_id):
    target = sj.resolve_inside(Path(plan_dir) / "_closeouts", f"{session_id}.json")
    if not target.exists():
        return None
    return sj.as_dict(json.loads(target.read_text()))


def never_finished(plan_dir, session_id):
    """True unless a persisted closeout carried result DONE — the discriminator
    run.py's `_awaits_review_kind` uses. An AWAITS_REVIEW session that never
    finished is a PRE-DISPATCH gate ("may this start?"), so "do not start it" is a
    retirement; one with a DONE closeout is a recorded result. An unreadable
    closeout proves nothing finished. (2026-09-18: three superseded plans each sat
    on one such gate that was neither ack-able nor retireable.)"""
    try:
        co = load_closeout(plan_dir, session_id)
    except (OSError, ValueError):
        co = None
    return not (isinstance(co, dict) and co.get("result") == "DONE")
