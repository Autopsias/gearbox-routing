#!/usr/bin/env python3
"""Read and verify a pinned model-eval bundle for /routing-update without writing.

Strictly read-only dry-run reader: validates the vendored bundle against
Gearbox's independent SHA-256 pin, exercises the real EVCC scorecard parser
(`retro_signals.evcc_canary_candidates`), and reports current `model-routing.yaml`
state alongside verified bundle provenance. Never edits `model-routing.yaml`
or any routing ledger.

Usage:
  read_modeval_bundle.py [--bundle PATH] [--pin PATH] [--scorecard NAME]
                         [--ssot PATH] [--as-of ISO8601] [--max-age-days N]
                         [--dry-run]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RETRO_SCRIPTS = str(_REPO_ROOT / "skills" / "routing-retro" / "scripts")
if _RETRO_SCRIPTS not in sys.path:
    sys.path.insert(0, _RETRO_SCRIPTS)

import aggregate_outcomes as ao  # noqa: E402
import modeval_bundle as mb  # noqa: E402
import retro_signals  # noqa: E402


def _read_ssot_snapshot(ssot_path: Path) -> dict[str, Any]:
    raw = ssot_path.read_bytes()
    text = raw.decode("utf-8")
    provider = ao.active_provider(text)
    return {
        "path": str(ssot_path),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "version": ao.ssot_version(text),
        "value_epoch": ao.ssot_value_epoch(text),
        "active_provider": provider,
        "class_defaults": ao.class_defaults_from_ssot(ssot_path, provider),
    }


def assess_bundle(
    *,
    bundle_path: str | Path | None = None,
    pin_path: str | Path | None = None,
    scorecard_name: str | None = None,
    ssot_path: str | Path | None = None,
    as_of: str | None = None,
    max_age_days: int | None = None,
) -> tuple[dict[str, Any], int]:
    """Validate the pinned bundle and pair it with a read-only SSOT snapshot."""
    resolved_ssot = Path(ssot_path) if ssot_path else _REPO_ROOT / "model-routing.yaml"
    ssot_info = _read_ssot_snapshot(resolved_ssot)
    try:
        clock = mb.parse_as_of(as_of)
    except ValueError as exc:
        return {
            "ok": False,
            "dry_run": True,
            "policy_mutated": False,
            "error": f"invalid --as-of timestamp: {exc}",
            "bundle_error": {"code": "invalid_clock", "message": str(exc)},
            "ssot": ssot_info,
            "evcc_canary_candidates": [],
        }, 1

    try:
        loaded = mb.load_verified_bundle(
            bundle_path,
            pin_path=pin_path,
            scorecard_name=scorecard_name,
            now=clock,
            max_age_days=max_age_days,
            require_pin=True,
        )
    except mb.BundleValidationError as exc:
        return {
            "ok": False,
            "dry_run": True,
            "policy_mutated": False,
            "error": f"modeval bundle rejected [{exc.code}]: {exc}",
            "bundle_error": {"code": exc.code, "message": str(exc)},
            "ssot": ssot_info,
            "evcc_canary_candidates": [],
        }, 1

    evcc_candidates = retro_signals.evcc_canary_candidates(loaded["scorecard"])
    bundle_meta = {k: v for k, v in loaded.items() if k not in ("scorecard", "scorecards")}
    recommendations = loaded["scorecard"].get("recommendations")
    return {
        "ok": True,
        "dry_run": True,
        "policy_mutated": False,
        "ssot": ssot_info,
        "bundle": bundle_meta,
        "evcc_canary_candidates": evcc_candidates,
        "pareto_frontier": loaded["scorecard"].get("pareto_frontier", []),
        "recommendations_present": isinstance(recommendations, dict),
    }, 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bundle", default=None, help="path to pinned modeval bundle dir or manifest (default: pin bundle_path)")
    ap.add_argument("--pin", default=None, help="path to independent SHA-256 pin JSON (default: docs/modeval-bundle-pin.json)")
    ap.add_argument("--scorecard", default=None, help="scorecard filename or path inside bundle (default: manifest primary_scorecard)")
    ap.add_argument("--ssot", default=None, help="path to model-routing.yaml (default: repo root model-routing.yaml)")
    ap.add_argument("--as-of", default=None, help="ISO-8601 UTC timestamp for freshness evaluation")
    ap.add_argument("--max-age-days", type=int, default=None, help="tighten maximum bundle age in days (cannot exceed pinned limit)")
    ap.add_argument("--dry-run", action="store_true", help="non-writing dry-run assessment (default; reader never writes)")
    args = ap.parse_args(argv)

    payload, rc = assess_bundle(
        bundle_path=args.bundle,
        pin_path=args.pin,
        scorecard_name=args.scorecard,
        ssot_path=args.ssot,
        as_of=args.as_of,
        max_age_days=args.max_age_days,
    )
    json.dump(payload, sys.stdout, indent=2)
    print()
    return rc


if __name__ == "__main__":
    sys.exit(main())
