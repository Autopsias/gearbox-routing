"""Unit tests for skills/state-machine-audit/scripts/property_checker.py."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import property_checker as pc


def _cancel(o: dict[str, Any]) -> dict[str, Any]:
    if o["status"] not in ("open", "paid"):
        raise ValueError("cannot cancel")
    return {**o, "status": "cancelled"}


def _refund(o: dict[str, Any]) -> dict[str, Any]:
    if o["status"] != "cancelled" or o["refunded"] >= o["paid"]:
        raise ValueError("nothing to refund")
    return {**o, "refunded": o["paid"]}


def _ship(o: dict[str, Any]) -> dict[str, Any]:
    if o["status"] != "paid":
        raise ValueError("not paid")
    return {**o, "status": "shipped"}


def _deliver(o: dict[str, Any]) -> dict[str, Any]:
    if o["status"] != "shipped":
        raise ValueError("not shipped")
    return {**o, "status": "delivered"}


def _make_pay(*, allow_fraction: bool, mutate_input: bool) -> Any:
    def pay(o: dict[str, Any], amt: Any) -> dict[str, Any]:
        if o["status"] != "open":
            raise ValueError("not open")
        if isinstance(amt, bool) or not isinstance(amt, (int, float)) or amt <= 0:
            raise ValueError("positive required")
        if not allow_fraction and not isinstance(amt, int):
            raise ValueError("integer required")
        if o["paid"] + amt > o["total"]:
            raise ValueError("overpay")
        if mutate_input:
            o["paid"] += amt
            return o
        paid = o["paid"] + amt
        return {**o, "paid": paid, "status": "paid" if paid == o["total"] else "open"}

    return pay


def _order_model(
    *,
    allow_fraction: bool = False,
    drop_status_post: bool = False,
    drop_fraction_param: bool = False,
    mutate_input: bool = False,
    deadlock_shipped: bool = False,
) -> pc.Model:
    pay = _make_pay(allow_fraction=allow_fraction, mutate_input=mutate_input)
    pay_post: list[Callable[..., Any]] = [lambda b, a, amt: a["paid"] == b["paid"] + amt]
    if not drop_status_post:
        pay_post.append(lambda b, a, amt: a["status"] == ("paid" if a["paid"] == a["total"] else "open"))
    params: list[int | float] = [-1, 0, 1, 2, 3, 4] if drop_fraction_param else [-1, 0, 0.5, 1, 1.5, 2, 3, 4]
    def settled(s: dict[str, Any]) -> bool:
        return s["status"] == "delivered" or (s["status"] == "cancelled" and s["refunded"] == s["paid"])
    actions: list[pc.Action] = [
        pc.Action(
            name="pay",
            params=lambda _s: params,
            pre=lambda s, amt: s["status"] == "open" and isinstance(amt, int) and not isinstance(amt, bool) and amt > 0 and s["paid"] + amt <= s["total"],
            apply=pay,
            post=pay_post,
        ),
        pc.Action(name="cancel", pre=lambda s: s["status"] in ("open", "paid"), apply=_cancel, post=lambda b, a: a["status"] == "cancelled"),
        pc.Action(name="refund", pre=lambda s: s["status"] == "cancelled" and s["refunded"] < s["paid"], apply=_refund, post=lambda b, a: a["refunded"] == b["paid"]),
        pc.Action(name="ship", pre=lambda s: s["status"] == "paid", apply=_ship, post=lambda b, a: a["status"] == "shipped"),
    ]
    if not deadlock_shipped:
        actions.append(pc.Action(name="deliver", pre=lambda s: s["status"] == "shipped", apply=_deliver, post=lambda b, a: a["status"] == "delivered"))
    return pc.Model(
        name="order",
        init=lambda: {"total": 3, "paid": 0, "refunded": 0, "status": "open"},
        terminal=settled,
        refuses="throw",
        actions=actions,
        invariants=[
            pc.Invariant("bounds", lambda s: 0 <= s["refunded"] <= s["paid"] <= s["total"]),
            pc.Invariant("shipped-paid", lambda s: s["status"] not in ("shipped", "delivered") or s["paid"] == s["total"]),
        ],
        liveness=[pc.Liveness("settles", lambda s: s["paid"] > 0 or s["status"] != "open", settled)],
    )


def _by_name(res: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in res["checks"]}


def test_clean_order_exhaustive_13_states() -> None:
    res = pc.check_model(_order_model())
    assert res["ok"] is True
    assert res["exhaustive"] is True
    assert res["states"] == 13
    assert res["transitions"] == 15


def test_planted_fraction_guard_removal_caught_with_shortest_trace() -> None:
    res = pc.check_model(_order_model(allow_fraction=True))
    checks = _by_name(res)
    assert not res["ok"]
    assert not checks["guard:pay"]["ok"]
    assert "Steps: pay(0.5)." in checks["guard:pay"]["detail"]


def test_pinned_catches_unpinned_postcondition_field() -> None:
    res = pc.check_model(_order_model(drop_status_post=True))
    checks = _by_name(res)
    assert not checks["pinned:pay"]["ok"]
    assert "status" in checks["pinned:pay"]["detail"]


def test_values_catches_missing_fraction_boundary_param() -> None:
    res = pc.check_model(_order_model(drop_fraction_param=True))
    checks = _by_name(res)
    assert not checks["values:pay"]["ok"]
    assert "fraction" in checks["values:pay"]["detail"]


def test_pure_catches_in_place_input_mutation() -> None:
    res = pc.check_model(_order_model(mutate_input=True))
    checks = _by_name(res)
    assert not checks["pure"]["ok"]


def test_deadlock_and_liveness_catch_trapped_state() -> None:
    res = pc.check_model(_order_model(deadlock_shipped=True))
    checks = _by_name(res)
    assert not checks["deadlock"]["ok"]
    assert not checks["live:settles"]["ok"]
    assert "ship" in checks["live:settles"]["detail"]


def test_bounded_mode_marks_liveness_undecided() -> None:
    res = pc.check_model(_order_model(), max_states=4)
    checks = _by_name(res)
    assert res["exhaustive"] is False
    assert "states" in res["stopped_by"]
    assert not checks["live:settles"]["ok"]
    assert "not decided" in checks["live:settles"]["detail"]


def test_invalid_opt_out_sentence_raises_value_error() -> None:
    bad = pc.Model(name="bad", init=lambda: {"x": 0}, actions=[], pinned="short")
    with pytest.raises(ValueError, match="reasoned sentence"):
        pc.check_model(bad)


def test_real_land_phase2_streak_ok_exhaustive() -> None:
    """End-to-end exhaustive check against real ``land_phase2.streak_ok``."""
    from datetime import UTC, datetime, timedelta

    pe_scripts = Path(__file__).resolve().parents[2] / "plan-execute" / "scripts"
    sys.path.insert(0, str(pe_scripts))
    import land_phase2 as lp2

    t0 = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

    def apply_carry(s: dict[str, Any], age_hours: Any) -> dict[str, Any]:
        if s["done"] or isinstance(age_hours, bool) or not isinstance(age_hours, (int, float)):
            raise ValueError("refused")
        st_in = {
            "carry_streaks": {
                "ci": {"streak": s["streak"], "last_run_pass_at": (t0 - timedelta(hours=float(age_hours))).isoformat()}
            }
        }
        ok, why = lp2.streak_ok(st_in, "ci", now=t0)
        if not ok:
            raise ValueError(why or "refused")
        return {"streak": s["streak"] + 1, "last_age": age_hours, "done": False}

    def apply_real_pass(s: dict[str, Any]) -> dict[str, Any]:
        if s["done"]:
            raise ValueError("already done")
        return {"streak": 0, "last_age": 0, "done": True}

    model = pc.Model(
        name="land_phase2_streak_ok",
        refuses="throw",
        init=lambda: {"streak": 0, "last_age": 0, "done": False},
        terminal=lambda s: s["done"],
        actions=[
            pc.Action(
                name="carry",
                params=lambda _s: [-1, 0, 0.5, 24, 24.5, 25],
                pre=lambda s, h: not s["done"] and s["streak"] < 4 and 0 <= h <= 24,
                apply=apply_carry,
                post=[lambda b, a, h: a["streak"] == b["streak"] + 1, lambda b, a, h: a["last_age"] == h],
            ),
            pc.Action(
                name="real_pass",
                pre=lambda s: not s["done"],
                apply=apply_real_pass,
                post=[lambda b, a: a["streak"] == 0, lambda b, a: a["last_age"] == 0, lambda b, a: a["done"] is True],
            ),
        ],
        invariants=[pc.Invariant("streak-capped-at-4", lambda s: 0 <= s["streak"] <= 4)],
        liveness=[pc.Liveness("reaches-real-pass", lambda s: not s["done"], lambda s: s["done"])],
    )
    res = pc.check_model(model)
    assert res["ok"] and res["exhaustive"], pc.format_report(res)
