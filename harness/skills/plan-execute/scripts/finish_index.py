"""Guarded keep-through-fast-forward for ``_plans_index.md`` (FIN-01).

Authority: ``../references/finish-contract.md`` step 3b and
``../references/plan-isolation-contract.md`` §4.3 R9.
"""

from collections import Counter
import contextlib
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import tempfile

from finish_paths import Linked, _exe, lstat_inside, read_inside
from land_state import now, rev
import safe_json as sj
from worktree import git

INDEX = "_plans_index.md"
QUARANTINE_DIR = "finish-quarantine"


def _blob(cwd, sha, path):
    p = subprocess.run(["git", "cat-file", "blob", f"{sha}:{path}"], cwd=str(cwd),
                       capture_output=True, timeout=120)
    return p.stdout if p.returncode == 0 else None


def _index_plans(work, target, slug):
    """Other plans whose index rows differ between the owner and the target."""
    found = set()
    old = (work or b"").decode("utf-8", "replace").splitlines()
    new = (target or b"").decode("utf-8", "replace").splitlines()
    for d in difflib.ndiff(old, new):
        if d[:2] in ("+ ", "- "):
            found.update(m for m in re.findall(r"\]\(_plans/([^/)]+)/", d) if m != slug)
    return sorted(found)


def _same_mode(owner, sha, path):
    if lstat_inside(owner, path) is None:   # raises Linked on any link on the path
        return True
    mode = git(["ls-tree", sha, "--", path], owner)[1].split(" ", 1)[0]
    return mode not in ("120000", "160000") and _exe(owner, path) == (mode == "100755")


def _lf_lines(data):
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").decode("utf-8", "replace").splitlines()


def _is_subsequence(needle, haystack):
    i, n = 0, len(needle)
    for item in haystack:
        if i < n and item == needle[i]:
            i += 1
    return i == n


def _has_eol_conversion(owner, old_head, target_sha, path=INDEX):
    """True if git checkout EOL conversion applies to ``path`` (fail closed)."""
    rc, out, _ = git(["config", "--type=bool", "--get", "core.autocrlf"], owner)
    if rc == 0 and out.strip().lower() == "true":
        return True
    rc, out, _ = git(["config", "--get", "core.eol"], owner)
    if rc == 0 and out.strip().lower() == "crlf":
        return True
    rc, out, _ = git(["ls-files", "--eol", "--", path], owner)
    if rc != 0 or ("i/lf" in out and "w/crlf" in out) or "eol=crlf" in out:
        return True
    if old_head != target_sha:
        rc, out, _ = git(["diff", "--name-only", f"{old_head}..{target_sha}", "--",
                          ".gitattributes", "*/.gitattributes"], owner)
        if rc != 0 or out.strip():
            return True
    return False


def can_keep(owner, xy, old_head, target_sha, slug, work, want, path=INDEX):
    """True when a dirty ``_plans_index.md`` may be kept through fast-forward."""
    if path != INDEX or xy == "??" or xy[0] not in " ?" or work is None or want is None:
        return False
    head_bytes = _blob(owner, old_head, path)
    if head_bytes is None:
        return False
    mark = f"](_plans/{slug}/"
    head_l, target_l, local_l = _lf_lines(head_bytes), _lf_lines(want), _lf_lines(work)
    if not _is_subsequence([ln for ln in head_l if mark not in ln],
                           [ln for ln in target_l if mark not in ln]):
        return False
    if [ln for ln in local_l if mark in ln] != [ln for ln in target_l if mark in ln]:
        return False
    if not _is_subsequence(target_l, local_l):
        return False
    hc, tc, lc = Counter(head_l), Counter(target_l), Counter(local_l)
    if any(lc[ln] != cnt for ln, cnt in tc.items() if cnt > hc[ln]):
        return False
    return (_same_mode(owner, old_head, path) and _same_mode(owner, target_sha, path)
            and not _has_eol_conversion(owner, old_head, target_sha, path))


