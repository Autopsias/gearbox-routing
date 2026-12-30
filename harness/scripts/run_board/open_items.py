"""The coordinator's list of open items: stateless ledger fold, validation, and prompt formatting.

Each run writes one `items` record to the coordinator's append-only ledger (even when nothing changed),
so a full disk loses either all changes of a run or none. Items stay open across days, stops, starts
and restarts until closed by their number with a reason and a verified `by`.
"""
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))
import owner_word as ow  # noqa: E402

DAY_S, MAX_OPEN, WARN_OPEN, MAX_CLOSES, MAX_UPDATES = 86400, 30, 25, 10, 10
MAX_WHAT, MAX_UNTIL, MIN_QUOTE, RECENT_CLOSE_CHARS = 200, 120, 20, 2000
KINDS = ("wait", "promise", "watch")

_MD = re.compile(r"[*_`#>|]+")
_OW_CMD = r"""(?:(?:[^\s`'"]*/)?python3?\s+)?(?<![\w.-])(?:[^\s`'"]*/)?owner_word\.py\b"""
_OW_FLAGS = r"""(?:\s+--(?:s[a-z]*|d[a-z]*)(?:\s+|=)\S+)*"""
_OW_PROOF = r"""(?:["'](?:pick|order|direction)\s+[0-9a-f]{12}["']|--coordinator\s+uds:\S+)"""
_OW_SESSION_CMD = r"""(?:(?:\s+--(?:s[a-z]*|d[a-z]*)(?:\s+|=)\S+)*\s+(?:"(?:\\.|[^"\\\n])+"|'[^'\n]+')(?:\s+--(?:s[a-z]*|d[a-z]*)(?:\s+|=)\S+)*)"""
_OW_LABEL = r"(?:proof(?:\s+line)?|check\s+it\s+first)\s*:\s*"
_PROOF_LINE = re.compile(rf"^\s*(?:[-*]\s+)?(?:{_OW_LABEL})?`?{_OW_CMD}(?:{_OW_FLAGS}\s+{_OW_PROOF}{_OW_FLAGS}|{_OW_SESSION_CMD})`?\s*\.?\s*$", re.I)
_PROOF_LABELED = re.compile(rf"{_OW_LABEL}`?{_OW_CMD}(?:{_OW_FLAGS}\s+{_OW_PROOF}{_OW_FLAGS}|{_OW_SESSION_CMD})`?", re.I)
_PROOF_TOKEN = re.compile(rf"`?{_OW_CMD}{_OW_FLAGS}\s+{_OW_PROOF}{_OW_FLAGS}`?", re.I)
_PROOF_REF = re.compile(r"""\b(?:pick|order|direction)[^0-9a-z]+(?:[0-9a-f]["'\\]*){12}(?![0-9a-z])|--c[a-z]*[^0-9a-z]+uds:\S+""", re.I)     # what the verifier accepts, whatever signs stand around it
_TS_RE, _OTHER_TYPE_RE = re.compile(r'"ts"\s*:\s*(\d+(?:\.\d+)?)'), re.compile(r'"type"\s*:\s*"(?!items")[a-z_]+"')
_AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
TEXT, INT = {"type": "string"}, {"type": "integer"}


def _obj(req, **props):
    return {"type": "object", "additionalProperties": False, "required": req, "properties": props}


SCHEMA = _obj(["open", "close", "update", "reopen"],
              open={"type": "array", "items": _obj(["kind", "tab", "ends_by", "what", "until", "at"], kind={"type": "string", "enum": list(KINDS)}, tab=TEXT, ends_by=TEXT, what=TEXT, until=TEXT, at=TEXT)},
              close={"type": "array", "items": _obj(["id", "by", "quote", "why"], id=INT, by=TEXT, quote=TEXT, why=TEXT)},
              update={"type": "array", "items": _obj(["id", "what", "until", "at"], id=INT, what=TEXT, until=TEXT, at=TEXT)},
              reopen={"type": "array", "items": INT})

