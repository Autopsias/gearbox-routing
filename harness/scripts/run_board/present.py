"""What happens now in the open tabs and plans, as plain lines for the coordinator's input.

Reads only; no state beyond the incremental transcript cache TYPED. An agent can type into a tab too,
so no line and no name here calls typed text the owner's words.
"""
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

import coordinate_state as cs  # noqa: E402
import open_items as oi  # noqa: E402
import owner_word as ow  # noqa: E402
from history import sj  # noqa: E402
from questions import NO_REQUEST, plain  # noqa: E402

TYPED = cs.Kept(b'"type":"text"', b'"type": "text"', b'"human"', b'"answers"',
                wanted=re.compile(rb'"type": ?"assistant"|"kind": ?"human"|"answers": ?\{'))
CODE = re.compile(r"\b([A-Z][1-9])\b", re.I)
_OWN_START = re.compile(r"(?:^|[\s,;(])([A-Z][1-9])\s*[:—–-]\s*", re.I)
_OPT_PREFIX = re.compile(r"^\s*(?:(?:[>|+]|#+|[-*](?=\s)|\d+[.)](?=\s+[`*_~(\[\s]*[A-Z][1-9]\b))\s*)*", re.I)
_OPT_CODE = re.compile(r"^[`*_~(\[\s]*(?P<c>[A-Z][1-9]|[1-9])[`*_~)\]\s]*(?=$|\s|[:.)—–|]|-(?!\w))", re.I)
DAY_S, MAX_LINE, MAX_TYPED, MAX_BEFORE = 86400, 1000, 200, 300


def _one_line(text):
    return " ".join(text.split())


def _flat(text):
    return " ".join(text.replace("*", "").replace("`", "").split())


def _cut(text, limit):
    return text if len(text) <= limit else ("…"[:limit] if limit <= 1 else text[:limit - 1].rstrip() + "…")


def _unwrap(text):
    return cs.PASTED.sub("", text).strip()


def _box_question(question):
    if not question or question[0] not in '["':
        return None
    try:
        parsed = json.loads(question)
    except ValueError:
        return None
    if isinstance(parsed, list):
        return " / ".join(str(x.get("question") or "").strip() for x in parsed if isinstance(x, dict) and x.get("question")) or None
    return parsed.strip() or None if isinstance(parsed, str) else None


def _read(tab):
    path = tab.get("path")
    return TYPED.lines(p) if path and (p := Path(path)).is_file() else None


def _asst_times(data):
    return [ow.epoch(r.get("timestamp")) for r in ow.records(data, (b'"text"',))
            if r.get("type") == "assistant" and not r.get("isSidechain") and not str(r.get("entrypoint") or "").startswith("sdk")
            and any((b.get("text") or "").strip() for b in ow.blocks(r, "text"))]


def _rows(data, asst_times=None):
    asst_times = _asst_times(data) if asst_times is None else asst_times
    out = []
    for at, _, _, raw_text, raw_q in ow.answers(data):
        text = _unwrap(raw_text)
        if not text or NO_REQUEST.match(text):
            continue
        box = _box_question(raw_q)
        later = bool(out) and box is None and out[-1][3] == raw_q and not any(out[-1][0] < t <= at for t in asst_times)
        out.append((at, text, box, raw_q, later))
    return out


def _own_after(text):
    chunk = text[:400]
    starts = list(_OWN_START.finditer(chunk))
    found = {}
    for idx, m in enumerate(starts):
        key = m.group(1).upper()
        val_start = m.end()
        val_end = starts[idx + 1].start() if idx + 1 < len(starts) else len(chunk)
        seg = chunk[val_start:val_end]
        if idx + 1 < len(starts):
            seg = re.sub(r"[\s,;]+(?:and\s*)?$", "", seg, flags=re.I)
        words = _one_line(seg).strip()
        if words and not CODE.fullmatch(words):
            found[key] = words
    return found