def _quarantine_root(owner, slug):
    rc, out, err = git(["rev-parse", "--absolute-git-dir"], owner)
    if rc != 0 or not out.strip():
        raise RuntimeError(f"git rev-parse --absolute-git-dir failed: {err.strip()}")
    return Path(out.strip()) / QUARANTINE_DIR / slug


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _write_json_atomic(path, obj):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".sidecar-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def _create_quarantine(owner, slug, old_head, target_sha, path, saved_bytes, mode, exe):
    base = _quarantine_root(owner, slug)
    base.mkdir(parents=True, exist_ok=True)
    stem, n = _sha256(saved_bytes + old_head.encode() + target_sha.encode())[:12], 1
    while True:
        attempt = base / f"{stem}-{n}"
        try:
            os.mkdir(attempt)
            break
        except FileExistsError:
            n += 1
    qpath = attempt / path
    qpath.parent.mkdir(parents=True, exist_ok=True)
    with open(qpath, "wb") as fh:
        fh.write(saved_bytes)
        fh.flush()
        os.fsync(fh.fileno())
    digest = _sha256(saved_bytes)
    if _sha256(qpath.read_bytes()) != digest:
        raise OSError(f"quarantine sha256 mismatch at {qpath}")
    cmd = f"cp {shlex.quote(str(qpath))} {shlex.quote(str(Path(owner) / path))}"
    sc_path = attempt / "sidecar.json"
    sc = {"old_head": old_head, "target_sha": target_sha, "path": path, "sha256": digest,
          "mode": mode, "exe": exe, "quarantine": str(qpath), "command": cmd,
          "status": "pending", "reported": False, "created_at": now()}
    _write_json_atomic(sc_path, sc)
    return sc_path, sc


def _set_status(sc_path, sc, status, **extra):
    sc = {**sc, "status": status, **extra}
    _write_json_atomic(sc_path, sc)
    return sc


def _is_unstaged(owner, path, porcelain_fn):
    return not any(p == path and xy[0] not in " ?" for xy, p in porcelain_fn(owner))


def _atomic_write_back(owner, path, data, saved_exe):
    st = lstat_inside(owner, path)
    if st is None or not stat.S_ISREG(st.st_mode):
        raise OSError(f"{path} is not a regular file")
    expected_mode, dst = st.st_mode & 0o7777, Path(owner) / path
    fd, tmp = tempfile.mkstemp(dir=str(dst.parent), prefix=".finish-index-")
    replaced = False
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        shutil.copymode(dst, tmp)
        lstat_inside(owner, path)
        os.replace(tmp, dst)
        replaced = True
    finally:
        if not replaced:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
    got_st = lstat_inside(owner, path)
    if read_inside(owner, path) != data or got_st is None:
        raise OSError(f"post-replace bytes verification failed for {path}")
    if _exe(owner, path) != saved_exe or (got_st.st_mode & 0o7777) != expected_mode:
        raise OSError(f"post-replace mode verification failed for {path}")


def write_back_kept(owner, target_sha, path, saved_bytes, saved_exe):
    """Step 3(d): verify worktree equals ``target_sha`` blob, then replace with saved bytes."""
    expected = _blob(owner, target_sha, path)
    if expected is None or read_inside(owner, path) != expected:
        return False, "worktree changed after merge"
    _atomic_write_back(owner, path, saved_bytes, saved_exe)
    return True, None


def _kf_entry(sc):
    return {"path": sc["path"], "quarantine": sc["quarantine"], "command": sc["command"]}


def _load_sidecars(owner, slug):
    root = _quarantine_root(owner, slug)
    if not root.is_dir():
        return []
    found = []
    for sc_path in sorted(root.glob("*/sidecar.json")):
        try:
            sc = sj.load_dict(sc_path.read_text(encoding="utf-8"))
        except OSError:
            continue
        if sc is not None and sj.get_str(sc, "path"):
            found.append((sc_path, sc))
    return found


def _read_qbytes(sc):
    try:
        data = Path(sc["quarantine"]).read_bytes()
    except OSError:
        return None
    return data if _sha256(data) == sc.get("sha256") else None


def _recover_ro(head, target_sha, pending, unreported, done_here, cmd, res):
    if pending:
        sc = pending[-1][1]
        return {**res, "status": "blocked", "command": cmd, "index_overlap": True,
                "index_outcome": "blocked", "blocking": [{"path": sc["path"],
                "why": "pending-quarantine", "plan": None, "quarantine": sc["quarantine"]}]}
    if unreported:
        kfs = [_kf_entry(s) for _, s in unreported]
        if head == target_sha:
            return {**res, "status": "fast-forwarded", "kept_failed": kfs,
                    "index_overlap": True, "index_outcome": "kept_failed"}
        sc = unreported[-1][1]
        return {**res, "status": "blocked", "command": cmd, "kept_failed": kfs,
                "index_overlap": True, "index_outcome": "kept_failed",
                "blocking": [{"path": sc["path"], "why": "pending-quarantine",
                              "plan": None, "quarantine": sc["quarantine"]}]}
    return {**res, "status": "fast-forwarded", "kept": [done_here[-1][1]["path"]],
            "index_overlap": True, "index_outcome": "kept"}


