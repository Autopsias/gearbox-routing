"""Tests for the Run Board upgrades: COS morning brief, plan goals & in-page viewer,
project requirement prioritisation & tab launch, and follow-up horizons / recurring separation."""
import http.client
import json
import sys
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / "fleet")]

import _chrome_harness as chrome_harness  # noqa: E402
import board_server  # noqa: E402
import cos_brief  # noqa: E402
import followup  # noqa: E402
import followup_view  # noqa: E402
import project_priorities as prio  # noqa: E402
import today  # noqa: E402

CHROME = chrome_harness.find_chrome()

SAMPLE_COS = """<!doctype html><html><head>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'">
<title>COS brief 2026-12-30-run507</title></head><body>
<h1>Morning brief — 2026-12-30-run507</h1>
<h2>Banner</h2><p>OUTCOME CONTRACT: PASS — enumerated 37</p>
<h2>TL;DR</h2>
<ul>
<li>9 thread(s) need you; 12 worth your eyes; 14 would archive — out of 37 enumerated.</li>
<li>6 candidate(s) staged for the host's next batched question.</li>
<li>2 reply draft(s) written.</li>
</ul>
<h2>NEEDS YOU</h2>
<ul>
<li><b>not-his-move</b> · P3 · Noise item</li>
<li><b>owner-decision</b> · P1 · Approve the text for the trade fair.</li>
<li><b>owner-decision</b> · P2 · Answer the supplier before 31 Dec.</li>
</ul>
</body></html>"""


def test_cos_brief_parses_summary_and_strips_csp_meta(tmp_path):
    p = tmp_path / "_briefing_morning_2026-12-30-run507.html"
    p.write_text(SAMPLE_COS, encoding="utf-8")
    s = cos_brief.summary(tmp_path)
    assert s is not None
    assert s["date"] == "2026-12-30" and s["run"] == "run 507" and s["status"] == "pass"
    assert s["counts"] == {"need_you": 9, "worth_eyes": 12, "would_archive": 14, "staged": 6, "drafts": 2}
    assert s["highlights"] == [
        "Approve the text for the trade fair.",
        "Answer the supplier before 31 Dec.",
    ]
    raw = cos_brief.view_html(tmp_path).decode("utf-8")
    assert "Content-Security-Policy" not in raw and "--accent" not in raw or "#0F766E" in raw
    # Stale brief (> 7 days old) returns None
    assert cos_brief.summary(tmp_path, now=p.stat().st_mtime + cos_brief.MAX_AGE_S + 10) is None


def test_the_folder_of_the_morning_brief_comes_from_the_config(tmp_path):
    config = tmp_path / "fleet.config.json"
    assert cos_brief.folder_of(config) is None and cos_brief.summary(None) is None and cos_brief.view_html(None) is None
    config.write_text('{"morning_brief": "%s"}' % tmp_path, encoding="utf-8")
    assert cos_brief.folder_of(config) == tmp_path
    config.write_text('{"repos": []}', encoding="utf-8")
    assert cos_brief.folder_of(config) is None


def test_project_priorities_toggle_persists_and_validates(tmp_path):
    store = tmp_path / "priorities.json"
    on, err = prio.toggle("upstream-email-pilot", "R12", short="Show owed replies", path=store)
    assert on is True and err is None
    assert "R12" in prio.for_project("upstream-email-pilot", path=store)
    # Toggle off
    on, err = prio.toggle("upstream-email-pilot", "R12", path=store)
    assert on is False and err is None
    assert prio.for_project("upstream-email-pilot", path=store) == {}
    # Reject traversal / bad ids
    assert prio.toggle("../bad", "R1", path=store)[1] is not None
    assert prio.toggle("valid-proj", "rm -rf /", path=store)[1] is not None


