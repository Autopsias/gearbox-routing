"""Say when a failing test is outside the plan's change.

``record`` runs before the rework decision and only reads the failure text. ``append`` runs
after it and gathers the facts. A note gives facts: it never changes a verdict or a count,
and an error here goes to stderr and the run log while the rework goes on.

One rule for every write and loop: a note may add to the brief, and never put it or the time
budget at risk. The brief is replaced in one step or stays as it was. All searching after
the decision runs under ``_within``; before it, the input has a fixed size limit.
"""
import contextlib
import datetime as dt
import fnmatch
import os
import re
import sys
import threading
import time
from pathlib import Path

import main_tip as mt
import manifest_io as mio
import plan_scope as ps
import run_state_io as rsi
import safe_json as sj
import untrusted_block as ub
from verify_pass import gate_by_name, is_review_gate

TOTAL_SECONDS = 20
CHECK_SECONDS = 20    # the secret check; its own limit is two tries of 300 s
MAX_FILES = 10
MAX_TESTS = 50        # of one gate
NOTE_CHARS = 4000     # of test facts in the brief
MAX_TEXT = 1_000_000  # a longer failure text gets no note: it is read before the decision
DAYS = 14
# Identity is the pair (repo file, whole test id); when either is not certain there is no note.
# A parameter can hold " - ", "]" and spaces, so a cut-off parametrized id looks whole: none counts.
# The " - " or newline after an id, and the marker at the line start, show that neither end is cut.
_LINE = re.compile(r"(?m)^(?:FAILED|ERROR|FAILEDID [\w.-]+) (([\w./-]+\.py)(?:::\w+)*)(?= - |\n)")
ID_CAP = 300          # the AWS runner cuts an id at this length (cirun_template.yml)
# A line that reports a failure, also behind a "[name] " prefix or a colour code: _LINE must give its name.
_MARKED = re.compile(r"(?m)^(?:\[[\w.-]+\] |\x1b\[[\d;]*m)*(?:FAILED|ERROR|FAILEDID)(?:\x1b\[[\d;]*m)* (?=\S)")
_SUMMARY = re.compile(r"(?m)^[= ]*\d+ \w+.* in \d+\.\d+s.*$")      # pytest's last line
_TOKEN = re.compile(r"[\w./-]+")          # one pass: a long log line must not slow the decision
_EXT = re.compile(r"\.[A-Za-z]{1,6}$")


class _OutOfTime(Exception):
    """Not a TimeoutError: that is an OSError, and a loop that skips a bad file would swallow it."""


def _timed(items, deadline):
    for item in items:
        if time.monotonic() > deadline:
            raise _OutOfTime("past the deadline")
        yield item


def _within(seconds, work):
    """``work()``, or _OutOfTime after ``seconds`` whatever it hangs on. It can still run after that,
    so it must only read."""
    box = []

    def run():
        try:
            box.append((work(), None))
        except Exception as e:  # noqa: BLE001 -- raised again below, in the caller's thread
            box.append((None, e))

    thread = threading.Thread(target=run, daemon=True)      # daemon: it never holds up the exit
    thread.start()
    thread.join(seconds)
    if not box:
        raise _OutOfTime(f"no answer in {seconds} s")
    value, error = box[0]
    if error is not None:
        raise error
    return value


def _say(plan_dir, session_id, where, exc):
    # Each alone: a closed stderr or a broken log never stops a rework.
    with contextlib.suppress(Exception):
        print(f"rework note: {where} failed for {session_id} ({exc!r})", file=sys.stderr)
    with contextlib.suppress(Exception):
        rsi.log_event(plan_dir, "rework_note_error", session_ids=[session_id], where=where,
                      error=type(exc).__name__)


def _local_tests(text):
    return [list(m) for m in dict.fromkeys(_LINE.findall(text))]


def _cut(text):
    """The local output shows a failure that ``_local_tests`` could not name."""
    last = text.rpartition("\n")[2]        # "FAIL": the output ends inside a marker
    if text.startswith("…") or last and any(m.startswith(last) for m in ("FAILED ", "ERROR ", "FAILEDID ")):
        return True
    if any(not _LINE.match(text, m.start()) for m in _MARKED.finditer(text)):
        return True
    # A gate can print only the end of a log (``tail -25``): the summary then counts more than the lines name.
    rows = (row for row in text.split("\n") if len(row) <= 500)     # _SUMMARY is quadratic in a line's length
    counted = (int(n) for row in rows for line in _SUMMARY.findall(row)
               for n in re.findall(r"(\d+) (?:failed|errors?)\b", line))
    return sum(counted) > len(_LINE.findall(text))


