"""Advisory warnings and a field check for the plan spec, split out of build_plan.py.

build_plan.py is over its size limit and the ratchet allows no growth, so the
prompt-size warning, the blocking-rule pieces and the log_events check live here.
"""
from collections import Counter
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plan-execute" / "scripts"))
from review_scope import (  # noqa: E402
    _DIFF_ONLY_REVIEW_PREFIXES, _is_code_touch_token, _is_review_gate, _is_tests_or_docs, _session_touch_paths,
)

_MARKDOWN_EMPHASIS_RE = re.compile(r"\*\*|__|`|(?<!\S)\*(?=\S)|(?<=\S)\*(?!\S)")
_READONLY_SESSION_RE = re.compile(
    r"\bthis\s+(?:"
    r"(?:is\s+a\s+)?(?:strictly\s+|purely\s+)?read[- ]only\s+(?:acceptance|review|session)"
    r"|(?:(?:acceptance|review)\s+)?(?:session|review)\s+"
    r"(?:is|(?:must|should)\s+(?:be|stay|remain)|stays|remains)\s+"
    r"(?:strictly\s+|purely\s+)?read[- ]only"
    r")\b",
    re.IGNORECASE,
)
_NO_CODE_EDITS_RE = re.compile(
    r"(?:(?:^|[.!?;:\n—–-]\s*|\bmake\s+)no\s+code\s+(?:edits?|changes?)\b|"
    r"\b(?:do\s+not|don't|must\s+not|never)\s+"
    r"(?:[a-z]+\s+(?:or|and)\s+)?"
    r"(?:edit|modify|change|write|make|touch)\s+"
    r"(?:any\s+of\s+(?:the\s+)?|any\s+|the\s+)?"
    r"(?:(?:source|repo(?:sitory)?|code)\s+)?"
    r"(?:code\s+changes?|source\s+files?|code|source|files)\b)"
    r"([^.!?\n]*)",
    re.IGNORECASE | re.MULTILINE,
)
_SCOPED_EXCEPTION_RE = re.compile(
    r"\b(?:outside|beyond|except|other\s+than|unless|excluding|in\s+scope)\b"
    r"|\bonly\s+(?:in|under|within|for|edit|modify|change|touch|(?!_evidence/)\S+[/\\]\S*|(?!_evidence/)\S+\.\w+)\b"
    r"|\b(?:in|under|within|to|into|from)\s+(?:[~/]|(?!_evidence/)\S+/\S*|(?!_evidence/)\S+\.\w+)",
    re.IGNORECASE,
)
_PAREN_NOUN_QUAL_RE = re.compile(r"^\s*\([^)]*\)\s+[A-Za-z]")
_CLAUSE_SEP_RE = re.compile(r"[,:;—–()]|\s-\s")
_GLOBAL_BAN_HEAD_RE = re.compile(
    r"^\s*(?:"
    r"(?:(?:or|and)\s+(?:(?:any|the)\s+)?(?:(?:source|repo(?:sitory)?|code|test|config(?:uration)?|doc(?:s|umentation)?)\s+)?"
    r"(?:code\s+changes?|source\s+files?|tests?\s+files?|code|source|tests?|files|config(?:uration)?|doc(?:s|umentation)?)\s*)*"
    r"(?:"
    r"(?:in|during|for|on|within|across)\s+(?:this|the)\s+"
    r"(?:repo(?:sitory)?|codebase|worktree|branch|project|(?:acceptance\s+|review\s+)?(?:session|review)|plan)"
    r"|under\s+any\s+circumstances"
    r"|in\s+any\s+way"
    r"|whatsoever"
    r"|at\s+all"
    r"|here"
    r"|directly"
    r")?"
    r"(?:\s*(?:and|or)\s+(?:do\s+not|don't|must\s+not|never|no)\b.*)?"
    r"\s*)$",
    re.IGNORECASE,
)
_REPORT_ONLY_CLAUSE_RE = re.compile(
    r"^(?:instead\s+)?(?:(?:only|just)\s+)?(?:write|save|record|put|log|output|emit|report)\b"
    r".*(?:\b(?:report|findings?|notes?|evidence|summary|verdict|log|results?)\b|_evidence/)",
    re.IGNORECASE,
)
_REDIRECT_OR_EXCEPTION_CLAUSE_RE = re.compile(
    r"^(?:instead\s+)?(?:except|other\s+than|outside|beyond|unless|excluding|only|"
    r"edit|modify|update|change|use|run|regenerate|generate|copy|just|fix|patch|touch|write)\b",
    re.IGNORECASE,
)


