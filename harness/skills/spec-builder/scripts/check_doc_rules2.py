"""Transcript rules (contract 9) and the SPEC.md trace (contract 6.3) for check_doc.py. Split out to keep that file under 500 lines."""
from __future__ import annotations

import re
from pathlib import Path

from check_doc_parse import Log, _fence_step, markers, parse, parse_log, parse_log_text, statements
from check_doc_v2 import (
    OQ_CLOSED_V2,
    OQ_LINE_V2,
    REQ_LINE_V2,
    VALID_PATHS,
    _comment_step,
    _match_send_action,
    _split_ascii_lines,
    page_rounds_in,
    parse_send_actions,
    parse_transcript,
)
from _check_doc_plan_a import check_spec_open_questions

INTERACTIVE_PATHS = ("freeform", "coaching", "fast")
CLICK_LINE = re.compile(r"^answer (q\d+) accept #(\d+): (\S.*)$")


def _unquote_a(raw: str) -> str:
    if len(raw) >= 2 and raw[0] in '"“' and raw[-1] in '"”':
        return raw[1:-1].replace('\\"', '"')
    return raw


def _card_id_for_entry(n: int, kind: str, vals: dict[str, str], entry_to_card: dict[int, str]) -> str:
    if kind == "accept" and "Click" in vals:
        m = CLICK_LINE.match(vals["Click"])
        if m:
            return m.group(1)
    if kind == "correct":
        sup = re.match(r"^L(\d+)$", vals.get("Supersedes", ""))
        if sup:
            return entry_to_card.get(int(sup.group(1)), f"L{n}")
    return f"L{n}"


def rebuild_page_cards(log: Log) -> dict[str, dict[str, str]]:
    """Rebuild answered page cards from docs/spec/log.md entries alone, respecting supersession."""
    cards: dict[str, dict[str, str]] = {}
    entry_to_card: dict[int, str] = {}
    for n, (kind, vals) in sorted(log.entries.items()):
        if kind not in ("accept", "answer", "correct"):
            continue
        cid = _card_id_for_entry(n, kind, vals, entry_to_card)
        entry_to_card[n] = cid
        if n in log.superseded:
            continue
        if kind == "accept":
            m = CLICK_LINE.match(vals.get("Click", ""))
            title = m.group(3) if m else vals["P"]
            answer = vals["P"]
        else:
            title = vals["Q"]
            answer = _unquote_a(vals["A"])
        cards[cid] = {"id": cid, "title": title, "status": "answered", "answer": answer, "log_id": f"L{n}"}
    return cards


def _flush_plain(plain: list[str], pool: list[str]) -> None:
    if any(x.strip() for x in plain):
        pool.append(_norm("\n".join(plain)))
    plain.clear()


def _scan_page_owner_block(text: str, accept_counts: dict[str, int]) -> list[str]:
    """Extract separate quote segments and page accept counts from a page-round owner block."""
    raw_lines = _split_ascii_lines(text)
    last_close = max((idx for idx, r in enumerate(raw_lines) if "-->" in r), default=-1)
    fence, incomment = None, False
    pool: list[str] = []
    plain: list[str] = []
    for idx, raw in enumerate(raw_lines):
        if fence or not incomment:
            nxt_fence = _fence_step(fence, raw)
            if fence or nxt_fence:
                fence = nxt_fence
                plain.append(raw)
                continue
        if incomment:
            incomment = _comment_step(raw, incomment, idx < last_close)
            plain.append(raw)
            continue
        act = _match_send_action(raw.strip(" \t"))
        if act is not None:
            _flush_plain(plain, pool)
            if act["type"] == "answer" and act["kind"] == "accept":
                accept_counts[act["q"]] = accept_counts.get(act["q"], 0) + 1
            elif act["text"]:
                pool.append(_norm(act["text"]))
            continue
        incomment = _comment_step(raw, incomment, idx < last_close)
        plain.append(raw)
    _flush_plain(plain, pool)
    return pool