RULE = """- "items" is your memory, and the only one: "open" new items, "close" an item that ended, "update" the words or the time of one, "reopen" a wrong close.
  In each run look twice. First at the messages, the answers and the orders: is one of these new? (1) a tab waits for another tab or for the owner, and a
  later step hangs on it; (2) a promise of yours; (3) a condition or a limit for a LATER step, also when nobody asks for it now: "the export only
  after the backup", "in this project the owner alone buys", "before step 4 the owner names a supplier"; (4) what you told the owner
  and must not tell again before it changes, with the value that you told ("disk 91% full, told at 14:10"). Then at the list: has one ended or changed?
  "kind" is wait for (1), promise for (2), watch for (3) and (4). The work that a tab does and reports itself, its own timers, and two tabs with one name are no
  items: the program shows them. "tab" is the tab that must act; "ends_by" is the tab or the plan that can show the end, or "owner", or "time" (then "at" is "2026-12-31 09:07", else "at" is "").
  "what" is at most 140 characters, "until" (the event that ends it) at most 80.
- An item is a reminder and never by itself a reason for an order: look first if the tab already shows the end. Look first at items whose tab is closed or
  that are older than 3 days: most of them can be closed. No key and no password goes into an item.
- An item is your memory, never proof: for what is only the owner's, you still need an order or an answer of the last 24 hours with its proof line.
- To close: "id", "by" (the item's "tab" or "ends_by", "owner", "time", or "answer" for an order of the owner that you answer now in "to_owner"), "why", and "quote": a sentence of at least 20 characters,
  copied word for word from a message of that tab below that is newer than the item. Close only when the quote itself says that the event in "until" has come;
  "I am still running the tests" ends nothing. For "owner", quote the order or the answer of the owner that stands above and is newer than
  the item. An answer for one step ends no limit for a later step. A closed tab in "ends_by", a finished plan in "ends_by", "time" and "answer" need no quote.
- An update never drops or weakens a limit; a limit ends only through a close.
- Items that you do not name stay open. Never open one again that stands below in other words."""


def flat(text):
    """Normalized comparison form: plain quotes/dashes, no Markdown formatting, single spaces, casefolded."""
    s = str(text or "")
    for old, new in (("„", '"'), ("‘", "'"), ("«", '"'), ("»", '"'), ("—", "-"), ("–", "-")):
        s = s.replace(old, new)
    return " ".join(ow.norm(_MD.sub(" ", s)).split())


def no_proof(text):
    """Return `text` with every proof line or proof command (`owner_word.py ...`) removed, keeping ordinary prose intact."""
    out = []
    for raw in str(text or "").splitlines():
        if "owner_word.py" not in raw.lower():
            out.append(raw)
        elif not _PROOF_LINE.fullmatch(raw):
            cleaned, n1 = _PROOF_LABELED.subn("", raw)
            cleaned, n2 = _PROOF_TOKEN.subn("", cleaned)
            if not (n1 or n2):
                out.append(raw)
            elif (cleaned := re.sub(r" {2,}", " ", cleaned).rstrip(" ;,-:")).strip():
                out.append(cleaned)
    return _PROOF_REF.sub("(proof removed)", "\n".join(out))


def _line(value):
    return " ".join("".join(c if c.isprintable() else " " for c in str(value or "")).split())


def _clip(value, limit):
    return s if len(s := str(value or "")) <= limit else s[:limit] + "… (shortened)"


def _clock(stamp):
    return time.strftime("%d %b %H:%M", time.localtime(stamp)) if stamp else "unknown time"


def _parse_at(value):
    if not _AT_RE.match(text := str(value or "").strip()):
        return None
    try:
        return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M"))
    except (ValueError, OverflowError):
        return None


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_line(raw):
    try:
        text = (raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)).strip()
        rec = json.loads(text) if text else None
    except (UnicodeDecodeError, ValueError, RecursionError):
        probe = raw.decode("latin-1") if isinstance(raw, (bytes, bytearray)) else str(raw)
        return None if _OTHER_TYPE_RE.search(probe) else {"type": "items", "_damaged": True, "ts": float(m.group(1)) if (m := _TS_RE.search(probe)) else None}
    return None if rec is None else rec if isinstance(rec, dict) else {"type": "items", "_damaged": True, "ts": None}


