"""The ACCEPT LIST of a review gate: findings the owner declared a session does not
have to fix, by file and phrase, each with a reason. Split out of
`llm_review_ledger` (which re-exports every name here) to keep that file under the
size limit; the rules and their history are in the docstrings below.
"""
import re
from pathlib import Path

import manifest_io as mio
import safe_json as sj
import ship_state_io as ssio

FORCE_SOURCE = "mark-done --force"


def _norm(path):
    """Strip leading `./` only. NOT `lstrip("./")` -- that strips a character SET,
    so a root dotfile like `.complexity-exceptions` came back as
    `complexity-exceptions`: it never matched the delta, so a real finding on it
    was classed `outside` and demoted to non-blocking `noted` (2026-08-20, the
    fifth instance of this same call in this repo)."""
    return re.sub(r"^(\./)+", "", str(path).strip())


def _norm_summary(text):
    """A summary reduced to comparable words: lowercase, letters and spaces only,
    single-spaced. The fingerprint and the accept list both read a summary through
    this, so they agree about what two wordings have in common."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z ]+", " ", str(text).lower())).strip()


def _text(value):
    """A field as stripped text; "" for a missing, null or non-string value. Never `str(value)`:
    that turned a null into the phrase "none" and an absent severity into "" = any severity,
    so a malformed finding became a wide accept (adversarial review)."""
    return value.strip() if isinstance(value, str) else ""


def _norm_exact(text):
    """The key of an EXACT accept: lowercase and single-spaced, digits and punctuation KEPT.
    `_norm_summary` drops digits, so "Threshold 10 rejected" and "Threshold 20 rejected"
    would be one finding under it (Codex probe)."""
    return re.sub(r"\s+", " ", str(text).lower()).strip()


def accepted_path(plan_dir, session):
    return Path(plan_dir) / "_verify_state" / f"{session}.accepted.json"


def _own_paths(plan_dir, session):
    return list(dict.fromkeys([accepted_path(plan_dir, session), accepted_path(plan_dir, session.split(".")[0])]))


def _ancestors(plan_dir, sid):
    """The transitive depends_on ancestors of `sid` in manifest.json, sorted; [] when the
    plan has no readable manifest (a bare ledger dir in a test, a broken plan)."""
    try:
        by_id = mio.session_by_id(mio.load_manifest(plan_dir))
    except (mio.ManifestError, OSError, KeyError, TypeError):
        return []
    seen, todo = set(), [sid]
    while todo:
        s = by_id.get(todo.pop())
        for dep in ((s or {}).get("dispatch") or {}).get("depends_on") or []:
            if dep not in seen and dep != sid:
                seen.add(dep)
                todo.append(dep)
    return sorted(seen)


def _written_early(plan_dir, sid):
    """The session-wide accept file of `sid` when it predates that session's last closeout, else
    None. The owner accepts AFTER a closeout, so an earlier write may be the session's own."""
    path, c = accepted_path(plan_dir, sid), Path(plan_dir) / "_closeouts"
    closed = max((f.stat().st_mtime for f in [*c.glob(f"{sid}.json"), *c.glob(f"{sid}.r*.json")]), default=0)
    return path if path.is_file() and path.stat().st_mtime < closed else None


def accepted_paths(plan_dir, session, carry=True):
    """The gate's own file, then the session-wide `<sid>.accepted.json`. Both are
    read: the short name is the one an owner writes by hand, and for 13 review
    runs it was ignored with a warning nobody acted on (2026-11-16, s04).
    For `land` reviews, prior session `*.accepted.json` files also carry over
    so land does not re-flag non-goals the owner already accepted. Any other session
    also reads the session-wide file of each transitive depends_on ancestor (never a
    later session's, never a gate-keyed one): `load_accepted` marks those entries
    `carried`, and a carried entry clears only by exact match (2026-12-10, r-01).
    An ancestor file written before its closeout is not carried; `carry=False` skips all."""
    sid = session.split(".")[0]
    paths = _own_paths(plan_dir, session)
    if sid != "land":
        if carry:
            paths.extend(accepted_path(plan_dir, a) for a in _ancestors(plan_dir, sid)
                         if not _written_early(plan_dir, a))
    else:
        d = Path(plan_dir) / "_verify_state"
        if d.is_dir():
            paths.extend(p for p in sorted(d.glob("*.accepted.json"))
                         if not p.name.startswith("land.") and p.name != "land.accepted.json")
    return list(dict.fromkeys(paths))


