#!/usr/bin/env python3
"""commit_verification_count.py - how many agent `git commit` calls had no verification?

For every Bash tool call that runs `git commit` in the last N days of Claude Code
transcripts (~/.claude/projects/*/*.jsonl and */*/subagents/*.jsonl), look back to the
last Edit/Write/MultiEdit/NotebookEdit of that transcript and classify what ran between:
  tests   a test command whose LAST result in that stretch passed
  run     the app was started or driven (browser tool, curl localhost, dev server, uat)
  review  a review skill / review agent / review gate
  none    nothing of the above (a failed test run not followed by a pass is none)
  no_edit the transcript made no edit before the commit (reported apart, not in `none`)
A write of a commit message, PR body or memory note is not an edit: it keeps the test
evidence (2026-12-11: 185 of 912 `none` commits were tested, then such a file was written).
`share_none_code` is the headline: `none` among commits whose last edit was a code or test file.

Usage:
  commit_verification_count.py [--days 30] [--no-subagents] [--out count.json]
                               [--rows-out rows.jsonl] [--projects-dir DIR]
  commit_verification_count.py --commit <sha>      # how was ONE commit verified?

Streams per file in worker processes, prints a progress line at least every 30 s.
Each tool call is counted once, by its tool_use id (a line can repeat).
shortcut: regex command classification, not a shell parser; upgrade if rows mislabel.
"""
import argparse
import json
import multiprocessing as mp
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
CLASSES = ("tests", "run", "review", "none", "no_edit")
COUNTS = CLASSES + ("commits", "code_commits", "code_none")
# shortcut: path patterns, not content; upgrade if a real source file lives under these names.
NOTE_FILE_RX = re.compile(r"/scratchpad/[^/]*\.(?:txt|md)$|/memory/[^/]*\.md$|/tmp/[^/]*\.(?:txt|md)$"
                          r"|/(?:commit|pr)[-_]?(?:msg|body|message)[^/]*\.(?:txt|md)$|/COMMIT_EDITMSG$")
CODE_FILE_RX = re.compile(r"\.(?:py|ts|tsx|js|jsx|mjs|sh|rs|go|sql|css)$")

_WRAP = r"(?:(?:env|time|command|nohup|sudo)\s+|\w+=\S*\s+|timeout\s+\d+\S*\s+|uv\s+run\s+|python3?\s+-m\s+)*"
_HEAD = r"^\s*" + _WRAP + r"(?:\S*/)?"
TEST_RX = re.compile(
    _HEAD + r"(?:pytest(?:-m)?\b|py\.test\b|govrun\b|(?:npm|pnpm|yarn)\s+(?:run\s+)?test\b"
    r"|make\s+(?:\S+\s+)*test\b|vitest\b|playwright\s+test\b|npx\s+(?:vitest|playwright|jest)\b"
    r"|jest\b|go\s+test\b|cargo\s+test\b|unittest\b)")
RUN_RX = re.compile(
    r"(?:curl\b[^|;&]*(?:localhost|127\.0\.0\.1|0\.0\.0\.0)"
    r"|(?:npm|pnpm|yarn)\s+(?:run\s+)?(?:dev|start|serve)\b|uvicorn\b|flask\s+run\b|next\s+dev\b|vite\b"
    r"|make\s+(?:\S+\s+)*(?:run|uat|dev|smoke)\b|(?:python3?\s+|bash\s+|sh\s+)?\S*/(?:uat|smoke)[\w.-]*\.(?:py|sh)\b|/uat\b)")