def _iter_records(source):
    """Yield records from Path, bytes, str, or iterable; an unterminated trailing line counts as nothing."""
    source = (source.read_bytes() if source.is_file() else b"") if isinstance(source, Path) else source.encode("utf-8") if isinstance(source, str) else source
    if isinstance(source, (bytes, bytearray)):
        yield from (rec for raw in source.split(b"\n")[:-1] if (rec := _parse_line(raw)) is not None)
        return
    for item in source or ():
        rec = item if isinstance(item, dict) else _parse_line(item) if isinstance(item, (bytes, bytearray, str)) else {"type": "items", "_damaged": True, "ts": None}
        if rec is not None:
            yield rec


def _valid_items_record(rec):
    return not rec.get("_damaged") and all(isinstance(rec.get(k), list) for k in ("open", "close", "update", "reopen", "refused"))


def _apply_update(item, u):
    old = {k: item[k] for k in ("what", "until", "at")}
    new = {k: u.get(k) or old[k] for k in ("what", "until", "at")}
    if item["kind"] == "watch":
        for k in ("what", "until", "at"):
            if "first_" + k not in item and new[k] != old[k] and (k != "at" or old[k]):
                item["first_" + k] = old[k]
    item.update(new)
    return {"id": item["id"], "old_what": old["what"], "old_until": old["until"], "old_at": old["at"], **new}


def _apply_record(rec, ts, open_map, closed_log, seen_orders, next_id):
    """Apply one valid `items` record to mutable replay containers."""
    run_closed, run_updated, missing = [], [], False
    def add_open(items):
        nonlocal next_id, missing
        for o in items:
            if not isinstance(o, dict) or not _is_int(o.get("id")):
                missing = True
                continue
            oid = int(o["id"])
            item = {**o, "sessions": dict(o.get("sessions") or {})}
            open_map[oid], next_id = item, max(next_id, oid + 1)
            if item.get("order_id"):
                seen_orders.add(item["order_id"])
    add_open(o for o in rec["open"] if isinstance(o, dict) and o.get("kind") == "order")
    for item_id in rec["reopen"]:
        idx = next((i for i in range(len(closed_log) - 1, -1, -1) if closed_log[i]["id"] == item_id), None)
        if idx is None:
            missing = True
            continue
        restored = dict(closed_log.pop(idx)["item"])
        open_map[restored["id"]], next_id = restored, max(next_id, restored["id"] + 1)
    for c in rec["close"]:
        item = open_map.pop(c["id"], None) if isinstance(c, dict) and _is_int(c.get("id")) else None
        if item is None:
            missing = True
            continue
        entry = {"id": item["id"], "what": item["what"], "by": str(c.get("by") or ""), "quote": str(c.get("quote") or ""),
                 "basis": str(c.get("basis") or ""), "why": str(c.get("why") or ""), "ts": ts, "item": dict(item)}
        closed_log.append(entry)
        run_closed.append(entry)
    for u in rec["update"]:
        item = open_map.get(u["id"]) if isinstance(u, dict) and _is_int(u.get("id")) else None
        if item is None:
            missing = True
        else:
            run_updated.append(_apply_update(item, u))
    add_open(o for o in rec["open"] if not (isinstance(o, dict) and o.get("kind") == "order"))
    return next_id, run_closed, run_updated, missing


