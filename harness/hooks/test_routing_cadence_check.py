#!/usr/bin/env python3
"""Self-check for routing-cadence-check.py.

Plant/allow-control pairs: growth-over-threshold fires, growth-under stays
silent, truncation fires, zero mean_record_size stays silent even with
growth. Run directly: `python3 hooks/test_routing_cadence_check.py`.
"""

from __future__ import annotations

import importlib.util
import io
import json
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "routing-cadence-check.py"


def load():
    spec = importlib.util.spec_from_file_location("routing_cadence_check_test_target", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def mod_const(name):
    return getattr(load(), name)


def _silence_extra(mod, tmp):
    absent = str(tmp / "absent")
    mod.DECAY_RESULTS_DIR = absent
    mod.HARNESS_REVIEW_DIR = absent
    mod.ALWAYS_LOADED_ROOT = absent


def run_with(tmp, ledger_bytes, stamp):
    mod = load()
    ledger = tmp / "outcomes.ndjson"
    stamp_path = tmp / ".last-aggregated"
    ledger.write_bytes(b"x" * ledger_bytes)
    stamp_path.write_text(json.dumps(stamp))
    mod.LEDGER = str(ledger)
    mod.STAMP = str(stamp_path)
    mod.REVIEW_STAMP = mod.REVIEW_NOTES = str(tmp / "absent")  # review reminder silent here
    _silence_extra(mod, tmp)
    buf = io.StringIO()
    with redirect_stdout(buf):
        mod.main()
    return buf.getvalue().strip()


def run_review(tmp, stamp_age_days, notes_exist):
    import os
    import time
    mod = load()
    mod.LEDGER = mod.STAMP = str(tmp / "absent-ledger")
    mod.REVIEW_STAMP = str(tmp / "review-stamp")
    mod.REVIEW_NOTES = str(tmp / "notes.md")
    _silence_extra(mod, tmp)
    for p in (mod.REVIEW_STAMP, mod.REVIEW_NOTES):
        if os.path.exists(p):
            os.remove(p)
    if notes_exist:
        Path(mod.REVIEW_NOTES).write_text("x")
    if stamp_age_days is not None:
        Path(mod.REVIEW_STAMP).write_text("x")
        t = time.time() - stamp_age_days * 86400
        os.utime(mod.REVIEW_STAMP, (t, t))
    buf = io.StringIO()
    with redirect_stdout(buf):
        mod.main()
    return buf.getvalue().strip()


def check_decay_and_cleanup():
    """Plant/allow-control checks for decay (>90d), harness cleanup (>90d), and byte budget (>25,200 B)."""
    import datetime
    today = datetime.date(2026, 12, 6)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        mod = load()
        mod.LEDGER = mod.STAMP = mod.REVIEW_STAMP = mod.REVIEW_NOTES = str(tmp / "absent")
        decay_dir, harness_dir, al_root = tmp / "decay", tmp / "harness", tmp / "al"
        (al_root / "rules").mkdir(parents=True)
        (al_root / "output-styles").mkdir(parents=True)
        mod.DECAY_RESULTS_DIR = str(decay_dir)
        mod.HARNESS_REVIEW_DIR = str(harness_dir)
        mod.ALWAYS_LOADED_ROOT = str(al_root)

        def run_dc():
            buf = io.StringIO()
            with redirect_stdout(buf):
                mod.decay_and_cleanup_reminder(today=today)
                mod._flush()
            return buf.getvalue().strip()

        old_rr = decay_dir / "2026-08-12" / "RETIRED-RULES.md"
        old_rr.parent.mkdir(parents=True)
        old_rr.write_text("# retired\n")
        assert "last instruction-decay pass: 116 days ago" in run_dc()

        fresh_rr = decay_dir / "2026-09-08" / "RETIRED-RULES.md"
        fresh_rr.parent.mkdir(parents=True)
        fresh_rr.write_text("# retired\n")
        assert run_dc() == "", "90d-or-newer decay pass must stay silent"

        old_pkt = harness_dir / "2026-09-06" / "packet" / "YOUR-AI-SETUP.html"
        old_pkt.parent.mkdir(parents=True)
        old_pkt.write_text("<html/>")
        assert "last harness cleanup review: 91 days ago" in run_dc()
        fresh_pkt = harness_dir / "2026-09-07" / "packet" / "YOUR-AI-SETUP.html"
        fresh_pkt.parent.mkdir(parents=True)
        fresh_pkt.write_text("<html/>")
        assert run_dc() == "", "90d harness review must stay silent"

        (al_root / "CLAUDE.md").write_bytes(b"a" * 20000)
        (al_root / "rules" / "global.md").write_bytes(b"b" * 3200)
        (al_root / "rules" / "scoped.md").write_bytes(b"---\npaths: src/**\n---\n" + b"s" * 9000)
        (al_root / "output-styles" / "user.md").write_bytes(b"c" * 2000)
        assert run_dc() == "", "25,200 B with path-scoped rule excluded must stay silent"

        (al_root / "output-styles" / "user.md").write_bytes(b"c" * 2001)
        assert "always-loaded instructions at 25201/28000 B (90%)" in run_dc()


def check_new_model():
    """The hook reads the real model-routing.yaml: known ids stay silent, an unknown Claude id gives one line."""
    mod = load()
    for raw, fires in (('{"model": "claude-opus-99"}', True), ('{"model": "claude-opus-99[1m]"}', True),
                       ('{"model": "claude-opus-5-5"}', False), ('{"model": "claude-opus-5-5[1m]"}', False),
                       ('{"model": "glm-5.4"}', False), ('{"model": 7}', False), ("[]", False), ("not json", False), ("", False)):
        mod._MESSAGES[:] = []
        mod.new_model_line(raw)
        assert len(mod._MESSAGES) == fires, (raw, mod._MESSAGES)


def main():
    check_new_model()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        assert run_review(tmp, 5, True) == "", "fresh stamp must be silent"
        out = run_review(tmp, 40, True)
        assert json.loads(out)["systemMessage"].count("last whole-history review: 40 days ago") == 1, out
        assert json.loads(out)["systemMessage"].endswith("/myusage-self-assessment")
        assert "never recorded" in run_review(tmp, None, True)
        assert run_review(tmp, None, False) == "", "no stamp and no notes must be silent"

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        # PLANT: growth >= 30 * mean_record_size fires.
        out = run_with(tmp, 1000 + 30 * 50, {"offset": 1000, "mean_record_size": 50})
        assert "roughly 30+" in out, f"expected fire, got: {out!r}"

        # ALLOW: growth just under threshold stays silent.
        out = run_with(tmp, 1000 + 29 * 50, {"offset": 1000, "mean_record_size": 50})
        assert out == "", f"expected silence, got: {out!r}"

        # PLANT: ledger smaller than stamped offset -> truncation warning.
        out = run_with(tmp, 500, {"offset": 1000, "mean_record_size": 50})
        assert "truncated" in out, f"expected truncation warning, got: {out!r}"

        # PLANT: the SEEDED stamp is exactly
        # {"offset": 0, ..., "mean_record_size": 0}, and returning early on that
        # made the nudge unfireable — only /routing-retro writes a real mean, and
        # this nudge is what prompts /routing-retro. A bootstrap deadlock. With no
        # mean the hook now sizes the threshold from BOOTSTRAP_RECORD_SIZE.
        seeded = {"offset": 0, "size": 0, "mtime": 0, "mean_record_size": 0}
        big = 30 * mod_const("BOOTSTRAP_RECORD_SIZE")
        out = run_with(tmp, big, seeded)
        assert "roughly 30+" in out, f"expected the bootstrap fire, got: {out!r}"
        assert "estimated" in out, "an estimated threshold must say so"

        # ALLOW CONTROL: one byte under the same bootstrap threshold stays silent,
        # so the fire above is not simply "always fires".
        out = run_with(tmp, big - 1, seeded)
        assert out == "", f"expected silence just under bootstrap, got: {out!r}"

        # ...and a stamp WITH a real mean is not described as estimated.
        out = run_with(tmp, 1000 + 30 * 50, {"offset": 1000, "mean_record_size": 50})
        assert "estimated" not in out, out

        # ALLOW: exactly at offset (no growth) -> silent.
        out = run_with(tmp, 1000, {"offset": 1000, "mean_record_size": 50})
        assert out == "", f"expected silence at zero growth, got: {out!r}"

    check_decay_and_cleanup()
    print("routing-cadence-check: all checks passed")


if __name__ == "__main__":
    main()
