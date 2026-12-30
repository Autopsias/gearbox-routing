"""cirun init and cirun doctor (scripts/cirun_init.py): one template, one installer, one check. Real git repositories with a local bare origin."""
import json
import os
import shutil
from pathlib import Path

import pytest

import cirun
import cirun_init as I
import cirun_lib as L
from cirun_testkit import sh

GATES = {"unit": {"kind": "argv", "argv": ["make", "test"], "cwd": ".", "timeout": 600}, "other": {"kind": "argv", "argv": ["true"], "cwd": ".", "timeout": 60}}


@pytest.fixture
def mk(tmp_path, monkeypatch):
    def make(branch="main"):
        origin, top = tmp_path / "o.git", tmp_path / "w"
        sh(tmp_path, "git", "init", "-q", "--bare", "-b", branch, str(origin))
        sh(tmp_path, "git", "init", "-q", "-b", branch, str(top))
        for k, v in (("user.name", "t"), ("user.email", "t@t"), ("commit.gpgsign", "false")):
            sh(top, "git", "config", k, v)
        sh(top, "git", "remote", "add", "origin", str(origin))
        (top / "a.txt").write_text("x\n")
        (top / ".claude").mkdir()
        (top / ".claude" / "eval-gates.json").write_text(json.dumps(GATES, indent=2) + "\n")
        sh(top, "git", "add", "-A")
        sh(top, "git", "commit", "-qm", "i")
        sh(top, "git", "push", "-q", "origin", branch)
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "gitleaks").write_text("#!/bin/sh\nexit 0\n")
        (tmp_path / "bin" / "gitleaks").chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
        return top, origin
    return make


def run(capsys, *args):
    capsys.readouterr()
    code = cirun.main(list(args))
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def publish(top, branch="main"):
    sh(top, "git", "add", "-A")
    sh(top, "git", "commit", "-qm", "lane")
    sh(top, "git", "push", "-q", "origin", branch)


def test_init_then_doctor_then_a_changed_block_is_left_alone(mk, capsys):
    top, origin = mk()
    before_origin = sh(origin, "git", "rev-parse", "HEAD")
    code, out, _ = run(capsys, "doctor", "--repo", str(top))
    assert code == 1 and "MISSING  workflow on default branch" in out and "MISSING  targets valid" in out

    gates_before = (top / ".claude" / "eval-gates.json").read_text()
    code, out, _ = run(capsys, "init", "--repo", str(top), "--gate", "unit=default")
    assert code == 0 and "+++ b/cirun.yml" in out and "nothing committed or pushed" in out and "merge to main" in out
    wf = top / I.WORKFLOW
    assert wf.exists() and (top / L.TARGET_FILE).exists()
    gates = json.loads((top / ".claude" / "eval-gates.json").read_text())
    t = json.loads((top / L.TARGET_FILE).read_text())["targets"]["default"]  # the target of a cirun with no --target
    assert gates["unit"]["remote"] == "default" and gates["unit"]["remote_pin"] == {"argv": t["argv"], "cwd": "."} and gates["unit"]["remote_timeout"] == 1800
    assert gates["other"] == GATES["other"]
    # the gate file changed only by the three inserted lines
    assert "".join(ln for ln in (top / ".claude" / "eval-gates.json").read_text().splitlines(True) if '"remote' not in ln) == gates_before
    assert sh(top, "git", "rev-list", "--count", "HEAD") == "1" and sh(origin, "git", "rev-parse", "HEAD") == before_origin  # no commit, no push

    assert run(capsys, "doctor", "--repo", str(top))[0] == 1  # written, not on the default branch yet
    publish(top)
    code, out, _ = run(capsys, "doctor", "--repo", str(top))
    assert code == 0 and "0 missing" in out and "unknown  runson access" in out and "ok       judge equals template" in out

    # a repository block that was changed by hand survives a second init; a stale judge part does not
    text = wf.read_text()
    custom = "      - name: Install deps\n        run: make deps\n"
    stale = text.replace("# Add this repository's install steps here (toolchain, dependencies, hooks), then run: cirun doctor --repo .\n", custom).replace("contents: read", "contents: write")
    assert stale != text
    wf.write_text(stale)
    code, out, _ = run(capsys, "init", "--repo", str(top))
    assert code == 0 and "kept this repository's own setup block" in out
    now = wf.read_text()
    assert custom in now and "contents: read" in now and "contents: write" not in now
    code, out, _ = run(capsys, "init", "--repo", str(top))
    assert code == 0 and "wrote 0 file(s)" in out and wf.read_text() == now


