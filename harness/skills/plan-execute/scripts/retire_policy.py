"""The rules `retire-session` checks before it writes anything (split from plan_mutate.py for its size limit)."""

from plan_journal import MutationError


def _retire_dependency_ops(cascade, direct, drop_dependency, live_all, sid, transitive_only):
    """Status ops for the sessions that depended on the one being retired."""
    if live_all and not (cascade or drop_dependency):
        raise MutationError(
            f"refusing to retire {sid}: {len(live_all)} live session(s) still depend on "
            f"it — direct: {direct or '(none)'}; transitive: {transitive_only or '(none)'}. "
            "WONTFIX counts as done to the dispatcher, so they would run WITHOUT the "
            "input they were written to consume. Choose one and re-run:\n"
            f"  --cascade           retire them too (same reason)\n"
            f"  --drop-dependency   keep them, drop {sid} from their depends_on and warn "
            "them in their prompt (same transaction)"
        )


def _refuse_review_cascade(by_id, live_all):
    """`land` needs the acceptance report, so a scope cut that takes the review with it cannot land."""
    reviews = [d for d in live_all if by_id[d].get("acceptance_review")]
    if reviews:
        raise MutationError(
            f"refusing to cascade: it would also retire the acceptance review {reviews}, and "
            "`land` cannot pass without that report. To cut scope, retire each cut session with "
            "--drop-dependency, let the review run on what is left, then `land-waive` each "
            f"criterion the owner gave up. To drop the review on purpose, retire {reviews[0]} "
            "by name first; to abandon the whole plan, use `retire-plan`."
        )


def _retire_preconditions(cascade, drop_dependency, reason):
    """What must hold before a session can be retired WONTFIX."""
    if not (reason or "").strip():
        raise MutationError(
            "refusing to retire without --reason: WONTFIX is a terminal state that "
            "silently satisfies every dependent's dependency, and the plan's history is "
            "the only place the WHY can live. State it in one line."
        )
    if cascade and drop_dependency:
        raise MutationError("--cascade and --drop-dependency are alternatives; pick one")
