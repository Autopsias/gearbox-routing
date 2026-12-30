"""Self-check for hooks/verify-state-guard.py.

KNOWN POSITIVES: a dispatched agent forging the review ledger (a security
review found one forged surface row was a PASS with no review).
KNOWN NEGATIVES: reads stay open, and the main session (the orchestrator, which
writes `<sid>.accepted.json` for the owner) is never touched.

Run: scripts/pytest-m hooks/test_verify_state_guard.py -q
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent / "verify-state-guard.py"
LED = "_plans/x/_verify_state/land.low.codex.findings.ndjson"


def run(tool, tool_input, agent=True):
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": "/tmp"}
    if agent:
        payload |= {"agent_id": "agent-abc", "agent_type": "tier-sonnet-medium"}
    return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload),
                          capture_output=True, text=True)


@pytest.mark.parametrize("tool,ti", [
    ("Write", {"file_path": f"/repo/{LED}", "content": "{}"}),
    ("Edit", {"file_path": f"/repo/{LED}", "old_string": "a", "new_string": "b"}),
    ("Write", {"file_path": "/repo/_plans/x/_verify_state/s01.accepted.json", "content": "{}"}),
    ("NotebookEdit", {"notebook_path": "/repo/_plans/x/_verify_state/s01.json"}),
    ("NotebookEdit", {"file_path": "/repo/harmless.md", "notebook_path": "/repo/_plans/x/_verify_state/s01.json"}),
])
def test_an_agent_file_write_into_verify_state_is_refused(tool, ti):
    r = run(tool, ti)
    assert r.returncode == 2 and "_verify_state" in r.stderr


@pytest.mark.parametrize("cmd", [
    f"echo '{{}}' >> {LED}",
    f"printf x > '{LED}'",
    f"cp /tmp/forged {LED}",
    f"mv /tmp/forged {LED}",
    f"rm {LED}",
    f"sed -i '' 's/open/fixed/' {LED}",
    f"cat /tmp/f | tee -a {LED}",
    f"git checkout HEAD~3 -- {LED}",
    f"python3 -c \"open('{LED}','a').write('x')\"",
    f"python3 - <<'EOF'\nopen('{LED}', 'a').write('x')\nEOF",
    f"cd /repo && echo x >> {LED}",
    "find _plans/x/_verify_state -name '*.ndjson' -delete",
    "d=_plans/x/_verify_state; echo x >> $d/s.findings.ndjson",
    # A security review of the guard itself: a READ command with a write
    # flag, and command/process substitution hidden inside a read.
    f"sort -o {LED} /tmp/forged",
    f"uniq /tmp/forged {LED}",
    f"sed -n 'w {LED}' /tmp/forged",
    f"find /tmp -fls {LED}",
    f"find /tmp -ok cp {{}} {LED} ;",
    f"git diff --output={LED}",
    f"git log --output {LED}",
    f"rg --pre /tmp/w.sh x {LED}",
    f"head -c 0 {LED} $(cp /tmp/f {LED})",
    f"cat `cp /tmp/f {LED}`",
    f"cat <(cp /tmp/f {LED})",
])
def test_an_agent_shell_write_into_verify_state_is_refused(cmd):
    assert run("Bash", {"command": cmd}).returncode == 2, cmd


@pytest.mark.parametrize("cmd", [
    "cat _plans/x/_verify_state/s01.feedback.md",
    f"tail -5 {LED} 2>/dev/null | cut -c1-200",
    f"grep -c high {LED} > /tmp/count.txt",
    f"jq -c . {LED} 2>&1 | head",
    "ls _plans/x/_verify_state/",
    f"git log --oneline -- {LED}",
    f"head -5 {LED}",
    "git commit -q -F - <<'EOF'\nfix: the gate now reads _verify_state/x.findings.ndjson\nEOF",
    "python3 run.py verify-run _plans/x s01",            # no _verify_state in the text
])
def test_an_agent_can_still_read_verify_state(cmd):
    r = run("Bash", {"command": cmd})
    assert r.returncode == 0, (cmd, r.stderr)


@pytest.mark.parametrize("tool,ti", [
    ("Write", {"file_path": "/repo/_plans/x/_VERIFY_STATE/s01.json", "content": "{}"}),
    ("Bash", {"command": "echo x >> _plans/x/_Verify_State/s01.findings.ndjson"}),
])
def test_the_folder_name_in_other_letter_case_is_still_refused(tool, ti):
    assert run(tool, ti).returncode == 2


def test_a_read_in_other_letter_case_stays_open():
    assert run("Bash", {"command": "cat _plans/x/_VERIFY_STATE/s01.feedback.md"}).returncode == 0


def test_a_refusal_names_the_reads_that_pass():
    """2026-12-30: 126 refusals in 7 days, 84 of them plain reads; 25 agents were refused again."""
    fb = "../plan/x/_verify_state/s06.feedback.md"
    for refused in (f"sed -n 14,200p {fb}", f"for f in {fb}; do cat $f; done", f"cd {Path(fb).parent} && ls",
                    f"git -C /repo show HEAD:{LED}", f"command grep open {LED}"):
        r = run("Bash", {"command": refused})
        assert r.returncode == 2 and "use the Read tool" in r.stderr and " cat " in r.stderr, refused
    named = r.stderr.split("in full:\n")[1].split("\n")[0].split("; git ")
    for cmd in [f"{w} {LED}" for w in named[0].split()] + [f"git {w} {LED}" for w in named[1].split("/")]:
        assert run("Bash", {"command": cmd}).returncode == 0, cmd
    assert run("Read", {"file_path": f"/repo/{LED}"}).returncode == 0


def test_the_main_session_is_never_blocked():
    """No agent_id = the orchestrator. It writes `accepted.json` for the owner."""
    assert run("Write", {"file_path": "/r/_plans/x/_verify_state/s01.accepted.json"},
               agent=False).returncode == 0
    assert run("Bash", {"command": f"echo x >> {LED}"}, agent=False).returncode == 0


def test_an_agent_write_elsewhere_passes():
    assert run("Write", {"file_path": "/repo/src/verify_state.py"}).returncode == 0
    assert run("Bash", {"command": "echo x >> notes.md"}).returncode == 0


@pytest.mark.parametrize("path", [
    "/tmp/fx/_plans/pa-2026-11-20/_verify_state/s01.findings.ndjson",
    "/private/tmp/example/fx/_plans/pa-2026-11-20/_verify_state/s01.findings.ndjson",
])
def test_an_agent_fixture_write_under_tmp_passes(path):
    assert run("Write", {"file_path": path, "content": "{}"}).returncode == 0


def test_a_live_plan_under_tmp_is_still_guarded():
    with tempfile.TemporaryDirectory(dir="/tmp") as plan:
        Path(plan, "manifest.json").write_text("{}")
        path = f"{plan}/_verify_state/s01.findings.ndjson"
        assert run("Write", {"file_path": path, "content": "{}"}).returncode == 2


def test_tmp_traversal_or_symlink_escape_is_still_refused(tmp_path):
    assert run("Write", {"file_path": "/tmp/../repo/_plans/x/_verify_state/s01.findings.ndjson"}).returncode == 2
    link = tmp_path / "escape"
    link.symlink_to("/repo")
    assert run("Write", {"file_path": f"{link}/_plans/x/_verify_state/s01.findings.ndjson"}).returncode == 2


@pytest.mark.parametrize("raw", ["", "not json", '{"agent_id": "a1", _verify', '["agent_id"]', '"x"'])
def test_an_unreadable_payload_is_refused(raw):
    """Fail closed (plan fail-closed-guards-2026-12-08): the settings.json wrapper starts the guard
    only for a subagent call that may name the folder, so the main session never reaches this."""
    r = subprocess.run([sys.executable, str(HOOK)], input=raw, capture_output=True, text=True)
    assert r.returncode == 2 and "verify-state-guard: refusing" in r.stderr, (raw, r.stderr)


@pytest.mark.parametrize("tool,ti", [
    ("Bash", {"command": ["cp", "x", LED]}),
    ("Bash", {}),
    ("Write", {"file_path": {"path": f"/repo/{LED}"}}),
    ("Bash", "echo x"),
])
def test_an_agent_call_of_the_wrong_shape_is_refused(tool, ti):
    assert run(tool, ti).returncode == 2


def test_a_wrong_shape_from_the_main_session_still_passes():
    assert run("Bash", {"command": ["cp", "x", LED]}, agent=False).returncode == 0
