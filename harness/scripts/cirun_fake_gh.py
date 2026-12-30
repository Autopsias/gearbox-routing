#!/usr/bin/env python3
"""Test double for the gh CLI (stands in for GitHub in test_cirun*.py). State lives in $FAKE_GH_DIR/state.json.

Supports only what cirun calls: api, workflow run, run list|view|cancel|download. Tests preload state keys:
visibility, runson (the runner variable), runson_fail, listed (the newest runs), now and now_of {run id: ...} (changes to what GitHub says of a finished run), dispatch ("404"), lost (no run ever appears), view_seq (list of run-view answers, last one repeats),
fails {"api"|"workflow"|"list"|"view": [error text, ...]} (one is used per call; "started: ..." starts the run and loses the answer),
runs {id: {branch, sha, status}}, artifact {summary: {...}, junit: {i: [failing ids]}}.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

D = Path(os.environ["FAKE_GH_DIR"])
S = json.loads((D / "state.json").read_text())
S.setdefault("log", [])
S["log"].append(sys.argv[1:])
a = sys.argv[1:]


def save():
    (D / "state.json").write_text(json.dumps(S))


def opt(flag, multi=False):
    vals = [a[i + 1] for i, x in enumerate(a) if x == flag]
    return vals if multi else (vals[0] if vals else None)


def out(text, code=0):
    save()
    print(text, file=sys.stdout if code == 0 else sys.stderr)
    sys.exit(code)


VALUE_FLAGS = {"-R", "-b", "-e", "-c", "-w", "--json", "--jq", "--ref", "-f", "-n", "-D", "-L"}
POSITIONALS = {"api": 2, "workflow": 3, "run": 3}  # words that are not flags or flag values, subcommand words included


def strict_parse():
    """Parse like gh: a flag's value is the next argv item; -R takes owner/name; a stray word is an unknown command."""
    pos, i = [], 0
    while i < len(a):
        if a[i] in VALUE_FLAGS:
            if i + 1 >= len(a) or (a[i] == "-R" and not re.fullmatch(r"[\w.-]+/[\w.-]+", a[i + 1])):
                out(f"fake gh: invalid value for flag {a[i]}: {a[i + 1:i + 2]}", 1)
            i += 2
        else:
            pos += [a[i]] if a[i] != "--paginate" else []
            i += 1
    want = POSITIONALS.get(pos[0], 0) - (1 if a[:2] == ["run", "list"] else 0)
    if len(pos) != want:
        out(f"fake gh: unknown command {pos[want:]} for gh {' '.join(pos[:2])}", 1)


def planned_fail():
    """The next error text a test planned for this subcommand, or "". A "started: " text comes back: that call works and then loses its answer."""
    fails = (S.get("fails") or {}).get(a[1] if a[0] == "run" else a[0])
    text = fails.pop(0) if fails else ""
    if text and not text.startswith("started: "):
        out(text, 1)
    return text


strict_parse()
fail = planned_fail()
if a[:1] == ["api"] and a[-3].endswith("/actions/variables"):
    out("HTTP 403: Forbidden", 1) if S.get("runson_fail") else out(S.get("runson", ""))
if a[:1] == ["api"]:
    out(S.get("visibility", "private"))
if a[:2] == ["workflow", "run"]:
    if S.get("dispatch"):
        out(f"HTTP {S['dispatch']}: Not Found", 1)
    ref = opt("--ref")
    sha = subprocess.run(["git", "ls-remote", f"https://github.com/{opt('-R')}.git", f"refs/heads/{ref}"], capture_output=True, text=True, check=True).stdout.split("\t")[0]
    rid = S["next_id"] = S.get("next_id", 1000) + 1
    S.setdefault("runs", {})[str(rid)] = {"branch": ref, "sha": sha, "status": "queued", "url": f"https://github.com/x/y/actions/runs/{rid}",
                                          "inputs": dict(kv.split("=", 1) for kv in opt("-f", True))}
    S.setdefault("dispatches", []).append(S["runs"][str(rid)]["inputs"] | {"ref": ref})
    if fail:
        out(fail, 1)
    out(f"https://github.com/x/y/actions/runs/{rid}")
if a[:2] == ["run", "list"] and not opt("-b"):  # the check of an earlier pass
    out(json.dumps(S.get("listed", [])[:int(opt("-L"))]))
if a[:2] == ["run", "list"]:
    rows = [{"databaseId": int(i), "headSha": r["sha"], "url": r["url"], "status": r["status"]} for i, r in S.get("runs", {}).items()
            if r["branch"] == opt("-b") and (opt("-c") in (None, r["sha"]))]
    out(json.dumps([] if S.get("lost") else rows))
if a[:2] == ["run", "view"]:
    if S.get("view_fail"):
        out("HTTP 502: bad gateway", 1)
    r = S["runs"].get(a[2], {})
    if "headSha" in opt("--json"):  # the check of an earlier pass; the run starts and ends at the (fake) time in its attempt id
        t = r.get("inputs", {}).get("attempt", "20260101T000000Z")
        at = f"{t[:4]}-{t[4:6]}-{t[6:8]}T{t[9:11]}:{t[11:13]}:{t[13:15]}Z"
        out(json.dumps({"headSha": r.get("sha"), "status": "completed", "conclusion": "success", "attempt": 1, "startedAt": at, "updatedAt": at,
                        **S.get("now", {}), **S.get("now_of", {}).get(a[2], {})}))
    seq = S.get("view_seq")
    if seq and not r.get("own_status"):
        i = S["view_idx"] = S.get("view_idx", -1) + 1
        v = seq[min(i, len(seq) - 1)]
        r["status"] = v["status"]
        out(json.dumps(v))
    out(json.dumps({"status": r.get("status", "completed"), "conclusion": None, "jobs": []}))
if a[:2] == ["run", "cancel"]:
    if S.get("cancel_fail"):
        out("HTTP 502: bad gateway", 1)
    S.setdefault("cancels", []).append(int(a[2]))
    out("")
if a[:2] == ["run", "download"]:
    art = S.get("artifact")
    if not art:
        out("no artifact named cirun-result", 1)
    run = S["runs"][a[2]]
    dest = Path(opt("-D"))
    summ = {"exit": 0, "failed": [], "no_report": [], "duration_s": 1.0, "sha": run["sha"], "attempt": run["inputs"]["attempt"], "error": None}
    summ.update(art["summary"])
    (dest / "summary.json").write_text(json.dumps(summ))  # single-writer: a test double in the test's own temp folder
    for i, ids in (art.get("junit") or {}).items():
        cases = "".join(f'<testcase classname="{t.split("::")[0]}" name="{t.split("::")[1]}"><failure message="x"/></testcase>' for t in ids)
        (dest / f"junit-{i}.xml").write_text(f'<testsuites><testsuite tests="{len(ids) + 1}"><testcase classname="t.A" name="test_ok"/>{cases}</testsuite></testsuites>')  # single-writer: as above
    out("")
out(f"fake gh: unsupported {a}", 2)
