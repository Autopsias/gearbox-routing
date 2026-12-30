"""Matrix tests for open_items.py: every rule of the coordinator's open-item list has a direct test.

Uses fixed timestamps and invented plain-English texts; never calls Claude or Orca and never writes to ~/.gearbox-state.
"""
import json
import time

import pytest

import open_items as oi

T0 = 1_800_000_000.0  # fixed base epoch for all tests


def _at_str(stamp):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))


def _ans(open_=(), close=(), update=(), reopen=()):
    return {"open": list(open_), "close": list(close), "update": list(update), "reopen": list(reopen)}


def _item(kind="wait", tab="Alpha", ends_by="Beta", what="Wait for Beta to finish build", until="Beta finishes the build", at=""):
    return {"kind": kind, "tab": tab, "ends_by": ends_by, "what": what, "until": until, "at": at}


def _to_ndjson(records):
    return "".join(json.dumps(r) + "\n" for r in records).encode("utf-8")


def test_close_requires_number_reason_and_valid_by():
    tabs = [("Alpha", "sA"), ("Beta", "sB")]
    r1, notices, _ = oi.take([], _ans(open_=[_item()]), T0, "run-1: start", asked_tabs=tabs)
    assert notices == [] and len(r1["open"]) == 1
    quote = "Beta finished the build and all tests passed."
    msgs = {"sB": [(T0 + 60, quote)]}
    # Missing reason -> refused
    r2, n2, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "Beta", "quote": quote, "why": ""}]), T0 + 120, "run-2", asked_tabs=tabs, messages=msgs)
    assert r2["close"] == [] and any("reason" in x for x in n2)
    # Missing by -> refused
    r3, n3, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "", "quote": quote, "why": "done"}]), T0 + 120, "run-3", asked_tabs=tabs, messages=msgs)
    assert r3["close"] == [] and any("who showed the end" in x for x in n3)
    # Unknown number -> refused
    r4, n4, _ = oi.take([r1], _ans(close=[{"id": 99, "by": "Beta", "quote": quote, "why": "done"}]), T0 + 120, "run-4", asked_tabs=tabs, messages=msgs)
    assert r4["close"] == [] and any("no open item" in x for x in n4)
    # Valid number, reason, by, and quote -> closes
    r5, n5, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "Beta", "quote": quote, "why": "build is done"}]), T0 + 120, "run-5", asked_tabs=tabs, messages=msgs)
    assert len(r5["close"]) == 1 and n5 == [] and oi.fold([r1, r5])[0] == []


def test_wait_closes_on_any_newer_message_of_B_and_rejects_wrong_sources():
    tabs = [("Alpha", "sA"), ("Beta", "sB"), ("Gamma", "sC")]
    r1, _, _ = oi.take([], _ans(open_=[_item()]), T0, "run-1", asked_tabs=tabs)
    old_msg = "Beta finished the old build before this item existed."
    mid_msg = "**Beta** finished the “build” — all checks are green now."
    last_msg = "Now moving on to cleanup."
    msgs = {"sB": [(T0 - 60, old_msg), (T0 + 30, mid_msg), (T0 + 90, last_msg)], "sC": [(T0 + 50, "Gamma says Beta finished the build completely.")]}

    # Third tab C cannot close it
    rc, nc, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "Gamma", "quote": "Gamma says Beta finished the build completely.", "why": "done"}]), T0 + 100, "r", asked_tabs=tabs, messages=msgs)
    assert rc["close"] == [] and any("cannot end it" in x for x in nc)

    # Message of B from before the item cannot close it
    rold, nold, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "Beta", "quote": old_msg, "why": "done"}]), T0 + 100, "r", asked_tabs=tabs, messages=msgs)
    assert rold["close"] == [] and any("older than the item" in x for x in nold)

    # Words that stand nowhere cannot close it; short quote (<20 chars) cannot close it
    rnowhere, _, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "Beta", "quote": "Words that never appeared in Beta at all.", "why": "done"}]), T0 + 100, "r", asked_tabs=tabs, messages=msgs)
    rshort, _, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "Beta", "quote": "checks are green", "why": "done"}]), T0 + 100, "r", asked_tabs=tabs, messages=msgs)
    assert rnowhere["close"] == [] and rshort["close"] == []

    # Finished plan that is NOT ends_by cannot close it
    rplan, nplan, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "OtherPlan", "quote": "", "why": "plan finished"}]), T0 + 100, "r", asked_tabs=tabs, finished_plans=["OtherPlan"])
    assert rplan["close"] == [] and any("not the ends_by" in x for x in nplan)

    # Closed tab that is only `tab` (Alpha), not `ends_by`, cannot close it
    rclosed_tab, nct, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "Alpha", "quote": "", "why": "Alpha closed"}]), T0 + 100, "r", asked_tabs=[("Beta", "sB")])
    assert rclosed_tab["close"] == [] and any("not the one that shows the end" in x for x in nct)

    # New tab that took the name of B cannot close it with a quote (whether B closed or another tab shares B's name)
    new_b_msg = "New Beta tab finished the build and tests passed."
    rnew, nnew, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "Beta", "quote": new_b_msg, "why": "done"}]), T0 + 100, "r",
                            asked_tabs=[("Alpha", "sA"), ("Beta", "sB_NEW")], messages={"sB_NEW": [(T0 + 80, new_b_msg)]})
    assert rnew["close"] == [] and any("no open tab has its session" in x for x in nnew)

    # Any newer message of original B (not just the last), with Markdown/smart quotes normalized -> CLOSES
    rok, nok, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "Beta", "quote": 'Beta finished the "build" - all checks are green now.', "why": "build green"}]),
                          T0 + 100, "r", asked_tabs=tabs, messages=msgs)
    assert len(rok["close"]) == 1 and nok == []


