"""The fleet page must say so when the nightly Mac backup fails or stops.

The backup job writes its own heartbeat, so these alerts must not depend on the live-probes job."""
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import collect_live_probes as clp  # noqa: E402
from test_collect_alerts import NOW_UTC, _probe_config, _probe_env, _write_hb  # noqa: E402


def test_heartbeat_kind_alerts_when_live_probes_job_not_installed(tmp_path, monkeypatch):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=False)
    stale = {"ts": (NOW_UTC - timedelta(hours=51)).isoformat(), "status": "ok", "summary": "old"}
    entries = []
    for kind in ("heartbeat", "http"):
        _write_hb(probes_dir / f"{kind}.json", stale)
        entries += [{**_probe_config(probes_dir / f"{kind}.json", name=kind)["live_probes"][0], "kind": kind}]
    found = clp.live_probe_alerts({"live_probes": entries}, now=NOW_UTC)
    assert [a["repo"] for a in found] == ["heartbeat"] and "stale" in found[0]["text"]


@pytest.mark.parametrize("hours, status, words", [(49, "ok", None), (51, "ok", "stale"), (1, "fail", "no restore test yet")])
def test_mac_backup_entry_of_the_real_config(tmp_path, monkeypatch, hours, status, words):
    probes_dir = _probe_env(tmp_path, monkeypatch, installed=False)
    real = json.loads((Path(clp.__file__).parent / "fleet.config.example.json").read_text(encoding="utf-8"))
    entry = next(e for e in real["live_probes"] if e.get("slug") == "mac-backup")
    assert entry["heartbeat"] == "~/.gearbox-state/probes/mac-backup.json"
    entry["heartbeat"] = str(probes_dir / "mac-backup.json")
    _write_hb(probes_dir / "mac-backup.json", {"ts": (NOW_UTC - timedelta(hours=hours)).isoformat(),
                                               "status": status, "summary": "no restore test yet"})
    found = clp.live_probe_alerts({"live_probes": [entry]}, now=NOW_UTC)
    assert len(found) == (0 if words is None else 1)
    if words:
        assert found[0]["repo"] == "Mac backup" and words in found[0]["text"]
