"""How a re-reported or carried PRIOR finding is matched against the owner's accepts
(fewer-lost-review-rounds s02b, r-02). Split out of llm_review_ledger (at its 500-line
bound); the ledger calls these on every path that matches an accept against a prior.

LATEST WORDING. A reviewer re-reports a prior by its id in its own current words. The
accept match uses those words and the latest severity, with the prior's file, never the
summary stored on round 1: a different defect said under an old id ("Threshold 20
rejected" under an accepted "Threshold 10 rejected") must not clear (Codex probe,
2026-12-10). The record keeps `summary` and stores the current words in
`reported_summary`.

A DIFFERENT DEFECT under an old id gets its own id, so it stays blocking until it is
fixed itself and fixing the old one does not hide it.
"""
import hashlib

from llm_review_accept import FORCE_SOURCE, _norm_exact, _text, accepted_match  # noqa: F401


def wording(p):
    """The latest words of a recorded finding: reported_summary when present, else summary."""
    return _text(p.get("reported_summary")) or _text(p.get("summary"))


def accept_fields(hit):
    """What an accept writes on the record it clears: the reason and the entry that cleared it."""
    return {"status": "accepted", "accept_reason": hit["reason"],
            "accept_origin": {"file": hit.get("origin"), "source": hit.get("source") or "hand-written"}}


#: Severity order; an escalation by a re-report sticks until the finding is fixed (r-02).
#: Every word in llm_review_ledger.KNOWN_SEVERITIES needs a rank: a missing one counts as
#: the highest, so a later "nit" would replace "critical" and drop an open finding.
_RANK = {"info": 0, "nit": 0, "trivial": 0, "minor": 1, "low": 1, "medium": 2, "high": 3,
         "critical": 4, "blocker": 5}


def higher(a, b):
    """The higher of two severities; an unknown word counts as the highest, so it never lowers one."""
    return max(a, b, key=lambda s: _RANK.get(s, 9) if s else -1)


def latest_severity(p):
    """The severity a reviewer last gave a recorded finding: reported_severity, else severity.
    `severity` itself keeps the first rating, which the floor and auto-accept read."""
    return _text(p.get("reported_severity")).lower() or _text(p.get("severity")).lower()


def prior_hit(accepted, p, summary=None, severity=None):
    """The accept entry covering prior `p` in its latest (or the given) words and severity.
    A split row (`split_words`: a different defect reported under an old id) never takes an
    entry that covers its parent's words at ANY severity: that waiver was the parent's. The
    row keeps the field, so this holds on every later path and after an escalation (r-02)."""
    if (parent := p.get("split_words")) is not None:
        accepted = [e for e in accepted or [] if not accepted_match([{**e, "severity": ""}], p.get("file"), parent, "")]
    return accepted_match(accepted, p.get("file"), summary or wording(p), severity or latest_severity(p))


def effective_severity(r):
    """The higher of the first rating and the latest re-rating: what the floor reads."""
    return higher(_text(r.get("severity")).lower(), latest_severity(r))


def follow_up_only(r):
    """A finding a blocking rule may not stop a step for (owner decision): rated
    medium or lower on every rating, or marked `"impact": "edge"` (it needs a state no normal use,
    leak, data loss or attack reaches). A missing or unknown rating or impact is never one."""
    impact = r.get("impact")
    return _RANK.get(effective_severity(r), 9) <= 2 or (isinstance(impact, str) and impact.strip().lower() == "edge")


def split_fields(p, f):
    """What a split row records: its words, its parent, and the parent's words it may never
    be cleared by (see prior_hit), plus the reviewer's proof (the --auto security check reads it)."""
    return {"reported_summary": f.get("summary"), "split_of": p["fid"], "split_words": wording(p),
            **({"evidence": f["evidence"]} if _text(f.get("evidence")) else {})}