def _listed(text, failed_tests):
    """(the test ids to keep, whether a failing name was left out of them)."""
    if failed_tests:
        tests = [list(t) for t in failed_tests if "[" not in t[0] and len(t[0]) < ID_CAP]
        cut = len(tests) < len(failed_tests)
    else:
        tests, cut = _local_tests(text), _cut(text)
    return tests[:MAX_TESTS], cut or len(tests) > MAX_TESTS


def _named(text):
    """The file names and paths the failure text mentions."""
    words = (w.rstrip(".").removeprefix("./") for w in set(_TOKEN.findall(text)))
    return sorted({w for w in words if _EXT.search(w)})


def record(plan_dir, session_id, state, gate, text, gates, failed_tests=None):
    """Keep this attempt's failing test ids in the verify state. No git, no network, no other log."""
    try:
        g = gate_by_name(gates, gate) if gate else None
        if g is None or is_review_gate(g) or len(text or "") > MAX_TEXT:
            return
        tests, cut = _listed(text or "", failed_tests)
        if not tests:
            return      # no list at all: the report already reads that as not whole
        attempt = int(state.get("rework_count", 0)) + 1
        source = "remote" if failed_tests else "local"
        state.setdefault("test_failures", {}).setdefault(str(attempt), {})[gate] = {
            "tests": tests, "named": _named(text or ""), "rooted": bool(failed_tests), "cwd": g.get("cwd")}
        rsi.log_event(plan_dir, "test_failures", session_ids=[session_id], gate=gate,
                      attempt=attempt, source=source, tests=tests, **({"incomplete": True} if cut else {}))
    except Exception as e:  # noqa: BLE001 -- a note never breaks a gate
        _say(plan_dir, session_id, "record", e)


def _git_ok(tree, args, deadline):
    rc, out = mt.run_git(tree, args, deadline - time.monotonic())
    return out if rc == 0 else None


def _plan_changed(plan_dir, tree, ref, deadline):
    """Every path this plan changed or declares, or None when git cannot answer."""
    committed = _git_ok(tree, ["log", "-z", "--no-renames", "--name-only", "--format=", f"{ref}..HEAD", "--"], deadline)
    diff = _git_ok(tree, ["diff", "-z", "--no-renames", "--name-only", "--merge-base", ref, "--"], deadline)
    status = _git_ok(tree, ["status", "-z", "--no-renames", "--porcelain", "-uall"], deadline)
    # diff and status do not show an edit to an assume-unchanged (lower-case tag) or skip-worktree (S)
    # file, so each of these counts as changed.
    index = _git_ok(tree, ["ls-files", "-v", "-z", "--full-name", "--", ":/"], deadline)
    if None in (committed, diff, status, index):
        return None
    paths = {p.strip("\n") for p in (committed + diff).split("\0")}
    paths |= {e[2:] for e in index.split("\0") if e[:1].islower() or e[:1] == "S"}
    paths |= {entry[3:] for entry in status.split("\0")}
    for item in mio.load_manifest(plan_dir).get("items") or []:
        touches = item.get("touches") or []
        paths |= {t.strip() for t in (touches.split(",") if isinstance(touches, str) else touches)}
    return paths - {""}


def _touched(changed, name):
    """``name`` (a path or a bare file name from a failure) is one of ``changed``."""
    # Loose on purpose: a match here only takes a note away.
    # A declared scope is also a folder, with or without "/", or a pattern such as "tests/*.py".
    return any(p == name or p.endswith("/" + name) or f"/{p.rstrip('/')}/" in f"/{name}" or name.endswith("/" + p)
               or ("*" in p and fnmatch.fnmatchcase(f"/{name}", "*/" + p.removeprefix("**/")))
               for p in changed)


def _repo_path(listed, file, rooted, every=()):
    """The repo path a recorded file is, or None. A remote file is one already. A local one is relative
    to a folder that nothing states, so it counts only when git vouches for it at that repo path and no
    other file on disk ends like it: then it can mean no other.
    shortcut: a gate that leaves the tree by itself (cd, a copy) is not seen; drop local notes if one does."""
    if rooted or not file:
        return file
    hits = {p for p in [*listed, *every] if p == file or p.endswith("/" + file)}
    return file if hits == {file} and file in listed else None


def _files(tree, deadline):
    """(the files git vouches for, every file on disk, ignored ones too), or two empty lists: not known."""
    ls = ["ls-files", "-z", "--full-name", "--others"]
    listed = _git_ok(tree, [*ls, "--cached", "--exclude-standard", "--", ":/"], deadline)
    other = _git_ok(tree, [*ls, "--", ":/"], deadline)
    if listed is None or other is None:
        return [], []
    listed, every = listed.split("\0"), set((listed + other).split("\0")) - {""}
    # git does not list what a submodule or a nested repository holds, so any file can be in there
    if any(os.path.isdir(p) and not os.path.islink(p) for p in (Path(tree, e) for e in every)):
        return [], []
    return listed, every


