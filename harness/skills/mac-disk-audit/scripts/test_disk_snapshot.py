"""Unit tests for disk_snapshot parsers and safety rules (no live disk walks)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import disk_snapshot as ds  # noqa: E402
import real_gain as rg  # noqa: E402
import session_temp as st  # noqa: E402

DISKUTIL_SAMPLE = """
   Device Identifier:         disk3s1s1
   Container Total Space:     994.7 GB (994662584320 Bytes) (exactly 1942700360 512-Byte-Units)
   Container Free Space:      26.5 GB (26499993600 Bytes) (exactly 51757800 512-Byte-Units)
"""

DF_SAMPLE = """Filesystem 1024-blocks Used Available Capacity Mounted on
/dev/disk3s5 971350180 883960000 26214400 98% /System/Volumes/Data
"""

DOCKER_DF_SAMPLE = """{"Active":"5","Reclaimable":"60.47GB (75%)","Size":"80.59GB","TotalCount":"101","Type":"Images"}
{"Active":"0","Reclaimable":"9.988GB","Size":"9.988GB","TotalCount":"351","Type":"Build Cache"}
not-json-line
"""


def test_parse_diskutil_and_free_levels() -> None:
    parsed = ds.parse_diskutil(DISKUTIL_SAMPLE)
    assert parsed == {"total_bytes": 994_662_584_320, "free_bytes": 26_499_993_600}
    assert [ds.free_level(g) for g in (8.6, 26.5, 65.0)] == ["HIGH", "WARN", "ok"]


def test_parse_df_avail_gib() -> None:
    assert ds.parse_df_avail_gib(DF_SAMPLE) == pytest.approx(25.0)
    assert ds.parse_df_avail_gib("bad output") == 0.0


def test_top_names_every_folder_it_did_not_measure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """2026-12-22: `--top ~` left out ~/Library with no message and named no slow folder."""
    home = tmp_path.resolve()
    for name in ("big", "slow", "Library", "OneDrive"):
        (home / name).mkdir()
    monkeypatch.setattr(ds, "HOME", home)
    monkeypatch.setattr(ds, "du_kb", lambda p: None if p.name == "slow" else 2_000_000)
    assert ds.top_children_kb(home) == ([("big", 2_000_000)], ["slow"])
    assert ds.main(["--top", str(home)]) == 0
    out = capsys.readouterr().out
    assert f"[unmeasured: du timed out]  {home}/slow" in out
    assert f"skipped]  {home}/Library" in out and f"skipped]  {home}/OneDrive" in out


def test_history_line_shows_the_fall_and_the_repeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import datetime as dt

    monkeypatch.setattr(ds, "STATE_DIR", tmp_path)
    now = dt.datetime(2026, 12, 22, 10, 7, tzinfo=dt.timezone.utc)
    assert ds.history_line(90_000_000_000, now) == ""
    for stamp, free in {"20261101T000000Z": 5, "20261202T011832Z": 24, "20261209T180513Z": 13,
                        "20261209T183501Z": 20, "20261220T123614Z": 122}.items():
        (tmp_path / f"snapshot-{stamp}.json").write_text(f'{{"free_bytes": {free}000000000}}')
    (tmp_path / "snapshot-bad.json").write_text("[]")
    line = ds.history_line(9_000_000_000, now)
    assert "fell 113 GB in 46 h" in line and "on 3 day(s)" in line and "It repeats" in line
    assert ds.history_line(130_000_000_000, now) == "Low (below 25 GB) on 2 day(s) in the last 30. " \
        "It repeats: name what grew before you offer a cleanup."


def test_parse_docker_df() -> None:
    rows = ds.parse_docker_df(DOCKER_DF_SAMPLE)
    assert len(rows) == 2
    assert rows[0]["type"] == "Images" and rows[0]["reclaimable"] == "60.47GB (75%)"
    assert rows[1]["type"] == "Build Cache" and rows[1]["active"] == "0"


def test_find_unregistered_wt_dirs_catches_orphans_and_keeps_nested_groups(tmp_path: Path) -> None:
    wt_root = tmp_path / ".plan-worktrees"
    reg = wt_root / "active-plan-2026-12-01"
    nested_group = wt_root / "g1"
    nested_wt = nested_group / "s01"
    orphan = wt_root / "rA-run"
    reg.mkdir(parents=True)
    nested_wt.mkdir(parents=True)
    orphan.mkdir(parents=True)
    porcelain = f"worktree {tmp_path}\nHEAD abc\n\nworktree {reg}\nHEAD def\n\nworktree {nested_wt}\nHEAD 123\n"
    found = ds.find_unregistered_wt_dirs(porcelain, [reg, nested_group, orphan])
    assert found == [orphan]


@pytest.mark.parametrize(
    "name,skip",
    [
        ("CloudStorage", True),
        ("Mobile Documents", True),
        ("OneDrive - your-workspace", True),
        ("Dropbox", True),
        ("Containers", True),
        ("Caches", False),
        ("projects", False),
    ],
)
def test_should_skip_cloud(name: str, skip: bool) -> None:
    assert ds.should_skip_cloud(Path("/Users/test") / name) is skip


def test_format_delta_gb_and_save_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ds, "STATE_DIR", tmp_path)
    assert ds.format_delta_gb(50_000_000_000, None) == ""
    assert ds.format_delta_gb(56_500_000_000, 26_500_000_000) == " (+30.00 GB vs last)"
    saved = ds.save_snapshot({"free_bytes": 26_500_000_000, "buckets_kb": {"~/.npm": 1024}})
    assert saved.is_file()
    loaded = ds.load_previous()
    assert loaded == {"free_bytes": 26_500_000_000, "buckets_kb": {"~/.npm": 1024}}


def test_top_children_timeout_flagged_and_prior_buckets_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess as sp

    def fake_timeout(*_args: object, **_kwargs: object) -> object:
        raise sp.TimeoutExpired(cmd=["du"], timeout=45)

    monkeypatch.setattr(ds.subprocess, "run", fake_timeout)
    (tmp_path / "child").mkdir()
    assert ds.top_children_kb(tmp_path) == ([], ["child"])

    prev = {"~/.npm": 2048, "~/.cache/huggingface": 500_000, "~/Library/pnpm": 100_000}
    curr = {"~/Library/pnpm": 80_000}
    merged = ds.merge_timed_out_buckets(curr, prev, ["~/.npm", "~/.cache"])
    assert merged == {"~/Library/pnpm": 80_000, "~/.npm": 2048, "~/.cache/huggingface": 500_000}


def test_worktree_root_that_times_out_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-20: an 89.5 GB ~/orca/workspaces timed out and the report did not mention it."""
    (tmp_path / "orca" / "workspaces").mkdir(parents=True)
    monkeypatch.setattr(ds, "HOME", tmp_path)
    monkeypatch.setattr(ds, "du_kb", lambda _path: None)
    assert ds.scan_worktrees([]) == ([], [], ["~/orca/workspaces"])


