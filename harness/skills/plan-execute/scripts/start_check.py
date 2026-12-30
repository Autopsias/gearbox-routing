"""PRE-01 -- the check before the start of a plan (`run.py start-check`).

It names the files AWS would not get, the full-suite gates that stay on this Mac and every planned owner
question, also the ones that the merge will ask (start_merge.py). It also keeps an early answer. The check reports only: its own error never
stops a plan. An early answer is different: it is used only while its digest is still equal.

`.early.md` is a reserved file name: only `start-check --answer` writes such a file, always with its record
(`.early.json`). So a file with that name is never taken as the owner's own words, in any folder and with or
without a record. The owner's own words go in a file with any other name.

It does not fetch: it compares with the test remote's default branch as this Mac last fetched it.
"""
import hashlib
import json
import os
import re
import signal
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import article_block as ab
import checkpoint_answer as ca
import manifest_io as mio
import plan_scope as ps
import safe_json as sj
import shipping as shp
import start_merge as sm
import touch_guard

LIMIT_S = 5
OTHER_NAME = ("Never copy an outdated early answer. If this is no saved early answer but the owner's own words for the "
              "question as it is now, copy them into a file with another name and use that file. Nothing was written.")
TEST_SPECS = (":(glob)**/test_*.py", ":(glob)**/*_test.py", ":(glob)**/tests/**", ":(glob)**/*.test.*")


def _cirun():
    """cirun's own modules (scripts/, in the repository and in the deployed tree)."""
    sys.path.append(str(Path(__file__).resolve().parents[3] / "scripts"))
    try:  # optional: the public export holds this file but not cirun
        import cirun_lib  # noqa: PLC0415
        import cirun_only  # noqa: PLC0415
    except ImportError as e:
        raise ImportError(f"cirun is not installed ({e.name}): the path check was skipped") from e
    return cirun_lib, cirun_only


def _names(top, rev):
    L, _ = _cirun()
    return set(L.git(top, "ls-tree", "-r", "-z", "--full-tree", "--name-only", rev).split("\0")) - {""}


def _cut(top, sha, only, workflow):
    """The files of `sha` that a run would send: cirun's own cut, the one matcher."""
    _, only_mod = _cirun()
    st = SimpleNamespace(top=str(top), sha=sha, workflow=workflow, key="start-check", attempt="0")
    return _names(top, only_mod._cut(st, only))  # noqa: SLF001


def _sent(top, paths, only, workflow):
    """The paths a run would keep. Committed ones are cut from HEAD (fast on a big repository); a file that
    is not committed yet is cut as an empty file of that name in a throwaway repository."""
    L, _ = _cirun()
    sent = _cut(top, L.git(top, "rev-parse", "HEAD"), only, workflow)
    new = sorted(set(paths) - _names(top, "HEAD"))
    if new:
        with tempfile.TemporaryDirectory(prefix="start-check-") as d:
            L.git(d, "init", "-q")
            blob = L.git(d, "hash-object", "-w", os.devnull)
            L.subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=d, env=L.clean_env(), text=True,
                             input="".join(f"100644 {blob}\t{p}\0" for p in new), check=True, capture_output=True)
            who = {f"GIT_{w}_{k}": "x" for w in ("AUTHOR", "COMMITTER") for k in ("NAME", "EMAIL")}
            sha = L.git(d, "commit-tree", L.git(d, "write-tree"), "-m", "x", env=L.clean_env(who))
            sent |= _cut(d, sha, only, workflow)
    return sent