REVIEW_BASH_RX = re.compile(r"llm_review_gate|codex(?:-companion)?(?:\.\w+)?\s+[^|;&]*(?:review|adversarial)|review[_-]gate")
COMMIT_RX = re.compile(r"^\s*(?:\w+=\S+\s+)*git(?:\s+-C\s+\S+|\s+-c\s+\S+)*\s+commit\b")
SCRIPT_COMMIT_RX = re.compile(r"plan-execute|run\.py\s+\S*\s*(?:land|ship)|gearbox\s+(?:deploy|harvest)|ship-begin|merge_when_green")
SEG_SPLIT = re.compile(r"&&|\|\||;|\n|\|")
# `pytest || true` exits 0 whatever pytest did, so a masked run counts only if its output shows a pass
MASK_RX = re.compile(r"\|\|\s*(?:true\b|:|exit\s+0\b|echo\b)")
FAIL_RX = re.compile(r"\b[1-9]\d* (?:failed|errors?)\b|^FAIL(?:ED)?\b|Exit code [1-9]", re.M)
PASS_RX = re.compile(r"\b[1-9]\d* passed\b")


def segments(cmd):
    cmd = cmd.split("<<", 1)[0]  # heredoc bodies are message text, not commands
    return [s for s in SEG_SPLIT.split(cmd) if s.strip()]


def is_commit_cmd(cmd):
    # options are read from the `git commit` segment only, so `git commit -m x && echo --amend` counts
    return any(COMMIT_RX.match(s) and "--amend" not in s and "--dry-run" not in s for s in segments(cmd))


def classify_event(name, inp):
    """('tests'|'run'|'review'|None) for one tool call."""
    if name == "Bash":
        cmd = inp.get("command") or ""
        segs = segments(cmd)
        if any(TEST_RX.match(s) and "--help" not in s for s in segs):
            return "tests"
        if REVIEW_BASH_RX.search(cmd):
            return "review"
        if any(RUN_RX.search(s) for s in segs if not s.lstrip().startswith(("grep", "echo", "git", "cat", "cd", "ls", "tail", "head", "rm", "sed"))):
            return "run"
    elif name.startswith(("mcp__chrome-devtools__", "mcp__claude-in-chrome__", "mcp__playwright")):
        return "run"
    elif name == "Skill":
        sk = (inp.get("skill") or "").lower()
        if "review" in sk:
            return "review"
        if sk in ("run", "ego-browser", "orca-computer-use"):
            return "run"
    elif name in ("Agent", "Task"):
        if "review" in (inp.get("subagent_type") or "").lower():
            return "review"
    return None


def repo_of(cwd):
    """Normalise a cwd (worktrees included) to a repo name."""
    c = (cwd or "").replace(os.path.expanduser("~"), "~")
    for rx in (r"workspaces/([^/]+)",
               r"CoworkWorkspaces/([^/]+)", r"^~/([^/]+)"):
        m = re.search(rx, c)
        if m:
            return m.group(1)
    return c or "unknown"


def _result_text(blk):
    c = blk.get("content")
    if isinstance(c, list):
        return " ".join(b.get("text", "") for b in c if isinstance(b, dict))
    return c if isinstance(c, str) else ""


def _is_review_marker(text):
    return "<command-name>" in text and "review" in text.lower().split("</command-name>")[0]


def _commit_class(cmd, events, seen_edit):
    """The class of one commit from the events since the last edit."""
    if not seen_edit:
        return "no_edit"
    tests = [e for e in events if e["kind"] == "tests"]
    # a test run chained before the commit with && counts, it passed if the commit ran
    pre = cmd.split("git", 1)[0]
    chained = [classify_event("Bash", {"command": s}) for s in segments(pre)]
    if tests and tests[-1]["status"] == "pass":
        return "tests"
    if "tests" in chained and "&&" in pre and not MASK_RX.search(pre):
        return "tests"
    if any(e["kind"] == "run" and e["status"] == "pass" for e in events) or "run" in chained:
        return "run"
    if any(e["kind"] == "review" and e["status"] in ("pass", "ok") for e in events):
        return "review"
    return "none"