def _line_option_code(line):
    rest = _OPT_PREFIX.sub("", line)
    if not rest:
        return None
    m = _OPT_CODE.match(rest)
    if m:
        return m.group("c").upper()
    return None


def _chosen(text, question):
    short = text.strip().strip(".")
    keys = [short] if re.fullmatch(r"[1-9]", short) else list(dict.fromkeys(k.upper() for k in CODE.findall(text[:200])))
    if not keys or not question:
        return keys, []
    own, lines = _own_after(text), question.split("\n")
    line_codes = [_line_option_code(line) for line in lines]
    got = []
    for key in keys:
        hits = [i for i, code in enumerate(line_codes) if code == key]
        if not hits:
            continue
        if len(hits) > 1:
            if key in own:
                got.append((key, f"{key}: {own[key]}", "", True))
            continue
        i = hits[0]
        title = next((cand for j in range(i - 1, max(-1, i - 12), -1) if line_codes[j] is None and (cand := _flat(lines[j]).strip("#>|- "))), "")
        got.append((key, f"{key}: {own[key]}" if key in own else _one_line(lines[i]).lstrip("->| "), title, key in own))
    return keys, got


def _format_options(got, max_items, opt_limit, title_limit, own_limit=160):
    parts = [f'"{_cut(opt, own_limit if is_own else opt_limit)}"' + (f' (under "{_cut(title, title_limit)}")' if title and title_limit > 0 else "") for _, opt, title, is_own in got[:max_items]]
    if len(got) > max_items:
        parts.append(f"and {len(got) - max_items} more")
    return " / ".join(parts)


def _after_count(asst_times, at):
    return sum(1 for t in asst_times if t > at)


def _before_that(rows, at, clock):
    for prev_at, prev_text, prev_box, prev_q, prev_later in reversed(rows[:-1]):
        if at - prev_at > DAY_S:
            break
        if prev_later:
            continue
        _, prev_got = _chosen(prev_text, prev_q) if not prev_box else ([], [])
        if not prev_got and not prev_box:
            continue
        prefix = f"Before that, at {clock(prev_at)}, somebody typed: "
        if prev_box:
            for t_lim, b_lim in ((160, 120), (80, 100), (50, 70)):
                if len(part := f'{prefix}"{_cut(_one_line(prev_text), t_lim)}" to the question of a box: "{_cut(_flat(prev_box), b_lim)}"') <= MAX_BEFORE:
                    return part
            return _cut(part, MAX_BEFORE)
        for t_lim, o_lim, ti_lim in ((160, 80, 80), (100, 80, 0), (80, 50, 0), (50, 35, 0)):
            if len(part := f'{prefix}"{_cut(_one_line(prev_text), t_lim)}", which names: {_format_options(prev_got, 2, o_lim, ti_lim, own_limit=o_lim)}') <= MAX_BEFORE:
                return part
        return _cut(part, MAX_BEFORE)
    return ""


def typed(tab):
    """(time, text, question) of the last typed text, None when none, False when the tab has no record."""
    if (data := _read(tab)) is None:
        return False
    if not (rows := _rows(data)):
        return None
    at, text, box, raw_q, later = rows[-1]
    return (at, text, None) if later else (at, text, box if box is not None else raw_q)