# CALIBRATED, not guessed. Measured across 207 sessions in 25 plans
# on disk: p50 = 2,486 chars of `prompt`, p75 = 4,133, p90 = 6,409, p95 = 8,088.
# The threshold is p90, so this fires on roughly one session in ten.
#
# Why it is worth a warning at all: on the adaptive-routing plan, s02 (1,486
# chars) finished in 26 minutes and s03 (7,708) took five and a half hours
# across two attempts. Both declared ONE item, so nothing else in the builder
# could tell them apart — item count is the progress unit and it does not track
# work at all.
#
# Why it WARNS and never refuses: size predicts cost only loosely. s09 on that
# same plan sat at p84 and finished in six minutes, because most of its time was
# spent waiting on trials rather than writing code. This flags a card worth a
# second look; it does not know how long the work takes. A deliberately large
# session is a legitimate choice, so there is no flag to silence it — the plan
# author reads the line and decides.
_SESSION_PROMPT_P90 = 6400


def oversized_session_warning(spec):
    """Warn on any session whose `prompt` exceeds the corpus p90 (see above)."""
    big = [
        (s["id"], len(s.get("prompt") or ""))
        for s in spec.get("sessions", [])
        if len(s.get("prompt") or "") > _SESSION_PROMPT_P90
    ]
    if not big:
        return
    listed = ", ".join(f"{sid} ({n:,} chars)" for sid, n in sorted(big, key=lambda x: -x[1]))
    print(
        f"WARNING: {len(big)} session(s) carry a work brief above the {_SESSION_PROMPT_P90:,}-char "
        f"p90 of every plan measured on this machine: {listed}. A brief this size usually means "
        "several sessions' worth of work on one card — the largest measured case ran 12x longer "
        "than the smallest, and both declared one item, so item count cannot warn you. Consider "
        "splitting at an item boundary. This is advisory: a deliberately large session is fine.",
        file=sys.stderr,
    )


def warn_missing_blocking_rule(spec, resolve_verify):
    """Warn for review gates with no stated stop rule: per session, and for the plan's land."""
    phases = {p["id"]: p for p in spec.get("phases") or []}
    bare, reviewed = [], False
    for s in spec.get("sessions", []):
        vb = resolve_verify(s, phases) or {}
        gates = vb.get("gates") or []
        if any(g.startswith(("llm-review-", "cross-family-review-")) or g == "adversarial-review"
               for g in gates):
            reviewed = True
            if not vb.get("blocking_rule"):
                bare.append(s["id"])
    if reviewed and not spec.get("land_blocking_rule"):
        print(
            "WARNING: the plan has review gates but no land_blocking_rule. At land any HIGH finding "
            "then fails the review. Ask the owner what blocks the merge, or add: "
            '"land_blocking_rule": "1. a fault this plan\'s change introduces breaks the plan\'s '
            'goal or an owner invariant".',
            file=sys.stderr,
        )
    if bare:
        print(
            f"WARNING: session(s) {', '.join(bare)} have an automated review gate but no "
            "verify.blocking_rule. Without it the reviewer decides alone what blocks. Write 2-3 "
            "numbered conditions, each a failure a test could show, plus a 1-line threat-model "
            "scope (e.g. local single-user host vs untrusted external input). See "
            "references/schemas.md -> 'verify.blocking_rule'.",
            file=sys.stderr,
        )


def check_item_swaps(spec):
    """Reject reciprocal title matches only. Session titles may otherwise differ."""
    titles = {item["id"]: item["title"] for item in spec["items"]}
    counts = Counter(titles.values())
    pairs = {}
    for session in spec["sessions"]:
        if len(session["items"]) != 1:
            continue
        item = session["items"][0]
        title, linked = session["title"], titles[item]
        if title == linked or counts[title] != 1 or counts[linked] != 1:
            continue
        if (linked, title) in pairs:
            other, other_item = pairs[linked, title]
            raise ValueError(
                f"Session {other} links to {other_item} and {session['id']} links to {item}. "
                "Their titles match the opposite items. Check the item IDs before building."
            )
        pairs[title, linked] = session["id"], item


