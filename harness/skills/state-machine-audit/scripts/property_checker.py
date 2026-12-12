#!/usr/bin/env python3
"""Zero-dependency explicit-state property checker over real Python functions.

Adapted from DeadInternetStudios/100x-engineer-skill (MIT License),
``skills/100x/assets/property-checker.mjs`` (ENGINE_VERSION = 2).

Usage:
    python3 property_checker.py --self-test
"""
from __future__ import annotations

import inspect
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _property_checker_checks as _checks

ENGINE_VERSION = 2
REFUSALS = ("either", "throw", "unchanged")
_UNSET = object()


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _say(value: Any) -> str:
    try:
        text = json.dumps(value, sort_keys=True)
    except (TypeError, ValueError):
        text = repr(value)
    return text if len(text) <= 150 else text[:147] + "..."


def _verdict(value: Any) -> str | None:
    if value is True or value is None:
        return None
    return value if isinstance(value, str) else "it is false"


def _reasoned(value: Any) -> bool:
    return isinstance(value, str) and len(value.strip()) >= 12


@dataclass
class Action:
    name: str
    pre: Callable[..., Any]
    apply: Callable[..., Any]
    post: Callable[..., Any] | list[Callable[..., Any]] | None = None
    params: Callable[[Any], list[Any]] | None = None
    refuses: str | bool | None = None
    leaves_out: str | None = None
    pinned: str | None = None
    free: dict[str, str] = field(default_factory=dict)
    optional: bool = False


@dataclass
class Invariant:
    name: str
    holds: Callable[[Any], Any]


@dataclass
class Liveness:
    name: str
    from_pred: Callable[[Any], Any]
    to_pred: Callable[[Any], Any]
    fairness: str = "strong"


@dataclass
class Model:
    name: str
    init: Callable[[], Any]
    actions: list[Action]
    invariants: list[Invariant] = field(default_factory=list)
    liveness: list[Liveness] = field(default_factory=list)
    terminal: Callable[[Any], Any] = lambda _s: False
    refuses: str = "either"
    pinned: str | None = None
    assumptions: list[str] = field(default_factory=list)


def _call_arity(fn: Callable[..., Any], *args: Any) -> Any:
    try:
        params = list(inspect.signature(fn).parameters.values())
        if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
            return fn(*args)
        n = sum(
            1
            for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )
        return fn(*args[:n])
    except (TypeError, ValueError):
        return fn(*args)


def _first_bad(post: Any, before: Any, after: Any, param: Any) -> str | None:
    if post is None:
        return None
    clauses = post if isinstance(post, (list, tuple)) else [post]
    for clause in clauses:
        try:
            res = (
                _call_arity(clause, before, after, param)
                if param is not _UNSET
                else _call_arity(clause, before, after)
            )
            bad = _verdict(res)
        except Exception as exc:  # noqa: BLE001 — user postcondition may raise any exception
            bad = f"it threw: {exc}"
        if bad:
            return bad
    return None


def _inv_bad(inv: Invariant, state: Any) -> str | None:
    try:
        return _verdict(inv.holds(state))
    except Exception as exc:  # noqa: BLE001 — user invariant may raise any exception
        return f"it threw: {exc}"


def _validate_model(model: Model) -> list[str]:
    problems: list[str] = []
    if model.refuses not in REFUSALS:
        problems.append(f"model.refuses must be in {REFUSALS}, got {_say(model.refuses)}")
    if model.pinned is not None and not _reasoned(model.pinned):
        problems.append("model.pinned must be a reasoned sentence (>=12 chars)")
    for a in model.actions:
        if a.refuses not in (None, True, False, *REFUSALS):
            problems.append(f"{a.name}: invalid refuses {_say(a.refuses)}")
        if a.leaves_out is not None and not _reasoned(a.leaves_out):
            problems.append(f"{a.name}: leaves_out must be a reasoned sentence")
        if a.pinned is not None and not _reasoned(a.pinned):
            problems.append(f"{a.name}: pinned must be a reasoned sentence")
        if not isinstance(a.free, dict) or not all(_reasoned(v) for v in a.free.values()):
            problems.append(f"{a.name}: free must map field -> reasoned sentence")
    return problems


