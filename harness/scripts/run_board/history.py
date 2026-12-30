"""How long each run usually takes, and the runs that ended. One JSON file, one writer."""
import json
import os
import sys
import threading
import time
from pathlib import Path
from statistics import median

sys.path.append(str(Path(__file__).resolve().parents[2] / "skills" / "plan-execute" / "scripts"))
import safe_json as sj  # noqa: E402

KEEP_DURATIONS = 10
KEEP_KEYS = 600
FINISHED_S = 3 * 3600
SHORT_S = 20            # an ended local run shorter than this is noise in the list
FIRST_PERCENT = 5       # below this a percentage says too little about the end


def usual_of(seconds):
    """{"typical", "low", "high", "count"} of past durations, or None with no past run."""
    if not seconds:
        return None
    ordered = sorted(seconds)
    quarter = len(ordered) // 4
    return {"typical": median(ordered), "low": ordered[quarter], "high": ordered[-1 - quarter], "count": len(ordered)}


class History:
    def __init__(self, path, past=None):
        self.path, self.lock = Path(path) if path else None, threading.Lock()
        data = sj.load_dict(self._read()) or {}
        self.local = sj.get_dict(data, "local", {})
        self.github = sj.get_dict(data, "github", {})
        self.finished = [r for r in sj.get_list(data, "finished", []) if isinstance(r, dict)]
        self.past = past or {}          # argv hash -> seconds, from govrun's wait record

    def _read(self):
        try:
            return self.path.read_text(encoding="utf-8") if self.path else ""
        except OSError:
            return ""

    def save(self):
        if not self.path:
            return
        with self.lock:
            self.local = dict(list(self.local.items())[-KEEP_KEYS:])
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".%d.tmp" % os.getpid())          # both loops save, so the file write is inside the lock too
            text = json.dumps({"local": self.local, "github": self.github, "finished": self.finished})
            tmp.touch(mode=0o600)
            tmp.write_text(text, encoding="utf-8")  # single-writer: the one server on this port; its threads share self.lock
            os.replace(tmp, self.path)              # single-writer: the same

    def learned(self, key, shape):
        with self.lock:
            self.github[key] = shape
        self.save()

    def usual(self, run):
        own = self.local.get(run["key"])
        return usual_of([*self.past.get(run["key"], []), *(own if isinstance(own, list) else [])][-KEEP_DURATIONS:])

    def estimate(self, run, now):
        """Put `usual`, `progress`, `eta` and `eta_from` on a local run."""
        usual, percent, started = self.usual(run), run["output"].get("percent"), run["started_at"]
        run.update(usual=usual, progress=percent, eta=None, eta_from=None)
        if started is None:
            return
        if percent and percent >= FIRST_PERCENT:
            run.update(eta=now + (now - started) * (100 - percent) / percent, eta_from="output")
        elif usual:
            run.update(eta=started + usual["typical"], eta_from="usual")

    def add(self, run, seconds):
        """A local run ended: learn its duration and list it. A failed run can stop early, so
        only a run that did not fail teaches a duration."""
        with self.lock:
            if run["state"] != "failed":
                past = self.local.pop(run["key"], [])
                self.local[run["key"]] = [*past, round(seconds)][-KEEP_DURATIONS:]
            if seconds >= SHORT_S:
                self.finished.append({k: v for k, v in run.items() if not k.startswith("_") and k not in ("command", "key")})
        self.save()

    def recent(self, now=None):
        since = (now or time.time()) - FINISHED_S
        with self.lock:
            self.finished = [r for r in self.finished if r.get("finished_at", 0) >= since][-200:]
            return list(self.finished)