def test_plan_goal_reads_spec_subtitle(tmp_path):
    folder = tmp_path / "my-plan"
    folder.mkdir()
    (folder / "spec.json").write_text(json.dumps({
        "title": "My Plan",
        "subtitle": "Make the dashboard show simple plan goals and open plans right inside the page."
    }), encoding="utf-8")
    goal = today.plan_goal(folder, {})
    assert "simple plan goals" in goal


def test_view_routes_and_prioritize_endpoint(tmp_path):
    cos_dir = tmp_path / "cos"
    cos_dir.mkdir()
    (cos_dir / "_briefing_morning_2026-12-30-run507.html").write_text(SAMPLE_COS, encoding="utf-8")
    plan_html = tmp_path / "PLAN.html"
    plan_html.write_text("<html><body><h1>Test Plan</h1></body></html>", encoding="utf-8")
    doc_md = tmp_path / "SPEC.md"
    doc_md.write_text("# My Spec\nHello.", encoding="utf-8")
    proto_html = tmp_path / "proto.html"
    proto_html.write_text("<html><body><script>1</script></body></html>", encoding="utf-8")
    diag_svg = tmp_path / "diag.svg"
    diag_svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>", encoding="utf-8")
    doc_pdf = tmp_path / "brief.pdf"
    doc_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    proj_files = {
        0: (doc_md, "text/plain; charset=utf-8", "markdown"),
        1: (proto_html, "text/html; charset=utf-8", "iframe"),
        2: (diag_svg, "image/svg+xml", "image"),
        3: (doc_pdf, "application/pdf", "pdf"),
    }

    class StubBoard(board_server.Board):
        def __init__(self):
            self.token = "tok123"
            self.today = SimpleNamespace(cos_dir=cos_dir, plan_pages={("gearbox", "p1"): plan_html})
            self.starts = SimpleNamespace()
            self.projects = SimpleNamespace(
                page=lambda p: None,
                view_file=lambda a, i: proj_files.get(i) if a == "demo" else None,
                plan_page=lambda a, n: plan_html if (a, n) == ("demo", "p1") else None,
                prioritize=lambda body: (True, None) if body.get("req") == "R1" else (False, "bad req"),
                start_req=lambda body, starts: None if body.get("req") == "R1" else "bad req",
            )

    srv = board_server.Server(("127.0.0.1", 0), board_server.Handler)
    srv.board = StubBoard()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        def get(path):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
            r = c.getresponse()
            return r.status, r.read(), r.headers

        st, body, hdr = get("/view/cos/latest")
        csp = hdr["Content-Security-Policy"]
        assert st == 200 and b"Morning brief" in body and hdr["X-Frame-Options"] == "SAMEORIGIN"
        assert "sandbox;" in csp and "allow-scripts" not in csp and "allow-same-origin" not in csp

        st, body, hdr = get("/view/plan/gearbox/p1")
        csp = hdr["Content-Security-Policy"]
        assert st == 200 and b"Test Plan" in body and hdr["X-Frame-Options"] == "SAMEORIGIN"
        assert "sandbox allow-scripts;" in csp and "allow-same-origin" not in csp and "connect-src 'none'" in csp

        st, body, hdr = get("/view/project/demo/0")
        assert st == 200 and b"# My Spec" in body and hdr["X-Frame-Options"] == "SAMEORIGIN"

        st, _, hdr = get("/view/project/demo/1")
        csp = hdr["Content-Security-Policy"]
        assert st == 200 and "sandbox allow-scripts;" in csp and "allow-same-origin" not in csp and "connect-src 'none'" in csp

        st, _, hdr = get("/view/project/demo/2")
        csp = hdr["Content-Security-Policy"]
        assert st == 200 and hdr["Content-Type"] == "image/svg+xml"
        assert "sandbox;" in csp and "allow-scripts" not in csp and "allow-same-origin" not in csp

        st, _, hdr = get("/view/project/demo/3")
        csp = hdr["Content-Security-Policy"]
        assert st == 200 and hdr["Content-Type"] == "application/pdf" and hdr["X-Content-Type-Options"] == "nosniff"
        assert "sandbox" not in csp and "frame-ancestors 'self'" in csp

        assert get("/view/plan/gearbox/../../etc/passwd")[0] == 404
        assert get("/view/project/demo/99")[0] == 404

        viewer_js = (HERE / "viewer.js").read_text(encoding="utf-8")
        assert "allow-same-origin" not in viewer_js
        assert viewer_js.index('setAttribute("sandbox"') < viewer_js.index("frame.src = opts.url")

        def post(path, payload):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("POST", path, json.dumps(payload), {
                "Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}",
                "Content-Type": "application/json", "X-Board-Token": "tok123",
            })
            r = c.getresponse()
            return r.status, json.loads(r.read())

        assert post("/prioritize", {"project": "demo", "req": "R1"}) == (200, {"prioritized": True})
        assert post("/prioritize", {"project": "demo", "req": "bad"})[0] == 409
        assert post("/start-req", {"project": "demo", "req": "R1"}) == (200, {})
        assert post("/start-req", {"project": "demo", "req": "bad"})[0] == 409
    finally:
        srv.shutdown()
        srv.server_close()