def test_owner_close_rules_and_typed_in_tab_refusal():
    r1, _, _ = oi.take([], _ans(open_=[_item(kind="watch", tab="Alpha", ends_by="owner", what="Do not run paid suite", until="Owner approves paid suite")]), T0, "run-1", asked_tabs=[("Alpha", "sA")])
    old_owner = [(T0 - 30, "Yes, go ahead and run the paid suite now.")]
    new_owner = [(T0 + 60, "Approved: run the paid suite for release now.")]

    # Owner without quote -> refused
    r_noq, _, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "owner", "quote": "", "why": "approved"}]), T0 + 120, "r", owner_lines=new_owner)
    assert r_noq["close"] == []
    # Older owner answer -> refused
    r_old, n_old, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "owner", "quote": old_owner[0][1], "why": "approved"}]), T0 + 120, "r", owner_lines=old_owner)
    assert r_old["close"] == [] and any("older than the item" in x for x in n_old)
    # Answer typed in a tab (not on page) -> refused with exact guidance
    r_tab, n_tab, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "owner", "quote": "Owner typed yes in the terminal tab directly.", "why": "approved"}]), T0 + 120, "r", owner_lines=new_owner)
    assert r_tab["close"] == [] and any("quote the sentence of the tab that took the answer" in x for x in n_tab)
    # Younger owner answer on page with >=20 char quote -> closes
    r_ok, n_ok, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "owner", "quote": "Approved: run the paid suite for release now.", "why": "owner lifted limit"}]), T0 + 120, "r", owner_lines=new_owner)
    assert len(r_ok["close"]) == 1 and n_ok == []


def test_tab_without_stored_session_never_closes_without_quote():
    # Two tabs share the name "Beta" when opened -> no session stored for "Beta"
    dup_tabs = [("Alpha", "sA"), ("Beta", "sB1"), ("Beta", "sB2")]
    r1, _, _ = oi.take([], _ans(open_=[_item()]), T0, "run-1", asked_tabs=dup_tabs)
    assert "Beta" not in r1["open"][0]["sessions"] and r1["open"][0]["sessions"]["Alpha"] == "sA"
    # Even when all Beta tabs close, closing without a quote is refused because no session was stored
    r2, n2, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "Beta", "quote": "", "why": "Beta closed"}]), T0 + 60, "run-2", asked_tabs=[("Alpha", "sA")])
    assert r2["close"] == [] and any("no session for this tab" in x for x in n2)
    # A replacement tab that later takes the name "Beta" cannot close it with a quote either
    rep_msg = "Replacement Beta tab finished the build and tests passed."
    r3, n3, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "Beta", "quote": rep_msg, "why": "Beta done"}]), T0 + 120, "run-3",
                        asked_tabs=[("Alpha", "sA"), ("Beta", "sB_NEW")], messages={"sB_NEW": [(T0 + 90, rep_msg)]})
    assert r3["close"] == [] and any("no session for this tab" in x for x in n3)


def test_session_kept_when_new_tab_takes_name_and_rows_flags_closed_tab():
    r1, _, _ = oi.take([], _ans(open_=[_item()]), T0, "run-1", asked_tabs=[("Alpha", "sA"), ("Beta", "sB1")])
    # Original Beta (sB1) closes; a new tab with session sB2 takes the name "Beta"
    rendered = oi.rows([r1], T0 + 3600, asked_tabs=[("Alpha", "sA"), ("Beta", "sB2")])
    assert any('"Beta": its tab is closed' in line for line in rendered)
    assert oi.fold([r1])[0][0]["sessions"]["Beta"] == "sB1"