class _Run:
    """Mutable exploration state for one ``check_model`` invocation."""

    def __init__(self, model: Model, max_states: int, max_depth: int | None, max_pins: int, max_off: int) -> None:
        self.model = model
        self.max_states = max_states
        self.max_depth = max_depth
        self.max_pins = max_pins
        self.max_off = max_off
        self.keys: list[str] = []
        self.states: list[Any] = []
        self.depths: list[int] = []
        self.out: list[list[tuple[str, int]]] = []
        self.parent: list[tuple[int, str] | None] = []
        self.off: list[bool] = []
        self.seen: dict[str, int] = {}
        self.truncated = False
        self.stopped_by: set[str] = set()
        self.off_count = 0
        self.transitions = 0
        self.results: dict[str, dict[str, Any]] = {}
        self.fired: set[str] = set()
        self.tried: dict[str, dict[str, dict[str, Any]]] = {}
        self.kept: dict[str, dict[str, Any]] = {}
        self.fielded = False

    def register(self, name: str) -> dict[str, Any]:
        return self.results.setdefault(
            name, {"ok": True, "more": 0, "count": 0, "labels": [], "message": None, "note": None}
        )

    def path_to(self, idx: int) -> list[str]:
        labels: list[str] = []
        at: int | None = idx
        while at is not None and (step := self.parent[at]) is not None:
            p_idx, lbl = step
            labels.append(lbl)
            at = p_idx
        labels.reverse()
        return labels

    def fail(self, name: str, message: str, at: int | None, extra: str | None = None) -> None:
        entry = self.register(name)
        if not entry["ok"]:
            entry["more"] += 1
            return
        entry["ok"] = False
        entry["message"] = message
        entry["labels"] = [] if at is None else [*self.path_to(at), *([extra] if extra else [])]

    def discover(self, state: Any, frm: int | None, label: str | None) -> int:
        key = _canon(state)
        if key in self.seen:
            return self.seen[key]
        outside = (isinstance(label, str) and label.startswith("!")) or (frm is not None and self.off[frm])
        if outside and self.off_count >= self.max_off:
            self.truncated = True
            self.stopped_by.add("off-model")
            return -1
        if len(self.states) >= self.max_states:
            self.truncated = True
            self.stopped_by.add("states")
            return -1
        idx = len(self.states)
        self.seen[key] = idx
        self.keys.append(key)
        self.states.append(state)
        self.depths.append(0 if frm is None else self.depths[frm] + 1)
        self.out.append([])
        self.off.append(outside)
        if outside:
            self.off_count += 1
        self.parent.append(None if frm is None else (frm, label or ""))
        return idx

    def is_state(self, val: Any) -> bool:
        return val is not None and (not self.fielded or isinstance(val, dict))

    def refusal_of(self, act: Action) -> str:
        style = self.model.refuses if act.refuses is None else act.refuses
        return "either" if style is True else str(style)

    def label_of(self, act: Action, param: Any) -> str:
        return act.name if param is _UNSET else f"{act.name}({json.dumps(param, sort_keys=True)})"

    def note_tried(self, act: Action, param: Any, allowed: bool, live: bool) -> None:
        book = self.tried.setdefault(act.name, {})
        row = book.setdefault(_canon(param), {"value": param, "allowed": False, "refused": False, "live": False})
        if allowed:
            row["allowed"] = True
        elif live:
            row["refused"] = True
        if live:
            row["live"] = True

    def keep(self, act: Action, at: int, param: Any, nxt: Any) -> None:
        if not self.fielded:
            return
        book = self.kept.setdefault(act.name, {"total": 0, "list": []})
        book["total"] += 1
        if len(book["list"]) < self.max_pins:
            book["list"].append((at, param, nxt))


def _check_pure(run: _Run, idx: int, lbl: str, suffix: str = "") -> Any:
    if _canon(run.states[idx]) != run.keys[idx]:
        run.fail("pure", f"{lbl} mutated its input state{suffix}", idx, lbl)
        run.states[idx] = json.loads(run.keys[idx])
    return run.states[idx]


def _step_allowed(run: _Run, idx: int, act: Action, param: Any, lbl: str) -> None:
    state = run.states[idx]
    try:
        nxt = _call_arity(act.apply, state, param) if param is not _UNSET else _call_arity(act.apply, state)
    except Exception as exc:  # noqa: BLE001 — user apply may refuse with any exception
        run.fail(f"guard:{act.name}", f"model allows {lbl} but code refused: {exc}", idx, lbl)
        return
    run.fired.add(act.name)
    if not run.is_state(nxt):
        run.fail(f"post:{act.name}", f"{lbl} returned {_say(nxt)}, not a state", idx, lbl)
        return
    run.register(f"guard:{act.name}")["count"] += 1
    state = _check_pure(run, idx, lbl)
    post = run.register(f"post:{act.name}")
    post["count"] += 1
    bad = _first_bad(act.post, state, nxt, param)
    if bad:
        run.fail(f"post:{act.name}", bad, idx, lbl)
    target = run.discover(nxt, idx, lbl)
    run.transitions += 1
    if target != -1:
        run.out[idx].append((lbl, target))
    if not run.off[idx]:
        run.keep(act, idx, param, nxt)


