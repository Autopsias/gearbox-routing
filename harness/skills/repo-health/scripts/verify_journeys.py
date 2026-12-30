"""The optional journey index and the proof receipts of a repo's verify skill (split from probes.py for its size limit)."""
import json
import os
from pathlib import Path

from common import run
from proof_run import strict_loads

VERIFY_SKILL = ".claude/skills/verify/SKILL.md"

JOURNEYS = ".claude/skills/verify/journeys.json"


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def journeys_state(repo):
    """none | valid | invalid: the optional journey index (a list, or {"journeys": list})."""
    if not os.path.lexists(repo / JOURNEYS):
        return "none"
    try:
        data = strict_loads((repo / JOURNEYS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "invalid"
    rows = data.get("journeys") if isinstance(data, dict) else data
    ok = isinstance(rows, list) and bool(rows) and all(
        isinstance(r, dict) and _text(r.get("id")) and _text(r.get("command"))
        and isinstance(r.get("path_prefixes"), list) and r["path_prefixes"]
        and all(map(_text, r["path_prefixes"])) for r in rows) and len({r["id"] for r in rows}) == len(rows)
    return "valid" if ok else "invalid"


def verify_proof(repo, skill_text):
    """proven | stale | none: a PROVEN replay_verify.py receipt for this repo.

    Receipts live in $REPLAY_PROOF_ROOT (default ~/.gearbox-state/verify-proofs)/<repo name>/,
    under this folder's name or the main checkout's (a linked worktree);
    proven only when its skill_hash and journeys_hash match the CURRENT files.
    """
    root = Path(os.environ.get("REPLAY_PROOF_ROOT") or Path.home() / ".gearbox-state" / "verify-proofs")
    rc, cur = run(["git", "hash-object", "--no-filters", VERIFY_SKILL], repo)
    index = None  # no journeys.json: only a receipt without journeys_hash matches
    if os.path.lexists(repo / JOURNEYS):
        jrc, out = run(["git", "hash-object", "--no-filters", JOURNEYS], repo)
        index = out.strip() if jrc == 0 else ""  # "" matches no receipt
    names, proven = {repo.name}, []
    grc, common = run(["git", "rev-parse", "--git-common-dir"], repo)
    git_dir = (repo / common.strip()).resolve()
    if grc == 0 and git_dir.name == ".git":
        names.add(git_dir.parent.name)
    receipts = sorted(f for name in names for f in (root / name).glob("*.json"))
    for f in receipts if skill_text is not None and rc == 0 else []:
        try:
            r = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(r, dict) and r.get("verdict") == "PROVEN":
            proven.append((r.get("skill_hash"), r.get("journeys_hash")))
    return "none" if not proven else "proven" if (cur.strip(), index) in proven else "stale"
