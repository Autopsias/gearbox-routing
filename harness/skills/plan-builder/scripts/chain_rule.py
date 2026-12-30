"""PL-03: the pure-chain warning, and the refusal of a chain link that names no result.

`check` runs on the FIRST build of a plan only (build_plan.main, into a folder that holds no
plan yet), never in validate_spec(): plan_mutate and --rebuild validate plans that already
run. Not in build() either:
rebuild_drift_guard calls build() on a running plan, so a direct build() call never refuses.
"""

import re
import sys

MIN_SCHEMA = 9
_MAX_LISTED = 8


def _dispatch(s):
    return s.get("dispatch") or {}


def _disjoint(rep):
    return {frozenset(p[:2]) for p in rep["groupable"]}


def _unexplained(spec, rep):
    """``[(earlier, later)]``: links between file-disjoint sessions with no `depends_why` entry."""
    free = _disjoint(rep)
    return [
        (dep, s["id"])
        for s in spec["sessions"]
        for dep in _dispatch(s).get("depends_on") or []
        if frozenset((dep, s["id"])) in free and dep not in (_dispatch(s).get("depends_why") or {})
    ]


def _is_chain(rep):
    return rep["max_width"] == 1 and rep["sessions"] >= 2


def width_warning(spec, rep, summary):
    """A plan that is a pure chain must SAY why. Returns the warning, or None."""
    if not _is_chain(rep) or str(spec.get("serial_reason") or "").strip():
        return None
    new = (spec.get("plan_schema_version") or 0) >= MIN_SCHEMA
    answered = any(_dispatch(s).get("depends_why") for s in spec["sessions"])
    if new and answered and not _unexplained(spec, rep):
        return None
    pairs = rep["groupable"]
    if pairs:
        shown = "; ".join(f"{a}+{b} ({wa} | {wb})" for a, b, wa, wb in pairs[:_MAX_LISTED])
        more = f" (+{len(pairs) - _MAX_LISTED} more pair(s))" if len(pairs) > _MAX_LISTED else ""
        pair_text = (
            f" Sessions whose declared `touches` are file-disjoint, so they could have "
            f"shared a parallel_group: {shown}{more}."
        )
    else:
        pair_text = (
            " No file-disjoint session pair was found, so the chain may well be real — "
            "but nothing recorded that."
        )
    opaque = rep["opaque"]
    opaque_text = (
        f" {len(opaque)} session(s) ({', '.join(opaque[:_MAX_LISTED])}) declare no parseable `touches` "
        "and are treated as conflicting with everything (conservative) — declare path-shaped "
        "`touches` on write-heavy items to get a real conflict matrix."
        if opaque else ""
    )
    return (
        f"WARNING: this plan is a PURE CHAIN — {summary}. Every session "
        f"waits for the one before it.{pair_text}{opaque_text} If the chain is deliberate "
        '(one hand on one interface, a migration that must land in order, a spike whose result '
        'reshapes the next session), declare top-level "serial_reason": "<why>" and this '
        "warning goes quiet. The first build of a new plan also needs dispatch.depends_why "
        "on each link between file-disjoint sessions. See references/schemas.md -> 'depends_why'."
    )


def _names_result(text, earlier, items, touch_paths):
    """True when `text` names an item id of `earlier`, or a path in its items' `touches`."""
    names = list(earlier.get("items") or [])
    for iid in earlier.get("items") or []:
        # A listed entry with spaces and no "/" is prose, not a path.
        names += [p for p in touch_paths(items.get(iid)) if "/" in p or not re.search(r"\s", p)]
    text = re.sub(r"/(?:\.?/)+", "/", text)  # `a//b` and `a/./b` are `a/b`
    # Search for each known name; it must not be a part of a longer id or path.
    before = r"(?<![\w./])(?<!\w-)(?:\./)*"
    after = r"""(?!\w|-\w|\.\w|/(?!\.?(?:[\s,;:!?)\]}>"'`]|$)))"""
    return any(re.search(before + re.escape(n) + after, text) for n in names)


def _check_entries(spec, touch_paths):
    by_id = {s["id"]: s for s in spec["sessions"]}
    items = {it.get("id"): it.get("touches") for it in spec.get("items") or []}
    for s in spec["sessions"]:
        why = _dispatch(s).get("depends_why")
        if why is None:
            continue
        where = f"Session {s['id']}.dispatch.depends_why"
        if not isinstance(why, dict):
            raise ValueError(f"{where} must be an object: {{session id: the result needed from it}}")
        for dep, text in why.items():
            if dep not in (_dispatch(s).get("depends_on") or []):
                raise ValueError(f"{where}: {dep!r} is not in depends_on")
            if not (isinstance(text, str) and _names_result(text, by_id[dep], items, touch_paths)):
                raise ValueError(
                    f"{where}[{dep!r}] = {text!r} names no result: give a path in the `touches` "
                    f"of {dep}, or one of its item ids"
                )