def _below_top(plan_dir, session_id, tree, cwd):
    """The gate ran in another folder than the top of the tree, so its text names files from there."""
    return bool(cwd) and Path(ps.gate_cwd(plan_dir, session_id, {"cwd": cwd}) or cwd).resolve() != Path(tree).resolve()


def _main_commits(tree, ref, base, files, deadline):
    """{file: (sha, date, in_tree)}: the newest commit on main, not in ``base``, that changes it."""
    if not base or not files:
        return {}
    out = _git_ok(tree, ["log", "-z", "--no-renames", "--name-only", "--format=%x01%H %cs", f"{base}..{ref}",
                         "--", *(f":(top,literal){f}" for f in files)], deadline)
    found = {}
    for block in (out or "").split("\x01")[1:]:
        head, *paths = [p.strip("\n") for p in block.split("\0")]
        sha, date = head.split()
        for f in files:
            if f not in found and f in paths:
                found[f] = (sha, date)
    if not found:
        return {}
    missing = _git_ok(tree, ["rev-list", "--no-walk", *{s for s, _ in found.values()}, "--not", "HEAD"], deadline)
    return {f: (s, d, None if missing is None else s not in missing.split()) for f, (s, d) in found.items()}


def _failed_ids(line, iso):
    """(test id, repo file) of each test one run-log line reports since ``iso``. A bad line has none.
    A local ``test_failures`` file is relative to an unknown folder, so only the repo path that plan
    resolved in its own tree (``rework_note``) or a remote runner recorded counts."""
    if not any(mark in line for mark in ('"test_failures"', '"failed_tests"', '"rework_note"')):
        return set()
    try:
        rec = sj.load_dict(line)
        event = rec["event"]
        if str(rec["ts"]) < iso:
            return set()
        if event == "rework_note":
            tests = [(t["id"], t["repo_file"]) for t in rec["tests"]]
        elif event == "gate_remote":
            tests = rec["failed_tests"]
        else:
            tests = rec["tests"] if event == "test_failures" and rec.get("source") == "remote" else []
        return {(t[0], t[1]) for t in tests if isinstance(t[1], str)}
    except (ValueError, KeyError, TypeError, IndexError):
        return set()


def _other_plans(plan_dir, tree, wanted, deadline):
    """{(test id, repo file): [plan names]} from the run logs of the last ``DAYS`` days.
    shortcut: the exact id only, so a JUnit id does not meet a pytest node id."""
    roots = [Path(plan_dir).resolve().parent]
    trees = _git_ok(tree, ["worktree", "list", "--porcelain"], deadline) if tree else None
    if trees and trees.startswith("worktree "):
        roots.append(Path(trees.split("\n")[0][len("worktree "):]).resolve() / "_plans")
    since = time.time() - DAYS * 86400
    iso = dt.datetime.fromtimestamp(since, dt.timezone.utc).isoformat()
    found = {}
    with contextlib.suppress(_OutOfTime):       # keep what was read so far
        for log in _timed((p for r in dict.fromkeys(roots) for p in r.glob("*/run.ndjson")), deadline):
            name = log.parent.name
            if name == Path(plan_dir).resolve().name:
                continue
            try:
                if log.stat().st_mtime < since:
                    continue
                with open(log, encoding="utf-8", errors="replace") as fh:
                    for line in _timed(fh, deadline):
                        for pair in _failed_ids(line, iso) & wanted:
                            found.setdefault(pair, set()).add(name)
            except OSError:
                continue
    return {pair: sorted(n) for pair, n in found.items()}


def _names_own(changed, named, deadline):
    """The failure text names a file of this plan. Not known in time counts as yes: no note."""
    try:
        return any(_touched(changed, n) for n in _timed(named, deadline))
    except _OutOfTime:
        return True