def check_log_events(session):
    """Refuse a log_events block of the wrong shape (an unknown key would silently skip the check)."""
    le = session.get("log_events")
    if le is None:
        return
    where = f"Session {session['id']}.log_events"
    if not isinstance(le, dict) or set(le) - {"writes", "reads", "roundtrip_test"}:
        raise ValueError(f"{where} must be an object with only writes, reads, roundtrip_test, got {le!r}")
    for key in ("writes", "reads"):
        names = le.get(key, [])
        if not isinstance(names, list) or not all(isinstance(n, str) and n.strip() for n in names):
            raise ValueError(f"{where}.{key} must be a list of non-empty strings, got {names!r}")
    if not isinstance(le.get("roundtrip_test", ""), str):
        raise ValueError(f"{where}.roundtrip_test must be a string, got {le['roundtrip_test']!r}")


def warn_log_reader_without_roundtrip(spec):
    """Warn on a log reader with no roundtrip_test, and on a read event no session writes."""
    blocks = {s["id"]: s.get("log_events") or {} for s in spec.get("sessions", [])}
    bare, unwritten = [], []
    for sid, le in blocks.items():
        reads = le.get("reads", [])
        shared = [e for e in reads
                  if any(e in other.get("writes", []) for oid, other in blocks.items() if oid != sid)]
        if shared and not le.get("roundtrip_test", "").strip():
            bare.append(f"{sid} ({', '.join(shared)})")
        unwritten += [f"{e} (read by {sid})" for e in reads
                      if not any(e in b.get("writes", []) for b in blocks.values())]
    if bare:
        print(
            f"WARNING: session(s) {', '.join(bare)} read a log event another session writes and "
            "declare no log_events.roundtrip_test. Add a roundtrip_test that writes through the "
            "real writer and reads back through the real reader.",
            file=sys.stderr,
        )
    if unwritten:
        print(
            f"WARNING: log_events read(s) that no session declares it writes: {', '.join(unwritten)}. "
            "Check the event name for a typo, or add it to the writer's log_events.writes.",
            file=sys.stderr,
        )


def warn_stacked_review_tiers(spec, resolve_verify):
    """Warn when a session stacks 2+ review gates from the same family."""
    phases = {p["id"]: p for p in spec.get("phases") or []}
    stacked = []
    for s in spec.get("sessions", []):
        gates = (resolve_verify(s, phases) or {}).get("gates") or []
        for prefix in _DIFF_ONLY_REVIEW_PREFIXES:
            matched = [g for g in gates if isinstance(g, str) and g.startswith(prefix)]
            if len(matched) >= 2:
                stacked.append(f"{s['id']} ({' + '.join(matched)})")
    if stacked:
        print(
            f"WARNING: session(s) {', '.join(stacked)} stack multiple review tiers from the same "
            "family. Each gate runs a full headless review pass — pick a single tier per session "
            "instead.",
            file=sys.stderr,
        )
    warn_zero_edit_diff_review(spec, resolve_verify)
    warn_blanket_security_sensitive(spec)
    warn_review_before_deterministic(spec, resolve_verify)
    from session_size_lint import warn_oversized_session
    warn_oversized_session(spec)


_DETERMINISTIC_GATES = frozenset({"quality-ratchet", "package-lockstep", "validate-vault"})


def _is_deterministic_gate(gate):
    return isinstance(gate, str) and (gate in _DETERMINISTIC_GATES or gate.startswith("pytest-"))


def warn_blanket_security_sensitive(spec):
    """Warn on blanket security_sensitive tagging (>40% of >=5 sessions, or tests/docs-only)."""
    sessions = spec.get("sessions") or []
    items_by_id = {it["id"]: it for it in spec.get("items") or [] if isinstance(it, dict) and "id" in it}
    sec = [s for s in sessions if "security_sensitive" in (s.get("peer_triggers") or [])]
    if len(sessions) >= 5 and len(sec) * 5 > len(sessions) * 2:
        pct = round(100 * len(sec) / len(sessions))
        sids = ", ".join(s["id"] for s in sec)
        print(
            f"WARNING: {len(sec)}/{len(sessions)} sessions ({pct}%) declare peer_triggers "
            f"'security_sensitive' ({sids}). Blanket tagging forces deep_reasoning + "
            "adversarial-review + llm-review-high across non-security sessions; restrict "
            "security_sensitive to sessions touching auth, egress, crypto, or trust boundaries.",
            file=sys.stderr,
        )
    non_sec = [
        s["id"] for s in sec
        if (paths := _session_touch_paths(s, items_by_id)) and all(_is_tests_or_docs(p) for p in paths)
    ]
    if non_sec:
        print(
            f"WARNING: session(s) {', '.join(non_sec)} declare peer_triggers 'security_sensitive' "
            "while touching only tests/ and/or docs/ paths. Blanket tagging forces deep_reasoning + "
            "adversarial-review + llm-review-high across non-security sessions.",
            file=sys.stderr,
        )


