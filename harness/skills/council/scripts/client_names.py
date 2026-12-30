#!/usr/bin/env python3
"""Client names and marks that stop a council request, and which of them the owner approved for a guest.

Standard-library only. The approvals themselves are parsed by plan-execute's ssot_policy.py, the one parser.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

OWN_NAMES_FILE = Path(os.path.expanduser("~/.claude/client-names.txt"))


def _own_names(path: Path) -> tuple[str, ...]:
    """The user's own client names, one per line, in a file that no update replaces (/repo-review reads it too).

    A file that exists but cannot be read, or a name that /repo-review cannot find in raw bytes, raises:
    a request must not run with a part of the list."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        if path.is_symlink():  # a broken link is not "no list"
            raise
        return ()
    names = [line.split("#", 1)[0].strip() for line in text.splitlines()]
    for name in filter(None, names):
        if not re.fullmatch(r"[A-Za-z0-9 .,&'+@_-]+", name):
            raise ValueError(f"{path}: {name!r} has a letter that the file scan cannot match. Write only the part "
                             "of the name with plain letters, for example 'chnica' for 'T\u00e9chnica'")
    return tuple(filter(None, names))


# The first line holds examples. Your own clients: one name per line in ~/.claude/client-names.txt
DEFAULT_DENY_TERMS: tuple[str, ...] = tuple(dict.fromkeys((
    "globex", "globexenergy", "globex.com", "initech", "vandelay", "hooli",
    "client-confidential", "strictly-confidential", "do-not-distribute",
) + _own_names(OWN_NAMES_FILE)))
_GUEST_VENDORS: dict[str, str] = {"claude": "anthropic", "codex": "openai", "gemini": "google"}
# The only profile folders that can sign in to Anthropic itself: the default one and Orca's copies of it.
_ANTHROPIC_PROFILES = r"/(\.claude|Library/Application Support/orca/claude-profiles/[^/]+/home)"


def _find_deny_term(text: str, deny_terms: tuple[str, ...]) -> str | None:
    lowered = text.lower()
    for raw in deny_terms:
        term = raw.strip().lower()
        if term and term in lowered:
            return raw
    return None


def _claude_goes_to_anthropic(ssot_policy: Any) -> bool:
    """Guests inherit our environment: in a GLM session the `claude` guest is served by z.ai, on Bedrock by AWS."""
    home = os.path.realpath(os.path.expanduser("~"))
    folder = os.path.realpath(os.environ.get("CLAUDE_CONFIG_DIR", "").strip() or os.path.join(home, ".claude"))
    if not re.fullmatch(re.escape(home) + _ANTHROPIC_PROFILES, folder):
        return False
    file = Path(folder, "settings.json")
    try:
        settings = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    except (OSError, ValueError):
        return False
    return ssot_policy.env_goes_to_anthropic(os.environ) and ssot_policy.settings_go_to_anthropic(settings)


def _guest_vendor(guest: Any, ssot_policy: Any) -> str:
    """Company that receives this guest's text, or "" (never approved) when the environment sends it elsewhere."""
    if guest == "claude" and not _claude_goes_to_anthropic(ssot_policy):
        return ""
    if guest == "codex" and os.environ.get("OPENAI_BASE_URL", "").strip():
        return ""
    return _GUEST_VENDORS.get(guest, "") if isinstance(guest, str) else ""


def _blocked_default_terms(ssot_policy: Any, guests: Any, ssot_text: str) -> tuple[str, ...]:
    """DEFAULT_DENY_TERMS that still stop a request to `guests`; every guest must be approved for the client."""
    return ssot_policy.client_blocked_terms(ssot_text, DEFAULT_DENY_TERMS, [_guest_vendor(g, ssot_policy) for g in guests])
