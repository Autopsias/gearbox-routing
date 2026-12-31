# Phase 4.0c — the contradiction sweep: seven deterministic checks

Read this from plan-harden.md's §4.0c (the mandate stays inline there; this file is the seven
sweeps themselves). No model call. Run after EVERY batch of hardenings, including the ones
applied between verify rounds — not once at the end.

For each hardening applied in this run, the edit claims to REPLACE something. Assert that what
it replaced is gone:

0. **Run the builder's own sweeps first — they are free and deterministic.** A `build_plan.py`
   rebuild (or any `plan_mutate` mutation) now prints three advisories over the plan's own text:
   a session too wide to review, PROSE naming a session OR ITEM id the plan does not have, and a program
   embedded in a session prompt. The middle one is this sweep's class caught mechanically —
   a split or retired session whose old id survives in a sibling's text. Read them before
   spending a model round on the same question. Definitions + evidence:
   `skills/plan-builder/references/schemas.md` -> "Build-time advisories on a plan's own text".

1. **Deleted-phrase sweep.** For every hardening whose fix removed or superseded a rule, grep
   the WHOLE artifact for that rule's distinctive phrasing. A surviving occurrence outside the
   new text (a deliberate negation like *"there is no X"* is fine — allow-list those explicitly)
   is a finding, at the severity of the original hardening.
2. **Item-vs-prompt sweep.** For a plan-builder plan, assert no `items[].deliverable` /
   `human_summary` / `why` / `description` / `agent_instructions` (which render into
   `sessions/sNN.context.md`) contradicts the session prompt that consumes it. The common shape
   is a prompt updated during hardening while its item's `agent_instructions` or `deliverable`
   still carries the superseded rule or demands work unconditionally.
3. **Field-vs-prose sweep.** Assert every `verify.checks[].assert`, `deliverable` and
   `dispatch.checkpoint` is satisfiable on EVERY branch the prompt permits. When an owner
   decision defers or removes a session, arm, or criterion, grep EVERY remaining session's
   `deliverable`, `verify.checks[].assert`, `verify.blocking_rule`, and `prompt` (plus
   `items[]`) for the old count and removed IDs before rebuilding — a `blocking_rule` or
   `deliverable` that still hardcodes the pre-deferral count fails verification.
4. **Schema-vs-writer sweep.** Where a record shape is declared in one place and written in
   another, assert the field lists match exactly.
5. **Symbol-caller & locked-test sweep.** ALWAYS run `git grep -n` across the target repo for
   every function, constant, or version key a session removes, renames, or bumps; verify every
   live caller and test is either in that session's `touches`, preserved via an explicit
   compatibility stub, or not locked in a downstream session's `verify.locked`.
6. **Guard-predicate, mirror & gitignore sweep.** Whenever a session introduces a repo-wide
   static/AST/regex guard, run that exact predicate against target `HEAD` first and include
   every live violation in `touches` (or serialize prerequisite fixes ahead of the guard);
   check `git check-ignore -v` on every path a session promises to commit; and inspect
   `.pre-commit-config.yaml` / packaging lockstep hooks for tracked mirror files whenever a
   session edits a script or template.

Record the sweep's result in the Phase 4 summary as `sweep ✓ N classes clean` or list the
survivors. **A sweep that finds nothing must be probed with a known positive** before you trust
it — a sweep pointed at the wrong string returns "clean" and "I did not look" identically.

*Why:* measured across three hardening passes on one plan, *a fix applied in one
place while the text it replaces survives elsewhere* caused the MAJORITY of findings in every
single round — including two contradictions the hardening patches themselves introduced, and
the round-3 fix that forced an entire second pass to exist. An ad-hoc version of this sweep
caught 9 findings that neither reviewer model found.
