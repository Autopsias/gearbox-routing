"""Strict fail-closed Markdown & dispatch parser for `gate:adversarial-review` results (RV-01).

Supports all three real repository formats without silent drops, alias shadowing,
or policy pre-emption:
  (a) structured JSON findings array or object (`adversarial_parser_json`);
  (b) `commands/adversarial-review.md` dual-model and single-model (`#### Findings`) synthesis;
  (c) `skills/adversarial-review/codex/SKILL.md` output (`blocking|material|minor`).
"""

from __future__ import annotations

import re
from typing import Any

from adversarial_parser_json import (  # noqa: F401 — public re-exports
    _JSON_CLEAN_VERDICTS, build_finding_rows, finalize_fids, has_duplicate_rule_numbers,
    has_unfenced_review_or_halt_json, is_blocking_verdict, is_halt_key, is_json_findings_container,
    is_json_halt_or_finding_obj, is_review_or_halt_json, load_json_dict_strict, load_json_strict,
    load_json_value, map_severity, norm_key as _norm_key, normalize_rule_header,
    parse_json_payload, parse_locations, parse_locations_with_raw, parse_tags_strict,
)
from adversarial_scan import (
    CLAUDE_FINDING_RE as _CLAUDE_FINDING_RE,
    CLEAN_EXTRA_HALT_KEYS as _CLEAN_EXTRA_HALT_KEYS,
    CODEX_FINDING_RE as _CODEX_FINDING_RE,
    EMPTY_SECTION_TOKENS as _EMPTY_SECTION_TOKENS,
    HEADING_RE as _HEADING_RE,
    TEMPLATE_PLACEHOLDERS as _TEMPLATE_PLACEHOLDERS,
    extract_rule_from_lines as _extract_rule_from_lines,
    extract_verdict_from_lines as _extract_verdict_from_lines,
    fence_contexts as _fence_contexts,
    has_markdown_halt_hazards as _has_markdown_halt_hazards,
    is_empty_token as _is_empty_token,
    is_finding_like_line as _is_finding_like_line,
    non_fenced_text as _non_fenced_text,
    norm_heading as _norm_heading,
    scan_fences as _scan_fences,
)

_BULLET_FIELD_RE = re.compile(r"^\s*[-*]\s+\*\*([^*:]+?):?\*\*:?\s*(.*)$")
_PLAIN_FIELD_RE = re.compile(
    r"^(Scope|Location|Rule|Rule[\s_-]+condition|Category|Tags|Status|FID|Prior[\s_-]+ID|Reported[\s_-]+severity|"
    r"Codex[\s_-]+evidence|Claude[\s_-]+evidence|Evidence|Detail|Recommendation|Lens|Impact|Fix|Confidence)\s*:\s*(.*)$", re.I)
_CONT_END_RE = re.compile(r"(?:[,;&+\\]|\band)\s*$", re.I)
_CONT_START_RE = re.compile(r"^(?:and|&|\+)\s+", re.I)
_JSONL_LANGS = frozenset({"jsonl", "ndjson", "ldjson"})
_HANDOFF_LANGS = frozenset({"", "text", "txt"})
_SIMPLE_LANG_RE = re.compile(r"^[A-Za-z0-9_+-]{0,24}$")

_CLAUDE_FINDING_SECTIONS = frozenset({"consensus findings", "codex-unique findings", "claude-unique findings", "findings"})
_FOLLOWUP_SECTIONS = frozenset({"follow-up list (non-blocking)", "follow-up list"})
_FIELD_MAP = {
    "scope": "loc", "location": "loc", "rule": "rule", "rule_condition": "rule",
    "category": "category", "tags": "tags", "status": "status", "fid": "fid", "prior_id": "fid",
    "reported_severity": "reported_severity",
}
_SEV_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4, "blocker": 5}


def _is_benign_jsonl(body: str) -> bool:
    lines = [ln.strip() for ln in body.split("\n") if ln.strip()]
    if not lines:
        return False
    for ln in lines:
        ok, val = load_json_strict(ln)
        if not ok or is_review_or_halt_json(val):
            return False
    return True


