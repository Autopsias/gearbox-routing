"""Whose turn the two weekly searches are, from the record.

What a run hands out goes to the back of the queue, read or not, searched to the end or not. So a
document waits at most ceil(N / PER_RUN) runs (N: the documents when it was first seen) and a repo at
most R runs (R: the listed repos). Without a run token `docs` and `faults` write nothing.

A document is due when its repo has a commit other than the one it was last read at, also after a force-push.
The default branch is read on GitHub; a repo without a remote is read in its checkout.
"""
import contextlib
import os
import re
import shlex
import unicodedata

import keep_log
import keep_look
import keep_repos

PER_RUN = 6


def heads(reader, entry, tree=False):
    """(newest commit of the default branch, its files or None)."""
    repo, branch = entry["github"], entry["default_branch"]
    if repo:
        head = reader.get(f"repos/{repo}/commits/{keep_look.quote(branch, safe='')}")["sha"]
    else:
        git = ["git", "-C", os.path.expanduser(entry["path"])]
        head = reader.call([*git, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"]).strip()
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise keep_look.ReadError("the newest commit has no valid id")
    if not tree:
        return head, None
    if not repo:
        out = reader.call([*git, "ls-tree", "-r", "-z", head])
        rows = [line.split("\t", 1) for line in out.split("\0") if line]
        return head, [path for meta, path in rows if meta.startswith("100")]
    data = reader.get(f"repos/{repo}/git/trees/{head}?recursive=1")
    if data["truncated"]:
        raise keep_look.ReadError("cut list: the file tree")
    return head, [f["path"] for f in data["tree"] if f["mode"].startswith("100")]     # no links


def covers(name, path):
    """Is `path` the listed document, or a Markdown file of the listed folder?"""
    return path == name or (path.startswith(name + "/") and path.endswith(".md"))


def last(rows, kind, *keys):
    """{key: its last row}."""
    return {tuple(row[k] for k in keys): row for row in rows if row["kind"] == kind}


def _waits(rows):
    """{(repo, path): the place in the record where its wait began}."""
    waits = {}
    for n, row in enumerate(rows):
        if row["kind"] == "docs_listed":
            for doc in row["new"]:
                waits.setdefault(tuple(doc), (n, 0))
            waits.update((tuple(doc), (n, 1)) for doc in row["listed"])
        elif row["kind"] == "doc_read":
            waits[row["repo"], row["path"]] = (n, 1)
    return waits


def documents(listing, reader):
    """(due, not checked lines, not yet seen). Due: (repo, path, head), the longest waiting first."""
    rows = keep_log.read()                                        # LogError: never "nothing due"
    read = last(rows, "doc_read", "repo", "path")
    waits = _waits(rows)
    due, unread, new = [], [], []
    for order, entry in enumerate(listing["repos"]):
        name = entry["name"]
        try:
            head, files = heads(reader, entry, tree=True)
        except (keep_look.ReadError, *keep_look.BAD) as error:
            unread.append(f"{name}: {keep_look.clean(error)}")
            continue
        for doc in entry["docs"]:
            found = [path for path in files if covers(doc, path)]
            if not found:
                unread.append(f"{name}: {doc}: no such document on {head[:8]}")
            for path in found:
                # these break the printed line or cannot be printed
                if any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in path):
                    unread.append(f"{name}: {path!r}: a control character in the path")
                    continue
                if (name, path) not in waits:
                    new.append((name, path))
                row = read.get((name, path))
                if not row or row["commit"] != head:
                    due.append((waits.get((name, path), (len(rows), 0)), order, path, name, head))
    return [(name, path, head) for _, _, path, name, head in sorted(set(due))], unread, sorted(set(new))


def turn(listing, reader):
    """(repo, head, not checked lines): the readable repo that waited longest. An unreadable one keeps its turn."""
    done = {row["repo"]: n for n, row in enumerate(keep_log.read())
            if row["kind"] in ("faults_listed", "faults_searched")}
    unread = []
    for entry in sorted(listing["repos"], key=lambda e: done.get(e["name"], -1)):
        try:
            return entry["name"], heads(reader, entry)[0], unread
        except (keep_look.ReadError, *keep_look.BAD) as error:
            unread.append(f"{entry['name']}: {keep_look.clean(error)}")
    return None, None, unread


def _record(token):
    """Hold the run lock while the turn is chosen and written; without a token nothing is written."""
    return keep_log.running(token) if token else contextlib.nullcontext()


def show_documents(listing, reader, token=None):
    with _record(token):
        due, unread, new = documents(listing, reader)
        if token:
            keep_log.append("docs_listed", run=token[:8], new=new,
                            listed=[(name, path) for name, path, _ in due[:PER_RUN]])
    for row in due[:PER_RUN]:
        print(shlex.join(row))                  # whole and quoted: `docs-read` takes it as printed
    print(f"{len(due)} due, {min(len(due), PER_RUN)} listed")
    for line in unread:
        print(f"not checked: {line}")
    return 1 if unread and not due else 0


def show_faults(listing, reader, token=None):
    with _record(token):
        name, head, unread = turn(listing, reader)
        if token and name is not None:
            keep_log.append("faults_listed", run=token[:8], repo=name)
    for line in unread:
        print(f"not checked: {line}")
    if name is None:
        return 1
    print(shlex.join([name, head]))
    return 0


def _entry(listing, repo):
    entry = next((e for e in listing["repos"] if e["name"] == repo), None)
    if not entry:
        raise ValueError(f"not in keep-repos.json: {repo}")
    return entry


def mark_read(token, repo, path, commit):
    entry = _entry(keep_repos.load(), repo)
    if not any(covers(doc, path) for doc in entry["docs"]):
        raise ValueError(f"not a listed document of {repo}: {path}")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("give the whole commit id that `keep.py docs` printed")
    with keep_log.running(token):
        keep_log.append("doc_read", run=token[:8], repo=repo, path=path, commit=commit)


def mark_searched(token, repo):
    _entry(keep_repos.load(), repo)
    with keep_log.running(token):
        keep_log.append("faults_searched", run=token[:8], repo=repo)
