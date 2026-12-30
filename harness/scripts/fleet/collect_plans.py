"""Plans collector for the fleet snapshot (plan first-mate-fleet-dashboard, col-01).

For every repo in fleet.config.json it runs ONE run.py (config `run_py`):
`plans-status --json` with cwd=repo, then `status <plan_dir>` for each plan that
is not finished. From that LIVE state it builds plans[], decisions[] and the
plan alerts. Nothing here writes to any plan.

Rules that are easy to break, each learned from run.py itself:

* A halted plan prints HALT_NOTICE.txt (free text, may hold braces) BEFORE the
  JSON, so the JSON is decoded at the first offset that parses to the very end.
* post_session vs pre_dispatch is run.py's own `_awaits_review_kind`; an open
  on-box verifier park is verifier_park.py's `pending_park`; a gate still owed is
  `pending_gate`. All three are imported from run_py's directory, never
  re-derived. A missing one aborts the whole collector.
* A required key that is absent fails the repo LOUDLY ('collect_plans:<repo>')
  and that repo emits no decisions: zero decisions from a renamed key must never
  read as "nothing needs you". Required keys are read with [], never .get().
"""

import contextlib
import hashlib
import importlib
import importlib.util
import json
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import merged_plans  # noqa: E402
import plan_git  # noqa: E402

STALE_DAYS = 14
RUN_TIMEOUT_S = 300  # 120 s timed out in 12 of 63 hourly runs at load 20-30
NOT_FINISHED = ("active", "stale-lock")
# An operator-written marker file ends a plan for the fleet: run.py keeps calling a
# superseded plan "active" (its notes forbid clearing the halt), so its dead gates
# asked for answers for months. Delete the file to bring the plan back.
CLOSED_MARKERS = ("SUPERSEDED.md", "CLOSEOUT.md")
ON_BOX_PARK = "gate-on-box-verification"  # land_gate.ON_BOX_PARK
BLOCKED_TEXT = ("investigate blocked work (a BLOCKED session, an orphaned DOING session "
                "or unmet dependencies)")
COST_REPORT = "'<elapsed, passes so far, what changed, the cut you propose>'"


class RepoFailure(Exception):
    """This repo's plans cannot be trusted this run."""


# Everything a repo read can raise when run.py's output is not what we expect.
REPO_ERRORS = (RepoFailure, KeyError, TypeError, AttributeError, ValueError, OSError)


def decode_tail_json(text):
    """The JSON object that ends the output, skipping any banner printed before it."""
    text = text.rstrip()
    decoder = json.JSONDecoder()
    i = text.find("{")
    while i != -1:
        try:
            obj, end = decoder.raw_decode(text, i)
            if end == len(text) and isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        i = text.find("{", i + 1)
    raise RepoFailure("run.py output does not end in a JSON object")


