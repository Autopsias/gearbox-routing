"""Owner-accepted risks, project-root and CI-duration helpers for the probes.

Three small answers the probe instructions used to leave to the agent, each of
which made a row report the probe instead of the repo:

  * `.claude/health/accepted-risks.json` — risks the owner already ruled on.
    A matching, unexpired row is reported as accepted and does not fail the row.
  * `project_dir` / `site_packages` — where the Python manifest lives, so
    supply-chain and pip-audit run from (and against) the project, not the repo
    root or uvx's own tool environment.
  * `median_minutes` — `gh run list` has no duration field; derive it.
"""
import io
import os
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tokenize
from datetime import date, datetime
from pathlib import Path

from common import loads, run
from shape import detect_shape, tracked_files

KEYS = ("id", "package", "kind", "reason", "ruling", "accepted_on", "review_by",
        "expires", "fix_available", "accept_despite_fix")
KINDS = ("advisory", "maintenance", "large-file", "sast")    # large-file adds max_bytes
# hyg.todo-density: a marker counts only where it opens a comment.
MARK = r"[ \t]*(?:TODO|FIXME|XXX)"
PY_TODO = re.compile("#+" + MARK)
JS_TODO = re.compile(r"(?:\A(?://+|/\*+)|\n[ \t]*\*)" + MARK)
# Strings, templates, comments, then regex literals. "stray" is an opener that none
# of them explains: the file is not understood, so every marker line in it counts.
# shortcut: a regex right after ")" or "}" is not seen, so two of them that hold a
# backtick hide the markers between them; use a real tokenizer if that ever occurs.
JS_ESC = r"\\(?:\r\n|[\s\S])"
JS_PARTS = re.compile(
    rf""""(?:{JS_ESC}|[^"\\\n])*"|'(?:{JS_ESC}|[^'\\\n])*'|`(?:{JS_ESC}|[^`\\])*`"""
    r"""|(?P<comment>/\*[\s\S]*?\*/|//[^\n]*)"""
    r"""|(?:=>|[(,=:\[!&|?{;]|\breturn\b)\s*/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/(?![*/])"""
    r"""|(?P<stray>["'`]|/\*)""")
GITHUB_REPO = re.compile(
    r"(?:(?:https?|ssh|git)://(?:[^/@\s]+@)?(?:www\.|ssh\.)?github\.com(?::\d+)?/"
    r"|(?:[^/@:\s]+@)?github\.com:/?)([\w.-]+/[\w.-]+?)(?:\.git)?/?", re.I | re.A)
GH_OVERRIDES = ("GH_REPO", "GH_HOST")       # they point gh at another repository
PR_FIELDS = ("headRefName", "headRefOid", "baseRefName")
GH_LIMIT, GH_TIMEOUT = 5000, 30
BRANCH_FORMAT = "%(refname) %(objectname)"
SAFE_DIR = re.compile(r"[A-Za-z0-9._/-]+")
PY_MANIFESTS = ("pyproject.toml", "setup.cfg", "setup.py", "Pipfile")


def load_rows(repo):
    """(valid rows, problems). A missing file is no rows; a broken one is named,
    never silently read as 'nothing accepted' (that would hide the owner's ruling)."""
    p = Path(repo) / ".claude" / "health" / "accepted-risks.json"
    if not p.exists():
        return [], []
    try:
        data = loads(p.read_text())
    except (OSError, ValueError) as e:
        return [], [f"accepted-risks.json unreadable: {e}"]
    if not isinstance(data, list):
        return [], ["accepted-risks.json is not a JSON list"]
    rows, problems, broken = [], [], []
    for i, r in enumerate(data):
        big = isinstance(r, dict) and r.get("kind") == "large-file"
        bad = (not isinstance(r, dict) or set(r) != set(KEYS + ("max_bytes",) * big)
               or r.get("kind") not in KINDS
               or (big and not (type(r.get("max_bytes")) is int and r["max_bytes"] > 0))
               or not isinstance(r.get("fix_available"), bool)
               or not isinstance(r.get("accept_despite_fix"), bool))
        if bad:
            problems.append(f"accepted-risks.json row {i} ignored: schema mismatch")
            broken += [r.get("id")] if isinstance(r, dict) else []
        else:
            rows.append(r)
    # A broken second row for a file leaves the owner's limit unknown.
    twins = [r for r in rows if r["kind"] == "large-file" and r["id"] in broken]
    problems += [f"{r['id']} also has a broken row, none counts" for r in twins]
    return [r for r in rows if r not in twins], problems


