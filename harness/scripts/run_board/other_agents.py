"""The tabs that run no Claude Code session: Google's Antigravity, Codex. They keep no transcript that this page can read, so
Orca's list and their screen say what they do. On 2026-12-28 two such tabs stood still for two hours and the page did not show them."""
import re
from typing import Any

from handover import orca

MARK = re.compile(r"\s*(?:[●○▸▾>─━│└├⚠✻✽⏺•…]|\?\s|esc to|Error ID|Tip:)")          # a tool line, a frame, the input line: not its words
PROBLEM = re.compile(r"\s*⚠\s*(.+)")
LINES = "1500"                          # the kept part of the screen: enough to see which plan it works on


def last_said(lines):
    """(its newest two sentences, the warning that came after them or "")."""
    said: list[str] = []
    problem, open_ = "", False
    for line in lines:
        if line.startswith("  ") and line.strip() and not MARK.match(line):
            said, open_, problem = [*(said if open_ else []), line.strip()], True, ""
            continue
        open_ = False
        if m := PROBLEM.match(line):
            problem = m[1].strip()
    return " ".join(re.split(r"(?<=[.!?])\s+", " ".join(said))[-2:]), problem          # a screen has no empty lines: the end is the newest


def agents(ask=orca):
    """[{name, status, changed, said_at, cwd, now, data}], like the tabs of today.py. Nothing when Orca gives no answer."""
    found: list[dict[str, Any]] = []
    for space in (ask("worktree", "ps") or {}).get("worktrees") or []:
        for a in space.get("agents") or []:
            if a.get("agentType") in (None, "claude") or not a.get("address"):
                continue
            screen, kept = ((ask("terminal", "read", "--terminal", a["address"], *how) or {}).get("terminal") or {} for how in (("--screen",), ("--limit", LINES)))
            said, problem = last_said([str(x) for x in screen.get("tail") or []])
            main = (a.get("mainAgent") or {}).get("state")
            status = "idle" if problem else "busy" if main == "working" else "shell" if a.get("state") == "working" else "idle"
            found.append({"session": a["address"], "name": a.get("conversationName") or "A tab with no name", "status": status, "changed": (a.get("stateStartedAt") or 0) / 1000,
                          "said_at": (a.get("updatedAt") or 0) / 1000, "cwd": space.get("path") or "", "now": f"It stopped: {problem}" if problem else said or "It said nothing yet",
                          "data": "\n".join(str(x) for x in kept.get("tail") or []).encode()})
    return found
