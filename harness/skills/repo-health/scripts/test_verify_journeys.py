"""journeys.json: structure and hash binding in the ai.verify-command row."""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import probe_cases  # noqa: E402
import probes  # noqa: E402
import verify_journeys  # noqa: E402

SKILL = "# Verify\n## What this does not see\nthe UI\n"
ENTRY = {"id": "a", "path_prefixes": ["app/"], "command": "make check"}


def blob(repo, path):
    return subprocess.run(["git", "hash-object", path], cwd=repo, capture_output=True,
                          text=True, check=True).stdout.strip()


def test_journey_index_validation(tmp_path, monkeypatch):
    monkeypatch.setenv("REPLAY_PROOF_ROOT", str(tmp_path / "proofs"))
    repo = probe_cases.make_repo(tmp_path, "r", {probes.VERIFY_SKILL: SKILL, "a.txt": "x\n"})
    index, receipts = repo / verify_journeys.JOURNEYS, tmp_path / "proofs" / "r"
    receipts.mkdir(parents=True)

    def row(suite=""):
        return probes.verify_check(repo, {"hooks": False}, suite, [], None)

    def prove(**extra):
        (receipts / "1.json").write_text(json.dumps(
            {"verdict": "PROVEN", "skill_hash": blob(repo, probes.VERIFY_SKILL), **extra}))

    # legacy skill without an index, repo without a suite: proof is still reported
    prove()
    c = row()
    assert c["status"] == "fail" and "proof: proven" in c["detail"] and "suite: none" in c["detail"], c

    for valid in ([ENTRY], {"journeys": [ENTRY]}):
        index.write_text(json.dumps(valid))
        assert probes.journeys_state(repo) == "valid", valid
    # the legacy receipt does not cover an index that now exists
    assert "proof: stale" in row()["detail"]
    prove(journeys_hash=blob(repo, verify_journeys.JOURNEYS))
    assert "proof: proven; journeys.json: valid" in row()["detail"]
    assert row("make test")["status"] == "pending"
    index.write_text(json.dumps([{**ENTRY, "command": "make other"}]))
    assert "proof: stale" in row()["detail"]

    bad = ["{not json", "[]", "{}", "[1]", json.dumps([{**ENTRY, "id": " "}]),
           json.dumps([{**ENTRY, "path_prefixes": []}]), json.dumps([{**ENTRY, "path_prefixes": "app/"}]),
           json.dumps([{**ENTRY, "path_prefixes": [""]}]), json.dumps([ENTRY, {"id": "b"}])]
    # two entries with one id, and a NUL character in any text field
    bad += [json.dumps([ENTRY, {**ENTRY, "command": "make other"}])]
    bad += [json.dumps([{**ENTRY, **nul}]) for nul in ({"id": "a\0"}, {"command": "x\0"}, {"path_prefixes": ["app/\0"]})]
    # otherwise-valid indexes carrying a nonfinite number
    bad += [json.dumps([{**ENTRY, "n": n}]) for n in (float("nan"), float("inf"), float("-inf"))]
    # bypass classes a lenient decoder lets through: repeated keys and nonfinite numbers
    good = json.dumps(ENTRY)
    bad += [f'{{"journeys": [1], "journeys": [{good}]}}',  # repeated key, top level
            '[{"command": "rm x", ' + good[1:] + "]",  # repeated key inside an entry
            f'[{{"n": NaN, "n": 1, {good[1:]}]',  # repeated key hides a nonfinite number
            f'[{{"n": 1e999, {good[1:]}]', f'[{{"n": -1e999, {good[1:]}]']  # overflows to infinity
    for text in bad:
        index.write_text(text)
        prove(journeys_hash=blob(repo, verify_journeys.JOURNEYS))  # even a matching receipt cannot excuse it
        c = row("make test")
        assert c["status"] == "warn" and "journeys.json: invalid" in c["detail"], (text, c)
    # deleting a proven index does not revive the proof
    index.unlink()
    assert "proof: stale" in row()["detail"]


def test_unreadable_skill_is_reported_not_raised(tmp_path, monkeypatch):
    monkeypatch.setenv("REPLAY_PROOF_ROOT", str(tmp_path / "proofs"))
    repo = probe_cases.make_repo(tmp_path, "r", {probes.VERIFY_SKILL: SKILL})
    (repo / probes.VERIFY_SKILL).chmod(0)
    c = probes.verify_check(repo, {"hooks": False}, "", [], None)
    assert c["status"] == "fail" and "verify skill: unreadable" in c["detail"], c


REPO = Path(__file__).parents[3]


def real_journeys():
    rows = json.loads((REPO / verify_journeys.JOURNEYS).read_text())["journeys"]
    return {r["id"]: r for r in rows}


def test_repo_health_journey_needs_a_probe_report(tmp_path):
    command = real_journeys()["repo-health"]["command"]
    script = tmp_path / "skills/repo-health/scripts/probe_checks.py"

    def journey():
        return subprocess.run(["sh", "-c", command], cwd=tmp_path, capture_output=True).returncode

    assert journey() != 0  # no script: python3 itself exits 2
    script.parent.mkdir(parents=True)
    # only a positive whole number counts: each False row below is one way past a weaker match
    for report, code, passes in (("", 2, False), ("cases: 0 ", 2, False), ("cases: 0", 2, False),
                                 ("cases: 00 ", 2, False), ("cases: -1 ", 2, False), ("cases: 1.5 ", 2, False),
                                 ("cases: none", 2, False), ("cases: ", 2, False), ("old cases: 3 ", 2, False),
                                 ("cases: 3 ", 2, True), ("cases: 12", 0, True), ("cases: 3 ", 1, False)):
        script.write_text(f"print(chr(10) + {report!r})\nraise SystemExit({code})\n")
        assert (journey() == 0) is passes, (report, code)


def test_hook_journey_claims_only_the_files_it_tests():
    prefixes = tuple(real_journeys()["hook"]["path_prefixes"])
    assert "hooks/command-rules.py".startswith(prefixes)
    assert not "hooks/governor-hook.py".startswith(prefixes)
    assert all((REPO / p).is_file() for p in prefixes), prefixes
