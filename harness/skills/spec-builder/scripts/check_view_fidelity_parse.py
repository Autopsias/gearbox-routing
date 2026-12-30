#!/usr/bin/env python3
"""Parsing and normalization helpers for check_view_fidelity.py (contract.md §11)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

from _view_fidelity_rules import (
    LogEntry, extract_frontmatter_template, is_inline_target_position, normalize_target_hyphens,
    normalize_unit, parse_blocking_oq_line, parse_log_entries, parse_non_blocking_oq_line, resolve_doc_template,
)

SPEC_ID_RE = re.compile(
    r"\[L\d+\]|\[S\d+\]|\bE\d+-(?:FR|OQ|UJ)-\d+\b|\b(?:E\d+-)?OQ-?\d+\b"
    r"|\b(?:OKR|INV|UJ|ASK|DA|EM)-\d+\b|\b(?:R|P|D|C)\d+\b|\bE\d+\b"
    r"|\bFR-\d+\b|\bNFR-?\d+\b|\b(?:Layer|Mode)\s+[1-6]\b|§\d+(?:\.\d+)*"
)
ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
SEMVER_RE = re.compile(r"(?<![\w.])v?(\d+\.\d+\.\d+)(?!\.\d|\w)")
COMPONENT_VER_RE = re.compile(
    r"\b(?P<comp>[A-Za-z][A-Za-z0-9._+-]{1,30})(?:\s*(?:>=|<=|==|~=|:|/)\s*|\s+)v?(?P<ver>\d+\.\d+(?:\.\d+)?)(?!\.\d|[A-Za-z%])"
)

UNIT_MAP: dict[str, str] = {}
for _canon, _aliases in (
    ("%", "% percent pct"), ("$", "$ usd dollar dollars"), ("€", "€ eur euro euros"), ("£", "£ gbp pound pounds"),
    ("minutes", "min mins minute minutes"), ("hours", "hr hrs hour hours h"), ("seconds", "sec secs second seconds s"),
    ("days", "day days"), ("weeks", "week weeks"), ("months", "month months"), ("years", "year years"),
    ("docs", "doc docs"), ("seats", "seat seats"), ("fte", "fte ftes"), ("sites", "site sites"),
    ("regions", "region regions"), ("nodes", "node nodes"), ("teams", "team teams"), ("users", "user users"),
    ("errors", "error errors"), ("alerts", "alert alerts"), ("x", "x ×"),
):
    for _a in _aliases.split():
        UNIT_MAP[_a] = _canon
for _u in ("ms", "count", "pp", "bps", "mw", "gw", "kwh", "mwh", "gwh", "kt", "mt", "km", "ha"):
    UNIT_MAP[_u] = _u
SCALE_MAP = {"k": "K", "m": "M", "b": "B", "bn": "B", "t": "T"}

NUM_RE = re.compile(
    r"(?<![\w.])(?:(?P<sign1>[-−+])?(?P<curr>[€$£])(?P<sign3>[-−+])?\s*|(?P<sign2>[-−+])?)"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:(?P<scale>[KkMmBbTt]|bn)(?![A-Za-z]))?"
    r"(?:\s*(?P<unit>%|(?i:percent(?:age)?\s+points?)|(?i:percent|pct)|EUR|USD|GBP|minutes?|mins?|hours?|hrs?|ha|h|seconds?|secs?|ms|"
    r"days?|weeks?|months?|years?|docs?|count|pp|bps|FTEs?|seats?|sites?|regions?|nodes?|"
    r"teams?|users?|errors?|alerts?|MW|GW|kWh|MWh|GWh|kt|Mt|km|×|x|s)(?![A-Za-z]))?"
)
_CMP_PREFIX_RE = re.compile(
    r"(?:[<>≤≥]=?|~|≈|\b(?:under|over|below|above|max|min|at\s+least|at\s+most|"
    r"within|top|up\s+to|fewer\s+than|more\s+than|less\s+than|exceeds?|hits?|reaches?))\s*$", re.I)
PLACEHOLDER_RE = re.compile(r"\b(?:TBD|TODO|FIXME)\b|\[OPEN\]|\[to confirm\]|\[a confirmar\]", re.I)
NEG_RE = re.compile(
    r"\b(?:must not|mustn't|never|cannot|can't|shall not|do not|don't|does not|doesn't|"
    r"will not|won't|not allowed|forbidden|prohibited|excluded|out of scope|no longer|"
    r"without|not building|not included|not part|not supported|won't build)\b", re.I)
SOFT_NEG_RE = re.compile(
    r"\b(?:not|no|never|none|nothing|zero|exclude[ds]?|excluding|skip(?:ped|ping)?|omit(?:ted)?|outside|"
    r"out of scope|non-goal|non-goals|forbidden|prohibited|without)\b|^\s*out\s*:", re.I)
POS_MUST_RE = re.compile(r"\b(?:must|always|shall|required)\b", re.I)
OQ_STATUS_RE = re.compile(r"\b(?:blocking|blocker|blocks|must\s+answer\s+before|gate)\b", re.I)
OQ_CLOSED_RE = re.compile(
    r"(?<!-)\bclosed\b(?!-)|\b(?:resolved|answered|settled|decided|no\s+longer\s+blocking|not\s+blocking|non-?blocking|non\s+blocking)\b", re.I)
STOPWORDS = frozenset(
    "the and for that this with from into are was were will have has had been being their they "
    "them our your not out can all any per via use used using only must never shall should would "
    "could about after before owner decider gate confirmed decision spec layer which what where "
    "when who how why whether".split()
)
_TINY_STOP = frozenset("a an the of to in on at by for with and or as is are was were be been from into per via".split())
_COMP_ALIASES = {"postgres": "postgresql", "postgresql": "postgresql", "python3": "python", "nodejs": "node", "node.js": "node", "k8s": "kubernetes", "ts": "typescript"}
_NON_COMP_WORDS = frozenset(
    "to at by of in on for from with and or is are was were be as than over under about "
    "around near into per via hit hits reach reaches drop drops cut cuts phase step section "
    "layer mode version template_version target level score rate ratio delta margin cost "
    "budget latency throughput precision".split())
VOID_TAGS = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_CUE_TIME = r"\d{2}:\d{2}(?::\d{2})?[.,]\d{3}"
SRT_TIMING_RE = re.compile(
    rf"(?m)^\s*\d+\s*\n\s*{_CUE_TIME}\s*-->\s*{_CUE_TIME}.*$|^\s*WEBVTT(?:\s.*)?$|^\s*{_CUE_TIME}\s*-->\s*{_CUE_TIME}.*$")
LEVEL_PAT = re.compile(
    r"\b(today|passable|good|excellent)\b(?:\s+target)?(?:\s+is)?\s*[:=-]?\s*(?:(?:the|a|an|at)\s+)?"
    r"((?:(?:<=|>=|[<>≤≥])\s*)?[-−+]?[€$£]?\s*\d+(?:\.\d+)?[KkMmBbTt]?"
    r"(?:\s*(?:[-–—]|to)\s*(?:(?:<=|>=|[<>≤≥])\s*)?[-−+]?[€$£]?\s*\d+(?:\.\d+)?[KkMmBbTt]?)?"
    r"(?:[\s-]*(?:%|minutes?|mins?|hours?|hrs?|h|seconds?|secs?|s|ms|days?|weeks?|months?|years?))?)", re.I)
_METRIC_OP_RE = re.compile(r"(<=|>=|[<>≤≥])")
_OP_NORM = {"≤": "<=", "≥": ">="}
_NON_NOUN_AFTER_NUM = frozenset(
    "of in on at to by for with and or is are was were be been being the a an that this "
    "these those as if from into per via out up no not only than then when where while but".split())
_AFTER_NUM_WORD_RE = re.compile(r"^\s+([A-Za-z][A-Za-z0-9_-]{1,})")
_CLAUSE_SPLIT_RE = re.compile(
    r"(?<=[.!?])\s+(?!\()|\s*;\s*|\n+|,\s*(?:but|however|while|whereas|although|though)\s+|\s+\b(?:but|however|while|whereas)\b\s+", re.I)
_BOUNDARY_SECTIONS = frozenset({"boundaries", "scope and non-goals", "scope & non-goals", "scope", "non-goals", "out of scope"})
_OUT_SUBSECTION_RE = re.compile(r"\b(?:out\s+of\s+scope|non-?goals?|never|excluded|not\s+in\s+scope|won't\s+build)\b", re.I)
_IN_SUBSECTION_RE = re.compile(r"\b(?:in\s+scope|now|included|goals?)\b", re.I)
_OUT_PREFIX_RE = re.compile(r"^-\s*(?:(?:out(?:\s+of\s+scope)?|non-?goal|never|excluded|must\s+not)\s*:\s*)", re.I)
_IN_PREFIX_RE = re.compile(r"^-\s*(?:(?:in(?:\s+scope)?|now|included)\s*:\s*)", re.I)

_ONES: dict[str, int] = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_SCALES = {"thousand": "K", "million": "M", "billion": "B"}
_NW = "|".join(sorted(set(_ONES) | set(_TENS) | {"hundred", "thousand", "million", "billion", "point"}, key=len, reverse=True))
_SPELLED_SPAN_RE = re.compile(
    rf"(?P<neg>\b(?:minus|negative)\s+)?\b(?P<words>(?:{_NW})(?:[\s-]+(?:and[\s-]+)?(?:{_NW}))*)"
    r"(?:\s+(?P<unit>percent(?:age)?\s+points?|percent|dollars?|euros?|pounds?|minutes?|hours?|seconds?|days?|weeks?|"
    r"months?|years?|ftes?|seats?|sites?|regions?|teams?|docs?))?\b", re.I)


def _parse_decimal_words(words: list[str]) -> tuple[str, str] | None:
    parts: list[list[str]] = [[]]
    for w in words:
        if w == "point":
            parts.append([])
        else:
            parts[-1].append(w)
    if any(not p for p in parts):
        return None
    scale = ""
    if len(parts[-1]) > 1 and parts[-1][-1] in _SCALES:
        scale = _SCALES[parts[-1].pop()]
    head = _words_to_number(parts[0])
    if not head:
        return None
    segs = [head[0]]
    for p in parts[1:]:
        if all(w in _ONES and _ONES[w] < 10 for w in p):
            segs.append("".join(str(_ONES[w]) for w in p))
        else:
            parsed = _words_to_number(p)
            if not parsed or parsed[1]:
                return None
            segs.append(parsed[0])
    return ".".join(segs), scale or head[1]


def _words_to_number(words: list[str]) -> tuple[str, str] | None:
    if "point" in words:
        return _parse_decimal_words(words)
    total, current, scale = 0, 0, ""
    for w in words:
        if w == "and":
            continue
        if w in _ONES:
            current += _ONES[w]
        elif w in _TENS:
            current += _TENS[w]
        elif w == "hundred":
            current = (current or 1) * 100
        elif w in _SCALES:
            if len(words) > 1 and words[-1] == w:
                scale, total, current = _SCALES[w], total + (current or 1), 0
            else:
                mult = {"K": 1000, "M": 1_000_000, "B": 1_000_000_000}[_SCALES[w]]
                total, current = total + (current or 1) * mult, 0
    return str(total + current), scale


def normalize_spelled_numbers(text: str, *, include_single_words: bool = False) -> str:
    """Normalize spelled-out English numbers (e.g. 'ninety-six percent' -> '96%')."""
    def _repl(match: re.Match[str]) -> str:
        meaningful = [w for w in re.split(r"[\s-]+", match.group("words").lower()) if w and w != "and"]
        unit = (match.group("unit") or "").lower()
        neg = bool(match.group("neg"))
        is_bare_single = not unit and not neg and len(meaningful) == 1 and _ONES.get(meaningful[0], 10) < 10
        if not meaningful or (is_bare_single and not include_single_words):
            return match.group(0)
        parsed = _words_to_number(meaningful)
        if not parsed:
            return match.group(0)
        num_str, scale = parsed
        sign = "-" if neg and num_str != "0" else ""
        u = norm_unit(unit)
        if u in {"$", "€", "£"}:
            return f"{sign}{u}{num_str}{scale}"
        return f"{sign}{num_str}{scale}%" if u == "%" else (f"{sign}{num_str}{scale} {u}".strip() if u else f"{sign}{num_str}{scale}")

    return _SPELLED_SPAN_RE.sub(_repl, text)


def _norm_num(raw: str, sign: str = "") -> str:
    clean = raw.replace(",", "")
    val = (clean.rstrip("0").rstrip(".") if "." in clean else clean) or "0"
    if val != "0" and sign in {"-", "−", "+"}:
        return f"{'-' if sign in {'-', '−'} else '+'}{val}"
    return val


def norm_unit(raw: str) -> str:
    return normalize_unit(raw, UNIT_MAP)


def extract_number_tokens(
    text: str,
    *,
    include_bare_single: bool = False,
    target_units: set[str] | None = None,
) -> set[tuple[str, str, str]]:
    """Extract normalized (value, scale, unit) tuples including signed numbers, ISO dates, and semver."""
    tokens: set[tuple[str, str, str]] = set()
    work = SPEC_ID_RE.sub(" ", text)
    for pat, tag in ((ISO_DATE_RE, "date"), (SEMVER_RE, "ver")):
        for m in pat.finditer(work):
            if target_units is None:
                tokens.add((m.group(1), "", tag))
        work = pat.sub(" ", work)
    for m in NUM_RE.finditer(work):
        sign = m.group("sign1") or m.group("sign2") or m.group("sign3") or ""
        raw_num, curr = m.group("num"), m.group("curr") or ""
        val = _norm_num(raw_num, sign)
        scale = SCALE_MAP.get((m.group("scale") or "").lower(), "")
        unit = norm_unit(m.group("unit") or "")
        unit = curr if (curr and (not unit or unit in {"$", "€", "£"})) else unit
        has_cmp = bool(_CMP_PREFIX_RE.search(work[:m.start()]))
        nxt = _AFTER_NUM_WORD_RE.match(work[m.end():])
        has_noun = bool(nxt and nxt.group(1).lower() not in _NON_NOUN_AFTER_NUM)
        is_bare_single = not (scale or unit or has_cmp or sign or has_noun) and len(val) == 1 and "." not in raw_num
        if is_bare_single and not include_bare_single:
            continue
        if target_units is not None and not is_inline_target_position(work, m.start(), m.end(), unit, target_units):
            continue
        tokens.add((val, scale, unit))
    return tokens


def extract_component_versions(text: str) -> set[tuple[str, str]]:
    """Extract (normalized_component, version) pairs such as ('python', '3.12')."""
    work = re.sub(r"[`()]", " ", ISO_DATE_RE.sub(" ", SPEC_ID_RE.sub(" ", text)))
    pairs: set[tuple[str, str]] = set()
    for m in COMPONENT_VER_RE.finditer(work):
        raw_comp = m.group("comp").lower()
        comp = _COMP_ALIASES.get(raw_comp, raw_comp)
        if comp in _NON_COMP_WORDS or comp in STOPWORDS:
            continue
        pairs.add((comp, m.group("ver")))
    return pairs


def _stem(word: str) -> str:
    w = word.lower()
    for suf in ("ations", "ation", "ments", "ment", "ings", "ing", "ies", "ied", "ed", "es", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[:-len(suf)]
    return w


def significant_stems(text: str) -> set[str]:
    words = re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", SPEC_ID_RE.sub(" ", text).lower())
    return {_stem(w) for w in words if w not in STOPWORDS}


def key_tokens(text: str) -> set[str]:
    """Stemmed tokens >= 2 chars (preserves short titles/tags such as VP, IT, Q1)."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9]+", SPEC_ID_RE.sub(" ", text).lower())
    return {_stem(w) for w in words if w not in _TINY_STOP and w not in STOPWORDS}