def check_paths(plan_dir, manifest):
    """Item 1 a-c. Empty when there is no target file or no `only` list on either side."""
    L, only_mod = _cirun()
    top = ps.project_root(plan_dir)
    target = top / L.TARGET_FILE
    text = target.read_text() if target.is_file() else None
    mine = only_mod.rules(text)[0] if text else None
    workflow = (sj.load_dict(text.encode()) or {}).get("workflow", "cirun.yml") if text else "cirun.yml"
    remote = L.remote(top)
    head = L.run(["git", "symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD"], cwd=top).stdout.strip()
    ref = next((c for c in ([head] if head else [f"{remote}/main", f"{remote}/master"])
                if L.run(["git", "rev-parse", "--verify", "-q", f"{c}^{{commit}}"], cwd=top).returncode == 0), None)
    theirs = only_mod._at(top, ref)[0] if ref else None  # noqa: SLF001 -- cirun's own reader
    out = {}
    if mine and mine != theirs:
        out["settings_not_sent"] = (f"{L.TARGET_FILE} here has an `only` list and {ref or remote} has "
                                    f"{'another one' if theirs else 'none'}: send the settings there first")
    only = theirs or mine
    if not only:
        return out

    tracked = [p for p in L.git(top, "ls-files", "-z").split("\0") if p]
    touched = {}
    for item in manifest.get("items") or []:
        for p in touch_guard.declared_paths(item.get("touches"))[0]:
            found = [f for f in L.git(top, "ls-files", "-z", "--", p).split("\0") if f]
            touched[p] = found or [p]
    every = set(tracked).union(*touched.values())
    folders = {p[:i] for p in every for i, c in enumerate(p) if c == "/"}
    every -= folders  # a new folder next to its own file
    sent = _sent(top, every, only, workflow)
    lost = {p: [f for f in files if f in every and f not in sent] for p, files in touched.items()}
    lost = {p: files for p, files in lost.items() if files}
    if lost:
        positive = _sent(top, every, [o for o in only if o[0] != "!"], workflow)
        out["not_sent"] = [{"path": p, **({"excluded_by": "a `!` entry of `only`"} if set(files) <= positive
                                          else {"add_to_only": p})} for p, files in sorted(lost.items())]
    tops = {p.split("/")[0] for p in tracked} - {p.split("/")[0] for p in sent}
    if tops:
        alt = "|".join(re.escape(t) for t in sorted(tops))
        cp = L.run(["git", "grep", "-h", "-o", "-I", "-E", f"[\"'/]({alt})[\"'/]", "--", *TEST_SPECS], cwd=top)
        named = sorted({m[1:-1] for m in cp.stdout.splitlines()} & tops)
        if named:
            out["hint_tests_name_unsent"] = [{"entry": n, "add_to_only": n} for n in named]
    return out


def check_gates(plan_dir, _manifest):
    """Item 2: full-suite gates that have no `remote`, and a plan with no full-suite run at all."""
    registry = shp.eval_gates(plan_dir)
    full = ps.plan_full_suite_gates(plan_dir)
    out = {"full_suite_on_this_mac": [g for g in full if not (registry.get(g) or {}).get("remote")]}
    if not full:
        out["no_full_suite_run"] = "no gate and no merge check of this plan runs the whole test suite"
    return out


def questions(plan_dir, manifest):
    """Item 3: every TODO session with a planned owner question."""
    statuses = ab.read_all_statuses((Path(plan_dir) / "PLAN.html").read_text())
    by_id = mio.session_by_id(manifest)

    def before(sid, seen):
        for dep in (by_id.get(sid, {}).get("dispatch") or {}).get("depends_on") or []:
            if dep not in seen:
                seen.add(dep)
                before(dep, seen)
        return sorted(seen)

    out = []
    for s in manifest["sessions"]:
        d = s.get("dispatch") or {}
        if d.get("requires_human_checkpoint") and statuses.get(s["id"]) == "TODO":
            brief = d.get("checkpoint") or {}
            out.append({"session": s["id"], "title": s.get("title"), "reason": brief.get("reason"),
                        "decision": brief.get("decision"), "options": brief.get("options"),
                        "sessions_before": before(s["id"], set())})
    return out


class _TooSlow(BaseException):
    """BaseException, so no `except Exception` on the way swallows the time limit."""


def _alarm(*_):
    raise _TooSlow


def check(plan_dir):
    out, errors = {}, []
    old = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, LIMIT_S)
    try:
        manifest = mio.load_manifest(plan_dir)
        # The cheap parts first: a slow repository must not cost the owner the questions.
        for name, part in (("questions", questions), ("merge_yes", sm.check), ("gates", check_gates), ("paths", check_paths)):
            try:
                out[name] = part(plan_dir, manifest)
            except Exception as e:  # noqa: BLE001 -- fail open: the check never stops a plan, the error is shown
                errors.append(f"{name}: {e.__class__.__name__}: {e}")
    except _TooSlow:
        errors.append(f"not finished in {LIMIT_S} seconds")
    except Exception as e:  # noqa: BLE001 -- fail open, as above
        errors.append(f"{e.__class__.__name__}: {e}")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    if errors:
        out["check_errors"] = errors
    return out


def _paths(plan_dir, sid):
    d = Path(plan_dir) / "_decisions"
    return d / f"{sid}.early.md", d / f"{sid}.early.json"


def _reserved(path):
    """True for the reserved name `*.early.md`, on the path as given or on the file that a link leads to."""
    return any(p.name.lower().endswith(".early.md") for p in (Path(path), Path(path).resolve()))


