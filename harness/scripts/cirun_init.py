#!/usr/bin/env python3
"""cirun init and cirun doctor: put the AWS test lane in any repository, and check it (contract section 11).

init writes .github/workflows/cirun.yml from scripts/cirun_template.yml, a starter .claude/cirun-targets.json and, for each --gate, the
remote lines in .claude/eval-gates.json. It prints a diff of every change before it writes, never overwrites this repository's own block
of setup steps and services, never commits and never pushes. doctor is read-only apart from one git fetch of the default branch.
"""
import argparse
import difflib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import cirun_lib as L
from cirun_lib import Fail

TEMPLATE = Path(__file__).resolve().parent / "cirun_template.yml"
WORKFLOW = ".github/workflows/cirun.yml"
GATES = ".claude/eval-gates.json"
# The repository part of cirun.yml is two stretches between fixed lines of the judge part. There are no marker lines on purpose:
# gearbox's own workflow must stay byte-identical to what the template makes of it (any change to that blob stops every run, contract section 4).
SERVICES = ("    timeout-minutes: 130\n", "    strategy:\n")  # job-level `services:` of the shard job
OLD_SERVICES = ("fromJSON(needs.prepare.outputs.minutes || '10') }}\n", "    strategy:\n")  # until 2026-12-25, for a refresh
SETUP = ("          fetch-depth: 0\n", "      - name: Run the target\n")  # setup steps between the checkout and the runner


def split(text):
    """((judge before, between, after), services, setup), or None when an anchor is missing or repeated."""
    spans = []
    for a, b in (OLD_SERVICES if OLD_SERVICES[0] in text else SERVICES, SETUP):
        if text.count(a) != 1 or text.count(b) != 1:
            return None
        spans.append((text.index(a) + len(a), text.index(b)))
    (i1, j1), (i2, j2) = spans
    if not i1 <= j1 <= i2 <= j2:
        return None
    return (text[:i1], text[j1:i2], text[j2:]), text[i1:j1], text[i2:j2]


def render(judge, services, setup):
    return judge[0] + services + judge[1] + setup + judge[2]


def labels(judge):
    return [label for part in judge for _, label in L.RUNNER.findall(part)]


def with_runner(judge, label):
    """The judge part with this machine in each job."""
    return tuple(L.RUNNER.sub(lambda m: m[1] + label, part) for part in judge)


def default_branch(top):
    """The default branch of cirun's remote (main, master, ...), or None when it cannot be read."""
    try:
        cp = L.run(["git", "ls-remote", "--symref", L.remote(top), "HEAD"], cwd=top, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"^ref: refs/heads/(\S+)\tHEAD$", cp.stdout, re.M) if cp.returncode == 0 else None
    return m.group(1) if m else None


# ---- init ----
def _targets_text(named):
    targets = {n: {"argv": ["bash", "-c", c], "cwd": ".", "shards": 1, "timeout": 1800, "report": "none"} for n, c in named}
    targets = targets or {"default": {"argv": ["make", "test"], "cwd": ".", "shards": 1, "timeout": 1800, "report": "none"}}
    return json.dumps({"version": 1, "workflow": "cirun.yml", "public": False, "targets": targets}, indent=2) + "\n"


def _gate_text(text, gate, target, t):
    """Insert the three remote lines right after the gate's opening brace; the rest of the file stays byte for byte."""
    m = list(re.finditer(r'^( *)%s: \{[ \t]*\n' % re.escape(json.dumps(gate)), text, re.M))
    if len(m) != 1:
        raise Fail(2, "bad_input", f"{GATES}: cannot find the line '\"{gate}\": {{' once; add remote, remote_timeout and remote_pin by hand")
    pin = {"argv": t["argv"], "cwd": t.get("cwd", ".")}
    lines = (f'"remote": {json.dumps(target)},', f'"remote_timeout": {t.get("timeout", 1800)},', f'"remote_pin": {json.dumps(pin)},')
    return text[:m[0].end()] + "".join(f"{m[0].group(1)}  {ln}\n" for ln in lines) + text[m[0].end():]