def _recover_at_old_head(owner, sc_path, sc, qbytes, cur, cur_exe):
    path = sc["path"]
    if cur == qbytes and cur_exe == sc.get("exe"):
        _set_status(sc_path, sc, "aborted")
        return True
    if cur == _blob(owner, sc["old_head"], path) and _same_mode(owner, sc["old_head"], path):
        try:
            _atomic_write_back(owner, path, qbytes, sc.get("exe", False))
            _set_status(sc_path, sc, "rolled_back")
            return True
        except Exception:  # noqa: BLE001 — recovery write failure falls through to kept_failed
            return False
    return False


def _recover_at_target(owner, target_sha, sc_path, sc, qbytes, cur, cur_exe, res):
    path, same_target = sc["path"], sc["target_sha"] == target_sha
    if cur == qbytes and cur_exe == sc.get("exe"):
        _set_status(sc_path, sc, "done")
        return True, ({**res, "status": "fast-forwarded", "kept": [path],
                       "index_overlap": True, "index_outcome": "kept"} if same_target else None), None
    if cur != _blob(owner, sc["target_sha"], path) or not _same_mode(owner, sc["target_sha"], path):
        return False, None, None
    try:
        ok, _ = write_back_kept(owner, sc["target_sha"], path, qbytes, sc.get("exe", False))
    except Exception:  # noqa: BLE001 — any write-back error marks kept_failed
        ok = False
    if ok:
        _set_status(sc_path, sc, "done")
        return True, ({**res, "status": "fast-forwarded", "kept": [path],
                       "index_overlap": True, "index_outcome": "kept"} if same_target else None), None
    sc = _set_status(sc_path, sc, "kept_failed", reported=False)
    entry = _kf_entry(sc)
    if same_target:
        return True, {**res, "status": "fast-forwarded", "kept_failed": [entry],
                      "index_overlap": True, "index_outcome": "kept_failed"}, None
    return True, None, entry


def _recover_one_pending(owner, head, target_sha, sc_path, sc, cmd, res, porcelain_fn):
    path = sc["path"]
    if not _is_unstaged(owner, path, porcelain_fn):
        return ({**res, "status": "blocked", "command": cmd, "index_overlap": True,
                 "index_outcome": "blocked", "blocking": [{"path": path, "why": "staged", "plan": None}]}, None)
    qbytes = _read_qbytes(sc)
    try:
        cur = read_inside(owner, path)
        cur_exe = _exe(owner, path) if cur is not None else None
    except Linked:
        cur, cur_exe = None, None
    if qbytes is not None and head == sc["old_head"] and _recover_at_old_head(
            owner, sc_path, sc, qbytes, cur, cur_exe):
        return None, None
    if qbytes is not None and head == sc["target_sha"]:
        handled, early, kf = _recover_at_target(owner, target_sha, sc_path, sc, qbytes, cur, cur_exe, res)
        if handled:
            return early, kf
    sc = _set_status(sc_path, sc, "kept_failed", reported=False)
    status = "fast-forwarded" if head == target_sha else "blocked"
    return ({**res, "status": status, "kept_failed": [_kf_entry(sc)], "index_overlap": True,
             "index_outcome": "kept_failed", "command": None if status == "fast-forwarded" else cmd}, None)


def merge_prior_kf(res, prior_kf):
    if not prior_kf:
        return res
    merged = list(prior_kf) + [e for e in res["kept_failed"] if e not in prior_kf]
    return {**res, "kept_failed": merged, "index_overlap": True, "index_outcome": "kept_failed"}