def _replay(records):
    """Fold all `items` records into full internal state without mutating callers."""
    open_map, closed_log, seen_orders, next_id = {}, [], set(), 1
    last_refused, last_closed, last_updated = [], [], []
    bad_count, first_bad_ts, last_ts, just_damaged, reported_bad, prev_expected = 0, None, None, False, None, 0
    def mark_bad(ts):
        nonlocal bad_count, first_bad_ts, just_damaged
        bad_count, just_damaged = bad_count + 1, True
        first_bad_ts = first_bad_ts if first_bad_ts is not None else (ts if isinstance(ts, (int, float)) else last_ts)
    for rec in _iter_records(records):
        rec_ts = rec.get("ts") if isinstance(rec.get("ts"), (int, float)) else None
        if rec.get("type") != "items" or not _valid_items_record(rec):
            if rec.get("type") == "items":
                mark_bad(rec_ts)
            last_ts = rec_ts if rec_ts is not None else last_ts
            continue
        ts = rec_ts if rec_ts is not None else (last_ts or 0.0)
        next_id, run_closed, run_updated, missing = _apply_record(rec, ts, open_map, closed_log, seen_orders, next_id)
        if rec.get("after_answer"):
            last_closed = [*last_closed, *run_closed]
        else:
            last_closed, last_updated, last_refused = run_closed, run_updated, list(rec["refused"])
        expected, delta = rec.get("count"), len(rec["open"]) + len(rec["reopen"]) - len(rec["close"])
        if (missing or (_is_int(expected) and expected != len(open_map) and expected != prev_expected + delta)) and not just_damaged:
            mark_bad(ts)
        else:
            just_damaged = False
        prev_expected = expected if _is_int(expected) else len(open_map)
        first_bad_ts = rec_ts if bad_count > 0 and first_bad_ts is None and rec_ts is not None else first_bad_ts
        if isinstance(rec.get("reported_bad"), list) and len(rec["reported_bad"]) == 2:
            reported_bad = (rec["reported_bad"][0], rec["reported_bad"][1])
        last_ts = rec_ts if rec_ts is not None else last_ts
    return {"open": sorted(open_map.values(), key=lambda i: (i.get("ts", 0.0), i["id"])), "open_map": open_map, "closed": closed_log, "seen_orders": seen_orders,
            "next_id": next_id, "last_refused": last_refused, "last_closed": last_closed, "last_updated": last_updated,
            "bad_count": bad_count, "first_bad_ts": first_bad_ts, "reported_bad": reported_bad}


def fold(records):
    """(open items in start order, refused of newest record, unreadable record count, time of first unreadable)."""
    state = _replay(records)
    return state["open"], state["last_refused"], state["bad_count"], state["first_bad_ts"]


def _tab_maps(asked_tabs):
    """Build (unique name -> session, all open sessions). A name shared by two tabs keeps no session."""
    counts, open_sessions = {}, set()
    for entry in asked_tabs or ():
        name, session = (str(entry.get("name") or ""), str(entry.get("session") or "")) if isinstance(entry, dict) else (str(entry[0] or ""), str(entry[1] or ""))
        if session:
            open_sessions.add(session)
        if name:
            counts.setdefault(name, []).append(session)
    return {n: s[0] for n, s in counts.items() if len(s) == 1 and s[0]}, open_sessions


def _check_quote(q, item_ts, lines, empty_msg, older_msg, max_age_s=None, now=None, expired_msg=""):
    if len(q) < MIN_QUOTE:
        return False, "", "the quote is shorter than %d characters" % MIN_QUOTE
    matches = [float(ts) for ts, text in (lines or ()) if isinstance(ts, (int, float)) and q in flat(text)]
    younger = [ts for ts in matches if ts > item_ts]
    if not matches or not younger:
        return False, "", empty_msg if not matches else older_msg
    return (False, "", expired_msg) if max_age_s is not None and now is not None and not any(now - ts < max_age_s for ts in younger) else (True, "", "")