def typed_line(tab, clock):
    """One line (<= 1,000 chars) describing the last typed text of `tab`, or "" / "what was typed here is not known"."""
    if (data := _read(tab)) is None:
        return "what was typed here is not known"
    asst_times = _asst_times(data)
    if not (rows := _rows(data, asst_times=asst_times)):
        return ""
    at, text, box, raw_q, later = rows[-1]
    after = _after_count(asst_times, at)
    after_str = "the tab wrote nothing after it" if after == 0 else "the tab wrote 1 message after it" if after == 1 else f"the tab wrote {after} messages after it"
    head = f'Typed in this tab at {clock(at)} (no proof who typed it): "{_cut(_one_line(text), MAX_TYPED)}"'
    _, got = _chosen(text, raw_q) if not later and not box else ([], [])
    before = _before_that(rows, at, clock) if later or (not box and not got) else ""
    if not later and not box and got:
        for opt_lim, title_lim, own_lim in ((110, 100, 160), (110, 0, 160), (80, 0, 120), (50, 0, 80)):
            if len(line := f"{head} | it names: {_format_options(got, 3, opt_lim, title_lim, own_limit=own_lim)} | {after_str}") <= MAX_LINE:
                return line
        return _cut(line, MAX_LINE)
    tail = ("a later word, to no new question" if later else f'the question of the box: "{_cut(_flat(box), 150)}"' if box
            else f'the tab had just written: "{"…" if len(fq := _flat(raw_q)) > 150 else ""}{fq[-150:]}"' if raw_q.strip() else "the first text of this tab")
    return _cut(f"{head} | {tail} | {after_str}" + (f" | {before}" if before else ""), MAX_LINE)


def twins(tabs):
    """The names that two or more open tabs have."""
    return {name for name, n in Counter(t.get("name") for t in tabs if t.get("name")).items() if n >= 2}


def plan_rows(plans, tabs, clock):
    """One row for each plan of facts['plans']: name, state, exact tab, and what it does now (<= 200 chars)."""
    dup, rows = twins(tabs), []
    for p in plans:
        shows, tab_name = p.get("shows") or "waits", p.get("tab")
        state = "works" if shows == "works" else (f"stands still since {clock(p['still_since'])}" if p.get("still_since") else "stands still") if shows == "still" else "waits"
        tab_str = (f'tab "{tab_name}"' + (" (two open tabs have this name; an order reaches neither tab)" if tab_name in dup else "")) if tab_name else "no open tab"
        rows.append(f"{p.get('name') or p.get('plan') or 'unnamed plan'} | {state} | {tab_str} | {_cut(_flat(p.get('now') or ''), 200)}")
    return rows


def after_question(tabs):
    """[(session, question_time, typed_time)] for each tab with an open cs.question and a younger typed text."""
    out = []
    for tab in tabs:
        if not (path := tab.get("path")) or not (p := Path(path)).is_file():
            continue
        if (asked := cs.question(cs.ASKS.lines(p))) and isinstance((got := typed(tab)), tuple) and got[0] > asked[0]:
            out.append((tab.get("session") or "", asked[0], got[0]))
    return out


_ORDER_REF = re.compile(r"\border ([0-9a-f]{12})\b")
_NOTE_NAME = re.compile(r"^- \[[^\]]+\] (\S+) ")


def short_typed(text, limit=700):
    """Trim a typed line to `limit` chars, dropping the 'Before that' part first."""
    base = text.split(" | Before that, ", 1)[0]
    return base if len(base) <= limit else base[:limit]


def track_order_tabs(order_tabs, sent_dirs, found):
    """Link sent directions to the owner orders they explicitly carry by order id."""
    del found
    for d in sent_dirs:
        if d.get("sent") and d.get("tab"):
            for oid in set(_ORDER_REF.findall(d.get("message") or "")):
                order_tabs.setdefault(oid, {})[d["tab"]] = d.get("session") or ""


def load_ledger(path):
    """Fold all `items` records, sent order directions, and seen due-keys from `path` once."""
    items_recs, order_tabs, seen_due, pending = [], {}, set(), []
    for rec in oi._iter_records(path):
        kind = rec.get("type")
        if kind == "items":
            items_recs.append(rec)
        elif kind == "direction" and rec.get("sent"):
            pending.append(rec)
        elif kind == "run":
            track_order_tabs(order_tabs, pending, rec.get("events"))
            pending = []
            if rec.get("ok"):
                seen_due.update(k for k in (rec.get("events") or ()) if k.startswith("due-"))
    track_order_tabs(order_tabs, pending, ())
    return items_recs, oi.fold(items_recs)[0], order_tabs, seen_due


