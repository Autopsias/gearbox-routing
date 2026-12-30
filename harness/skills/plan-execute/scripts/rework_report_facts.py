"""What a run log, a manifest or a reflog can prove, for rework_report.

Every claim is yes, no or not known (True, False, None). "No" needs a record that says no: a
missing key, an empty list, an unread row or a failed query is never a no.
"""
import fnmatch

import rework_notes as rn
import safe_json as sj

REMOTE_CAP = 200        # cirun keeps at most 200 failed ids of a shard
CUT_EXITS = {2, 70, 124}                               # a crash or a time limit: the run may have named only some
FAILED_EXITS = CUT_EXITS | {1}
REVIEW_GATES = ("llm-review-", "cross-family-review")  # gates that run a reviewer, not tests
_PLAIN_COMMITS = ("commit: ", "commit (amend): ")      # reflog entries that cannot bring in main


def session(row):
    ids = sj.get_list(row, "session_ids") or []
    return sj.get_str(row, "key_session") or (ids[0] if ids and isinstance(ids[0], str) else None)


def gate_of(row):
    return (sj.get_str(row, "gate") or "").removeprefix("gate:")


def tests(value, skipped=None):
    """[(test id, file or None)] from a gate event's list; ``skipped`` counts the entries left out."""
    out = []
    value = value if isinstance(value, list) else []
    for t in value:
        if isinstance(t, str):
            out.append((t, None))
        elif isinstance(t, list) and t and isinstance(t[0], str):
            out.append((t[0], t[1] if len(t) > 1 and isinstance(t[1], str) and t[1] else None))
    if skipped is not None and len(value) > len(out):
        skipped["test entries that could not be read"] += len(value) - len(out)
    return out


def _exits(row):
    return {row.get("cirun_exit"), row.get("remote_exit")}


def named_in(row):
    """(failed test ids the row names, whether those are all that failed)."""
    remote = row["event"] == "gate_remote"
    value = row.get("failed_tests" if remote else "tests")
    ids = {t for t, _ in tests(value)}
    if remote and not value:
        return ids, 0 in _exits(row)                        # only a pass failed nothing
    if remote and _exits(row) & CUT_EXITS:
        return ids, False
    cap = REMOTE_CAP if remote else rn.MAX_TESTS
    # ``incomplete``: the writer of ``test_failures`` left a name out. An older record has no mark.
    return ids, not row.get("incomplete") and isinstance(value, list) and len(tests(value)) == len(value) < cap


def _closes(row):
    """The row shows that the plan landed or was retired: no later session can come."""
    event = row["event"]
    if event == "plan_finish":
        return row.get("mode") == "apply" and row.get("action") in ("finished", "finish-superseded")
    if event == "plan_land_complete":
        return row.get("outcome") == "landed"
    return event in ("plan_landed", "plan_land_cleanup", "plan_retired")


def _ends_session(row, sid):
    if session(row) != sid:
        return False
    event = row["event"]
    return (event == "checkpoint_approved" or (event == "verify_passed" and row.get("then") == "DONE")
            or (event == "mark_done" and row.get("status") == "DONE"))


def settled(rows, i, sid):
    """True when the log shows that nothing more comes after row ``i``: the session is done or the plan closed."""
    return any(_closes(r) or _ends_session(r, sid) for _, r in rows[i + 1:])


def _failed_without_list(row, sid):
    """The row is a failed test run at verify that may be of the session: its own list comes later or never."""
    return (row["event"] == "gate_run" and row.get("outcome") == "fail" and session(row) in (sid, None)
            and row.get("phase") in (None, "verify") and not gate_of(row).startswith(REVIEW_GATES))


def _listed(row):
    """[(session, named ids, complete)] a list of failed tests adds; [] for a row that lists none."""
    if row["event"] == "test_failures":
        return [(session(row), *named_in(row))]
    if row["event"] != "gate_remote" or not (row.get("failed_tests") or _exits(row) & FAILED_EXITS):
        return []
    phase = row.get("phase")
    if phase == "verify":
        return [(session(row), *named_in(row))]
    return [] if isinstance(phase, str) else [(session(row), set(), False)]    # no phase: perhaps at verify


def later_failures(rows, i, sid):
    """[(session, named ids, complete)] of what failed after row ``i``, by the local records.

    A failed test run with no list of its tests is one incomplete entry.
    """
    out, unnamed, lost = [], set(), (sid, set(), False)
    for _, r in rows[i + 1:]:
        if _failed_without_list(r, sid):
            key = session(r), gate_of(r)
            out += [lost] if key in unnamed else []
            unnamed.add(key)
        elif r["event"] == "rework_note_error" and session(r) == sid and r.get("where") == "record":
            out.append(lost)
        else:
            out += _listed(r)
            if r["event"] == "test_failures":
                unnamed.discard((session(r), gate_of(r)))
    return out + ([lost] if unnamed else [])


def repeated(later, sid, wanted, done):
    """Did one of ``wanted`` fail again in the session? ``done``: the log is whole and the session is over."""
    if any(who == sid and wanted & ids for who, ids, _ in later):
        return True
    # A run of no known session that names one of them is no yes and no no.
    proof = all(ok and not wanted & ids for who, ids, ok in later if who in (sid, None))
    return False if done and wanted and proof else None


def note_of(rows, i, sid, gate, whole):
    """(noted, row of the note, its noted entries) for the failure at row ``i``."""
    for j in range(i + 1, len(rows)):
        r = rows[j][1]
        if session(r) != sid:
            continue
        if r["event"] == "rework_note_error" and r.get("where") == "append":
            break
        if gate_of(r) != gate:
            continue
        if r["event"] == "test_failures":
            break
        if r["event"] == "rework_note":
            entries = sj.get_list(r, "tests") or []
            noted = [e for e in entries if isinstance(e, dict) and e.get("noted") is True]
            if noted:
                return True, j, noted
            said_no = entries and all(isinstance(e, dict) and e.get("noted") is False for e in entries)
            return False if said_no and whole else None, None, []
    return None, None, []


