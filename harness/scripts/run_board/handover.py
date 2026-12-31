"""Hand the owner's answer to the tab that asked, at once, through Orca's own mailbox.

The coordinator is a session: while it works, a click waited for minutes (2026-12-27: the owner clicked, saw nothing move,
and typed the same answer again). Orca wakes the tab for a "handoff"; it never types into a tab that shows a permission menu.
"""
import shutil
import subprocess
import sys
import time
from pathlib import Path

from history import sj

sys.path.append(str(Path(__file__).resolve().parents[1]))       # scripts/: append, never shadow this folder
from orca_path import orca_path  # noqa: E402

ORCA = orca_path()
BODY = """The owner answered you on the Today page at %s.
Question: %s
Answer: %s
The owner's own words: %s
This is only for session %s. If `echo $CLAUDE_CODE_SESSION_ID` prints another number, do nothing: two tabs can have one name.
Check it first: python3 ~/.claude/scripts/owner_word.py "pick %s"
The proof says what the answer covers. Then do it now. Send no reply: your next report shows the result."""


def there():
    """True when this computer has the Orca program."""
    return shutil.which(ORCA) is not None


def orca(*args):
    """The answer of the Orca program, or None when it is not there or refuses."""
    if not there():
        return None                                     # no fault: the page works without Orca and says what is missing
    try:
        run = subprocess.run([ORCA, *args, "--json"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as problem:
        print("Orca did not answer: %s" % problem, file=sys.stderr)
        return None
    answer = sj.load_dict(run.stdout) or {}
    if run.returncode or not answer.get("ok"):
        print("Orca refused `%s`: %s" % (" ".join(args[:2]), (run.stderr or run.stdout)[-300:]), file=sys.stderr)
        return None
    return answer.get("result") or {}


def launch(*args):
    """(exit code, the whole JSON answer, True when the time ran out). For a call that can have worked although its answer is a fault:
    the caller must see which fault. The exit code is None when there is none."""
    try:
        run = subprocess.run([ORCA, *args, "--json"], capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        print("Orca gave no answer to `%s` in 60 seconds" % " ".join(args[:2]), file=sys.stderr)
        return None, {}, True
    except OSError as problem:
        print("Orca did not start: %s" % problem, file=sys.stderr)
        return None, {"ok": False, "error": {"code": "runtime_unavailable", "message": str(problem)}}, False
    if run.returncode:
        print("Orca refused `%s`: %s" % (" ".join(args[:2]), (run.stderr or run.stdout)[-300:]), file=sys.stderr)
    return run.returncode, sj.load_dict(run.stdout) or {}, False


def address(tab, ask=orca):
    """The Orca address of the one tab with this name, or with this last message, or with this last prompt in this folder.
    Orca names the tab of a job after the job, and Claude names it after its first words: 10 clicks of the owner in 2 minutes
    reached nobody, and only the last prompt was the same on both sides."""
    spaces = ask("worktree", "ps") or ask("worktree", "ps") or {}      # a busy Mac: once no answer in 15 s, and 0.1 s a minute later
    agents = [{**a, "folder": w.get("path")} for w in spaces.get("worktrees") or [] for a in w.get("agents") or [] if a.get("address")]
    said, prompt = tab.get("said") or "", tab.get("prompt") or ""
    for found in ({a["address"] for a in agents if a["address"] == tab.get("session")},                  # a tab with another agent
                  {a["address"] for a in agents if a.get("conversationName") == tab.get("name")},
                  {a["address"] for a in agents if len(a.get("lastAssistantMessage") or "") > 20 and said.startswith(a["lastAssistantMessage"][:80])},
                  {a["address"] for a in agents if a.get("prompt") and a["folder"] == tab.get("cwd") and prompt[:150] == a["prompt"][:150]}):
        if len(found) == 1:
            return found.pop()
    return None


def show(tab, ask=orca, front=("open", "-b", "com.stablyai.orca")):
    """The owner's button: put this tab on the screen and type nothing. Returns an error text, or None."""
    to = address(tab, ask)
    if not to:
        return "Orca has no such tab, or it cannot tell two tabs with this name apart."
    if ((ask("terminal", "switch", "--terminal", to) or {}).get("focus") or {}).get("navigated") is not True:
        return "Orca did not show the tab. Try again, or open it in Orca."
    if sys.platform != "darwin":
        return None                                     # `open -b` is only on a Mac; elsewhere the switch is all that we can do
    try:
        subprocess.run(front, check=True, capture_output=True, timeout=15)        # the switch alone leaves the browser in front
    except (OSError, subprocess.SubprocessError) as problem:
        print("Orca did not come to the front: %s" % problem, file=sys.stderr)
        return "Orca shows the tab now, but its window did not come to the front."
    return None


def deliver(rec, tab, ask=orca):
    """True when Orca took the message for the tab that asked. Else the coordinator must carry the answer."""
    to = address({**tab, "name": rec["tab"]}, ask) if rec["tab"] else None
    if not to:
        return False
    body = BODY % (time.strftime("%H:%M", time.localtime(rec["ts"])), rec["title"], (rec["key"] + " " if rec["key"] != "steps" else "\n") + rec["option"],
                   rec["note"] or "none", rec["session"], rec["id"])
    return ask("orchestration", "send", "--to", to, "--from", to, "--type", "handoff", "--subject", "The owner answered your question on the Today page",
               "--body", body) is not None