def test_update_keeps_identity_shows_watch_first_words_shows_old_once_and_refuses_owner_order():
    tabs = [("Alpha", "sA")]
    order = {"id": "ord001", "ts": T0, "text": "Keep the deploy window clear until Friday."}
    r1, _, _ = oi.take([], _ans(open_=[_item(kind="watch", tab="Alpha", ends_by="owner", what="Never deploy between 06:30 and 07:00", until="Owner lifts freeze", at=_at_str(T0 + 7200))]),
                       T0, "run-1", asked_tabs=tabs, orders=[order])
    order_id = next(i["id"] for i in r1["open"] if i["kind"] == "order")
    watch_id = next(i["id"] for i in r1["open"] if i["kind"] == "watch")

    # Update on an owner order -> refused
    r_bad, n_bad, _ = oi.take([r1], _ans(update=[{"id": order_id, "what": "Changed order", "until": "", "at": ""}]), T0 + 60, "run-2", asked_tabs=tabs)
    assert r_bad["update"] == [] and any("order of the owner cannot be updated" in x for x in n_bad)

    # Update watch: keeps id, ts, kind, tab, ends_by; saves first_what; closes nothing
    new_at = _at_str(T0 + 10800)
    r2, n2, _ = oi.take([r1], _ans(update=[{"id": watch_id, "what": "Deploy window shifted to 07:30", "until": "Owner lifts freeze", "at": new_at}]), T0 + 120, "run-2", asked_tabs=tabs)
    assert n2 == [] and r2["close"] == []
    items = oi.fold([r1, r2])[0]
    w = next(i for i in items if i["id"] == watch_id)
    assert w["id"] == watch_id and w["ts"] == T0 and w["kind"] == "watch" and w["tab"] == "Alpha" and w["ends_by"] == "owner"
    assert w["first_what"] == "Never deploy between 06:30 and 07:00" and w["what"] == "Deploy window shifted to 07:30" and w["at"] == new_at

    # Next input shows old words once beside new words AND watch keeps first words
    rows_after_update = oi.rows([r1, r2], T0 + 180, asked_tabs=tabs)
    assert any("updated in the run before" in line and "Never deploy between 06:30 and 07:00" in line and "Deploy window shifted to 07:30" in line for line in rows_after_update)
    assert any("first words: Never deploy between 06:30 and 07:00" in line for line in rows_after_update)

    # Empty run after that: writes a full record even when nothing changed; "updated in the run before" disappears (shown ONCE), while watch still shows first words
    r3, _, _ = oi.take([r1, r2], _ans(), T0 + 240, "run-3", asked_tabs=tabs)
    assert r3["type"] == "items" and r3["open"] == [] and r3["close"] == [] and r3["update"] == [] and r3["reopen"] == [] and r3["refused"] == [] and r3["count"] == 2
    rows_later = oi.rows([r1, r2, r3], T0 + 300, asked_tabs=tabs)
    assert not any("updated in the run before" in line for line in rows_later)
    assert any("first words: Never deploy between 06:30 and 07:00" in line for line in rows_later)

    # Second update of the same watch STILL preserves the original first_what
    r4, _, _ = oi.take([r1, r2, r3], _ans(update=[{"id": watch_id, "what": "Deploy window shifted to 08:00", "until": "Owner lifts freeze", "at": new_at}]), T0 + 360, "run-4", asked_tabs=tabs)
    assert any("first words: Never deploy between 06:30 and 07:00" in line for line in oi.rows([r1, r2, r3, r4], T0 + 420, asked_tabs=tabs))


def test_update_of_item_past_30_oldest_still_shows_old_words_and_eleventh_update_refused():
    # Open 11 model items first, then 30 older owner orders (ts = T0 - 1000..T0 - 971) so model items are past the 30 oldest
    r_mod, _, _ = oi.take([], _ans(open_=[_item(what="Model item %d" % i) for i in range(1, 12)]), T0, "run-1")
    orders_30 = [{"id": "old%02d" % i, "ts": T0 - 1000 + i, "text": "Older order %d" % i} for i in range(30)]
    r_ord, _, _ = oi.take([r_mod], _ans(), T0 + 10, "run-2", orders=orders_30)
    # Try to update all 11 model items -> 10 succeed, 11th refused; updated old words STILL appear in rows even though none of them is in the 30 oldest
    updates = [{"id": i, "what": "Updated model item %d" % i, "until": "Beta finishes", "at": ""} for i in range(1, 12)]
    r_upd, n_upd, _ = oi.take([r_mod, r_ord], _ans(update=updates), T0 + 20, "run-3")
    assert len(r_upd["update"]) == 10 and len(r_upd["refused"]) == 1 and any("at most 10 updates" in x for x in n_upd)
    rendered = oi.rows([r_mod, r_ord, r_upd], T0 + 30)
    assert any("11 more open items not shown" in line for line in rendered)
    assert any("updated in the run before: #1 | old: Model item 1" in line and "new: Updated model item 1" in line for line in rendered)