def _render_sample_plan(tmp_path):
    pb_scripts = HERE.parent.parent / "skills" / "plan-builder" / "scripts"
    sys.path.insert(0, str(pb_scripts))
    import build_plan  # noqa: E402

    spec = {
        "title": "Sandbox check plan",
        "subtitle": "Verify plan pages work inside opaque-origin sandbox frames.",
        "plan_schema_version": 8,
        "created": "2026-12-31",
        "categories": [{"key": "core", "label": "Core"}],
        "items": [
            {"id": "it-1", "title": "First item", "category": "core", "status": "done", "touches": ["a.py"]},
            {"id": "it-2", "title": "Second item", "category": "core", "status": "todo", "touches": ["b.py"]},
        ],
        "sessions": [
            {"id": "s01", "title": "First step", "task_class": "standard_build", "items": ["it-1"], "status": "done",
             "prompt": "do first", "dispatch": {"subagent_type": None, "depends_on": []}},
            {"id": "s02", "title": "Second step", "task_class": "standard_build", "items": ["it-2"], "status": "todo",
             "prompt": "do second", "dispatch": {"subagent_type": None, "depends_on": ["s01"]}},
        ],
        "infographic": {"type": "phase-journey", "phases": [{"id": "p1", "label": "P1", "items": ["it-1", "it-2"]}]},
    }
    out_dir = tmp_path / "plan_out"
    out_dir.mkdir()
    html = build_plan.render_html(spec, out_dir)
    out = out_dir / "PLAN.html"
    out.write_text(html, encoding="utf-8")
    return out


def _chrome_dom(tmp_path, url, wait_for):
    cmd = [CHROME] + chrome_harness._flags(tmp_path / "chrome-prof", False) + ["--window-size=1280,900", "--dump-dom", url]
    return chrome_harness._run(cmd, lambda b: wait_for.encode() in b, timeout=45)