def _workflow_text(old, runner, notes):
    """The new text of the workflow file; `old` is its present text or None."""
    tj, tsvc, tsetup = split(TEMPLATE.read_text())
    mine = split(old) if old is not None else (tj, tsvc, tsetup)
    if mine is None:
        raise Fail(2, "bad_input", f"{WORKFLOW} exists but has no recognisable repository part; move it aside or edit it by hand")
    kept = {x for x in labels(mine[0]) if not x.startswith("runs-on=")}
    label = runner or (kept.pop() if len(kept) == 1 else "aws")
    if old is None and not runner:
        notes.append("the tests run on RunsOn machines in your AWS account; for GitHub's own machines: --runner ubuntu-latest")
    if old is not None and (mine[1], mine[2]) != (tsvc, tsetup):
        notes.append("kept this repository's own setup block")
    return render(tj if label == "aws" else with_runner(tj, label), mine[1], mine[2])


def plan_init(top, named_targets, gate_pairs, runner=None):
    """[(path, old text or None, new text)] for the files that change; raises Fail before anything is written.
    `runner` is the label of the machine, or "aws" for the template's own. None keeps a label that is not a RunsOn one."""
    top, out, notes = Path(top), [], []
    wf = top / WORKFLOW
    old = wf.read_text() if wf.exists() else None
    out.append((wf, old, _workflow_text(old, runner, notes)))
    tf = top / L.TARGET_FILE
    ttext = tf.read_text() if tf.exists() else _targets_text(named_targets)
    if not tf.exists():
        out.append((tf, None, ttext))
    elif named_targets:
        notes.append(f"{L.TARGET_FILE} exists: --target ignored")
    _, _, targets = L._check_header(ttext)
    for t in targets.values():
        L._check_target("starter", t)
    gf = top / GATES
    if gate_pairs and not gf.exists():
        raise Fail(2, "bad_input", f"{GATES} does not exist; --gate needs it")
    gtext, reg = (gf.read_text(), json.loads(gf.read_text())) if gate_pairs else ("", {})
    for gate, target in gate_pairs:
        if not isinstance(reg.get(gate), dict) or "argv" not in reg[gate] or target not in targets:
            raise Fail(2, "bad_input", f"--gate {gate}={target}: needs an argv gate in {GATES} and a target in {L.TARGET_FILE}")
        if reg[gate].get("expect"):
            raise Fail(2, "bad_input", f"--gate {gate}: it declares expect, an output match a remote run cannot supply")
        if "remote" in reg[gate]:
            notes.append(f"gate {gate} already declares remote: left alone")
            continue
        gtext = _gate_text(gtext, gate, target, targets[target])
    if gate_pairs and gtext != gf.read_text():
        json.loads(gtext)  # the edit must still be valid JSON
        out.append((gf, gf.read_text(), gtext))
    return [o for o in out if o[1] != o[2]], notes


def _refuse_links(top, paths):
    """A repository of somebody else can hold a link where init writes: never write outside the repository."""
    for path in paths:
        if path.resolve() != Path(top).resolve() / path.relative_to(top):
            raise Fail(2, "bad_input", f"{path} is a link or sits behind one; init writes only plain files of this repository")


def init(top, named_targets, gate_pairs, runner=None):
    _refuse_links(top, [Path(top) / rel for rel in (L.TARGET_FILE, WORKFLOW, GATES)])
    changes, notes = plan_init(top, named_targets, gate_pairs, runner)
    for path, old, new in changes:
        print("".join(difflib.unified_diff((old or "").splitlines(True), new.splitlines(True), f"a/{path.name}", f"b/{path.name}")), end="")
    for path, _old, new in changes:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new)  # single-writer: a person runs init by hand
    for n in notes:
        print(f"cirun init: {n}")
    print(f"cirun init: wrote {len(changes)} file(s); nothing committed or pushed. Edit the setup block in {WORKFLOW}, commit, and merge to "
          f"{default_branch(top) or 'the default branch'}: cirun runs only once the workflow is there. Then: cirun doctor --repo {top}")
    return 0


