"""Owner-prioritized requirements per project for Run Board.

Stored in `~/.gearbox-state/run-board/priorities.json` with atomic write under an exclusive file lock.
Surfaced on Projects (3D building + List views) and readable by the coordinator so issues that
slipped through ("no later plan check" / "in no plan") stay visibly prioritised until resolved.
"""
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

PATH = Path.home() / ".gearbox-state" / "run-board" / "priorities.json"
PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,120}$")
REQ_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-?\d+$")


def load(path=PATH):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


@contextmanager
def _locked(path=PATH):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target.with_suffix(".lock"), "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = load(target)
        yield data
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".priorities-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


MIMES = {
    ".html": ("text/html; charset=utf-8", "iframe"),
    ".pdf": ("application/pdf", "pdf"),
    ".mp4": ("video/mp4", "video"),
    ".png": ("image/png", "image"),
    ".svg": ("image/svg+xml", "image"),
    ".md": ("text/plain; charset=utf-8", "markdown"),
    ".txt": ("text/plain; charset=utf-8", "markdown"),
}


def view_file(projects, address, index, inside):
    """Return (Path, content_type, media_kind) for one listed project file, or None."""
    project = projects.facts.get(str(address)) or projects.last().get(str(address)) or {}
    files = project.get("files") or []
    if not (isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(files)):
        return None
    path = inside(Path(files[index][1]), *project["roots"])
    if path is None:
        return None
    ctype, media = MIMES.get(path.suffix.lower(), ("application/octet-stream", "iframe"))
    return path, ctype, media


def plan_page(projects, address_or_repo, plan_name, inside):
    """Return Path to PLAN.html for a known project plan, strictly inside its repo trees."""
    if not plan_name or not PROJECT_RE.fullmatch(str(plan_name)):
        return None
    facts = projects.facts or projects.last()
    for addr, p in facts.items():
        if "problem" in p:
            continue
        if addr == address_or_repo or Path(p["root"]).name == address_or_repo:
            for tree in p.get("trees", []):
                cand = Path(tree) / "_plans" / plan_name / "PLAN.html"
                if cand.is_file() and inside(cand, *p["roots"]):
                    return cand.resolve()
    return None


def prioritize(projects, body, path=PATH):
    """Toggle priority on a project requirement. Returns (is_prioritized, error_or_None)."""
    address, req_id = str(body.get("project") or ""), str(body.get("req") or "")
    project = projects.facts.get(address) or projects.last().get(address)
    if not project or "problem" in project:
        return False, "Unknown project."
    req = next((r for r in project.get("reqs", []) if r["id"] == req_id), None)
    if not req:
        return False, "Requirement not found in this project."
    active = body.get("active") if isinstance(body.get("active"), bool) else None
    is_on, err = toggle(address, req_id, short=req["short"], note=str(body.get("note") or ""), active=active, path=path)
    if not err:
        project["priorities"] = for_project(address, path=path)
    return is_on, err


def start_req(projects, body, starts):
    """Launch an Orca Claude tab to plan or fix a requirement gap. Returns error or None."""
    address, req_id = str(body.get("project") or ""), str(body.get("req") or "")
    project = projects.facts.get(address) or projects.last().get(address)
    if not project or "problem" in project:
        return "Unknown project."
    if not any(r["id"] == req_id for r in project.get("reqs", [])):
        return "Requirement not found in this project."
    return starts.start_requirement(address, req_id, project["root"])


def open_external(projects, body, inside, texts):
    """Show one file of the lists externally: a page/film in its own app, a text file in Orca."""
    project = projects.facts.get(str(body.get("project")), {})
    files = project.get("files") or []
    i = body.get("file")
    path = inside(Path(files[i][1]), *project["roots"]) if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(files) else None
    if path is None:
        return "This file is not there any more. Load the page again."
    text = path.suffix.lower() in texts
    if text and projects.ask("file", "open", str(path), "--focus") is not None:
        return None
    try:
        projects.show(["open", *["-t"] * text, str(path)] if sys.platform == "darwin" else ["xdg-open", str(path)], check=True, capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return "This computer did not open %s" % path
    return None


def for_project(project, path=PATH):
    """{req_id: {ts, short, note}} for one project address."""
    bucket = load(path).get(project)
    return dict(bucket) if isinstance(bucket, dict) else {}


def toggle(project, req_id, short="", note="", active=None, path=PATH):
    """Set or toggle priority on (project, req_id). Returns (is_prioritized, error_or_None)."""
    if not isinstance(project, str) or not PROJECT_RE.fullmatch(project):
        return False, "Unknown project."
    if not isinstance(req_id, str) or not REQ_RE.fullmatch(req_id):
        return False, "Invalid requirement identifier."
    with _locked(path) as data:
        bucket = data.setdefault(project, {})
        if not isinstance(bucket, dict):
            bucket = data[project] = {}
        currently = req_id in bucket
        want = (not currently) if active is None else bool(active)
        if want:
            bucket[req_id] = {
                "ts": time.time(),
                "short": str(short or "")[:200],
                "note": str(note or "")[:400],
            }
        else:
            bucket.pop(req_id, None)
            if not bucket:
                data.pop(project, None)
        return want, None
