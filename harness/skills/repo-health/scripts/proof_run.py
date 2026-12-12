#!/usr/bin/env python3
"""proof_run.py: the deterministic half of the repo-health `correctness` goal.

  prepare <repo> --area A --paths a,b [--commit SHA] [--test ARGV] [--read DIRS] [--kind real|eval]
      makes a run folder holding a read-only copy of the committed code (never your checkout);
  run <run-dir> [--timeout S] [--smoke FILE]
      runs each claimed test file twice from copy/ in a sandbox (network blocked, reads and
      writes confined) and writes results.json: proven, not_proven or not_run per defect;
  results <run-dir>
      prints results.json, refusing it when its inputs hash no longer matches the files.

Run folder: ~/.gearbox-state/repo-health-correctness/<name>/<YYYYMMDD-HHMMSS>-<area-slug>/ (0700), with
run.json, copy/, tests/, out/, prompt.md, proof.md, claims.json, results.json. The folder is
not under ~/.gearbox-state/repo-health/, which exposure.py scans. One line per run goes to
~/.gearbox-state/repo-health-correctness/runs.ndjson.

Settings file in the target: `.claude/invariants.md` (parsed by correctness_areas.parse_invariants).
The test command alone sets how the report is read: pytest with --junitxml, or node --test with the junit
reporter (proof_verdict.report_form). Any other command is refused at prepare and not_proven at run.
A pytest command gets `-p no:unittest --tb=short` appended: unittest.TestCase tests are not collected, and an
assertion counts only when it starts at the claimed test function (see proof_verdict).

WHAT `proven` DOES NOT MEAN: this script checks that a test the agent wrote fails with an
assertion on the copy while its controls pass, twice, offline. It cannot know that the rule
the test asserts is itself right. The main session and the owner judge that. `known` is a
label and never part of the verdict. Only `proven` is a finding.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import correctness_areas as areas
import proof_sandbox as sb
import proof_verdict as pv
import runlog
from common import check_depth

root_dir, _csv = areas.root_dir, areas._csv


class ProofError(ValueError):
    """A named error: the message says what to fix."""


def git(repo, *args, ok=(0,)):
    p = subprocess.run(sb.git_argv(repo, *args), capture_output=True, text=True, env=sb.git_env())
    if p.returncode not in ok:
        raise ProofError(f"git {' '.join(args[:2])} failed in {repo}: {p.stderr.strip()[:200]}")
    return p.stdout


def _areas(read, repo):
    """read(repo), a correctness_areas reader, its named error raised as a ProofError."""
    try:
        return read(repo)
    except areas.InvariantsError as e:
        raise ProofError(str(e)) from None


def parse_invariants(repo):
    return _areas(areas.parse_invariants, repo)


def split_command(text, **fill):
    """(argv, env): shlex split, leading PYTHONPATH=... assignment moved to env, placeholders filled."""
    toks, env = [], {}
    for t in shlex.split(text):
        for k, v in fill.items():
            t = t.replace("{" + k + "}", str(v))
        toks.append(t)
    while toks and re.match(r"^[A-Z_]+=", toks[0]):
        k, _, v = toks.pop(0).partition("=")
        if k != "PYTHONPATH":
            raise ProofError(f"only PYTHONPATH may be set in a test command, not {k}")
        env[k] = v
    if not toks:
        raise ProofError("the test command is empty")
    return toks, env


# {run} (the run folder) is an addition: pytest needs `--confcutdir {run}` so it never scans HOME
FORM_HELP = ("the test command has no known report form: use `<python> -m pytest ... --junitxml={junit} {tests}`, "
             "`pytest ... --junitxml={junit} {tests}` or `node --test --test-reporter=junit "
             "--test-reporter-destination={junit} {tests}`")


def command_form(text):
    """The report form the test command sets ('pytest' or 'node'), or None. Only the command decides it."""
    return pv.report_form(split_command(text, run="", copy="", repo="", tests="")[0], "{junit}")


def check_command(text):
    if not text:
        raise ProofError("no test command: pass --test or add a `test:` line to .claude/invariants.md")
    for need in ("{tests}", "{junit}"):
        if need not in text:
            raise ProofError(f"the test command must contain {need}")
    if command_form(text) is None:
        raise ProofError(FORM_HELP)


def tree_hash(root, skip=(".git",)):
    h = hashlib.sha256()
    root = Path(root)
    if root.is_symlink():
        raise ProofError(f"{root} is a link: the run folder is never read through one")
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in skip)
        for f in sorted(fns):
            p = Path(dp) / f
            h.update(str(p.relative_to(root)).encode() + b"\0")
            if p.is_symlink():
                h.update(b"L" + os.readlink(p).encode())
            elif p.is_file():
                h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def dirty_files(repo, paths):
    """Files of the area that differ from HEAD, untracked ones too, found without `git status`.

    Status runs the target's clean filters, so this hashes the files itself.
    shortcut: a file that a filter (LFS, eol) maps back to HEAD counts as dirty and a mode-only change
    does not; fine for a report field, use status in a sandbox if dirty ever decides a verdict."""
    algo = git(repo, "rev-parse", "--show-object-format").strip()
    head = {}
    for rec in filter(None, git(repo, "ls-tree", "-r", "-z", "HEAD", "--", *paths).split("\0")):
        meta, name = rec.split("\t", 1)
        head[name] = meta.split()[0::2]                     # [mode, oid]
    listed = git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *paths)
    dirty = {n for n in listed.split("\0") if n and n not in head}
    for name, (mode, oid) in head.items():
        f = repo / name
        try:
            st = os.lstat(f)
            if mode == "120000" and stat.S_ISLNK(st.st_mode):
                data = os.fsencode(os.readlink(f))
            elif mode in ("100644", "100755") and stat.S_ISREG(st.st_mode):
                data = f.read_bytes()
            else:
                data = None                                 # type changed, or a submodule: not compared
        except OSError:
            data = None
        if mode != "160000" and (data is None or hashlib.new(algo, b"blob %d\0" % len(data) + data).hexdigest() != oid):
            dirty.add(name)
    return sorted(dirty)[:200]


def inputs_hash(run):
    h = hashlib.sha256(tree_hash(run / "tests").encode())
    try:
        data = sb.read_file(run / "claims.json")
    except sb.SandboxError:
        data = b"\0not a file"                   # a link or a folder: hashed as such, never followed
    h.update(hashlib.sha256(data).digest() if data is not None else b"none")
    return h.hexdigest()


def resolve_test(run, name):
    """The test file `name` under run/tests, or ProofError: no absolute path, `..`, NUL or symlink on any part."""
    t = Path(run) / "tests"
    if not isinstance(name, str) or not name or "\x00" in name:
        raise ProofError(f"unsafe test path: {name!r}")
    rel = Path(name)
    if rel.is_absolute() or ".." in rel.parts:
        raise ProofError(f"unsafe test path: {name!r}")
    if t.is_symlink():
        raise ProofError(f"test path goes through a symlink: {name!r}")
    p = t
    for part in rel.parts:                          # each part spelled exactly as its folder lists it
        try:
            listed = part in os.listdir(p)
        except OSError:
            listed = False
        if not listed:
            raise ProofError(f"test file not found inside tests/ as spelled (letter case counts): {name!r}")
        p = p / part
        if p.is_symlink():
            raise ProofError(f"test path goes through a symlink: {name!r}")
    if not (t / name).resolve().is_relative_to(t.resolve()) or not (t / name).is_file():
        raise ProofError(f"test file not found inside tests/: {name!r}")
    return t / name


def check_outside(run, repo):
    """ProofError when the run folder is the target or inside it; prepare, run and --smoke check it before
    any write, because a run folder can be moved after prepare. Decided by file identity, so another letter
    case or a firmlink of the target is still the target."""
    run, repo = Path(run).resolve(), Path(repo).resolve()
    if sb.inside(run, repo):
        raise ProofError(f"run folder {run} would be inside the target {repo}")


def make_run_dir(repo, area, now=None):
    repo = Path(repo).resolve()
    parent = (root_dir() / runlog.runs_parent(repo).name).resolve()
    check_outside(parent, repo)
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    slug = re.sub(r"[^a-z0-9]+", "-", area.lower()).strip("-") or "area"
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    for i in range(100):
        leaf = parent / (f"{stamp}-{slug}" + (f"-{i}" if i else ""))
        try:
            os.mkdir(leaf, 0o700)
        except FileExistsError:
            continue
        for d in ("tests", "out"):
            (leaf / d).mkdir(mode=0o700)
        return leaf
    raise ProofError("could not make a run folder")


def prepare(repo, area, paths, commit=None, test=None, read=None, kind="real"):
    repo = Path(repo).resolve()
    if kind not in ("real", "eval"):
        raise ProofError("kind must be real or eval")
    if not paths:
        raise ProofError("no paths for the area")
    roots = _areas(areas.root_commits, repo)
    cfg = parse_invariants(repo)
    test = test or cfg["test"]
    check_command(test)
    read_raw = read if read is not None else (cfg["read"] or [])
    read_dirs = [str(sb.check_read_dir(d.replace("{repo}", str(repo)), repo)) for d in read_raw]
    sha = git(repo, "rev-parse", "--verify", f"{commit or 'HEAD'}^{{commit}}").strip()
    dirty = dirty_files(repo, paths)
    run = make_run_dir(repo, area)
    copy = run / "copy"
    copy.mkdir()
    git(copy, "init", "-q")
    git(copy, "fetch", "-q", "--depth", "1", f"file://{repo}", sha)
    git(copy, "checkout", "-q", "--detach", "FETCH_HEAD")
    not_covered = []
    if any(line.startswith("160000") for line in git(copy, "ls-files", "--stage").splitlines()):
        not_covered.append("submodules")
    if git(copy, "grep", "-l", "filter=lfs", "--", ".gitattributes", ok=(0, 1)).strip():
        not_covered.append("LFS files (pointer files only)")
    for dp, dns, fns in os.walk(copy):
        for n in dns + fns:
            q = Path(dp) / n
            if not q.is_symlink():
                q.chmod(q.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    copy.chmod(0o500)
    meta = {"repo": str(repo), "repo_key": roots[0], "repo_roots": roots, "commit": sha, "area": area, "paths": paths,
            "dirty": dirty, "not_covered": not_covered, "test": test, "read": read_dirs, "kind": kind,
            "started": datetime.now().isoformat(timespec="seconds"), "refuted": []}
    sb.write_file(run / "run.json", json.dumps(meta, indent=2).encode())
    return run


def _pairs(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("an object repeats a key")
    return d


def _refuse_constant(c):
    raise ValueError(f"{c} is not JSON")


def _finite(s):
    f = float(s)
    if f in (float("inf"), float("-inf")):
        raise ValueError(f"{s[:40]} is out of range")
    return f


def strict_loads(text):
    """The one decoder of run folder files (claims.json above all), for start, the runner, finish and the log:
    depth checked first, then no NaN or Infinity, no number out of range and no repeated key at any depth."""
    check_depth(text)
    return json.loads(text, object_pairs_hook=_pairs, parse_constant=_refuse_constant, parse_float=_finite)


def _load(run, name, want):
    try:
        raw = sb.read_file(run / name)                  # SandboxError for a link: never followed
        v = None if raw is None else strict_loads(raw.decode())
    except (OSError, ValueError) as e:
        raise ProofError(f"cannot read {name}: {e}") from None
    if raw is None:
        raise ProofError(f"cannot read {name}: it is missing")
    if not isinstance(v, want):
        raise ProofError(f"{name} has the wrong shape")
    return v


def one_run(run, meta, sandbox, test_file, tag, timeout, form):
    """Run one test file once and read its report as `form`; {status, rc, form, cases, reason}."""
    junit = run / "out" / f"{tag}.xml"
    try:
        sb.unlink_in_dir(run / "out", junit.name)
    except sb.SandboxError as e:
        return {"status": "no_report", "reason": f"out/ cannot be used: {e}"}
    argv, env_extra = split_command(meta["test"], run=run, copy=run / "copy", repo=meta["repo"], tests=test_file, junit=junit)
    if form == "pytest":
        argv += pv.PYTEST_EXTRA
    env = sb.build_env(run, env_extra.get("PYTHONPATH"))
    try:
        rc, timed_out = sb.run_proc(sandbox.wrap(argv), run / "copy", env, timeout, run / "logs" / f"{tag}.log")
    except (OSError, sb.SandboxError) as e:
        return {"status": "no_report", "reason": f"logs/ cannot be used: {e}"}
    if timed_out:
        return {"status": "timeout", "reason": f"timed out after {timeout}s"}
    r = {"status": "ended", "rc": rc, "form": form}
    try:
        r["cases"] = pv.parse_report(junit, form, body=(run / "copy", test_file))
        pv.mark_test_file(r["cases"], form, argv, run / "copy", test_file)
    except pv.ReportError as e:
        hint = " (the sandbox denies bind and listen: a tool that opens a socket at start-up, such as pytest-rerunfailures, needs a flag like `-p no:rerunfailures` in the test command)"
        return {"status": "no_report", "rc": rc, "reason": str(e) + hint}
    return r


def get_sandbox(run, meta):
    repo = Path(meta["repo"])
    try:
        argv0 = split_command(meta["test"], run=run, copy=run / "copy", repo=repo, tests="t", junit="j")[0][0]
        prefix = sb.interpreter_prefix(argv0, run, repo)
        read_dirs = [sb.check_read_dir(d, repo) for d in meta["read"]]
    except sb.SandboxError as e:
        return sb.Sandbox(False, str(e))
    return sb.make_sandbox(run, repo, read_dirs, [prefix] if prefix else [])


def smoke(run, name, timeout=900):
    run = Path(run).resolve()
    meta = _load(run, "run.json", dict)
    check_outside(run, meta["repo"])
    form = command_form(meta["test"])
    if form is None:
        return {"ok": False, "reason": FORM_HELP}
    box = get_sandbox(run, meta)
    if not box.ok:
        return {"ok": False, "reason": box.reason}
    r = one_run(run, meta, box, resolve_test(run, name), "smoke", timeout, form)
    good = r["status"] == "ended" and r["rc"] == 0 and bool(r["cases"]) and all(c["outcome"] == "passed" for c in r["cases"])
    return {"ok": good, "network_blocked": box.network_blocked, "run": r}


def _intents(claims):
    """{invariant id: intent}; an intent that is not text is kept as None, so its defect is refused by name."""
    invs = claims.get("invariants")
    return {i["id"]: i.get("intent") if isinstance(i.get("intent"), str) else None
            for i in (invs if isinstance(invs, list) else []) if isinstance(i, dict) and isinstance(i.get("id"), str)}


def _write_results(run, out):
    sb.write_file(run / "results.json", json.dumps(out, indent=2).encode())     # replaces a link, never follows it
    return out


def run_all(run, timeout=900):
    """Judge every claimed defect and write results.json. A malformed claims.json never ends in a traceback:
    a bad defect is not_proven by name, and a file with no defects list writes an empty results.json first."""
    run = Path(run).resolve()
    meta = _load(run, "run.json", dict)
    check_outside(run, meta["repo"])
    try:
        claims = _load(run, "claims.json", dict)
        if not isinstance(claims.get("defects"), list):
            raise ProofError("claims.json has no defects list")
    except ProofError:
        _write_results(run, {"network_blocked": False, "defects": [], "inputs_sha256": inputs_hash(run)})
        raise
    invs = _intents(claims)
    form = command_form(meta["test"])
    before = (tree_hash(run / "copy"), inputs_hash(run))
    box = get_sandbox(run, meta) if form else sb.Sandbox(False, FORM_HELP)
    refuted = meta.get("refuted")
    refuted = [r for r in refuted if isinstance(r, dict)] if isinstance(refuted, list) else []
    results, runs = [], {}
    for d in claims["defects"]:
        if not isinstance(d, dict):
            results.append({"id": None, "root_cause": None, "known": False, "cases": [], "verdict": "not_proven",
                            "reason": "a defect in claims.json is not an object"})
            continue
        base = {"id": d.get("id"), "root_cause": d.get("root_cause"), "known": bool(d.get("known")), "cases": []}
        if not box.ok:
            results.append({**base, "verdict": "not_proven" if form is None else "not_run", "reason": box.reason})
            continue
        tf = d.get("test_file")
        try:
            path = resolve_test(run, tf)
        except ProofError as e:
            results.append({**base, "verdict": "not_proven", "reason": str(e)})
            continue
        if tf not in runs:
            runs[tf] = [one_run(run, meta, box, path, f"run{i}-{len(runs)}", timeout, form) for i in (1, 2)]
        changed = (tree_hash(run / "copy"), inputs_hash(run)) != before
        ctx = {"invariants": invs, "copy": run / "copy", "paths": meta["paths"], "changed": changed,
               "refuted": refuted, "runs": runs[tf]}
        v, why, cases = pv.judge(d, ctx)
        attempts = [{"status": r["status"], "reason": r.get("reason")} for r in runs[tf]]   # timeout, no_report
        results.append({**base, "verdict": v, "reason": why, "cases": cases, "attempts": attempts})
    after = (tree_hash(run / "copy"), inputs_hash(run))
    whole = "copy, tests or claims changed during the run" if after != before else pv.file_problem(claims)
    for r in results:
        if whole and r["verdict"] == "proven":
            r.update(verdict="not_proven", reason=whole)
    out = _write_results(run, {"network_blocked": box.network_blocked, "defects": results, "inputs_sha256": after[1]})
    root_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    line = {"at": datetime.now().isoformat(timespec="seconds"), "run": str(run), "repo_key": meta["repo_key"],
            "commit": meta["commit"], "area": meta["area"], "kind": meta["kind"],
            "verdicts": [r["verdict"] for r in results]}
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
    fd = os.open(root_dir() / "runs.ndjson", flags, 0o600)  # single-writer: append open; the write holds flock
    with os.fdopen(fd, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)              # released when the file closes
        fh.write(json.dumps(line) + "\n")
    return out


def read_results(run):
    """results.json, or ProofError when tests/ or claims.json changed since the run."""
    run = Path(run).resolve()
    res = _load(run, "results.json", dict)
    if res.get("inputs_sha256") != inputs_hash(run):
        raise ProofError("results.json is stale: tests/ or claims.json changed since the run")
    return res


CLEAN_MARK = "PROOF_RUN_CLEAN"
# PATH finds git and the interpreter; HOME is where git reads its config; LANG and LC_ALL keep
# git and python output stable; CLEAN_MARK (this process id: execve keeps it) stops a second restart.
# Nothing else is passed on.
CLEAN_KEYS = ("PATH", "HOME", "LANG", "LC_ALL")


def clean_env(env=None):
    env = os.environ if env is None else env
    return {**{k: env[k] for k in CLEAN_KEYS if k in env}, CLEAN_MARK: str(os.getpid())}


def reexec_clean():
    """Restart this process once with the allow-list environment, so a test cannot read the caller's
    variables from this process through sysctl KERN_PROCARGS2. Programs above this one stay readable.
    The marker holds this process id, which execve keeps: a marker inherited from a caller names another
    process, so it never skips the restart. (A check of the variable names cannot be used: python and
    CoreFoundation add LC_CTYPE and __CF_USER_TEXT_ENCODING at start, so it would restart forever.)"""
    if os.environ.get(CLEAN_MARK) == str(os.getpid()):
        return                              # this very process was restarted clean: no loop
    os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], clean_env())


def main(argv=None):
    if argv is None:
        reexec_clean()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("repo")
    p.add_argument("--area", required=True)
    p.add_argument("--paths", required=True)
    p.add_argument("--commit")
    p.add_argument("--test")
    p.add_argument("--read")
    p.add_argument("--kind", default="real")
    r = sub.add_parser("run")
    r.add_argument("run_dir")
    r.add_argument("--timeout", type=int, default=900)
    r.add_argument("--smoke")
    s = sub.add_parser("results")
    s.add_argument("run_dir")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "prepare":
            run = prepare(a.repo, a.area, _csv(a.paths), a.commit, a.test,
                          _csv(a.read) if a.read is not None else None, a.kind)
            print(run)
            dirty = _load(run, "run.json", dict)["dirty"]       # hashed by dirty_files, never `git status`
            # json: a target's file name may hold a newline or ESC that would fake lines in the session's view
            print(f"uncommitted in the area: {json.dumps(dirty) if dirty else 'none'}", file=sys.stderr)
        elif a.cmd == "run" and a.smoke:
            res = smoke(Path(a.run_dir), a.smoke, a.timeout)
            print(json.dumps(res, indent=2))
            return 0 if res["ok"] else 1
        elif a.cmd == "run":
            print(json.dumps(run_all(a.run_dir, a.timeout), indent=2))
        else:
            print(json.dumps(read_results(a.run_dir), indent=2))
    except (ProofError, sb.SandboxError) as e:
        print(f"proof_run: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