def _make_sandbox_board(tmp_path, picks):
    cos_dir = tmp_path / "cos"
    cos_dir.mkdir()
    cos_html = SAMPLE_COS.replace("</body>", '<script>document.documentElement.setAttribute("data-cos-ran","1");</script></body>')
    (cos_dir / "_briefing_morning_2026-12-30-run507.html").write_text(cos_html, encoding="utf-8")

    attack_html = tmp_path / "attack.html"
    attack_html.write_text(
        "<!doctype html><html><body><script>"
        "(async function(){"
        "var out={origin:window.origin,parent:false,root:false,pick:false};"
        "try{if(window.parent!==window&&window.parent.document.querySelector('meta[name=board-token]'))out.parent=true;}catch(e){}"
        "try{var r=await fetch('/');if(r.ok&&(await r.text()).indexOf('board-token')>=0)out.root=true;}catch(e){}"
        "try{var p=await fetch('/pick',{method:'POST',headers:{'Content-Type':'application/json','X-Board-Token':'tok123'},body:JSON.stringify({card:'c1',key:'A1'})});if(p.ok)out.pick=true;}catch(e){}"
        "document.documentElement.setAttribute('data-attack',JSON.stringify(out));"
        "})();</script></body></html>",
        encoding="utf-8",
    )
    attack_svg = tmp_path / "attack.svg"
    attack_svg.write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'><script>document.documentElement.setAttribute('data-svg-ran','1');</script><rect width='10' height='10'/></svg>",
        encoding="utf-8",
    )
    plan_html = _render_sample_plan(tmp_path)
    probe_plan = tmp_path / "PLAN-probe.html"
    probe_plan.write_text(
        plan_html.read_text(encoding="utf-8").replace(
            "<head>",
            "<head><script>window.__errs=[];window.addEventListener('error',function(e){window.__errs.push(e.message);});</script>",
            1,
        ).replace(
            "</body>",
            "<script>addEventListener('load',function(){setTimeout(function(){"
            "var allBefore=Array.from(document.querySelectorAll('article.item')).filter(function(el){return getComputedStyle(el).display!=='none';}).length;"
            "var chip=document.querySelector('#status-filters .stat[data-filter=\"done\"]');"
            "if(chip)chip.click();"
            "var afterDone=Array.from(document.querySelectorAll('article.item')).filter(function(el){return getComputedStyle(el).display!=='none';}).length;"
            "var toggle=document.getElementById('theme-toggle');"
            "if(toggle)toggle.click();"
            "document.documentElement.setAttribute('data-plan',JSON.stringify({"
            "origin:window.origin,"
            "cntAll:(document.getElementById('cnt-all')||{}).textContent,"
            "cntTodo:(document.getElementById('cnt-todo')||{}).textContent,"
            "scntTodo:(document.getElementById('scnt-todo')||{}).textContent,"
            "allBefore:allBefore,afterDone:afterDone,"
            "theme:document.documentElement.getAttribute('data-theme'),"
            "errs:window.__errs}));"
            "},150);});</script></body>",
        ),
        encoding="utf-8",
    )

    class StubBoard(board_server.Board):
        def __init__(self):
            self.token = "tok123"
            self.today = SimpleNamespace(cos_dir=cos_dir, plan_pages={("gearbox", "demo-plan"): probe_plan}, picks=None)
            self.starts = SimpleNamespace()
            self.projects = SimpleNamespace(
                page=lambda p: None,
                item=lambda cid: None,
                view_file=lambda a, i: {
                    0: (attack_html, "text/html; charset=utf-8", "iframe"),
                    1: (attack_svg, "image/svg+xml", "image"),
                }.get(i) if a == "demo" else None,
                plan_page=lambda a, n: probe_plan if (a, n) == ("demo", "demo-plan") else None,
            )

        def pick(self, body):
            picks.append(body)
            return None

        def count(self):
            pass

        def today_state(self):
            return {"cards": [], "waiting": 0, "plans": [], "directions": [], "tabs": [], "jobs": [], "starts": {}, "repairs": [],
                    "coordinator": None, "read_at": 1.0, "now": 1.0, "server": "tok123", "problem": None, "boss": {"mode": "off", "live": True, "talk": []}}

    return StubBoard()