def _expired(row, today):
    try:
        return date.fromisoformat(row["expires"]) < today
    except (TypeError, ValueError):
        return True                      # an unreadable date cannot prove validity


def classify(rows, findings, today=None):
    """findings: [(kind, ident)] — advisory id, package name for maintenance,
    or the repo-relative path (in `id`) for large-file, or the finding key for sast.

    Returns (accepted_rows, expired_rows, open_findings). A row accepts a finding
    when kind and ident match, it is unexpired, and a fix-available row also has
    accept_despite_fix. An expired matching row is ignored and named."""
    today = today or date.today()
    accepted, expired, open_ = [], [], []
    for kind, ident in findings:
        hits = [r for r in rows if r["kind"] == kind
                and r["package" if kind == "maintenance" else "id"] == ident]
        live = [r for r in hits if not _expired(r, today)
                and (not r["fix_available"] or r["accept_despite_fix"])]
        if live:
            accepted.append(live[0])
        else:
            open_.append((kind, ident))
            expired += [r for r in hits if _expired(r, today)]
    return accepted, expired, open_


def detail(accepted, expired, open_, problems=()):
    parts = [f"{r['id']} accepted ({r['ruling']})" for r in accepted]
    parts += [f"{r['id']} expired {r['expires']}, ignored" for r in expired]
    parts += [f"{k} {i} NOT accepted" for k, i in open_]
    parts += list(problems)
    return "; ".join(parts)


def _js_comments(text):
    for m in JS_PARTS.finditer(text):
        # A template with uneven braces was cut at a nested template's backtick.
        if m["stray"] or (m[0][0] == "`" and m[0].count("{") != m[0].count("}")):
            raise ValueError("not understood")
        if m["comment"]:
            yield m["comment"]


def _comment_markers(path, data):
    if not path.endswith(".py"):
        return sum(len(JS_TODO.findall(c)) for c in _js_comments(data.decode()))
    return sum(t.type == tokenize.COMMENT and bool(PY_TODO.match(t.string))
               for t in tokenize.tokenize(io.BytesIO(data).readline))


def count_todos(repo, rc, out):
    """(markers that open a comment or None, note, unread, unread note) from
    `git grep -l -z`. A file that cannot be parsed has every marker line counted and
    is named; one that cannot be read is named as unread. Unknown never hides a marker."""
    # rc 1 is git grep's own "no matches", a real zero; any OTHER non-zero is the
    # grep itself failing.
    if rc not in (0, 1):
        return None, "", ["git grep"], \
            "git grep failed here — the TODO/FIXME count was never taken"
    *files, errors = out.split("\0")        # after the last name: what git could not read
    total, unparsed, unread = 0, [], sorted(set(errors.splitlines()))
    for f in files:
        try:
            data = (Path(repo) / f).read_bytes()
        except (OSError, ValueError) as e:
            unread.append(f"{f} ({type(e).__name__})")
            continue
        try:
            total += _comment_markers(f, data)
        except (ValueError, SyntaxError, tokenize.TokenError):
            unparsed.append(f)
            total += sum(bool(re.search(rb"TODO|FIXME|XXX", ln)) for ln in data.split(b"\n"))
    note = (f" ({len(unparsed)} files not parsed, every marker line in them counts: "
            + ", ".join(unparsed[:5]) + ")") if unparsed else ""
    return total, note, unread, (f" ({len(unread)} could not be read, markers there are "
                                 f"NOT counted: {', '.join(unread[:5])})")


