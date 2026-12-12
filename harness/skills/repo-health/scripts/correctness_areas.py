#!/usr/bin/env python3
"""correctness_areas.py: which code of a repo is worth a proof (repo-health `correctness` goal).

    python3 correctness_areas.py <repo> [--json] [--memory-dir DIR]

At most 3 areas, in this order:
  1. areas of `.claude/invariants.md` that changed since `last-proof`, or have none;
  2. source files named in the repo's lessons (memory notes, ADR folders, CLAUDE.md) whose own
     text holds a word of LESSON_WORD, joined by a shared name word, else by folder;
  3. with no such lessons, files by fix commits of the last 90 days.
An unchanged invariants area, and an area with a completed real run and no changed file since,
go last with the date. Tests, vendored code, generated code, documents and configuration are
skipped. A missing notes folder is null, never 0.

This module also owns the parser of `.claude/invariants.md` and the reader of the run log.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).parent))
import proof_sandbox as sb  # noqa: E402
import proof_paths  # noqa: E402
from common import excluded, loads, quality_excludes  # noqa: E402
from shape import vendored  # noqa: E402
from trust_ladder import _classify, default_memory_dir  # noqa: E402

MAX_AREAS, MAX_FILES, SHOWN = 3, 15, 8
INV_LINE = re.compile(r"^- (INV-\d+): (.+) \((\S+:\d+)\)\s*$")
TRAILING_COMMENT = re.compile(r"<!--|^(test|read|paths):(.*\s)?\s*#")
PROOF_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}) ([0-9a-fA-F]{3,40})$")
LESSON_WORD = re.compile(r"\b(invariant|duplicate|orphan|silently|must never)", re.I)
SOURCE_EXT = ("py", "ts", "tsx", "js", "jsx", "mjs", "cjs", "go", "rs", "rb", "java", "kt", "swift",
              "sh", "c", "cc", "cpp", "h", "cs", "php", "scala")
# the lookbehind starts a match only at the start of a token: without it a long blob takes quadratic time
NAMED_FILE = re.compile(r"(?<![A-Za-z0-9_./-])[A-Za-z0-9_./-]*[A-Za-z0-9_]\.(?:%s)(?![A-Za-z0-9_])" % "|".join(SOURCE_EXT))
TEST_PARTS = {"test", "tests", "__tests__", "spec", "specs", "fixtures", "e2e", "testing"}
SKIP_PARTS = {"_plans", "_evidence", "generated", "__generated__", "dist", "build", "docs"}
NOT_CODE_NAME = re.compile(r"(^test_|^conftest\.py$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$"
                           r"|\.config\.[a-z]+$|^setup\.py$|_pb2(_grpc)?\.py$|\.pb\.go$|\.min\.js$|\.generated\.)")
GENERATED_HEAD = re.compile(r"@generated|DO NOT EDIT", re.I)
# name words too common to say what a file is about
GENERIC = {"service", "services", "utils", "util", "test", "main", "core", "base", "common", "init", "api",
           "app", "tool", "tools", "helpers", "helper", "manager", "handler", "index", "types", "run", "check"}


class InvariantsError(ValueError):
    """A named error in `.claude/invariants.md`, the run log or the target repo."""


def root_dir():
    return Path.home() / ".gearbox-state" / "repo-health-correctness"


def _csv(s):
    return [x.strip() for x in s.split(",") if x.strip()]


def _unsafe(path):
    p = PurePosixPath(path)
    return p.is_absolute() or ".." in p.parts


def _invariant_line(s, area):
    """Add one line inside an area to `area`; False when it has no known shape or repeats one."""
    if s.startswith("paths:") and not area["paths"]:
        area["paths"] = [PurePosixPath(x).as_posix() for x in _csv(s[6:])]    # drops "./" and a final "/"
        return bool(area["paths"]) and not any(map(_unsafe, area["paths"]))
    if s.startswith("last-proof:") and area["last_proof"] is None:
        area["last_proof"] = s[11:].strip()
        return bool(PROOF_LINE.match(area["last_proof"]))
    m = INV_LINE.match(s)
    if not m or _unsafe(m[3].rpartition(":")[0]):
        return False
    area["invariants"].append({"id": m[1], "text": m[2], "intent": m[3]})
    return True


def _without_comments(path, text):
    """[(line number, stripped line)] with the HTML comments and blank lines taken out."""
    out, comment = [], False
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if comment or s.startswith("<!--"):
            end = s.find("-->")
            comment = end < 0
            if comment or not s[end + 3:].strip():
                continue
            s = "text after a comment: " + s         # has no known shape: the named error
        if s:
            out.append((n, s))
    if comment:
        raise InvariantsError(f"{path}: a comment is never closed")
    return out


def _top_line(s, out):
    """Add one line above the first area to `out`; False when it has no known shape or repeats one."""
    for key in ("test", "read"):
        if s.startswith(key + ":") and out[key] is None:
            out[key] = s[5:].strip() if key == "test" else _csv(s[5:])
            return bool(out[key])
    return s.startswith("# ")


def _check_areas(p, repo, areas):
    """Each area has paths, and each path matches a tracked file."""
    for name, a in areas.items():
        if not a["paths"]:
            raise InvariantsError(f"{p}: area {name!r} has no paths: line")
    tracked = git(repo, "ls-files", "-z").split("\0")
    for name, a in areas.items():
        for q in a["paths"]:
            if not any(f and proof_paths.in_paths(f, [q]) for f in tracked):
                raise InvariantsError(f"{p}: area {name!r}: path {q!r} matches no tracked file")


def parse_invariants(repo):
    """{test, read, areas: {name: {paths, last_proof, invariants}}}; empty values when the file is
    missing. A malformed line, an unsafe path or a file with no area is an InvariantsError, never
    read as empty. The parent reads it before any sandbox, so a link at `.claude` or at the file, or a file
    that is not regular, is refused (sb.read_file opens both with O_NOFOLLOW) and its text is never shown."""
    p = Path(repo) / ".claude" / "invariants.md"
    out: dict = {"test": None, "read": None, "areas": {}}
    if not p.parent.is_dir() and not p.parent.is_symlink():
        return out
    try:
        data = sb.read_file(p)
        if data is None:
            return out
        text = data.decode()
    except sb.SandboxError as e:
        raise InvariantsError(f"{p}: refused: {e}") from None
    except (OSError, ValueError) as e:
        raise InvariantsError(f"{p}: cannot be read: {type(e).__name__}") from None
    area: dict | None = None
    for n, s in _without_comments(p, text):
        if not s.startswith("- ") and TRAILING_COMMENT.search(s):     # an invariant's sentence may quote one
            raise InvariantsError(f"{p}:{n}: a comment needs its own line: {s[:60]!r}")
        if s.startswith("## ") and s[3:].strip() not in out["areas"]:
            area = out["areas"][s[3:].strip()] = {"paths": [], "last_proof": None, "invariants": []}
        elif not (_top_line(s, out) if area is None else _invariant_line(s, area)):
            raise InvariantsError(f"{p}:{n}: cannot read line {s[:60]!r}")
    if not out["areas"]:
        raise InvariantsError(f"{p}: no area (a `## <name>` section) in the file")
    _check_areas(p, repo, out["areas"])
    return out


def _count(x):
    return x is None or (type(x) in (int, float) and 0 <= x <= sys.float_info.max)


# the keys the readers use, each with its type; None: a count or a price, or null
ROW_SHAPE = {"add": {"date": str, "run": str, "repo_key": str, "repo_roots": list, "commit": str, "area": str,
                     "paths": list, "kind": str, "completed": bool, "status": str, "model": object, "usd": None,
                     "minutes": None, "counts": dict},
             "accept": {"date": str, "run": str, "repo_key": str, "root_cause": str, "at": str}}


def _row_ok(row):
    shape = ROW_SHAPE.get(row["row"]) if isinstance(row["row"], str) else None
    if shape is None or not all(k in row and (_count(row[k]) if t is None else isinstance(row[k], t))
                                for k, t in shape.items()):
        return False
    return row["row"] != "add" or (all(isinstance(q, str) for q in row["paths"] + row["repo_roots"]) and all(
        k in row["counts"] and _count(row["counts"][k]) for k in ("proven", "could_not_test")))


def read_log():
    """The `add` and `accept` rows of the run log, oldest first. proof_run's own lines have no `row`."""
    p = root_dir() / "runs.ndjson"
    try:
        text = p.read_text()
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        raise InvariantsError(f"{p}: cannot be read: {e}") from None
    rows = []
    for n, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            row = loads(line)
        except ValueError:
            row = None
        if not isinstance(row, dict):
            raise InvariantsError(f"{p}:{n}: not a JSON object")
        if "row" in row:
            if not _row_ok(row):
                raise InvariantsError(f"{p}:{n}: not a complete `add` or `accept` row")
            rows.append(row)
    return rows