def _tab_asst_msgs(tab, since):
    data = _read(tab)
    if not data:
        return []
    msgs = [(ow.epoch(r.get("timestamp")), "\n".join(b.get("text") or "" for b in ow.blocks(r, "text")).strip())
            for r in ow.records(data, (b'"text"',))
            if r.get("type") == "assistant" and not r.get("isSidechain") and not str(r.get("entrypoint") or "").startswith("sdk")]
    msgs = [(at, t) for at, t in msgs if t and at > since]
    said_at = tab.get("said_at") or 0.0
    if said_at:
        msgs = [(at, t) for at, t in msgs if at <= said_at]
    return msgs[:-1] if msgs and (said_at and msgs[-1][0] == said_at or msgs[-1][1] == tab.get("said")) else msgs


def older_messages(tabs, watched, since, clock, clean_fn, cut_fn, limit=1500):
    """[(session, ts, shown_text, row)] of messages since `since` (newest first, <= `limit`/tab) for watched tabs."""
    out = []
    for tab in tabs:
        if tab.get("name") not in watched:
            continue
        left, name = limit, json.dumps(oi.no_proof(tab["name"])[:120], ensure_ascii=False)
        for at, raw in reversed(_tab_asst_msgs(tab, since)):
            text = clean_fn(oi.no_proof(raw))
            if not text:
                continue
            if len(text) > left:
                if left < 80:
                    break
                text = cut_fn(text, left)
            left -= len(text)
            out.append((tab.get("session") or "", at, text, "- %s at %s: %s" % (name, clock(at), text)))
            if left < 80:
                break
    return out


def finished_plans(waits, today):
    """Return finished plan names (slug or manifest title) matching `waits`."""
    active = {t.get("name") for t in today.open} | {p.get(k) for p in today.facts.get("plans") or () for k in ("name", "plan")}
    if not (want := set(waits) - active):
        return set()
    roots = set(getattr(today, "roots", ())) | {t["cwd"].split("/.plan-worktrees/")[0] for t in today.open if t.get("cwd")}
    done = set()
    for log in (p for r in roots for p in Path(r).glob("_plans/*/run.ndjson")):
        mpath = log.parent / "manifest.json"
        title = plain((sj.load_dict(mpath.read_text(encoding="utf-8", errors="replace")) or {}).get("title") or "") if mpath.is_file() else ""
        if not (hits := {log.parent.name, title} & want):
            continue
        ends = [r for _, r in cs.events(log) if r.get("event") in {"plan_land_complete", *cs.FINISHED}]
        if ends and (ends[-1]["event"] != "plan_land_complete" or ends[-1].get("outcome") == "landed"):
            done.update(hits)
    return done


def _data(title, rows, mark):
    return "%s\n[[DATA %s\n%s\nEND %s]]" % (title, mark, "\n".join(rows) or "none", mark)


def _trim_list(rows, over, key=len, with_more=False):
    freed, dropped = 0, 0
    while rows and freed < over:
        freed += key(rows.pop()) + 1
        dropped += 1
    if dropped and rows and with_more and len(note := "- (%d more, not shown)" % dropped) + 1 < freed:
        rows.append(note)


def _tab_row(entry, clock):
    t, said, tline = entry["tab"], entry["said"], entry["typed"]
    head = "- the tab %s, %s since %s." % (json.dumps(oi.no_proof(t["name"])[:120], ensure_ascii=False), "stopped" if t["status"] == "idle" else "at work", clock(t["changed"]))
    body = head + (" Its last message:\n" + said if said else "")
    return (body + "\n" + tline if tline else body) + "\n"


def _apply_tab_cap(tab_states, cap, short_tab, cut_fn, short_t=False):
    for e in tab_states:
        e["said"] = cut_fn(e["raw_said"], cap if e["named"] else min(cap, short_tab)) if e["raw_said"] else ""
        e["typed"] = short_typed(e["raw_typed"], 700) if short_t and e["raw_typed"] else e["raw_typed"]