def _check_special_close(item, by, q, now, owner_lines, finished_plans):
    """Handle non-tab `by` values (`owner`, `time`, `answer`, finished plan). Return result tuple or None."""
    if by == "owner":
        return _check_quote(q, item.get("ts", 0.0), owner_lines, "the quote stands in no order or answer of the owner on the page; quote the sentence of the tab that took the answer",
                            "that order or answer is older than the item", DAY_S, now, "that order or answer is older than 24 hours")
    if by == "time":
        return ((False, "", "time cannot end this item; ends_by is not time") if item.get("ends_by") != "time"
                else (True, "the time %s has passed" % item["at"], "") if (d := _parse_at(item.get("at"))) is not None and d <= now else (False, "", "its time has not passed"))
    if by == "answer":
        return (True, "answered in to_owner", "") if item.get("kind") == "order" else (False, "", "only an order of the owner closes by an answer")
    if item.get("kind") != "order" and by in (finished_plans or ()):
        return (True, 'the plan "%s" is finished' % by, "") if by == item.get("ends_by") else (False, "", "this finished plan is not the ends_by of the item")
    return None


def _check_close(item, by, quote, why, now, open_sessions, messages, owner_lines, finished_plans, order_tabs):
    """Validate one close request. Return (ok, basis, refusal_reason)."""
    if not why or not by:
        return False, "", "a close needs a reason" if not why else "a close needs who showed the end"
    q = flat(quote).strip(' ."')
    if (special := _check_special_close(item, by, q, now, owner_lines, finished_plans)) is not None:
        return special
    if item.get("kind") == "order":
        directed = (order_tabs or {}).get(item.get("order_id"), {})
        if by not in directed:
            return False, "", "this tab got no direction for that order"
        stored = str(directed.get(by) or "")
    elif by in (item.get("tab"), item.get("ends_by")):
        stored = str((item.get("sessions") or {}).get(by) or "")
    else:
        return False, "", "this tab cannot end it"
    if not stored:
        return False, "", "the item holds no session for this tab, so it cannot close " + ("by this tab" if quote.strip() else "without a quote")
    if stored not in open_sessions:
        if quote.strip():
            return False, "", "the tab that the item holds is closed; no open tab has its session"
        return (True, 'the tab "%s" is closed' % by, "") if item.get("kind") != "order" and by == item.get("ends_by") else (False, "", "this tab is closed, but it is not the one that shows the end")
    return _check_quote(q, item.get("ts", 0.0), (messages or {}).get(stored), "the quote stands in no message of this tab", "the message is older than the item")


def _open_owner_orders(orders, seen_orders, open_map, next_id, now):
    opened = []
    for order in orders or ():
        if not (oid := str(order.get("id") or "")) or oid in seen_orders:
            continue
        raw_text = _line(no_proof(order.get("text") or ""))
        item = {"id": next_id, "kind": "order", "tab": "", "ends_by": "", "until": "", "at": "", "sessions": {},
                "what": _clip(raw_text, MAX_WHAT), "source": "order %s" % oid,
                "ts": float(order["ts"]) if isinstance(order.get("ts"), (int, float)) else float(now), "order_id": oid, "shortened": len(raw_text) > MAX_WHAT}
        open_map[item["id"]], next_id = item, next_id + 1
        seen_orders.add(oid)
        opened.append(item)
    return opened, next_id


def _take_reopens(raw_ids, open_map, closed_log, last_closed_ids, now, refuse):
    reopened = []
    for raw_id in raw_ids or ():
        idx = next((i for i in range(len(closed_log) - 1, -1, -1) if closed_log[i]["id"] == raw_id), None) if _is_int(raw_id) else None
        err = ("not an item number" if not _is_int(raw_id) else "this item is already open" if raw_id in open_map
               else "no closed item has this number" if idx is None
               else "this close is older than 24 hours" if raw_id not in last_closed_ids and now - closed_log[idx]["ts"] > DAY_S else "")
        if err:
            refuse("reopen", "#%d" % raw_id if _is_int(raw_id) else str(raw_id), err)
        else:
            restored = dict(closed_log.pop(idx)["item"])
            open_map[restored["id"]] = restored
            reopened.append(raw_id)
    return reopened