def test_unexplained_line_subtracts_the_measured_rows() -> None:
    line = ds.unexplained_line(900_000_000_000, [97_656_250, 97_656_250])  # 2 x 100 GB
    assert "700 GB of 900 GB used" in line


def test_plan_environments_are_summed_per_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-22: one plan's 35 environments filled the disk and no audit named them."""
    monkeypatch.setattr(ds, "HOME", tmp_path)
    assert ds.scan_plan_envs() == ([], [])
    root = tmp_path / ".gearbox-state" / "worktree-venvs"
    for key, owner in {"a1": '{"plan_dir": "/x/_plans/big"}', "a2": '{"plan_dir": "/x/_plans/big"}',
                       "b1": '{"plan_dir": "/x/_plans/slow"}', "c1": "[]", "gate-cache": None}.items():
        (root / key).mkdir(parents=True)
        if owner:
            (root / key / "owner.json").write_text(owner)
    monkeypatch.setattr(ds, "du_kb", lambda p: None if p.name == "b1" else 200_000)
    rows, timed_out = ds.scan_plan_envs()
    pre = "~/.gearbox-state/worktree-venvs: "
    assert rows == [(pre + "big", 400_000), (pre + "(no owner)", 200_000), (pre + "(gate-cache)", 200_000)]
    assert timed_out == [pre + "slow"]


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS clones exist only on macOS")
def test_real_gain_leaves_out_clones_and_outside_hard_links(tmp_path: Path) -> None:
    """2026-12-24: 30 GB by `du` gave back 2.5 GB."""
    mb = 1_000_000
    inside, outside = tmp_path / "in", tmp_path / "out"
    inside.mkdir()
    outside.mkdir()
    for name in ("cloned", "linked"):
        (outside / name).write_bytes(os.urandom(8 * mb))
    subprocess.run(["cp", "-c", str(outside / "cloned"), str(inside / "cloned")], check=True)
    os.link(outside / "linked", inside / "linked")
    (inside / "own").write_bytes(os.urandom(4 * mb))
    os.link(inside / "own", inside / "own2")
    os.sync()
    low, high, errors = rg.real_gain([inside])
    assert errors == 0
    assert 3.9 * mb < low < 4.5 * mb
    assert 19 * mb < high < 21 * mb


