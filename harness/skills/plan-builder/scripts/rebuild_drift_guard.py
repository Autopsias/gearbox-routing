"""Refuse a --preserve-state rebuild that would strand a running plan's state.

manifest_io.manifest_digest hashes manifest.json, and every open _verify_state and
unfinished _shipping_state file binds to that digest. A rebuild that changes the
manifest makes those runs refuse as `state-drift` on resume (verify.verify_begin,
shipping._resume_ship_state) and halt the plan. run.py's mutation commands refuse
the same situations (_mutation_guard); this gives the builder the same refusal.
Seen 2026-12-08: a /plan-harden rebuild of a running plan stranded s02's review.
"""
import hashlib
import json
import sys
from pathlib import Path

_PLAN_EXECUTE_SCRIPTS = str(Path(__file__).resolve().parents[2] / "plan-execute" / "scripts")
if _PLAN_EXECUTE_SCRIPTS not in sys.path:
    sys.path.insert(0, _PLAN_EXECUTE_SCRIPTS)

import safe_json as sj  # noqa: E402 — sibling plan-execute helper

try:  # co-located plan-execute; absent means no plan has ever run from here
    import run_state_io as _rsi
    from ship_badges import STEP_DONE, STEP_SKIPPED
except ImportError:  # pragma: no cover - plan-builder shipped alone
    _rsi, STEP_DONE, STEP_SKIPPED = None, "done", "skipped"


def _current(folder):
    """<sid>.json files only: <sid>.rN.json archives, .bak and findings never resume."""
    for p in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        if len(p.name.split(".")) == 2:
            yield p


def _load(p):
    try:
        return sj.load_dict(p.read_bytes())
    except OSError:
        return None


def stranded_state(plan_dir):
    """Run state that the CURRENT manifest binds and a manifest change would strand."""
    plan_dir = Path(plan_dir)
    try:
        digest = hashlib.sha256((plan_dir / "manifest.json").read_bytes()).hexdigest()
    except OSError:
        return []
    out = []
    for p in _current(plan_dir / "_verify_state"):
        d = _load(p)  # unreadable counts as open: fail closed
        if d is None or (d.get("manifest_digest") == digest and d.get("outcome") != "passed"):
            out.append(f"_verify_state/{p.name}")
    for p in _current(plan_dir / "_shipping_state"):
        d = _load(p)
        steps = (d or {}).get("steps") or {}
        done = d is not None and all(steps.get(n) in (STEP_DONE, STEP_SKIPPED)
                                     for n in d.get("declared_steps") or [])
        if d is None or (d.get("manifest_digest") == digest and not done):
            out.append(f"_shipping_state/{p.name}")
    holder = _rsi.lock_holder(plan_dir) if _rsi else None
    if holder:
        out.append(f".lock (pid={holder.get('pid')})")
    return out


def check(plan_dir, prior, new_manifest, allow=False):
    """Raise SystemExit when the rebuild changes the manifest under live run state."""
    if not prior or prior == new_manifest:
        return
    hits = stranded_state(plan_dir)
    if not hits:
        return
    msg = ("this rebuild changes manifest.json while run state is bound to it: "
           + ", ".join(hits) + ". Each would refuse as state-drift on resume and halt "
           "the plan. Rebuild once those sessions finish (or the orchestrator holds "
           "dispatch), or pass --allow-state-drift to rebuild anyway and tell the "
           "orchestrator which files to reset.")
    if allow:
        print(f"WARNING: {msg}", flush=True)
        return
    raise SystemExit(f"refusing to rebuild: {msg}")


_UNSET_CTX = object()


