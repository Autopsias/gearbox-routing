"""Unit tests for sync-from-claude.py CLAUDE.md template export and marker fail-closed guard."""
import importlib.util
import io
import json
import os
import py_compile
import shutil
import signal
import subprocess
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "sync_from_claude", Path(__file__).with_name("sync-from-claude.py")
)
assert _spec and _spec.loader
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)


def test_claude_md_exports_as_template_removes_stale_and_applies_scrub_rules(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / "CLAUDE.md").write_text(
        "# Private rules\n"
        "Secret path: /Users/private-user/work\n"
        "<!-- BEGIN ROUTING (model-routing.yaml v45) -->\n"
        "private calibration table\n"
        "<!-- END ROUTING -->\n"
        "Footer.\n",
        encoding="utf-8",
    )

    harness = tmp_path / "harness"
    harness.mkdir()
    stale = harness / "CLAUDE.md"
    stale.write_text("stale file that must be removed on sync\n", encoding="utf-8")

    manifest = {
        "entries": [{"path": "CLAUDE.md", "verdict": "scrub-then-publish"}],
        "scrub_rules": [
            {"find": "/Users/private-user", "replace": "~", "path": "CLAUDE.md"},
        ],
    }
    scrub_rules = sync.compile_scrub_rules(manifest)
    copied = sync.copy_entries(manifest, source, harness, scrub_rules)
    sync.scrub_tree(harness, scrub_rules)

    assert copied == ["CLAUDE.md.template"]
    assert not stale.exists(), "stale harness/CLAUDE.md must be removed on sync"
    template = harness / "CLAUDE.md.template"
    assert template.is_file()
    text = template.read_text(encoding="utf-8")
    assert "private calibration table" not in text
    assert "deliberately not exported" in text
    assert "/Users/private-user" not in text
    assert "Secret path: ~/work" in text


@pytest.mark.parametrize(
    "bad_text",
    [
        "# No markers at all\n",
        "# Missing BEGIN marker\nprivate table\n<!-- END ROUTING -->\n",
        "# Missing END marker\n<!-- BEGIN ROUTING -->\nprivate table\n",
        "# Missing END marker with versioned BEGIN\n<!-- BEGIN ROUTING (model-routing.yaml v45) -->\nprivate table\n",
        (
            "# Complete block followed by an unfinished second BEGIN block\n"
            "<!-- BEGIN ROUTING (model-routing.yaml v45) -->\n"
            "first private table\n"
            "<!-- END ROUTING -->\n"
            "<!-- BEGIN ROUTING (model-routing.yaml v46) -->\n"
            "leaked second private table\n"
        ),
        (
            "# Complete block followed by a stray END marker\n"
            "<!-- BEGIN ROUTING -->\n"
            "first private table\n"
            "<!-- END ROUTING -->\n"
            "<!-- END ROUTING -->\n"
        ),
        (
            "# Reversed END before BEGIN\n"
            "<!-- END ROUTING -->\n"
            "private table\n"
            "<!-- BEGIN ROUTING -->\n"
        ),
    ],
)
def test_scrub_claude_md_fails_closed_on_missing_begin_or_end_markers(bad_text):
    with pytest.raises(sync.SyncError, match="BEGIN/END ROUTING"):
        sync._scrub_claude_md(bad_text)


# --- bytecode (.pyc) guard -------------------------------------------------

# Built at runtime so this file never holds a contiguous token.
_TOKEN = "ghp_" + "x9Kq2LmT7vB4nR8pW3sZ6yD1fH5jC0gAe4Nk"
_SPLIT_SOURCE = f'FAKE = "{_TOKEN[:4]}" + "{_TOKEN[4:]}"\n'
_ROOT = Path(__file__).resolve().parents[1]
# The pre-commit hook and these assertions need the pinned scanner; CI runs
# unit tests without it.
needs_gitleaks = pytest.mark.skipif(
    not shutil.which("gitleaks")
    or subprocess.run(["gitleaks", "version"], capture_output=True, text=True).stdout.strip() != "8.30.0",
    reason="pinned gitleaks 8.30.0 not installed")


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "-c", "core.hooksPath=/dev/null", *args],
        check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "pkg").mkdir(parents=True)
    _git(r, "init", "-q")
    shutil.copy(_ROOT / ".gitleaks.toml", r)
    (r / ".gitignore").write_text("__pycache__/\n*.pyc\n", encoding="utf-8")
    (r / "pkg" / "mod.py").write_text(_SPLIT_SOURCE, encoding="utf-8")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r


def _compile(repo, rel="pkg/__pycache__/mod.pyc"):
    py_compile.compile(str(repo / "pkg" / "mod.py"), cfile=str(repo / rel), doraise=True)
    assert _TOKEN.encode() in (repo / rel).read_bytes()  # the constant was folded
    return rel


