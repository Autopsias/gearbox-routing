#!/usr/bin/env python3
"""past_faults.py - measure how many PAST bugs of a repo a check would have refused.

Method (references/past-faults.md): list every past repair, hide the newest part, copy the files of
each repair before and after it into one folder tree, run a check over that tree once, and count the
repairs where the check reports the old code and not the repaired code.

  past_faults.py list   --repo R --dir D [--ref origin/main] [--after COMMIT] [--hidden-share 0.25]
  past_faults.py corpus --repo R --dir D [--part older|hidden] [--with PATH ...] [--tree-list]
  past_faults.py score  --dir D --check 'CMD {root}' [--part older|hidden] [--each] [--today TREE] [--pack FILE]

A check starts in an empty folder, prints `path:line: RULE text` (absolute, or relative to {root}) and exits 0 or 1; any other exit is an error, never a zero.
A reaction is not a catch: a person or a separate agent writes {"sha","rule","same":true|false} to
D/judged-<part>.ndjson, and only `same: true` counts. Keep the "report" of the pack in the row: when the
rule changes and reports something else, the old verdict no longer holds. The hidden part prints totals only.
"""
import argparse
import collections
import datetime
import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import loads  # noqa: E402

FIX = re.compile(r"^(fix|hotfix|bug|revert)\b", re.I)
CODE = re.compile(r"\.(py|ts|tsx|js|mjs|sh|bash|yml|yaml|toml|sql)$")
TEST = re.compile(r"(^|/)(tests?|__tests__|_plans|evals?)/|(^|/)test_|\.test\.|_test\.")
FINDING = re.compile(r"^(?P<path>[^:\n]+):(?P<line>\d+)(?::\d+)?:\s*(?P<rule>[A-Za-z][\w.-]*)")
PARTS = ("older", "hidden")


def git(repo, *args, stdin=None):
    r = subprocess.run(["git", "-C", str(repo), *args], input=stdin, capture_output=True, timeout=600)
    if r.returncode:
        raise SystemExit(f"git {args[0]} failed: {r.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return r.stdout


def text(data):
    return data.decode("utf-8", "replace")


def rows(path):
    return [loads(x) for x in path.read_text("utf-8").split("\n") if x.strip()] if path.exists() else []


def cmd_list(a):
    if (a.dir / "hidden.json").exists():
        raise SystemExit(f"{a.dir} already has a list. The border of the hidden part never moves: use a new folder.")
    now = set(text(git(a.repo, "ls-tree", "-r", "--name-only", a.ref)).split("\n"))
    found: list[dict] = []
    for c in text(git(a.repo, "log", f"{a.after}..{a.ref}" if a.after else a.ref, "--no-merges", "--name-only", "--format=%x01%H%x02%cI%x02%s")).split("\x01")[1:]:
        head, *files = c.split("\n")
        sha, date, title = head.split("\x02", 2)
        code = [f for f in files if CODE.search(f) and not TEST.search(f)]
        if FIX.match(title) and code:
            found.append({"sha": sha, "date": date, "title": title, "code": code})
    found.sort(key=lambda r: datetime.datetime.fromisoformat(r["date"]))
    cut = len(found) - round(len(found) * a.hidden_share)
    a.dir.mkdir(parents=True, exist_ok=True)
    for part, group in zip(PARTS, (found[:cut], found[cut:])):
        live = [r for r in group if now.intersection(r["code"])]
        (a.dir / f"{part}.json").write_text(json.dumps(live), "utf-8")  # single-writer: the one `list` run of a new folder  # path-contained: part is in PARTS
        print(f"{part}: {len(group)} repairs, {len(live)} touch a file that still exists")
    if found[cut:]:
        print(f"hidden from {found[cut]['date'][:10]}: whoever writes checks must not read later repairs")


def bugs(folder, part):
    """The repairs of one part. Rows of a reader (rows/<part>*.ndjson) limit them to real bugs."""
    all_ = loads((folder / f"{part}.json").read_text("utf-8"))
    said = [r for f in sorted((folder / "rows").glob(f"{part}*.ndjson")) for r in rows(f)]
    real = {r["sha"][:10] for r in said if r.get("bug") is True}
    return [r for r in all_ if not said or r["sha"][:10] in real], {r["sha"][:10]: r for r in said}


def write_tree_list(repo, out, sha, side, up):
    """All files of that version with their mode, for a rule that asks if a path exists or can be run."""
    names = git(repo, "ls-tree", "-r", "--format=%(objectmode) %(path)", f"{sha}{up}")
    folder = out / sha[:10] / side
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".tree").write_bytes(names)  # single-writer: the `corpus` run  # path-contained: sha comes from git log, side is fixed