def _facts(plan_dir, session_id, groups):
    """(one entry per failing test, the line about a stale main or "")."""
    deadline = time.monotonic() + TOTAL_SECONDS
    recorded = [(test_id, file, gate) for gate, group in groups.items() for test_id, file in group["tests"]]
    first = list(dict.fromkeys((f, groups[g]["rooted"]) for _, f, g in recorded if f))[:MAX_FILES]
    tree = ps.plan_cwd(plan_dir, session_id) or (
        _git_ok(Path(plan_dir), ["rev-parse", "--show-toplevel"], deadline) or "").strip()
    changed, commits, paths, stale, own_gates, below = None, {}, {}, "", {}, set()
    if tree:
        listed, every = _files(tree, deadline)
        paths = {key: _repo_path(listed, *key, every) for key in first}
        below = {gate for gate, g in groups.items()
                 if not g["rooted"] and _below_top(plan_dir, session_id, tree, g.get("cwd"))}
        branch = ps.claim(plan_dir).get("default_branch") or (_git_ok(
            tree, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], deadline) or "origin/main"
        ).strip().split("/", 1)[-1]
        ref, fetched, date = mt.main_tip(tree, branch, deadline - time.monotonic())
        if ref:
            if not fetched:
                stale = f"The fetch of main failed. The known origin/{branch} ends at {date}."
            changed = _plan_changed(plan_dir, tree, ref, deadline)
            # A failure that names a file of this plan is this plan's own, whatever the test is.
            own_gates = {gate: _names_own(changed or (), g["named"], deadline) for gate, g in groups.items()}
            base = (rsi.load_state(plan_dir).get("session_base") or {}).get(session_id) or {}
            commits = _main_commits(tree, ref, base.get("base_ref"), sorted(set(filter(None, paths.values()))),
                                    deadline)
    tests, own = {}, set()
    for test_id, file, gate in recorded:
        path = None if gate in below else paths.get((file, groups[gate]["rooted"]))
        key = (test_id, path, path or file)
        tests[key] = None       # an ordered set
        if own_gates.get(gate):
            own.add(key)
    others = _other_plans(plan_dir, tree, {(i, p) for i, p, _ in tests if p}, deadline)
    entries = []
    for key in tests:
        test_id, path, file = key
        by_plan = None if changed is None or path is None else _touched(changed, path)
        sha, date, in_tree = commits.get(path, (None, None, None))
        seen = others.get((test_id, path), [])
        entries.append({"id": test_id, "file": file, "repo_file": path, "by_plan": by_plan,
                        "main_commit": sha, "main_date": date, "in_tree": in_tree, "other_plans": seen,
                        "noted": by_plan is False and key not in own and bool(sha or seen)})
    return entries, stale


def _text(noted, stale):
    """(the note, the entries it holds). Only whole entries go in, and the stale line always does."""
    body, sent = [], []
    room = NOTE_CHARS - len(stale)
    for e in noted:
        lines = [f"- {e['id']}: this plan did not change {e['file']}."]
        if e["main_commit"]:
            have = {True: "this tree has it", False: "this tree does not have it",
                    None: "unknown whether this tree has it"}[e["in_tree"]]
            lines.append(f"  Newer commit on main changes that file: {e['main_commit'][:12]} "
                         f"({e['main_date']}); {have}.")
        if e["other_plans"]:
            lines.append(f"  Also failed in {len(e['other_plans'])} other plan(s) in the last {DAYS} days: "
                         + ", ".join(e["other_plans"][:5]))
        size = sum(len(line) + 1 for line in lines)
        if size <= room:
            room -= size
            body += lines
            sent.append(e)
    body += [stale] if stale else []
    note = (
        "\n## Failing tests this plan did not change\n\n"
        + ub.untrusted_block("\n".join(body), label="TEST FACTS", source="from git and run logs",
                             max_chars=NOTE_CHARS, keep="head")
        + "\n\nAn untouched test can still fail because of this session's code, so check that first. "
        "If the cause is outside, change nothing for that test and name it in your closeout notes. "
        "A merge of main is the orchestrator's step, not yours.\n")
    return note, sent


def append(plan_dir, session_id, state, gate, fb):
    """After the decision to rework: add the note to the brief. Returns what the result carries."""
    out = {}
    try:
        attempt = state["rework_count"]
        groups = (state.get("test_failures") or {}).get(str(attempt))
        if not groups:
            return out
        # _facts keeps to TOTAL_SECONDS itself; the 5 s more are for a call that ignores its deadline.
        entries, stale = _within(TOTAL_SECONDS + 5, lambda: _facts(plan_dir, session_id, groups))
        noted = [e for e in entries if e["noted"]]
        sent = []
        try:
            note, sent = _text(noted, stale)
            if sent:
                import egress  # noqa: PLC0415
                # The Codex lane refuses a brief with secret-looking text, which would stop the rework.
                if _within(CHECK_SECONDS, lambda: egress._text_hit(note, "rework-note.txt")) is None:
                    rsi._atomic_write(fb, fb.read_text() + note)  # single-writer: per-session verify feedback file
                    out = {"outside_test": [{"test": e["id"], "commit": e["main_commit"], "in_tree": e["in_tree"]}
                                            for e in sent]}
        finally:
            for e in entries:
                e["noted"] = bool(out) and e in sent
            rsi.log_event(plan_dir, "rework_note", session_ids=[session_id], gate=gate, attempt=attempt,
                          tests=entries)
    except Exception as e:  # noqa: BLE001 -- a note never stops a rework
        _say(plan_dir, session_id, "append", e)
    return out