def _owner_quote_pool(t) -> tuple[list[str], dict[str, int]]:
    """Collect quote-searchable owner text and page accept counts (freeform page-round turns only)."""
    start = t.header.get("path") or ""
    switches = getattr(t, "path_switches", [])
    pool: list[str] = []
    accept_counts: dict[str, int] = {}
    pending_page_round = False
    for idx, b in enumerate(t.blocks):
        if b.role == "skill":
            cur_path = active_path_at(start, switches, idx)
            pending_page_round = cur_path == "freeform" and bool(page_rounds_in(b.text))
            continue
        if pending_page_round:
            pool.extend(_scan_page_owner_block(b.text, accept_counts))
        else:
            pool.append(_norm(b.text))
        pending_page_round = False
    return pool, accept_counts


def _check_click_entry(n: int, vals: dict[str, str], accept_counts: dict[str, int], used: dict[tuple[str, int], int]) -> list[str]:
    if "Click" not in vals:
        return [f"T2-log-quotes: L{n} uses A: \"[click]\" without a Click: line"]
    if vals["A"] != '"[click]"':
        return [f"T2-log-quotes: L{n} has a Click: line but A: is not the fixed token '[click]'"]
    m = CLICK_LINE.match(vals["Click"])
    if not m:
        return [f"T2-log-quotes: L{n} Click: line does not match 'answer q<k> accept #<n>: <title>'"]
    q, num = m.group(1), int(m.group(2))
    if num < 1 or accept_counts.get(q, 0) < num:
        return [f"T2-log-quotes: L{n} Click: answer {q} accept #{num} has no matching page accept click"]
    if (q, num) in used:
        return [f"T2-log-quotes: L{n} Click: answer {q} accept #{num} reuses a click already claimed by L{used[(q, num)]}"]
    used[(q, num)] = n
    return []


# ---------------------------------------------------------------- the transcript of a guided run (contract 9)
# Rules read markers and numbers, never meaning. Each takes (transcript, log, base, doc lines).

def _norm(s):
    return re.sub(r"\s+", " ", s.translate(str.maketrans("“”‘’", "\"\"''"))).strip()


def _has_words(owner, a):
    """a sits in the owner's turn as whole words: never inside a longer word or number (15 is not 5, 5.5 is not 5)."""
    sign = r"(?<![-−])" if a[:1].isdigit() else ""  # 5 is not -5 (a minus sign removed)
    # a match inside a pair of the owner's own quotes (double or single, straight or curly: _norm straightens them; an apostrophe inside a word does not close a single pair) is reported
    # speech (an old answer being rejected), not an answer
    # shortcut: only quote marks are read; reported speech with no quote marks is not seen
    quoted = [m.span() for m in re.finditer(r"\"[^\"]*\"|(?<!\w)'.*?'(?!\w)", owner)]
    return any(not any(s <= m.start() < e for s, e in quoted) for m in
               re.finditer(r"(?<![\w])(?<![\d][.,])" + sign + re.escape(a) + r"(?![\w]|[.,]\d)", owner))


def active_path_at(start_path: str, switches: list[tuple[int, str, int]], block_idx: int) -> str:
    """Return the path active at block_idx after applying any preceding path switches."""
    cur = start_path
    for sw_idx, sw_path, _ in switches:
        if sw_idx <= block_idx:
            cur = sw_path
    return cur


def _check_page_rounds(b, cur_path: str, plain_count: int) -> list[str]:
    rounds = page_rounds_in(b.text)
    if not rounds:
        return []
    if cur_path != "freeform":
        return [f"T1-asks: T{b.n} skill block holds a page round on {cur_path!r}, allowed on freeform only"]
    errs = [f"T1-asks: T{b.n} page round holds {n} cards, must be 1 to 3" for n in rounds if not 1 <= n <= 3]
    if len(rounds) > 1 or plain_count + sum(rounds) > 3:
        errs.append(f"T1-asks: T{b.n} skill block exceeds 3 cards/asks on freeform")
    return errs