def _fit_tabs_bin(tab_states, max_tab, short_tab, cut_fn, size_fn, max_input):
    lo, hi = 100, max_tab
    _apply_tab_cap(tab_states, lo, short_tab, cut_fn, short_t=False)
    if size_fn() > max_input:
        _apply_tab_cap(tab_states, 100, short_tab, cut_fn, short_t=True)
        return
    while lo < hi:
        mid = (lo + hi + 1) // 2
        _apply_tab_cap(tab_states, mid, short_tab, cut_fn, short_t=False)
        lo, hi = (mid, hi) if size_fn() <= max_input else (lo, mid - 1)
    _apply_tab_cap(tab_states, lo, short_tab, cut_fn, short_t=False)


def _shed_tabs(tab_states, size_fn, max_input):
    """60-tab fallback: stopped tabs (oldest first), then working tabs (oldest message first), lose message then typed line."""
    stopped = sorted((e for e in tab_states if e["tab"]["status"] == "idle"), key=lambda e: e["tab"].get("changed", 0.0))
    working = sorted((e for e in tab_states if e["tab"]["status"] != "idle"), key=lambda e: e["tab"].get("said_at") or e["tab"].get("changed", 0.0))
    for group in (stopped, working):
        for field in ("said", "typed"):
            for e in group:
                if size_fn() <= max_input:
                    return
                e[field] = ""


def _render_parts(st, mark, clock):
    parts = [("clock", "It is %s now." % clock(st["now"])),
             ("orders", "ORDERS OF THE OWNER in the last 24 hours, the new ones first\n" + ("\n".join(r[1] for r in st["new_orders"] + st["old_orders"]) or "none")),
             ("events", _data("WHAT HAPPENED, the reason for this run", st["events_rows"], mark)),
             ("answers", _data("ANSWERS OF THE OWNER in the last 24 hours", [r[1] for r in st["undeliv_ans"] + st["deliv_ans"]], mark)),
             ("questions", _data("OPEN QUESTIONS TO THE OWNER, on the page now", st["asked"], mark)),
             ("directions", _data("THE LAST DIRECTIONS, newest first", st["told"], mark)),
             ("items", _data(st["items_title"], st["items_rows"], mark)),
             ("plans", _data("RUNNING PLANS", st["plan_rows"], mark))]
    parts += [("twins", _data("TABS WITH THE SAME NAME (no order reaches them)", st["twins_rows"], mark))] if st["twins_rows"] else []
    parts += [("notes", _data("NOTES THAT CAN FIT", st["notes"], mark))] if st["notes_on"] else []
    parts.append(("tasks", _data("TASKS FOR THE OWNER", st["steps"], mark)))
    parts += [("older_messages", _data("OLDER MESSAGES OF TABS IN YOUR OPEN ITEMS", [o[3] for o in st["older"]], mark))] if st["older"] else []
    parts.append(("tabs", _data("THE OPEN TABS", [_tab_row(e, clock) for e in st["tab_states"]], mark)))
    return parts


def _collect_out(out, st, parts):
    msgs = {}
    for e in st["tab_states"]:
        if e["said"]:
            msgs.setdefault(e["tab"].get("session") or "", []).append((e["tab"].get("said_at") or e["tab"].get("changed") or 0.0, e["said"]))
    for sess, ts, text, _ in st["older"]:
        msgs.setdefault(sess, []).append((ts, text))
    out.update(messages=msgs, owner_lines=[(r[0], r[2]["text"]) for r in st["new_orders"] + st["old_orders"]] + [(r[0], r[2]) for r in st["undeliv_ans"] + st["deliv_ans"] if r[2]],
               orders=[r[2] for r in st["new_orders"] + st["old_orders"]],
               typed_times={e["tab"].get("session") or "": e["typed_ts"] for e in st["tab_states"] if e["typed"] and e["typed_ts"] is not None},
               after_question=[[s, q_at, t_at] for s, q_at, t_at in st["after_q"]],
               notes=[m.group(1) for row in st["notes"] if (m := _NOTE_NAME.match(row))], part_sizes={n: len(t) for n, t in parts})