def next_attempt(rows, start, sid, gate, test_id, whole):
    """("passed"|"failed"|"none"|"unknown", time) of the test at the next run of ``gate`` after row ``start``."""
    if not whole:
        return "unknown", None
    failed_run = False
    for at, r in rows[start + 1:]:
        event, mine = r["event"], gate_of(r) == gate
        if session(r) != sid:
            if session(r) is None and event == "gate_run" and mine and r.get("phase") in (None, "verify"):
                return "unknown", None
            continue
        if event == "test_failures" and mine:
            # a list without the test is no pass: the run may have stopped before it
            return "failed" if test_id in named_in(r)[0] else "unknown", at
        ran = event == "gate_run" and mine
        if event == "verify_passed" or (ran and r.get("outcome") == "pass"):
            return "unknown" if failed_run else "passed", at
        if ran and r.get("outcome") == "fail":
            if failed_run:
                break
            failed_run = True
    return "none" if settled(rows, start, sid) and not failed_run else "unknown", None


def ran_alone(rows, sid):
    """True when the log shows each dispatch of the session by itself: only then did it run on the plan branch."""
    batches = [ids for _, r in rows if r["event"] == "dispatch_started" and sid in (ids := sj.get_list(r, "session_ids") or [])]
    return True if batches and all(len(ids) == 1 for ids in batches) else None


def branch_reflog(git, branch):
    """[(time, what moved the branch)] or None when git cannot say."""
    out = git("log", "-g", "--date=unix", "--format=%gd%x00%gs", f"refs/heads/{branch}", "--")
    if out is None:
        return None
    found = []
    for line in filter(None, out.split("\n")):
        selector, _, what = line.partition("\0")
        stamp = selector.rpartition("@{")[2].rstrip("}")
        if not stamp.isdigit():
            return None
        found.append((int(stamp), what))
    return found


def merged_between(known, reflog, start, end):
    """Did a merge of main reach the plan branch between the two times?

    False only when the reflog covers the whole window and holds plain commits there.
    """
    first, last = int(start), int(end)    # git has whole seconds: a move in either of the two may fall outside
    if any(first < m < last for m in known or ()):
        return True
    if any(m in (first, last) for m in known or ()) or not reflog or min(at for at, _ in reflog) >= first:
        return None
    return False if all(what.startswith(_PLAIN_COMMITS) for at, what in reflog if first <= at <= last) else None


def place(found, at, unlisted):
    """Where a merge at ``at`` falls in its plan: "end", "later", "open", "nolog" or None (not known).

    ``found``: (folders, rows, the log is whole), or None when no log of the plan was found.
    """
    if found is None:
        return None if unlisted else "nolog"
    _, rows, whole = found
    starts = [when for when, r in rows if r["event"] == "dispatch_started"]
    if any(start >= at + 1 for start in starts):     # ``at`` is a commit time, in whole seconds
        return "later"
    if not whole or not starts or max(starts) >= at:     # no dispatch on record, or one in that second
        return None
    return "end" if any(_closes(r) for when, r in rows if when >= max(starts)) else "open"


def _names(row, files):
    """(one of ``files`` is named by the comparison, its lists are whole)."""
    hit, whole = False, True
    for key, total in (("files", "total"), ("uncommitted_overlap", "uncommitted_total")):
        listed = sj.get_list(row, key)
        paths = [p for p in listed or [] if isinstance(p, str)]
        hit |= bool(files & set(paths))
        whole &= listed is not None and len(paths) == len(listed) and len(paths) >= sj.get_int(row, total, len(paths) + 1)
    return hit, whole


def named_before(rows, at, files, whole):
    """Did an earlier main_conflict name one of the files? A commit time has whole seconds."""
    compared = False
    for when, r in rows:
        if r["event"] != "main_conflict" or when >= at + 1 or r.get("result") == "unknown":
            continue
        hit, complete = _names(r, files)
        if when >= at:      # in the second of the commit: not known which came first
            whole &= complete and not hit
            continue
        if hit:
            return True
        whole &= complete
        compared |= r.get("result") in ("conflict", "possible", "none")
    return False if compared and whole else None


def touches(folders):
    """(every ``touches`` entry of the manifests, whether that is the whole list)."""
    out, whole = set(), True
    for folder in folders:
        try:
            manifest = sj.load_dict((folder / "manifest.json").read_bytes())
        except OSError:
            manifest = None
        items = sj.get_list(manifest, "items") or []
        whole &= bool(items)
        for item in items:
            value = item.get("touches") if isinstance(item, dict) else None
            value = value.split(",") if isinstance(value, str) else value
            entries = [t.strip() for t in value if isinstance(t, str)] if isinstance(value, list) else []
            whole &= isinstance(value, list) and len(entries) == len(value)
            out |= set(entries)
    out -= {""}
    return out, whole and bool(out)


def _inside(file, known):
    # A file relative to a gate folder matches by its tail.
    return any(file == t or file.startswith(t.rstrip("/") + "/") or t.endswith("/" + file)
               or fnmatch.fnmatch(file, t) for t in known)


def outside(failed, known, whole):
    """(test ids proven outside the touches, whether the side of another one is not known)."""
    proven, blind = set(), False
    for test_id, file in failed:
        if file is not None and _inside(file, known):
            continue
        if file is None or not whole:
            blind = True
        else:
            proven.add(test_id)
    return proven, blind