def stem_overlap(canonical: set[str], candidate: set[str]) -> float:
    if not canonical:
        return 1.0
    hits = sum(
        1 for c in canonical
        if c in candidate or any(k.startswith(c[:5]) or c.startswith(k[:5]) for k in candidate if len(k) >= 5 and len(c) >= 5)
    )
    return hits / len(canonical)


def extract_metric_ops(text: str) -> tuple[str, ...]:
    """Extract normalized comparison operators (<, <=, >, >=) from a metric cell or expression."""
    return tuple(_OP_NORM.get(m.group(1), m.group(1)) for m in _METRIC_OP_RE.finditer(text))


def split_sentences(text: str) -> list[str]:
    """Split text into local sentence units without splitting decimals or trailing parentheticals."""
    parts = re.split(r"(?<=[.!?])\s+(?![(—])|\s*;\s*|\n+", text)
    return [p.strip() for p in parts if p.strip()]


def split_clauses(text: str) -> list[str]:
    """Split text into local clauses on sentence boundaries and contrast conjunctions."""
    return [p.strip() for p in _CLAUSE_SPLIT_RE.split(text) if p.strip()]


def detect_polarity(text: str) -> str:
    if NEG_RE.search(text) or re.match(r"^\s*[-*]\s*Out\s*:", text, re.I):
        return "NEG"
    return "POS_MUST" if POS_MUST_RE.search(text) else "NEUTRAL"