def git(repo, *args):
    p = subprocess.run(sb.git_argv(repo, *args), capture_output=True, text=True, errors="replace",
                       env=sb.git_env())
    if p.returncode:
        raise InvariantsError(f"git {args[0]} failed in {repo}: {p.stderr.strip()[:200]}")
    return p.stdout


def root_commits(repo):
    """Every root commit of HEAD, sorted; the first is the `repo_key`."""
    if git(repo, "rev-parse", "--is-shallow-repository").strip() == "true":
        raise InvariantsError(f"{repo} is a shallow clone: its root commit is unknown, fetch full history first")
    return sorted(git(repo, "rev-list", "--max-parents=0", "HEAD").split())


def row_roots(row):
    return {row["repo_key"], *row["repo_roots"]}


def repo_ids(rows):
    """{repo_key: one id for its repository}. A merge of another history can change the smallest root, but
    checkouts with a common history share a root: rows whose root sets overlap are one repository."""
    groups: list = []
    for r in rows:
        roots = row_roots(r)
        hit = [g for g in groups if g & roots]
        groups = [g for g in groups if not g & roots] + [roots.union(*hit)]
    return {k: min(g) for g in groups for k in g}


def changed_since(repo, commit, paths):
    """Files under `paths` that differ between `commit` and HEAD; None when the commit is not here."""
    try:
        out = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z",
                  f"{commit}^{{commit}}", "HEAD", "--", *paths)
    except InvariantsError:
        return None
    return [f for f in out.split("\0") if f]