def _step_refused(run: _Run, idx: int, act: Action, param: Any, lbl: str) -> None:
    style = run.refusal_of(act)
    state = run.states[idx]
    raised, applied = False, None
    try:
        applied = _call_arity(act.apply, state, param) if param is not _UNSET else _call_arity(act.apply, state)
    except Exception:  # noqa: BLE001 — any exception counts as a refusal
        raised = True
    _check_pure(run, idx, lbl, " while refusing")
    guard = run.register(f"guard:{act.name}")
    if raised:
        if style == "unchanged":
            run.fail(f"guard:{act.name}", f"model forbids {lbl} (expect unchanged), code raised", idx, lbl)
        else:
            guard["count"] += 1
        return
    if not run.is_state(applied):
        run.fail(f"guard:{act.name}", f"model forbids {lbl}, code returned non-state {_say(applied)}", idx, lbl)
        return
    if _canon(applied) == run.keys[idx]:
        if style == "throw":
            run.fail(f"guard:{act.name}", f"model forbids {lbl} (expect throw), code returned unchanged", idx, lbl)
        else:
            guard["count"] += 1
        return
    run.fail(f"guard:{act.name}", f"model forbids {lbl}, code accepted -> {_say(applied)}", idx, lbl)
    target = run.discover(applied, idx, "!" + lbl)
    run.transitions += 1
    if target != -1:
        run.out[idx].append(("!" + lbl, target))


def _explore_bfs(run: _Run) -> None:
    i = 0
    while i < len(run.states):
        for inv in run.model.invariants:
            entry = run.register(f"inv:{inv.name}")
            entry["count"] += 1
            bad = _inv_bad(inv, run.states[i])
            if bad:
                run.fail(f"inv:{inv.name}", bad, i)
        if run.max_depth is not None and run.depths[i] >= run.max_depth:
            run.truncated = True
            run.stopped_by.add("depth")
            i += 1
            continue
        enabled = 0
        for act in run.model.actions:
            plist = act.params(run.states[i]) if act.params is not None else [_UNSET]
            answers = [
                bool(_call_arity(act.pre, run.states[i], p) if p is not _UNSET else _call_arity(act.pre, run.states[i]))
                for p in plist
            ]
            live = any(answers)
            for param, allowed in zip(plist, answers):
                lbl = run.label_of(act, param)
                if act.params is not None and not run.off[i]:
                    run.note_tried(act, param, allowed, live)
                if allowed:
                    enabled += 1
                    _step_allowed(run, i, act, param, lbl)
                elif act.refuses is not False:
                    _step_refused(run, i, act, param, lbl)
        if enabled == 0 and not bool(run.model.terminal(run.states[i])):
            run.fail("deadlock", "no step enabled and state is not terminal", i)
        i += 1


def _describe_check(name: str, entry: dict[str, Any], run: _Run, level: str) -> str:
    if not entry["ok"]:
        trace = f" Steps: {', '.join(entry['labels'])}." if entry["labels"] else ""
        more = f" (+{entry['more']} more)" if entry["more"] else ""
        return f"{entry['message']}{more}.{trace}"
    if name.startswith("inv:"):
        return f"{entry['count']} states checked, {level}"
    if name.startswith("guard:"):
        return f"{entry['count']} cases match, {level}"
    if name.startswith("post:"):
        return f"{entry['count']} transitions checked, {level}"
    if name.startswith(("values:", "pinned:")):
        return str(entry["note"] or "ok")
    if name == "pure":
        return "no apply mutated input"
    if name == "deadlock":
        return f"every state has step or is terminal, {level}"
    if name == "coverage":
        return f"{len(run.fired)}/{len(run.model.actions)} actions fired, {level}"
    return f"holds from {entry['count']} states, exhaustive" if name.startswith("live:") else "ok"