def recover_quarantine(owner, slug, head, target_sha, cmd, res, *, apply, lease_ok, porcelain_fn):
    sidecars = _load_sidecars(owner, slug)
    pending = [(p, s) for p, s in sidecars if s.get("status") == "pending"]
    unreported = [(p, s) for p, s in sidecars
                  if s.get("status") == "kept_failed" and s.get("reported") is False]
    done_here = [(p, s) for p, s in sidecars
                 if s.get("status") == "done" and s.get("target_sha") == target_sha and head == target_sha]
    if not (pending or unreported or done_here):
        return None, []
    if not apply:
        return _recover_ro(head, target_sha, pending, unreported, done_here, cmd, res), []
    if not lease_ok():
        return ({**res, "status": "blocked", "command": cmd,
                 "blocking": [{"path": None, "why": "lease-lost", "plan": None}]}, [])
    prior_kf = [_kf_entry(s) for _, s in unreported]
    for sc_path, sc in pending:
        early, kf = _recover_one_pending(owner, head, target_sha, sc_path, sc, cmd, res, porcelain_fn)
        if kf is not None:
            prior_kf.append(kf)
        if early is not None:
            return merge_prior_kf(early, prior_kf), prior_kf
    if done_here:
        return ({**res, "status": "fast-forwarded", "kept": [done_here[-1][1]["path"]],
                 "kept_failed": prior_kf, "index_overlap": True,
                 "index_outcome": "kept_failed" if prior_kf else "kept"}, prior_kf)
    if prior_kf and head == target_sha:
        return ({**res, "status": "fast-forwarded", "kept_failed": prior_kf,
                 "index_overlap": True, "index_outcome": "kept_failed"}, prior_kf)
    return None, prior_kf


def _recheck_keep(owner, old_head, target_sha, item, porcelain_fn):
    path, saved_bytes, saved_exe = item["path"], item["bytes"], item["exe"]
    if not _is_unstaged(owner, path, porcelain_fn):
        return "staged"
    try:
        if read_inside(owner, path) != saved_bytes:
            return "differs-from-origin"
        if not (_same_mode(owner, old_head, path) and _same_mode(owner, target_sha, path)
                and _exe(owner, path) == saved_exe):
            return "differs-from-origin"
    except Linked:
        return "differs-from-origin"
    return None


def _finish_post_merge(owner, target_sha, items, res, prior_kf):
    kept, failed = [], list(prior_kf)
    for item in items:
        sc_path, sc = item["sc_path"], item["sc"]
        try:
            ok, _ = write_back_kept(owner, target_sha, item["path"], item["bytes"], item["exe"])
        except Exception:  # noqa: BLE001 — any post-merge write-back error must report kept_failed
            ok = False
        if ok:
            _set_status(sc_path, sc, "done")
            kept.append(item["path"])
        else:
            sc = _set_status(sc_path, sc, "kept_failed", reported=False)
            failed.append(_kf_entry(sc))
    return {**res, "status": "fast-forwarded", "kept": kept, "kept_failed": failed,
            "index_overlap": True, "index_outcome": "kept_failed" if failed else "kept"}


def _rollback_after_ff_fail(owner, old_head, target_sha, items, res, err_text, prior_kf):
    cur_head = rev(owner, "HEAD")
    if cur_head == target_sha:
        return _finish_post_merge(owner, target_sha, items, res, prior_kf)
    failed, extra_cmds = list(prior_kf), []
    for item in items:
        sc_path, sc, path = item["sc_path"], item["sc"], item["path"]
        restored_back = False
        if cur_head == old_head:
            try:
                if read_inside(owner, path) == _blob(owner, old_head, path):
                    _atomic_write_back(owner, path, item["bytes"], item["exe"])
                    _set_status(sc_path, sc, "rolled_back")
                    restored_back = True
            except Exception:  # noqa: BLE001 — rollback write error leaves both versions
                restored_back = False
        if not restored_back:
            sc = _set_status(sc_path, sc, "kept_failed", reported=False)
            failed.append(_kf_entry(sc))
            extra_cmds.append(sc["command"])
    cmds = ([f"git -C {owner} merge --ff-only {target_sha}"]
            + [f"git -C {owner} restore --source {target_sha} --worktree -- {p}" for p in res["restored"]]
            + extra_cmds)
    detail = f"{err_text} (observed HEAD={cur_head})".strip() if cur_head and cur_head != old_head else err_text
    return {**res, "status": "ff-failed", "git": detail[:2000], "command": "\n".join(cmds),
            "kept_failed": failed, "index_overlap": True,
            "index_outcome": "kept_failed" if failed else "blocked"}


