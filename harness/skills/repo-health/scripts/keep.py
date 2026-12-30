#!/usr/bin/env python3
"""The weekly keep job. `keep.py look [--json]` prints what is off now in each repo.

`keep.py prompt` prints the whole job (references/keep.md) with the repos and the limits.
A run: `start` prints the run token, `settle` comes next and after each merge. `docs` and `faults` say whose turn the two searches are.
All but `look`, `measure`, `prompt`, `docs`, `faults`, `due`, `covered` and `stop-end` need
the token (--token, or KEEP_RUN_TOKEN). `docs` and `faults` record the turn only with --token:
they do not read KEEP_RUN_TOKEN, and without --token they write nothing. Exit 1: refused, no proof, no approval, no merge, or a merge is blocked.
Exit 3: `merge` brought the head up to date; call it again when the new checks ended."""
import argparse
import importlib.util
import json
import os
import shlex
import subprocess
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import keep_after
import keep_log
import keep_look
import keep_measure
import keep_merge
import keep_proof
import keep_repos
import keep_revert
import keep_rotation
import keep_switch

JOB = Path(__file__).resolve().parent.parent / "references" / "keep.md"
PYRES = Path(__file__).resolve().parents[3] / "scripts" / "pyres"


def need_yaml():
    """The default python3 may have no PyYAML: start again under the Python that scripts/pyres finds.

    When there is none, keep_look says "not checked" where it needs a workflow file.
    """
    if importlib.util.find_spec("yaml") or not PYRES.exists():
        return
    found = subprocess.run([str(PYRES), "yaml"], capture_output=True, text=True)
    if found.returncode == 0:
        python = found.stdout.strip()
        os.execv(python, [python, *sys.argv])


def add_run_commands(commands):
    start = commands.add_parser("start", help="take the run lock")
    start.add_argument("--take-over", action="store_true", help="for a person, after a crash")
    opened = commands.add_parser("open", help="push a repair branch and open its pull request")
    opened.add_argument("repo")
    opened.add_argument("branch")
    opened.add_argument("--clone", default=".")
    opened.add_argument("--title")
    opened.add_argument("--body")
    prove = commands.add_parser("prove", help="one test fails on the base and passes on the head")
    prove.add_argument("repo")
    prove.add_argument("pr", type=int)
    prove.add_argument("test", help="<file>.py::<test>")
    review = commands.add_parser("review", help="a new Claude without tools reads the diff")
    review.add_argument("repo")
    review.add_argument("pr", type=int)
    review.add_argument("--task", required=True)
    merge = commands.add_parser("merge", help="merge one pull request when all ten conditions hold")
    merge.add_argument("pr", help="https://github.com/<owner>/<repo>/pull/<number>")
    merge.add_argument("--test", help="<file>.py::<test>, for a repair in code")
    merge.add_argument("--dry-run", action="store_true", help="judge and print only")
    settle = commands.add_parser("settle", help="give each merge its result on main; exit 1: something blocks a merge")
    revert = commands.add_parser("revert", help="take back one recorded merge that broke main")
    revert.add_argument("repo")
    revert.add_argument("pr", type=int, help="the pull request that was merged")
    stop_end = commands.add_parser("stop-end", help="for the owner: end what blocks the next merge")
    stop_end.add_argument("repo", nargs="?", help="needed when more than one is active")
    stop_end.add_argument("pr", type=int, nargs="?")
    stop_end.add_argument("--reason", required=True)
    docs = commands.add_parser("docs", help="the documents to read now; with the token it records the turn")
    faults = commands.add_parser("faults", help="the repo to search for old faults now; with the token it records the turn")
    for command in (docs, faults):
        command.add_argument("--repos", help="only these repos, as name,name")
        command.add_argument("--token", help="records the turn; without it nothing is written "
                                             "(KEEP_RUN_TOKEN is not read)")
    read = commands.add_parser("docs-read", help="one document was read whole")
    read.add_argument("repo")
    read.add_argument("path")
    read.add_argument("commit")
    searched = commands.add_parser("faults-done", help="the search for old faults ended in this repo")
    searched.add_argument("repo")
    done = commands.add_parser("done", help="a part of the run is done")
    done.add_argument("part")
    ended = commands.add_parser("end", help="count the repairs and free the run lock")
    ended.add_argument("--possible", type=int, required=True, help="repairs that were possible in this run")
    ended.add_argument("--refused", type=int, action="append", default=[], choices=sorted(keep_merge.CONDITIONS),
                       help="a condition that refused a repair; once for each")
    measure = commands.add_parser("measure", help="did the job pay off; reads only")
    measure.add_argument("--since", type=date.fromisoformat, required=True, help="YYYY-MM-DD: count merges from this day on")
    measure.set_defaults(run=keep_measure.run)
    may_start = commands.add_parser("due", help="exit 0: the weekly job may start now; reads only")
    may_start.set_defaults(run=keep_switch.due)
    covered = commands.add_parser("covered", help="exit 0: this part was done in the last 7 days; reads only")
    covered.add_argument("part", choices=["issues"])
    covered.set_defaults(run=keep_switch.covered)
    for command in (opened, prove, review, merge, settle, revert, read, searched, done, ended):
        command.add_argument("--token", default=os.environ.get("KEEP_RUN_TOKEN"))