def judge_large(repo, large, today=None):
    """large: [(path, bytes)] over the limit. Returns (unaccepted paths, detail)."""
    rows, problems = load_rows(repo) if large else ([], [])
    open_, ok, why = [], [], []
    for path, size in large:
        mine = [r for r in rows if r["kind"] == "large-file" and r["id"] == path]
        if len(mine) > 1:           # which limit the owner meant is unknown
            open_.append(path)
            why.append(f"{path} has {len(mine)} rows in accepted-risks.json, none counts")
            continue
        acc, expired, _ = classify(mine, [("large-file", path)], today)
        if acc and size <= acc[0]["max_bytes"]:
            ok.append(f"{path} ({acc[0]['ruling']}, up to {acc[0]['max_bytes']} bytes)")
            continue
        open_.append(path)
        why += [f"{path} is {size} bytes, above its accepted {acc[0]['max_bytes']}"] if acc else \
               [f"{path} acceptance expired {r['expires']}, ignored" for r in expired]
    head = ("over 5 MB: " + ", ".join(open_)) if open_ else \
           ("no unaccepted" if ok else "no") + " tracked file over 5 MB"
    accepted_ = ["accepted: " + ", ".join(ok)] if ok else []
    return open_, "; ".join([head, *accepted_, *why, *problems])