def _read(repo, f):
    """Text of a tracked file, "" for a link or an unreadable file: a link is never followed."""
    p = Path(repo) / f
    try:
        return "" if p.is_symlink() else p.read_text(errors="replace")
    except OSError:
        return ""


def is_source(f, excl=()):
    """Our own code by its path: no test, vendored, generated, document or configuration file."""
    p = PurePosixPath(f)
    return (p.suffix[1:] in SOURCE_EXT and not vendored(f) and not excluded(f, excl)
            and not NOT_CODE_NAME.search(p.name) and not set(p.parts[:-1]) & (TEST_PARTS | SKIP_PARTS))


def source_files(repo, tracked):
    excl = quality_excludes(Path(repo))
    return [f for f in tracked if is_source(f, excl)
            and not GENERATED_HEAD.search("\n".join(_read(repo, f).split("\n", 5)[:5]))]


def notes_dir(repo, given=None):
    """The memory notes folder, or None when there is none. A linked worktree has no notes of its own:
    the main checkout's folder is used."""
    if given:
        return Path(given) if Path(given).is_dir() else None
    d = default_memory_dir(repo)
    if d.is_dir():
        return d
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    d = default_memory_dir(Path(common).parent)
    return d if d.is_dir() else None


def lessons(repo, tracked, memory):
    """[(label, text)] of the memory notes, the tracked ADR files and every tracked CLAUDE.md."""
    out = [(p.name, p.read_text(errors="replace")) for p in sorted(memory.glob("*.md")) if p.is_file()] if memory else []
    for f in tracked:
        p = PurePosixPath(f)
        adr = p.suffix == ".md" and {x.lower() for x in p.parts[:-1]} & {"adr", "adrs"}
        if (adr or p.name == "CLAUDE.md") and not vendored(f) and not set(p.parts) & {"_plans", "_evidence"}:
            out.append((f, _read(repo, f)))
    return out