def _digest(plan_dir, sid, answer):
    """The session's manifest entry, its prompt and context files, and the answer."""
    sess = mio.session_by_id(mio.load_manifest(plan_dir))[sid]
    parts = [json.dumps(sess, sort_keys=True).encode()]
    for kind in ("prompt", "context"):  # an unnamed file is the default one, as dispatch.py reads it
        f = Path(plan_dir) / sess.get(f"{kind}_file", f"sessions/{sid}.{kind}.md")
        parts.append(f.read_bytes() if f.is_file() else b"")
    h = hashlib.sha256()
    for p in (*parts, answer):
        h.update(len(p).to_bytes(8, "big") + p)
    return h.hexdigest()


def save_answer(plan_dir, sid, answer_file):
    """Item 4. Raises SystemExit (nothing written) to refuse."""
    if _reserved(answer_file):  # else a new digest would make another session's or an old answer valid here
        raise SystemExit(f"refusing to record the answer: {answer_file} has the reserved name of a saved early "
                         f"answer (.early.md). {OTHER_NAME}")
    manifest = mio.load_manifest(plan_dir)
    if sid.startswith(sm.PREFIX):
        return sm.save(plan_dir, manifest, sid, answer_file)
    sess = mio.session_by_id(manifest).get(sid) or {}
    if not (sess.get("dispatch") or {}).get("requires_human_checkpoint"):
        raise SystemExit(f"refusing to record the answer: {sid} has no planned owner question. Nothing was written.")
    raw = ca._read_answer(answer_file).encode("utf-8")  # noqa: SLF001 -- strict UTF-8, so the same bytes
    md, meta = _paths(plan_dir, sid)
    digest = _digest(plan_dir, sid, raw)
    md.parent.mkdir(exist_ok=True)
    md.write_bytes(raw)  # single-writer: one owner answer; a half-written pair fails the digest
    meta.write_text(json.dumps({"at": ca.rsi._now(), "digest": digest}) + "\n")  # single-writer: as above
    return str(md)


def _saved(plan_dir, sid, answer):
    """The saved record when `answer` still has its digest and nothing was recorded for the session since,
    else None (a missing or broken file too)."""
    try:
        rec = sj.load_dict(_paths(plan_dir, sid)[1].read_bytes()) or {}
        # Any later owner record (this answer, other words, "no answer", a halt answer) replaces it.
        later = any(r.get("session") == sid and str(r.get("at")) >= rec["at"]
                    for r in ca.fd._ndjson_objects(Path(plan_dir) / ca.fd.ANSWERS_FILE))  # noqa: SLF001
        return rec if not later and rec.get("digest") == _digest(plan_dir, sid, answer) else None
    except Exception:  # noqa: BLE001 -- fail closed: no proof, so the owner is asked
        return None


def parked(plan_dir, sid):
    """Item 5, at the park: `{"early_answer": path}` when the orchestrator may resume with it, else {}."""
    md = _paths(plan_dir, sid)[0]
    try:
        if not _saved(plan_dir, sid, md.read_bytes()):
            return {}
    except Exception:  # noqa: BLE001 -- a park never fails on this; the owner is asked
        return {}
    return {"early_answer": str(md.resolve())}


def require_unchanged(plan_dir, sid, answer_file, answer):
    """Item 5, at the resume. Every file with the reserved name `.early.md` must be this session's own saved
    file, and `_saved` must hold for it; a file with no record is refused too, by design (see the module
    docstring). A file with another name holds the owner's own words and is not checked."""
    md = _paths(plan_dir, sid)[0]
    own = md.is_file() and Path(answer_file).samefile(md)  # the same file, whatever path leads to it
    if (own or _reserved(answer_file)) and not (own and _saved(plan_dir, sid, answer)):
        raise SystemExit(f"refusing to resume {sid}: .early.md is the reserved name of a saved early answer, and "
                         "this file is not a valid one for this session. It has no record, or it belongs to "
                         "another session or plan, or the session or the answer changed since it was saved, or "
                         f"a newer answer was recorded. Ask the question again. {OTHER_NAME}")


def cli(plan_dir, args):
    if bool(args.answer) != bool(args.answer_file):
        raise SystemExit("start-check: --answer sNN and --answer-file F go together")
    if args.answer:
        out = {"early_answer_saved": save_answer(plan_dir, args.answer, args.answer_file)}
    else:
        out = check(plan_dir)
    print(json.dumps(out, indent=2, ensure_ascii=False))