def _take_closes(raw_closes, open_map, now, open_sessions, messages, owner_lines, finished_plans, order_tabs, refuse):
    rec_close, answer_closes, answered_ids, accepted = [], [], set(), 0
    for c in raw_closes or ():
        if not isinstance(c, dict):
            refuse("close", _clip(str(c), 120), "not a close object")
            continue
        cid, by, quote, why = c.get("id"), _line(c.get("by")), _line(c.get("quote")), _line(c.get("why"))
        if accepted >= MAX_CLOSES or not _is_int(cid) or cid not in open_map or cid in answered_ids:
            reason = ("at most %d closes in one run" % MAX_CLOSES if accepted >= MAX_CLOSES
                      else "no open item has this number" if not _is_int(cid) or cid not in open_map else "this item is already closing in this run")
            refuse("close", "close #%s by %s" % (cid, by), reason)
            continue
        ok, basis, err = _check_close(open_map[cid], by, quote, why, now, open_sessions, messages, owner_lines, finished_plans, order_tabs)
        if not ok:
            refuse("close", "close #%d by %s" % (cid, by), err)
            continue
        accepted += 1
        entry = {"id": cid, "by": by, "quote": "" if basis else _clip(quote, 300), "basis": basis, "why": _clip(why, 200)}
        if by == "answer":
            answered_ids.add(cid)
            answer_closes.append(entry)
        else:
            del open_map[cid]
            rec_close.append(entry)
    return rec_close, answer_closes


def _is_twin(open_map, tab, what, skip_id=None):
    return any(i["id"] != skip_id and i["kind"] != "order" and flat(i["what"]) == flat(what) and i["tab"] == tab for i in open_map.values())


def _take_updates(raw_updates, open_map, refuse):
    rec_update, accepted = [], 0
    for u in raw_updates or ():
        if not isinstance(u, dict):
            refuse("update", _clip(str(u), 120), "not an update object")
            continue
        uid = u.get("id")
        if accepted >= MAX_UPDATES or not _is_int(uid) or uid not in open_map or open_map[uid].get("kind") == "order":
            reason = ("at most %d updates in one run" % MAX_UPDATES if accepted >= MAX_UPDATES
                      else "no open item has this number" if not _is_int(uid) or uid not in open_map else "an order of the owner cannot be updated")
            refuse("update", _clip(no_proof(f"update #{uid} ({json.dumps({k: u.get(k) for k in ('what', 'until', 'at') if u.get(k)}, ensure_ascii=False)})"), 240), reason)
            continue
        item = open_map[uid]
        raw_what, raw_until, raw_at = _line(no_proof(u.get("what") or "")), _line(no_proof(u.get("until") or "")), _line(u.get("at") or "")
        new_what, new_until, new_at = raw_what or item["what"], raw_until or item["until"], raw_at or item["at"]
        err = ("what is longer than %d characters" % MAX_WHAT if len(raw_what) > MAX_WHAT else "until is longer than %d characters" % MAX_UNTIL if len(raw_until) > MAX_UNTIL
               else "at must be YYYY-MM-DD HH:MM" if raw_at and _parse_at(raw_at) is None else "a twin already stands in the list" if new_what != item["what"] and _is_twin(open_map, item["tab"], new_what, uid)
               else "update changes nothing" if (new_what, new_until, new_at) == (item["what"], item["until"], item["at"]) else "")
        if err:
            refuse("update", _clip(no_proof(f"update #{uid} ({json.dumps({k: u.get(k) for k in ('what', 'until', 'at') if u.get(k)}, ensure_ascii=False)})"), 240), err)
        else:
            accepted += 1
            rec_update.append(_apply_update(item, {"what": new_what, "until": new_until, "at": new_at}))
    return rec_update