def lesson_files(repo, sources, docs):
    """{file: [labels of the lessons that name it]} for source files whose text holds a lesson word.

    A name counts as the path itself or as a path suffix that only one source file has."""
    by_suffix: dict = {}
    for f in sources:
        parts = f.split("/")
        for i in range(len(parts)):
            by_suffix.setdefault("/".join(parts[i:]), set()).add(f)
    named: dict = {}
    for label, text in docs:
        for token in set(NAMED_FILE.findall(text)):
            token = token.removeprefix("./").lstrip("/")
            hits = {token} if token in sources else by_suffix.get(token, set())
            if len(hits) == 1:
                named.setdefault(next(iter(hits)), set()).add(label)
    return {f: sorted(v) for f, v in named.items() if LESSON_WORD.search(_read(repo, f))}


def fix_files(repo, sources):
    """{file: [short shas of the fix, revert and hotfix commits of 90 days that changed it]}."""
    out = git(repo, "log", "--since=90.days", "--no-renames", "--name-only", "-z", "--format=%x01%h%x02%s")
    hits: dict = {}
    for block in out.split("\x01")[1:]:
        head, _, names = block.partition("\0")
        sha, _, subject = head.partition("\x02")
        if _classify(subject):
            for f in names.lstrip("\n").split("\0"):
                if f in sources:
                    hits.setdefault(f, []).append(sha)
    return hits


def _words(f):
    stem = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", PurePosixPath(f).stem)
    return [w for w in re.split(r"[^a-z0-9]+", stem.lower()) if len(w) > 2 and w not in GENERIC]


def join(ranked):
    """[(name, files)] from files in rank order: the best file left takes the others that share its most
    shared name word, else those in its folder. Areas keep the rank of their first file."""
    left, areas = list(ranked), []
    while left:
        seed = left[0]
        shared = {w: [f for f in left if w in _words(f)] for w in _words(seed)}
        word = max(shared, key=lambda w: len(shared[w]), default=None)
        if word and len(shared[word]) > 1:
            name, members = word, shared[word]
        else:
            folder = PurePosixPath(seed).parent
            members = [f for f in left if PurePosixPath(f).parent == folder]
            name = (folder.name or "root") if len(members) > 1 else PurePosixPath(seed).stem
        if any(a[0] == name for a in areas):
            name = f"{name} ({PurePosixPath(seed).stem})"
        areas.append((name, members[:MAX_FILES]))
        left = [f for f in left if f not in members]
    return areas


def invariant_areas(repo, cfg, sources):
    out = []
    for name, a in cfg["areas"].items():
        files = [f for f in sources if proof_paths.in_paths(f, a["paths"])]
        ev = {"invariants": len(a["invariants"]), "paths": a["paths"]}
        last = False
        if a["last_proof"]:
            date, commit = a["last_proof"].split()
            changed = changed_since(repo, commit, a["paths"])
            ev.update(last_proof=date, last_proof_commit=commit,
                      changed=None if changed is None else len(changed))
            last = changed == []
            files.sort(key=lambda f: f not in (changed or []))
        out.append({"name": name, "source": "invariants", "files": files[:MAX_FILES], "paths": a["paths"],
                    "evidence": ev, "last": last})
    return out


