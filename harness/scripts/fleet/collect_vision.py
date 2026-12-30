"""A project's vision: missing, or not reviewed while the project moved on.

The owner's question of 2026-11-22: "nothing controls if my vision is properly
updated and moves as the project moves?" /spec-builder reads the vision at the
start of every run, but nothing asked for its review. This module finds the
vision on a repo's default branch (VISION.md, else the "## Vision" section of
STRATEGY.md), dates it the way the vision mode does
(skills/spec-builder/references/mode-vision.md, "Update: a vision that
exists"), and calls it behind when it is older than MAX_DAYS or more than
MAX_PRS pull requests merged after that day.

Two readers: collect() for the fleet snapshot (one act alert per behind vision,
one warn alert that lists the projects with none), and hooks/vision-line.py,
which says the same at the start of a session in that project. The owner said
on 2026-11-22 that the fleet is hardly used, so the session line does not
depend on it: everything here reads local git only, no snapshot, no network.

The behind alert holds only the approval date, never the count, because
the text of an alert then changes only when the owner approves the vision again.
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

from collect_alerts import alert
from collect_main_ci import _run, default_branch

MAX_DAYS = 30
MAX_PRS = 100  # owner pick 2026-11-22; 20 fired about every 4 days in gearbox and example-project
MARKER = re.compile(r"<!--\s*vision:\s*author-approved\s+(\d{4}-\d{2}-\d{2})\s*-->")
UPDATED = re.compile(r"^updated:\s*['\"]?(\d{4}-\d{2}-\d{2})", re.M)
SECTION = re.compile(r"^## Vision\s*$", re.M)
# One main-repo path per line: the owner turned the vision reminder off there.
OFF_FILE = Path.home() / ".gearbox-state" / "vision-off.txt"
# A squash merge ends its subject with "(#N)"; a merge commit starts "Merge pull request #N".
MERGED = re.compile(r"\(#\d+\)$|^Merge pull request #\d+")


def vision_ref(path):
    """origin's default branch, or HEAD for a repo with no remote (example-notes)."""
    ref = f"origin/{default_branch(path)}"
    return ref if _run(["git", "rev-parse", "--verify", "-q", ref], path).returncode == 0 else "HEAD"


def find_vision(path, ref):
    """-> (file name, text) of the vision at `ref`, or None."""
    for name in ("VISION.md", "STRATEGY.md"):
        r = _run(["git", "show", f"{ref}:{name}"], path)
        if r.returncode == 0 and (name == "VISION.md" or SECTION.search(r.stdout)):
            return name, r.stdout
    return None


def approved_on(path, ref, name, text):
    """The marker's date, else frontmatter `updated`, else the last commit to the file."""
    m = MARKER.search(text) or UPDATED.search(text)
    if m:
        return m.group(1)
    r = _run(["git", "log", "-1", "--format=%cs", ref, "--", name], path)
    return r.stdout.strip() or None


def merged_since(path, ref, since):
    """-> PRs merged AFTER the day `since` on `ref`, from local git; None if git fails.

    shortcut: reads the last fetch, so it lags GitHub until the next fetch (example-project:
    190 local against 195 on GitHub over 30 days); and PRs merged later
    on the approval day are not counted. Both can only delay an alert."""
    after = (date.fromisoformat(since) + timedelta(days=1)).isoformat()
    r = _run(["git", "log", "--first-parent", f"--since={after}T00:00", "--format=%s", ref], path)
    return sum(1 for s in r.stdout.splitlines() if MERGED.search(s)) if r.returncode == 0 else None


def is_behind(since, prs, today=None):
    days = ((today or date.today()) - date.fromisoformat(since)).days
    return days > MAX_DAYS or (prs is not None and prs > MAX_PRS)


def turned_off(path):
    """True when OFF_FILE lists `path` (blank lines and # comments are skipped)."""
    try:
        lines = OFF_FILE.read_text().splitlines()
    except OSError:
        return False
    return any(Path(s.strip()).expanduser() == path
               for s in lines if s.strip() and not s.lstrip().startswith("#"))


def off_command(path):
    return f"echo '{path}' >> ~/.gearbox-state/vision-off.txt"


def status(path, today=None):
    """-> None when the vision is current, `path` is not a checkout, or the owner turned
    the reminder off for it; ("none",) when there is no vision; ("behind", file name,
    approval date) when it is due a review."""
    path = Path(path).expanduser()
    if not (path / ".git").exists() or turned_off(path):
        return None
    ref = vision_ref(path)
    found = find_vision(path, ref)
    if not found:
        return ("none",)
    since = approved_on(path, ref, *found)
    if since and is_behind(since, merged_since(path, ref, since), today):
        return ("behind", found[0], since)
    return None


def behind_text(name, file, since):
    return (f"{name}: the vision in {file}, approved {since}, is due a review "
            f"(over {MAX_DAYS} days or over {MAX_PRS} merged pull requests since then)")


def collect(config):
    repos = config.get("repos", [])
    with ThreadPoolExecutor(max_workers=8) as pool:
        states = list(pool.map(lambda r: status(r.get("path", "")), repos))
    alerts, missing = [], []
    for repo, st in zip(repos, states):
        name = repo.get("name") or Path(repo.get("path", "")).name
        path = Path(repo.get("path", "")).expanduser()
        if st == ("none",):
            missing.append((name, path))
        elif st:
            rec = alert("vision", "act", behind_text(name, *st[1:]),
                        f"cd {path} && claude '/spec-builder update the vision'")
            alerts.append({**rec, "repo": name})
    if missing:
        alerts.append(alert("vision", "warn",
                            "No vision yet in: " + ", ".join(n for n, _ in missing)
                            + ". /spec-builder writes one with you, one question at a time.",
                            "\n".join(f"cd {p} && claude '/spec-builder write the vision'"
                                      for _, p in missing)))
    return {"alerts": alerts}


if __name__ == "__main__":
    from snapshot import load_config
    print(json.dumps(collect(load_config()), indent=2, ensure_ascii=False))
