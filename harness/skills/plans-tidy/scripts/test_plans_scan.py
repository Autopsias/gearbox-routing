import json

import pytest

import plans_scan as s


def test_gaps_tells_open_closed_and_absent_tabs():
    layouts = [{"title": "1a · #2 x", "panes": [{"type": "terminal", "handle": "t2"}]}]
    titles = s.tab_titles(layouts)
    rows = [{"n": 2, "dir": "/r/_plans/a", "term": "t2"}, {"n": 6, "dir": "/r/_plans/b", "term": "gone"}, {"n": 10, "dir": "/r/_plans/c"}]
    got = {g["n"]: (g["tab"], g["page_open"]) for g in s.gaps(rows, titles, {"c"})}
    assert got == {2: ("open", False), 6: ("closed", False), 10: ("none", True)}
    assert titles == {"t2": "1a · #2 x"}


def test_sessions_gaps_lists_free_agent_tabs_and_closed_entries():
    titles = {"t2": "1a · #2 x", "t3": "Rust review", "t4": "1f · watcher", "t5": "done · old"}
    wts = [{"path": "/w", "agents": [{"address": a, "state": "working"} for a in ("t2", "t3", "t4", "t5", "not-a-tab")]}]
    free, closed = s.sessions_gaps(wts, titles, {"t2"}, [{"term": "t4"}, {"term": "gone", "label": "x"}])
    assert [f["term"] for f in free] == ["t3"]
    assert closed == [{"term": "gone", "label": "x"}]


def test_plan_tab_audit_catches_duplicates_wrong_urls_repo_mismatches_and_done_tabs():
    repo_map = {
        "/gp/_plans/p1": "/gp/.git",
        "/gp/_plans/p2": "/gp/.git",
        "/gp": "/gp/.git",
        "/gp/wt1": "/gp/.git",
        "/public/wt": "/public/.git",
        "/brain/_plans/b1": "/brain/.git",
        "/brain": "/brain/.git",
    }
    rows = [
        {"n": 10, "dir": "/gp/_plans/p1", "term": "t10"},
        {"n": 12, "dir": "/brain/_plans/b1"},
        {"n": 13, "dir": "/gp/_plans/p2", "term": "t13"},
    ]
    terminals = [
        {"handle": "t10", "worktreePath": "/gp/wt1"},      # same git repo as /gp
        {"handle": "t13", "worktreePath": "/public/wt"},   # wrong git repo
    ]
    tabs = [
        # #10 points to stale deploy copy ~/.claude instead of /gp/_plans/p1
        {"browserPageId": "pg10", "worktreeId": "id::/gp", "url": "file:///home/.claude/_plans/p1/PLAN.html", "title": "p1"},
        # #12 open twice: once in right repo (/brain), once in wrong repo (/gp/wt1)
        {"browserPageId": "pg12a", "worktreeId": "id::/brain", "url": "file:///brain/_plans/b1/PLAN.html", "title": "b1"},
        {"browserPageId": "pg12b", "worktreeId": "id::/gp/wt1", "url": "file:///brain/_plans/b1/PLAN.html#s02", "title": "b1"},
        # #13 open in wrong repo (/public/wt)
        {"browserPageId": "pg13", "worktreeId": "id::/public/wt", "url": "file:///gp/_plans/p2/PLAN.html", "title": "p2"},
        # already-done plan still open
        {"browserPageId": "pg16", "worktreeId": "id::/brain", "url": "file:///brain/_plans/done-slug/PLAN.html", "title": "done"},
    ]
    got = s.plan_tab_audit(rows, {"done-slug"}, tabs, terminals, repo_of=lambda p: repo_map.get(p))
    assert [(d["slug"], d["count"]) for d in got["duplicate_plan_tabs"]] == [("b1", 2)]
    assert [(u["n"], u["page_id"], u["actual_dir"]) for u in got["wrong_plan_urls"]] == [(10, "pg10", "/home/.claude/_plans/p1")]
    assert {(m["kind"], m["n"], m.get("page_id") or m.get("term")) for m in got["repo_mismatches"]} == {
        ("session_tab", 13, "t13"),
        ("plan_tab", 12, "pg12b"),
        ("plan_tab", 13, "pg13"),
    }
    assert [(d["slug"], d["page_id"]) for d in got["done_plan_tabs"]] == [("done-slug", "pg16")]