def _classify_parsed_json(
    parsed: Any, lang: str, in_halt: bool, doc_has_md_findings: bool,
) -> tuple[str, Any]:
    if in_halt:
        return "reject", None
    if not isinstance(parsed, (dict, list)):
        return "skip", None
    if doc_has_md_findings:
        return ("reject", None) if is_review_or_halt_json(parsed) else ("skip", None)
    if lang in ("json", "") and is_json_findings_container(parsed, inside_md_finding=False):
        return "finding", parsed
    return ("reject", None) if is_review_or_halt_json(parsed) else ("skip", None)


def _classify_one_fence(
    lang: str, body: str, in_halt: bool, in_md_finding: bool, doc_has_md_findings: bool,
) -> tuple[str, Any]:
    is_jsonl = lang in _JSONL_LANGS
    is_json_lang = is_jsonl or lang == "json" or lang.startswith("json") or lang.endswith("json")
    if is_json_lang or body.startswith(("[", "{")):
        ok, parsed = load_json_strict(body)
        if ok:
            return _classify_parsed_json(parsed, lang, in_halt, doc_has_md_findings)
        if is_jsonl:
            if not in_halt and doc_has_md_findings and in_md_finding and _is_benign_jsonl(body):
                return "skip", None
            return "reject", None
        if is_json_lang or not in_md_finding:
            return "reject", None
        return ("reject", None) if has_unfenced_review_or_halt_json(body) else ("skip", None)
    return ("reject", None) if has_unfenced_review_or_halt_json(body) else ("skip", None)


def _classify_json_fences(
    lines: list[str], blocks: list[tuple[str, str, int, int]],
    ctx_by_start: dict[int, tuple[bool, bool, str]], doc_has_md_findings: bool,
) -> tuple[list[tuple[Any, int, int, bool]], bool]:
    findings_blocks: list[tuple[Any, int, int, bool]] = []
    for lang, body, s_idx, e_idx in blocks:
        info = lines[s_idx].strip().lstrip("`~") if 0 <= s_idx < len(lines) else ""
        if info and has_unfenced_review_or_halt_json(info):
            return [], True
        in_halt, in_md_finding, _sec = ctx_by_start.get(s_idx, (False, False, ""))
        kind, parsed = _classify_one_fence(lang, body, in_halt, in_md_finding, doc_has_md_findings)
        if kind == "reject":
            return [], True
        if kind == "finding":
            findings_blocks.append((parsed, s_idx, e_idx, in_halt))
    return findings_blocks, len(findings_blocks) > 1


def _split_lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _fences_allowed(
    lines: list[str], blocks: list[tuple[str, str, int, int]],
    ctx_by_start: dict[int, tuple[bool, bool, str]], *, allow_handoff: bool,
) -> bool:
    """Closed-world fence placement: only inside a parsed finding (simple lang) or one Codex `## Claude Handoff` text fence."""
    handoff_count = 0
    for _lang, _body, s_idx, _e_idx in blocks:
        in_halt, in_finding, sec = ctx_by_start.get(s_idx, (False, False, ""))
        if in_halt:
            return False
        info = lines[s_idx].strip().lstrip("`~").strip().lower() if 0 <= s_idx < len(lines) else ""
        if in_finding:
            if not _SIMPLE_LANG_RE.match(info):
                return False
            continue
        if allow_handoff and sec == "claude handoff" and info in _HANDOFF_LANGS:
            handoff_count += 1
            if handoff_count > 1:
                return False
            continue
        return False
    return True


def _clean_doc_ok(annotated: list[tuple[int, str, str]]) -> bool:
    """Ensure a zero-finding report contains no stray finding-like lines, actionable-finding items, or fenced finding fields."""
    if _has_markdown_halt_hazards(
        annotated, allow_finding_headings=False,
        extra_halt_keys=_CLEAN_EXTRA_HALT_KEYS, reject_fenced_finding_fields=True,
    ):
        return False
    fenced_only = [t for t in annotated if t[0] != 0]
    if not fenced_only:
        return True
    return not _has_markdown_halt_hazards(
        fenced_only, allow_finding_headings=False,
        extra_halt_keys=_CLEAN_EXTRA_HALT_KEYS | {"findings"}, reject_fenced_finding_fields=True,
    )


