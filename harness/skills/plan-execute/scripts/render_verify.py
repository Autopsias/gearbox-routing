"""PS-01 — SECONDARY, best-effort visual DONE-gate.

Headless-Chrome ``--dump-dom`` of PLAN.html, checking the in-page
layout-audit banner (``#layout-audit-banner``, an isolated try/catch-wrapped
``<script data-layout-audit>`` already baked into the dashboard template) for
a real post-render finding — horizontal overflow / clipped text that a static
lint cannot see.

This is deliberately SEPARATE from ``structural_gate.py``'s PRIMARY gate:

  * PRIMARY (structural_gate.py) is browser-free and ALWAYS enforced.
  * SECONDARY (this module) needs a real browser. When one isn't available
    the result is an explicit ``"unavailable"`` status — never silently
    treated as a pass, and never allowed to hard-strand a session that has
    already cleared the primary gate (an environment with no Chrome must
    still be able to finish a plan).

Only a CONFIRMED finding (banner rendered visible after JS ran) is blocking.
"""

import re
import shutil
import os
import subprocess
from pathlib import Path

import proc_group as pg

SKIP_ENV = "PLAN_EXECUTE_SKIP_BROWSER_CHECKS"

_CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
]


def _find_chrome():
    for c in _CHROME_CANDIDATES:
        if c.startswith("/"):
            if Path(c).exists():
                return c
        else:
            found = shutil.which(c)
            if found:
                return found
    return None


def check(plan_dir, timeout=20):
    """Returns a dict with ``status`` in:
    ``confirmed`` (rendered clean), ``failed`` (banner visible — real
    layout finding), ``not_applicable`` (template has no banner element),
    ``unavailable`` (no headless Chrome on this host)."""
    html_path = Path(plan_dir) / "PLAN.html"
    if not html_path.exists():
        return {"status": "unavailable", "reason": "PLAN.html not found"}

    # Opt-out for the unit suite ONLY (see conftest.py). Launching headless
    # Chrome costs 6.6 s per call, MEASURED, and the unit suite calls it once
    # per verify/apply test — ~11 min of the suite's 16 min 33 s wall clock.
    # This is safe to skip there precisely because this check is SECONDARY:
    # the module docstring already states an environment with no Chrome yields
    # `unavailable` and never a silent pass, and the PRIMARY structural gate
    # has already run. DEFAULT IS ON — nothing outside the unit suite sets it,
    # so a real run still renders. test_render_verify_optout.py holds the
    # known-positive control that the real path still fires when it is unset.
    if os.environ.get(SKIP_ENV) == "1":
        return {
            "status": "unavailable",
            "reason": f"render-verify skipped — {SKIP_ENV}=1 (unit suite); "
            "structural gate passed, visual unconfirmed",
        }

    chrome = _find_chrome()
    if not chrome:
        return {
            "status": "unavailable",
            "reason": "render-verify unavailable — no headless Chrome/Chromium found "
            "on this host; structural gate passed, visual unconfirmed",
        }

    url = html_path.resolve().as_uri()
    # Own process group, killed whole on EVERY exit: subprocess.run(timeout=)
    # kills only Chrome's main process, and its forked helpers were found
    # reparented to PID 1 and still running 23 h after a test.
    proc = None
    try:
        proc = subprocess.Popen(
            [
                # --use-mock-keychain: under an empty HOME (CI), macOS
                # otherwise shows a "Keychain Not Found" desktop dialog.
                chrome, "--headless=new", "--disable-gpu", "--use-mock-keychain",
                "--disable-extensions", "--no-first-run",
                "--disable-background-networking", "--disable-sync",
                "--dump-dom",
                "--virtual-time-budget=4000", url,
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=True,
        )
        dom, _ = proc.communicate(timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {
            "status": "unavailable",
            "reason": f"render-verify unavailable — headless Chrome failed to run ({e}); "
            "structural gate passed, visual unconfirmed",
        }
    finally:
        if proc is not None:
            # kill_group never raises: macOS killpg can return EPERM, not
            # ESRCH, once the group holds only zombies (seen under 65 shards).
            pg.kill_group(proc)
            proc.wait()

    dom = dom or ""
    m = re.search(r'<div[^>]*id="layout-audit-banner"[^>]*>', dom)
    if not m:
        return {"status": "not_applicable", "reason": "no #layout-audit-banner in this template"}
    tag = m.group(0)
    if "hidden" in tag:
        return {"status": "confirmed"}
    # Banner rendered without `hidden` -> the in-page audit found a real finding.
    text_m = re.search(
        r'<div[^>]*id="layout-audit-banner"[^>]*>([^<]*)</div>', dom
    )
    detail = text_m.group(1).strip() if text_m else "(banner visible, text not captured)"
    return {"status": "failed", "reason": detail}