def _rail_verdicts(manifest, plan_dir, *, root_context=_UNSET_CTX):
    """{session id: reason} for each session the contract's own classifier blocks (Rails 1-4:
    every flag alias, checkpoint, and its items' touched paths). Fails closed on a missing
    contract: every session then counts as blocked."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plan-execute" / "scripts"))
    try:
        import auto_policy as ap
    except ImportError:
        ap = None
    if ap is not None and root_context is _UNSET_CTX and hasattr(ap, "resolve_root_context"):
        root_context = ap.resolve_root_context(plan_dir)
    items = {i.get("id"): i for i in (manifest or {}).get("items") or [] if isinstance(i, dict)}
    out = {}
    for sid, s in _sessions(manifest).items():
        paths = []
        for iid in s.get("items") or []:
            t = (items.get(iid) or {}).get("touches") or []
            paths += [x.strip() for x in t.split(",") if x.strip()] if isinstance(t, str) else list(t)
        dispatch = s.get("dispatch") or {}
        ctx = {"dispatch": dispatch, "paths": paths, "plan_dir": str(plan_dir)}
        if root_context is not _UNSET_CTX:
            ctx["_root_context"] = root_context
        ctx.update({k: v for k, v in s.items() if isinstance(v, (bool, int, str))})
        if dispatch.get("checkpoint") or dispatch.get("checkpoint_policy"):
            ctx["requires_human_checkpoint"] = True
        d = ap.classify_safety_rail("rework", ctx) if ap else None
        if d is None or not d.allowed_auto:
            out[sid] = getattr(d, "reason", "auto_policy unavailable")
    return out


def _item_id(item):
    return item.get("id") if isinstance(item, dict) else item


def _own_items(doc, sid):
    """The items one session lists, by id, as they stand in `doc`."""
    by_id = {_item_id(i): i for i in (doc or {}).get("items") or []}
    return [by_id.get(i) for i in (_sessions(doc).get(sid) or {}).get("items") or []]


def _sessions(manifest):
    return {s.get("id"): s for s in (manifest or {}).get("sessions") or [] if isinstance(s, dict)}


def _shared_root_context(plan_dir):
    try:
        import auto_policy as _ap
        if hasattr(_ap, "resolve_root_context"):
            return _ap.resolve_root_context(plan_dir)
    except ImportError:
        pass
    return _UNSET_CTX


def checkpoint_or_state_change(prior_manifest, new_manifest, started_ids=(), plan_dir=".",
                             prior_spec=None, new_spec=None):
    """Rails 1-4 reasons a manifest change carries: a checkpoint or irreversible-guard
    move, a dropped item or session (a core scope cut), or an edit to a started session.
    An empty list means the change is safe to auto-apply."""
    before, after = _sessions(prior_manifest), _sessions(new_manifest)
    out = []
    for sid, old in before.items():
        new = after.get(sid)
        if new is None:
            out.append(f"session {sid} removed (core scope cut)")
            continue
    # Resolve checkout roots once per comparison instead of once per session per document.
    shared_root_ctx = _shared_root_context(plan_dir)
    # The builder drops the alias flags (irreversible, require_human_checkpoint) from the
    # manifest, so the proposed SPEC is checked too, against the plan's saved spec.json.
    for old_doc, new_doc in ((prior_manifest, new_manifest), (prior_spec, new_spec)):
        # A started session may not change in either document: the manifest holds its graph and
        # items, the spec holds its prompt and deliverable text. Compare the whole records.
        for sid in started_ids:
            both = sid in _sessions(old_doc) and sid in _sessions(new_doc)
            if both and (_sessions(old_doc)[sid] != _sessions(new_doc)[sid]
                         or _own_items(old_doc, sid) != _own_items(new_doc, sid)):
                out.append(f"session {sid} is started and would change")
        old_rails = _rail_verdicts(old_doc, plan_dir, root_context=shared_root_ctx)
        new_rails = _rail_verdicts(new_doc, plan_dir, root_context=shared_root_ctx)
        for sid, why in new_rails.items():
            if (sid not in old_rails or _sessions(old_doc).get(sid) != _sessions(new_doc).get(sid)
                    or _own_items(old_doc, sid) != _own_items(new_doc, sid)):
                out.append(f"session {sid} dispatch/rail: {why}")
        for sid, why in old_rails.items():  # a checkpoint or guard that vanished is a move too
            if sid not in new_rails and sid in _sessions(new_doc):
                out.append(f"session {sid} no longer carries its rail: {why}")
    out = list(dict.fromkeys(out))  # the same reason can come from both documents
    new_ids = {_item_id(i) for i in (new_manifest or {}).get("items") or []}
    for it in (prior_manifest or {}).get("items") or []:
        if _item_id(it) not in new_ids:
            out.append(f"item {_item_id(it)} dropped (core scope cut)")
    return out


def _started_ids(plan_dir, manifest):
    """Sessions with a non-TODO status in PLAN.html OR any closeout/run-state file
    (either signal counts: fail closed)."""
    ids = list(_sessions(manifest))
    started = {s for s in ids if any(
        list((plan_dir / d).glob(f"{s}.*")) for d in ("_closeouts", "_verify" + "_state", "_shipping_state")
        if (plan_dir / d).is_dir())}
    try:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plan-execute" / "scripts"))
        import article_block as ab
        st = ab.read_all_statuses((plan_dir / "PLAN.html").read_text())
        started |= {s for s in ids if st.get(s, "TODO") != "TODO"}
    except (ImportError, OSError):
        pass
    return started


def auto_edit_allowed(plan_dir, proposed_spec):
    """('allow'|'park', reasons) for one auto-applied edit (a card's recommended pick or a
    grill auto-accepted answer). Builds the spec into a temp dir beside the plan and never
    touches the live plan; a spec that fails to build parks (fail closed)."""
    import shutil
    import tempfile
    import build_plan as bp
    plan_dir = Path(plan_dir)
    prior = bp.prior_manifest(plan_dir)
    try:
        prior_spec = json.loads((plan_dir / "spec.json").read_text())
    except (OSError, ValueError):
        prior_spec = None
    tmp = Path(tempfile.mkdtemp(prefix=".auto-edit-", dir=plan_dir.parent))
    try:
        bp.build(proposed_spec, tmp / "plan")
        new = bp.prior_manifest(tmp / "plan")
    except (SystemExit, Exception) as e:  # noqa: BLE001 - any build failure parks
        return "park", [f"proposed spec does not build: {e}"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    reasons = checkpoint_or_state_change(prior, new, _started_ids(plan_dir, prior), plan_dir,
                                       prior_spec, proposed_spec)
    return ("park" if reasons else "allow"), reasons