def _try_parse_json_result(text: str) -> tuple[bool, tuple[list[dict[str, Any]], set[str], str, bool] | None]:
    stripped = text.strip()
    if stripped.startswith(("[", "{")):
        return True, (parse_json_payload(p) if (p := load_json_value(stripped)) is not None else None)
    lines = _split_lines(stripped)
    _annotated, blocks, unclosed = _scan_fences(lines)
    if unclosed:
        return True, None
    ctx_by_start, has_md_findings = _fence_contexts(lines, blocks)
    findings_blocks, rejected = _classify_json_fences(lines, blocks, ctx_by_start, has_md_findings)
    if rejected:
        return True, None
    if not findings_blocks:
        return False, None
    parsed, s_idx, e_idx, in_halt = findings_blocks[0]
    if in_halt:
        return True, None
    outside_lines = lines[:s_idx] + lines[e_idx + 1:]
    outside_ann, outside_blocks, out_unclosed = _scan_fences(outside_lines)
    ok_rule, default_rule = _extract_rule_from_lines(outside_ann)
    ok_verdict, default_verdict, _vlines = _extract_verdict_from_lines(outside_ann)
    if (out_unclosed or outside_blocks or not ok_rule or not ok_verdict
            or _has_markdown_halt_hazards(outside_ann, allow_finding_headings=False)
            or has_unfenced_review_or_halt_json(_non_fenced_text(outside_lines, outside_blocks))):
        return True, None
    res = parse_json_payload(parsed, default_rule=default_rule, default_verdict=default_verdict)
    if res is not None and not res[0] and not _clean_doc_ok(outside_ann):
        return True, None
    return True, res


def _parse_parenthetical_reported_severity(meta: str) -> tuple[bool, str | None]:
    grades: list[str] = []
    for seg in re.split(r"[,;]", meta or ""):
        if ":" not in seg:
            continue
        label, val = seg.split(":", 1)
        if label.strip().lower() == "confidence":
            continue
        mapped = map_severity(val.strip(), codex_only=False)
        if mapped is None:
            return False, None
        grades.append(mapped[0])
    return True, (max(grades, key=_SEV_RANK.__getitem__) if grades else None)


def _resolve_md_reported_severity(cur: dict[str, Any]) -> tuple[bool, str | None]:
    ok_meta, meta_rep = _parse_parenthetical_reported_severity(cur.get("meta", ""))
    if not ok_meta:
        return False, None
    if "reported_severity" not in cur:
        return True, meta_rep
    field_pair = map_severity(cur["reported_severity"], codex_only=False)
    if field_pair is None or (meta_rep is not None and field_pair[0] != meta_rep):
        return False, None
    return True, field_pair[0]


def _flush_md(cur: dict[str, Any] | None, findings: list[dict[str, Any]], *, codex_only: bool) -> bool:
    if cur is None:
        return True
    sev_pair = map_severity(cur["sev"], codex_only=codex_only)
    locs = parse_locations_with_raw(cur.get("loc", ""))
    status_raw = str(cur.get("status") or "open").strip().lower()
    tags = parse_tags_strict(cur.get("tags", ""))
    ok_rep, rep_sev = _resolve_md_reported_severity(cur)
    if sev_pair is None or not locs or not cur["title"] or status_raw != "open" or tags is None or not ok_rep:
        return False
    built = build_finding_rows(
        summary=cur["title"], sev_pair=sev_pair, locs=locs, evidence=" | ".join(cur["evidence"]).strip(),
        category=cur.get("category", ""), tags=tags, status="open", fid=cur.get("fid", ""),
        rule=cur.get("rule"), has_rule=("rule" in cur), reported_severity=rep_sev,
    )
    if cur.get("non_blocking") and sev_pair[0] not in ("critical", "blocker") and rep_sev not in ("critical", "blocker"):
        for r in built:
            r["non_blocking"] = True
    findings.extend(built)
    return True