def _take_opens(raw_opens, open_map, next_id, now, source, unique_tabs, refuse):
    opened = []
    for o in raw_opens or ():
        if not isinstance(o, dict):
            refuse("open", _clip(str(o), 120), "not an item object")
            continue
        kind, tab, ends_by = _line(o.get("kind")), _line(o.get("tab")), _line(o.get("ends_by"))
        what, until, at = _line(no_proof(o.get("what"))), _line(no_proof(o.get("until"))), _line(o.get("at"))
        err = ("kind must be wait, promise or watch" if kind not in KINDS else "what is empty" if not what
               else "what is longer than %d characters" % MAX_WHAT if len(what) > MAX_WHAT else "until is longer than %d characters" % MAX_UNTIL if len(until) > MAX_UNTIL
               else "ends_by is time, so at must be YYYY-MM-DD HH:MM" if ends_by == "time" and not at else "at must be YYYY-MM-DD HH:MM" if at and _parse_at(at) is None
               else "a twin already stands in the list" if _is_twin(open_map, tab, what) else "the list is full (%d open items)" % MAX_OPEN if len(open_map) >= MAX_OPEN else "")
        if err:
            refuse("open", _clip(no_proof(json.dumps({k: o.get(k) for k in ("kind", "tab", "ends_by", "what", "until", "at") if o.get(k)}, ensure_ascii=False)), 240) or "(empty)", err)
            continue
        sessions = {name: unique_tabs[name] for name in ({tab, ends_by} - {"", "owner", "time"}) if name in unique_tabs}
        item = {"id": next_id, "kind": kind, "tab": tab, "ends_by": ends_by, "what": what, "until": until, "at": at, "sessions": sessions, "ts": float(now), "source": _line(source)}
        open_map[item["id"]], next_id = item, next_id + 1
        opened.append(item)
    return opened, next_id


def take(records, answer, now, source, asked_tabs=(), messages=None, owner_lines=(), finished_plans=(), orders=(), order_tabs=None):
    """Apply one run's `items` answer plus new owner orders. Return (record, owner_notices, answer_closes)."""
    state = _replay(records)
    open_map = {k: {**v, "sessions": dict(v.get("sessions") or {})} for k, v in state["open_map"].items()}
    closed_log, seen_orders, next_id = list(state["closed"]), set(state["seen_orders"]), state["next_id"]
    unique_tabs, open_sessions = _tab_maps(asked_tabs)
    ans, rec_refused, notices = answer if isinstance(answer, dict) else {}, [], []
    def refuse(kind, desc, why):
        rec_refused.append({"kind": kind, "item": desc, "why": why})
        notices.append("Refused %s: %s (%s)" % (kind, desc, why))
    order_opened, next_id = _open_owner_orders(orders, seen_orders, open_map, next_id, now)
    rec_reopen = _take_reopens(ans.get("reopen"), open_map, closed_log, {c["id"] for c in state["last_closed"]}, now, refuse)
    rec_close, answer_closes = _take_closes(ans.get("close"), open_map, now, open_sessions, messages, owner_lines, finished_plans, order_tabs, refuse)
    rec_update = _take_updates(ans.get("update"), open_map, refuse)
    model_opened, _ = _take_opens(ans.get("open"), open_map, next_id, now, source, unique_tabs, refuse)
    record = {"type": "items", "ts": float(now), "open": [*order_opened, *model_opened], "close": rec_close,
              "update": rec_update, "reopen": rec_reopen, "refused": rec_refused, "count": len(open_map)}
    if len(open_map) > MAX_OPEN:
        notices.append("%d items are open (more than %d); which orders are over?" % (len(open_map), MAX_OPEN))
    bad_key = (state["bad_count"], state["first_bad_ts"])
    if state["bad_count"] > 0 and state["reported_bad"] != bad_key:
        notices.append("The list could not read %d record(s) since %s, so it may miss something." % (state["bad_count"], _clock(state["first_bad_ts"])))
        record["reported_bad"] = list(bad_key)
    elif state["reported_bad"] is not None:
        record["reported_bad"] = list(state["reported_bad"])
    return record, notices, answer_closes


def _format_open(item, now, open_sessions):
    age_h = max(0.0, (now - item.get("ts", now)) / 3600.0)
    who = "order %s of the owner" % item.get("order_id", "") if item["kind"] == "order" else 'tab "%s" | ends by "%s"' % (item["tab"], item["ends_by"])
    parts = ["- #%d %s, %s (%.1f h) | source: %s | %s | %s" % (item["id"], item["kind"], _clock(item.get("ts")), age_h, item.get("source") or "unknown", who, no_proof(item["what"]))]
    parts += [label % no_proof(item[k]) for k, label in (("first_what", "first words: %s"), ("until", "until: %s"), ("first_until", "first until: %s"), ("at", "at %s"), ("first_at", "first at: %s")) if item.get(k)]
    parts += ['"%s": its tab is closed' % n for n, s in (item.get("sessions") or {}).items() if s and s not in open_sessions]
    return " | ".join(parts)