def test_no_end_by_age_stop_start_or_restart_and_order_after_30h_has_no_proof():
    proof = '  proof line: python3 ~/.claude/scripts/owner_word.py "order aabbcc112233"'
    order = {"id": "aabbcc112233", "ts": T0, "text": "Hold release until review finishes.\n" + proof}
    r1, _, _ = oi.take([], _ans(open_=[_item()]), T0, "run-1", asked_tabs=[("Alpha", "sA"), ("Beta", "sB")], orders=[order])
    ledger = _to_ndjson([
        r1,
        {"type": "stop", "ts": T0 + 3600, "id": "st1"},
        {"type": "start", "ts": T0 + 7200, "id": "st2"},
        {"type": "pause", "ts": T0 + 10800, "id": "pa1"},
        {"type": "resume", "ts": T0 + 14400, "id": "re1"},
    ])
    # 30 hours later, after stop/start/restart, both items still stand and carry no proof line
    later = T0 + 30 * 3600
    items, refused, bad, bad_ts = oi.fold(ledger)
    assert len(items) == 2 and refused == [] and bad == 0 and bad_ts is None
    rendered = "\n".join(oi.rows(ledger, later, asked_tabs=[("Alpha", "sA"), ("Beta", "sB")]))
    assert "aabbcc112233" in rendered and "owner_word.py" not in rendered
    assert oi.no_proof("Keep this\n" + proof + "\nAnd this") == "Keep this\nAnd this"

    # Order closes by directed tab with quote, or by "answer" (kept apart in answer_closes)
    ord_id = next(i["id"] for i in items if i["kind"] == "order")
    r_ans, n_ans, ans_closes = oi.take(ledger, _ans(close=[{"id": ord_id, "by": "answer", "quote": "", "why": "answered owner"}]), later, "run-2")
    assert n_ans == [] and r_ans["close"] == [] and len(ans_closes) == 1 and ans_closes[0]["id"] == ord_id
    q = "Release is now complete after review finished."
    r_dir, n_dir, _ = oi.take(ledger, _ans(close=[{"id": ord_id, "by": "Alpha", "quote": q, "why": "done"}]), later, "run-3",
                              asked_tabs=[("Alpha", "sA")], messages={"sA": [(later - 60, q)]}, order_tabs={"aabbcc112233": {"Alpha": "sA"}})
    assert n_dir == [] and len(r_dir["close"]) == 1


def test_damaged_record_in_middle_told_once_and_incomplete_last_line_ignored():
    r1, _, _ = oi.take([], _ans(open_=[_item(what="First item stays open")]), T0, "run-1")
    r2, _, _ = oi.take([r1], _ans(open_=[_item(what="Second item stays open")]), T0 + 120, "run-2")
    corrupt_mid = b'{"type": "items", "ts": 1800000060.0, "open": [BROKEN\n'
    partial_tail = b'{"type": "items", "ts": 1800000180.0, "open": ['  # no newline -> failed write, counts as nothing
    raw = _to_ndjson([r1]) + corrupt_mid + _to_ndjson([r2]) + partial_tail

    items, _, bad, first_bad_ts = oi.fold(raw)
    assert len(items) == 2 and bad == 1 and first_bad_ts == 1800000060.0

    # First run tells the owner once; second run does NOT repeat it
    r3, n3, _ = oi.take(raw, _ans(), T0 + 300, "run-3")
    assert any("could not read 1 record" in x for x in n3)
    raw2 = raw[:-len(partial_tail)] + _to_ndjson([r3])
    r4, n4, _ = oi.take(raw2, _ans(), T0 + 360, "run-4")
    assert not any("could not read" in x for x in n4)

    # Missing record (dropped cleanly) is still detected via `count`, and later records do not double-count it
    r_after = oi.take([r1, r2], _ans(open_=[_item(what="Third item")]), T0 + 200, "run-x")[0]
    r_later = oi.take([r1, r2, r_after], _ans(), T0 + 260, "run-y")[0]
    _, _, bad_drop, _ = oi.fold([r1, r_after, r_later])
    assert bad_drop == 1


