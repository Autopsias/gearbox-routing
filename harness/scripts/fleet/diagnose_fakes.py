"""What the diagnose tests stand on: the fake CLI runner, the planters, and the
sandbox that redirects every path diagnose.py reads or writes under tmp_path.

Split out of test_diagnose.py, when that file reached its 800-line
bound — the same seam, and the same reason, as fleet_fakes.py in 2026-09-17. Two
test modules stand on this one now: test_diagnose.py (I1, I3-I8) and
test_diagnose_cap.py (I2, the cap and the lock).

The `box` fixture is reached through `pytest_plugins = ["diagnose_fakes"]`, not by
importing the name: every test takes `box` as an argument, so an import would shadow
the fixture in every one of them. A conftest.py cannot hold this either —
scripts/conftest.py already owns that module name, and a fleet-level conftest.py
broke the govrun tests.
"""

import io
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import diagnose as dg  # noqa: E402
import diagnose_ledger as dl  # noqa: E402

NOW = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)
ADR_WITH_CAP = """# 0003 — the diagnosis agent

## Recommendation

Cap it at 3 diagnoses per day.

## Owner decision

cap: 3

Decided by the owner at the s07 checkpoint.
"""


# --------------------------------------------------------------------------
# the fake git read
# --------------------------------------------------------------------------
class FakeGitProc:
    """Enough of subprocess.Popen for diagnose_git.git_context.

    The reads go through Popen, not subprocess.run, because the bytes are bounded AS
    THEY ARRIVE (diagnose_git._bounded_read): a diagnosed repository must not be able
    to choose how much memory this process allocates. A fake that only answered
    subprocess.run() would record nothing, so a test asserting "exactly these two
    reads ran" would pass on ZERO reads. Shared here so both test modules bind to the
    real mechanism.
    """

    returncode = 0

    def __init__(self, payload=b"out\n"):
        self.stdout = io.BytesIO(payload)
        self.pid = os.getpid()      # never signalled: _kill_group is patched out below

    def wait(self, timeout=None):
        return 0


def record_git_reads(monkeypatch, seen):
    """Patch Popen so `seen` collects each git argv, and stop the process-group kill."""
    import diagnose_git as dgit

    monkeypatch.setattr(dgit, "_kill_group", lambda proc: None)
    monkeypatch.setattr(dg.subprocess, "Popen",
                        lambda cmd, **kw: (seen.append(cmd), FakeGitProc())[1])


# --------------------------------------------------------------------------
# the fake CLI, and the shapes it hands back
# --------------------------------------------------------------------------
class FakeRunner:
    """Stands in for subprocess.run. Records the argv, the kwargs and the
    --mcp-config file's body (the real file is deleted when the call returns)."""

    def __init__(self, stdout="", returncode=0, stderr="", raises=None):
        self.stdout, self.returncode, self.stderr, self.raises = stdout, returncode, stderr, raises
        self.calls = []

    def __call__(self, argv, **kwargs):
        mcp = None
        if "--mcp-config" in argv:
            mcp = Path(argv[argv.index("--mcp-config") + 1]).read_text(encoding="utf-8")
        self.calls.append({"argv": list(argv), "kwargs": kwargs, "mcp": mcp})
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.returncode, self.stdout, self.stderr)


def envelope(result, **over):
    body = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 6,
            "total_cost_usd": 0.2256474, "duration_ms": 46570, "result": result}
    body.update(over)
    return json.dumps(body)


def reply(**over):
    body = {"likely_cause": "s15 is an orphaned DOING session",
            "evidence": ["manifest.json: sessions.s15.status == DOING"],
            "proposed_fix": ["python3 run.py status <plan_dir>"],
            "changed_nothing": True}
    body.update(over)
    return json.dumps(body)


def good_stdout():
    return envelope(reply())


def act_alert(plan, first_seen, repo="example-bot", text=None):
    return {"source": "plans", "severity": "act", "repo": repo, "plan": plan,
            "text": text or ("%s: investigate blocked work" % plan),
            "fix_command": "python3 run.py status /x/%s" % plan, "first_seen": first_seen}


def stamp_at(when):
    return when.astimezone(timezone.utc).isoformat(timespec="seconds")


def started_row(when, key="k"):
    return {"ts": stamp_at(when), "event": "started", "alert_key": key}


# --------------------------------------------------------------------------
# the sandbox: every path diagnose.py reads or writes lands under tmp_path
# --------------------------------------------------------------------------
class Box:
    """One test's redirected world, plus the two calls every test makes."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.fleet = tmp_path / "dyno-fleet"
        self.repo_root = tmp_path / "tree"
        self.checkout = tmp_path / "example-bot"
        self.config = tmp_path / "fleet.config.json"
        self.snapshot = tmp_path / "snapshot.json"
        self.ledger = self.fleet / "diagnoses.ndjson"
        self.diagnoses = self.fleet / "diagnoses"
        self.args = []

    def plant_snapshot(self, alerts, plans=(), generated_at=stamp_at(NOW)):
        """`generated_at` defaults to the frozen NOW, so a planted snapshot is FRESH.
        The real snapshot.py always stamps one and the schema requires it; pass an
        older stamp, or None, to plant the stale and the missing case."""
        body = {"alerts": list(alerts), "plans": list(plans)}
        if generated_at is not None:
            body["generated_at"] = generated_at
        self.snapshot.write_text(json.dumps(body), encoding="utf-8")
        self.args = ["--snapshot", str(self.snapshot)]
        return self.args

    def run(self, runner, extra=(), now=NOW, clock=None):
        """-> (exit code, everything it printed). `clock` is read once per
        reservation; leaving it out freezes it at `now`."""
        out = io.StringIO()
        code = dg.main([*self.args, *extra], out=out, runner=runner, now=now, clock=clock)
        return code, out.getvalue()

    def rows(self):
        return dl.read_ledger(self.ledger)


@pytest.fixture
def box(tmp_path, monkeypatch):
    every = Box(tmp_path)
    every.fleet.mkdir()
    (every.repo_root / dl.ADR_RELPATH).parent.mkdir(parents=True)
    (every.repo_root / dl.ADR_RELPATH).write_text(ADR_WITH_CAP, encoding="utf-8")
    every.checkout.mkdir()
    every.config.write_text(
        json.dumps({"repos": [{"name": "example-bot", "path": str(every.checkout)}]}), encoding="utf-8")
    # The bookkeeping paths live in diagnose_ledger, which is what reads them.
    monkeypatch.setattr(dl, "REPO_ROOT", every.repo_root)
    monkeypatch.setattr(dl, "FLEET_DIR", every.fleet)
    monkeypatch.setattr(dl, "LEDGER_PATH", every.ledger)
    monkeypatch.setattr(dl, "LOCK_PATH", every.fleet / "diagnose.lock")
    monkeypatch.setattr(dl, "DISABLED_PATH", every.fleet / "DIAGNOSE_DISABLED")
    monkeypatch.setattr(dl, "DIAGNOSES_DIR", every.diagnoses)
    monkeypatch.setattr(dg, "LOCK_PATH", every.fleet / "diagnose.lock")
    monkeypatch.setattr(dg, "CONFIG_PATH", every.config)
    monkeypatch.delenv("FLEET_DIAGNOSE", raising=False)
    return every