def test_plan_tab_audit_clean_when_single_tab_in_same_repo_worktree():
    repo_map = {"/gp/_plans/p1": "/gp/.git", "/gp/wt1": "/gp/.git"}
    rows = [{"n": 10, "dir": "/gp/_plans/p1", "term": "t10"}]
    terminals = [{"handle": "t10", "worktreePath": "/gp/wt1"}]
    tabs = [{"browserPageId": "pg10", "worktreeId": "id::/gp/wt1", "url": "file:///gp/_plans/p1/PLAN.html#s01", "title": "p1"}]
    got = s.plan_tab_audit(rows, set(), tabs, terminals, repo_of=lambda p: repo_map.get(p))
    assert got == {"duplicate_plan_tabs": [], "wrong_plan_urls": [], "repo_mismatches": [], "done_plan_tabs": []}


def test_title_rebind_matches_preserved_plan_and_session_titles_after_restart():
    titles = {
        "new26": "1d · #26 spend-anomalies",
        "done26": "done · #26 spend-anomalies",
        "new2": "1a · #2 other",
        "new_pt": "1h · plans-tidy",
        "done_pt": "done · plans-tidy",
        "bound_pt": "1i · plans-tidy",
    }
    terminals = [{"handle": h, "worktreePath": f"/wt/{h}"} for h in titles]
    assert s.title_rebind_for_plan(26, titles, terminals) == [
        {"term": "new26", "title": "1d · #26 spend-anomalies", "worktree": "/wt/new26"}
    ]
    assert [m["term"] for m in s.title_rebind_for_plan(2, titles, terminals)] == ["new2"]
    assert s.title_rebind_for_session("plans-tidy", titles, terminals, {"bound_pt"}) == [
        {"term": "new_pt", "title": "1h · plans-tidy", "worktree": "/wt/new_pt"}
    ]


def test_done_slugs_extracts_leading_slug_and_ignores_blanks():
    cfg = {
        "done": [
            "unified-model-eval-baseline-2026-12-02 (was #17) — PR #406 merged",
            "finish-keeps-index-edits-2026-11-30",
            "   ",
            None,
        ]
    }
    assert s.done_slugs(cfg) == {
        "unified-model-eval-baseline-2026-12-02",
        "finish-keeps-index-edits-2026-11-30",
    }
    assert s.done_slugs({}) == set()


def test_main_excludes_done_plans_from_unlisted_active(tmp_path, monkeypatch, capsys):

    repo = tmp_path / "repo"
    for slug in ("active-plan", "already-done", "truly-unlisted"):
        pdir = repo / "_plans" / slug
        pdir.mkdir(parents=True)
        (pdir / "manifest.json").write_text("{}")

    order = tmp_path / "open-plans-order.json"
    order.write_text(
        json.dumps(
            {
                "waves": [{"plans": [{"n": 1, "dir": str(repo / "_plans" / "active-plan"), "label": "active"}]}],
                "done": ["already-done (was #2) — merged"],
                "sessions": [],
            }
        )
    )

    monkeypatch.setattr(s, "ORDER", str(order))
    monkeypatch.setattr(s.page, "orca_path", lambda: "orca")
    monkeypatch.setattr(
        s,
        "orca",
        lambda *a: {"visualLayouts": [], "terminals": [], "worktrees": [{"path": str(repo), "agents": []}], "tabs": []},
    )
    monkeypatch.setattr("sys.argv", ["plans_scan.py", "14"])
    s.main()
    out = json.loads(capsys.readouterr().out)
    assert [u["slug"] for u in out["unlisted_active"]] == ["truly-unlisted"]


def test_gaps_flags_landed_plans_from_land_notice(tmp_path):
    landed_dir = tmp_path / "p-landed"
    landed_dir.mkdir()
    (landed_dir / "LAND_NOTICE.txt").write_text("LANDED. c7c23e90ff9b is now on origin/main.\n")

    parked_dir = tmp_path / "p-parked"
    parked_dir.mkdir()
    (parked_dir / "LAND_NOTICE.txt").write_text("LAND PARKED — gate failed.\n")

    plain_dir = tmp_path / "p-plain"
    plain_dir.mkdir()

    rows = [
        {"n": 24, "dir": str(landed_dir), "label": "landed"},
        {"n": 25, "dir": str(parked_dir), "label": "parked"},
        {"n": 26, "dir": str(plain_dir), "label": "plain"},
    ]
    got = {g["n"]: (g["landed"], g["land_notice"]) for g in s.gaps(rows, {}, set())}
    assert got == {
        24: (True, "LANDED. c7c23e90ff9b is now on origin/main."),
        25: (False, None),
        26: (False, None),
    }