def warn_review_before_deterministic(spec, resolve_verify):
    """Warn when a session places an LLM review gate before deterministic gates on pass 1."""
    phases = {p["id"]: p for p in spec.get("phases") or [] if isinstance(p, dict) and "id" in p}
    hits = []
    for s in spec.get("sessions") or []:
        gates = (resolve_verify(s, phases) or {}).get("gates") or []
        first_rev = next((i for i, g in enumerate(gates) if _is_review_gate(g)), None)
        if first_rev is None:
            continue
        after = [g for g in gates[first_rev + 1:] if _is_deterministic_gate(g)]
        if after:
            hits.append(f"{s['id']} ({gates[first_rev]} before {', '.join(after)})")
    if hits:
        print(
            f"WARNING: session(s) {', '.join(hits)} place an LLM review gate before deterministic "
            "gate(s). Pass 1 runs verify.gates in declared order, so running an LLM review before "
            "broken tests or ratchets wastes tokens (rework rounds already run reviews first). "
            "Place deterministic gates (pytest-*, quality-ratchet, package-lockstep, "
            "validate-vault) before LLM review gates.",
            file=sys.stderr,
        )


def warn_zero_edit_diff_review(spec, resolve_verify):
    """Warn when a non-acceptance session with zero code touches declares a diff-only review gate."""
    phases = {p["id"]: p for p in spec.get("phases") or [] if isinstance(p, dict) and "id" in p}
    items_by_id = {it["id"]: it for it in spec.get("items") or [] if isinstance(it, dict) and "id" in it}
    hits = []
    for s in spec.get("sessions") or []:
        if s.get("acceptance_review") is True:
            continue
        if (s.get("dispatch") or {}).get("integrates_group"):
            continue
        gates = (resolve_verify(s, phases) or {}).get("gates") or []
        bad = [g for g in gates if isinstance(g, str) and g.startswith(_DIFF_ONLY_REVIEW_PREFIXES)]
        if bad and not _has_code_touches(s, items_by_id):
            hits.append(f"{s['id']} ({', '.join(bad)})")
    if hits:
        print(
            f"WARNING: zero-edit session(s) {', '.join(hits)} declare diff-only review gate(s) "
            "with no repo code touches. If the session makes zero commits, diff-only review gates "
            "halt on empty_surface (and review_base cannot widen past recorded_base). Drop the "
            "diff-only gate or declare the repo files this session edits.",
            file=sys.stderr,
        )


def check_blocking_rule(block, where):
    """Refuse a verify.blocking_rule that is not a non-empty string."""
    rule = block.get("blocking_rule")
    if rule is not None and (not isinstance(rule, str) or not rule.strip()):
        raise ValueError(f"{where}.blocking_rule must be a non-empty string, got {rule!r}")


def _has_code_touches(session, items_by_id):
    """Return True iff any item owned by session declares a repo-relative non-evidence touch."""
    item_ids = session.get("items") or []
    if not item_ids:
        return False
    for iid in item_ids:
        raw = (items_by_id.get(iid) or {}).get("touches")
        if not raw:
            continue
        if isinstance(raw, (list, tuple)):
            tokens = [t for t in raw if isinstance(t, str)]
        elif isinstance(raw, str):
            tokens = re.split(r"[,;\n]", raw)
        else:
            continue
        if any(_is_code_touch_token(tok) for tok in tokens):
            return True
    return False