def run_command(args):
    if args.command == "start":
        lock = keep_log.start(args.take_over)
        print(f"run token {lock['token']} (ends {lock['end']})")
    elif args.command == "open":
        print(json.dumps(keep_proof.open_repair(args.token, args.repo, args.branch, args.clone,
                                                args.title, args.body)))
    elif args.command == "merge":
        result = keep_merge.merge(args.token, args.pr, args.test, args.dry_run)
        print(result)
        return {"merged": 0, "would merge": 0, "wait": 3}.get(result, 1)
    elif args.command == "settle":
        return keep_after.settle(args.token)
    elif args.command == "revert":
        result = keep_revert.revert(args.token, args.repo, args.pr)
        print(result)
        return 0 if result in ("merged", "ended") else 1
    elif args.command == "stop-end":
        keep_after.stop_end(args.reason, args.repo, args.pr)
    elif args.command in ("docs", "faults"):
        show = keep_rotation.show_documents if args.command == "docs" else keep_rotation.show_faults
        listing = keep_repos.load()
        return show({**listing, "repos": only(listing, args.repos)}, keep_look.Reader(), args.token)
    elif args.command == "docs-read":
        keep_rotation.mark_read(args.token, args.repo, args.path, args.commit)
    elif args.command == "faults-done":
        keep_rotation.mark_searched(args.token, args.repo)
    elif args.command == "done":
        with keep_log.running(args.token):
            keep_log.append("part_done", run=args.token[:8], part=args.part)
    elif args.command == "end":
        end_run(args)
    else:
        return judge_command(args)
    return 0


def end_run(args):
    """Write run_end with its counts. Two runs in a row that merged nothing with work waiting: say so."""
    keep_log.end(args.token, possible=args.possible, refused=args.refused)
    last = [r for r in keep_log.read() if r["kind"] == "run_end"][-2:]
    if len(last) == 2 and all(r.get("possible") and r.get("merged") == 0 for r in last):
        refused = [number for r in last for number in r["refused"]]
        top = Counter(refused).most_common(1)
        name = f"{top[0][0]} ({keep_merge.CONDITIONS[top[0][0]].__name__})" if top else "none named"
        print(f"Two runs in a row merged nothing although work was waiting. Condition that refused most: {name}.")


def only(listing, names):
    """The listed repos, or those named as name,name. An unknown name is refused."""
    if not names:
        return listing["repos"]
    wanted = names.split(",")
    unknown = set(wanted) - {entry["name"] for entry in listing["repos"]}
    if unknown:
        raise ValueError(f"not in keep-repos.json: {', '.join(sorted(unknown))}")
    return [entry for entry in listing["repos"] if entry["name"] in wanted]


def prompt_text(listing, names, dry_run):
    """The job as the agent reads it: keep.md, the repos of this run and the limits that keep.py enforces."""
    repos = only(listing, names)
    out = ["DRY RUN: the section Dry run of this text rules.\n"] if dry_run else []
    out += [f"`keep.py` means `python3 {Path(__file__).resolve()}`.\n", JOB.read_text(encoding="utf-8"),
            "## Repos of this run\n", "Work in these only.\n"]
    if names:
        option = f"--repos {shlex.quote(names)} --token <token>"
        out.append(f"For the two searches run `keep.py docs {option}` and `keep.py faults {option}`.\n")
    for entry in repos:
        out.append(f"- {entry['name']}: mode {entry['mode']}, {entry['github'] or 'local only'}, {entry['path']}, "
                   f"branch {entry['default_branch']}, one test: {entry['one_test'] or 'none'}, "
                   f"documents: {', '.join(entry['docs'])}")
    out += [f"\nExcluded, never write there: {', '.join(row['name'] for row in listing['excluded'])}.",
            "\n## Limits that keep.py enforces\n",
            f"- The run lock lasts {keep_log.LIFE.total_seconds() / 3600:g} hours.",
            f"- {keep_merge.REPO_MERGES} merges in each repo, {keep_merge.RUN_MERGES} in all, "
            f"{keep_merge.RUN_CI} CI runs.",
            f"- No merge in the last {keep_merge.RESERVE.total_seconds() / 60:g} minutes of the lock."]
    return "\n".join(out)


def judge_command(args):
    with keep_log.running(args.token):
        entry = keep_proof.find_entry(args.repo)
        if args.command == "prove":
            kind, key, found = "proof", "holds", keep_proof.prove(entry, args.pr, args.test)
        else:
            kind, key, found = "review", "approved", keep_proof.review(entry, args.pr, args.task)
        keep_log.check(args.token)      # an answer that came after the end of the lock does not count
        keep_log.append(kind, run=args.token[:8], repo=entry["name"], pr=args.pr, **found)
    print(json.dumps(found))
    return 0 if found[key] else 1


def main(argv):
    parser = argparse.ArgumentParser(prog="keep.py", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    look = commands.add_parser("look", help="what is off now; reads only")
    look.add_argument("--json", action="store_true")
    look.add_argument("--repos", default=keep_repos.FILE, help="list of repos")
    prompt = commands.add_parser("prompt", help="print the whole job with the repos and the limits")
    prompt.add_argument("--repos", help="only these repos, as name,name")
    prompt.add_argument("--dry-run", action="store_true", help="the job reads only")
    add_run_commands(commands)
    args = parser.parse_args(argv)
    if args.command == "prompt":
        try:
            print(prompt_text(keep_repos.load(), args.repos, args.dry_run))
        except (OSError, ValueError) as error:
            print(error, file=sys.stderr)
            return 1
        return 0
    if args.command != "look":
        try:
            return getattr(args, "run", run_command)(args)
        except (OSError, ValueError) as error:
            print(error, file=sys.stderr)
            return 1
    try:
        listing = keep_repos.load(args.repos)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    report = keep_look.look(listing)
    print(json.dumps(report, indent=2) if args.json else keep_look.render(report))
    return 0


if __name__ == "__main__":
    need_yaml()
    sys.exit(main(sys.argv[1:]))