def test_merged_titles_keeps_open_terminal_omitted_from_visual_layouts():
    layouts = [{"title": "1a · #10 x", "panes": [{"type": "terminal", "handle": "t10"}]}]
    terminals = [
        {"handle": "t10", "title": "auto-title"},
        {"handle": "t_live", "title": "example-project deploy-update"},
    ]
    titles = s.merged_titles(layouts, terminals)
    assert titles == {"t10": "1a · #10 x", "t_live": "example-project deploy-update"}
    _, closed = s.sessions_gaps([], titles, set(), [{"term": "t_live", "label": "example-project"}, {"term": "t_gone", "label": "gone"}])
    assert closed == [{"term": "t_gone", "label": "gone"}]


def test_landed_notice_falls_back_to_run_state_landed_sha(tmp_path):

    pdir = tmp_path / "p-state-landed"
    pdir.mkdir()
    (pdir / "run_state.json").write_text(json.dumps({"land": {"state": "landed", "landed_sha": "9f9cdf2f492c"}}))
    assert s.landed_notice(str(pdir)) == "LANDED. 9f9cdf2f492c (run_state.json)"

    parked = tmp_path / "p-state-parked"
    parked.mkdir()
    (parked / "run_state.json").write_text(json.dumps({"land": {"state": "parked", "landed_sha": None}}))
    assert s.landed_notice(str(parked)) is None


def test_plan_tab_audit_flags_unlisted_deploy_copy_url():
    tabs = [
        {
            "browserPageId": "pg_unlisted",
            "worktreeId": "id::/gp/mako",
            "url": "file:///Users/me/.claude/_plans/gearbox-review-checks-2026-12-12/PLAN.html",
            "title": "Checks",
        }
    ]
    got = s.plan_tab_audit([], set(), tabs, [], repo_of=lambda p: None)
    assert [(u["n"], u["slug"], u["page_id"]) for u in got["wrong_plan_urls"]] == [
        (None, "gearbox-review-checks-2026-12-12", "pg_unlisted")
    ]


def test_session_guess_falls_back_to_orchestrator_terminal(tmp_path):

    pdir = tmp_path / "p-term"
    pdir.mkdir()
    (pdir / "run_state.json").write_text(
        json.dumps({"last_batch": {"orchestrator_session_id": None, "orchestrator_terminal": "term_abc"}})
    )
    terminals = [{"handle": "term_abc", "worktreePath": "/wt/pearleye"}]
    titles = {"term_abc": "your-vault Install And Forget Execution"}
    assert s.session_guess(str(pdir), terminals, titles) == {
        "session_id": None,
        "tabs": [{"term": "term_abc", "title": "your-vault Install And Forget Execution", "worktree": "/wt/pearleye"}],
    }


def test_title_rebind_for_plan_excludes_wrong_repo_terminal():
    repo_map = {
        "/gp/_plans/p13": "/gp/.git",
        "/gp/wt1": "/gp/.git",
        "/other/gorgonian": "/other/.git",
    }
    titles = {"t_right": "1b · #13 land-hardening", "t_wrong": "1b · #13 land-hardening"}
    terminals = [
        {"handle": "t_right", "worktreePath": "/gp/wt1"},
        {"handle": "t_wrong", "worktreePath": "/other/gorgonian"},
    ]
    got = s.title_rebind_for_plan(13, titles, terminals, plan_dir="/gp/_plans/p13", repo_of=lambda p: repo_map.get(p))
    assert [m["term"] for m in got] == ["t_right"]


