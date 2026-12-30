"""The project's _plans_index.md: register a plan, and correct its counts on --rebuild.

Moved out of build_plan.py (2026-12-07, file-size ratchet). Every read-modify-write holds an
exclusive flock on the index's folder and replaces the file whole, so two builds in one checkout
cannot drop a line, and no lock file appears in the repo.
"""
import fcntl
import os
import re
import sys
from contextlib import contextmanager
from datetime import date
from pathlib import Path


def today_iso():
    return date.today().isoformat()


@contextmanager
def exclusive_lock(index_path):
    """Exclusive flock on the index's folder (it survives os.replace of the file); yields the text."""
    fd = os.open(Path(index_path).parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield Path(index_path).read_text() if Path(index_path).is_file() else ""
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def refresh_index_counts(plan_html_path, spec):
    """--rebuild without --register-in: correct this plan's session and item counts in an
    existing _plans_index.md line. Never adds a line (2026-12-07: a scope cut left "6 sessions").
    """
    plan_dir = Path(plan_html_path).parent.resolve()
    if plan_dir.parent.name != "_plans":
        return None
    index_path = plan_dir.parent.parent / "_plans_index.md"
    if not index_path.is_file():
        return None
    with exclusive_lock(index_path) as body:
        new = re.sub(
            rf"^(- \*\*\[[^\]]+\]\({re.escape(f'_plans/{plan_dir.name}/PLAN.html')}\)\*\* · )\d+ sessions · \d+ items",
            lambda m: f"{m.group(1)}{len(spec['sessions'])} sessions · {len(spec['items'])} items",
            body,
            flags=re.MULTILINE,
        )
        if new == body:
            return None
        tmp = index_path.with_name(f".{index_path.name}.{os.getpid()}.tmp")
        tmp.write_text(new)
        os.replace(tmp, index_path)
    return index_path


def register_plan_in_project(plan_html_path, spec, project_root):
    project_root = Path(project_root).resolve()
    index_path = project_root / "_plans_index.md"
    plan_dir = plan_html_path.parent.resolve()
    try:
        rel_dir = plan_dir.relative_to(project_root)
    except ValueError:
        # ponytail: a plan built OUTSIDE the project has no path the index can
        # link to. Writing the absolute build path leaked 4 dead
        # /private/var/folders/.../tmp.XXXX entries into this repo's index — one
        # per temp build, because the de-dup regex below keys on that same path.
        print(
            f"WARNING: {plan_dir} is outside {project_root} — not registering it in "
            f"{index_path.name}. Rebuild the plan inside the project to register it.",
            file=sys.stderr,
        )
        return None, None
    rel_html = f"{rel_dir}/PLAN.html"

    title = spec["title"]
    today = today_iso()
    n_sessions = len(spec["sessions"])
    n_items = len(spec["items"])

    with exclusive_lock(index_path) as body:
        if not body:
            body = (
                "# Active Plans\n\n"
                "This file lists all plan dashboards in this project. Each plan is a directory\n"
                "built by the `plan-builder` skill — PLAN.html for viewing, manifest.json + sessions/\n"
                "for execution. To run a session: `/plan-execute <plan-dir>` (or `--session sNN`).\n\n"
                "## Plans\n\n"
            )

        entry = (
            f"- **[{title}]({rel_html})** · {n_sessions} sessions · {n_items} items · created {today}"
            f" · run: `/plan-execute {rel_dir}`\n"
        )
        existing = re.compile(
            rf"^- \*\*\[[^\]]+\]\({re.escape(rel_html)}\)\*\*([^\n]*)\n?", re.MULTILINE
        )
        if any(re.search(r"\bsuperseded\b", m[1], re.I) for m in existing.finditer(body)):
            print(f"Skipping superseded plan {rel_dir}", file=sys.stderr)
            return None, None
        body = existing.sub("", body)
        active = re.search(r"^## (?:Active )?Plans[ \t]*$", body, re.MULTILINE)
        if active:
            pos = active.end()
            body = body[:pos] + "\n\n" + entry + body[pos:].lstrip("\n")
        else:
            body = body.rstrip() + "\n" + entry
        tmp = index_path.with_name(f".{index_path.name}.{os.getpid()}.tmp")
        tmp.write_text(body)
        os.replace(tmp, index_path)

    snippet = (
        f"**Active plan:** [{title}]({rel_html}) · "
        f"{n_sessions} sessions · run via `/plan-execute {rel_dir}` · "
        f"see also `_plans_index.md`"
    )
    return index_path, snippet