def one_row_per_id(recs):
    """One verdict per id per round. Two open rows for one id (two re-reports of one prior)
    keep the one with the highest severity, so the next round never reads the lower one;
    a non-open twin of an open id is dropped (the open one wins)."""
    best = {}
    for r in (r for r in recs if r["status"] == "open"):
        b = best.get(r["fid"])
        if b is None or higher(latest_severity(r), latest_severity(b)) != latest_severity(b):
            best[r["fid"]] = r
    return [r for r in recs if r["fid"] not in best or r is best[r["fid"]]]


def same_defect(f, p):
    """Is re-report `f` the same defect as prior `p`? The reviewer's `relation` decides;
    without it, equal digit-keeping wording does. A fixed claim, or no words, is about the prior."""
    rel = _text(f.get("relation")).lower()
    if rel in ("same", "different"):
        return rel == "same"
    words = _norm_exact(_text(f.get("summary")))
    return str(f.get("prior", "")).lower() == "fixed" or not words or words == _norm_exact(wording(p))


def resolve(f, pid, prior_by_id, known):
    """(known record, prior it re-reports, split?) for a finding carrying `prior_id` pid.
    A different defect under an old id whose own split row is already recorded (open, or
    accepted) is a re-report of THAT row, so one defect never gets two rows in a round."""
    k = known.get(pid) if pid not in prior_by_id else None
    p = prior_by_id.get(pid) or (k if k and k.get("status") == "accepted" else None)
    if p is None or same_defect(f, p):
        return k, p, False
    q = prior_by_id.get(sid := split_fid(p, f)) or known.get(sid)
    return (k, q, False) if q and q.get("status") in ("open", "unverifiable", "accepted") else (k, p, True)


def noted_meta(f):
    """Preserve `category`, `tags`, and `evidence` when a floor-demoted `noted` prior is re-reported."""
    words, proof = _text(f.get("summary")), _text(f.get("evidence"))
    ev = f"{words} -- {proof}" if words and proof and proof != words else (proof or f.get("summary"))
    return {**{k: f[k] for k in ("category", "tags") if f.get(k)}, "evidence": ev}


def split_fid(p, f):
    """The id of a different defect reported under prior `p`'s id: stable for the same file and
    words. The file is part of it, so a row accepted in one file never clears another file."""
    path = _text(f.get("file")) or _text(p.get("file"))
    return hashlib.sha1(f"{p['fid']}|{path.removeprefix('./')}|{_norm_exact(_text(f.get('summary')))}".encode()).hexdigest()[:10]


def rereport(ctx, p, f, counts, blocking, noted_by_rule):
    """The round's record for prior `p` (open, or accepted earlier) re-reported as the same
    defect. `blocking(sev)` is the floor; `noted_by_rule` is the reviewer's rule tag."""
    fixed = str(f.get("prior", "")).lower() == "fixed"
    # an escalation sticks: a lower re-rating cannot reach back to a waiver of the old severity
    sev = higher(_text(f.get("severity")).lower(), latest_severity(p)) if not fixed else latest_severity(p)
    words = _text(f.get("summary")) or wording(p)
    proof = _text(f.get("evidence"))
    was_open = p.get("status", "open") in ("open", "unverifiable")
    hit = None if fixed or noted_by_rule else prior_hit(getattr(ctx, "accepted", None), p, words, sev)
    if fixed:   # a fixed claim on an accepted prior was carried as noted before; it still is
        st = {"status": "fixed" if was_open else "noted"}
    elif hit:
        st = accept_fields(hit)
    else:
        st = {"status": "noted" if noted_by_rule or not (was_open or blocking(sev) or blocking(p.get("severity")))
              else "open"}
    counts[{"fixed": "prior_fixed", "accepted": "accepted", "noted": "noted"}.get(st["status"], "prior_open")] += 1
    base = {k: v for k, v in p.items() if k not in ("accept_reason", "accept_origin")}
    return {**base, "kind": "finding", "attempt": ctx.attempt, **st,
            "reported_severity": sev, "reported_summary": words,
            **{k: f[k] for k in ("category", "tags") if f.get(k)},
            # `evidence` carries the current words too: readers that know only summary/evidence
            # (the --auto security check) must still see what the reviewer says now
            "evidence": f"{words} -- {proof}" if proof and proof != words else words}