def has_negation(text: str) -> bool:
    return bool(NEG_RE.search(text) or SOFT_NEG_RE.search(text))


class AskRecord(NamedTuple):
    ask_id: str
    text: str
    owner: str
    by: str
    stems: set[str]
    decision_verb: str
    decision_stems: set[str]
    owner_tokens: set[str]
    by_tokens: set[str]
    numbers: set[tuple[str, str, str]]


class PolarityItem(NamedTuple):
    item_id: str
    text: str
    polarity: str
    stems: set[str]


class ParsedView(NamedTuple):
    text: str
    lines: list[str]
    visible_text: str
    visible_lines: list[str]
    spec_blocks: dict[str, list[str]]
    metric_cells: list[tuple[str, str, str, str]]
    is_caption: bool
    waived_spans: tuple[tuple[str, str], ...] = ()


class MetricBand(NamedTuple):
    tokens: frozenset[tuple[str, str, str]]
    ops: tuple[str, ...]


class CanonicalSpec(NamedTuple):
    numbers: set[tuple[str, str, str]]
    okr_targets: dict[tuple[str, str], MetricBand]
    okr_by_id: dict[str, set[tuple[str, str, str]]]
    okr_names: dict[str, set[str]]
    okr_tbd_cells: set[tuple[str, str]]
    asks: list[AskRecord]
    non_goals: list[PolarityItem]
    blocking_oqs: dict[tuple[str, str], tuple[str, set[str]]]
    invariants: list[PolarityItem]
    component_versions: dict[str, set[str]]
    log_waivers: dict[str, LogEntry]
    oq_doc_stems: dict[tuple[str, str], str]
    non_blocking_oqs: dict[tuple[str, str], tuple[str, set[str]]]


