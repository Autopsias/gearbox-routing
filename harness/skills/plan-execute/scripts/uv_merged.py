"""Remove the uv environments of plans whose pull request is merged (contract §5, cleanup).

Land removes them only when it records the plan as landed. A plan that parked and was then
merged by hand or by merge_when_green.py never gets that record, so its folders stayed for
good (measured: 16 such plans). The daily janitor runs this sweep.

A plan that is not merged keeps its gate folders, but loses the worker folders of its finished
sessions, as `run.py plan` does. A plan that nobody runs again never got that clean-up (measured
2026-12-24: 4 such plans held 36 GB).

No tombstone: these plans have no recorded end, so a later setup may make the folders again.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import article_block as ab
import land_pr_merged as lpm
import land_state as lst
import safe_json as sj
import uv_envs as uve
import uv_prune as uvp

MIN_IDLE_DAYS = 2


def _owners(base_root):
    """``{plan folder: [key folder names]}`` from every readable owner.json."""
    plans = {}
    root_fd = os.open(base_root, uvp._DIR)
    try:
        for name in sorted(os.listdir(root_fd)):
            if not uvp.KEY.fullmatch(name):
                continue
            try:
                fd = os.open(name, uvp._DIR, dir_fd=root_fd)
            except OSError:
                continue   # a link or a file: never followed
            try:
                marker = uvp._read_json("owner.json", fd)
                plan_dir = sj.get_str(marker or {}, "plan_dir")
                if marker is not None and not plan_dir:
                    raise ValueError("owner.json names no plan folder")
            except ValueError:
                print("uv_merged: skipped an unreadable row", file=sys.stderr)
                continue   # not a marker this code may act on
            finally:
                os.close(fd)
            if plan_dir:
                plans.setdefault(plan_dir, []).append(name)
    finally:
        os.close(root_fd)
    return plans


def _not_merged(plan_dir):
    """Why GitHub does not prove this plan's work merged, or None when it does."""
    if not os.path.isdir(plan_dir):
        return "the plan folder is gone, so its pull request is unknown"
    ctx = lst.context(plan_dir)
    url = sj.get_str((lst.load(plan_dir, ctx) if ctx else None) or {}, "pr_url")
    try:
        if not url:   # merged outside `land`: the plan branch still names its pull request
            branch = f"plan/{os.path.basename(plan_dir)}"
            found = json.loads(lpm.gh(["pr", "list", "--state", "merged", "--head", branch, "--json", "url"],
                                      plan_dir))
            return None if len(found) == 1 else (
                f"no pull request is recorded for the plan, and {len(found)} merged ones have the branch {branch}")
        state = lpm.gh_object(["pr", "view", url, "--json", "state"], ctx["root"]).get("state")
    except lpm.GhFailed as e:
        return f"cannot read {url or 'the pull requests'}: {e}"
    return None if state == "MERGED" else f"{url} is {state}"


def _busy(base_root, names, newest, now):
    """Why the folders may still be in use, or None."""
    if now - newest < MIN_IDLE_DAYS * 86400:
        return f"something inside changed in the last {MIN_IDLE_DAYS} days"
    ps = subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True, text=True)
    if ps.returncode != 0 or any(n in ps.stdout for n in names):
        return "a running process names the folder, or ps could not check"
    if not all(uvp._idle(base_root / n) for n in names):
        return "lsof lists an open file inside it, or lsof could not check"
    return None


def prune_merged(apply=False, now=None):
    """One row per plan that owns environments. Dry run unless ``apply``."""
    now = time.time() if now is None else now
    base_root = uve.uv_root()[1]
    out = {"root": str(base_root), "apply": apply, "min_idle_days": MIN_IDLE_DAYS, "plans": []}
    if not os.path.isdir(base_root):
        return out
    for plan_dir, names in _owners(base_root).items():
        row = {"plan_dir": plan_dir, "folders": len(names)}
        out["plans"].append(row)
        try:
            why = _not_merged(plan_dir)
            html = Path(plan_dir, "PLAN.html")
            if why and apply and html.is_file():
                statuses = ab.read_all_statuses(html.read_text(encoding="utf-8"))
                row["worker_folders_removed"] = len(uvp.prune_finished_workers(plan_dir, statuses))
            if why is None:
                scans = [uvp._scan(str(base_root / n), None) for n in names]
                row["size"] = uvp._human(sum(size for _, size in scans))
                why = _busy(base_root, names, max(newest for newest, _ in scans), now)
        except (OSError, ValueError, uve.LockRefused, subprocess.SubprocessError) as e:
            why = str(e)
        if why:
            row["result"] = f"kept: {why}"
        elif not apply:
            row["result"] = "would remove"
        else:
            done = uvp.prune_plan_uv(plan_dir, tombstone=False)
            row["result"] = "removed" if done["uv_cleanup"] == "done" else (
                f"kept: {done.get('error') or done['kept']}")
    return out