def test_no_twin_length_limits_no_cut_without_mark_and_refused_in_next_input():
    long_order_text = "A" * 240
    r1, n1, _ = oi.take([], _ans(open_=[
        _item(what="Check backup status"),
        _item(what="Check   backup status"),  # twin -> refused
        _item(what="B" * 201),               # >200 -> refused, never cut
        _item(what="Valid what", until="C" * 121),  # >120 -> refused, never cut
    ]), T0, "run-1", orders=[{"id": "o1", "ts": T0, "text": long_order_text}, {"id": "o2", "ts": T0 + 1, "text": long_order_text}])
    # Both orders with identical text open (known by number, not words) and hold first 200 chars + mark
    orders_opened = [i for i in r1["open"] if i["kind"] == "order"]
    assert len(orders_opened) == 2
    assert orders_opened[0]["what"].startswith("A" * 200) and "shortened" in orders_opened[0]["what"] and orders_opened[0]["shortened"] is True
    # 1 valid model item opened, 3 refused
    assert len([i for i in r1["open"] if i["kind"] != "order"]) == 1
    assert len(r1["refused"]) == 3 and len(n1) == 3
    rendered = oi.rows([r1], T0 + 60)
    refused_lines = [line for line in rendered if "REFUSED" in line]
    assert len(refused_lines) == 3 and all("write it again, shorter, or leave it" in line for line in refused_lines)


def test_limit_of_30_and_40_owner_orders_show_30_plus_count_and_warn_at_25():
    # 30 model items fit; 25+ shows "close what has ended"; 31st model item is refused
    r_25, _, _ = oi.take([], _ans(open_=[_item(what="Item %d" % i) for i in range(25)]), T0, "run-1")
    assert any("close what has ended" in line for line in oi.rows([r_25], T0 + 60))
    r_31, n_31, _ = oi.take([r_25], _ans(open_=[_item(what="Item %d" % i) for i in range(25, 31)]), T0 + 60, "run-2")
    assert len(oi.fold([r_25, r_31])[0]) == 30 and len(r_31["refused"]) == 1 and any("list is full" in x for x in n_31)

    # 40 owner orders ALL stay open, show as 30 + count, and ask owner which orders are over
    orders_40 = [{"id": "ord%02d" % i, "ts": T0 + i, "text": "Owner order number %d" % i} for i in range(40)]
    r_40, n_40, _ = oi.take([], _ans(), T0 + 100, "run-orders", orders=orders_40)
    assert len(oi.fold([r_40])[0]) == 40
    assert any("40 items are open" in x and "which orders are over" in x for x in n_40)
    rendered = oi.rows([r_40], T0 + 200)
    assert sum(1 for line in rendered if line.startswith("- #")) == 30
    assert any("10 more open items not shown" in line for line in rendered)


def test_eleventh_close_refused_and_close_bases_shown_in_rows():
    tabs = [("Alpha", "sA"), ("Beta", "sB")]
    at_past = _at_str(T0 + 60)
    items_in = [
        _item(kind="wait", tab="Alpha", ends_by="Beta", what="Closed tab item"),
        _item(kind="wait", tab="Alpha", ends_by="PlanX", what="Finished plan item"),
        _item(kind="wait", tab="Alpha", ends_by="time", what="Timed item", at=at_past),
        *[_item(kind="wait", tab="Alpha", ends_by="time", what="Timed item %d" % i, at=at_past) for i in range(4, 12)],
    ]
    r1, _, _ = oi.take([], _ans(open_=items_in), T0, "run-1", asked_tabs=tabs)
    closes = [
        {"id": 1, "by": "Beta", "quote": "", "why": "Beta tab closed"},
        {"id": 2, "by": "PlanX", "quote": "", "why": "PlanX finished"},
        *[{"id": i, "by": "time", "quote": "", "why": "time passed"} for i in range(3, 12)],
    ]
    r2, n2, _ = oi.take([r1], _ans(close=closes), T0 + 120, "run-2", asked_tabs=[("Alpha", "sA")], finished_plans=["PlanX"])
    assert len(r2["close"]) == 10 and len(r2["refused"]) == 1 and any("at most 10 closes" in x for x in n2)
    assert [i["id"] for i in oi.fold([r1, r2])[0]] == [11]  # 11th stayed open
    rendered = "\n".join(oi.rows([r1, r2], T0 + 180, asked_tabs=[("Alpha", "sA")]))
    assert 'the tab "Beta" is closed' in rendered and 'the plan "PlanX" is finished' in rendered and "has passed" in rendered