def _parse_okr_band(okr_id: str, level: str, cell_val: str, unit_raw: str, spec: CanonicalSpec) -> None:
    if not cell_val or PLACEHOLDER_RE.search(cell_val) or re.match(r"^(?:—|-|N/A|OQ\d+)$", cell_val, re.I):
        if re.fullmatch(r"TBD", cell_val.strip(), re.I):
            spec.okr_tbd_cells.add((okr_id, level))
        return
    toks = extract_number_tokens(normalize_spelled_numbers(cell_val, include_single_words=True), include_bare_single=True)
    if not toks:
        return
    band_toks: set[tuple[str, str, str]] = set()
    for val, scale, unit in toks:
        tup = (val, scale, unit or unit_raw)
        band_toks.add(tup)
        spec.okr_by_id.setdefault(okr_id, set()).add(tup)
        spec.numbers.add(tup)
        if not scale:
            spec.numbers.add((val, "", ""))
    spec.okr_targets[(okr_id, level)] = MetricBand(frozenset(band_toks), extract_metric_ops(cell_val))


def _parse_okr_tables(text: str, spec: CanonicalSpec) -> None:
    levels = ("today", "passable", "good", "excellent")
    for line in text.splitlines():
        s = line.strip()
        if "|" not in s:
            continue
        inner = s[1:] if s.startswith("|") else s
        if inner.endswith("|") and not inner.endswith(r"\|"):
            inner = inner[:-1]
        cells = [c.strip().replace(r"\|", "|") for c in re.split(r"(?<!\\)\|", inner)]
        if len(cells) < 7 or not re.match(r"^OKR-\d+$", cells[0]):
            continue
        okr_id, metric_name, unit_cell, unit_raw = cells[0], cells[1], cells[2], norm_unit(cells[2])
        if metric_name:
            spec.okr_names.setdefault(okr_id, set()).update({metric_name, normalize_spelled_numbers(metric_name)})
        if re.search(r"\d", unit_cell):
            spec.okr_names.setdefault(okr_id, set()).update({unit_cell, normalize_spelled_numbers(unit_cell)})
        for level, cell_val in zip(levels, cells[3:7]):
            _parse_okr_band(okr_id, level, cell_val, unit_raw, spec)


