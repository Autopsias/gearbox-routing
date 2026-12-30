"""Does a dispatched Claude agent still work? `dispatch_limits.py` asks every 30 seconds until the time limit.

An agent is silent when its record got no new step for SILENT_MIN minutes, none of its commands runs, it did not
end its turn and the model service can be reached. A repeated request is no step. A command that runs is never
silence, however long it takes. While the Mac sleeps or has no internet the time does not count: a new agent would
fail in the same way. Without a readable record nothing is silent, and the time limit still stops the agent.
"""
import os
import re
import socket
import time
from pathlib import Path
from urllib.parse import urlsplit

import safe_json as sj

SILENT_MIN = 20
SINCE = "2026-12-30T16:00"          # UTC
ASK_AFTER_S = 60                    # no step for this long: ask if the model service can be reached
LATER = re.compile(r"\(dispatched #(\d+)\)")         # a REPL command answers so at once and then runs: up to 29 minutes seen
LATER_END = re.compile(r'kind="repl-eval"[^>]* eval="(\d+)"[^>]* status="(?:settled|lost|failed)"')
CLOSERS = {"StructuredOutput", "SubagentHandback"}      # the call that returns the result of an agent


def mark(sid, end):
    """The words in the prompt of one dispatch that name its record."""
    return f"(dispatch {sid}-{end})"


def covers(plan_dir):
    """False for a plan that started before SINCE: the runs that were open then keep their old rule.
    shortcut: a fixed date, remove it (and the argument `watched` of `stamp`) when those runs ended."""
    try:
        rows = sj.load_rows((Path(plan_dir) / "run.ndjson").read_bytes())[0]
    except OSError:
        return True
    return next((sj.get_str(r, "ts", "") for r in rows if r.get("event") == "dispatch_started"), SINCE) >= SINCE


def online():
    try:
        url = urlsplit(os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com")
        with socket.create_connection((url.hostname, url.port or (80 if url.scheme == "http" else 443)), timeout=5):
            return True
    except (OSError, ValueError):
        return False


class Record:
    """The transcript of one agent, read row by row."""

    def __init__(self, path, now):
        self.path, self.offset, self.last = path, 0, now
        self.running, self.closed, self.mine = set(), True, False
        self.answered = False                   # before its first answer it can wait in the queue of its run

    def read(self, now, words):
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            new = f.read()
        new = new[:new.rfind(b"\n") + 1]        # the last row can be half written
        self.offset += len(new)
        self.mine = self.mine or words in new
        for row in new.split(b"\n"):
            if self.step(sj.load_dict(row) or {}):
                self.last = now

    def step(self, row):
        """Take in one row. True when it shows that the agent works."""
        kind = row.get("type")
        if kind == "attachment":
            event = sj.get_dict(row, "attachment", {})
            self.closed |= event.get("hookEvent") == "SubagentStop" or event.get("type") == "hook_stopped_continuation"
            if event.get("type") == "poll_events":
                self.running -= set(LATER_END.findall(str(event.get("envelopes"))))
            return True
        if row.get("isApiErrorMessage"):        # the agent gave up: its result is this error
            self.closed = True
        if kind not in ("assistant", "user") or row.get("isApiErrorMessage"):
            return False
        content = sj.get_dict(row, "message", {}).get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        calls = {b.get("id"): b.get("name") for b in blocks if b.get("type") == "tool_use"}
        results = [b for b in blocks if b.get("type") == "tool_result"]
        self.running = (self.running | set(calls)) - {b.get("tool_use_id") for b in results}
        self.running |= {m[1] for b in results if (m := LATER.match(str(b.get("content"))))}
        if kind == "assistant":
            self.answered = True
            self.closed = bool(CLOSERS & set(calls.values())) or all(b.get("type") == "text" for b in blocks)
        elif self.answered and (not results or any(b.get("is_error") for b in results)):
            self.closed = False                 # a new message, or a refused result: the agent goes on
        return True

    def waits(self):
        """True when the next step must come from the model."""
        return not self.closed and not self.running


class Watch:
    def __init__(self, words, session, projects=None, clock=time.monotonic, reachable=online):
        self.words, self.session, self.clock, self.reachable = words.encode(), session, clock, reachable
        self.projects = Path(projects or Path.home() / ".claude" / "projects")
        self.started, self.records, self.up = time.time(), {}, clock()

    def silent(self):
        """True when this agent is silent and no other agent of its Workflow run works: a stop ends the whole run."""
        if not self.session:
            return False
        now = self.clock()
        for path in self.projects.glob(f"*/{self.session}/subagents/**/agent-*.jsonl"):
            if path not in self.records and path.stat().st_mtime >= self.started - ASK_AFTER_S:
                self.records[path] = Record(path, now)
        for record in self.records.values():
            record.read(now, self.words)
        mine = [r for r in self.records.values() if r.mine]
        runs = {r.path.parent for r in mine if "workflows" in r.path.parts}
        run = [r for r in self.records.values() if not r.closed and (r.mine or r.path.parent in runs)]
        if not any(r.waits() for r in mine) or any(r.running for r in run):
            return False
        last = max(r.last for r in run)
        if now - last >= ASK_AFTER_S and not self.reachable():
            self.up = now
        return now - max(last, self.up) >= SILENT_MIN * 60