def _append_loc_continuation(cur: dict[str, Any], stripped: str) -> None:
    part = re.sub(r"^[-*•]\s+", "", stripped).strip()
    prev = cur.get("loc", "").rstrip()
    if not prev:
        cur["loc"] = part
    elif _CONT_END_RE.search(prev) or _CONT_START_RE.match(part) or part.startswith((",", ";")):
        cur["loc"] = f"{prev} {part}"
    else:
        cur["loc"] = f"{prev}, {part}"


def _consume_md_continuation(cur: dict[str, Any], line: str, stripped: str, *, allow_plain: bool) -> bool:
    lf = cur.get("last_field", "")
    is_indented = line[:1].isspace() or stripped.startswith(("-", "*", "•"))
    if lf == "loc":
        loc_val = cur.get("loc", "")
        is_loc_cont = (
            (not allow_plain) or (not loc_val) or bool(_CONT_END_RE.search(loc_val)) or is_indented
            or stripped.startswith((",", ";")) or bool(_CONT_START_RE.match(stripped)) or bool(parse_locations(stripped))
        )
        if is_loc_cont:
            _append_loc_continuation(cur, stripped)
            return True
    elif lf == "tags" and (not allow_plain or is_indented or cur.get("tags", "").rstrip().endswith(",")):
        part = re.sub(r"^[-*•]\s+", "", stripped).strip()
        cur["tags"] = f"{cur['tags']}, {part}" if cur.get("tags") else part
        return True
    elif lf in ("rule", "fid", "status", "reported_severity") and (not allow_plain or is_indented):
        return False
    elif lf == "halt":
        return _is_empty_token(stripped)
    cur["last_field"] = "evidence"
    cur["evidence"].append(stripped)
    return True


def _consume_md_field(cur: dict[str, Any], line: str, *, allow_plain: bool, in_fence: bool) -> bool:
    stripped = line.strip()
    if not stripped:
        if cur.get("last_field") not in ("loc", "halt"):
            cur["last_field"] = ""
        return True
    if in_fence:
        if cur.get("last_field") == "halt" and not _is_empty_token(stripped):
            return False
        cur["evidence"].append(stripped)
        return True
    m = (_PLAIN_FIELD_RE.match(stripped) if allow_plain else None) or _BULLET_FIELD_RE.match(stripped)
    if not m:
        return _consume_md_continuation(cur, line, stripped, allow_plain=allow_plain)
    raw_key, val = m.group(1).strip().lower(), m.group(2).strip()
    key = _norm_key(raw_key)
    if is_halt_key(key, allow_prefix=True):
        if not _is_empty_token(val):
            return False
        cur["last_field"] = "halt"
        return True
    if key in _FIELD_MAP:
        canon = _FIELD_MAP[key]
        if canon in cur["seen_fields"]:
            return False
        cur["seen_fields"].add(canon)
        cur[canon], cur["last_field"] = val, canon
    else:
        cur["evidence"].append(f"{raw_key}: {val}" if val else raw_key)
        cur["last_field"] = "evidence"
    return True


def _new_md_cur(sev: str, title: str, meta: str = "", *, non_blocking: bool = False) -> dict[str, Any]:
    return {"sev": sev.strip(), "title": title.strip(), "meta": meta.strip(), "evidence": [], "seen_fields": set(), "last_field": "", "non_blocking": non_blocking}


def _allowed_idle_finding_line(stripped: str) -> bool:
    low = stripped.lower()
    return (not low or low.startswith("<!--") or low in _EMPTY_SECTION_TOKENS or low in _TEMPLATE_PLACEHOLDERS)


def _has_high_or_above(findings: list[dict[str, Any]]) -> bool:
    return any(not r.get("non_blocking") and r.get("severity") in ("high", "critical", "blocker") for r in findings)


def _all_nonblocking(findings: list[dict[str, Any]]) -> bool:
    return all(
        r.get("non_blocking") is True
        or (r.get("severity") in ("low", "medium")
            and r.get("reported_severity") not in ("high", "critical", "blocker"))
        for r in findings
    )