# ---- doctor ----
def _on_default_branch(top, rel):
    """(text, None) or (None, (status, why))."""
    if L.run(["git", "remote", "get-url", L.remote(top)], cwd=top).returncode:
        return None, ("MISSING", f"no {L.remote(top)} remote")
    b = default_branch(top)
    if not b:
        return None, ("unknown", f"cannot read {L.remote(top)}'s default branch")
    try:
        if L.run(["git", "fetch", "-q", L.remote(top), b], cwd=top, timeout=300).returncode:
            return None, ("unknown", f"git fetch {L.remote(top)} {b} failed")
    except subprocess.SubprocessError:
        return None, ("unknown", f"git fetch {L.remote(top)} {b} timed out")
    cp = L.run(["git", "show", f"FETCH_HEAD:{rel}"], cwd=top)
    return (cp.stdout, None) if cp.returncode == 0 else (None, ("MISSING", f"{rel} is not on {b}"))


def _pins(top, targets):
    text, why = _on_default_branch(top, GATES)
    if text is None:
        if why[0] == "MISSING" and not (Path(top) / GATES).exists():
            return "ok", "no gate registry"
        return why
    try:
        reg = json.loads(text)
    except ValueError as e:
        return "MISSING", f"{GATES} is not valid JSON: {e}"
    bad = []
    for name, g in reg.items():
        if not isinstance(g, dict) or not g.get("remote"):
            continue
        t, pin = targets.get(g["remote"]), g.get("remote_pin")
        if not isinstance(t, dict) or not isinstance(pin, dict):
            bad.append(f"{name}: no {'target ' + str(g['remote']) if not isinstance(t, dict) else 'remote_pin'}")
        elif (t.get("argv"), t.get("cwd", ".")) != (pin.get("argv"), pin.get("cwd", ".")):
            bad.append(f"{name}: remote_pin differs from target {g['remote']}")
    n = sum(isinstance(g, dict) and bool(g.get("remote")) for g in reg.values())
    return ("MISSING", "; ".join(bad)) if bad else ("ok", f"{n} remote gate(s) pinned" if n else "no gate declares remote")


