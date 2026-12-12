"""Shard 3 of the phase 2 failure sweep (see test_land_phase2_sweep.py): its own file so xdist --dist loadfile gives it its own worker."""
from test_land_phase2_sweep import run_shard


def test_sweep_shard_3(tmp_path, monkeypatch):
    run_shard(3, tmp_path, monkeypatch)