def _on_tool_use(blk, st, d, out):
    uid, name, inp = blk.get("id"), blk.get("name") or "", blk.get("input") or {}
    if uid in st["seen_ids"]:
        return
    st["seen_ids"].add(uid)
    cmd = inp.get("command") if name == "Bash" else None
    if name in EDIT_TOOLS:
        if NOTE_FILE_RX.search(str(inp.get("file_path") or "")):
            return
        st["seen_edit"] = True
        st["last_edit"] = name + " " + str(inp.get("file_path") or inp.get("notebook_path") or "")
        st["events"] = []
        return
    if cmd and SCRIPT_COMMIT_RX.search(cmd) and not is_commit_cmd(cmd):
        out["scripted"].append(uid)
    events = st["events"]
    if cmd and is_commit_cmd(cmd):
        rec = {"id": uid, "ts": d.get("timestamp"), "cwd": d.get("cwd"), "sidechain": bool(d.get("isSidechain")),
               "cmd": cmd[:160], "last_edit": st["last_edit"], "ok": None, "result": ""}
        rec["class"] = _commit_class(cmd, events, st["seen_edit"])
        rec["code_edit"] = bool(CODE_FILE_RX.search(st["last_edit"] or ""))
        rec["decided_by"] = [f'{e["kind"]}:{e["status"]}:{e["what"]}' for e in events[-8:]]
        st["pending"][uid] = ("commit", rec)
        out["commits"].append(rec)
        return
    kind = classify_event(name, inp)
    if kind:
        ev = {"kind": kind, "id": uid, "status": "pending", "what": (cmd or name)[:100], "cmd": cmd or ""}
        events.append(ev)
        st["pending"][uid] = ("event", ev)


def _event_failed(ev, err, text):
    """A tests/run/review call failed: an error result, a failure line in test output, or a masked
    exit code (`|| true`) with no pass line to show it succeeded."""
    if err:
        return True
    if ev["kind"] == "tests" and FAIL_RX.search(text):
        return True
    return bool(MASK_RX.search(ev["cmd"])) and not PASS_RX.search(text)


def _on_tool_result(blk, pending):
    hit = pending.pop(blk.get("tool_use_id"), None)
    if not hit:
        return
    kind, rec = hit
    err = bool(blk.get("is_error"))
    if kind == "event":
        rec["status"] = "fail" if _event_failed(rec, err, _result_text(blk)) else "pass"
    else:
        rec["ok"] = not err
        rec["result"] = _result_text(blk)[:300]


def _on_line(d, st, out):
    content = (d.get("message") or {}).get("content")
    if isinstance(content, str):
        if _is_review_marker(content):
            st["events"].append({"kind": "review", "id": None, "status": "ok", "what": content[:80]})
        return
    if not isinstance(content, list):
        return
    for blk in content:
        if not isinstance(blk, dict):
            continue
        t = blk.get("type")
        if t == "text" and _is_review_marker(blk.get("text") or ""):
            st["events"].append({"kind": "review", "id": None, "status": "ok", "what": blk["text"][:80]})
        elif t == "tool_use":
            _on_tool_use(blk, st, d, out)
        elif t == "tool_result":
            _on_tool_result(blk, st["pending"])


def scan_file(path):
    """Worker: stream one transcript. Returns dict with commits, scripted ids, errors."""
    out = {"path": path, "commits": [], "scripted": [], "errors": 0, "skipped": None}
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        out["errors"] += 1
        return out
    if b"commit" not in raw:
        out["skipped"] = "no_commit_word"
        return out
    # events since the last edit; pending: tool_use id -> ("event"|"commit", record)
    st = {"events": [], "seen_edit": False, "last_edit": None, "pending": {}, "seen_ids": set()}
    for line in raw.split(b"\n"):
        if not line or (b"tool_use" not in line and b"tool_result" not in line and b"command-name" not in line):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            out["errors"] += 1
            continue
        _on_line(d, st, out)
    return out


def project_files(pdir, include_sub):
    main = sorted(Path(pdir).glob("*/*.jsonl"))
    sub = sorted(Path(pdir).glob("*/*/subagents/*.jsonl")) if include_sub else []
    return main, sub


