#!/usr/bin/env python3
"""Prototype records: one checker for plans (spec.json `prototypes`) and endeavours
(docs/spec/prototypes.json). The method is ~/.claude/references/prototyping.md.

    prototypes.py check <plan folder | endeavour folder>   exit 0 clean, 1 problems, 2 not readable
    prototypes.py report <folder> [<folder> ...]           per kind: how many ran, how many changed something

`refuse_new_plan` runs on the FIRST build of a plan only, as chain_rule.check does: a plan that
already runs gets a warning, never a refusal.
"""

import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plan-execute" / "scripts"))
import safe_json as sj  # noqa: E402

KINDS = ("screen", "output", "flow", "process", "technical", "data")
RAN = ("yes", "no", "unclear")
STATUSES = ("planned", *RAN, "skipped")
TEXT_KEYS = {
    "id", "kind", "question", "status", "runs_in", "yes_bar", "no_bar", "data", "evidence",
    "ai_check", "owner_look", "changed", "why_skipped",
}
KEYS = TEXT_KEYS | {"binds", "minutes"}
NEEDS = {
    "planned": ("yes_bar", "no_bar", "runs_in"),
    "skipped": ("why_skipped",),
    **dict.fromkeys(RAN, ("yes_bar", "no_bar", "data", "evidence", "changed")),
}
OWNER_LOOK_KINDS = ("screen", "output")
MEASURED_KINDS = ("technical", "data")  # the bar decides, no reader
MIN_SCHEMA = 9
METHOD = "~/.claude/references/prototyping.md"
_SCREEN_FILE = re.compile(r"\.(?:tsx|jsx|vue|svelte|css|scss|html)\b")


def _record_problems(r, where):
    out = [f"{where}: unknown key {k!r}" for k in sorted(set(r) - KEYS)]
    out += [f"{where}: {k!r} must be text" for k in sorted(TEXT_KEYS & set(r)) if not isinstance(r[k], str)]
    if out:
        return out
    if r.get("kind") not in KINDS:
        out.append(f"{where}: kind must be one of {', '.join(KINDS)}")
    status = r.get("status")
    if status not in STATUSES:
        return [*out, f"{where}: status must be one of {', '.join(STATUSES)}"]
    needed = ("question", *NEEDS[status])
    if status in RAN and r.get("kind") in OWNER_LOOK_KINDS:
        needed += ("owner_look",)
    if status in RAN and r.get("kind") not in MEASURED_KINDS:
        needed += ("ai_check",)
    return out + [f"{where}: a {status!r} record needs {k!r}" for k in needed if not r.get(k, "").strip()]


def record_problems(records, session_ids=None):
    """Every shape fault. `session_ids` is given for a plan: a planned record names one of them."""
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        return ["'prototypes' must be a list of objects"]
    out, seen = [], set()
    for n, r in enumerate(records, 1):
        rid = r.get("id")
        where = rid if isinstance(rid, str) and rid else f"record {n}"
        if not re.fullmatch(r"PT\d+", str(rid)):
            out.append(f"{where}: id must be PT and a number")
        if rid in seen:
            out.append(f"{where}: the id is used twice")
        seen.add(rid)
        out += _record_problems(r, where)
        if session_ids is not None and r.get("status") == "planned" and r.get("runs_in") not in session_ids:
            out.append(f"{where}: runs_in must name the session that runs it, got {r.get('runs_in')!r}")
    return out


def _screen_sessions(spec):
    items = {it.get("id"): it for it in spec.get("items") or []}
    for s in spec.get("sessions") or []:
        own = [items[i] for i in s.get("items") or [] if i in items]
        if any(it.get("mockup") or _SCREEN_FILE.search(str(it.get("touches") or "")) for it in own):
            yield s["id"]


def plan_gaps(spec):
    """What a plan leaves out. Text for a warning, or for the refusal of a new plan."""
    records = spec.get("prototypes") or []
    if not records:
        return ["the plan has no prototype record"]
    screens = list(_screen_sessions(spec))
    if screens and not any(r.get("kind") == "screen" for r in records):
        return [f"{', '.join(screens)} change a screen, and no record has kind 'screen'"]
    return []


def warn_plan(spec):
    """Shape faults refuse in every build; a gap in a plan of the current version only warns."""
    if spec.get("prototypes") is not None:
        faults = record_problems(spec["prototypes"], {s["id"] for s in spec["sessions"]})
        if faults:
            raise ValueError("prototypes: " + "; ".join(faults))
    if (spec.get("plan_schema_version") or 0) >= MIN_SCHEMA:
        for gap in plan_gaps(spec):
            print(f"WARNING: {gap}. Run /plan-harden --prototypes on this plan. Method: {METHOD}", file=sys.stderr)