def _is_boundary_non_goal(section: str, subsection: str, line: str) -> bool:
    if _IN_PREFIX_RE.match(line):
        return False
    if _OUT_PREFIX_RE.match(line):
        return True
    if subsection and (_OUT_SUBSECTION_RE.search(subsection) or _IN_SUBSECTION_RE.search(subsection)):
        return bool(_OUT_SUBSECTION_RE.search(subsection))
    return bool(NEG_RE.search(line)) or section in {"non-goals", "out of scope"}


def _build_ask_record(ask_id: str, body: str, owner: str, by: str) -> AskRecord:
    body_clean, by_clean, owner_clean = (SPEC_ID_RE.sub("", s).strip() for s in (body, by, owner))
    combined = f"{body_clean} {owner_clean} {by_clean}"
    ask_skip = STOPWORDS | {"a", "an", "the", "please", "to"}
    verb = next((_stem(w) for w in re.findall(r"[A-Za-z]{3,}", body_clean.lower()) if w not in ask_skip), "")
    nums = extract_number_tokens(normalize_spelled_numbers(combined), include_bare_single=True)
    return AskRecord(
        ask_id=ask_id, text=body_clean, owner=owner_clean, by=by_clean,
        stems=significant_stems(combined), decision_verb=verb,
        decision_stems=significant_stems(body_clean), owner_tokens=key_tokens(owner_clean),
        by_tokens=key_tokens(by_clean), numbers=nums,
    )