def git_count(repo_dirs, cutoff):
    for d in repo_dirs:
        if os.path.isdir(d):
            r = subprocess.run(["git", "-C", d, "log", "--all", "--no-merges", "--since", cutoff.isoformat(), "--format=%H"],
                               capture_output=True, text=True)
            if r.returncode == 0:
                return len(set(r.stdout.split()))
    return None


def repo_dirs(name):
    h = os.path.expanduser("~")
    return [f"{h}/DeveloperFolder/{name}", f"{h}/{name}", f"{h}/orca/workspaces/{name}"]


def aggregate(results, cutoff):
    """Dedupe by tool_use id, window by timestamp. Returns (per_repo, counters)."""
    seen, repos = set(), {}
    skipped = {"failed_commit": 0, "no_result": 0, "out_of_window": 0, "dup": 0}
    scripted = set()
    for r in results:
        scripted.update(r["scripted"])
        for c in r["commits"]:
            if c["id"] in seen:
                skipped["dup"] += 1
                continue
            seen.add(c["id"])
            if (c["ts"] or "") < cutoff.isoformat().replace("+00:00", ""):
                skipped["out_of_window"] += 1
                continue
            if c["ok"] is None:
                skipped["no_result"] += 1
                continue
            if not c["ok"]:
                skipped["failed_commit"] += 1
                continue
            row = repos.setdefault(repo_of(c["cwd"]), {k: 0 for k in COUNTS})
            row[c["class"]] += 1
            row["commits"] += 1
            if c.get("code_edit") and c["class"] != "no_edit":
                row["code_commits"] += 1
                row["code_none"] += c["class"] == "none"
    return repos, skipped, len(scripted)


def run_scan(files, cutoff, rows_out=None):
    results, start, last = [], time.time(), time.time()
    with mp.Pool(max(2, (os.cpu_count() or 4) - 1)) as pool:
        for i, r in enumerate(pool.imap_unordered(scan_file, files, chunksize=8), 1):
            results.append(r)
            if time.time() - last >= 15:
                last = time.time()
                print(f"progress {i}/{len(files)} files, {time.time()-start:.0f}s", flush=True)
    results.sort(key=lambda r: r["path"])
    return results


def oldest_per_repo(files, results):
    oldest = {}
    cwd_of = {r["path"]: (r["commits"][0]["cwd"] if r["commits"] else None) for r in results}
    for f in files:
        cwd = cwd_of.get(str(f))
        if not cwd:
            continue
        m = datetime.fromtimestamp(os.path.getmtime(f), timezone.utc).date().isoformat()
        rp = repo_of(cwd)
        oldest[rp] = min(oldest.get(rp, m), m)
    return oldest


def summarize(repos):
    tot: dict[str, Any] = {k: 0 for k in COUNTS}
    for row in repos.values():
        row["share_none"] = round(row["none"] / row["commits"], 4) if row["commits"] else None
        for k in tot:
            tot[k] += row[k]
    tot["share_none"] = round(tot["none"] / tot["commits"], 4) if tot["commits"] else None
    edited = tot["commits"] - tot["no_edit"]
    tot["share_none_of_edited"] = round(tot["none"] / edited, 4) if edited else None
    tot["share_none_code"] = round(tot["code_none"] / tot["code_commits"], 4) if tot["code_commits"] else None
    return tot