def load_accepted(plan_dir, session):
    """Findings the operator has declared this session does not have to fix.

    OPT-IN and FAIL-CLOSED. A missing file, unreadable JSON, or a malformed entry
    yields NO accepts -- never a blanket one. An entry needs a `file`, a non-empty
    `contains` phrase and a `reason`; an EMPTY phrase would match every finding in
    the file, so it is dropped rather than honoured.

    KEYED ON A PHRASE, NEVER ON THE FINDING ID. The id hashes the whole summary
    and the reviewer rewords its summary between attempts, so one deferred gap
    arrived under two different ids on attempts 4 and 5. A phrase
    that survives the rewording is the only key that keeps matching.

    This CANNOT clear a real regression by itself: it names one file and one
    phrase, the reason is recorded beside every finding it clears, and the
    convergence line counts what it cleared.

    EXACT entries (`"match": "exact"`, written by `mark-done --force`) keep digits and
    punctuation and match only the whole summary. An entry from an ancestor's file is
    `carried`: shown to the reviewer, but it clears only when it is exact.
    """
    own = set(_own_paths(plan_dir, session))
    carry = session.split(".")[0] != "land"
    entries = []
    for path in accepted_paths(plan_dir, session):
        try:
            got = sj.get_list(sj.load_dict(path.read_bytes()), "accepted") or []
        except OSError:
            continue
        entries += [(path, e) for e in got]
    out = []
    for path, e in entries:
        if not isinstance(e, dict) or (carry and path not in own and e.get("carry") is False):
            continue
        exact = e.get("match") == "exact"
        phrase = (_norm_exact if exact else _norm_summary)(_text(e.get("contains")))
        if not isinstance(e.get("severity", ""), str):
            continue  # _text() would read ["high"] or null as "", which matches EVERY severity
        sev = _text(e.get("severity")).lower()
        path_n = _norm(_text(e.get("file")))  # validate the NORMALIZED path: "./" normalizes to ""
        if not (path_n and phrase and _text(e.get("reason"))) or (exact and not sev):
            continue  # an exact entry must pin its severity: "" would match every severity
        out.append({"file": path_n, "contains": phrase, "severity": sev,
                    "reason": _text(e["reason"]), "match": "exact" if exact else "phrase",
                    "origin": path.name, **({"source": _text(e["source"])} if _text(e.get("source")) else {}),
                    **({"carried": True} if carry and path not in own else {})})
    return out


def accepted_match(accepted, file, summary, severity):
    """The accept entry covering this finding, or None. The file must match and the
    phrase must appear in the summary; a `severity` on the entry pins that too. An
    exact entry needs the whole summary equal (digits kept), never a substring; a
    carried phrase entry never clears."""
    path, summ, whole = _norm(_text(file)), _norm_summary(_text(summary)), _norm_exact(_text(summary))
    sev = str(severity or "").strip().lower()
    if not path:
        return None  # a finding with no file is never accepted
    for e in accepted or []:
        if e["file"] != path or (e["severity"] and e["severity"] != sev):
            continue
        if e.get("match") == "exact":
            if e["contains"] == whole:
                return e
        elif not e.get("carried") and e["contains"] in summ:
            return e
    return None