def _code(text):
    return [ln.rstrip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def _install_step(template):
    """The template's 'Install gitleaks' step as comment-free lines."""
    m = re.search(r"^      - name: Install gitleaks\n.*?(?=^      - name: |\Z)", template, re.M | re.S)
    return _code(m.group(0)) if m else []


def _has_lines(text, want):
    """True when the non-comment lines of want appear in text as one unbroken run."""
    have = _code(text)
    return bool(want) and any(have[i:i + len(want)] == want for i in range(len(have) - len(want) + 1))


def doctor(top):
    """[(status, check, note)]; status is ok, MISSING or unknown. 'runson access' is advisory: always unknown from here."""
    top, rows, wf, targets = Path(top), [], "cirun.yml", {}
    ttext, twhy = _on_default_branch(top, L.TARGET_FILE)  # cirun reads the snapshot, so the committed file counts, not the local one
    if ttext is None:
        rows.append((twhy[0], "targets valid", twhy[1]))
    else:
        try:
            _, wf, targets = L._check_header(ttext)
            for k, t in targets.items():
                L._check_target(k, t)
            rows.append(("ok", "targets valid", ", ".join(targets)))
        except Fail as f:
            rows.append(("MISSING", "targets valid", f.msg))
    if L.run(["git", "check-ignore", "-q", L.TARGET_FILE], cwd=top).returncode == 0:
        rows.append(("MISSING", "targets not ignored", f"git ignores {L.TARGET_FILE}: the snapshot would not carry it"))
    text, why = _on_default_branch(top, f".github/workflows/{wf}")
    sp = split(text) if text is not None else None
    names = ("judge equals template", "gitleaks", "runner label", "no secrets")
    if text is None:
        rows.append((why[0], "workflow on default branch", why[1]))
        rows += [(why[0], n, "no workflow to read") for n in names]
    else:
        rows.append(("ok", "workflow on default branch", wf))
        tsp = split(TEMPLATE.read_text())
        rows.append(("ok", names[0], "") if sp and tsp and with_runner(sp[0], "") == with_runner(tsp[0], "") else
                    ("MISSING", names[0], "differs from scripts/cirun_template.yml (or no repository part): run cirun init"))
        block = (sp[1] + sp[2]) if sp else text
        has = _has_lines(block, _install_step(TEMPLATE.read_text()))
        local = shutil.which("gitleaks")
        rows.append(("ok", names[1], "") if has and local else
                    ("MISSING", names[1], "; ".join(w for w, bad in (("no gitleaks install in the workflow", not has), ("no gitleaks on PATH", not local)) if bad)))
        found = {"RunsOn on AWS" if x.startswith("runs-on=") else x for x in re.findall(r"^\s*runs-on:\s*(.*)$", text, re.M)}
        rows.append(("ok" if len(found) == 1 else "MISSING", names[2], ", ".join(sorted(found)) if len(found) == 1 else "the jobs name no machine or different ones: run cirun init"))
        rows.append(("MISSING", names[3], "the repository block reads secrets") if "secrets." in block else ("ok", names[3], ""))
    status, note = _pins(top, targets)
    rows.append((status, "each remote gate has a pin", note))
    if text is None or L.on_aws(text):
        rows.append(("unknown", "runson access", "advisory: the RunsOn app's access to this repository cannot be read from here; a green run proves it"))
    return rows


def main(argv):
    p = argparse.ArgumentParser(prog="cirun " + (argv[0] if argv else "init"), description=__doc__.split("\n")[0])
    p.add_argument("command", choices=("init", "doctor"))
    p.add_argument("--repo", default=".")
    p.add_argument("--target", action="append", default=[], metavar="NAME=COMMAND", help="init: starter target that runs COMMAND with bash -c (build, acceptance check; not pytest)")
    p.add_argument("--gate", action="append", default=[], metavar="GATE=TARGET", help="init: give this gate of .claude/eval-gates.json remote, remote_timeout and remote_pin")
    p.add_argument("--runner", metavar="LABEL", help="init: the machine of the tests: ubuntu-latest (GitHub's own), the label of your own runner, or aws (RunsOn; the default)")
    a = p.parse_args(argv)
    if a.runner is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", a.runner):
        p.error("--runner needs one label of letters, digits, . _ or -")
    pairs = []
    for key, vals in (("target", a.target), ("gate", a.gate)):
        for v in vals:
            n, _, rest = v.partition("=")
            if not L.NAME_RE.match(n) or not rest.strip():
                p.error(f"--{key} needs NAME=VALUE with a name of letters, digits, _ or -")
            pairs.append((key, n, rest.strip()))
    try:
        top = L.run(["git", "rev-parse", "--show-toplevel"], cwd=a.repo).stdout.strip()
    except OSError:
        top = ""
    if not top:
        print(f"cirun: 2 bad_input {a.repo} is not in a git working tree", file=sys.stderr)
        return 2
    if a.command == "init":
        try:
            return init(top, [(n, v) for k, n, v in pairs if k == "target"], [(n, v) for k, n, v in pairs if k == "gate"], a.runner)
        except Fail as f:
            print(f"cirun: {f.code} {f.reason} {f.msg}", file=sys.stderr)
            return f.code
    rows = doctor(top)
    for s, n, note in rows:
        print(f"{s:8} {n}" + (f": {note}" if note else ""))
    missing = sum(s == "MISSING" for s, _, _ in rows)
    unknown = sum(s == "unknown" and n != "runson access" for s, n, _ in rows)
    print(f"cirun doctor: {missing} missing, {unknown} unknown (the line runson access is only a note)")
    return 1 if missing else 4 if unknown else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