def test_wrong_close_older_than_ten_later_closes_shows_number_and_reopens_after_restart():
    at_past = _at_str(T0 + 60)
    recs = []
    r1, _, _ = oi.take(recs, _ans(open_=[_item(kind="wait", tab="Alpha", ends_by="time", what="Important item number %02d with descriptive text " % i + "x" * 60, at=at_past) for i in range(1, 14)]), T0, "run-0")
    recs.append(r1)
    # Close #1 first, then 11 more closes (#2..#12) in separate runs so #1 is older than 10 later closes and overflows 2,000 chars
    for idx in range(1, 13):
        rk, _, _ = oi.take(recs, _ans(close=[{"id": idx, "by": "time", "quote": "", "why": "closed in run %d with extra detail " % idx + "y" * 80}]), T0 + 120 + idx * 60, "run-%d" % idx)
        recs.append(rk)
    # Simulate restart by serializing to NDJSON bytes
    raw = _to_ndjson(recs)
    rendered = oi.rows(raw, T0 + 3600)
    num_lines = [line for line in rendered if "numbers only" in line]
    assert num_lines and "#1" in num_lines[0]
    # Reopen #1 after restart -> comes back with original id=1 and original start ts=T0
    r_reopen, n_reopen, _ = oi.take(raw, _ans(reopen=[1]), T0 + 3660, "run-reopen")
    assert n_reopen == [] and r_reopen["reopen"] == [1]
    reopened = next(i for i in oi.fold(raw + _to_ndjson([r_reopen]))[0] if i["id"] == 1)
    assert reopened["id"] == 1 and reopened["ts"] == T0

    # A close of the run before can be reopened even if >24h old
    r_old_reopen, n_old_reopen, _ = oi.take(raw, _ans(reopen=[12]), T0 + 48 * 3600, "run-late")
    assert n_old_reopen == [] and r_old_reopen["reopen"] == [12]


def test_due_waits_for_schema_and_rule():
    at_due, at_later = _at_str(T0 + 60), _at_str(T0 + 3600)
    r1, _, _ = oi.take([], _ans(open_=[
        _item(kind="wait", tab="Alpha", ends_by="Beta", what="Wait for Beta"),
        _item(kind="wait", tab="Alpha", ends_by="PlanY", what="Wait for PlanY"),
        _item(kind="promise", tab="Alpha", ends_by="time", what="Check status", at=at_due),
        _item(kind="watch", tab="Alpha", ends_by="time", what="Later check", at=at_later),
        _item(kind="watch", tab="Alpha", ends_by="owner", what="Owner watch"),
    ]), T0, "run-1")
    items = oi.fold([r1])[0]
    assert [i["what"] for i in oi.due(items, T0 + 120)] == ["Check status"]
    assert oi.waits_for(items) == ["Beta", "PlanY"]
    assert set(oi.SCHEMA["required"]) == {"open", "close", "update", "reopen"}
    assert "an update never drops or weakens a limit" in oi.RULE.lower()
    assert "an answer for one step ends no limit for a later step" in oi.RULE.lower()


def test_review_bypass_guards_proof_time_clips_and_same_run_order_close():
    # 1. Ordinary instructions mentioning owner_word.py (even with quoted text or CLI flags) stay verbatim; real proofs are removed
    ordinary = [
        "Fix scripts/owner_word.py so it handles UTF-8 quotes properly.",
        "Do not edit scripts/test_owner_word.py because its clock times fail.",
        'Fix owner_word.py "smart quotes" handling and add tests.',
        "Check owner_word.py --days 3 behavior in the test suite.",
        "Update owner_word.py --session flag parsing; keep defaults -",
        "Ask owner_word.py 'order' parser to ignore case.",
        'Verify that owner_word.py "A1, B1" prints PROVED in unit tests.',
        "Document owner_word.py --coordinator flag in README.md.",
    ]
    for text in ordinary:
        assert oi.no_proof(text) == text
    assert oi.no_proof('Keep this. Proof: owner_word.py "pick aabbcc112233"') == "Keep this."
    assert oi.no_proof('Keep this. Proof: python3 ~/.claude/scripts/owner_word.py "A1, B1" --session s1') == "Keep this."
    assert oi.no_proof('Run `python3 ~/.claude/scripts/owner_word.py "pick 0123456789ab"` now.') == "Run now."
    assert oi.no_proof('Do it: owner_word.py "pick 0123456789ab"') == "Do it"
    assert oi.no_proof("Follow it: owner_word.py --coordinator uds:/tmp/cc.sock") == "Follow it"
    assert oi.no_proof("Check it first: python3 ~/.claude/scripts/owner_word.py --coordinator uds:/tmp/cc.sock") == ""
    assert oi.no_proof('python3 ~/.claude/scripts/owner_word.py "A1, B1" --session abc123 --days 3') == ""
    # End-to-end: owner order mixing ordinary owner_word.py instruction with a real proof line keeps the instruction and drops the proof
    mixed_order = {"id": "ord_mix01", "ts": T0, "text": 'Fix owner_word.py "smart quotes" handling.\n  proof line: python3 ~/.claude/scripts/owner_word.py "order aabbcc112233"'}
    r_mix, _, _ = oi.take([], _ans(), T0, "run-mix", orders=[mixed_order])
    assert r_mix["open"][0]["what"] == 'Fix owner_word.py "smart quotes" handling.'

    # 2. Expired `at` cannot close an item whose ends_by is "owner" (not "time")
    at_past = _at_str(T0 + 60)
    r_watch, _, _ = oi.take([], _ans(open_=[_item(kind="watch", tab="Alpha", ends_by="owner", what="Hold deploy until owner approves", until="Owner approves", at=at_past)]),
                            T0, "run-1", asked_tabs=[("Alpha", "sA")])
    r_time, n_time, _ = oi.take([r_watch], _ans(close=[{"id": 1, "by": "time", "quote": "", "why": "deadline passed"}]), T0 + 120, "run-2")
    assert r_time["close"] == [] and any("ends_by is not time" in x for x in n_time)

    # 3. Every shortened refusal or close field carries a mark (no unmarked cuts)
    long_q = "Beta finished the full release verification suite " + "q" * 280
    long_why = "All release checks passed after final verification " + "w" * 180
    r_long, _, _ = oi.take([], _ans(open_=[_item(what="Long item description " + "x" * 150)]), T0, "run-1", asked_tabs=[("Alpha", "sA"), ("Beta", "sB")])
    r_cl, _, _ = oi.take([r_long], _ans(close=[{"id": 1, "by": "Beta", "quote": long_q, "why": long_why}]), T0 + 120, "run-2",
                         asked_tabs=[("Alpha", "sA"), ("Beta", "sB")], messages={"sB": [(T0 + 60, long_q)]})
    assert r_cl["close"][0]["quote"].endswith("… (shortened)") and r_cl["close"][0]["why"].endswith("… (shortened)")
    cl_line = next(line for line in oi.rows([r_long, r_cl], T0 + 180) if "closed in the run before" in line)
    assert cl_line.count("… (shortened)") == 3  # what (>140), quote (>200), why (>150)
    r_ref, _, _ = oi.take([], _ans(open_=[_item(what="Z" * 205)]), T0, "run-ref")
    assert r_ref["refused"][0]["item"].endswith("… (shortened)")

    # 4. Same-run owner order close replays cleanly without losing the close or flagging damage
    order = {"id": "ord_same_run", "ts": T0, "text": "Confirm release status with owner."}
    owner_q = "Confirmed: release status looks good, close this order."
    r_same, n_same, _ = oi.take([], _ans(close=[{"id": 1, "by": "owner", "quote": owner_q, "why": "owner confirmed"}]),
                                T0 + 60, "run-same", orders=[order], owner_lines=[(T0 + 30, owner_q)])
    assert n_same == [] and len(r_same["open"]) == 1 and len(r_same["close"]) == 1 and r_same["count"] == 0
    replayed_open, _, bad_count, bad_ts = oi.fold(_to_ndjson([r_same]))
    assert replayed_open == [] and bad_count == 0 and bad_ts is None