def test_landed_notice_recognizes_hand_landed_notice_and_git_merge_commits(tmp_path):
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t.test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "f.txt").write_text("a\n")
    subprocess.run(["git", "-C", str(repo), "add", "f.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "plan(p-landed-commit): land (#644)"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "--allow-empty", "-m", "Merge pull request #1053 from Org/plan/p-pr-merged"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "--allow-empty", "-m", "docs(plans): transfer Plan P2 (p-still-active) after split"], check=True, capture_output=True)

    hand = repo / "_plans" / "p-hand"
    hand.mkdir(parents=True)
    (hand / "LAND_NOTICE.txt").write_text("LAND NOTICE — p-hand\nLanded by hand.\n\nLanding sha: ade840196a8aced3\n")

    for slug in ("p-landed-commit", "p-pr-merged", "p-still-active"):
        (repo / "_plans" / slug).mkdir(parents=True)

    assert s.landed_notice(str(hand)) == "LANDED. ade840196a8aced3 (LAND_NOTICE.txt)"
    assert "plan(p-landed-commit): land (#644)" in (s.landed_notice(str(repo / "_plans" / "p-landed-commit")) or "")
    assert "Merge pull request #1053" in (s.landed_notice(str(repo / "_plans" / "p-pr-merged")) or "")
    assert s.landed_notice(str(repo / "_plans" / "p-still-active")) is None


def test_main_filters_landed_unlisted_and_flags_harden_draft(tmp_path, monkeypatch, capsys):

    repo = tmp_path / "repo"
    for slug in ("active-plan", "hand-landed", "parked-harden"):
        pdir = repo / "_plans" / slug
        pdir.mkdir(parents=True)
        (pdir / "manifest.json").write_text("{}")
    (repo / "_plans" / "hand-landed" / "LAND_NOTICE.txt").write_text("LAND NOTICE\nLanding sha: 1234567890abcdef\n")
    draft = repo / "_plans" / "parked-harden" / ".harden-draft"
    draft.mkdir()
    (draft / "spec.json").write_text("{}")

    order = tmp_path / "open-plans-order.json"
    order.write_text(
        json.dumps(
            {
                "waves": [{"plans": [{"n": 1, "dir": str(repo / "_plans" / "active-plan"), "label": "active"}]}],
                "done": [],
                "sessions": [],
            }
        )
    )

    monkeypatch.setattr(s, "ORDER", str(order))
    monkeypatch.setattr(s.page, "orca_path", lambda: "orca")
    monkeypatch.setattr(
        s,
        "orca",
        lambda *a: {"visualLayouts": [], "terminals": [], "worktrees": [{"path": str(repo), "agents": []}], "tabs": []},
    )
    monkeypatch.setattr("sys.argv", ["plans_scan.py", "14"])
    s.main()
    out = json.loads(capsys.readouterr().out)
    assert [(u["slug"], u.get("harden_draft")) for u in out["unlisted_active"]] == [("parked-harden", True)]


def make_plan(repo, slug, landed=False):
    d = repo / "_plans" / slug
    d.mkdir(parents=True)
    (d / "manifest.json").write_text("{}")
    if landed:
        (d / "LAND_NOTICE.txt").write_text("LAND NOTICE\nLanding sha: 1234567890abcdef\n")
    return str(d)


def test_a_new_user_gets_a_first_order_from_the_plans_that_exist(tmp_path, monkeypatch, capsys):
    """No Orca, no order file: --init shows the order and changes nothing, --write saves it, and the scan then works."""
    order = tmp_path / "state" / "order.json"
    monkeypatch.setattr(s, "ORDER", str(order))
    monkeypatch.setattr(s.page, "orca_path", lambda: None)
    code = tmp_path / "code"
    late, early = make_plan(code / "shop", "checkout-2026-02-01"), make_plan(code / "blog", "search-2026-01-05")
    make_plan(code / "shop", "old-2025-01-01", landed=True)

    def run(*args):
        monkeypatch.setattr("sys.argv", ["plans_scan.py", *args])
        s.main()
        return json.loads(capsys.readouterr().out)

    with pytest.raises(SystemExit):
        run()
    shown = run("--init", str(code))
    assert not order.exists() and shown["written"] is False
    assert [(p["n"], p["dir"], p["label"]) for p in shown["order"]["waves"][0]["plans"]] == [(1, early, "search"), (2, late, "checkout")]
    assert [d.split()[0] for d in shown["order"]["done"]] == ["old-2025-01-01"]
    run("--init", str(code), "--write")
    saved = order.read_text()
    with pytest.raises(SystemExit):
        run("--init", str(code), "--write")
    assert order.read_text() == saved, "an order that exists is the user's: never written again"
    make_plan(code / "blog", "new-2026-03-01")
    out = run()
    assert out["orca"] is False and [u["slug"] for u in out["unlisted_active"]] == ["new-2026-03-01"]
    assert [(g["n"], g["tab"], g["landed"]) for g in out["listed"]] == [(1, "none", False), (2, "none", False)]


def test_the_main_checkout_wins_over_a_linked_worktree(tmp_path):
    (tmp_path / "b-main" / ".git").mkdir(parents=True)
    want = make_plan(tmp_path / "b-main", "p-2026-01-01")
    make_plan(tmp_path / "a-worktree", "p-2026-01-01")
    assert s.plan_dirs([str(tmp_path)]) == {"p-2026-01-01": want}