def test_doctor_exits_non_zero_for_each_missing_part(mk, capsys, monkeypatch, tmp_path):
    top, _ = mk()
    run(capsys, "init", "--repo", str(top), "--gate", "unit=default")
    publish(top)
    assert run(capsys, "doctor", "--repo", str(top))[0] == 0
    gf = top / ".claude" / "eval-gates.json"
    good = gf.read_text()
    g = json.loads(good)
    del g["unit"]["remote_pin"]
    gf.write_text(json.dumps(g))
    publish(top)
    code, out, _ = run(capsys, "doctor", "--repo", str(top))
    assert code == 1 and "MISSING  each remote gate has a pin: unit: no remote_pin" in out
    g["unit"]["remote_pin"] = {"argv": ["other"], "cwd": "."}
    gf.write_text(json.dumps(g))
    publish(top)
    assert "remote_pin differs" in run(capsys, "doctor", "--repo", str(top))[1]
    gf.write_text(good)
    publish(top)
    tools = tmp_path / "git-only"
    tools.mkdir()
    git = shutil.which("git")
    assert git
    (tools / "git").symlink_to(git)
    monkeypatch.setenv("PATH", str(tools))
    code, out, _ = run(capsys, "doctor", "--repo", str(top))
    assert code == 1 and "MISSING  gitleaks: no gitleaks on PATH" in out


@pytest.mark.parametrize("edit,check", [
    (lambda t: t.replace("contents: read", "contents: write"), "judge equals template"),
    (lambda t: t.replace("      - name: Install gitleaks", "      - run: echo \"${{ secrets.TOKEN }}\"\n      - name: Install gitleaks"), "no secrets"),
    (lambda t: t.replace("runs-on: runs-on=", "runs-on: ubuntu-latest #", 1), "runner label"),
])
def test_doctor_reads_the_workflow_on_the_default_branch(mk, capsys, edit, check):
    top, _ = mk()
    run(capsys, "init", "--repo", str(top))
    wf = top / I.WORKFLOW
    wf.write_text(edit(wf.read_text()))
    publish(top)
    code, out, _ = run(capsys, "doctor", "--repo", str(top))
    assert code == 1 and f"MISSING  {check}" in out


def test_doctor_needs_the_targets_file_committed_and_not_ignored(mk, capsys):
    top, _ = mk()
    (top / ".gitignore").write_text(".claude/\n")
    run(capsys, "init", "--repo", str(top))
    publish(top)  # git add -A skips the ignored target file, as cirun's snapshot does
    code, out, _ = run(capsys, "doctor", "--repo", str(top))
    assert code == 1 and "cirun-targets.json" in out and "MISSING  targets" in out
    # and without any ignore rule: written by init but never committed
    top2 = top.parent / "w2"
    sh(top.parent, "git", "clone", "-q", str(top.parent / "o.git"), str(top2))
    (top2 / ".claude").mkdir(exist_ok=True)
    (top2 / ".claude" / "cirun-targets.json").write_text((top / ".claude" / "cirun-targets.json").read_text())
    code, out, _ = run(capsys, "doctor", "--repo", str(top2))
    assert code == 1 and "MISSING  targets valid: .claude/cirun-targets.json is not on" in out


def test_doctor_needs_the_gitleaks_install_step_not_just_the_check(mk, capsys):
    top, _ = mk()
    run(capsys, "init", "--repo", str(top))
    wf = top / I.WORKFLOW
    t = wf.read_text()
    a, b = t.index("      - name: Install gitleaks"), t.index("      - name: Check gitleaks")
    wf.write_text(t[:a] + t[b:])
    publish(top)
    code, out, _ = run(capsys, "doctor", "--repo", str(top))
    assert code == 1 and "MISSING  gitleaks: no gitleaks install in the workflow" in out


def test_master_is_read_as_the_default_branch(mk, capsys):
    top, _ = mk("master")
    assert I.default_branch(str(top)) == "master"
    code, out, _ = run(capsys, "init", "--repo", str(top))
    assert "merge to master" in out
    publish(top, "master")
    assert run(capsys, "doctor", "--repo", str(top))[0] == 0


def test_doctor_without_origin_is_missing_and_an_unreadable_origin_is_unknown(mk, capsys):
    top, _ = mk()
    sh(top, "git", "remote", "set-url", "origin", "/nonexistent/x.git")
    code, out, _ = run(capsys, "doctor", "--repo", str(top))
    assert code == 4 or code == 1
    assert "unknown  workflow on default branch" in out and "unknown  judge equals template" in out
    sh(top, "git", "remote", "remove", "origin")
    assert "MISSING  workflow on default branch: no origin remote" in run(capsys, "doctor", "--repo", str(top))[1]