def cmd_corpus(a):
    todo, _ = bugs(a.dir, a.part)
    out = a.dir / f"corpus-{a.part}"
    want = [(r["sha"][:10], side, f"{r['sha']}{up}:{p}", p) for r in todo for p in [*r["code"], *a.with_]
            for side, up in (("before", "^"), ("after", ""))]
    data = git(a.repo, "cat-file", "--batch", stdin="".join(w[2] + "\n" for w in want).encode())
    at = written = 0
    for sha, side, _, p in want:
        end = data.index(b"\n", at)
        head, at = text(data[at:end]), end + 1
        if not re.search(r" blob \d+$", head):          # absent on that side: a new or a deleted file
            if m := re.search(r" (?:tree|commit) (\d+)$", head):
                at += int(m[1]) + 1
            continue
        size = int(head.rsplit(" ", 1)[1])
        base = (out / sha / side).resolve()
        f = (base / p).resolve()
        if not f.is_relative_to(base):
            raise SystemExit(f"unsafe path in the history: {p!r}")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data[at:at + size])  # single-writer: the `corpus` run  # path-contained: checked against base three lines above
        at, written = at + size + 1, written + 1
    if a.tree_list:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda job: write_tree_list(a.repo, out, *job),
                          [(r["sha"], side, up) for r in todo for side, up in (("before", "^"), ("after", ""))]))
    print(f"{a.part}: {len(todo)} bugs, {written} files in {out}")


def run_check(command, root):
    """[(path, line, rule, text)] of one run of the check over `root`; raises on anything but exit 0 or 1."""
    argv = [x.replace("{root}", str(root)) for x in shlex.split(command)]
    with tempfile.TemporaryDirectory() as empty:     # never inside the old code: a tool could load modules from there
        r = subprocess.run(argv, cwd=empty, capture_output=True, timeout=600)
    if r.returncode not in (0, 1):
        raise RuntimeError(f"exit {r.returncode}: {text(r.stderr).strip()[-300:]}")
    got = []
    for x in text(r.stdout).split("\n"):
        if m := FINDING.match(x):
            p = os.path.relpath(m["path"], root) if os.path.isabs(m["path"]) else os.path.normpath(m["path"])
            got.append((p, int(m["line"]), m["rule"], x[m.end():].strip()[:200]))
    if r.returncode == 1 and not got:
        raise RuntimeError(f"exit 1 with no finding in the form path:line: RULE - {text(r.stderr or r.stdout).strip()[-300:]}")
    return got


def collect(a, corpus):
    """{(sha, side, path): [(line, rule, text)]} and the list of trees that the check could not read."""
    got, errors = collections.defaultdict(list), []
    if not a.each:
        for p, line, rule, msg in run_check(a.check, corpus):
            sha, side, path = p.split(os.sep, 2)
            got[sha, side, path].append((line, rule, msg))
        return got, errors
    trees = sorted(t for t in corpus.glob("*/*") if t.is_dir())
    with ThreadPoolExecutor(3) as pool:
        for tree, job in [(t, pool.submit(run_check, a.check, t)) for t in trees]:
            try:
                for p, line, rule, msg in job.result():
                    got[tree.parent.name, tree.name, p].append((line, rule, msg))
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
                errors.append(f"{tree.parent.name}/{tree.name}: {e}")
    return got, errors


def reactions(got, broken):
    """{(sha, rule): first text}: the rule reports the old files of a repair more often than the repaired
    files. Counted over the whole repair, so code that only moved to another file is not a reaction."""
    count, out = collections.Counter(), {}
    for (sha, side, _), found in got.items():
        for _, rule, _ in found:
            count[sha, side, rule] += 1
    for (sha, side, path), found in sorted(got.items()):
        after = collections.Counter(r for _, r, _ in got.get((sha, "after", path), ()))
        for line, rule, msg in found:
            if (side == "before" and sha not in broken and count[sha, side, rule] > count[sha, "after", rule]
                    and sum(r == rule for _, r, _ in found) > after[rule]):
                out.setdefault((sha, rule), f"{path}:{line}: {msg}")
    return out


