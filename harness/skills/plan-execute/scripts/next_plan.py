"""The step into a plan of a SPEC.md: from the plan before it, or from the specification.

A finished plan with a ``spec_ref`` returns ``complete`` with ``next_plan``: what this plan
left open, the next plan in SPEC.md order, what only the owner can do before it, and the
command that starts it. Read-only: the owner's "go" starts the next plan, never this module.

    next_plan.py <SPEC.md> [P<n>]

prints what SPEC.md holds for one plan (default: the first that is not done), and what still
stops its start. /spec-builder runs it at its close, /plan-builder at its start.

Contract: ../references/land-and-finish.md, "The next plan".
"""

import json
import posixpath
import re
import sys
from pathlib import Path

import finish_record as fr
import safe_json as sj
from worktree import git

_PLAN = re.compile(r"^- (P\d+): (.+?) — covers: (.*?) — status: (\S+)")
_DETAIL = re.compile(r"^\s+- Detail: (.+)$")
_RESULT = re.compile(r"^- ([A-Z][\w-]*\d): (ACHIEVED|GAP|NEVER CHECKED) — (\d{4}-\d\d-\d\d) — (\S+) — evidence: ")
_CACHE = re.compile(r"(^|/)(\.?venv|node_modules|__pycache__|dist|build|\.[a-z]+[-_]?cache|\.question-page)/$")
_QUESTION = re.compile(r"^- ([A-Z][\w-]*\d): (?!closed by L\d)(.+)$", re.I)


