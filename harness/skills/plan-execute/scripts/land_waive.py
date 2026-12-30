"""`run.py land-waive`: record the owner's acceptance of one failed criterion, for the
`acceptance-closeout` gate at land. The words are kept verbatim; the waiver holds only for the
verdict word the report gives now. When no open gap is left, the acceptance session is closed too.
"""

import json
from pathlib import Path

import acceptance_closeout_gate as acg
import article_block as ab
import auto_land_guards as alg
import land_answer as la
import land_index_merge as lim
import land_state as lst
import manifest_io as mio
import mark_done as mkd
import run_state_io as rsi
import safe_json as sj
import start_merge as sm
import structural_gate as sg
import worktree as wt


def _close_session(plan_dir, ctx, session, asked, report, rows):
    """Mark the acceptance session DONE when the owner's words cover every open gap: left PARTIAL, it is
    dispatched again after the merge. True when it was closed. `mark_done` refuses an open gate or
    checkpoint, and then the session stays as it is."""
    held = {r["criterion"]: r["verdict"] for r in rows if r.get("criterion_sha256") == acg.criterion_sha(asked, r["criterion"])}
    if acg.done_problems(report, acg.criteria(asked), held) or sg.run_gate(plan_dir, {})["status"] == "failed":
        return False
    rc, sha, _ = wt.git(["rev-parse", "HEAD"], ctx["plan_tree"])
    try:
        done = rc == 0 and mkd.mark_done(plan_dir, session, sha, "the owner accepted criterion "
                                         + ", ".join(map(str, sorted(held))) + " as it is")
    except (SystemExit, ab.AnchorError):        # an open gate, or a page that cannot take the status
        return False
    if done and done["marked"]:
        rsi.log_event(plan_dir, "mark_done", session_ids=[session], status="DONE", commit=sha, forced_past=[], reason=None)
    return bool(done and done["marked"])


def _record(plan_dir, criterion, words):
    plan = Path(plan_dir)
    ctx = lst.context(plan_dir)
    if ctx is None:
        raise acg.Fail(f"{plan_dir} is not an isolated plan, so no land reads a waiver for it")
    status = alg._session_statuses(plan)      # {} when PLAN.html cannot be read: no known status refuses too
    if running := sorted(s for s in mio.all_session_ids(mio.load_manifest(plan_dir)) if status.get(s) in (None, "DOING")):
        raise acg.Fail(f"session {', '.join(running)} still runs, or PLAN.html gives no status for it: a waiver "
                       "holds the owner's words, so it is recorded after the sessions end")
    session = acg.acceptance_session(plan / "manifest.json")
    prompt, report = plan / "sessions" / f"{session}.prompt.md", plan / "_evidence" / "acceptance-review.md"
    asked = acg.text_of(acg.read(prompt), prompt)
    wanted = acg.criteria(asked)
    word = acg.verdict_words(acg.text_of(acg.read(report), report)).get(criterion)
    if criterion not in wanted or word is None:
        raise acg.Fail(f"criterion {criterion} has no verdict in {report}")
    if word == "ACHIEVED":
        raise acg.Fail(f"criterion {criterion} is ACHIEVED: there is nothing to waive")
    path = sj.resolve_inside(plan, f"_evidence/{acg.WAIVERS}")
    rows = list(acg.waivers(acg.waiver_store(ctx)).values())     # never the open copy: a row there can be forged
    row = {"criterion": criterion, "verdict": word, "criterion_sha256": acg.criterion_sha(asked, criterion), "words": words, "recorded_at": lst.now()}
    rows = [r for r in rows if r["criterion"] != criterion] + [row]
    data = (json.dumps({"waivers": rows}, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    # The store first: the gate accepts a row only when both hold it (acg.by_land_waive).
    for dest in (acg.waiver_store(ctx), path):   # path-contained: git's own folder, and resolve_inside above
        lim.atomic_write(dest, data)             # single-writer: cli runs this under land_answer.run_locked
    st = lst.load(plan_dir, ctx)
    if st and st.pop("record_sha", None):     # the next land records again, with the waiver in it
        lst.save(plan_dir, ctx, st)
    closed = _close_session(plan_dir, ctx, session, asked, acg.text_of(acg.read(report), report), rows)
    return {"action": "land-waived", **row, "session_closed": closed, "next": f"run.py land {plan_dir}"}


def cli(plan_dir, args):
    try:
        words = Path(args.words_file).read_text(encoding="utf-8")
        if not words.strip():
            return {"action": "error", "message": f"{args.words_file} is empty: the owner's words are required"}
        sm.refuse_other_use(plan_dir, args.words_file, args.criterion)
        return la.run_locked(plan_dir, lambda p: _record(p, args.criterion, words))
    except (OSError, ValueError, mio.ManifestError, acg.Fail) as e:
        return {"action": "error", "message": str(e)}