def test_a_target_that_is_not_pytest(mk, capsys):
    top, _ = mk()
    code, _, _ = run(capsys, "init", "--repo", str(top), "--target", "build=npm run build", "--target", "acceptance=npm run acceptance")
    assert code == 0
    text = (top / L.TARGET_FILE).read_text()
    for name, cmd in (("build", "npm run build"), ("acceptance", "npm run acceptance")):
        _, _, cfg = L.check_targets(text, name)
        assert cfg["argv"] == ["bash", "-c", cmd] and cfg["report"] == "none"
    # an existing target file is never rewritten
    (top / L.TARGET_FILE).write_text(text.replace("1800", "900"))
    run(capsys, "init", "--repo", str(top), "--target", "x=y")
    assert "900" in (top / L.TARGET_FILE).read_text() and '"x"' not in (top / L.TARGET_FILE).read_text()


def test_init_refuses_what_it_cannot_read_and_writes_nothing(mk, capsys):
    top, _ = mk()
    wf = top / I.WORKFLOW
    wf.parent.mkdir(parents=True)
    wf.write_text("name: mine\non: push\n")
    code, _, err = run(capsys, "init", "--repo", str(top))
    assert code == 2 and "no recognisable repository part" in err and wf.read_text() == "name: mine\non: push\n" and not (top / L.TARGET_FILE).exists()
    wf.unlink()
    code, _, err = run(capsys, "init", "--repo", str(top), "--gate", "nope=default")
    assert code == 2 and not wf.exists()
    gf = top / ".claude" / "eval-gates.json"
    gf.write_text(json.dumps({**GATES, "unit": {**GATES["unit"], "expect": "passed"}}))   # a remote run has no output to match
    code, _, err = run(capsys, "init", "--repo", str(top), "--gate", "unit=default")
    assert code == 2 and "expect" in err and not wf.exists() and "remote" not in gf.read_text()


def test_the_generated_workflow_is_read_only_dispatch_only_and_has_no_secrets(mk, capsys):
    top, _ = mk()
    run(capsys, "init", "--repo", str(top))
    text = (top / I.WORKFLOW).read_text()
    y = L.load_yaml(text)
    assert y["permissions"] == {"contents": "read"} and list(y.get("on", y.get(True))) == ["workflow_dispatch"]
    assert "secrets." not in text and not L.workflow_fires_on_push(text, "cirun/k/20261201T000000Z-aaaaaa")


@pytest.mark.parametrize("rel", [L.TARGET_FILE, I.WORKFLOW, ".claude/eval-gates.json", ".github"])
def test_init_never_writes_through_a_link(mk, capsys, tmp_path, rel):
    """A repository of somebody else can hold a link where init writes."""
    top, _ = mk()
    outside = tmp_path / "outside"
    if rel == ".github":
        outside.mkdir()
    else:
        outside.write_text("{}\n")
    (top / rel).parent.mkdir(parents=True, exist_ok=True)
    (top / rel).unlink(missing_ok=True)
    (top / rel).symlink_to(outside)
    code, _, err = run(capsys, "init", "--repo", str(top))
    assert code == 2 and "is a link or sits behind one" in err
    assert list(outside.iterdir()) == [] if outside.is_dir() else outside.read_text() == "{}\n"
    assert not (top / L.TARGET_FILE).exists() or rel == L.TARGET_FILE           # nothing else was written


def test_a_repository_without_aws_uses_githubs_own_machines(mk, capsys):
    top, _ = mk()
    code, out, _ = run(capsys, "init", "--repo", str(top), "--runner", "ubuntu-latest")
    assert code == 0 and "RunsOn" not in out.split("cirun init:")[-1]
    wf = top / I.WORKFLOW
    text = wf.read_text()
    assert text.count("\n    runs-on: ubuntu-latest\n") == 2 and "runs-on: runs-on=" not in text and not L.on_aws(text)
    publish(top)
    code, out, _ = run(capsys, "doctor", "--repo", str(top))
    assert code == 0 and "ok       runner label: ubuntu-latest" in out and "ok       judge equals template" in out and "runson access:" not in out
    # a refresh repairs the judge part and keeps the machine; "aws" goes back to RunsOn
    wf.write_text(text.replace("contents: read", "contents: write"))
    run(capsys, "init", "--repo", str(top))
    assert wf.read_text() == text
    run(capsys, "init", "--repo", str(top), "--runner", "aws")
    assert I.split(wf.read_text())[0] == I.split(I.TEMPLATE.read_text())[0]


@pytest.mark.parametrize("label", ["", "a b", "x\n    env: {}", "${{ secrets.T }}"])
def test_a_runner_label_cannot_add_lines_to_the_workflow(mk, capsys, label):
    top, _ = mk()
    with pytest.raises(SystemExit):
        run(capsys, "init", "--repo", str(top), "--runner", label)
    assert not (top / I.WORKFLOW).exists()