def _consume_verdict_idx(
    st: dict[str, Any], idx: int, stripped: str, findings: list[dict[str, Any]], *, codex_only: bool,
) -> bool | None:
    """Consume only line indices already validated as an allowlisted verdict by `extract_verdict_from_lines`."""
    if idx not in st["verdict_lines"]:
        return None
    if not _flush_md(st["cur"], findings, codex_only=codex_only):
        return False
    st["cur"] = None
    if _HEADING_RE.match(stripped):
        st["sec"] = "verdict"
    return True


def _step_claude_line(
    st: dict[str, Any], idx: int, fence_id: int, line: str, stripped: str, findings: list[dict[str, Any]],
) -> bool:
    active_secs = _CLAUDE_FINDING_SECTIONS | _FOLLOWUP_SECTIONS
    if fence_id:
        return st["cur"] is None or _consume_md_field(st["cur"], line, allow_plain=True, in_fence=True)
    if (v_res := _consume_verdict_idx(st, idx, stripped, findings, codex_only=False)) is not None:
        st["saw"] = st["saw"] or v_res
        return v_res
    if m_h := _HEADING_RE.match(stripped):
        if _CODEX_FINDING_RE.match(stripped) or _is_finding_like_line(stripped) or not _flush_md(st["cur"], findings, codex_only=False):
            return False
        st["cur"], st["sec"] = None, _norm_heading(m_h.group(2))
        st["saw"] = st["saw"] or st["sec"] in _CLAUDE_FINDING_SECTIONS or "adversarial review" in st["sec"]
        return True
    if m_f := _CLAUDE_FINDING_RE.match(stripped):
        if st["sec"] not in active_secs or not _flush_md(st["cur"], findings, codex_only=False):
            return False
        st["saw"] = True
        st["cur"] = _new_md_cur(
            m_f.group("sev"), m_f.group("title"), m_f.group("meta") or "",
            non_blocking=(st["sec"] == "follow-up list (non-blocking)"),
        )
        return True
    if _is_finding_like_line(stripped):
        return False
    if st["cur"] is not None:
        return _consume_md_field(st["cur"], line, allow_plain=True, in_fence=False)
    return st["sec"] not in active_secs or _allowed_idle_finding_line(stripped)


def _parse_claude_synthesis(annotated: list[tuple[int, str, str]]) -> tuple[list[dict[str, Any]], set[str], str, bool] | None:
    ok_rule, rule_text = _extract_rule_from_lines(annotated)
    ok_verdict, verdict_text, vlines = _extract_verdict_from_lines(annotated)
    if not ok_rule or not ok_verdict or _has_markdown_halt_hazards(annotated, allow_finding_headings=True):
        return None
    st: dict[str, Any] = {"sec": "", "saw": False, "cur": None, "verdict_lines": vlines}
    findings: list[dict[str, Any]] = []
    for idx, (fence_id, line, stripped) in enumerate(annotated):
        if not _step_claude_line(st, idx, fence_id, line, stripped, findings):
            return None
    if not _flush_md(st["cur"], findings, codex_only=False) or not st["saw"] or (not findings and verdict_text != "approve"):
        return None
    if (not findings and not _clean_doc_ok(annotated)) or (is_blocking_verdict(verdict_text) and not _has_high_or_above(findings)):
        return None
    final = finalize_fids(findings)
    clean_ok = verdict_text == "approve" and (not final or _all_nonblocking(final))
    return (final, set(), rule_text, clean_ok) if final is not None else None


def _codex_findings_line(cur: dict[str, Any] | None, line: str, stripped: str, *, in_fence: bool) -> tuple[bool, bool]:
    if cur is not None:
        return _consume_md_field(cur, line, allow_plain=False, in_fence=in_fence), False
    if in_fence:
        return False, False
    if stripped.lower() == "no material findings.":
        return True, True
    return _allowed_idle_finding_line(stripped), False


