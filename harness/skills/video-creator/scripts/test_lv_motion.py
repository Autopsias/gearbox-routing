"""The motion check (LV.motion in design/runtime.js) on small hand-made scenes, in Chromium through the video venv.

A car that moves against its front, a car that drives through a charger on its own layer, a car a box cuts off inside the frame,
and a bar label shown alone must each FAIL;
the same scene built the right way (front set, nearer layer, label with its bar) must pass. Without the venv the file skips (CI).
"""

import json
import subprocess
from pathlib import Path

import pytest

from lv_admission import VENV_PYTHON

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parent / "design" / "runtime.js"

PAGE = """<!doctype html><html><body style="margin:0;width:1920px;height:1080px">
<div class="ds-scene" data-scene="a" style="position:absolute;inset:0">
  <svg width="1600" height="200" style="position:absolute;left:100px;top:700px;overflow:{ov}">
    <g data-solid="charger" data-depth="0"><rect x="900" y="40" width="60" height="140" fill="#333"/></g>
    <g {car} data-path="+0 0; +4 1400"><rect x="0" y="80" width="220" height="90" fill="#e60"/></g>
  </svg>
  <div class="ds-barcol" style="position:absolute;left:100px;top:100px">
    <div class="ds-bar" style="height:200px;width:80px;background:#e60" data-anim="grow" data-in="+{bar}"></div>
    <div class="ds-label" data-anim="fade" data-in="+0.1">Energy</div>
  </div>
</div>
<script>window.TIMING={duration:6,scenes:[{id:"a",start:0,end:6,cues:{}}],captions:[]};window.LV_BRAND=false</script>
<script src="RUNTIME"></script></body></html>"""

PROBE = """
import json, sys
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={"width": 1920, "height": 1080})
    pg.goto(sys.argv[1]); pg.wait_for_function("window.LV")
    print(json.dumps(pg.evaluate("LV.motion()"))); b.close()
"""


def motion(tmp_path, car, bar, ov="visible"):
    page = tmp_path / f"scenes-{abs(hash((car, bar, ov)))}.html"
    page.write_text(PAGE.replace("{ov}", ov).replace("{car}", car).replace("{bar}", bar).replace("RUNTIME", RUNTIME.as_uri()))
    out = subprocess.run([str(VENV_PYTHON), "-c", PROBE, page.as_uri()], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-1500:]
    return {i["kind"] for i in json.loads(out.stdout)}


pytestmark = pytest.mark.skipif(not Path(VENV_PYTHON).exists(), reason="video venv not installed")


def test_motion_catches_a_car_with_no_front_a_pass_through_and_a_lone_label(tmp_path):
    kinds = motion(tmp_path, car='data-depth="0"', bar="3")
    assert {"mover-no-face", "passes-through", "half-built"} <= kinds, kinds


def test_motion_passes_the_same_scene_built_right(tmp_path):
    kinds = motion(tmp_path, car='data-face="right" data-depth="1"', bar="0.1")
    assert kinds <= {"static-tail"}, kinds


TURN = """
import json, sys
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={"width": 1920, "height": 1080})
    pg.goto(sys.argv[1]); pg.wait_for_function("window.LV")
    car = "document.querySelector('[data-path]').style.transform"
    out = []
    for t in (1, 3.5, 5.9):
        pg.evaluate(f"setT({t})"); out.append(pg.evaluate(car))
    print(json.dumps(out)); b.close()
"""


def test_a_parked_car_keeps_its_drawn_front_then_turns_when_it_drives_back(tmp_path):
    page = tmp_path / "turn.html"
    html = PAGE.replace('data-path="+0 0; +4 1400"', 'data-path="+0 1000; +3 1000; +5 200"').replace("{car}", 'data-face="right"')
    page.write_text(html.replace("{ov}", "visible").replace("{bar}", "0.1").replace("RUNTIME", RUNTIME.as_uri()))
    out = subprocess.run([str(VENV_PYTHON), "-c", TURN, page.as_uri()], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-1500:]
    parked, driving, stopped = json.loads(out.stdout)
    assert parked.endswith("scaleX(1)") and driving.endswith("scaleX(-1)") and stopped.endswith("scaleX(-1)"), (parked, driving, stopped)


def test_motion_catches_a_car_cut_off_by_a_box_inside_the_frame(tmp_path):
    kinds = motion(tmp_path, car='data-face="right" data-depth="1"', bar="0.1", ov="hidden")
    assert "clipped-mover" in kinds, kinds