@needs_gitleaks
def test_ignored_pycache_with_folded_token_passes_secret_scan(repo):
    _compile(repo)
    _compile(repo, "pkg/\U0001F600/__pycache__/mod.pyc")  # non-BMP path in the overlay
    green, _, _, output, count = sync.run_secret_scan(repo, allow_missing=False)
    assert green and count == 0, output


@needs_gitleaks
def test_unsplit_token_in_py_still_fails_beside_exempt_bytecode(repo):
    _compile(repo)
    (repo / "pkg" / "leak.py").write_text(f'KEY = "{_TOKEN}"\n', encoding="utf-8")
    green, _, _, output, count = sync.run_secret_scan(repo, allow_missing=False)
    assert not green and count == 1, output


@pytest.mark.parametrize("rel", ["pkg/__pycache__/mod.pyc", "pkg/sample.pyc"])
def test_tracked_pyc_fails_secret_scan(repo, rel):
    _git(repo, "add", "-f", _compile(repo, rel))
    green, name, _, output, _ = sync.run_secret_scan(repo, allow_missing=False)
    assert not green and name == "bytecode-guard" and rel in output


@pytest.mark.parametrize("rel,ignore", [
    ("pkg/__pycache__/mod.pyc", ""),        # unignored cache file
    ("pkg/sample.pyc", ""),                 # unignored standalone
    ("pkg/sample.pyc", "*.pyc\n"),          # ignored, but outside __pycache__/
])
def test_unverifiable_pyc_fails_closed(repo, rel, ignore):
    (repo / ".gitignore").write_text(ignore, encoding="utf-8")
    _compile(repo, rel)
    green, name, _, output, _ = sync.run_secret_scan(repo, allow_missing=False)
    assert not green and name == "bytecode-guard" and rel in output


@pytest.mark.parametrize("verb", ["ls-files", "check-ignore"])
def test_failed_git_inspection_fails_closed(repo, monkeypatch, verb):
    _compile(repo)
    real = subprocess.run

    def broken(cmd, *a, **kw):
        if verb in cmd:
            return subprocess.CompletedProcess(cmd, 128, "", "boom")
        return real(cmd, *a, **kw)

    monkeypatch.setattr(sync.subprocess, "run", broken)
    green, name, _, output, _ = sync.run_secret_scan(repo, allow_missing=False)
    assert not green and name == "bytecode-guard" and verb in output


def test_outgoing_scan_rejects_pyc_even_if_later_removed(repo):
    base = _git(repo, "rev-parse", "HEAD")
    assert sync.run_outgoing_object_scan(repo, [(base, None)], [])[0]
    rel = _compile(repo)
    _git(repo, "add", "-f", rel)
    _git(repo, "commit", "-qm", "add bytecode")
    _git(repo, "rm", "-q", "--cached", rel)
    _git(repo, "commit", "-qm", "remove bytecode")
    green, output, _ = sync.run_outgoing_object_scan(repo, [(_git(repo, "rev-parse", "HEAD"), base)], [])
    assert not green and f"introduces bytecode: {rel}" in output


@needs_gitleaks
def test_pre_commit_rejects_staged_pyc(repo):
    hook = [str(_ROOT / ".githooks" / "pre-commit")]
    assert subprocess.run(hook, cwd=repo, capture_output=True).returncode == 0
    rel = _compile(repo)
    _git(repo, "add", "-f", rel)
    proc = subprocess.run(hook, cwd=repo, capture_output=True, text=True)
    assert proc.returncode == 1 and rel in proc.stderr


@needs_gitleaks
@pytest.mark.parametrize("var", ["GIT_GLOB_PATHSPECS", "GIT_LITERAL_PATHSPECS"])
def test_pathspec_env_cannot_hide_bytecode(repo, monkeypatch, var):
    base = _git(repo, "rev-parse", "HEAD")
    rel = _compile(repo)
    monkeypatch.setenv(var, "1")
    assert sync.run_secret_scan(repo, allow_missing=False)[0]  # ignored cache still passes
    monkeypatch.delenv(var)
    _git(repo, "add", "-f", rel)
    monkeypatch.setenv(var, "1")
    hook = subprocess.run([str(_ROOT / ".githooks" / "pre-commit")], cwd=repo, capture_output=True, text=True)
    assert "bytecode staged" in hook.stderr and hook.returncode == 1
    assert "tracked or staged" in sync.run_secret_scan(repo, allow_missing=False)[3]
    monkeypatch.delenv(var)
    _git(repo, "commit", "-qm", "add bytecode")
    head = _git(repo, "rev-parse", "HEAD")
    monkeypatch.setenv(var, "1")
    assert not sync.run_outgoing_object_scan(repo, [(head, base)], [])[0]

# --- publish order: stamp is scanned, ledger only after green ---------------

