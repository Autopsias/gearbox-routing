"""Post-exploration checks for ``property_checker`` (values, pinned, Tarjan SCC liveness)."""
from __future__ import annotations

import copy
import inspect
import math
import re
from collections import deque
from typing import Any, Callable, Iterable

POOL = 8


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _english(items: list[str]) -> str:
    return "".join(items) if len(items) < 2 else f"{', '.join(items[:-1])} and {items[-1]}"


def _literals_of(fns: Iterable[Callable[..., Any]]) -> tuple[set[int | float], set[str]]:
    nums: set[int | float] = set()
    words: set[str] = set()
    for fn in fns:
        try:
            src = inspect.getsource(fn)
        except (OSError, TypeError):
            continue
        for m in re.finditer(r"(?<![\w.])\d+(?:\.\d+)?(?![\w])", src):
            raw = m.group(0)
            nums.add(float(raw) if "." in raw else int(raw))
        for m in re.finditer(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"", src):
            words.add(m.group(1) if m.group(1) is not None else m.group(2))
    return nums, words


def check_values(run: Any, act: Any, say: Callable[[Any], str]) -> None:
    entry = run.register(f"values:{act.name}")
    rows = list(run.tried.get(act.name, {}).values())
    if not rows:
        entry["note"] = "no value was tried"
        return
    shown = say([r["value"] for r in rows])
    if act.leaves_out is not None:
        entry["note"] = f"tried {shown} (leaves_out: {act.leaves_out})"
        return
    live_rows = [r for r in rows if r["live"]]
    if not live_rows:
        entry["note"] = f"tried {shown}, never live"
        return
    if any(r["allowed"] and not _is_num(r["value"]) for r in live_rows):
        entry["note"] = f"tried {shown} (non-numeric allowed)"
        return
    numeric = [r for r in live_rows if _is_num(r["value"])]
    vals = [r["value"] for r in numeric]
    accepted = [r["value"] for r in numeric if r["allowed"]]
    refused = [r["value"] for r in numeric if r["refused"]]
    missing = [
        kind
        for kind, pred in (
            ("zero", lambda v: v == 0),
            ("a negative", lambda v: v < 0),
            ("a fraction", lambda v: isinstance(v, float) and math.isfinite(v) and not v.is_integer()),
        )
        if not any(pred(v) for v in vals)
    ]
    if accepted:
        if not any(v > max(accepted) for v in refused):
            missing.append(f"a value above {max(accepted)}")
        if not any(v < min(accepted) for v in refused):
            missing.append(f"a value below {min(accepted)}")
    if missing:
        run.fail(f"values:{act.name}", f"{act.name} tried {shown}; missing {_english(missing)}", None)
    else:
        entry["note"] = f"tried {shown}"


def _build_field_pool(run: Any, canon: Callable[[Any], str]) -> dict[str, dict[str, Any]]:
    pool: dict[str, dict[str, Any]] = {}
    for idx, st in enumerate(run.states):
        if run.off[idx]:
            continue
        for k, v in st.items():
            book = pool.setdefault(k, {})
            if len(book) < POOL:
                book[canon(v)] = v
    return pool


def _alt_values(
    pool: dict[str, dict[str, Any]],
    fld: str,
    actual: Any,
    nums: set[int | float],
    words: set[str],
    canon: Callable[[Any], str],
) -> list[Any]:
    cand = dict(pool.get(fld, {}))
    if isinstance(actual, bool):
        cand[canon(not actual)] = not actual
    elif _is_num(actual) and math.isfinite(actual):
        for n in (actual + 1, actual - 1, *nums):
            cand[canon(n)] = n
    elif isinstance(actual, str):
        for w in words:
            cand[canon(w)] = w
    cand.pop(canon(actual), None)
    return list(cand.values())


def _check_pinned_action(
    run: Any,
    act: Any,
    pool: dict[str, dict[str, Any]],
    inv_nums: set[int | float],
    inv_words: set[str],
    canon: Callable[[Any], str],
    say: Callable[[Any], str],
    first_bad: Callable[..., str | None],
    inv_bad: Callable[..., str | None],
) -> None:
    entry = run.register(f"pinned:{act.name}")
    reason = act.pinned if act.pinned is not None else run.model.pinned
    if reason is not None:
        entry["note"] = f"skipped: {reason}"
        return
    book = run.kept.get(act.name)
    if not book:
        entry["note"] = "step never ran"
        return
    clauses = [] if act.post is None else (list(act.post) if isinstance(act.post, (list, tuple)) else [act.post])
    p_nums, p_words = _literals_of(clauses)
    asked: set[str] = set()
    loose: dict[str, tuple[int, str, Any, Any]] = {}
    most = 0

    def noticed(before: Any, after: Any, param: Any) -> bool:
        return bool(first_bad(act.post, before, after, param)) or any(
            inv_bad(inv, after) for inv in run.model.invariants
        )

    for at, param, nxt in book["list"]:
        before = run.states[at]
        if noticed(before, nxt, param):
            continue
        for fld in set(before) | set(nxt):
            if canon(before.get(fld)) == canon(nxt.get(fld)) or fld in act.free:
                continue
            asked.add(fld)
            if fld in loose:
                continue
            alts = _alt_values(pool, fld, nxt.get(fld), p_nums | inv_nums, p_words | inv_words, canon)
            most = max(most, len(alts))
            for alt in alts:
                if not noticed(before, {**nxt, fld: copy.deepcopy(alt)}, param):
                    loose[fld] = (at, run.label_of(act, param), nxt.get(fld), alt)
                    break
    if loose:
        items = list(loose.items())[:3]
        names = _english([k for k, _ in items])
        detail = "; ".join(f"after {lbl} {k} is {say(was)} and {say(alt)} also passes" for k, (_, lbl, was, alt) in items)
        run.fail(f"pinned:{act.name}", f"unpinned {names}: {detail}", items[0][1][0], items[0][1][1])
    else:
        entry["note"] = f"{', '.join(sorted(asked)) or 'no fields'} pinned (sampled up to {most} alts)"