def cmd_score(a):
    todo, said = bugs(a.dir, a.part)
    corpus = a.dir / f"corpus-{a.part}"
    if not corpus.is_dir():
        raise SystemExit(f"no {corpus}: run `corpus --part {a.part}` first")
    try:
        got, errors = collect(a, corpus)
        today = collections.Counter(r for _, _, r, _ in run_check(a.check, a.today.resolve())) if a.today else None
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        raise SystemExit(f"the check did not run: {e}") from None
    if silent := said and len({r["sha"][:10] for r in loads((a.dir / f"{a.part}.json").read_text("utf-8"))} - set(said)):
        print(f"WARNING: {silent} repairs of this part have no answer of a reader, so they are missing in the score")
    real = {r["sha"][:10] for r in todo}      # a copied repair that the readers called no bug never counts
    hit = {k: v for k, v in reactions(got, {e.split("/")[0] for e in errors}).items() if k[0] in real}
    verdict = {(r["sha"][:10], r["rule"]): r["same"] for r in rows(a.dir / f"judged-{a.part}.ndjson")
               if r.get("report") in (None, hit.get((r["sha"][:10], r["rule"])))}
    table = collections.defaultdict(lambda: {"reacts": 0, "caught": 0, "not_judged": 0})
    for key in hit:
        t = table[key[1]]
        t["reacts"] += 1
        t["caught"] += verdict.get(key) is True
        t["not_judged"] += key not in verdict
    caught = {sha for sha, rule in hit if verdict.get((sha, rule)) is True}
    if a.part == "older":
        for rule in sorted(set(table) | set(today or ()), key=lambda r: (-table[r]["caught"], -table[r]["reacts"], r)):
            now = f", reports today {today[rule]}" if today is not None else ""
            print(f"{rule}: caught {table[rule]['caught']}, reacts {table[rule]['reacts']}, not judged {table[rule]['not_judged']}{now}")
    open_ = sum(t["not_judged"] for t in table.values())
    print(f"{a.part}: caught {len(caught)} of {len(todo)} bugs, {open_} reactions not judged, {len(errors)} trees not read")
    for e in errors[:3] if a.part == "older" else ():
        print("  not read:", e)
    if not got:
        print("WARNING: the check reported nothing in any version. Prove that it can report before you trust this zero.")
    if a.pack:
        a.pack.write_text("".join(json.dumps({"sha": s, "rule": r, "report": t, "fault": said.get(s, {}).get("fault")}) + "\n"
                                  for (s, r), t in hit.items() if (s, r) not in verdict), "utf-8")  # single-writer: the caller names this file
    with (a.dir / "scores.ndjson").open("a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps({"at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "part": a.part,
                            "check": a.check, "bugs": len(todo), "caught": len(caught), "not_judged": open_,
                            "not_read": len(errors), "caught_shas": sorted(caught), "today": sum(today.values()) if today is not None else None}) + "\n")
    return 1 if errors else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("list", cmd_list), ("corpus", cmd_corpus), ("score", cmd_score)):
        p = sub.add_parser(name)
        p.set_defaults(fn=fn)
        p.add_argument("--dir", type=lambda s: Path(s).expanduser().resolve(), required=True)
        if name != "score":
            p.add_argument("--repo", type=lambda s: Path(s).expanduser(), required=True)
        if name == "list":
            p.add_argument("--ref", default="origin/main")
            p.add_argument("--after", help="only repairs merged after this commit")
            p.add_argument("--hidden-share", type=float, default=0.25)
        else:
            p.add_argument("--part", choices=PARTS, default="older")
        if name == "corpus":
            p.add_argument("--with", dest="with_", action="append", default=[], help="also copy this unchanged file")
            p.add_argument("--tree-list", action="store_true", help="also write .tree: mode and path of every file of that version")
        if name == "score":
            p.add_argument("--check", required=True)
            p.add_argument("--each", action="store_true", help="run the check once for each version of each repair")
            p.add_argument("--today", type=Path, help="also count the reports on this tree of today's code")
            p.add_argument("--pack", type=Path, help="write the reactions that wait for a verdict to this file")
    a = ap.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
