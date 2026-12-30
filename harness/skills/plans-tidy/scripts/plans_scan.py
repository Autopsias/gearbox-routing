#!/usr/bin/env python3
"""plans-tidy scan: where the order file, the plan folders and the Orca tabs disagree. Prints JSON and changes nothing.
--init FOLDER... shows a first order file made from the plans in the repositories of these folders; with --write it saves it."""
import argparse
import glob
import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import open_plans_page as page  # the state rules
from open_plans_page import git_common_dir, orca_json as orca, tab_titles

ORDER = page.CFG
TRANSCRIPTS = ("~/.claude/projects/*/%s.jsonl", "~/Library/Application Support/orca/claude-profiles/*/home/projects/*/%s.jsonl")
README = (
    "The owner's order. Edit this file to add, move or remove a plan; the page reads all state live. 'folders' = where to look for repositories with plans. "
    "'after' = plan numbers that must merge first. 'term' + 'label' = the session tab the page job keeps named (position \u00b7 #n label); 'session' = its worktree. "
    "'clash' (optional) = plan numbers that must not share a position with this plan; the job adds by itself each plan of the same repository that declares a same file. "
    "'sessions' = session tabs with no plan: 'term', 'label', and the owner-approved judgement in 'after', 'clash' and 'why'. Remove an entry when its session is finished."
)


def plan_dirs(folders):
    """Slug -> plan folder, for each folder and each repository directly inside it. A main checkout wins over a linked worktree."""
    repos = {os.path.abspath(r) for f in folders for r in [os.path.expanduser(f), *glob.glob(os.path.join(os.path.expanduser(f), "*"))]}
    seen = {}
    for r in sorted(repos, key=lambda r: (not os.path.isdir(os.path.join(r, ".git")), r)):
        for mf in sorted(glob.glob(os.path.join(r, "_plans", "*", "manifest.json"))):
            seen.setdefault(os.path.basename(os.path.dirname(mf)), os.path.dirname(mf))
    return seen


def first_order(folders, days, now):
    """(order file, quiet plans): each open plan gets the next number, oldest first; a merged one goes to 'done'; a quiet one is only reported."""
    ref_cache, plans, done, quiet = {}, [], [], []
    for slug, d in plan_dirs(folders).items():
        notice, age = landed_notice(d, ref_cache), age_days(d, now)
        if notice:
            done.append(f"{slug} \u2014 {notice}")
        elif age is None or age > days:
            quiet.append({"slug": slug, "dir": d, "days_quiet": age})
        else:
            plans.append(d)
    dated = re.compile(r"-(\d{4}-\d{2}-\d{2})$")
    plans.sort(key=lambda d: (m[1] if (m := dated.search(d)) else "", d))
    rows = [{"n": n, "dir": d, "label": dated.sub("", os.path.basename(d))} for n, d in enumerate(plans, 1)]
    return {"_readme": README, "folders": folders, "waves": [{"title": "Open plans", "note": "", "plans": rows}], "done": sorted(done), "footer": "", "sessions": []}, quiet


def init(folders, days, write):
    if os.path.exists(ORDER):
        raise SystemExit(f"plans_scan: {ORDER} exists. It is your order: change it by hand, or move it away first.")
    order, quiet = first_order([os.path.abspath(os.path.expanduser(f)) for f in folders], days, time.time())
    print(json.dumps({"order_file": ORDER, "written": write, "order": order, "quiet_plans_left_out": quiet}, indent=1, ensure_ascii=False))
    if write:
        os.makedirs(os.path.dirname(ORDER), exist_ok=True)
        with open(ORDER, "x", encoding="utf-8") as fh:  # single-writer: "x" refuses an order that somebody wrote meanwhile
            json.dump(order, fh, indent=2, ensure_ascii=False)