def run_json(run_py, args, cwd):
    try:
        r = subprocess.run(["python3", run_py, *args], cwd=cwd, capture_output=True,
                           text=True, timeout=RUN_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:
        raise RepoFailure(f"run.py {args[0]} timed out after {RUN_TIMEOUT_S}s") from e
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip()[-300:]
        raise RepoFailure(f"run.py {args[0]} exited {r.returncode}: {tail}")
    return decode_tail_json(r.stdout)


@contextlib.contextmanager
def run_py_helpers(run_py):
    """Import run.py's discriminators from its own directory, and undo the import after.

    run.py's siblings import each other by bare name (and some import lazily at
    call time), so its directory stays on sys.path while we use them. On exit the
    modules loaded from that directory are dropped, so a second run_py (a test
    stub, another checkout) never gets a stale copy.

    Only the modules THIS import added are dropped. A module that was already
    loaded belongs to whoever loaded it: deleting it makes the next import build
    a second copy, and that copy's classes are not the holder's. Measured
    2026-09-21 in the full test run: plan-execute's tests held `run_state_io`,
    this cleanup deleted it, and `pytest.raises(rsi.LockError)` no longer caught
    the LockError that ship_locks raised from the new copy."""
    scripts = Path(run_py).resolve().parent
    already_loaded = set(sys.modules)
    sys.path.insert(0, str(scripts))
    try:
        spec = importlib.util.spec_from_file_location("fleet_run_py", run_py)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {run_py}")
        run = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(run)
        vpk = importlib.import_module("verifier_park")
        missing = [f"{mod}.{name}" for mod, obj, name in (
            ("run.py", run, "_awaits_review_kind"),
            ("verifier_park.py", vpk, "pending_park"),
            ("verifier_park.py", vpk, "pending_gate")) if not hasattr(obj, name)]
        if missing:
            raise ImportError(f"{scripts} lacks {', '.join(missing)}; refusing to re-derive them")
        yield run._awaits_review_kind, vpk.pending_park, vpk.pending_gate
    finally:
        sys.path.remove(str(scripts))
        for name, mod in list(sys.modules.items()):
            if name in already_loaded:
                continue
            origin = getattr(mod, "__file__", None) or ""
            if name == "fleet_run_py" or origin.startswith(str(scripts) + "/"):
                del sys.modules[name]


def _when(ts):
    """An ISO 8601 stamp as an aware datetime (no offset reads as UTC); None if unreadable."""
    if not ts:
        return None
    try:
        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def age_days(ts, now):
    t = _when(ts)
    return None if t is None else round((now - t).total_seconds() / 86400, 1)


def file_age_days(path, now):
    try:
        return round((now.timestamp() - Path(path).stat().st_mtime) / 86400, 1)
    except FileNotFoundError:
        return None


def alert(source, severity, text, fix_command, repo, plan=None):
    rec = {"source": source, "severity": severity, "text": text, "fix_command": fix_command,
           "repo": repo}
    if plan:
        rec["plan"] = plan
    return rec


def option(label, mutates, command, copy_command=None):
    # A mutates:false option never carries a runnable command; copy-only text goes in copy_command.
    return {"label": label, "mutates": mutates, "command": command, "copy_command": copy_command}


def _sha(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:32]


def content_rev(d):
    """Digest of what a decision card says. age_days and dependents move without
    the decision itself moving, so they are left out."""
    return _sha({k: v for k, v in d.items() if k not in ("age_days", "dependents")})


def _load_dict(path):
    try:
        v = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def park(plan_dir, sid):
    """(digest, stamp) of WHICH park a session is in, from ONE read of its closeout
    (persist stamp + content digest) and its on-box park record. A re-park changes
    the digest even when the card text is word-for-word the same. The stamp is the
    newer of the two records' times: None when a record has no readable time, or
    neither record exists."""
    if not plan_dir or not sid:
        return _sha(None), None
    co = _load_dict(Path(plan_dir) / "_closeouts" / f"{sid}.json")
    # verify_paths.verify_state_path
    box = _load_dict(Path(plan_dir) / "_verify_state" / f"{sid}.json").get("on_box_review")
    times = ([co.get("_persisted_at")] if co else []) + (
        [] if box is None else [box.get("parked_at") if isinstance(box, dict) else None])
    whens = [_when(t) for t in times]
    stamp = max(whens) if whens and None not in whens else None
    return _sha([co.get("_persisted_at"), co.get("_closeout_digest"), box]), stamp


def snapshot_saw(stamp, generated_at):
    """Only a park stamped BEFORE the snapshot's generated_at can be the park it read.
    generated_at is whole seconds, so a park in its last second counts as newer:
    that errs toward refusing."""
    g = _when(generated_at)
    return stamp is not None and g is not None and stamp < g


def revision(d, generated_at):
    """'<content>.<park>' — stamped on the page at render time. It names the content
    and the park of a decision, so a click can be checked against both. The park
    half must name the park the SNAPSHOT saw, never a newer one read while
    rendering, so it is empty when the live park is not older than the snapshot."""
    digest, stamp = park(d.get("plan_dir"), d.get("session"))
    return f"{content_rev(d)}.{digest if snapshot_saw(stamp, generated_at) else ''}"


class PlanReader:
    """Decisions and alerts for one not-finished plan."""

    def __init__(self, repo, run_py, row, status, manifest, helpers, now):
        self.repo, self.row, self.now = repo, row, now
        self.status, self.manifest = status, manifest
        self.awaits_review_kind, self.pending_park, self.pending_gate = helpers
        self.dir = row["plan_dir"]
        self.plan = Path(self.dir).name
        self.run = f"python3 {shlex.quote(run_py)}"
        self.qdir = shlex.quote(self.dir)
        self.by_status = status["sessions_by_status"]
        if not isinstance(self.by_status, dict):
            raise RepoFailure(f"{self.plan}: sessions_by_status is not an object")
        self.sessions = {s["id"]: s for s in manifest["sessions"]}

    def cmd(self, *parts):
        return " ".join([self.run, parts[0], self.qdir, *parts[1:]])

    def dependents(self, sid):
        todo = set(self.by_status.get("TODO", []))
        return [s["id"] for s in self.manifest["sessions"] if s["id"] in todo
                and sid in ((s.get("dispatch") or {}).get("depends_on") or [])]

    def upcoming_gates(self):
        return [sid for sid in self.by_status.get("TODO", [])
                if ((self.sessions.get(sid) or {}).get("dispatch") or {}).get(
                    "requires_human_checkpoint")]

    def decision(self, kind, session, brief, brief_source, age, resolve, options, *,
                 writable=True, flags=()):
        return {"repo": self.repo, "plan": self.plan, "plan_dir": self.dir, "session": session,
                "kind": kind,
                "brief": {**brief, "options": [o["label"] for o in options]},
                "brief_source": brief_source, "age_days": age, "resolve_command": resolve,
                "writable": writable,
                "dependents": self.dependents(session) if session else [],
                "closeout_flags": list(flags), "options": options}

    def closeout(self, sid):
        path = Path(self.dir) / "_closeouts" / f"{sid}.json"
        return json.loads(path.read_text()) if path.is_file() else {}

    def manifest_checkpoint(self, sid):
        return ((self.sessions.get(sid) or {}).get("dispatch") or {}).get("checkpoint") or {}

    def run_state_age(self):
        return file_age_days(Path(self.dir) / "run_state.json", self.now)

    def age_or_run_state(self, ts):
        age = age_days(ts, self.now)
        return self.run_state_age() if age is None else age

    # -- the five kinds ---------------------------------------------------------
    def awaiting_review(self, sid):
        """One AWAITS_REVIEW session -> (decision | None, alert | None)."""
        park = self.pending_park(self.dir, sid)
        if park:
            sess = f"--session {shlex.quote(sid)}"
            return self.decision(
                "verifier_park", sid,
                {"reason": park.get("reason"),
                 "decision": f"Did you review {sid}'s change on this machine, and is it sound?"},
                "verify_state.on_box_review.reason", age_days(park.get("parked_at"), self.now),
                self.cmd("ack-checkpoint", sess, "--decision verified-on-box",
                         "--note '<what you checked>'"),
                [option("verified-on-box", True, self.cmd(
                    "ack-checkpoint", sess, "--decision verified-on-box",
                    "--note '<what you checked>'")),
                 option("blocked", True, self.cmd(
                     "ack-checkpoint", sess, "--decision blocked", "--note '<why>'"))]), None
        if self.awaits_review_kind(self.dir, sid) == "pre_dispatch":
            cp = self.manifest_checkpoint(sid)
            resume = f"/plan-execute {self.qdir} --resume"
            labels = [o for o in (cp.get("options") or []) if isinstance(o, str)] or ["Resume"]
            return self.decision(
                "pre_dispatch", sid,
                {"reason": cp.get("reason"), "decision": cp.get("decision")},
                "manifest.dispatch.checkpoint" if cp else "none", self.run_state_age(), resume,
                [option(label, True, resume) for label in labels], writable=False), None
        owed = self.pending_gate(self.dir, sid)
        if owed:
            return None, alert(
                "plans", "act",
                f"{self.plan} {sid}: verify gate `{owed}` has not passed, so there is nothing "
                "to approve yet; continue the verify pass",
                self.cmd("verify-begin", f"--session {shlex.quote(sid)}", "--resume"),
                self.repo, self.plan)
        co = self.closeout(sid)
        reason, source = co.get("human_checkpoint_reason"), "closeout.human_checkpoint_reason"
        if not reason:
            reason = self.manifest_checkpoint(sid).get("reason")
            source = "manifest.dispatch.checkpoint" if reason else "none"
        sess = f"--session {shlex.quote(sid)}"
        flags = [f"deviation: {d}" for d in co.get("deviations") or []]
        flags += [f"blocked item: {i}" for i in co.get("items_blocked") or []]
        return self.decision(
            "post_session", sid,
            {"reason": reason, "decision": f"Approve the finished result of {sid}?"},
            source, self.age_or_run_state(co.get("_persisted_at")),
            self.cmd("ack-checkpoint", sess, "--note '<option>: <note>'"),
            [option("Approve", True, self.cmd("ack-checkpoint", sess, "--note 'Approve: <note>'")),
             option("Not approved", False, None,
                    copy_command=self.cmd("redispatch", sess, "--reason '<why>'"))],
            flags=flags), None

    def halt(self, halt, run_state):
        sid = halt.get("by_session")
        clears = (run_state.get("halt_clears") or {}).get(sid or "", 0)
        clear = self.cmd("clear-halt", *(["--cost-report", COST_REPORT] if clears else []))
        return self.decision(
            "halt", sid,
            {"reason": halt.get("reason"),
             "decision": "Is the cause of this halt fixed, so the plan may continue?"},
            "run_state.halt.reason", self.age_or_run_state(halt.get("at")),
            clear, [option("Cause fixed — clear halt", True, clear),
                    option("Not yet", False, None)])

    def land(self, land_row):
        """plans-status land row -> (decision | None, alert | None)."""
        state, brief = land_row["state"], (self.status["land"] or {}).get("brief")
        if land_row["awaiting_ack"]:
            ack = self.cmd("land-ack", "--note '<why>'")
            return self.decision(
                "land_ack", None,
                {"reason": brief, "decision": f"Approve landing {self.plan} on the default branch?"},
                "land.brief" if brief else "none", age_days(land_row["parked_at"], self.now),
                ack, [option("Approve land", True, ack), option("Hold", False, None)]), None
        if state == "parked":
            if land_row["park_kind"] == ON_BOX_PARK:
                fix = "\n".join([*self.review_lines(brief, land_row),
                                 "# then record exactly ONE of:",
                                 self.cmd("land-verify", "--decision verified-on-box",
                                          "--note '<what you checked>'"),
                                 self.cmd("land-verify", "--decision blocked", "--note '<why>'"),
                                 "# then continue the land (land-verify leaves the park in place):",
                                 self.cmd("land")])
            else:
                fix = self.cmd("status")
            text = brief or f"land parked ({land_row['park_kind']}): follow the land brief"
            return None, alert("plans", "act", text, fix, self.repo, self.plan)
        if state == "acked":
            return None, alert("plans", "act", f"{self.plan}: land approved, not landed",
                               self.cmd("land"), self.repo, self.plan)
        return None, None

    @staticmethod
    def review_lines(brief, land_row):
        """The `cd` and `git diff` lines the on-box land brief names."""
        found = re.findall(r"^\s*((?:cd|git diff) .+?)\s*$", brief or "", flags=re.M)
        cd = [ln for ln in found if ln.startswith("cd ")][:1]
        diff = [ln for ln in found if ln.startswith("git diff ")][:1]
        if not cd and land_row["land_worktree"]:
            cd = [f"cd {shlex.quote(land_row['land_worktree'])}"]
        return ["# 1. review the merged tree:", *cd,
                *(diff or ["# git diff: see the land brief (`run.py status`) for the range"])]


def closed_reason(marker):
    """The first plain lines of a SUPERSEDED.md / CLOSEOUT.md, for the page. None = no marker."""
    if marker is None:
        return None
    try:
        lines = [ln.strip() for ln in marker.read_text(encoding="utf-8").splitlines()]
    except OSError:
        return "%s could not be read" % marker.name
    text = " ".join(ln for ln in lines if ln and not ln.startswith("#"))
    return (text[:277] + "…" if len(text) > 280 else text) or "%s is empty" % marker.name


def plan_row(repo, row, now):
    plan_dir = row["plan_dir"]
    lifecycle = row["lifecycle"]
    marker = next((Path(plan_dir) / m for m in CLOSED_MARKERS if (Path(plan_dir) / m).is_file()), None)
    if lifecycle in NOT_FINISHED and marker:
        lifecycle = "done"
    age = file_age_days(Path(plan_dir) / "run_state.json", now)
    return {"repo": repo, "plan": Path(plan_dir).name, "plan_dir": plan_dir,
            "plan_url": (Path(plan_dir) / "PLAN.html").as_uri(), "title": None,
            "lifecycle": lifecycle, "needs_attention": row["needs_attention"],
            "has_begun": row.get("has_begun"), "land": row["land"], "halted": None,
            "sessions_by_status": None, "blocked_sessions": [], "next_action": None,
            "upcoming_gates": [], "run_state_age_days": age, "closed_reason": closed_reason(marker),
            "stale": lifecycle in NOT_FINISHED and age is not None and age > STALE_DAYS}


def collect_repo(repo, path, run_py, helpers, now):
    """-> (plans, decisions, alerts) for one repo; raises a REPO_ERRORS member."""
    if not (path / "_plans").is_dir():
        raise RepoFailure(f"{path} has no _plans directory")
    plans, decisions, alerts = [], [], []
    for row in run_json(run_py, ["plans-status", "--json"], path)["plans"]:
        p = plan_row(repo, row, now)
        plans.append(p)
        if p["lifecycle"] == "unknown":
            alerts.append(alert("plans", "warn", f"{p['plan']}: plan files could not be read",
                                f"python3 {shlex.quote(run_py)} status {shlex.quote(p['plan_dir'])}",
                                repo, p["plan"]))
        if p["lifecycle"] not in NOT_FINISHED:
            continue
        status = run_json(run_py, ["status", p["plan_dir"]], path)
        manifest = json.loads((Path(p["plan_dir"]) / "manifest.json").read_text())
        reader = PlanReader(repo, run_py, row, status, manifest, helpers, now)
        halt, nxt = status["halt"] or {}, status["next"]
        p.update(title=status.get("title"), plan_url=status.get("plan_url") or p["plan_url"],
                 halted=bool(halt.get("set")), sessions_by_status=reader.by_status,
                 blocked_sessions=list(reader.by_status.get("BLOCKED", [])),
                 next_action=nxt["action"], upcoming_gates=reader.upcoming_gates())
        found = [reader.awaiting_review(sid) for sid in reader.by_status.get("AWAITS_REVIEW", [])]
        if p["halted"]:
            rs_path = Path(p["plan_dir"]) / "run_state.json"
            run_state = json.loads(rs_path.read_text()) if rs_path.is_file() else {}
            found.append((reader.halt(halt, run_state), None))
        if row["land"] is not None:
            found.append(reader.land(row["land"]))
            p.update(plan_git.landed_facts(p["plan_dir"]))   # "is my work safe?" for the page
        if p["blocked_sessions"] or p["next_action"] == "blocked":
            found.append((None, alert("plans", "act", f"{p['plan']}: {BLOCKED_TEXT}",
                                      reader.cmd("status"), repo, p["plan"])))
        if p["lifecycle"] == "stale-lock":
            found.append((None, alert("plans", "warn",
                                      f"{p['plan']}: its lock is held by a dead process",
                                      reader.cmd("release"), repo, p["plan"])))
        decisions += [d for d, _ in found if d]
        alerts += [a for _, a in found if a]
    return plans, decisions, alerts


def collect(config):
    """-> {repos, plans, decisions, alerts, collector_failures} (a partial snapshot)."""
    run_py = str(Path(config["run_py"]).expanduser())
    now = datetime.now(timezone.utc)
    out = {"repos": [], "plans": [], "decisions": [], "alerts": [], "collector_failures": []}
    with run_py_helpers(run_py) as helpers:
        for repo in config["repos"]:
            name, path = repo["name"], Path(repo["path"]).expanduser()
            try:
                plans, decisions, alerts = collect_repo(name, path, run_py, helpers, now)
                error = None
            except REPO_ERRORS as e:
                plans, decisions, alerts = [], [], []
                error = f"{type(e).__name__}: {e}"
                out["collector_failures"].append(f"collect_plans:{name}")
                alerts.append(alert(
                    "collector", "act", f"collect_plans could not read {name}: {error}",
                    f"cd {shlex.quote(str(path))} && python3 {shlex.quote(run_py)} "
                    "plans-status --json", name))
            active = [p for p in plans if p["lifecycle"] in NOT_FINISHED]
            out["repos"].append({
                "name": name, "path": str(path), "kind": repo["kind"],
                "plan_count": len(plans), "active_count": len(active),
                "needs_attention_count": sum(p["needs_attention"] for p in plans),
                "stale_count": sum(p["stale"] for p in plans), "error": error})
            out["plans"] += plans
            out["decisions"] += decisions
            out["alerts"] += alerts
    merged_plans.apply(out)
    return out


if __name__ == "__main__":
    import argparse

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from snapshot import load_config

    ap = argparse.ArgumentParser(description="Print the plans section of the fleet snapshot.")
    ap.add_argument("--config", default=None, help="fleet.config.json (default: beside this file)")
    print(json.dumps(collect(load_config(ap.parse_args().config)), indent=2, ensure_ascii=False))