def cmd_commit(sha, projects_dir, days):
    """Answer how ONE commit was verified, from git and the transcripts."""
    short = sha[:7]
    r = subprocess.run(["git", "show", "-s", "--format=%H|%P|%cI|%s", sha], capture_output=True, text=True)
    if r.returncode != 0:
        print(f"verification unavailable: {sha} not found in git history here ({r.stderr.strip()})")
        return 2
    full, parents, when, subj = r.stdout.strip().split("|", 3)
    print(f"commit {full[:12]} {when} merge={len(parents.split())>1} {subj}")
    files = [str(p) for p in Path(projects_dir).glob("*/*.jsonl")] + [str(p) for p in Path(projects_dir).glob("*/*/subagents/*.jsonl")]
    needle = short.encode()
    hits = [f for f in files if needle in open(f, "rb").read()]
    for f in hits:
        res = scan_file(f)
        for c in res["commits"]:
            if short in c["result"]:
                print(f"class={c['class']} (Bash git commit in {f})")
                print(f"  last edit: {c['last_edit']}")
                for e in c["decided_by"]:
                    print("  between:", e)
                return 0
    if hits:
        print(f"class=script: {len(hits)} transcript(s) mention it but none ran it as a Bash git commit "
              f"(scripted commit, e.g. a merge or land step): {hits[0]}")
        return 0
    print("verification unavailable: no retained transcript mentions this commit "
          "(transcripts older than cleanupPeriodDays are deleted, or it was made outside Claude Code)")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--no-subagents", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--rows-out")
    ap.add_argument("--projects-dir", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--commit")
    a = ap.parse_args(argv)
    if a.commit:
        return cmd_commit(a.commit, a.projects_dir, a.days)
    cutoff = datetime.now(timezone.utc) - timedelta(days=a.days)
    main_f, sub_f = project_files(a.projects_dir, not a.no_subagents)
    def keep(p):
        return datetime.fromtimestamp(os.path.getmtime(p), timezone.utc) >= cutoff
    main_f, sub_f = [str(p) for p in main_f if keep(p)], [str(p) for p in sub_f if keep(p)]
    print(f"{len(main_f)} main + {len(sub_f)} subagent files modified in window", flush=True)
    results = run_scan(main_f + sub_f, cutoff)
    by = {r["path"]: r for r in results}
    out: dict[str, Any] = {"window_days": a.days, "cutoff": cutoff.isoformat(), "files_main": len(main_f), "files_sub": len(sub_f),
           "errors": sum(r["errors"] for r in results),
           "skipped_files_no_commit_word": sum(1 for r in results if r["skipped"])}
    groups = [("without_subagents", main_f)]
    if not a.no_subagents:
        groups.insert(0, ("with_subagents", main_f + sub_f))
    for label, flist in groups:
        repos, skipped, scripted = aggregate([by[f] for f in flist], cutoff)
        tot = summarize(repos)
        oldest = oldest_per_repo(flist, [by[f] for f in flist])
        for name, row in repos.items():
            row["oldest_transcript"] = oldest.get(name)
            row["window_partial"] = bool(oldest.get(name) and oldest[name] > cutoff.date().isoformat())
            row["git_log_commits_same_window"] = git_count(repo_dirs(name), cutoff)
        out[label] = {"per_repo": repos, "total": tot, "skipped": skipped, "scripted_commit_calls_outside_share": scripted,
                      "at_cap": 0}
    if a.rows_out:
        with open(a.rows_out, "w") as fh:
            for r in results:
                for c in r["commits"]:
                    fh.write(json.dumps({"file": r["path"], **c}) + "\n")
    if a.out:
        Path(a.out).write_text(json.dumps(out, indent=2, default=str))
    print(json.dumps({k: out[k] for k in ("errors", "files_main", "files_sub")}, indent=1))
    for label, _ in groups:
        tot = out[label]["total"]
        print(f"{label} HEADLINE share_none_code={tot['share_none_code']} "
              f"({tot['code_none']} of {tot['code_commits']} commits with a code or test file edited last)")
        print(label, json.dumps(tot), json.dumps(out[label]["skipped"]))
        for name, row in sorted(out[label]["per_repo"].items(), key=lambda kv: -kv[1]["commits"])[:25]:
            print(f"  {name:32} {row['commits']:5} tests={row['tests']} run={row['run']} review={row['review']} "
                  f"none={row['none']} no_edit={row['no_edit']} share_none={row['share_none']} "
                  f"git_log={row['git_log_commits_same_window']} oldest={row['oldest_transcript']}"
                  f"{' PARTIAL' if row['window_partial'] else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