def check_pinned_all(
    run: Any,
    canon: Callable[[Any], str],
    say: Callable[[Any], str],
    first_bad: Callable[..., str | None],
    inv_bad: Callable[..., str | None],
) -> None:
    pool = _build_field_pool(run, canon)
    inv_nums, inv_words = _literals_of(inv.holds for inv in run.model.invariants)
    for act in run.model.actions:
        _check_pinned_action(run, act, pool, inv_nums, inv_words, canon, say, first_bad, inv_bad)


def _tarjan_scc(out: list[list[tuple[str, int]]], allowed: Callable[[int], bool]) -> tuple[list[int], list[list[int]]]:
    n = len(out)
    idx_arr, low, on_stack, comp = [-1] * n, [0] * n, [False] * n, [-1] * n
    stack: list[int] = []
    comps: list[list[int]] = []
    counter = 0
    for root in range(n):
        if not allowed(root) or idx_arr[root] != -1:
            continue
        idx_arr[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack[root] = True
        work = [[root, 0]]
        while work:
            frame = work[-1]
            v = frame[0]
            if frame[1] < len(out[v]):
                w = out[v][frame[1]][1]
                frame[1] += 1
                if not allowed(w):
                    continue
                if idx_arr[w] == -1:
                    idx_arr[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    on_stack[w] = True
                    work.append([w, 0])
                elif on_stack[w]:
                    low[v] = min(low[v], idx_arr[w])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[v])
                if low[v] == idx_arr[v]:
                    members: list[int] = []
                    while True:
                        w = stack.pop()
                        on_stack[w] = False
                        comp[w] = len(comps)
                        members.append(w)
                        if w == v:
                            break
                    comps.append(members)
    return comp, comps


def _liveness_seeds(
    run: Any, prop: Any, goal: list[bool], full_scc: tuple[list[int], list[list[int]]] | None
) -> tuple[set[int], tuple[list[int], list[list[int]]] | None]:
    seeds: set[int] = set()
    if prop.fairness == "strong":
        if full_scc is None:
            full_scc = _tarjan_scc(run.out, lambda _: True)
        comp, comps = full_scc
        for cid, members in enumerate(comps):
            if all(all(comp[w] == cid for _, w in run.out[v]) for v in members) and all(not goal[v] for v in members):
                seeds.update(members)
        return seeds, full_scc
    _, comps = _tarjan_scc(run.out, lambda v: not goal[v])
    for members in comps:
        if len(members) > 1 or any(w == members[0] for _, w in run.out[members[0]]):
            seeds.update(members)
    seeds.update(v for v in range(len(run.states)) if not goal[v] and not run.out[v])
    return seeds, full_scc


def _shortest_trap_tail(run: Any, start: int, goal: list[bool], seeds: set[int]) -> tuple[int, list[str]]:
    via: dict[int, tuple[int, str] | None] = {start: None}
    walk: deque[int] = deque([start])
    trapped = start if start in seeds else -1
    while walk and trapped == -1:
        cur = walk.popleft()
        for lbl, w in run.out[cur]:
            if goal[w] or w in via:
                continue
            via[w] = (cur, lbl)
            walk.append(w)
            if w in seeds:
                trapped = w
                break
    tail: list[str] = []
    at = trapped
    while (step := via.get(at)) is not None:
        prev, lbl = step
        tail.append(lbl)
        at = prev
    tail.reverse()
    return trapped, tail


def check_liveness_all(run: Any, exhaustive: bool, say: Callable[[Any], str]) -> None:
    rev: list[list[int]] = [[] for _ in range(len(run.states))]
    for u, edges in enumerate(run.out):
        for _, v in edges:
            if v >= 0:
                rev[v].append(u)
    full_scc: tuple[list[int], list[list[int]]] | None = None
    for prop in run.model.liveness:
        name = f"live:{prop.name}"
        entry = run.register(name)
        if not exhaustive:
            run.fail(name, "not decided (bounded exploration)", None)
            continue
        goal = [bool(prop.to_pred(s)) for s in run.states]
        frm = [bool(prop.from_pred(s)) for s in run.states]
        entry["count"] = sum(frm)
        if entry["count"] == 0:
            run.fail(name, "vacuous: no reachable state satisfies from", None)
            continue
        seeds, full_scc = _liveness_seeds(run, prop, goal, full_scc)
        doomed = set(seeds)
        q: deque[int] = deque(seeds)
        while q:
            v = q.popleft()
            for u in rev[v]:
                if not goal[u] and u not in doomed:
                    doomed.add(u)
                    q.append(u)
        bad_idx = next((idx for idx in range(len(run.states)) if frm[idx] and not goal[idx] and idx in doomed), -1)
        if bad_idx != -1:
            trapped, tail = _shortest_trap_tail(run, bad_idx, goal, seeds)
            entry["ok"] = False
            entry["message"] = f"from {say(run.states[bad_idx])} run avoids goal forever, trapped at {say(run.states[trapped])}"
            entry["labels"] = [*run.path_to(bad_idx), *tail]
