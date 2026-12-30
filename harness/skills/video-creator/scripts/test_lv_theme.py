"""Theme packs: lookup by name (INV-3), the default rules, the pack format, and an engine folder with no brand in it (INV-5).
The brand used here is made up (acme); the forbidden brand values live in fixtures/brand-inventory.txt."""

import itertools
import json
import re
import subprocess
from pathlib import Path

import pytest

import lv_project
import lv_theme

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent
LEVELS = ["path", "env", "repo", "sibling", "engine"]


def css(tag, extra=""):
    return f'/* Theme "{tag}" (lv-brand: Acme Corp) */\n:root{{--accent:#123456}}\n{extra}'


def make_pack(folder, name="acme", tag=None, settings=None, extra_css=None):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.css").write_text(css(tag or str(folder)))
    if settings is not None:
        (folder / f"{name}.json").write_text(json.dumps(settings))
    if extra_css:
        (folder / extra_css).write_text(".acme-dots{display:flex}\n")
    return folder / f"{name}.css"


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A repo (cwd), an engine with a neutral theme, one sibling skill, and an empty LV_THEMES folder."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    engine = tmp_path / "skills" / "video-creator"
    monkeypatch.setattr(lv_theme, "HERE", engine)
    monkeypatch.setattr(lv_theme, "ENGINE_THEMES", engine / "design" / "themes")
    (engine / "design" / "themes").mkdir(parents=True)
    (engine / "design" / "themes" / "neutral.css").write_text("/* Theme neutral: no brand */\n:root{--accent:#2563eb}\n")
    for v in ("LV_THEMES", "LV_DEFAULT_THEME"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(lv_theme.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setenv("LV_THEMES", str(tmp_path / "env1") + ":" + str(tmp_path / "env2"))
    return {
        "path": tmp_path / "given",
        "env": tmp_path / "env2",
        "repo": repo / ".claude" / "video-themes",
        "sibling": tmp_path / "skills" / "brand-deck" / "assets" / "video-theme",
        "engine": engine / "design" / "themes",
        "tmp": tmp_path,
    }


@pytest.mark.parametrize("present", [c for r in range(len(LEVELS) + 1) for c in itertools.combinations(LEVELS, r)])
def test_inv3_lookup_matrix_first_level_wins_and_a_missing_name_stops(world, present):
    for lv in present:
        make_pack(world[lv], "acme", tag=lv)
    ref = str(world["path"] / "acme.css") if "path" in present else "acme"
    if not present:
        with pytest.raises(SystemExit) as e:
            lv_theme.find("acme")
        msg = str(e.value)
        assert "not found" in msg and "no other theme is used" in msg and "engine design/themes: neutral" in msg, msg  # lists what it found
        return
    found = lv_theme.find(ref)
    winner = [lv for lv in LEVELS if lv in present][0]
    assert f'Theme "{winner}"' in found.css.read_text(), (present, found.css)


def test_inv3_a_named_theme_never_falls_back_to_another(world):
    make_pack(world["repo"], "other")
    make_pack(world["sibling"], "globex")
    with pytest.raises(SystemExit, match="'acme' was not found"):
        lv_theme.find("acme")
    with pytest.raises(SystemExit, match="does not exist"):
        lv_theme.find(str(world["tmp"] / "nope.css"))
    msg = ""
    try:
        lv_theme.find("acme")
    except SystemExit as e:
        msg = str(e)
    assert "other" in msg and "globex" in msg and "neutral" in msg, msg
    lesson = world["tmp"] / "lesson"
    with pytest.raises(SystemExit, match="'acme' was not found"):
        lv_project.cmd_init(lesson, "acme")
    assert not lesson.exists()  # a missing theme leaves no empty lesson folder


def test_the_same_name_twice_in_sibling_skills_stops_with_both_paths(world):
    a = make_pack(world["sibling"], "globex")
    b = make_pack(world["tmp"] / "skills" / "other" / "assets" / "video-theme", "globex")
    with pytest.raises(SystemExit) as e:
        lv_theme.find("globex")
    assert str(a) in str(e.value) and str(b) in str(e.value)


def plugin(world, name):
    return world["tmp"] / "home" / ".claude" / "plugins" / "marketplaces" / name / ".claude" / "video-themes"


def installed(world, *shops):
    f = world["tmp"] / "home" / ".claude" / "plugins" / "installed_plugins.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"version": 2, "plugins": {f"tool@{s}": [] for s in shops}}))


def test_a_theme_of_an_installed_plugin_is_found_but_never_replaces_another(world):
    mine = make_pack(plugin(world, "acme-tools"), "acme")
    make_pack(plugin(world, "acme-tools"), "neutral")
    with pytest.raises(SystemExit, match="'acme' was not found"):  # added, but nothing of it is installed
        lv_theme.find("acme")
    installed(world, "acme-tools", "other-tools")
    assert lv_theme.find("acme").css == mine
    assert lv_theme.find("neutral").css.parent == world["engine"]
    other = make_pack(plugin(world, "other-tools"), "acme")
    with pytest.raises(SystemExit) as e:
        lv_theme.find("acme")
    assert str(mine) in str(e.value) and str(other) in str(e.value)


def test_the_extra_css_of_a_pack_is_never_a_file_from_elsewhere(world):
    (world["tmp"] / "secret.css").write_text("secret")
    make_pack(world["repo"], "acme", settings={"extra_css": "../../../secret.css"})
    with pytest.raises(SystemExit, match="is not beside it"):
        lv_theme.find("acme")
    (world["repo"] / "link.css").symlink_to(world["tmp"] / "secret.css")
    (world["repo"] / "acme.json").write_text('{"extra_css": "link.css"}')
    with pytest.raises(SystemExit, match="is not beside it"):
        lv_theme.find("acme")


def test_a_theme_of_every_repo_is_found_from_a_sibling_skill_by_name(world):
    make_pack(world["sibling"], "globex")
    assert lv_theme.find("globex").level.startswith("sibling")


def test_old_lesson_without_a_theme_stops_and_a_new_project_gets_neutral(world, monkeypatch):
    old = world["tmp"] / "old"
    old.mkdir()
    (old / "script.json").write_text(json.dumps({"title": "t", "scenes": []}))
    with pytest.raises(SystemExit, match="LV_DEFAULT_THEME"):
        lv_theme.choose(old)
    make_pack(world["env"], "acme")
    monkeypatch.setenv("LV_DEFAULT_THEME", "acme")
    assert lv_theme.choose(old).name == "acme"
    monkeypatch.setenv("LV_DEFAULT_THEME", "missing")
    with pytest.raises(SystemExit, match="'missing' was not found"):
        lv_theme.choose(old)
    monkeypatch.delenv("LV_DEFAULT_THEME")
    assert lv_theme.choose(world["tmp"] / "new").name == "neutral"


def test_one_pack_in_the_repo_is_the_default_and_two_stop(world):
    new = world["tmp"] / "new"
    make_pack(world["repo"], "acme")
    assert lv_theme.choose(new).name == "acme"
    make_pack(world["repo"], "beta")
    with pytest.raises(SystemExit, match="2 theme packs .*acme, beta"):
        lv_theme.choose(new)


def test_a_pack_lists_only_its_theme_and_init_selects_it(world):
    make_pack(world["repo"], "acme", settings={"brand": "Acme Corp", "extra_css": "acme-belts.css", "storage_key": "acme-lesson:"}, extra_css="acme-belts.css")
    (world["repo"] / "acme-logo.svg").write_text("<svg/>")
    assert lv_theme.pack_names(world["repo"]) == ["acme"]
    d = world["tmp"] / "lesson"
    lv_project.cmd_init(d)
    S = json.loads((d / "script.json").read_text())
    assert S["theme"] == "acme" and S["brand"] == "Acme Corp", S  # recorded by name
    built = (d / "_ds" / "theme.css").read_text()
    assert built.startswith((ENGINE / "design" / "components.css").read_text()) and built.endswith(".acme-dots{display:flex}\n")
    assert 'window.LV_BRAND="Acme Corp"' in (d / "scenes.html").read_text()
    assert (d / "_ds" / "acme-logo.svg").exists() and (d / "_ds" / "acme-belts.css").exists()
    lv_project.cmd_lang(d, "es")
    assert (d / "es" / "_ds" / "theme.css").read_text() == built  # a language folder uses the same theme
    lv_project.cmd_init(d)  # no --theme: keeps the recorded one
    assert json.loads((d / "script.json").read_text())["theme"] == "acme"


def test_init_records_a_path_only_when_a_path_was_given_and_can_switch(world):
    f = make_pack(world["path"], "acme")
    d = world["tmp"] / "lesson"
    lv_project.cmd_init(d, str(f))
    assert json.loads((d / "script.json").read_text())["theme"] == str(f.resolve())
    lv_project.cmd_init(d)  # the recorded path is found again
    lv_project.cmd_init(d, "neutral")
    S = json.loads((d / "script.json").read_text())
    assert S["theme"] == "neutral" and S["brand"] == "", S
    assert 'window.LV_BRAND=false' not in (d / "scenes.html").read_text()  # scenes.html keeps its own brand line


def test_unknown_settings_stop(world):
    make_pack(world["repo"], "acme", settings={"colour": "x"})
    with pytest.raises(SystemExit, match="unknown setting"):
        lv_theme.find("acme")


def test_inv5_the_engine_folder_holds_no_brand_outside_fixtures():
    forbidden = [x.lower() for x in (HERE / "fixtures" / "brand-inventory.txt").read_text().splitlines() if x and not x.startswith("//")]
    assert len(forbidden) > 10, forbidden  # a known positive: the inventory is not empty
    hits = []
    for f in sorted(ENGINE.rglob("*")):
        rel = f.relative_to(ENGINE)
        if not f.is_file() or "fixtures" in rel.parts or "__pycache__" in rel.parts or f.suffix not in {".py", ".js", ".css", ".html", ".md", ".json", ".sh"}:
            continue
        text = f.read_text().lower()
        hits += [(str(rel), w) for w in forbidden if w in text]
    assert hits == [], hits


def test_inv5_scan_finds_a_planted_brand_word(tmp_path):
    """The scan above would pass on an empty folder: prove its rule matches a planted word."""
    forbidden = [x.lower() for x in (HERE / "fixtures" / "brand-inventory.txt").read_text().splitlines() if x and not x.startswith("//")]
    assert all(w in f"a {w.upper()} rule".lower() for w in forbidden)
    assert re.search("|".join(map(re.escape, forbidden)), f"plant {forbidden[-1].upper()} here".lower())


# ---------------------------------------------------------------- theme new / check / sheet (S04)
import lv_theme_new  # noqa: E402

COMPONENTS = ENGINE / "design" / "components.css"
PAIRS = HERE / "fixtures" / "contrast-pairs.json"
CONTEXTS = {  # selector -> where its text can sit: None = the scene canvas, else the selector of the container that paints under it
    ".ds-card-title": [".ds-card"], ".ds-card-meta": [".ds-card"], ".ds-card-body": [".ds-card"],
    ".ds-idx": [None, ".ds-card"], ".ds-body": [None, ".ds-panel", ".ds-panel.is-good"], ".ds-label": [None, ".ds-panel", ".ds-panel.is-good"],
    ".ds-accent": [None, ".ds-card", ".ds-panel"], ".ds-good": [None], ".ds-info": [None], ".ds-dim": [None, ".ds-card"],  # a colour word sits on the canvas; accent and dim also in a card
}
LAYOUT_OF = [("ds-card", "cards"), ("ds-idx", "cards and steps"), ("ds-step", "steps"), ("ds-panel", "before-after"), ("ds-vs", "before-after"), ("ds-tag", "tags"),
             ("ds-prompt", "prompt"), ("ds-who", "prompt"), ("ds-quote", "quote"), ("ds-cite", "quote"), ("ds-num", "bars"), ("ds-label", "bars"), ("ds-sub", "bars"),
             ("ds-stat", "stat"), ("ds-chapter", "chapter"), ("ds-credit", "figure"), ("ds-statement", "statement"), ("ds-cap", "chrome"), ("ds-brand", "chrome")]


def css_rules(text):
    rules = {}
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", text, flags=re.S)):
        for s in sel.split(","):
            rules.setdefault(" ".join(s.split()), {}).update({k.strip(): v.strip() for k, v in (d.split(":", 1) for d in body.split(";") if ":" in d)})
    return rules


def alts(v, dmap):
    """var(--a,var(--b)) -> ['a','b']; a token the dark scene redefines is replaced by its dark value."""
    v = v.strip().lower()
    m = re.fullmatch(r"var\(--([\w-]+)(?:\s*,\s*(.*))?\)", v)
    if not m:
        return [v]
    out = list(dmap.get(m.group(1), [m.group(1)])) + (alts(m.group(2), dmap) if m.group(2) else [])
    return list(dict.fromkeys(out))


def inventory(css_text):
    """Every (selector, context, mode, text colour, background) that components.css makes, read from the CSS without a browser."""
    rules = css_rules(css_text)
    tok = lv_theme_new.tokens_of(NEUTRAL_TEXT)
    dark_rule = rules[".ds-scene.is-dark"]
    dmaps = {False: {}, True: {k[2:]: alts(v, {}) for k, v in dark_rule.items() if k.startswith("--")}}
    canvas = {False: ["bg"], True: alts(dark_rule["background"], {})}
    rows = []
    for sel, d in rules.items():
        simple = re.fullmatch(r"(\.[\w-]+)+", sel) or re.fullmatch(r"(\.[\w-]+)+ (\.[\w-]+)+", sel) and sel.split()[-1] not in rules
        shows_text = {"color", "font-size"} & set(d) or "gradient" in d.get("background", "")  # a highlighter sits under text
        if not (simple or sel == ".ds-cap>span") or not shows_text or sel.startswith(".ds-scene"):
            continue
        for ctx in CONTEXTS.get(sel, [None]):
            for dark in (False, True):
                dmap = dmaps[dark]

                def get(s, prop):
                    r = {**rules.get(s, {})}
                    if dark:
                        r.update(rules.get(".is-dark " + s, {}))
                    return r.get(prop)

                own_bg = get(sel, "background") or get(sel, "background-image")
                gradient = own_bg and "gradient" in own_bg
                if sel == ".ds-mark" and dark:
                    own_bg = rules[".is-dark .ds-mark"]["background-image"]
                under = [canvas[dark]]
                if ctx and get(ctx, "background") and "gradient" not in get(ctx, "background"):
                    under = [alts(get(ctx, "background"), dmap)]
                if own_bg and gradient:
                    cols = re.findall(r"var\(--[\w-]+(?:,(?:[^()]|\([^()]*\))*)?\)|#[0-9a-f]{3,8}", own_bg)
                    under += [alts(c, dmap) for c in dict.fromkeys(cols)]
                elif own_bg:
                    under = [alts(own_bg, dmap)]
                fg = alts(d["color"], dmap) if "color" in d else alts((get(ctx, "color") if ctx else None) or "var(--ink)", dmap)
                size = d.get("font-size") or (get(ctx, "font-size") if ctx else None) or "var(--t-body)"
                px = int(tok[size[6:-1]][:-2]) if size.startswith("var(--") else int(size[:-2])
                weight = int(d.get("font-weight", "400")) if d.get("font-weight", "400").isdigit() else 400
                for bg in under:
                    rows.append({"selector": sel, "context": ctx or "canvas", "mode": "dark" if dark else "light", "fg": "?".join(fg), "bg": "?".join(bg),
                                 "large": px >= 24 or (px >= 18.66 and weight >= 700)})
    uniq = {(r["selector"], r["mode"], r["fg"], r["bg"]): r for r in rows}
    return list(uniq.values())


NEUTRAL_TEXT = (ENGINE / "design" / "themes" / "neutral.css").read_text()


def key(r):
    return (r["selector"], r["mode"], r["fg"], r["bg"])


def missing_from_fixture(rows):
    have = {key(r) for r in rows}
    return [key(r) for r in inventory(COMPONENTS.read_text()) if key(r) not in have]


def new_pack(tmp_path, name="acme"):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    return lv_theme_new.cmd_new(name, str(repo))


def test_s04_new_pack_passes_check_and_the_check_covers_every_fixture_pair(tmp_path):
    css = new_pack(tmp_path)
    assert (css.parent / "acme.json").is_file() and css.parent == tmp_path / "repo" / ".claude" / "video-themes"
    toks = lv_theme_new.tokens_of(css.read_text())
    assert all(f"--{t}:" in line and "/*" in line for t in toks for line in css.read_text().splitlines() if line.strip().startswith(f"--{t}:"))  # every token has a note
    faults, n = lv_theme_new.check(str(css))
    rows = json.loads(PAIRS.read_text())
    assert faults == [] and n == len(rows) > 40
    for sel, mode in ((".ds-idx", "dark"), (".ds-panel.is-good", "dark"), (".ds-body", "dark")):  # the two known failing pairs of the old neutral pack are in it
        assert any(r["mode"] == mode and (r["selector"] == sel or r["context"] == sel) for r in rows), (sel, mode)
    low = [x for r, x in lv_theme_new.pair_ratios(toks, rows) if x is None or x < lv_theme_new.threshold(r)]
    assert low == []
    assert lv_theme_new.required_tokens() == sorted(t for t in toks if t in lv_theme_new.required_tokens())  # neutral carries every required token


def test_s04_the_old_neutral_failures_are_found_when_the_fix_tokens_are_removed(tmp_path):
    """A known positive for the two dark pairs: without the neutral-only fix tokens the same check fails on exactly them."""
    css = new_pack(tmp_path)
    text = re.sub(r"--(idx-fg-dark|good-soft-dark):[^;]*;", "", css.read_text())
    css.write_text(text)
    faults, _ = lv_theme_new.check(str(css))
    assert any(".ds-idx" in f and "dark" in f for f in faults) and any(".ds-panel.is-good" in f or "good-soft" in f for f in faults), faults


def test_s04_every_text_pair_of_components_css_is_in_the_fixture():
    rows = json.loads(PAIRS.read_text())
    assert len(inventory(COMPONENTS.read_text())) > 40 and missing_from_fixture(rows) == []


@pytest.mark.parametrize("selector", [".ds-card-body", ".ds-card-title"])
def test_s04_a_fixture_without_a_text_row_is_caught(selector):
    rows = [r for r in json.loads(PAIRS.read_text()) if r["selector"] != selector]
    assert {k[0] for k in missing_from_fixture(rows)} == {selector}


def test_s04_a_heading_that_passes_on_the_canvas_but_fails_on_the_mark_highlight_fails(tmp_path):
    css = new_pack(tmp_path)
    css.write_text(css.read_text().replace("--accent-soft:#dbeafe", "--accent-soft:#1f2937"))
    faults, _ = lv_theme_new.check(str(css))
    assert faults and all(".ds-mark" in f for f in faults) and any("accent-soft" in f for f in faults), faults


def test_s04_the_check_fails_on_a_token_a_pair_and_assets(tmp_path):
    base = new_pack(tmp_path).read_text()
    pack = css = tmp_path / "repo" / ".claude" / "video-themes" / "acme.css"
    css.write_text(re.sub(r"--muted:[^;]*;", "", base))
    assert any(f.startswith("missing token --muted") for f in lv_theme_new.check(str(css))[0])
    css.write_text(base.replace("--ink-2:#4b5563", "--ink-2:#eeeeee"))
    assert any("contrast" in f and "ink-2" in f for f in lv_theme_new.check(str(css))[0])
    css.write_text(base + "\n.x{background:url(acme-logo.svg)}\n")
    assert any("acme-logo.svg" in f and "not beside" in f for f in lv_theme_new.check(str(css))[0])
    (pack.parent / "logo.svg").write_text("<svg/>")
    css.write_text(base + "\n.x{background:url(logo.svg)}\n")
    assert any("logo.svg" in f and "not named acme-*" in f for f in lv_theme_new.check(str(css))[0])
    (pack.parent / "acme-logo.svg").write_text("<svg/>")
    css.write_text(base + "\n.x{background:url(acme-logo.svg)}\n")
    assert lv_theme_new.check(str(css))[0] == []  # the allow control: the same asset, named right and present
    css.with_suffix(".json").write_text('{"colour": 1}')
    assert any(f.startswith("settings:") for f in lv_theme_new.check(str(css))[0])


def test_s04_new_refuses_to_overwrite_a_pack(tmp_path):
    css = new_pack(tmp_path)
    before = css.read_text()
    with pytest.raises(SystemExit, match="already exists"):
        new_pack(tmp_path)
    assert css.read_text() == before


def test_s04_theme_sheet_has_one_still_per_layout(tmp_path, admission):
    """Drives Chromium, so it needs the engine venv: a developer-machine test (the admission fixture skips it elsewhere)."""
    from lv_admission import VENV_PYTHON

    css = new_pack(tmp_path)
    out = tmp_path / "sheet.png"
    proc = admission.run([str(VENV_PYTHON), str(HERE / "lv.py"), "theme", "sheet", str(css), "--out", str(out)])
    assert proc.returncode == 0 and out.stat().st_size > 20000, (proc.stdout, proc.stderr)
    assert f"{len(lv_theme_new.LAYOUTS)} layouts" in proc.stdout