@pytest.mark.skipif(not CHROME, reason="needs Chrome")
def test_view_sandbox_blocks_planted_attack_and_keeps_plan_working(tmp_path):
    picks = []
    srv = board_server.Server(("127.0.0.1", 0), board_server.Handler)
    srv.board = _make_sandbox_board(tmp_path, picks)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        # 1. Direct visit to planted HTML attack: opaque origin, cannot read / or POST /pick
        dom = _chrome_dom(tmp_path / "p1", f"{base}/view/project/demo/0", "data-attack=")
        raw = dom.split('data-attack="', 1)[1].split('"', 1)[0].replace("&quot;", '"')
        assert json.loads(raw) == {"origin": "null", "parent": False, "root": False, "pick": False}
        assert picks == []

        # 2. Direct visit to COS brief & SVG: empty sandbox blocks scripts completely
        cos_dom = _chrome_dom(tmp_path / "p2", f"{base}/view/cos/latest", "Morning brief")
        assert 'data-cos-ran="1"' not in cos_dom
        svg_dom = _chrome_dom(tmp_path / "p3", f"{base}/view/project/demo/1", "<rect")
        assert 'data-svg-ran="1"' not in svg_dom

        # 3. Real PLAN.html inside opaque sandbox origin still initializes counters, filters & theme toggle with zero errors
        plan_dom = _chrome_dom(tmp_path / "p4", f"{base}/view/plan/gearbox/demo-plan", "data-plan=")
        praw = plan_dom.split('data-plan="', 1)[1].split('"', 1)[0].replace("&quot;", '"')
        pres = json.loads(praw)
        assert pres == {
            "origin": "null", "cntAll": "2", "cntTodo": "2", "scntTodo": "2",
            "allBefore": 2, "afterDone": 0, "theme": "light", "errs": [],
        }

        # 4. In-page viewer.js drawer enforces sandbox="allow-scripts" (never allow-same-origin), "" for COS, <object> for PDF
        p5 = tmp_path / "p5"
        p5.mkdir()
        viewer_check = chrome_harness.interact(
            CHROME, p5, HERE / "today.html",
            "return JSON.stringify((function(){"
            "var s=d.createElement('script');s.textContent=" + json.dumps((HERE / "viewer.js").read_text(encoding="utf-8")) + ";d.head.append(s);"
            "w.viewer.open({url:'" + base + "/view/project/demo/0',media:'iframe',sandbox:'allow-scripts allow-same-origin'});"
            "var f1=d.querySelector('.drawer-frame').getAttribute('sandbox');"
            "w.viewer.open({url:'" + base + "/view/cos/latest',media:'iframe',sandbox:''});"
            "var f2=d.querySelector('.drawer-frame').getAttribute('sandbox');"
            "w.viewer.open({url:'about:blank',media:'pdf'});"
            "var pdfTag=d.querySelector('.drawer-frame').tagName;"
            "return {f1:f1,f2:f2,pdfTag:pdfTag};})());",
        )
        assert json.loads(viewer_check) == {"f1": "allow-scripts", "f2": "", "pdfTag": "OBJECT"}
        assert picks == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_followup_cadence_and_horizon_grouping():
    ref = datetime(2026, 12, 30, 12, 0)
    rec_explicit = {"id": "a1b2c3", "status": "open", "due": "2027-01-04", "title": "Check X", "check": "run x", "recurring": "weekly"}
    rec_rebooked = {"id": "b2c3d4", "status": "open", "due": "2027-01-05", "title": "Check Y", "check": "Re-booked from 111111. run y"}
    oneoff_future = {"id": "c3d4e5", "status": "open", "due": "2027-01-20", "title": "Post-deploy check", "check": "verify deploy", "waits_for": "deploy"}
    oneoff_today = {"id": "d4e5f6", "status": "open", "due": "2026-12-30", "title": "Today check", "check": "run today", "waits_for": "night run"}

    assert followup.cadence_of(rec_explicit) == "Weekly"
    assert followup.cadence_of(rec_rebooked) == "Re-booked"
    assert followup.cadence_of(oneoff_future) == ""

    assert followup_view.date_badge(oneoff_today, ref)[0] == "today"
    bucket, _, lbl, sub = followup_view.date_badge(oneoff_future, ref)
    assert bucket == "later_month" and "In 21 days" in lbl and "no action today" in sub

    reasons = followup_view.review_reasons([rec_rebooked, oneoff_future], ref)
    assert "b2c3d4" in reasons and "c3d4e5" not in reasons