def _fit_items(items, room, key):
    kept = []
    for item in items:
        if (room := room - key(item) - 1) < 0:
            break
        kept.append(item)
    return kept


def _clock(at):
    return time.strftime("%d %b %H:%M", time.localtime(at))


def prepare_spec(co, desk, found, listed, now, facts, tabs, orders_all, ans_all, carry, start, note, notes_mod, returns_mod):
    """Prepare the prompt data spec for `build_prompt` (keeps coordinator.py compact)."""
    clock = _clock
    proof = '\n  proof line: python3 ~/.claude/scripts/owner_word.py "%s %s"'
    new_ord = [(r["ts"], "- %s: %s" % (clock(r["ts"]), r["text"]) + proof % ("order", r["id"]), r) for r in orders_all if "order-" + r["id"] in found]
    old_raw = [(r["ts"], "- %s: %s" % (clock(r["ts"]), r["text"]) + proof % ("order", r["id"]), r) for r in orders_all if "order-" + r["id"] not in found]
    old_ord = _fit_items(old_raw, max(0, 10000 - sum(len(x[1]) + 1 for x in new_ord)), lambda x: len(x[1]))
    happened = "\n".join("- " + text[:500] for text in found.values())
    ans_rows = [(p["ts"], '- %s, to the question "%s" of %s: %s %s The owner\'s note: %s. %s' % (
        clock(p["ts"]), oi.no_proof(co.line(p.get("title"), 200)), oi.no_proof(co.line(p.get("tab") or p.get("source"), 120)),
        p.get("key"), oi.no_proof(co.line(p.get("option"), 300)), co.line(p.get("note"), 600) or "none",
        "The tab has it." if p["id"] not in carry else ("NO TAB HAS IT. Give it to the tab that needs it now." if start and p["ts"] > start["ts"] else
            "OLDER THAN YOUR START: the page does not know if it is done. Never order its work. At most, ask the tab for the state.") + proof % ("pick", p["id"])),
        p["id"] in carry, co.line(p.get("note"), 600)) for p in ans_all]
    undeliv = [(ts, tx, owner_note) for ts, tx, u, owner_note in ans_rows if u]
    deliv = _fit_items([(ts, tx, owner_note) for ts, tx, u, owner_note in ans_rows if not u], max(0, 8000 - sum(len(x[1]) + 1 for x in undeliv)), lambda x: len(x[1]))
    after_q = after_question(tabs)
    after_map = {s: t_at for s, _, t_at in after_q}
    asked = co.fit([oi.no_proof("- %s: %s | options: %s | its pick: %s" % (
        co.line(c["tab"] or c["source"], 120), co.line(c["title"], 200), "; ".join("%s %s" % (o["key"], co.line(o["text"], 100)) for o in c["options"][:5]) or "a task", c["pick"]))
        + (" | somebody typed in that tab at %s, after this question" % clock(after_map[c["session"]])[-5:] if c.get("session") and c.get("session") in after_map else "")
        for c in facts["cards"] if not c["sent"] and not c.get("wrote")], 9000)
    told = co.fit([oi.no_proof("- %s to %s: %s | %s" % (clock(d["at"]), d["to"], (d.get("message") or d["text"])[:300], d["word"]))
                   for d in facts["directions"][:20] if not (co.LIVE and d["word"] == co.PROPOSED)], 7000)
    asked_tabs = [(t["name"], t["session"]) for t in tabs]
    if not desk.has_items and note:
        items_title, items_rows = "THE NOTE OF YOUR LAST RUN", [oi.no_proof(note[-1]["text"])[:co.MAX_NOTE]]
        core_items = items_rows
    else:
        items_title = "YOUR OPEN ITEMS"
        items_rows = [oi.no_proof(x) for x in oi.rows(desk.items_records, now, asked_tabs, True)]
        core_items = [oi.no_proof(x) for x in oi.rows(desk.items_records, now, asked_tabs, False)]
    steps = [oi.no_proof(x) for x in returns_mod.rows(listed)]
    kept = co.fit(steps, 9000)
    del listed[len(kept) - (kept != steps):]
    steps = steps[:len(listed)]
    watched = {i["tab"] for i in desk.items if i.get("tab")} | {i["ends_by"] for i in desk.items if i.get("ends_by")}
    good = [r for r in desk.of("run") if r["ok"]]
    since_prev = (good[-1]["ts"] - float(good[-1].get("seconds") or 0)) if good else (start["ts"] if start else now - co.DAY_S)
    dup = twins(tabs)
    tab_states = [{"tab": t, "named": ("“%s”" % t["name"]) in happened, "raw_said": co.clean(oi.no_proof(t["said"])),
                   "raw_typed": oi.no_proof(typed_line(t, clock)), "typed_ts": g[0] if isinstance((g := typed(t)), tuple) else None, "said": "", "typed": ""} for t in tabs]
    return {"now": now, "max_input": co.MAX_INPUT, "max_tab": co.MAX_TAB, "short_tab": co.SHORT_TAB, "new_orders": new_ord, "old_orders": old_ord,
            "events_rows": co.fit([oi.no_proof(x) for x in happened.split("\n")], 6000), "undeliv_ans": undeliv, "deliv_ans": deliv,
            "asked": asked, "told": told, "items_title": items_title, "items_rows": items_rows, "core_items": core_items,
            "plan_rows": co.fit([oi.no_proof(x) for x in plan_rows(facts.get("plans") or [], tabs, clock)], 4000),
            "twins_rows": ["- " + ", ".join(json.dumps(oi.no_proof(n)[:120], ensure_ascii=False) for n in sorted(dup))] if dup else [],
            "notes_on": notes_mod.ON, "notes": [oi.no_proof(x) for x in notes_mod.search_for_run(found, tabs, now, desk.today.home)],
            "steps": steps, "older": older_messages(tabs, watched, since_prev, clock, co.clean, co.cut, 1500) if watched else [],
            "tab_states": tab_states, "after_q": after_q}


