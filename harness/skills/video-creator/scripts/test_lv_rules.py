"""Unit tests of the script rules (pace, numbers, hold) and the fact-check gate. No browser, no audio."""

import json

import lv_rules


def script(*narrations, replace=None):
    S = {"scenes": [{"id": f"s{i}", "narration": n} for i, n in enumerate(narrations, 1)]}
    if replace:
        S["caption_replace"] = replace
    return S


def timing(words_per_scene, length=10.0):
    scenes, t = [], 0.0
    for i, w in enumerate(words_per_scene, 1):
        scenes.append({"id": f"s{i}", "start": t, "end": t + length, "words": w, "wpm": round(w / length * 60)})
        t += length
    return {"duration": t, "scenes": scenes}


def kinds(issues, level="FAIL"):
    return sorted(i["kind"] for i in issues if i["level"] == level)


def test_pace_inside_the_band_passes_and_outside_fails():
    assert kinds(lv_rules.pace_issues({}, timing([23, 23, 23]))) == []  # 138 wpm
    assert kinds(lv_rules.pace_issues({}, timing([30, 30, 30]))) == ["pace"]  # 180 wpm
    assert kinds(lv_rules.pace_issues({}, timing([18, 18, 18]))) == ["pace"]  # 108 wpm


def test_at_most_three_numbers_in_a_scene():
    assert kinds(lv_rules.number_issues(script("It costs 9, 1 and 4."))) == []
    assert kinds(lv_rules.number_issues(script("It costs 9, 1, 4 and 7."))) == ["numbers"]


def test_a_scene_that_shows_more_than_three_numbers_fails(tmp_path):
    (tmp_path / "scenes.html").write_text(
        '<section class="ds-scene" data-scene="s1"><b>9</b> <b>1</b> <b>4</b> <b>9</b></section>'
        '<section class="ds-scene" data-scene="s2"><b>9</b> <b>1</b> <b>4</b> <span data-n="5">7</span></section>'
    )
    issues = lv_rules.screen_number_issues(tmp_path)
    assert [(i["scene"], i["level"], i["kind"]) for i in issues] == [("s2", "FAIL", "numbers")]  # a number shown twice counts once


def test_axis_and_label_text_ranges_and_reveal_steps_follow_the_scene_marks(tmp_path):
    (tmp_path / "scenes.html").write_text(
        # s1: ticks, a timeline year and a context year are marked; a range is one value -> 3 values, passes
        '<section class="ds-scene" data-scene="s1"><div data-num="label">Share in 2032</div><span data-num="axis">0%</span>'
        '<span data-num="axis">25%</span><b>55\u201364%</b><b>10% to 20%</b><b>5.5%</b></section>'
        # s2: a line chart whose steps add 2 values each passes; the scene total stays clear of them
        '<section class="ds-scene" data-scene="s2"><div data-steps><b>15%</b><b data-in="@b">45%</b><b data-in="@b">50%</b>'
        '<b data-in="@c">60%</b></div><b>1</b></section>'
        # s3: one step adds 3 values -> FAIL
        '<section class="ds-scene" data-scene="s3"><div data-steps><i data-in="@b"><b>1</b><b>2</b><b>3</b></i></div></section>'
        # s4: the same marks missing -> the year and ticks count -> FAIL
        '<section class="ds-scene" data-scene="s4"><div>Share in 2032</div><span>0%</span><span>25%</span><b>5.5%</b></section>'
    )
    issues = lv_rules.screen_number_issues(tmp_path)
    assert sorted(i["scene"] for i in issues) == ["s3", "s4"]


def test_a_number_said_twice_fails_in_one_scene_and_across_scenes():
    assert kinds(lv_rules.number_issues(script("5.5 percent, then 5.5 again."))) == ["number-twice"]
    assert kinds(lv_rules.number_issues(script("About 15 percent.", "Still 15 percent."))) == ["number-twice"]
    assert kinds(lv_rules.number_issues(script("1,200 cars.", "Then 1200 again."))) == ["number-twice"]  # one number, two spellings


def test_caption_replace_counts_a_spelled_number():
    S = script("[[a]]Nine euros from coffee.", replace={"Nine euros": "€9"})
    assert lv_rules.said_numbers(S) == {"s1": ["9"]}


