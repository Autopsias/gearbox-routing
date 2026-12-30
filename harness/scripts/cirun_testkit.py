"""Helpers for test_cirun*.py: a local bare repo as origin, the fake gh on PATH, a fake clock. Not a test file."""
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cirun
import cirun_lib as L

HERE = Path(__file__).resolve().parent
WORKFLOW = "on:\n  workflow_dispatch:\n    inputs: {target: {}}\njobs: {}\n"
TARGETS = {"version": 1, "workflow": "cirun.yml", "public": False,
           "targets": {"default": {"argv": ["make", "test"], "report": "none"},
                       "unit": {"argv": ["uv", "run", "pytest"], "shards": 2, "report": "pytest"}}}


def sh(cwd, *cmd, check=True):
    cp = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    assert not check or cp.returncode == 0, cp.stderr
    return cp.stdout.strip()


class Clock:
    """Fake time: sleep() moves now() forward and can raise a KeyboardInterrupt after N polling sleeps."""

    def __init__(self):
        self.t = datetime.now(timezone.utc).replace(microsecond=0)
        self.polls, self.interrupt_after = 0, None
        self.on_poll = None

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += timedelta(seconds=s)
        if s == 15:
            self.polls += 1
            if self.on_poll:
                self.on_poll(self.polls)
            if self.interrupt_after is not None and self.polls >= self.interrupt_after:
                raise KeyboardInterrupt


class Env:
    def __init__(self, tmp, mp):
        self.tmp, self.origin, self.top = tmp, tmp / "origin.git", tmp / "work"
        self.gh_dir, self.state, self.bin = tmp / "gh", tmp / "state", tmp / "bin"
        for d in (self.gh_dir, self.state, self.bin):
            d.mkdir()
        sh(tmp, "git", "init", "-q", "--bare", "-b", "main", str(self.origin))
        sh(tmp, "git", "init", "-q", "-b", "main", str(self.top))
        for k, v in (("user.name", "t"), ("user.email", "t@t"), ("commit.gpgsign", "false")):
            sh(self.top, "git", "config", k, v)
        self.write(".claude/cirun-targets.json", json.dumps(TARGETS))
        self.write(".github/workflows/cirun.yml", WORKFLOW)
        self.write("a.txt", "one\n")
        self.write("gone.txt", "bye\n")
        sh(self.top, "git", "add", "-A")
        sh(self.top, "git", "commit", "-q", "-m", "init")
        sh(self.top, "git", "remote", "add", "origin", "https://github.com/acme/Widget.git")
        sh(self.top, "git", "config", f"url.file://{self.origin}.insteadOf", "https://github.com/acme/Widget.git")
        sh(self.top, "git", "push", "-q", "origin", "main")
        sh(self.top, "git", "fetch", "-q", "origin")
        sh(self.top, "git", "remote", "set-head", "origin", "main")
        (self.bin / "gh").write_text(f'#!/bin/sh\nexec {sys.executable} {HERE}/cirun_fake_gh.py "$@"\n')
        (self.bin / "gitleaks").write_text("#!/bin/sh\nexit $" "{FAKE_GITLEAKS_RC:-0}\n")
        for f in ("gh", "gitleaks"):
            (self.bin / f).chmod(0o755)
        git = shutil.which("git")
        assert git, "git is not on PATH"
        os.symlink(git, self.bin / "git")
        for k, v in (("PATH", f"{self.bin}:/usr/bin:/bin"), ("GOVRUN_STATE_DIR", str(self.state)), ("FAKE_GH_DIR", str(self.gh_dir)),
                     ("GIT_CONFIG_GLOBAL", "/dev/null"), ("GIT_CONFIG_NOSYSTEM", "1"), ("CIRUN_POLL_S", "15")):
            mp.setenv(k, v)
        self.clock = Clock()
        mp.setattr(L, "now", self.clock.now)
        mp.setattr(L, "sleep", self.clock.sleep)
        self.gh_state({})

    def write(self, rel, text):
        p = self.top / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def gh_state(self, upd=None):
        p = self.gh_dir / "state.json"
        s = json.loads(p.read_text()) if p.exists() else {}
        s.update(upd or {})
        p.write_text(json.dumps(s))
        return s

    def view(self, *seq):
        self.gh_state({"view_seq": list(seq), "view_idx": -1})

    def done(self, conclusion="success"):
        return {"status": "completed", "conclusion": conclusion, "jobs": [], "createdAt": L.iso(self.clock.now())}

    def pass_run(self, shards=1, exit_codes=None, junit=None, shard_extra=None, **summary):
        sh_ = [{"i": i + 1, "exit": (exit_codes or [0] * shards)[i], "duration_s": 1.0, **(shard_extra or {})} for i in range(shards)]
        self.view(self.done())
        self.gh_state({"artifact": {"summary": {"exit": 0, "shards": sh_, **summary}, "junit": junit or {}}})

    def snap(self):
        """What a snapshot must leave alone: porcelain, HEAD, the real index bytes."""
        idx = sh(self.top, "git", "rev-parse", "--path-format=absolute", "--git-path", "index")
        return (sh(self.top, "git", "status", "--porcelain", "-uall"), sh(self.top, "git", "rev-parse", "HEAD"),
                subprocess.run(["shasum", "-a", "256", idx], capture_output=True, text=True, check=True).stdout.split()[0])

    def cirun(self, capsys, *args):
        capsys.readouterr()
        code = cirun.main(["--repo", str(self.top), "--json", *args])
        cap = capsys.readouterr()
        lines = [ln for ln in cap.out.split("\n") if ln.strip()]
        return code, json.loads(lines[-1]), cap.err

    def origin_refs(self):
        return sh(self.origin, "git", "for-each-ref", "refs/heads/cirun").splitlines()

    def ledgers(self):
        return [json.loads(p.read_text()) for p in sorted(self.state.glob("cirun/*/*/*.json"))]

    def log(self):
        return self.gh_state()["log"]