def build_prompt(spec, mark, rules, listed, cut_fn, out=None):
    """Assemble the coordinator prompt within `spec['max_input']` in the exact shortening order, populating `out`."""
    clock = _clock
    st = {**spec, **{k: list(spec[k]) for k in ("older", "told", "asked", "notes", "new_orders", "old_orders", "undeliv_ans", "deliv_ans", "steps", "items_rows")}}
    max_input = st["max_input"]
    _apply_tab_cap(st["tab_states"], st["max_tab"], st["short_tab"], cut_fn, short_t=False)
    def size():
        p = _render_parts(st, mark, clock)
        return len(rules) + 2 + sum(len(t) for _, t in p) + 2 * (len(p) - 1)
    if (over := size() - max_input) > 0:
        _trim_list(st["older"], over, key=lambda o: len(o[3]))
    if size() > max_input:
        _fit_tabs_bin(st["tab_states"], st["max_tab"], st["short_tab"], cut_fn, size, max_input)
    for key_name, kfn, more in (("told", len, True), ("deliv_ans", lambda r: len(r[1]), False), ("notes", len, False), ("asked", len, True)):
        if (over := size() - max_input) > 0:
            _trim_list(st[key_name], over, key=kfn, with_more=more)
    while size() > max_input and st["steps"]:
        st["steps"].pop()
        listed.pop()
    if (over := size() - max_input) > 0:
        _trim_list(st["old_orders"], over, key=lambda r: len(r[1]))
    if size() > max_input:
        st["items_rows"][:] = st["core_items"]
    if size() > max_input:
        _shed_tabs(st["tab_states"], size, max_input)
    parts = _render_parts(st, mark, clock)
    if out is not None:
        _collect_out(out, st, parts)
    return rules, "\n\n".join(t for _, t in parts)