def check_model(
    model: Model,
    *,
    max_states: int = 10_000,
    max_depth: int | None = None,
    max_pins: int = 2_000,
    max_off_model: int = 2_000,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    problems = _validate_model(model)
    if problems:
        raise ValueError("Invalid model:\n  " + "\n  ".join(problems))
    run = _Run(model, max_states, max_depth, max_pins, max_off_model)
    initial = model.init()
    starts = initial if isinstance(initial, list) else [initial]
    for s in starts:
        run.discover(s, None, None)
    run.fielded = all(isinstance(s, dict) for s in starts)
    for inv in model.invariants:
        run.register(f"inv:{inv.name}")
    for act in model.actions:
        run.register(f"guard:{act.name}")
        run.register(f"post:{act.name}")
        if run.fielded:
            run.register(f"pinned:{act.name}")
        if act.params is not None:
            run.register(f"values:{act.name}")
    for fixed in ("pure", "deadlock", "coverage"):
        run.register(fixed)
    _explore_bfs(run)
    exhaustive = not run.truncated
    never = [a.name for a in model.actions if a.name not in run.fired and not a.optional]
    if never and exhaustive:
        run.fail("coverage", f"never fired: {', '.join(never)}", None)
    for act in model.actions:
        if act.params is not None:
            _checks.check_values(run, act, _say)
    if run.fielded:
        _checks.check_pinned_all(run, _canon, _say, _first_bad, _inv_bad)
    _checks.check_liveness_all(run, exhaustive, _say)
    level = "exhaustive" if exhaustive else "bounded"
    checks = [{"name": k, "ok": e["ok"], "detail": _describe_check(k, e, run, level)} for k, e in run.results.items()]
    return {
        "model": model.name,
        "engine": ENGINE_VERSION,
        "ok": all(c["ok"] for c in checks),
        "exhaustive": exhaustive,
        "stopped_by": sorted(run.stopped_by),
        "states": len(run.states),
        "transitions": run.transitions,
        "depth": max(run.depths, default=0),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "checks": checks,
    }


def format_report(res: dict[str, Any]) -> str:
    mode = "EXHAUSTIVE" if res["exhaustive"] else f"BOUNDED: {','.join(res['stopped_by'])}"
    lines = [
        f"Model {res['model']}. {res['states']} states, {res['transitions']} transitions, "
        f"depth {res['depth']}, {res['elapsed_ms']} ms ({mode})."
    ]
    lines.extend(f"  {'PASS' if c['ok'] else 'FAIL'}  {c['name']}. {c['detail']}" for c in res["checks"])
    return "\n".join(lines)


def _self_test() -> int:
    def pay(o: dict[str, Any], amt: Any) -> dict[str, Any]:
        if o["status"] != "open" or not isinstance(amt, int) or isinstance(amt, bool) or amt <= 0 or o["paid"] + amt > o["total"]:
            raise ValueError("bad pay")
        paid = o["paid"] + amt
        return {**o, "paid": paid, "status": "paid" if paid == o["total"] else "open"}

    def settled(s: dict[str, Any]) -> bool:
        return s["status"] == "delivered" or (s["status"] == "cancelled" and s["refunded"] == s["paid"])
    model = Model(
        name="order-self-test",
        init=lambda: {"total": 3, "paid": 0, "refunded": 0, "status": "open"},
        terminal=settled,
        refuses="throw",
        actions=[
            Action(
                name="pay",
                params=lambda _s: [-1, 0, 0.5, 1, 1.5, 2, 3, 4],
                pre=lambda s, a: s["status"] == "open" and isinstance(a, int) and not isinstance(a, bool) and a > 0 and s["paid"] + a <= s["total"],
                apply=pay,
                post=[
                    lambda b, a, amt: a["paid"] == b["paid"] + amt,
                    lambda b, a, _amt: a["status"] == ("paid" if a["paid"] == a["total"] else "open"),
                ],
            ),
            Action(name="cancel", pre=lambda s: s["status"] in ("open", "paid"), apply=lambda s: {**s, "status": "cancelled"} if s["status"] in ("open", "paid") else (_ for _ in ()).throw(ValueError("no")), post=lambda b, a: a["status"] == "cancelled"),
            Action(name="refund", pre=lambda s: s["status"] == "cancelled" and s["refunded"] < s["paid"], apply=lambda s: {**s, "refunded": s["paid"]} if s["status"] == "cancelled" and s["refunded"] < s["paid"] else (_ for _ in ()).throw(ValueError("no")), post=lambda b, a: a["refunded"] == b["paid"]),
            Action(name="ship", pre=lambda s: s["status"] == "paid", apply=lambda s: {**s, "status": "shipped"} if s["status"] == "paid" else (_ for _ in ()).throw(ValueError("no")), post=lambda b, a: a["status"] == "shipped"),
            Action(name="deliver", pre=lambda s: s["status"] == "shipped", apply=lambda s: {**s, "status": "delivered"} if s["status"] == "shipped" else (_ for _ in ()).throw(ValueError("no")), post=lambda b, a: a["status"] == "delivered"),
        ],
        invariants=[
            Invariant("bounds", lambda s: 0 <= s["refunded"] <= s["paid"] <= s["total"]),
            Invariant("shipped-paid", lambda s: s["status"] not in ("shipped", "delivered") or s["paid"] == s["total"]),
        ],
        liveness=[Liveness("settles", lambda s: s["paid"] > 0 or s["status"] != "open", settled)],
    )
    res = check_model(model)
    assert res["ok"] and res["exhaustive"] and res["states"] == 13, format_report(res)
    print(f"self-test OK ({res['states']} states, {res['transitions']} transitions, {res['elapsed_ms']} ms)")
    return 0


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        raise SystemExit(_self_test())
    print(__doc__ or "")