def test_expired_owner_evidence_refused_and_empty_update_preserves_at():
    # 1. Owner evidence younger than the item but >=24h old cannot close an item; fresh (<24h) owner evidence can
    r1, _, _ = oi.take([], _ans(open_=[_item(kind="watch", tab="Alpha", ends_by="owner", what="Hold budget change", until="Owner approves change")]), T0, "run-1")
    quote = "Approved: go ahead with the budget change today."
    r_exp, n_exp, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "owner", "quote": quote, "why": "approved"}]),
                              T0 + 25 * 3600, "run-exp", owner_lines=[(T0 + 3600, quote)])
    assert r_exp["close"] == [] and any("older than 24 hours" in x for x in n_exp)
    assert len(oi.fold([r1, r_exp])[0]) == 1
    r_ok, n_ok, _ = oi.take([r1], _ans(close=[{"id": 1, "by": "owner", "quote": quote, "why": "approved"}]),
                            T0 + 48 * 3600, "run-fresh", owner_lines=[(T0 + 3600, quote), (T0 + 47 * 3600, quote)])
    assert len(r_ok["close"]) == 1 and n_ok == []

    # 2. Empty update fields never erase `at`; no-op update refused; time-only update works; ends_by="time" requires `at`
    at1, at2 = _at_str(T0 + 3600), _at_str(T0 + 7200)
    r_no_at, n_no_at, _ = oi.take([], _ans(open_=[_item(kind="promise", tab="Alpha", ends_by="time", what="Timed without at", at="")]), T0, "run-no-at")
    assert r_no_at["open"] == [] and any("ends_by is time" in x for x in n_no_at)

    rt1, _, _ = oi.take([], _ans(open_=[_item(kind="watch", tab="Alpha", ends_by="time", what="Check nightly backup", until="Backup window ends", at=at1)]), T0, "run-t1")
    # Completely empty update -> refused as no-op, deadline intact
    rt_noop, n_noop, _ = oi.take([rt1], _ans(update=[{"id": 1, "what": "", "until": "", "at": ""}]), T0 + 60, "run-noop")
    assert rt_noop["update"] == [] and any("changes nothing" in x for x in n_noop)
    assert oi.fold([rt1, rt_noop])[0][0]["at"] == at1
    # Update wording with required schema `"at": ""` -> wording updates, existing deadline preserved across replay
    rt_word, n_word, _ = oi.take([rt1], _ans(update=[{"id": 1, "what": "Check nightly backup and alert", "until": "", "at": ""}]), T0 + 120, "run-word")
    assert n_word == [] and oi.fold(_to_ndjson([rt1, rt_word]))[0][0]["at"] == at1
    assert len(oi.due(oi.fold([rt1, rt_word])[0], T0 + 3660)) == 1
    # Update deadline to a new time -> moves deadline and preserves first_at on watch
    rt_move, n_move, _ = oi.take([rt1, rt_word], _ans(update=[{"id": 1, "what": "", "until": "", "at": at2}]), T0 + 180, "run-move")
    assert n_move == []
    moved = oi.fold(_to_ndjson([rt1, rt_word, rt_move]))[0][0]
    assert moved["at"] == at2 and moved["first_at"] == at1
    rendered_move = "\n".join(oi.rows([rt1, rt_word, rt_move], T0 + 240))
    assert ("first at: %s" % at1) in rendered_move and ("at: %s -> %s" % (at1, at2)) in rendered_move

    # 3. No-quote close ignores unverified model quote; duplicate answer close in one run is refused
    r_bogus_q, _, _ = oi.take([rt1], _ans(close=[{"id": 1, "by": "time", "quote": "Hallucinated unverified quote from model.", "why": "time up"}]), T0 + 4000, "run-bogus")
    assert len(r_bogus_q["close"]) == 1 and r_bogus_q["close"][0]["quote"] == ""
    assert "Hallucinated" not in "\n".join(oi.rows([rt1, r_bogus_q], T0 + 4060))
    ord_r, _, _ = oi.take([], _ans(), T0, "run-ord", orders=[{"id": "dup_ans_1", "ts": T0, "text": "Reply to owner once."}])
    r_dup, n_dup, ans_cl = oi.take([ord_r], _ans(close=[
        {"id": 1, "by": "answer", "quote": "", "why": "first answer"},
        {"id": 1, "by": "answer", "quote": "", "why": "duplicate answer"},
    ]), T0 + 60, "run-dup")
    assert len(ans_cl) == 1 and r_dup["close"] == [] and any("already closing" in x for x in n_dup)