def _parse_layer1_sections(text: str, spec: CanonicalSpec, doc_stem: str = "", source_rel: str = "") -> None:
    section, subsection, ng_idx = "", "", 0
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            section, subsection = line[3:].strip().lower(), ""
            continue
        if line.startswith("### "):
            subsection = line[4:].strip().lower()
            continue
        if not line or line.startswith("<!--") or line in {"[OPEN]", "[SETTLED OUT]"}:
            continue
        m_ask = re.match(r"^-\s+(ASK-\d+):\s*(.+?)\s*—\s*owner:\s*(.+?)\s*—\s*by:\s*(.+)$", line)
        if m_ask:
            rec = _build_ask_record(*m_ask.groups())
            spec.asks.append(rec)
            spec.numbers.update(rec.numbers)
            continue
        oq_hit = parse_blocking_oq_line(line, doc_stem=doc_stem)
        if oq_hit:
            spec.blocking_oqs[(source_rel, oq_hit[0])] = (oq_hit[1], significant_stems(oq_hit[1]))
            spec.oq_doc_stems[(source_rel, oq_hit[0])] = doc_stem
            continue
        if (nb_hit := parse_non_blocking_oq_line(line)):
            spec.non_blocking_oqs[(source_rel, nb_hit[0])] = (nb_hit[1], significant_stems(nb_hit[1]))
            continue
        if section in _BOUNDARY_SECTIONS and line.startswith("- "):
            if _is_boundary_non_goal(section, subsection, line):
                ng_idx += 1
                body = _OUT_PREFIX_RE.sub("", line).lstrip("- ").strip()
                spec.non_goals.append(PolarityItem(f"NG-{ng_idx}", body, "NEG", significant_stems(body)))
            continue
        m_inv = re.match(r"^-\s+(INV-\d+):\s*(.+)$", line)
        if m_inv or (section in {"invariants", "eval gates", "ai evals", "ai eval thresholds"} and line.startswith("- ")):
            item_id = m_inv.group(1) if m_inv else f"GATE-{len(spec.invariants) + 1}"
            body = m_inv.group(2) if m_inv else line[2:].strip()
            pol = detect_polarity(body)
            if pol != "NEUTRAL":
                spec.invariants.append(PolarityItem(item_id, body, pol, significant_stems(body)))


