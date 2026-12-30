"""Print the numbers that show if the outside-test note and the conflict line help.

Read-only for plans, refs, working trees and logs; a merge comparison may leave loose git objects.
It reads the last fetched ``origin/<default>`` and never fetches. What could not be measured is
``not measured``, ``not known`` or an error, never zero, no or clean.

    python3 rework_report.py --since 2026-11-26 [--until DATE] [--json] [--roots DIR/_plans ...]
"""
import argparse
import collections
import concurrent.futures as cf
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

import main_conflict as mc
import main_tip as mt
import plan_scope as ps
import rework_report_facts as facts
import safe_json as sj
from rework_report_text import NOT_MEASURED, PLACES, merges_out, notes_out, remote_out, text

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))     # plan_board, for main_conflict

BUDGET = 600
_PLAN = re.compile(r"plan/([^\s'\"]+)")
_INTO = re.compile(r"into '?(?:refs/heads/)?plan/([^\s'\"]+)")


class Stop(Exception):
    pass


def _say(text):
    print(f"rework report: {text}", file=sys.stderr, flush=True)


def _left(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise Stop(f"stopped after {BUDGET // 60} minutes: run it again")
    return left


def _when(text):
    """Epoch seconds, or None. A time without a zone is UTC."""
    try:
        at = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (at if at.tzinfo else at.replace(tzinfo=dt.timezone.utc)).timestamp()


def _git(repo, deadline, *args):
    """stdout, or None when git failed or did not answer in time."""
    rc, out = mt.run_git(repo, list(args), _left(deadline))
    return out if rc == 0 else None


def _rows(path, errors, skipped):
    try:
        rows, bad = sj.load_rows(Path(path).read_bytes())
    except OSError as exc:
        errors.append(f"{path}: {type(exc).__name__}")
        return []
    skipped["bad log lines"] += bad
    out = []
    for row in rows:
        at = _when(row.get("ts"))
        if at is None or not isinstance(row.get("event"), str):
            skipped["records without time or event"] += 1
        else:
            out.append((at, row))
    return sorted(out, key=lambda r: r[0])


def _plan_id(repo, name, folder=None):
    """The one identity of a plan. With no repository known it matches its own folder only."""
    return (repo, name) if repo else (None, str(folder))


def _remote_runs(rows, since, until, skipped):
    """[(row, time, session, it named failed tests, those tests, (ids, all of them))] of the runs at verify."""
    runs = []
    for i, (at, r) in enumerate(rows):
        if r["event"] != "gate_remote":
            continue
        inside = since <= at < until
        if r.get("phase") != "verify":
            if not isinstance(r.get("phase"), str):     # perhaps at verify: a later one can hide a repeat
                skipped["remote runs without a phase"] += inside
                whole = not r.get("failed_tests") and facts.named_in(r)[1]
                runs.append((i, at, facts.session(r), False, [], (set(), whole)))
            continue
        failed, exits = bool(r.get("failed_tests")), {r.get("cirun_exit"), r.get("remote_exit")}
        if inside and not failed:
            skipped["failed remote runs that named no test"] += bool(exits & {1, 2, 70, 124})
            skipped["remote runs with no recorded result"] += exits == {None}
        named = facts.tests(r["failed_tests"], skipped) if failed else []
        runs.append((i, at, facts.session(r), failed, named, facts.named_in(r)))
    return runs


def _remote_run(n, rows, runs, run, known, listed, whole, skipped):
    """One failed remote run of the period."""
    i, _, session, _, tests, (_, complete) = run
    if not session or not tests:
        skipped["failed remote runs without session or tests"] += 1
        return
    n["runs"] += 1
    outside, blind = facts.outside(tests, known, listed)
    if not outside and (blind or not complete):
        why = "with a test whose file is not recorded" if listed else "without a readable manifest"
        why = why if blind else "with a list of tests that is not whole"
        skipped[f"failed remote runs {why}"] += 1
        return
    n["classified"] += 1
    if not outside:
        return
    n["outside"] += 1
    later = [(who, *names) for j, _, who, _, _, names in runs if j > i]
    again = facts.repeated(later, session, outside, whole and facts.settled(rows, i, session))
    if again or (again is False and not blind and complete):
        n["repeated"] += again
    else:
        n["repeat_unknown"] += 1


def _remote_rule(plans, since, until, skipped):
    """The one rule for both periods: only ``gate_remote`` events of sessions."""
    n = collections.Counter()
    for dirs, rows, whole in plans.values():
        runs = _remote_runs(rows, since, until, skipped)
        failed = [run for run in runs if run[3] and since <= run[1] < until]
        known, listed = facts.touches(dirs) if failed else (set(), False)
        for run in failed:
            _remote_run(n, rows, runs, run, known, listed, whole, skipped)
    if not n["runs"]:
        return NOT_MEASURED
    return remote_out(n)


def _between(key, dirs, merges, deadline, reflogs):
    """ask(start, end) for one plan: did a merge of main come in between? True, False or None."""
    def ask(start, end):
        if merges is None or key[0] is None:
            return None
        if key not in reflogs:
            branch = next(filter(None, map(ps.plan_branch, dirs)), None)
            reflogs[key] = facts.branch_reflog(lambda *a: _git(key[0], deadline, *a), branch) if branch else None
        return facts.merged_between(merges.get(key), reflogs[key], start, end)
    return ask


def _count_next(n, rows, i, note, session, gate, noted, between, whole):
    """How each noted test did at the next attempt after the failure at row ``i``."""
    for test_id in noted:
        n["noted_tests"] += 1
        result, end = facts.next_attempt(rows, note, session, gate, test_id, whole)
        merged = None
        if result == "passed" and facts.ran_alone(rows, session):
            merged = between(rows[i][0], end)
        if result == "none":
            n["no_next_attempt"] += 1
        elif result == "unknown" or (result == "passed" and merged is None):
            n["next_unknown"] += 1
        elif result == "passed" and not merged:
            n["passed_without_merge"] += 1


def _why(n, entries, skipped):
    """Which reason the notes of one failed gate gave."""
    said = all("main_commit" in e and isinstance(e.get("other_plans"), list) for e in entries)
    main = any(e.get("main_commit") for e in entries)
    other_plan = any(e.get("other_plans") for e in entries)
    if said and (main or other_plan):
        n["both" if main and other_plan else "main" if main else "other"] += 1
    else:
        skipped["notes with no reason recorded"] += 1


def _note_gate(n, rows, i, whole, between, skipped):
    """One failed test gate of a session, and what followed."""
    r, unread = rows[i][1], collections.Counter()
    session, gate = facts.session(r), facts.gate_of(r)
    ids = {t for t, _ in facts.tests(r.get("tests"), unread)}
    skipped.update(unread)
    if not session or not gate or not ids:
        skipped["test failures without session, gate or tests"] += 1
        return
    n["gates"] += 1
    state, note, entries = facts.note_of(rows, i, session, gate, whole)
    if state is None:
        n["note_unknown"] += 1
        return
    kind = "noted" if state else "unnoted"
    n[kind] += 1
    noted = {e["id"] for e in entries if isinstance(e.get("id"), str)}
    nameless = sum(not isinstance(e.get("id"), str) for e in entries)
    skipped["noted tests without an id"] += nameless
    partial = bool(nameless) if state else not facts.named_in(r)[1]
    again = facts.repeated(facts.later_failures(rows, i, session), session, noted if state else ids,
                           whole and facts.settled(rows, i, session))
    if again or (again is False and not partial):
        n[f"repeat_{kind}"] += again
    else:
        n[f"repeat_{kind}_unknown"] += 1
    if state:
        _why(n, entries, skipped)
        _count_next(n, rows, i, note, session, gate, noted, between, whole)


def _notes(plans, since, until, merges, deadline, skipped):
    """Failed test gates of sessions since the notes exist, and what followed."""
    n, reflogs = collections.Counter(), {}
    for key, (dirs, rows, whole) in plans.items():
        between = _between(key, dirs, merges, deadline, reflogs)
        for i, (at, r) in enumerate(rows):
            if r["event"] == "test_failures" and since <= at < until:
                _note_gate(n, rows, i, whole, between, skipped)
    return n


def _merges_of_main(repo, since, deadline, skipped):
    """[(sha, parents, commit time, plan id)] of merges of the default branch into plan branches."""
    head = _git(repo, deadline, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    branch = head.strip().split("/", 1)[-1] if head else "main"
    skipped["repositories with no origin/HEAD, main taken as the default"] += not head
    ref = f"refs/remotes/origin/{branch}"
    # The direction of a merge comes from its parents: the other side is a tip main itself had.
    main = _git(repo, deadline, "log", "--first-parent", "--format=%H", ref, "--")
    log = _git(repo, deadline, "log", "--merges", "--format=%H%x00%P%x00%cI%x00%s",
               f"--since={dt.datetime.fromtimestamp(since, dt.timezone.utc).isoformat()}",
               "--branches=plan/*", "--remotes=origin/plan/*", ref, "--")
    if main is None or log is None:
        raise Stop(f"git did not give the history of {repo}")
    main = set(main.split())
    found = []
    for line in filter(None, log.split("\n")):
        sha, parents, date, subject = line.split("\0", 3)
        parents = parents.split()
        if sha in main:
            continue
        if len(parents) != 2:
            skipped["merges of more than two parents"] += 1
            continue
        if parents[1] not in main:
            continue        # not a merge of main
        if parents[0] in main:
            skipped["merges with both sides on main"] += 1
            continue
        named = _INTO.search(subject) or _PLAN.search(subject)
        if not named:
            skipped["merges of main with no plan branch in the subject"] += 1
            continue
        found.append((sha, parents, _when(date), _plan_id(repo, named[1].split("__")[0])))
    return found


def _merge_counts(repo, merges, plans, unlisted, deadline, errors, skipped):
    env = mc._switched_off(repo, deadline) if merges else {}

    def compare(m):
        try:
            _, paths = mc._merge_conflicts(repo, env, deadline, *m[1])
        except mc._Unknown as exc:
            return m, None, str(exc)[:200]
        return m, set(mc._code(paths)), None

    counts = {place: collections.Counter() for place in PLACES}
    with cf.ThreadPoolExecutor(4) as pool:
        for i, ((sha, _, at, plan), files, error) in enumerate(pool.map(compare, merges), 1):
            if i % 25 == 0:
                _say(f"compared {i} of {len(merges)} merges")
            found = plans.get(plan)
            place = facts.place(found, at, bool(unlisted & {None, plan[0]}))
            if place is None:
                skipped["merges of plans whose run log cannot say where they fall"] += 1
                continue
            n = counts[place]
            n["merges"] += 1
            if error:
                n["errors"] += 1
                errors.append(f"merge {sha[:12]}: {error}")
                continue
            if files:
                n["conflicted"] += 1
                named = None if found is None else facts.named_before(found[1], at, files, found[2])
                n["named_unknown" if named is None else "named" if named else "not_named"] += 1
    _left(deadline)
    return counts


def _logs(root, errors):
    """The run logs under ``root``. A folder that cannot be listed or searched is an error."""
    try:
        folders = sorted(root.iterdir())
    except OSError as exc:
        errors.append(f"{root}: {type(exc).__name__}")
        return []
    logs = []
    for folder in folders:
        try:
            (folder / "run.ndjson").stat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            errors.append(f"{folder}: {type(exc).__name__}")
            continue
        logs.append(folder / "run.ndjson")
    return logs


def _load_plans(roots, repo_of, deadline, errors, skipped):
    """({plan id: (folders, rows, whole)}, repositories with a folder that could not be listed).

    Copies of one plan in several roots of a repository are one plan: a record both logs hold counts once.
    """
    found, unlisted = {}, set()
    for root in roots:
        before = len(errors)
        logs = _logs(root, errors)
        if len(errors) > before or root not in repo_of:
            unlisted.add(repo_of.get(root))
        for log in logs:
            _left(deadline)
            unread = collections.Counter()
            before = len(errors)
            rows = collections.Counter(json.dumps(r, sort_keys=True) for _, r in _rows(log, errors, unread))
            whole = len(errors) == before and not +unread      # +: without the zero counts
            skipped.update(unread)
            key = _plan_id(repo_of.get(root), log.parent.name, log.parent)
            dirs, seen, sound = found.get(key, ([], collections.Counter(), True))
            skipped["records repeated in a copy of a run log"] += sum((seen & rows).values())
            found[key] = (dirs + [log.parent], seen | rows, sound and whole)
    plans = {}
    for key, (dirs, seen, whole) in found.items():
        rows = [(_when(r["ts"]), r) for r in map(json.loads, seen.elements())]
        plans[key] = (dirs, sorted(rows, key=lambda x: x[0]), whole)
    return plans, unlisted


def _repos(roots, deadline, errors):
    """{root: git directory}: from there git names every path from the top of the repository."""
    repos = {}
    for root in roots:
        top = _git(root, deadline, "rev-parse", "--path-format=absolute", "--git-common-dir") if root.is_dir() else None
        if top:
            repos[root] = top.strip()
        else:
            errors.append(f"{root}: no git repository")
    return repos


def _history(repos, plans, unlisted, since, until, deadline, errors, skipped):
    """(merge counts, merge times by plan id), or (None, None) when the history could not be read."""
    merges = []
    try:
        for repo in repos:
            merges += _merges_of_main(repo, since, deadline, skipped)
    except Stop as exc:
        _left(deadline)
        errors.append(str(exc))
        return None, None
    if not repos:
        return None, None
    when, once = collections.defaultdict(list), {}
    for m in merges:
        sha, _, at, plan = m
        when[plan].append(at)
        # Two clones hold the same merges: count each once, for the clone that has the plan's log.
        if sha not in once or (plan in plans and once[sha][3] not in plans):
            once[sha] = m
    counts = {place: collections.Counter() for place in PLACES}
    for repo in repos:
        in_window = [m for m in once.values() if m[3][0] == repo and m[2] < until]
        for place, n in _merge_counts(repo, in_window, plans, unlisted, deadline, errors, skipped).items():
            counts[place] += n
    return counts, when


def report(since, until, roots):
    deadline = time.monotonic() + BUDGET
    errors, skipped = [], collections.Counter()
    _say("reading run logs")
    repo_of = _repos(roots, deadline, errors)
    plans, unlisted = _load_plans(roots, repo_of, deadline, errors, skipped)
    repos = list(dict.fromkeys(repo_of.values()))
    _say("reading the git history")
    counts, when = _history(repos, plans, unlisted, since, until, deadline, errors, skipped)
    for _, rows, _ in plans.values():
        for at, r in rows:
            if since <= at < until and r["event"] in ("rework_note_error", "main_conflict_error"):
                errors.append(f"{r['event']}: {r.get('where') or ''} {r.get('error')}".replace("  ", " "))
    remote = _remote_rule(plans, since, until, skipped)
    notes = _notes(plans, since, until, when, deadline, skipped)
    return {
        "since": dt.datetime.fromtimestamp(since, dt.timezone.utc).isoformat(),
        "until": dt.datetime.fromtimestamp(until, dt.timezone.utc).isoformat(),
        "plans_read": len(plans),
        "remote_rule": remote,
        "notes": notes_out(notes),
        "merges": NOT_MEASURED if counts is None else {place: merges_out(n) for place, n in counts.items()},
        "errors": errors,
        "skipped": dict(+skipped),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", required=True)
    ap.add_argument("--until")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--roots", nargs="+", type=Path, help="_plans folders; default: the primary checkout's")
    args = ap.parse_args(argv)
    since = _when(args.since)
    until = _when(args.until) if args.until else time.time()
    if since is None or until is None:
        ap.error("--since and --until take an ISO date or time")
    roots = args.roots
    if not roots:
        rc, out = mt.run_git(".", ["worktree", "list", "--porcelain"], 60)
        if rc != 0 or not out.startswith("worktree "):
            ap.error("git did not name the primary checkout; pass --roots")
        roots = [Path(out.split("\n")[0][len("worktree "):]) / "_plans"]
    try:
        data = report(since, until, [r.resolve() for r in roots])
    except (Stop, mc._Unknown) as exc:
        _say(f"error: {exc}")
        return 2
    print(json.dumps(data, indent=1) if args.json else text(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
