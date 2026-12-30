"""load_snapshot: the parsers and the owner rule, on captured text (no macOS command runs)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import defender_scan_diff  # noqa: E402
import load_snapshot as ls  # noqa: E402
import runner_job_minutes  # noqa: E402

TOP = """Processes: 5 total
PID    PPID  %CPU MEM    COMMAND
10     1     99.0 1G     Google Chrome
PID    PPID  %CPU MEM    COMMAND
10     1     2.5  2G+    Google Chrome
11     10    0.0  512M   Google Chrome He
20     1     0.0  300M   2.1.319
21     20    1.0  100M-  node
30     1     0.0  64M    node
40     1     80.0 8192K  wdavdaemon
0      0     5.0  1G     kernel_task
"""
ARGV = {
    10: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    11: "/Applications/Google Chrome.app/Contents/Frameworks/X/Google Chrome Helper.app/Contents/MacOS/h --type=renderer",
    20: "claude --resume",
    21: "node /x/some-mcp-server/index.js",
    30: "node /p/scripts/app-server-broker.mjs serve --cwd /gone",
    40: "/Library/Application Support/Microsoft/Defender/wdavdaemon",
}


@pytest.mark.parametrize("text,mb", [("2G+", 2048), ("512M", 512), ("8192K", 8), ("100M-", 100), ("0B", 0), ("N/A", 0)])
def test_to_mb(text, mb):
    assert ls.to_mb(text) == pytest.approx(mb)


def test_parse_top_keeps_only_the_last_sample():
    procs = ls.parse_top(TOP)
    assert procs[10] == ls.Proc(1, 2.5, 2048.0, "Google Chrome")  # not the 99% of sample 1
    assert procs[11].name == "Google Chrome He" and len(procs) == 7


@pytest.mark.parametrize("pid,label", [
    (11, "Google Chrome"),                               # app bundle of the top ancestor
    (21, "Agent CLI sessions (+ their MCP servers)"),    # child of a claude CLI
    (30, "Codex broker tree"),
    (40, "Microsoft Defender"),                          # alias of a daemon name
    (0, "kernel_task"),                                  # pid 0 has no tree
])
def test_owner(pid, label):
    assert ls.owner(pid, ls.parse_top(TOP), ARGV) == label


def test_parse_vm_stat_and_levels():
    vm = ls.parse_vm_stat('Mach Virtual Memory Statistics: (page size of 16384 bytes)\n'
                          'Pages free:      3117.\n"Translation faults":  12.\nCompressions:  340.\n')
    assert vm == {"page_size": 16384, "pages free": 3117, "translation faults": 12, "compressions": 340}
    assert [ls.level("pressure_level", v) for v in (1, 2, 4)] == ["ok", "WARN", "HIGH"]


def test_defender_diff_ranks_by_new_scans():
    before = {("1", "git"): (10, 1.0, "/usr/bin/git"), ("2", "node"): (5, 0.5, "/n")}
    after = {("1", "git"): (10, 1.0, "/usr/bin/git"), ("2", "node"): (205, 2.5, "/n"), ("3", "uv"): (7, 0.1, "/u")}
    assert defender_scan_diff.diff(before, after) == [(200, 2.0, "node", "2", "/n"), (7, 0.1, "uv", "3", "/u")]


def test_runner_job_of():
    head = '... /.github/workflows/verify.yml@refs ... "jobDisplayName": "verify-mac-only (3.12)" ...'
    assert runner_job_minutes.job_of(head) == ("verify.yml", "verify-mac-only (matrix)")


def test_a_busy_owner_with_little_memory_is_shown():
    """2026-12-20: limactl used 381% CPU and 0.1 GB, and the owner table left it out."""
    owners = {f"app{i}": [9.0 - i / 10, 0, 1] for i in range(20)} | {"limactl": [0.1, 381, 6], "idle": [0.1, 3, 1]}
    names = [name for name, _ in ls.shown_owners(owners)]
    assert len(names) == 17 and names[-1] == "limactl"


def test_defender_names_a_program_that_has_ended():
    rows = [(5, 1.0, "?", "7", ""), (4, 1.0, "?", "8", ""), (3, 0.5, "Chrome", "9", ""), (1, 0.1, "?", "10", "")]
    got = defender_scan_diff.by_program(rows, {"7": "Python", "8": "Python"})
    assert got[0] == (9, 2.0, 2, "Python")
    assert got[-1][3] == "? (exited before it was seen)"


def test_watch_names_sees_this_process():
    import os
    assert "ython" in defender_scan_diff.watch_names(0)[str(os.getpid())]


def test_a_short_script_in_every_session_is_totalled():
    """2026-12-23: a band script ran every 30 s in 11 sessions and used half a core; the snapshot did not show it."""
    base = "20 1 5:00.00 claude --resume\n30 1 1:00.00 /x/codex\n40 1 9:00.00 python3 other.py\n50 20 0:10.00 node /m/server.js\n"
    samples = [ls.session_scripts(text) for text in (
        base,
        base + "21 20 0:00.70 python3 /mods/band.py --token secret\n31 30 0:01.00 python3 /mods/band.py\n",
        base.replace("0:10.00", "0:10.50") + "21 20 0:01.50 python3 /mods/band.py --token secret\n",
        base.replace("0:10.00", "0:10.50") + "22 21 0:02.00 /usr/bin/git status\n21 20 0:01.50 python3 /mods/band.py\n")]
    assert ls.tally_scripts(samples) == [(2.5, 2, 2, "band.py"), (2.0, 1, 1, "git"), (0.5, 1, 1, "server.js")]


def test_session_labels_read_both_folders_and_skip_a_broken_file(tmp_path):
    now = ls.time.time() * 1000
    orca = tmp_path / "Library/Application Support/orca/claude-profiles/p1/home/sessions"
    plain = tmp_path / ".claude/sessions"
    for folder in (orca, plain):
        folder.mkdir(parents=True)
    (plain / "1.json").write_text(ls.json.dumps({"pid": 1, "name": "Plan A", "status": "idle", "statusUpdatedAt": now - 7_200_000}))
    (orca / "2.json").write_text(ls.json.dumps({"pid": 2, "name": "", "status": "busy", "statusUpdatedAt": now}))
    (orca / "3.json").write_text("{broken")
    assert ls.session_labels(tmp_path) == {1: "Plan A, idle for 2.0 h", 2: "unnamed, busy for 0.0 h"}


def test_a_web_page_process_counts_under_its_app():
    procs = {5: ls.Proc(1, 0, 1500, "com.apple.WebKit"), 7: ls.Proc(1, 0, 40, "Example App"),
             8: ls.Proc(1, 0, 10, "com.apple.WebKit")}
    ls.link_web_pages(procs, {5: 7, 8: 8}.get)  # 8: macOS names no other app
    assert ls.owner(5, procs, {7: "/Applications/Example App.app/Contents/MacOS/x"}) == "Example App"
    assert procs[8].ppid == 1


def test_owner_rows_name_the_script_and_no_argument():
    procs = {10: ls.Proc(1, 0, 40, "Terminal"), 11: ls.Proc(10, 0, 90, "node"), 12: ls.Proc(11, 0, 600, "Google Chrome He")}
    argv = {10: "/A/Terminal.app/Contents/MacOS/Terminal", 11: "node /u/rotate.mjs --token=abc123", 12: "chrome --type=renderer"}
    out = ls.render_owner({"_procs": procs, "_argv": argv, "_etime": {}}, "terminal")
    assert out.count("[rotate.mjs]") == 2 and "abc123" not in out