def _groups_to_paste(links, spec, rep, depth):
    """Runs of neighbour links whose sessions can all run at the same time: each is one group."""
    free, groups, used = _disjoint(rep), [], set()
    needs = _needs(spec, free)
    for a, b in links:
        if depth[b] != depth[a] + 1 or b in used:
            continue  # grouping across a session in between would make a cycle
        if groups and groups[-1][-1] == a and all(_can_share(m, b, free, needs) for m in groups[-1]):
            groups[-1].append(b)
        elif a not in used:
            groups.append([a, b])
        else:
            continue
        used.update((a, b))
    deps = {s["id"]: _dispatch(s).get("depends_on") or [] for s in spec["sessions"]}
    peers = {m: g for g in groups for m in g}
    lines = []
    for n, members in enumerate(groups, 1):
        before = sorted({p for m in members for d in deps[m] for p in peers.get(d, [d])} - set(members))
        shared = ", ".join(f'"{d}"' for d in before)
        lines += [f'  {m}: "parallel_group": "g{n}", "depends_on": [{shared}]' for m in members]
    return lines


def _refusal(links, spec, rep, depth, opaque):
    out = [
        "PURE CHAIN refused: these sessions write different files, and nothing names the "
        "result that the later one needs:",
        *(f"  {b} waits for {a}" for a, b in links),
    ]
    paste = _groups_to_paste(links, spec, rep, depth)
    if paste:
        out += [
            "Either run them at the same time. Set in each `dispatch`:",
            *paste,
            "  A later session then lists every member in its depends_on; members cannot commit or push.",
        ]
    out.append("Or name the result. Set in the later session's `dispatch`:")
    entries = {}
    for a, b in links:
        entries.setdefault(b, []).append(f'"{a}": "<path in {a} touches, or item id of {a}>: <the result>"')
    out += [f'  {b}: "depends_why": {{{", ".join(e)}}}' for b, e in entries.items()]
    out.append("`serial_reason` does not answer a link.")
    if opaque:
        out.append(_opaque_line(opaque))
    return "\n".join(out)


def _opaque_line(opaque):
    return (
        f"Sessions with no paths in `touches` count as in conflict with all others: {', '.join(opaque)}."
    )


def _needs(spec, free):
    """``{id: every session whose result it needs}``, direct or through other sessions.

    A link is needed when it names its result or its two sessions share a file.
    """
    direct = {
        s["id"]: [
            d for d in _dispatch(s).get("depends_on") or []
            if d in (_dispatch(s).get("depends_why") or {}) or frozenset((d, s["id"])) not in free
        ]
        for s in spec["sessions"]
    }
    out = {}
    for sid in direct:
        seen, todo = set(), list(direct[sid])
        while todo:
            d = todo.pop()
            if d not in seen:
                seen.add(d)
                todo += direct.get(d, [])
        out[sid] = seen
    return out


def _can_share(a, b, free, needs):
    """Different files, and neither session needs a result of the other."""
    return frozenset((a, b)) in free and a not in needs[b] and b not in needs[a]


def _joinable(spec, rep):
    free, groups = _disjoint(rep), {}
    for s in spec["sessions"]:
        if _dispatch(s).get("parallel_group"):
            groups.setdefault(_dispatch(s)["parallel_group"], []).append(s)
    needs = _needs(spec, free)
    for name, members in groups.items():
        ids = {m["id"] for m in members}
        fits = [
            s["id"] for s in spec["sessions"]
            if not _dispatch(s).get("parallel_group")
            and all(_can_share(s["id"], m, free, needs) for m in ids)
        ]
        if fits:
            yield (
                f"WARNING: parallel_group {name!r}: these sessions write different files from "
                f"all its members and could join it: {', '.join(fits)}."
            )


def check(spec, rep, depth, pcon):
    """Raise ValueError on a bad `depends_why` or an unexplained link; print the warnings."""
    if pcon is None or (spec.get("plan_schema_version") or 0) < MIN_SCHEMA:
        return
    _check_entries(spec, pcon._touch_paths)
    exempt = {
        s["id"] for s in spec["sessions"]
        if s.get("acceptance_review") or _dispatch(s).get("integrates_group")
    }
    opaque = [sid for sid in rep["opaque"] if sid not in exempt]
    if _is_chain(rep):
        links = _unexplained(spec, rep)
        if links:
            raise ValueError(_refusal(links, spec, rep, depth, opaque))
        if opaque:
            print(f"WARNING: PURE CHAIN. {_opaque_line(opaque)}", file=sys.stderr)
    for line in _joinable(spec, rep):
        print(line, file=sys.stderr)