def _step_codex_line(
    st: dict[str, Any], idx: int, fence_id: int, line: str, stripped: str, findings: list[dict[str, Any]],
) -> bool:
    if not fence_id:
        if (v_res := _consume_verdict_idx(st, idx, stripped, findings, codex_only=True)) is not None:
            return v_res
        if m_cf := _CODEX_FINDING_RE.match(stripped):
            if st["sec"] != "findings" or not _flush_md(st["cur"], findings, codex_only=True):
                return False
            st["cur"] = _new_md_cur(m_cf.group("impact"), m_cf.group("title"))
            return True
        if m_h := _HEADING_RE.match(stripped):
            if _is_finding_like_line(stripped) or not _flush_md(st["cur"], findings, codex_only=True):
                return False
            st["cur"], st["sec"] = None, _norm_heading(m_h.group(2))
            st["saw_findings"] = st["saw_findings"] or st["sec"] == "findings"
            return True
        if _CLAUDE_FINDING_RE.match(stripped) or _is_finding_like_line(stripped):
            return False
    if st["sec"] != "findings":
        return True
    ok, is_empty = _codex_findings_line(st["cur"], line, stripped, in_fence=bool(fence_id))
    st["saw_empty"] = st["saw_empty"] or is_empty
    return ok


def _parse_codex_output(annotated: list[tuple[int, str, str]]) -> tuple[list[dict[str, Any]], set[str], str, bool] | None:
    ok_rule, rule_text = _extract_rule_from_lines(annotated)
    ok_verdict, verdict_text, vlines = _extract_verdict_from_lines(annotated)
    if not ok_rule or not ok_verdict or _has_markdown_halt_hazards(annotated, allow_finding_headings=True):
        return None
    st: dict[str, Any] = {"sec": "", "saw_findings": False, "saw_empty": False, "verdict_lines": vlines, "cur": None}
    findings: list[dict[str, Any]] = []
    for idx, (fence_id, line, stripped) in enumerate(annotated):
        if not _step_codex_line(st, idx, fence_id, line, stripped, findings):
            return None
    if (not _flush_md(st["cur"], findings, codex_only=True) or not st["saw_findings"]
            or (findings and st["saw_empty"]) or (not findings and not st["saw_empty"])
            or (not findings and verdict_text and verdict_text not in _JSON_CLEAN_VERDICTS)
            or (not findings and not _clean_doc_ok(annotated))
            or (is_blocking_verdict(verdict_text) and not _has_high_or_above(findings))):
        return None
    final = finalize_fids(findings)
    clean_ok = (not final and st["saw_empty"]) or (verdict_text in _JSON_CLEAN_VERDICTS and bool(final) and _all_nonblocking(final))
    return (final, set(), rule_text, clean_ok) if final is not None else None


def _looks_like_codex(annotated: list[tuple[int, str, str]]) -> bool:
    for fence_id, _line, stripped in annotated:
        if fence_id:
            continue
        if _CODEX_FINDING_RE.match(stripped):
            return True
        if (m_h := _HEADING_RE.match(stripped)) and len(m_h.group(1)) == 2 and _norm_heading(m_h.group(2)) == "findings":
            return True
    return False


def parse_adversarial_result_detailed(text: str) -> tuple[list[dict[str, Any]], set[str], str, bool] | None:
    """Parse adversarial-review output -> (findings, resolved_fids, rule_text, explicit_clean) or None."""
    if not isinstance(text, str) or not text.strip():
        return None
    is_json, json_res = _try_parse_json_result(text)
    if is_json:
        return json_res
    lines = _split_lines(text.strip())
    annotated, blocks, unclosed = _scan_fences(lines)
    if unclosed or has_unfenced_review_or_halt_json(_non_fenced_text(lines, blocks)):
        return None
    ctx_by_start, _has_md = _fence_contexts(lines, blocks)
    is_codex = _looks_like_codex(annotated)
    if blocks and not _fences_allowed(lines, blocks, ctx_by_start, allow_handoff=is_codex):
        return None
    return _parse_codex_output(annotated) if is_codex else _parse_claude_synthesis(annotated)


def parse_adversarial_result(text: str) -> tuple[list[dict[str, Any]], set[str], str] | None:
    """Parse JSON, Claude dual-model/single-model synthesis, or Codex adversarial-review output; fail closed -> None."""
    res = parse_adversarial_result_detailed(text)
    return res[:3] if res is not None else None
