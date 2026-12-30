"""Use the land registry to check a plan PR from any checkout on this machine."""
import json
import os
import re
from pathlib import Path


def _read_record(path):
    try:
        record = json.loads(path.read_bytes())
    except ValueError as exc:
        raise ValueError(f"invalid JSON in {path}") from exc
    if not isinstance(record, dict):
        raise ValueError(f"expected a JSON object in {path}")
    return record


def lock_dirs(repo):
    root = Path(os.environ.get("LAND_HOLD_DIR") or "~/.gearbox-state/land-holds").expanduser()
    name = "__".join(re.sub(r"[^A-Za-z0-9._-]", "_", s) for s in repo.split("/", 1))
    pointer = _read_record(root / f"{name}.json")
    raw = pointer.get("locks_dirs")
    paths = [*(raw if isinstance(raw, list) else ()), pointer.get("locks_dir")]
    dirs = list(dict.fromkeys(x for x in paths if isinstance(x, str) and x))
    if not dirs:
        raise KeyError("locks_dir")
    return dirs


def _failed(record, gated):
    """The plan's own checks that did not pass and that the owner did not answer for this run (as in land_pr_merged._ungated)."""
    red = gated.get("red") or []
    if not isinstance(red, list):
        return ["an unreadable list of failed checks"]
    boxes = record.get("on_box_gates")
    boxes = boxes if isinstance(boxes, dict) else {}
    answered = {g for g, r in boxes.items() if isinstance(r, dict) and gated.get("gate_key")
                and r.get("gate_key") == gated["gate_key"] and r.get("outcome") == "verified-on-box"}
    return sorted({str(g) for g in red} - answered)


def plan_refusals(repo, number, pr):
    # A peer can push a new commit while the plan still records the previous one.
    branch = pr["headRefName"]
    if not re.fullmatch(r"plan/[^/]+", branch) or branch in ("plan/.", "plan/.."):
        return []
    slug = branch.split("/", 1)[1]
    try:
        dirs = lock_dirs(repo)
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError) as exc:
        return [f"cannot read plan registry for {repo}: {exc}"]
    for locks in dirs:
        path = Path(locks).parent / "plan-state" / slug / "land.json"
        try:
            record = _read_record(path)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            return [f"cannot read plan record {path}: {exc}"]
        if record.get("branch") != branch or record.get("pr_url") != f"https://github.com/{repo}/pull/{number}":
            continue
        gated = record.get("pr_gated")
        head = pr["headRefOid"]
        if record.get("pr_head") != head or not isinstance(gated, dict) or gated.get("head") != head:
            return [f"plan {slug} has not published and checked {head}; run land-resume for that plan"]
        if red := _failed(record, gated):
            return [f"plan {slug} has failed checks, or checks that did not run, on this commit: {', '.join(red)}; repair them and land the plan again, or ask the owner"]
    return []