_CANONICAL_DOC_NAMES = (
    "log.md", "intent-note.md", "brief.md", "prd.md", "architecture.md",
    "EXPERIENCE.md", "DESIGN.md", "business-case.md", "ux.md", "brainstorm.md", "decision.md", "vision.md",
)
_CANONICAL_DOC_GLOBS = ("prd-epic-*.md", "prototype-plan-*.md", "experiment-*.md", "agent-spec-*.md", "prfaq-*.md")


def _filter_active_log_entries(content: str) -> str:
    """Drop log.md entries superseded by a later 'Supersedes: L<n>' or '#2' re-acceptance."""
    _, active_text = parse_log_entries(content)
    return active_text


def _canonical_layer1_files(spec_path: Path, docs_dir: Path | None, view_path: Path | None) -> list[Path]:
    spec_res, view_res = spec_path.resolve(), (view_path.resolve() if view_path else None)
    seen, files = {spec_res}, [spec_path]
    if not docs_dir or not docs_dir.is_dir():
        return files
    candidates = [docs_dir / name for name in _CANONICAL_DOC_NAMES]
    for pat in _CANONICAL_DOC_GLOBS:
        candidates.extend(sorted(docs_dir.glob(pat)))
    if (docs_dir / "research").is_dir():
        candidates.extend(sorted((docs_dir / "research").glob("*.md")))
    if (spec_path.parent / "VISION.md").is_file():
        candidates.append(spec_path.parent / "VISION.md")
    for p in candidates:
        if not p.is_file() or (p.is_relative_to(docs_dir) and "views" in p.relative_to(docs_dir).parts):
            continue
        p_res = p.resolve()
        if p_res not in seen and p_res != view_res:
            seen.add(p_res)
            files.append(p)
    return files


def load_canonical_spec(spec_path: Path, docs_dir: Path | None, view_path: Path | None = None) -> CanonicalSpec:
    spec = CanonicalSpec(set(), {}, {}, {}, set(), [], [], {}, [], {}, {}, {}, {})
    for f in _canonical_layer1_files(spec_path, docs_dir, view_path):
        content = f.read_text(encoding="utf-8", errors="replace")
        if f.name == "log.md":
            log_entries, content = parse_log_entries(content)
            spec.log_waivers.update(log_entries)
        spec.numbers.update(extract_number_tokens(normalize_spelled_numbers(normalize_target_hyphens(content))))
        for comp, ver in extract_component_versions(content):
            spec.component_versions.setdefault(comp, set()).add(ver)
        _parse_okr_tables(content, spec)
        _parse_layer1_sections(content, spec, doc_stem=resolve_doc_template(f, extract_frontmatter_template(content)), source_rel=str(f))
    return spec