def execute_keep_and_merge(owner, slug, old_head, target_sha, restore, keep, cmd, res, *,
                           target_bytes, unchanged_fn, porcelain_fn, rel, prior_kf):
    items = []
    for _, path in keep:
        st, saved = lstat_inside(owner, path), read_inside(owner, path)
        sc_path, sc = _create_quarantine(owner, slug, old_head, target_sha, path, saved,
                                         st.st_mode & 0o7777, bool(st.st_mode & 0o100))
        items.append({"path": path, "bytes": saved, "exe": bool(st.st_mode & 0o100),
                      "sc_path": sc_path, "sc": sc})
    for xy, path in restore:
        if not unchanged_fn(owner, target_sha, target_bytes, path):
            for it in items:
                _set_status(it["sc_path"], it["sc"], "aborted")
            return {**res, "status": "blocked", "command": cmd, "index_overlap": True,
                    "index_outcome": "blocked", "kept_failed": list(prior_kf),
                    "blocking": [{"path": path, "why": "differs-from-origin",
                                  "plan": slug if path.startswith(rel + "/") else None}]}
        (Path(owner) / path).unlink() if xy == "??" else git(["checkout", "--", path], owner, check=True)
        res["restored"].append(path)
    for item in items:
        why = _recheck_keep(owner, old_head, target_sha, item, porcelain_fn)
        if why is not None:
            for it in items:
                _set_status(it["sc_path"], it["sc"], "aborted")
            return {**res, "status": "blocked", "command": cmd, "index_overlap": True,
                    "index_outcome": "blocked", "kept_failed": list(prior_kf),
                    "blocking": [{"path": item["path"], "why": why, "plan": None}]}
    try:
        for item in items:
            git(["checkout", "HEAD", "--", item["path"]], owner, check=True)
        rc, out, err = git(["merge", "--ff-only", target_sha], owner, timeout=600)
    except Exception as exc:  # noqa: BLE001 — TimeoutExpired or git error handled by rollback
        return _rollback_after_ff_fail(owner, old_head, target_sha, items, res, str(exc), prior_kf)
    if rc == 0:
        return _finish_post_merge(owner, target_sha, items, res, prior_kf)
    return _rollback_after_ff_fail(owner, old_head, target_sha, items, res, (err or out).strip(), prior_kf)


def proposed_index(owner, head, entries, real_entries, proposed, classify_fn,
                   rel, slug, target_sha, target_bytes, keep, blocking):
    """In report-only mode, surface a proposed ``_plans_index.md`` overlap before push."""
    if not proposed or INDEX not in proposed or any(p == INDEX for _, p in real_entries):
        return False
    if proposed[INDEX] == _blob(owner, head, INDEX):
        return False
    hit = [e for e in entries if e[1] == INDEX]
    if not hit:
        return False
    _, p_keep, p_block = classify_fn(owner, hit, rel, slug, head, target_sha, target_bytes)
    keep.extend(p_keep)
    blocking.extend(p_block)
    return bool(p_keep or p_block)


def checkout_event_fields(co, st=None):
    """The four checkout fields logged on ``plan_finish`` / ``plan_finish_ci`` events."""
    src = co if co is not None else ((st or {}).get("steps") or {}).get("checkout") or {}
    return {"checkout": src.get("status"), "index_overlap": bool(src.get("index_overlap", False)),
            "index_outcome": src.get("index_outcome", "none"),
            "target_sha": src.get("target_sha") or (st or {}).get("target_sha")}


def flush_unreported_kept_failed(plan_dir, ctx, out, event, ev_fields, log_event_fn):
    """After brief/state/event persistence, emit any older-target ``kept_failed``
    events and mark unreported ``kept_failed`` sidecars ``reported: true``."""
    owner = (out.get("checkout") or {}).get("owner")
    if not owner:
        return
    logged_target = ev_fields.get("target_sha")
    for sc_path, sc in _load_sidecars(owner, ctx["slug"]):
        if sc.get("status") != "kept_failed" or sc.get("reported") is not False:
            continue
        sc_target = sc.get("target_sha")
        if sc_target and sc_target != logged_target:
            log_event_fn(plan_dir, event, session_ids=[], slug=ctx["slug"], mode=out["mode"],
                         action=out["action"], record=(out.get("record") or {}).get("status"),
                         checkout="fast-forwarded", ci=(out.get("ci") or {}).get("verdict"),
                         index_overlap=True, index_outcome="kept_failed",
                         target_sha=sc_target, quarantine=sc.get("quarantine"))
        _set_status(sc_path, sc, "kept_failed", reported=True)