def _export(tmp_path):
    repo = tmp_path / "repo"
    (repo / "claude").mkdir(parents=True)
    shutil.copy(_ROOT / "claude" / "model-routing.yaml", repo / "claude")
    _git(repo, "init", "-q")
    source = tmp_path / "src"
    (source / "skills" / "good").mkdir(parents=True)
    (source / "skills" / "good" / "SKILL.md").write_text("ok\n", encoding="utf-8")
    manifest = tmp_path / "private" / "manifest.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({
        "_meta": {"schema_version": "2"},
        "entries": [{"path": "skills/good/", "verdict": "publish"}],
        "blocked_patterns": ["never-matches-anything-xyz"],
        "scrub_rules": [{"find": "never-matches-anything-xyz", "replace": "x"}],
    }), encoding="utf-8")
    argv = ["--manifest", str(manifest), "--source", str(source), "--repo-dir", str(repo)]
    return repo, argv, manifest.parent / sync.PROVENANCE_LEDGER_NAME


@pytest.mark.parametrize("fail,rc", [
    (None, 0), ("secrets", 1), ("stamp-key", 1), ("outgoing", 1), ("catalog", 2), ("ledger", 2),
    ("ledger-in-repo", 2), ("no-scanner", 0), ("sigterm", 143), ("copy", 2),
])
def test_stamp_is_scanned_and_ledger_appends_only_after_green(tmp_path, monkeypatch, capsys, fail, rc):
    repo, argv, ledger = _export(tmp_path)
    stamp = repo / "harness" / "SYNCED-FROM"
    seen = []

    def secrets(repo_dir, allow_missing):  # the external scanner is the system edge
        seen.append(stamp.read_bytes())
        assert not ledger.is_file(), "ledger written before the scans finished"
        if fail == "sigterm":
            assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL
            os.kill(os.getpid(), signal.SIGTERM)
        name = "NONE(allow-missing-scanner)" if fail == "no-scanner" else "stub"
        return fail != "secrets", name, "0", "", 0

    monkeypatch.setattr(sync, "run_secret_scan", secrets)
    if fail == "stamp-key":
        monkeypatch.setattr(sync, "SYNCED_FROM_HEADER", "source_revision: deadbeef\n")
    if fail == "outgoing":
        monkeypatch.setattr(sync, "run_outgoing_object_scan", lambda *a, **k: (False, "hit", 1))
        monkeypatch.setattr(sync.sys, "stdin", io.StringIO(f"r {'a' * 40} r {'0' * 40}\n"))
        argv.append("--scan-push-input")
    if fail == "catalog":
        (repo / "scripts").mkdir()
        (repo / "scripts" / "build_catalog.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    if fail == "ledger":
        ledger.mkdir()  # cannot be opened for append
    if fail == "ledger-in-repo":
        ledger.symlink_to(repo / "leaked.jsonl")
    report = tmp_path / "report.txt"
    argv += ["--scan-report-out", str(report)]

    if fail == "copy":  # stops mid-export: the previous export's stamp must not stay green
        stamp.parent.mkdir()
        stamp.write_text("pipeline_version: 3\n", encoding="utf-8")
        shutil.rmtree(tmp_path / "src" / "skills")
    if fail == "sigterm":
        with pytest.raises(SystemExit) as stop:
            sync.main(argv)
        assert stop.value.code == rc
    else:
        assert sync.main(argv) == rc
    out = capsys.readouterr()
    if fail in ("catalog", "copy"):
        assert not seen
    else:
        assert len(seen) == 1 and stamp.read_bytes().startswith(seen[0])
    if fail == "no-scanner":
        assert "LAYER 1 STATUS: SKIPPED" in out.out and "OVERALL: INCOMPLETE" in out.out
    if fail and fail.startswith("ledger"):
        assert not report.exists() and not (repo / "leaked.jsonl").exists()
    if fail == "stamp-key":
        assert "LAYER 2 STATUS: RED" in out.out and "'source_revision'" in out.out
    # Only a recorded export keeps the scanned bytes and passes a later --scan-only.
    assert (sync.check_provenance_stamp(repo) == []) == (fail is None)
    if fail is None:
        assert seen == [stamp.read_bytes()]  # scanned bytes are the published bytes
        record = json.loads(ledger.read_text(encoding="utf-8"))
        assert f"exported_at: {record['exported_at']}" in stamp.read_text(encoding="utf-8")
    else:
        assert not ledger.is_file()


def test_outgoing_scan_checks_the_stamp_in_history_not_only_the_checkout(repo):
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "harness").mkdir()
    for line in ("unrecorded_export: x", "pipeline_version: 3"):  # bad commit, then a clean one
        (repo / "harness" / "SYNCED-FROM").write_text(line + "\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "stamp")
    green, output, _ = sync.run_outgoing_object_scan(repo, [(_git(repo, "rev-parse", "HEAD"), base)], [])
    assert not green and "'unrecorded_export'" in output