def test_hold_needs_three_seconds_plus_one_per_number():
    S, T = script("It is 9 and 1."), timing([20], length=12.0)
    assert kinds(lv_rules.hold_issues(S, T, {"s1": 7.0})) == []  # 5 s held, 5 s needed
    assert kinds(lv_rules.hold_issues(S, T, {"s1": 8.0})) == ["hold"]  # 4 s held
    assert kinds(lv_rules.hold_issues(script("No numbers here."), T, {"s1": 11.9})) == []  # not an infographic


def claims(d, *rows):
    (d / "claims.json").write_text(json.dumps({"claims": list(rows)}))


ROW = {"id": "c1", "scene": "s1", "said": "It is 9.", "source": "report.pdf", "passage": "margin of 9 per session", "verdict": "supported"}


def test_factcheck_blocks_a_missing_table(tmp_path):
    assert kinds(lv_rules.factcheck_issues(tmp_path, script("It is 9."))) == ["factcheck"]


def test_factcheck_passes_a_supported_claim_and_writes_the_table(tmp_path):
    claims(tmp_path, ROW)
    assert lv_rules.cmd_factcheck(tmp_path, script("It is 9."), quiet=True) == []
    assert "Result: PASS" in (tmp_path / "claims.md").read_text()


def test_factcheck_blocks_unsupported_sourceless_and_bare_derived_claims(tmp_path):
    claims(tmp_path, {**ROW, "verdict": "unsupported"}, {**ROW, "id": "c2", "source": ""}, {**ROW, "id": "c3", "verdict": "derived"})
    issues = lv_rules.factcheck_issues(tmp_path, script("It is 9."))
    assert len(issues) == 3 and kinds(issues) == ["factcheck"] * 3


def test_factcheck_blocks_a_number_said_or_shown_with_no_claim(tmp_path):
    claims(tmp_path, ROW)
    assert [i["detail"].split()[0] for i in lv_rules.factcheck_issues(tmp_path, script("It is 9 and 4."))] == ["4"]
    (tmp_path / "scenes.html").write_text('<section data-scene="s1"><h1>€9</h1><p>45%</p></section>')
    assert [i["detail"].split()[0] for i in lv_rules.factcheck_issues(tmp_path, script("It is 9."))] == ["45"]


def test_single_file_player_inlines_every_medium(tmp_path):
    import lv_package

    for f in ("picture-c1.mp4", "voice-en-c1.mp4", "poster.png"):
        (tmp_path / f).write_bytes(b"x")
    data = {"poster": "poster.png", "segments": [{"start": 0, "end": 1, "picture": "picture-c1.mp4", "voices": {"en": "voice-en-c1.mp4"}}]}
    one = lv_package.inline_media(data, tmp_path)
    assert one["poster"].startswith("data:image/png;base64,")
    assert one["segments"][0]["picture"].startswith("data:video/mp4;base64,") and one["segments"][0]["voices"]["en"].startswith("data:video/mp4;")
    assert data["segments"][0]["picture"] == "picture-c1.mp4"  # the index.html copy keeps its file names
    assert "fonts.googleapis" not in (lv_package.HERE / "design/player.html").read_text()  # nothing to fetch in a sandbox


def plot(v, pos, lo=0, hi=45, **kw):
    return {"scene": "s1", "chart": ".ds-linechart", "el": ".ds-pt", "v": [v], "pos": [pos], "min": lo, "max": hi, **kw}


def test_a_chart_point_off_its_scale_fails_and_one_within_two_percent_passes():
    assert kinds(lv_rules.plot_issues([plot(15, 15 / 45)])) == []
    assert kinds(lv_rules.plot_issues([plot(15, 15 / 45 + 0.019)])) == []
    # the v05 driverless chart: 15 drawn at the height of 10 on a 0-45 scale
    assert kinds(lv_rules.plot_issues([plot(15, 10 / 45)])) == ["off-scale"]


def test_a_chart_with_no_scale_or_an_unvalued_mark_fails():
    assert kinds(lv_rules.plot_issues([{"scene": "s1", "chart": ".ds-hbars", "problem": "no data-scale"}])) == ["chart-scale"]