def ranked_areas(source, hits):
    """Areas from {file: [evidence]}, files with more evidence first."""
    key = "notes" if source == "lessons" else "commits"
    out = []
    for name, files in join(sorted(hits, key=lambda f: (-len(hits[f]), f))):
        every = sorted({x for f in files for x in hits[f]})
        out.append({"name": name, "source": source, "files": files, "paths": files, "last": False,
                    "evidence": {f"{key}_count": len(every), key: every[:SHOWN],
                                 "per_file": {f: len(hits[f]) for f in files}}})
    return out


def mark_quiet(repo, area, runs):
    """Put `area` last when a completed real run covered it and no file of it changed since."""
    for r in reversed(runs):
        covered = all(proof_paths.in_paths(p, r["paths"]) for p in area["paths"])    # a name alone proves nothing
        if covered and changed_since(repo, r["commit"], area["paths"]) == []:
            area["last"] = True
            area["evidence"]["quiet_run"] = r["date"]
            return


def propose(repo, memory_dir=None):
    repo = Path(repo).resolve()
    roots = root_commits(repo)
    tracked = [f for f in git(repo, "ls-files", "-z").split("\0") if f]
    sources = source_files(repo, tracked)
    cfg = parse_invariants(repo)
    memory = notes_dir(repo, memory_dir)
    docs = lessons(repo, tracked, memory)
    from_file = invariant_areas(repo, cfg, sources)
    rest = {f for f in sources if not any(proof_paths.in_paths(f, a["paths"]) for a in from_file)}
    # a name is resolved against all sources, then filtered: a subset would make an ambiguous name unique
    hits = {f: v for f, v in lesson_files(repo, set(sources), docs).items() if f in rest}
    source = "lessons" if hits else "fix history"
    others = ranked_areas(source, hits or fix_files(repo, rest))
    latest = {r["run"]: r for r in read_log() if r["row"] == "add"}
    runs = [r for r in latest.values() if row_roots(r) & set(roots) and r["kind"] == "real" and r["completed"]]
    candidates = from_file + others
    for a in candidates:
        mark_quiet(repo, a, runs)
    top = sorted(candidates, key=lambda a: a["last"])[:MAX_AREAS]      # stable: the order above holds
    return {"repo": str(repo), "repo_key": roots[0], "memory_dir": str(memory) if memory else None,
            "notes": len(list(memory.glob("*.md"))) if memory else None, "lesson_docs": len(docs),
            "sources": sorted({a["source"] for a in top}), "ranked_files": len(hits) if hits else None,
            "areas": [{"rank": i, **{k: v for k, v in a.items() if k != "paths"}} for i, a in enumerate(top, 1)]}


def format_report(r):
    notes = "null (no notes folder)" if r["memory_dir"] is None else f"{r['memory_dir']} ({r['notes']} notes)"
    lines = [f"correctness areas: {r['repo']}", f"notes folder: {notes}",
             f"lesson documents read: {r['lesson_docs']}",
             f"source used: {', '.join(r['sources']) or 'none: no area found'}"]
    for a in r["areas"]:
        e = a["evidence"]
        lines += ["", f"{a['rank']}. {a['name']}  [{a['source']}]" + ("  (ranked last)" if a["last"] else "")]
        lines += [f"   {k}: {', '.join(map(str, v)) if isinstance(v, list) else v}"
                  for k, v in e.items() if k != "per_file"]
        if "quiet_run" in e:
            lines.append(f"   no file changed since the completed run of {e['quiet_run']}")
        lines += [f"   - {f}" + (f"  ({e['per_file'][f]})" if "per_file" in e else "") for f in a["files"]]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("repo")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--memory-dir")
    a = ap.parse_args(argv)
    try:
        report = propose(a.repo, a.memory_dir)
    except (InvariantsError, sb.SandboxError) as e:
        print(f"correctness_areas: {e}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if a.json else format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