def _merged_heads(repo, url):
    """({(branch, head commit)} merged into the default branch, "") or (None, why)."""
    origin = GITHUB_REPO.fullmatch(url)
    if not origin:
        return None, "origin is not one github.com repository address"
    # run() trims its output, so the "/" keeps the end of the name exact.
    rc, ref = run(["git", "for-each-ref", "--format=%(symref)/", "refs/remotes/origin/HEAD"], repo)
    if rc != 0 or not ref.startswith("refs/remotes/origin/"):
        return None, "origin/HEAD is not set, run git remote set-head origin --auto"
    cmd = ["gh", "pr", "list", "--repo", "github.com/" + origin[1], "--state", "merged",
           "--limit", str(GH_LIMIT), "--json", ",".join(PR_FIELDS)]
    env = {k: v for k, v in os.environ.items() if k not in GH_OVERRIDES}
    try:
        p = subprocess.run(cmd, cwd=repo, env=env, capture_output=True, text=True,
                           errors="replace", timeout=GH_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, "gh timed out"
    except OSError:
        return None, "gh could not run"
    if p.returncode != 0:
        return None, "gh failed"
    try:
        rows = loads(p.stdout)
    except ValueError:
        rows = None
    if not isinstance(rows, list) or not all(
            isinstance(r, dict) and all(isinstance(r.get(k), str) for k in PR_FIELDS)
            for r in rows):
        return None, "gh gave a bad answer"
    if len(rows) >= GH_LIMIT:
        return None, f"gh filled the limit of {GH_LIMIT}"
    base = ref.removeprefix("refs/remotes/origin/")[:-1]
    return {(r["headRefName"], r["headRefOid"]) for r in rows if r["baseRefName"] == base}, ""


def branch_heads(out):
    """[(branch, head commit)] from lines of BRANCH_FORMAT. Both ends of a line are plain
    text, so run()'s trimming cannot change a name; other lines are git's warnings."""
    return [tuple(ln.removeprefix("refs/heads/").split(" ", 1)) for ln in out.split("\n")
            if ln.startswith("refs/heads/")]


def drop_merged(repo, heads):
    """(branches still to report, note) from [(branch, head commit)]. A branch is left out
    only when GitHub merged a pull request into origin's default branch with its name at
    exactly its head commit; any doubt keeps all."""
    branches = [b for b, _ in heads]
    if not branches:
        return branches, ""
    rc, url = run(["git", "remote", "get-url", "--all", "origin"], repo)
    if rc != 0 or "github" not in url.lower():
        return branches, ""
    merged, why = _merged_heads(repo, url)
    if why:
        return branches, f" (merged pull requests not checked, no branch left out: {why})"
    kept = [b for b, commit in heads if (b, commit) not in merged]
    return kept, (f" ({len(branches) - len(kept)} branches left out: "
                  "merged pull request at the same commit)")


def project_dir(manifests):
    """Directory (repo-relative, '.' at the root) holding the Python manifest.

    Takes shape['manifests'] — the same detection health.py uses. A pyproject.toml
    wins over requirements files; the shallowest one wins among equals."""
    def depth(f):
        return f.count("/")
    py = [f for f in manifests if Path(f).name in PY_MANIFESTS]
    py = py or [f for f in manifests if re.match(r"requirements.*\.txt$", Path(f).name)]
    if not py:
        return None
    best = min(py, key=lambda f: (Path(f).name != "pyproject.toml", depth(f)))
    d = str(Path(best).parent)
    # The folder lands in a command the model runs: anything outside this set is
    # refused (callers fall back to "." and say so), and callers also shlex.quote.
    return d if SAFE_DIR.fullmatch(d) else None


def site_packages(repo, pdir):
    """The project venv's site-packages, found from its manifest directory."""
    base = Path(repo) / pdir
    for venv in (".venv", "venv"):
        hits = sorted((base / venv / "lib").glob("python*/site-packages"))
        if hits:
            return str(hits[-1])
    return None


def cd_prefix(pdir):
    return "" if pdir == "." else f"cd {shlex.quote(pdir)} && "


def audit_commands(repo, shape, pdir):
    """The sec.dep-vulns commands. uvx pip-audit audits uvx's OWN environment, so
    pip-audit is pointed at the project's venv; without one, install it first."""
    sp = site_packages(repo, pdir) if shape["py"] else None
    where = cd_prefix(pdir)
    venv = shlex.quote(pdir)
    tool = "pip-audit" if shutil.which("pip-audit") else "uvx pip-audit"
    py = (f"{where}{tool} --path {shlex.quote(sp)}" if sp else
          f"install the project in {venv}/.venv (uv sync), then "
          f"{tool} --path {venv}/.venv/lib/python*/site-packages")
    return ([py + "  (never without --path: that audits the tool's own environment)"]
            if shape["py"] else []) \
        + (["npm audit --audit-level=high"]
           if "package.json" in " ".join(shape["manifests"]) else [])


def median_minutes(runs):
    """Median duration in minutes of successful runs from
    `gh run list --json startedAt,updatedAt,conclusion,workflowName`, else None."""
    mins = []
    for r in runs:
        if r.get("conclusion") != "success":
            continue
        try:
            a = datetime.fromisoformat(r["startedAt"])
            b = datetime.fromisoformat(r["updatedAt"])
        except (KeyError, ValueError, AttributeError):
            continue
        mins.append((b - a).total_seconds() / 60)
    return round(statistics.median(mins), 1) if mins else None


def live_worktree_branches(repo):
    """Branches checked out in a linked worktree: a plan is working on them."""
    rc, out = run(["git", "worktree", "list", "--porcelain", "-z"], repo)   # -z: exact names
    if rc != 0:
        return set()
    blocks = out.split("\0\0")[1:]          # the first block is the main checkout
    return {ln[len("branch refs/heads/"):] for b in blocks for ln in b.split("\0")
            if ln.startswith("branch refs/heads/")}


def helper_command(cmd, repo, args):
    """CLI helpers behind the probes: the agent runs the tool, these answer the rest."""
    if cmd == "ci-median":      # stdin: `gh run list --json startedAt,updatedAt,conclusion,workflowName`
        return {"median_minutes": median_minutes(loads(sys.stdin.read()))}
    pdir = project_dir(detect_shape(repo, tracked_files(repo))["manifests"])
    if cmd == "project":
        return {"dir": pdir, "site_packages": pdir and site_packages(repo, pdir)}
    # args: "advisory:<id>" / "maintenance:<package>", one per finding
    found = [tuple(a.split(":", 1)) for a in args if ":" in a]
    rows, problems = load_rows(repo)
    acc, exp, open_ = classify(rows, found)
    return {"open": open_, "all_accepted": bool(found) and not open_,
            "detail": detail(acc, exp, open_, problems)}