def _sections(text):
    """SPEC.md lines by section, read the way plan-builder reads them (no fences, no comments)."""
    scripts = str(Path(__file__).resolve().parents[2] / "plan-builder" / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import spec_coverage  # noqa: PLC0415
    out = {}
    for section, line in spec_coverage._iter_section_lines(text):
        out.setdefault(section, []).append(line)
    return out


def _plans(lines):
    plans: list[dict] = []
    for line in lines:
        if m := _PLAN.match(line):
            plans.append({"plan": m[1], "title": m[2], "status": m[4], "details": [],
                          "covers": [x.strip() for x in m[3].split(",") if x.strip()]})
        elif plans and (d := _DETAIL.match(line)):
            plans[-1]["details"].append(d[1])
    return plans


def read_spec(text, current, slug):
    """What SPEC.md says at the end of plan ``current``. None when it does not list that plan."""
    sec = _sections(text)
    plans = _plans(sec.get("plans", []))
    at = next((i for i, p in enumerate(plans) if p["plan"] == current), None)
    if at is None:
        return None
    newest, written = {}, set()
    for line in sec.get("results", []):
        if m := _RESULT.match(line):
            if m[3] >= newest.get(m[1], ("",))[0]:
                newest[m[1]] = (m[3], m[2])
            if Path(m[4]).name == slug:
                written.add(m[1])
    this = plans[at]
    verdict = {i: newest[i][1] for i in this["covers"] if i in newest}
    # List order is build order (contract 6.4), so the next plan is the first open one AFTER this.
    nxt = next((p for p in plans[at + 1:] if p["status"] != "done"), None)
    out = {"finished": current, "status_in_spec": this["status"],
           "gap": [i for i, v in verdict.items() if v == "GAP"],
           "never_checked": [i for i, v in verdict.items() if v == "NEVER CHECKED"],
           "result_not_written": [i for i in this["covers"] if i not in written],
           "earlier_open": [p["plan"] for p in plans[:at] if p["status"] != "done"], "next": None}
    if nxt:
        out["next"] = {"plan": nxt["plan"], "title": nxt["title"], "covers": nxt["covers"]}
        out["owner_first"] = _owner_first(sec, nxt)
    return out


def _owner_first(sec, plan):
    """What only the owner can do before ``plan``: its Detail lines and the open questions that block it."""
    blocks = re.compile(rf"\bblocks\s*:[^—]*\b{plan['plan']}\b", re.I)
    return plan["details"] + [
        line[2:] for line in sec.get("open questions", []) if _QUESTION.match(line) and blocks.search(line)]


def read_start(text, plan=None):
    """What SPEC.md holds for ``plan``, or for the first plan that is not done. None when there is no such plan."""
    sec = _sections(text)
    plans = _plans(sec.get("plans", []))
    at = next((i for i, p in enumerate(plans) if (p["plan"] == plan if plan else p["status"] != "done")), None)
    if at is None:
        return None
    this = plans[at]
    rows = {m[1]: line[2:] for line in sec.get("requirements", []) if (m := re.match(r"- ([A-Z][\w-]*\d): ", line))}
    last = {m[1]: (m[2], line[2:]) for line in sec.get("results", []) if (m := _RESULT.match(line))}
    decided = [line[2:] for line in sec.get("shared decisions", []) if re.match(r"- D\d+: ", line)]
    binds = re.compile(rf"\bbinds\s*:[^—]*\b(?:{this['plan']}|all)\b", re.I)
    return {"plan": this["plan"], "title": this["title"], "place": f"{at + 1} of {len(plans)}",
            "covers": {i: rows.get(i, "NOT IN ## Requirements") for i in this["covers"]},
            "binds": [d for d in decided if binds.search(d)],
            "does_not_name_this_plan": [d for d in decided if not binds.search(d)],
            "boundaries": [line[2:] for line in sec.get("boundaries", []) if line.startswith("- ")],
            "owner_first": _owner_first(sec, this),
            "open_from_earlier": [t for v, t in last.values() if v != "ACHIEVED"],
            "earlier_open": [p["plan"] for p in plans[:at] if p["status"] != "done"]}


def _spec_ref(plan_dir):
    """``(path, plan)`` of the plan's SPEC.md line, or None. An unreadable manifest is None:
    this step reports, so it never stops a plan from completing."""
    try:
        manifest = sj.load_dict((Path(plan_dir) / "manifest.json").read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError):
        return None
    ref = sj.get_dict(manifest, "spec_ref") or {}
    path, plan = sj.get_str(ref, "path"), sj.get_str(ref, "plan")
    return (posixpath.normpath(path), plan) if path and plan else None


def _built(root, ref):
    """The folder of a plan that is already built for ``ref``, newest name last, or None."""
    found = [p.parent.name for p in sorted((Path(root) / "_plans").glob("*/manifest.json"))
             if _spec_ref(p.parent) == ref]
    return f"_plans/{found[-1]}" if found else None


def _main_behind(ctx):
    """No remote and the plan ran in a linked work folder: the land moved THAT folder's branch
    (isolation contract 4.0), so the primary checkout, where the next plan starts, lacks it."""
    if ctx["remote"]:
        return None
    rc, out, _ = git(["worktree", "list", "--porcelain"], ctx["root"])
    first = out.split("\n\n", 1)[0].splitlines() if rc == 0 else []
    path = next((x[9:] for x in first if x.startswith("worktree ")), None)
    branch = next((x[18:] for x in first if x.startswith("branch refs/heads/")), None)
    if not path or not branch or branch == ctx["default"]:
        return None
    if git(["merge-base", "--is-ancestor", ctx["default"], branch], ctx["root"])[0] == 0:
        return None
    return {"branch": branch, "has_the_plan": ctx["default"],
            "argv": ["git", "-C", path, "merge", "--ff-only", ctx["default"]]}


def attach(ctx, action):
    """Add ``next_plan`` to a finished plan's ``complete``. A plan without ``spec_ref`` is unchanged."""
    ref = _spec_ref(ctx["plan_dir"])
    if ref is None:
        return action
    path, plan = ref
    default = f"{ctx['remote']}/{ctx['default']}" if ctx["remote"] else ctx["default"]
    raw = fr.blob(ctx["root"], default, path)   # the merged text, not a checkout that may be behind
    if raw is None:
        return {**action, "next_plan": {"finished": plan, "error": f"{path} is not on {default}"}}
    out = read_spec(raw.decode("utf-8", "replace"), plan, ctx["slug"])
    if out is None:
        return {**action, "next_plan": {"finished": plan, "error": f"{path} on {default} does not list {plan}"}}
    out["main_behind"] = _main_behind(ctx)
    if out["next"]:
        built = _built(ctx["root"], (path, out["next"]["plan"]))
        out["command"] = (f"/plan-execute {built} --auto" if built
                          else f"/plan-builder {out['next']['plan']} from {path}")
    out["hint"] = ("show the owner what is open and `owner_first`, then ask for one go: "
                   "references/land-and-finish.md, 'The next plan'. Never start it without the go")
    return {**action, "next_plan": out}


def start(spec, plan=None):
    """``read_start`` plus what stops a fresh session from starting there. Raises ValueError."""
    import finish  # noqa: PLC0415  (finish imports this module)
    import land_state as lst  # noqa: PLC0415
    spec = Path(spec).resolve()
    rc, top, _ = git(["rev-parse", "--show-toplevel"], spec.parent)
    if rc != 0 or not spec.is_file():
        raise ValueError(f"{spec} is not a file in a git repository")
    root = Path(top.strip()).resolve()
    text, path = spec.read_text(encoding="utf-8"), spec.relative_to(root).as_posix()
    out = read_start(text, plan)
    if out is None:
        raise ValueError(f"{path} lists no {'plan ' + plan if plan else 'plan that is not done'}")
    remotes = lst.writable_remotes(str(root))
    remote = "origin" if "origin" in remotes else (remotes[0] if len(remotes) == 1 else None)
    first = git(["worktree", "list", "--porcelain"], root)[1].split("\n\n", 1)[0].splitlines()
    primary = Path(next((x[9:] for x in first if x.startswith("worktree ")), str(root)))
    default = finish._default_branch(str(root if remote else primary), remote)
    ref = f"{remote}/{default}" if remote else default
    stops = []
    if git(["status", "--porcelain", "--", path], root)[1].strip():
        stops.append(f"{path} is not committed")
    if (there := fr.blob(str(root), ref, path)) is None or there.decode("utf-8", "replace") != text:
        stops.append(f"{ref} does not have this version of {path}, and a fresh session starts from {ref}")
    _, hidden, _ = git(["ls-files", "--others", "--ignored", "--exclude-standard", "--directory"], primary)
    built = _built(root, (path, out["plan"]))
    return {**out, "command": f"/plan-execute {built} --auto" if built else f"/plan-builder {out['plan']} from {path}",
            "start_from": default, "stops": stops,
            "not_in_a_new_folder": [x for x in hidden.splitlines() if x.endswith("/") and not _CACHE.search(x)]}


def main(argv):
    if len(argv) not in (1, 2):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        print(json.dumps(start(*argv), indent=2, ensure_ascii=False))
    except ValueError as exc:
        print(f"next_plan: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