def slug_of(path):
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def merged_titles(visual_layouts, terminals):
    """Map every open terminal handle to its tab title, falling back to the terminal record when visualLayouts omits it."""
    titles = tab_titles(visual_layouts)
    for t in terminals or []:
        h = t.get("handle")
        if h and h not in titles:
            titles[h] = t.get("title") or ""
    return titles


def _default_ref(repo, cache):
    """First existing default branch ref in repo, cached by repo path."""
    if repo in cache:
        return cache[repo]
    if not repo or not os.path.isdir(repo):
        cache[repo] = None
        return None
    for ref in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        try:
            r = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", ref], capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                cache[repo] = ref
                return ref
        except (OSError, subprocess.SubprocessError):
            break
    cache[repo] = None
    return None


def _git_landed_line(d, ref_cache=None):
    """Return a 'LANDED. ...' line if the plan's land or PR-merge commit is on the repo's default branch."""
    slug = os.path.basename(d)
    repo = os.path.dirname(os.path.dirname(d))
    ref = _default_ref(repo, ref_cache if ref_cache is not None else {})
    if not ref:
        return None
    s = re.escape(slug)
    pat = f"^(plan\\({s}\\): land($| )|Merge pull request #[0-9]+ from [^ ]*/plan/{s}($| ))"
    try:
        r = subprocess.run(["git", "-C", repo, "log", ref, "--oneline", "-n", "1", "-E", f"--grep={pat}"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    line = r.stdout.strip()
    return f"LANDED. {line} ({ref})" if r.returncode == 0 and line else None


def landed_notice(d, ref_cache=None):
    """Return a 'LANDED. ...' line from LAND_NOTICE.txt, run_state.json, or default-branch git log, else None."""
    try:
        with open(os.path.join(d, "LAND_NOTICE.txt"), encoding="utf-8") as fh:
            head_text = fh.read(512)
        first = head_text.splitlines()[0].strip() if head_text else ""
        if first.startswith("LANDED."):
            return first
        m = re.search(r"^Landing sha:\s*([0-9a-f]{7,40})\b", head_text, re.M)
        if m:
            return f"LANDED. {m.group(1)} (LAND_NOTICE.txt)"
    except OSError:
        pass
    try:
        with open(os.path.join(d, "run_state.json"), encoding="utf-8") as fh:
            land = json.load(fh).get("land") or {}
    except (OSError, ValueError, AttributeError):
        land = {}
    if isinstance(land, dict) and land.get("state") == "landed":
        sha = land.get("landed_sha")
        return f"LANDED. {sha} (run_state.json)" if sha else "LANDED. (run_state.json)"
    return _git_landed_line(d, ref_cache)


def gaps(rows, titles, page_slugs, ref_cache=None):
    """One line per plan of the order file: does its session tab exist, is its plan page open, and has it landed?"""
    out = []
    for q in rows:
        notice = landed_notice(q["dir"], ref_cache)
        out.append({
            "n": q["n"], "slug": os.path.basename(q["dir"]), "label": q.get("label"),
            "tab": "none" if not q.get("term") else "open" if q["term"] in titles else "closed",
            "tab_title": titles.get(q.get("term")), "page_open": os.path.basename(q["dir"]) in page_slugs,
            "landed": bool(notice), "land_notice": notice,
        })
    return out


def sessions_gaps(worktrees, titles, plan_terms, sessions):
    """Agent tabs that no plan and no 'sessions' entry of the order file names, and 'sessions' entries whose tab is closed."""
    known = set(plan_terms) | {s.get("term") for s in sessions}
    free = [{"term": a.get("address"), "title": titles[a["address"]], "worktree": w["path"], "state": a.get("state")}
            for w in worktrees for a in w.get("agents") or []
            if a.get("address") in titles and a["address"] not in known and not titles[a["address"]].startswith("done · ")]
    return free, [s for s in sessions if s.get("term") not in titles]


def done_slugs(cfg):
    """Plan slugs already listed under 'done' in the order file (each entry starts with its slug)."""
    return {s.split()[0] for s in cfg.get("done") or [] if isinstance(s, str) and s.strip()}


def age_days(d, now):
    fs = [os.path.join(d, f) for f in os.listdir(d)] + glob.glob(os.path.join(d, "_closeouts", "*"))
    ts = [os.path.getmtime(f) for f in fs if os.path.isfile(f)]
    return round((now - max(ts)) / 86400, 1) if ts else None


def title_rebind_for_plan(n, titles, terminals, plan_dir=None, repo_of=None):
    """Open non-done tabs whose preserved title still carries '· #<n>' (e.g. after Orca restarts), in the same repo when known."""
    pat = re.compile(rf"·\s*#{re.escape(str(n))}(?:\s|$)")
    wt_by_h = {t.get("handle"): t.get("worktreePath") for t in terminals}
    repo_fn = repo_of or git_common_dir
    plan_repo = repo_fn(plan_dir) if plan_dir else None
    out = []
    for h, title in titles.items():
        if title.startswith("done · ") or not pat.search(title):
            continue
        wt = wt_by_h.get(h)
        if plan_repo and wt:
            wt_repo = repo_fn(wt)
            if wt_repo and wt_repo != plan_repo:
                continue
        out.append({"term": h, "title": title, "worktree": wt})
    return out


def title_rebind_for_session(label, titles, terminals, bound_terms):
    """Open non-done unbound tabs whose preserved title ends with '· <label>' (after Orca restarts)."""
    if not label:
        return []
    suffix = f"· {label}"
    wt_by_h = {t.get("handle"): t.get("worktreePath") for t in terminals}
    return [{"term": h, "title": title, "worktree": wt_by_h.get(h)}
            for h, title in titles.items()
            if h not in bound_terms and not title.startswith("done · ") and title.endswith(suffix)]


def session_guess(d, terminals, titles):
    """The tabs in the worktree where the plan's last orchestrator session ran (transcript session id or orchestrator_terminal)."""
    try:
        lb = json.load(open(os.path.join(d, "run_state.json"), encoding="utf-8")).get("last_batch") or {}
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if not isinstance(lb, dict):
        return None
    sid = lb.get("orchestrator_session_id")
    term_h = lb.get("orchestrator_terminal")
    if not sid and not term_h:
        return None
    tabs = []
    if sid:
        cwds = {os.path.basename(os.path.dirname(p)) for t in TRANSCRIPTS for p in glob.glob(os.path.expanduser(t % sid))}
        tabs = [{"term": t["handle"], "title": titles.get(t["handle"]), "worktree": t["worktreePath"]}
                for t in terminals if slug_of(t["worktreePath"]) in cwds]
    if not tabs and term_h and term_h in titles:
        wt_by_h = {t.get("handle"): t.get("worktreePath") for t in terminals}
        tabs = [{"term": term_h, "title": titles.get(term_h), "worktree": wt_by_h.get(term_h)}]
    return {"session_id": sid, "tabs": tabs}


def tab_worktree(tab):
    """Worktree path for an Orca browser tab (stored inside worktreeId as '<repo-id>::<path>')."""
    if tab.get("worktreePath"):
        return tab["worktreePath"]
    wid = tab.get("worktreeId") or ""
    return wid.split("::", 1)[1] if "::" in wid else None


def plan_url_dir(url):
    """Return the filesystem plan directory for a file://.../_plans/<slug>/PLAN.html URL, else None."""
    clean = (url or "").split("#", 1)[0].split("?", 1)[0]
    m = re.match(r"^file://(/.+/_plans/[^/]+)/PLAN\.html$", clean)
    return m.group(1) if m else None


def _unlisted_deploy_copy_urls(by_slug, flagged_pages):
    """Flag open PLAN.html tabs pointing under ~/.claude/_plans/ even when their slug is unlisted."""
    deploy_plans_root = os.path.realpath(os.path.expanduser("~/.claude/_plans")) + os.sep
    out = []
    for slug, ts in sorted(by_slug.items()):
        for t in ts:
            pdir = t["plan_dir"]
            if t["page_id"] not in flagged_pages and (
                "/.claude/_plans/" in pdir or os.path.realpath(pdir).startswith(deploy_plans_root)
            ):
                out.append({
                    "n": None, "slug": slug, "page_id": t["page_id"], "worktree": t["worktree"],
                    "expected_dir": None, "actual_dir": pdir, "url": t["url"],
                })
    return out


def plan_tab_audit(rows, done, tabs, terminals, repo_of=git_common_dir):
    """Find duplicate PLAN.html tabs, wrong file:// URLs, wrong-repo session/plan tabs, and tabs for done plans."""
    by_slug = {}
    for t in tabs:
        pdir = plan_url_dir(t.get("url"))
        if not pdir:
            continue
        slug = os.path.basename(pdir)
        by_slug.setdefault(slug, []).append({
            "page_id": t.get("browserPageId"),
            "worktree": tab_worktree(t),
            "url": t.get("url"),
            "plan_dir": pdir,
            "title": t.get("title"),
        })
    duplicates = [
        {"slug": slug, "count": len(ts), "tabs": ts}
        for slug, ts in sorted(by_slug.items())
        if len(ts) > 1
    ]
    done_open = [
        {"slug": slug, **t}
        for slug, ts in sorted(by_slug.items())
        if slug in done
        for t in ts
    ]
    term_wt = {t.get("handle"): t.get("worktreePath") for t in terminals}
    cache = {}

    def repo(path):
        if path not in cache:
            cache[path] = repo_of(path) if path else None
        return cache[path]

    wrong_urls, mismatches = [], []
    for q in rows:
        slug, expected_dir = os.path.basename(q["dir"]), os.path.realpath(q["dir"])
        plan_repo = repo(q["dir"])
        twt = term_wt.get(q.get("term")) if q.get("term") else None
        if twt and plan_repo and repo(twt) != plan_repo:
            mismatches.append({
                "kind": "session_tab", "n": q["n"], "slug": slug, "term": q["term"],
                "expected_repo": plan_repo, "actual_worktree": twt, "actual_repo": repo(twt),
            })
        for t in by_slug.get(slug, []):
            if os.path.realpath(t["plan_dir"]) != expected_dir:
                wrong_urls.append({
                    "n": q["n"], "slug": slug, "page_id": t["page_id"], "worktree": t["worktree"],
                    "expected_dir": q["dir"], "actual_dir": t["plan_dir"], "url": t["url"],
                })
            if t["worktree"] and plan_repo and repo(t["worktree"]) != plan_repo:
                mismatches.append({
                    "kind": "plan_tab", "n": q["n"], "slug": slug, "page_id": t["page_id"],
                    "expected_repo": plan_repo, "actual_worktree": t["worktree"], "actual_repo": repo(t["worktree"]),
                })
    wrong_urls.extend(_unlisted_deploy_copy_urls(by_slug, {u["page_id"] for u in wrong_urls}))
    return {
        "duplicate_plan_tabs": duplicates,
        "wrong_plan_urls": wrong_urls,
        "repo_mismatches": mismatches,
        "done_plan_tabs": done_open,
    }


def _unlisted_active(seen, known, days, now, page_slugs, terminals, titles, procs, ref_cache):
    """Unlisted plan directories that are still active (not done, not landed, and within the quiet window)."""
    def look(found):
        slug, d = found
        age = age_days(d, now)
        if slug in known or age is None or (age > days and slug not in page_slugs) or landed_notice(d, ref_cache):
            return None
        item = {"slug": slug, "dir": d, "days_quiet": age, "page_open": slug in page_slugs, "session_guess": session_guess(d, terminals, titles)}
        if os.path.isfile(os.path.join(d, ".harden-draft", "spec.json")):
            item["harden_draft"] = True
        p = page.read_plan(d)
        p["after"] = None
        c = page.classify(p, page.plan_proc(p["slug"], procs), set())
        if c["level"] == "done":
            return None
        item.update(state=c["level"], head=c["head"])
        return item

    with ThreadPoolExecutor(6) as pool:  # nearly all the time is waiting for git
        return sorted(filter(None, pool.map(look, seen.items())), key=lambda x: x["days_quiet"])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("days", nargs="?", type=float, default=14, help="days of quiet that still count as active (default: 14)")
    ap.add_argument("--init", nargs="+", metavar="FOLDER", help="show a first order file from the plans in these folders")
    ap.add_argument("--write", action="store_true", help="with --init: save it")
    a = ap.parse_args()
    if a.init:
        return init(a.init, a.days, a.write)
    if not os.path.exists(ORDER):
        ap.error(f"there is no {ORDER}. See a first one with --init FOLDER (the folder that holds your repositories)")
    scan(a.days)


def scan(days):
    cfg = json.load(open(ORDER))
    rows = [q for w in cfg["waves"] for q in w["plans"]]
    terminals, titles, worktrees, raw_tabs = [], {}, [], []
    if page.orca_path():
        tl = orca("terminal", "list", "--include-visual-layouts")
        terminals = tl["terminals"]
        titles = merged_titles(tl["visualLayouts"], terminals)
        worktrees = orca("worktree", "ps")["worktrees"]
        raw_tabs = orca("tab", "list", "--worktree", "all")["tabs"]
    pages = [re.search(r"/_plans/([^/]+)/PLAN\.html", t.get("url") or "") for t in raw_tabs]
    page_slugs = {m.group(1) for m in pages if m}
    ref_cache = {}
    listed = gaps(rows, titles, page_slugs, ref_cache)
    for g, q in zip(listed, rows):
        if g["tab"] != "open":
            g["session_guess"] = session_guess(q["dir"], terminals, titles)
            rebind = title_rebind_for_plan(q["n"], titles, terminals, plan_dir=q["dir"])
            if rebind:
                g["rebind_guess"] = rebind

    procs = page.procs()
    done = done_slugs(cfg)
    known, seen, now = {g["slug"] for g in listed} | done, {}, time.time()
    repos = {os.path.dirname(os.path.dirname(q["dir"])) for q in rows}
    for found in (plan_dirs(repos), plan_dirs(cfg.get("folders") or []), plan_dirs(w["path"] for w in worktrees)):
        seen = {**found, **seen}  # the main checkouts come first, so their copy of a plan wins
    unlisted = _unlisted_active(seen, known, days, now, page_slugs, terminals, titles, procs, ref_cache)
    plan_terms = {q.get("term") for q in rows}
    finished = [{"term": a.get("address"), "title": titles.get(a.get("address")), "worktree": w["path"]}
                for w in worktrees for a in w.get("agents") or []
                if a.get("state") == "done" and a.get("address") in titles and a.get("address") not in plan_terms
                and not titles[a["address"]].startswith("done · ")]
    free, closed = sessions_gaps(worktrees, titles, plan_terms, cfg.get("sessions") or [])
    bound_open = {h for h in plan_terms if h in titles} | {s.get("term") for s in cfg.get("sessions") or [] if s.get("term") in titles}
    closed = [{**s, "rebind_guess": rg} if (rg := title_rebind_for_session(s.get("label"), titles, terminals, bound_open)) else s for s in closed]
    audit = plan_tab_audit(rows, done, raw_tabs, terminals)
    print(json.dumps({"listed": listed, "unlisted_active": unlisted,
                      "idle_tabs_without_done_mark": finished, "sessions_without_number": free, "sessions_closed": closed,
                      **audit, "orca": bool(page.orca_path())}, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