def forced_entries(records, reason):
    """(exact entries, not recorded) for a FAILED review gate the owner forced past: the
    findings of its LATEST attempt whose latest status is open or unverifiable. No
    severity re-filter: the gate applied its own floor when it wrote "open". A finding
    with no file, summary or severity cannot be held as an exact accept, so it is listed in
    "not recorded", never dropped and never widened to "any"."""
    last = max((r.get("attempt", 0) for r in records), default=0)
    latest = {}
    for r in sorted((r for r in records if r.get("kind") == "finding"), key=lambda r: r.get("attempt", 0)):
        latest[r.get("fid")] = r
    entries, missing = [], []
    for r in latest.values():
        if r.get("attempt", 0) != last or r.get("status", "open") not in ("open", "unverifiable"):
            continue
        summ, sev = _norm_exact(_text(r.get("summary"))), _text(r.get("severity")).lower()
        if not (_norm(_text(r.get("file"))) and summ and sev):
            missing.append({"fid": r.get("fid"), "file": r.get("file"), "summary": r.get("summary")})
            continue
        entries.append({"file": _norm(_text(r["file"])), "contains": summ,
                        "severity": sev, "reason": _text(reason), "source": FORCE_SOURCE, "match": "exact"})
    return entries, missing


def _key(e):
    exact = e.get("match") == "exact"
    return (_norm(_text(e.get("file"))), (_norm_exact if exact else _norm_summary)(_text(e.get("contains"))),
            _text(e.get("severity")).lower(), "exact" if exact else "phrase")


def merge_accepts(plan_dir, session_id, entries):
    """Add `entries` to the session-wide accept file and return the ones written. Every
    existing entry stays as it is (a file older than its closeout gets `carry: false` on them); an entry is added only when its (file, contains,
    severity, match) is new, so an exact entry and a hand-written phrase entry with the
    same text both survive. Nothing to add: no write, no file created. An unreadable file
    refuses rather than overwrite the owner's hand-written entries."""
    if not entries:
        return []
    from auto_policy_state import state_lock  # noqa: PLC0415 -- only a forced DONE writes
    path = accepted_path(plan_dir, session_id)
    with state_lock(path):
        data = sj.load_dict(path.read_bytes()) if path.exists() else {}
        have = sj.get_list(data, "accepted") if data is not None and "accepted" in data else []
        if data is None or have is None:
            raise SystemExit(f"refusing: {path} is not a readable accept file; fix it by hand, then re-run")
        if _written_early(plan_dir, session_id):  # this write refreshes the date: pin the old rows
            have = [{**e, "carry": False} if isinstance(e, dict) else e for e in have]
        seen, new = {_key(e) for e in have if isinstance(e, dict) and e.get("carry") is not False}, []
        for e in entries:
            if _key(e) not in seen:
                seen.add(_key(e))
                new.append(e)
        if new:
            ssio.durable_write_json(path, {**data, "accepted": [*have, *new]})
    return new


def accept_note(plan_dir, session, accepted):
    """Always say what the accept file did: a misnamed file was ignored in silence."""
    d = Path(plan_dir) / "_verify_state"
    read = accepted_paths(plan_dir, session)
    strays = sorted(f.name for f in d.glob(f"{session.split('.')[0]}*.accepted.json")
                    if f not in read) if d.is_dir() else []
    note = f"accept_file={'+'.join(f.name for f in read if f.is_file() or f == read[0])} entries={len(accepted)}"
    if strays:
        note += f" WARNING other accept file(s) NOT read: {', '.join(strays)}"
    sid, c = session.split(".")[0], Path(plan_dir) / "_closeouts"
    closed = max((f.stat().st_mtime for f in [*c.glob(f"{sid}.json"), *c.glob(f"{sid}.r*.json")]), default=0)
    early = [f.name for f in _own_paths(plan_dir, session) if f.is_file() and f.stat().st_mtime < closed]
    if early:  # the owner accepts AFTER the session closes out; an earlier write may be the session's own
        note += f" WARNING accept file written BEFORE the session's last closeout: {', '.join(early)} (confirm you wrote it)"
    skipped = [p.name for a in _ancestors(plan_dir, sid) if (p := _written_early(plan_dir, a))] if sid != "land" else []
    if skipped:
        note += f" WARNING NOT carried, written before that session's closeout: {', '.join(skipped)} (re-save it if you wrote it)"
    return note