def test_real_gain_counts_a_nested_folder_once_and_refuses_a_missing_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "sub").mkdir()
    seen: list[Path] = []
    monkeypatch.setattr(rg, "real_gain", lambda roots: seen.extend(roots) or (1, 2, 3))
    assert ds.main(["--real", str(tmp_path), str(tmp_path / "sub")]) == 0
    assert seen == [tmp_path.resolve()]
    assert "3 entries could not be read" in capsys.readouterr().out
    assert ds.main(["--real", str(tmp_path / "gone")]) == 2


def test_colima_slack_line() -> None:
    # The 2026-12-24 case: 53 GB on the Mac, 26 GiB used by the guest, then the same disk after fstrim.
    assert "Colima holds 25 GB of empty space" in ds.colima_slack_line(51_851_476, "Used\n27917287424\n")
    assert ds.colima_slack_line(17_413_172, "Used\n16241770496\n") == ""
    assert "not measured" in ds.colima_slack_line(17_413_172, "")
    assert ds.colima_slack_line(0, "") == ""


def test_a_folder_too_large_for_one_du_is_measured_child_by_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-27: ~/orca/workspaces and ~/.gearbox-state timed out, and the audit missed 180 GB."""
    big = tmp_path / "big"
    for name in ("a", "b/c", "b/d"):
        (big / name).mkdir(parents=True)
        (big / name / "f").write_bytes(b"x" * 500_000)
    (big / "loose").write_bytes(b"x" * 500_000)
    whole = ds.du_kb(big)
    run = ds.subprocess.run

    def slow(cmd: list[str], **kw: Any) -> object:
        if cmd[-1] in (str(big), str(big / "b")):
            raise ds.subprocess.TimeoutExpired(cmd, 1)
        return run(cmd, **kw)

    monkeypatch.setattr(ds.subprocess, "run", slow)
    split = ds.du_kb(big)
    assert whole and split and abs(whole - split) <= 16  # the folders themselves can take a block


def test_deep_folders_and_folders_with_only_files_still_get_a_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-27: ~/.gearbox-state/archive/cli/<project>/<session> is five levels down, and ~/.gearbox-state had no number."""
    deep = tmp_path / "s" / "a" / "b" / "c" / "d" / "e"
    deep.mkdir(parents=True)
    (deep / "f").write_bytes(b"x" * 500_000)

    def never(cmd: list[str], **_kw: Any) -> object:
        raise ds.subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(ds.subprocess, "run", never)
    assert ds.du_kb(tmp_path / "s") == (deep / "f").stat().st_blocks // 2


@pytest.mark.parametrize("owned, states", [({"111"}, {"open session": 10, "closed session": 30}), (None, {"owner unknown": 40})])
def test_session_temp_folders_are_summed_by_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owned: Any, states: dict[str, int]) -> None:
    sizes = {"111": 10, "222": 30}
    for name in (*sizes, "333"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(st, "BASE", tmp_path)
    monkeypatch.setattr(st, "live_scratch_names", lambda: owned)
    monkeypatch.setattr(ds, "du_kb", lambda p: sizes.get(p.name))  # 333: no size
    totals, largest, timed_out = st.scan(ds.collect_named_kb)
    assert dict(totals) == {f"session temp, {state}": kb for state, kb in states.items()}
    assert "222" in largest[0][0] and len(largest) == 2
    assert len(timed_out) == 1 and "333" in timed_out[0]


def test_real_gain_names_code_that_only_this_folder_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(rg, "real_gain", lambda roots: (0, 0, 0))  # the real one needs macOS
    source, folder = tmp_path / "source", tmp_path / "folder"
    repo = folder / "copy"
    git = ["git", "-C", str(source), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    (source / "a.txt").write_text("saved")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    subprocess.run(["git", "clone", "-q", str(source), str(repo)], check=True)
    assert rg.print_real_gain([str(folder)]) == 0
    assert "nowhere else" not in capsys.readouterr().out
    (repo / "a.txt").write_text("not saved")
    assert rg.print_real_gain([str(folder)]) == 0
    assert "nowhere else" in capsys.readouterr().out