def _is_global_ban_tail(tail):
    """Return True iff the sentence remainder after a ban trigger leaves the ban global."""
    if _PAREN_NOUN_QUAL_RE.match(tail):
        return False
    clauses = [c.strip() for c in _CLAUSE_SEP_RE.split(tail)]
    head = clauses[0]
    if _SCOPED_EXCEPTION_RE.search(head) or not _GLOBAL_BAN_HEAD_RE.match(head):
        return False
    for clause in clauses[1:]:
        if not clause or _REPORT_ONLY_CLAUSE_RE.match(clause):
            continue
        if _REDIRECT_OR_EXCEPTION_CLAUSE_RE.match(clause):
            return False
    return True


def _prompt_forbids_code_edits(session):
    """Return True iff the session prompt or agent_instructions forbid repo code edits.

    Boundary: _has_code_touches() is the primary structural signal; this check is a
    bounded canonical-phrase heuristic (not general English NLU) that catches explicit
    read-only / no-code-edit bans while ignoring scoped exceptions and edit redirects.
    """
    ai = session.get("agent_instructions") or []
    ai_text = " ".join(str(x) for x in ai) if isinstance(ai, list) else str(ai)
    raw = f"{session.get('prompt') or ''}\n{ai_text}"
    text = _MARKDOWN_EMPHASIS_RE.sub("", raw.replace("\u2019", "'").replace("\u2018", "'"))
    if _READONLY_SESSION_RE.search(text):
        return True
    return any(_is_global_ban_tail(m.group(1)) for m in _NO_CODE_EDITS_RE.finditer(text))


def _acceptance_gate_message(session, bad_gates):
    """Build an actionable refusal message for diff-only gates on a read-only acceptance session."""
    sid = session["id"]
    own_gates = set((session.get("verify") or {}).get("gates") or [])
    inherited = [g for g in bad_gates if g not in own_gates]
    msg = (
        f"Session {sid} is a read-only acceptance_review session carrying diff-only review "
        f"gate(s) {bad_gates!r}. A read-only acceptance session writes only outer _evidence/ "
        f"(recorded_base == HEAD), so diff-only review gates always halt on empty_surface. "
        f"Fix: drop the diff-only gate and rely on verify.checks, verify.locked, and land's "
        f"whole-branch review (llm-review-high)."
    )
    phase_id = session.get("phase")
    if inherited and phase_id:
        msg += (
            f" Gate(s) {inherited!r} are inherited from phase {phase_id!r}: move {sid} out of "
            f"phase {phase_id!r}, move the diff-only gate onto writer sessions, or set an "
            f"allowed non-empty verify.gates override (e.g. ['code-review-gate'], since "
            f"verify.gates: [] is invalid)."
        )
    if (session.get("dispatch") or {}).get("integrates_group"):
        msg += (
            " This session also sets dispatch.integrates_group: separate integrates_group "
            "(parallel-group-contract.md §3) onto its own integration session rather than "
            "combining it with a read-only acceptance_review."
        )
    return msg


def acceptance_gate_violations(spec, resolve_verify):
    """Return (sid, gate, msg) for incompatible acceptance prompts and review gates."""
    phases = {p["id"]: p for p in spec.get("phases") or [] if isinstance(p, dict) and "id" in p}
    items_by_id = {it["id"]: it for it in spec.get("items") or [] if isinstance(it, dict) and "id" in it}
    violations = []
    for s in spec.get("sessions") or []:
        gates = (resolve_verify(s, phases) or {}).get("gates") or []
        if "acceptance-closeout" in gates:
            from acceptance_closeout_gate import Fail, criteria

            try:
                criteria((s.get("prompt") or "").strip())
            except Fail as exc:
                msg = (f"Session {s['id']} cannot pass acceptance-closeout: {exc}. "
                       "Use an 'Acceptance criteria' heading and a numbered list starting at 1.")
                violations.append((s["id"], "acceptance-closeout", msg))
        if s.get("acceptance_review") is not True:
            continue
        bad_gates = [g for g in gates if isinstance(g, str) and g.startswith(_DIFF_ONLY_REVIEW_PREFIXES)]
        if not bad_gates:
            continue
        if _has_code_touches(s, items_by_id) and not _prompt_forbids_code_edits(s):
            continue
        msg = _acceptance_gate_message(s, bad_gates)
        for g in bad_gates:
            violations.append((s["id"], g, msg))
    return violations


def validate_acceptance_gates(spec, resolve_verify):
    """Refuse acceptance gate violations before writing a plan."""
    violations = acceptance_gate_violations(spec, resolve_verify)
    if violations:
        raise ValueError(violations[0][2])