@pytest.mark.planted("scripts/run_board/open_items.py", '_PROOF_REF.sub("(proof removed)", "\\n".join(out))', '"\\n".join(out)')
@pytest.mark.parametrize("command", [
    "pick\\ 0123456789ab", '\\\n  "pick 0123456789ab"',
    'pick" "0123456789ab', "order\u200b0123456789ab", "'pick 012345''6789ab'", "--coordinator\u200b'uds:/tmp/cc.sock'",
    "--coordinator=uds:/tmp/cc.sock", "--coord uds:/tmp/cc.sock", '--coordinator \\\n "uds:/tmp/cc.sock"'])
def test_no_way_to_write_the_command_keeps_its_proof(command):
    left = oi._line(oi.no_proof("Keep this: python3 ~/.claude/scripts/owner_word.py " + command + " now"))
    assert left.startswith("Keep this") and "6789ab" not in left and "uds:" not in left


@pytest.mark.planted("scripts/run_board/open_items.py", r"(?:\s+--(?:s[a-z]*|d[a-z]*)(?:\s+|=)\S+)*)""", r"(?:\s+--session\s+\S+)?)""")
@pytest.mark.parametrize("flags", ["--session=abc", "--sess abc", "--days 3 --session abc"])
def test_the_flags_after_the_words_of_an_answer_go_too(flags):
    assert oi.no_proof('Keep this. Proof: owner_word.py "A1, B1" ' + flags) == "Keep this."


@pytest.mark.planted("scripts/run_board/open_items.py", '_OW_FLAGS = r"""(?:\\s+--(?:s[a-z]*|d[a-z]*)(?:\\s+|=)\\S+)*"""', '_OW_FLAGS = r"""(?:\\s+--(?:session|days)\\s+\\S+)*"""')
@pytest.mark.parametrize("command", ['"direction 0123456789ab" --sess=x', '"pick 0123456789ab" --days=3'])
def test_the_flags_beside_a_number_go_too(command):
    assert oi.no_proof("Keep this. Proof: owner_word.py " + command) == "Keep this."


@pytest.mark.planted("scripts/run_board/open_items.py", r"""(?:[0-9a-f]["'\\]*){12}""", r"""(?:[0-9a-f][^0-9a-z]*){12}""")
def test_a_date_after_the_word_order_stays():
    assert oi.no_proof("Next order 2026-12-30 18:15, then pick A1.") == "Next order 2026-12-30 18:15, then pick A1."