def _check_skill_block(b, cur_path: str) -> tuple[list[str], bool]:
    """Validate one skill block under cur_path. Returns (errors, is_fast_batch)."""
    num = [a for a in b.asks if a[0] is not None]
    plain = [a for a in b.asks if a[0] is None]
    errs: list[str] = _check_page_rounds(b, cur_path, len(plain))
    if cur_path == "headless":
        if b.asks:
            errs.append(f"T1-asks: T{b.n} skill block asks on a headless run, which asks nothing")
        return errs, False
    if cur_path == "freeform":
        if num:
            errs.append(f"T1-asks: T{b.n} skill block holds a numbered ask marker outside the fast path")
        if len(plain) > 3:
            errs.append(f"T1-asks: T{b.n} skill block holds {len(plain)} ask markers, at most 3 on freeform")
        return errs, False
    if cur_path == "fast":
        if num:
            bad_seq = (
                plain
                or [a[0] for a in num] != list(range(1, len(num) + 1))
                or {a[1] for a in num} != {len(num)}
                or len(num) > 7
            )
            if bad_seq:
                errs.append(f"T1-asks: T{b.n} batch block markers are not 1 of m to m of m with m at most 7, alone")
            return errs, True
        if len(plain) > 1:
            errs.append(f"T1-asks: T{b.n} skill block holds {len(plain)} ask markers, at most 1")
        return errs, False
    # coaching (or invalid fallback)
    if len(plain) > 1:
        errs.append(f"T1-asks: T{b.n} skill block holds {len(plain)} ask markers, at most 1")
    if num:
        errs.append(f"T1-asks: T{b.n} skill block holds a numbered ask marker outside the fast path")
    return errs, False


def _check_path_switches(start: str | None, switches: list[tuple[int, str, int]]) -> list[str]:
    """Validate mid-run <!-- path: ... --> markers."""
    errs: list[str] = []
    for _, sw_path, line_no in switches:
        if sw_path == "headless":
            errs.append(f"T1-asks: line {line_no}: switching into 'headless' mid-run is disallowed")
        elif sw_path not in INTERACTIVE_PATHS:
            errs.append(f"T1-asks: line {line_no}: unknown path switch {sw_path!r}, want freeform, coaching or fast")
        elif start == "headless":
            errs.append(f"T1-asks: line {line_no}: cannot switch path during a headless run")
    return errs


def _check_owner_send_budget(b, declared: int | None) -> list[str]:
    """Validate that distinct non-reopen cards in an owner Send do not exceed declared round size or 3."""
    round_qs = {a["q"] for a in parse_send_actions(b.text) if a["q"] and a["type"] != "reopen"}
    if not round_qs:
        return []
    if declared is not None and (len(round_qs) > declared or len(round_qs) > 3):
        return [f"T1-asks: T{b.n} owner Send touches {len(round_qs)} cards, exceeding declared page round of {declared} (at most 3)"]
    if declared is None and len(round_qs) > 3:
        return [f"T1-asks: T{b.n} owner Send touches {len(round_qs)} cards, at most 3 per round"]
    return []


def trule_asks_v2(t) -> list[str]:
    """T1-asks (v2): supports freeform, coaching, fast, headless and mid-run path switches."""
    start = t.header.get("path")
    switches = getattr(t, "path_switches", [])
    errs = [] if start in VALID_PATHS else [
        f"T1-asks: transcript header path is {start!r}, want coaching, fast or headless, or freeform"
    ]
    errs += _check_path_switches(start, switches)
    fast_spans: list[int] = []
    in_fast = False
    pending_round: int | None = None
    for idx, b in enumerate(t.blocks):
        if b.role == "owner":
            if pending_round is not None:
                errs += _check_owner_send_budget(b, pending_round)
            pending_round = None
            continue
        cur_path = active_path_at(start or "", switches, idx)
        if cur_path == "fast" and not in_fast:
            fast_spans.append(0)
        in_fast = cur_path == "fast"
        b_errs, is_batch = _check_skill_block(b, cur_path)
        errs += b_errs
        rounds = page_rounds_in(b.text) if cur_path == "freeform" else []
        pending_round = sum(rounds) if rounds else None
        if is_batch and fast_spans:
            fast_spans[-1] += 1
    if start == "fast" and not fast_spans:
        fast_spans.append(0)
    errs += [f"T1-asks: the fast path needs exactly one batch block, found {c}" for c in fast_spans if c != 1]
    return errs