def refuse_new_plan(spec):
    if (spec.get("plan_schema_version") or 0) >= MIN_SCHEMA and (gaps := plan_gaps(spec)):
        raise ValueError(
            f"PROTOTYPES refused: {'; '.join(gaps)}. List the doubts of this plan and add one record "
            f"for each to the top-level list `prototypes`. A doubt that needs no prototype is a record "
            f"with status 'skipped' and `why_skipped`. Method: {METHOD}"
        )


def section(spec):
    """The records as every session reads them ('' without records)."""
    records = (spec or {}).get("prototypes") or []
    if not records:
        return ""
    lines = [
        "## Prototypes: what was tried, and what to match\n",
        "Match each approved example; report a difference in `deviations`. Never build on a `no`. "
        f"A `planned` record that names this session runs first, before other work: {METHOD}. "
        "Save the finished record as `_evidence/prototypes/<id>.json` in the plan folder; a file there is "
        "newer than this list. On `no`, change your approach inside your scope, or close `BLOCKED` with "
        "the measurement.\n",
    ]
    for r in records:
        head = f"- **{r['id']}** ({r['kind']}, {r['status']}): {r['question']}"
        keys = ("why_skipped",) if r["status"] == "skipped" else (
            "runs_in", "yes_bar", "no_bar", "evidence", "changed", "owner_look")
        lines.append(head + "".join(f" · {k}: {r[k]}" for k in keys if r.get(k)))
    return "\n".join(lines) + "\n"


CLOSING_CHECK = f"""## AI user check (do this first)

Before you open a closeout, the plan page or any code:

1. Read only the owner's words (above, or the goal in the plan's `spec.json` when none stand here) and use the finished result: open the page, run the command, or read a real output of today.
2. Start a fresh agent with the prompt under "The AI check" in {METHOD}. When you cannot start one, do its tasks yourself now, and write your faults down before you read anything else.
3. Check each fault yourself. A fault that defeats the owner's words is a `GAP` of the criterion it breaks, also when every test passes.
4. A `screen` record whose `owner_look` is `waiting` is a `GAP`: the decision card shows the finished screen and asks the owner for the last word.
"""


def _read(path):
    """The object in the file. A broken file is an error here, never "no records"."""
    if (data := sj.load_dict(path.read_bytes())) is None:
        raise ValueError(f"{path}: not a JSON object")
    return data


def _with_results(records, folder):
    """A session never edits spec.json: its finished record is a file, and that file wins."""
    files = sorted((folder / "_evidence/prototypes").glob("PT*.json"))
    if not isinstance(records, list) or not files:
        return records
    done = {r.get("id"): r for r in map(_read, files)}
    return [done.get(r.get("id"), r) for r in records]


def load(folder):
    """(records, spec or None). An endeavour without the file has no records: None."""
    folder = Path(folder).expanduser()
    if (folder / "spec.json").is_file():
        spec = _read(folder / "spec.json")
        return _with_results(spec.get("prototypes"), folder), spec
    f = folder / "docs/spec/prototypes.json"
    if f.is_file():
        return _read(f).get("prototypes"), None
    if (folder / "docs/spec").is_dir() or (folder / "SPEC.md").is_file():
        return None, None
    raise OSError(f"{folder}: no spec.json, no docs/spec and no SPEC.md")


def check(folder):
    records, spec = load(folder)
    if records is None:
        return ["no prototype records yet: list the doubts first"]
    ids = {s["id"] for s in spec.get("sessions") or []} if spec else None
    return record_problems(records, ids) + (plan_gaps(spec) if spec else [])


def report(folders):
    ran, changed, minutes, skipped = Counter(), Counter(), Counter(), Counter()
    once = {}  # a private trial folder and its plan hold the same records: the copy that ran counts
    for folder in folders:
        for r in load(folder)[0] or []:
            key = (r.get("kind"), r.get("question"))
            if key not in once or (r.get("status") in RAN and once[key].get("status") not in RAN):
                once[key] = r
    for (kind, _), r in once.items():
        skipped[kind] += r.get("status") == "skipped"
        if r.get("status") in RAN:
            ran[kind] += 1
            changed[kind] += not r.get("changed", "").strip().lower().startswith(("nothing", "proposed"))
            minutes[kind] += r.get("minutes") or 0
    return [
        f"{k}: {ran[k]} ran, {changed[k]} changed something, {minutes[k]} minutes, {skipped[k]} skipped"
        for k in KINDS
    ]


def main(argv):
    if len(argv) < 2 or argv[0] not in ("check", "report"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        if argv[0] == "report":
            print("\n".join(report(argv[1:])))
            return 0
        problems = check(argv[1])
    except (OSError, ValueError) as e:
        print(f"cannot read: {e}", file=sys.stderr)
        return 2
    print("\n".join(problems) or "prototypes: ok")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
