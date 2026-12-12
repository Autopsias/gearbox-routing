"""Per-gate autonomy policy — block vs notify-and-continue.

OR-03 (push-style checkpoints). The assessment evidence for April–May showed a
quarter of everything the operator typed was a rubber-stamp: 'proceed', 'yes',
'c', 'y', or a menu letter answered to a gate that, historically, ALWAYS
received the same "keep going" answer. Two gate TYPES accounted for almost all
of it: plan-execute post-session AWAITS_REVIEW acknowledgements, and BMAD
numbered elicitation menus in the epic-dev conductor.

This module encodes a **fail-closed, per-gate-TYPE allowlist**. The default is
``block`` (today's behaviour — surface an AWAITS_REVIEW checkpoint and wait). A
gate is reclassified to ``notify-and-continue`` (proceed after emitting a
notification, recording the auto-continue in run.ndjson) ONLY when EVERY
condition below holds — the moment any is unmet or ambiguous, it blocks:

  (a) the gate's TYPE is on ``NOTIFY_ELIGIBLE_GATE_TYPES`` (the explicit,
      evidence-derived allowlist); an unknown/new type is never eligible;
  (b) ``dispatch.requires_human_checkpoint`` is falsey — an absolute human
      checkpoint NEVER auto-continues, regardless of any other field;
  (c) the gate guards no irreversible / destructive action
      (``dispatch.guards_irreversible`` / ``dispatch.irreversible`` falsey);
  (d) the per-gate ``dispatch.checkpoint_policy`` field:
      - when ``auto_mode=False`` (default), explicit opt-IN with
        ``"notify-and-continue"`` is required; unset / null / ``"block"`` /
        unrecognized tokens all return ``block`` so existing plans stay
        untouched.
      - when ``auto_mode=True`` (``--auto``), unset / null OR
        ``"notify-and-continue"`` returns ``notify-and-continue`` for
        allowlisted non-irreversible gates; explicit ``"block"`` or any
        unrecognized non-null token still returns ``block`` (fail-closed).

Crucially this is a TYPE allowlist, never a content heuristic: a plan cannot
set ``checkpoint_policy: notify-and-continue`` on a non-allowlisted gate type
to escape a block — that request is refused (returns ``block``). New gate types
default to block until a human adds them here.
"""

# The ONLY gate types eligible for notify-and-continue. Evidence-derived; extend
# this set only with human review + fresh evidence that the type is rubber-stamp.
NOTIFY_ELIGIBLE_GATE_TYPES = frozenset(
    {
        # plan-execute: a subagent's post-session `human_checkpoint_reason` that
        # asks only for a review acknowledgement (the "AWAITS_REVIEW ack").
        "session_review_ack",
        # epic-dev-conductor: a BMAD numbered elicitation menu ("1-9 select an
        # option") whose default answer is always "proceed"/"c"/"y".
        "bmad_elicitation_menu",
    }
)

VALID_POLICIES = ("block", "notify-and-continue")

BLOCK = "block"
NOTIFY_AND_CONTINUE = "notify-and-continue"


def _truthy(v):
    """Conservative truthiness: only real booleans / obvious yes-values count.

    A missing / null / unparsable field is treated as False for the *guard*
    flags (requires_human_checkpoint, irreversible) — but note those flags
    force a BLOCK when True, so treating an ambiguous value as False here is
    balanced by the fact that we only ever GRANT notify-and-continue when the
    positive allowlist + explicit conditions all hold.
    """
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in {"true", "yes", "y", "1", "on"}
    return False


_BLOCKING_FLAGS = (
    "requires_human_checkpoint",
    "require_human_checkpoint",
    "guards_irreversible",
    "irreversible",
    "core_spec_cut",
    "scope_cut",
    "drops_core_spec",
)


def resolve_gate_policy(gate_type, dispatch=None, auto_mode: bool = False, session=None):
    """Return the effective policy for a gate: 'block' | 'notify-and-continue'.

    Fail-closed. See module docstring for the four conjoined conditions.
    Downstream callers (e.g. ``verify.py:405`` and ``run.py:3387``) pass
    ``auto_mode=run_state_io.get_auto_mode(plan_dir, args)``.

    Args:
        gate_type: the gate's TYPE string (e.g. 'session_review_ack').
        dispatch:  the manifest session's ``dispatch`` block (a dict) or None.
        auto_mode: when True (``--auto``), allowlisted non-irreversible gates
                   with ``checkpoint_policy`` unset/None default to
                   ``notify-and-continue`` instead of ``block``.
        session:   optional top-level manifest session dict (checked for Rail-4 flags).
    """
    if dispatch is not None and not isinstance(dispatch, dict):
        return BLOCK
    if session is not None and not isinstance(session, dict):
        return BLOCK
    dispatch = dispatch or {}

    # (b)/(c) Absolute human checkpoint, irreversible guard, or core-spec cut — never auto-continue.
    for container in (dispatch, session or {}):
        if any(_truthy(container.get(flag)) for flag in _BLOCKING_FLAGS):
            return BLOCK

    # (a) TYPE allowlist. Unknown/new types are never eligible.
    if gate_type not in NOTIFY_ELIGIBLE_GATE_TYPES:
        return BLOCK

    # (d) Per-gate policy:
    #   - auto_mode=False: explicit opt-IN required (None -> block).
    #   - auto_mode=True:  None or "notify-and-continue" -> notify-and-continue;
    #                      "block" or any unrecognized non-null token -> block.
    policy = dispatch.get("checkpoint_policy")
    if policy is None:
        return NOTIFY_AND_CONTINUE if auto_mode is True else BLOCK
    if isinstance(policy, str) and policy.strip().lower() == NOTIFY_AND_CONTINUE:
        return NOTIFY_AND_CONTINUE
    return BLOCK


def is_notify_and_continue(gate_type, dispatch=None, auto_mode: bool = False, session=None):
    """Convenience boolean wrapper around :func:`resolve_gate_policy`."""
    return resolve_gate_policy(gate_type, dispatch, auto_mode=auto_mode, session=session) == NOTIFY_AND_CONTINUE