def trule_turns_progress_v2(t) -> list[str]:
    """Check progress lines on skill blocks using each block's active path."""
    start = t.header.get("path") or ""
    switches = getattr(t, "path_switches", [])
    errs: list[str] = []
    for idx, b in enumerate(t.blocks):
        if b.role != "skill":
            continue
        cur_path = active_path_at(start, switches, idx)
        if cur_path == "headless":
            continue
        if b.asks and not b.first.startswith("Progress: "):
            errs.append(f"T4-turns: T{b.n} skill block asks but does not open with a progress line")
        elif cur_path == "freeform" and not b.asks and not b.first.startswith("Progress: "):
            errs.append(f"T4-turns: T{b.n} freeform skill block closes without a progress line")
    return errs


def trule_asks(t, log, base, lines):
    """T1-asks: contract 9 and I5. Supports freeform, coaching, fast, headless and mid-run switches."""
    return trule_asks_v2(t)


def trule_turns(t, log, base, lines):
    """T4-turns: owner then skill for T1, T2, ... with none missing; owner blocks hold no ask; every asking skill
    block (and freeform closing block) opens with a progress line (not on a headless run)."""
    want = [(n, r) for n in range(1, len(t.blocks) // 2 + 2) for r in ("owner", "skill")][:len(t.blocks)]
    got = [(b.n, b.role) for b in t.blocks]
    errs = [] if got == want and len(got) % 2 == 0 and got else [f"T4-turns: turn blocks are {got}, want T1 owner, T1 skill, T2 owner, ... complete and in order"]
    for b in t.blocks:
        if b.role == "owner" and b.asks:
            errs.append(f"T4-turns: T{b.n} owner block holds an ask marker")
    errs += trule_turns_progress_v2(t)
    return errs


def trule_log_quotes(t, log, base, lines):
    """T2-log-quotes: each entry added in this run quotes words found inside one owner turn; the log at the start
    (--log-base, else empty) is a prefix of the log now (I7). An idea By: skill is not the owner's words."""
    if base is None and t.header.get("intent") == "validate" and log.text is not None:
        base = log.text  # a validate run writes nothing: an existing log is its own start (pass --log-base to prove it)
    base = base or ""
    if log.text is None:  # a validate or headless run writes no log; any other run must leave one to check
        quiet = t.header.get("intent") == "validate" or t.header.get("path") == "headless"
        return [] if quiet and not base else ["T2-log-quotes: no log file to check"]
    errs = [f"T2-log-quotes: {e}" for e in log.errs]
    errs += [] if log.text.startswith(base) else ["T2-log-quotes: the log at the start is not a prefix of the log now (I7)"]
    owner, accept_counts = _owner_quote_pool(t)
    used_clicks: dict[tuple[str, int], int] = {}
    base_log = parse_log_text(Log(None), base)
    old = len(base_log.ids)  # the parser skips fenced headings; a raw heading scan would not
    for bn, (bkind, bvals) in sorted(base_log.entries.items()):
        if bkind == "accept" and "Click" in bvals:
            m_clk = CLICK_LINE.match(bvals["Click"])
            if m_clk:
                used_clicks.setdefault((m_clk.group(1), int(m_clk.group(2))), bn)
    for n, (kind, vals) in sorted(log.entries.items()):
        if n <= old or vals.get("By") == "skill":
            continue
        if kind == "accept" and ("Click" in vals or vals["A"] == '"[click]"'):
            errs += _check_click_entry(n, vals, accept_counts, used_clicks)
            continue
        a = _norm(vals["A"][1:-1].replace('\\"', '"'))
        if not a or not any(_has_words(o, a) for o in owner):
            errs.append(f"T2-log-quotes: L{n} quotes words that no owner turn holds: {a!r}")
    return errs


def trule_unknown(t, log, base, lines):
    """T3-unknown: a statement line never cites an entry whose answer is "I don't know" (contract 5.7)."""
    # shortcut: only a one-sentence answer that opens "I don't know" counts; a mixed answer is not read, for it can hold a real fact too
    unknown = {n for n, (_, v) in log.entries.items() if re.match(r"^i don't know\b[^.!?]*[.!?]?$", _norm(v["A"][1:-1]).lower())}
    return [f"T3-unknown: line {ln.n}: statement cites L{x}, where the owner did not know" for ln in statements(lines)
            for x in sorted(markers(ln.text)[0] & unknown)]


def _words(s):
    return " ".join(re.findall(r"\w+", s.lower()))


def trule_repeat(t, log, base, lines):
    """T5-repeat: contract 5.3. After the last resume point no ask repeats a Q: text of the log at the stop (--log-base);
    without a base there is no stop log to compare."""
    if not t.resume_at or not base:
        return []
    # shortcut: a question counts as repeated when its words equal or contain a logged Q: of 8+ characters; a reworded repeat is not read
    seen = {_words(v["Q"]): n for n, (_, v) in parse_log_text(Log(None), base).entries.items() if v.get("Q")}
    # an exact repeat counts at any length; a containing or contained question counts from 8 words
    return [f"T5-repeat: T{b.n} skill block asks {q!r} again, answered in L{n}" for b in t.blocks[t.resume_at[-1]:] if b.role == "skill"
            for q in b.qs for k, n in seen.items()
            if _words(q) == k or (len(k.split()) >= 8 and f" {k} " in f" {_words(q)} ") or (len(_words(q).split()) >= 8 and f" {_words(q)} " in f" {k} ")]


T_RULES = [trule_asks, trule_turns, trule_log_quotes, trule_unknown, trule_repeat]


def check_transcript(path, log, base, lines):
    t = parse_transcript(Path(path).read_text())
    return [e for rule in T_RULES for e in rule(t, parse_log(Path(log) if log else None), base, lines)]


# ---------------------------------------------------------------- the trace of SPEC.md requirements to the log (contract 6.3)

REQ_LINE = REQ_LINE_V2


def trace(spec, log_path):
    """(lines to print, errors): each requirement id of SPEC.md with the log entry it cites. A requirement with no
    existing log entry is an error."""
    _, lines = parse(Path(spec).read_text())
    log = parse_log(Path(log_path))
    out, errs = [], [f"TR-log: {e}" for e in log.errs]
    if log.text is None:
        errs.append(f"TR-log: log file {log_path} not found")
    reqs = [ln for ln in lines if ln.section == "requirements" and ln.kind == "list" and REQ_LINE.match(ln.text)]
    if not reqs:
        errs.append("TR-none: SPEC.md has no requirement line under ## Requirements")
    for ln in reqs:
        m = REQ_LINE.match(ln.text)
        assert m is not None
        rid = m.group(1)
        ids = sorted(markers(ln.text)[0])
        for n in ids:
            if n in log.superseded:
                errs.append(f"TR-superseded: {rid} (line {ln.n}) cites L{n}, superseded by L{log.superseded[n]}; cite the newest")
        found = [n for n in ids if n in log.entries]
        if not found:
            errs.append(f"TR-cite: {rid} (line {ln.n}) cites no existing log entry")
            continue
        out.append(f"{rid} <- " + "; ".join(f"L{n} {log.entries[n][1]['A']}" for n in found))
    errs += check_spec_open_questions(lines, OQ_LINE_V2, OQ_CLOSED_V2)
    return out, errs