def _format_close(entry):
    proof = ('"%s"' % _clip(entry["quote"], 200)) if entry.get("quote") else (entry.get("basis") or "no quote")
    return '- closed #%d (%s) | by "%s" | %s | why: %s' % (entry["id"], _clip(entry["what"], 140), entry["by"], proof, _clip(entry["why"], 150))


def _cap_rows(lines, room, label):
    kept = []
    for text in lines:
        if (room := room - len(text) - 1) < 0:
            return [*kept, "- (%d more %s, not shown)" % (len(lines) - len(kept), label)]
        kept.append(text)
    return kept


def rows(records, now, asked_tabs=(), include_older=True):
    """Prompt rows for the [[DATA]] section: open items, last-run closes/updates, refusals (<= 2,000), and 24h closes."""
    state = _replay(records)
    _, open_sessions = _tab_maps(asked_tabs)
    open_items = state["open"]
    out = [_format_open(item, now, open_sessions) for item in open_items[:MAX_OPEN]]
    out += ["- (%d more open items not shown)" % (len(open_items) - MAX_OPEN)] if len(open_items) > MAX_OPEN else []
    out += [_format_close(e).replace("- closed ", "- closed in the run before: ", 1) for e in state["last_closed"]]
    out += ["- updated in the run before: #%d | old: %s (until: %s) | new: %s (until: %s)%s" % (
        u["id"], no_proof(u["old_what"]), no_proof(u["old_until"]) or "none", no_proof(u["what"]), no_proof(u["until"]) or "none",
        " | at: %s -> %s" % (u.get("old_at") or "none", u.get("at") or "none") if u.get("old_at") or u.get("at") else "") for u in state["last_updated"]]
    refused = ["- REFUSED (%s): %s — write it again, shorter, or leave it" % (r.get("why") or "refused", r.get("item", str(r)))
               if isinstance(r, dict) else "- REFUSED: %s — write it again, shorter, or leave it" % r for r in state["last_refused"]]
    out += _cap_rows(refused, RECENT_CLOSE_CHARS, "refused items")
    if include_older:
        last_ids, room, full_open, numbers_only = {id(c) for c in state["last_closed"]}, RECENT_CLOSE_CHARS, True, []
        for entry in (c for c in reversed(state["closed"]) if id(c) not in last_ids and now - c["ts"] <= DAY_S):
            line = _format_close(entry)
            if full_open and (room := room - len(line) - 1) >= 0:
                out.append(line)
            else:
                full_open = False
                numbers_only.append("#%d" % entry["id"])
        out += ["- older closes of the last 24 hours (numbers only): %s" % ", ".join(numbers_only)] if numbers_only else []
    out += ["- The list has %d open items: close what has ended." % len(open_items)] if len(open_items) >= WARN_OPEN else []
    return out


def snapshot(records, now):
    """Open items and all closes of the last 24 hours with their quotes, for /today.json."""
    state = _replay(records)
    return {"open": [dict(i) for i in state["open"]], "closed": [{k: c[k] for k in ("id", "what", "by", "quote", "basis", "why", "ts")} for c in state["closed"] if now - c["ts"] <= DAY_S]}


def due(items, now):
    """Items whose `at` time has passed."""
    return [item for item in (items or ()) if (at_ts := _parse_at(item.get("at"))) is not None and at_ts <= now]


def waits_for(items):
    """Unique tab/plan names that open items wait on (`ends_by`, excluding owner/time/empty)."""
    return list(dict.fromkeys(item["ends_by"] for item in (items or ()) if item.get("ends_by") not in ("", None, "owner", "time")))
