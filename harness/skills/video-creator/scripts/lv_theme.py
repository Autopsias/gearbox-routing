"""Theme packs: find a theme by name and read its settings.

A pack is <name>.css (tokens; the first comment may say "(lv-brand: Name)"), an optional <name>.json with settings, and asset
files <name>-* beside it. A CSS file that a settings file names as its extra_css is an asset of that pack, not a theme.
"""

import json
import os
import re
import subprocess
from pathlib import Path

from lv_common import HERE

ENGINE_THEMES = HERE / "design" / "themes"
PLAYER_COLORS = {  # the review player's palette when the pack gives none (the neutral look)
    "light": {"bg": "#ffffff", "ink": "#111827", "muted": "#6b7280", "accent": "#2563eb", "line": "#e5e7eb"},
    "dark": {"bg": "#111827", "ink": "#f9fafb", "muted": "#9ca3af", "accent": "#60a5fa", "line": "#374151"},
}
KEYS = {"player_colors", "brand", "kicker_prefix", "kicker_fields", "storage_key", "lessons_global", "media_root", "media_env", "extra_css", "studio"}
DEFAULTS = {"brand": None, "kicker_prefix": "", "kicker_fields": [], "storage_key": "lv-lesson:", "lessons_global": "LV_LESSONS",
            "media_root": None, "media_env": None, "extra_css": None, "player_colors": {}, "studio": {}}


def settings_of(css):
    f = css.with_suffix(".json")
    if not f.is_file():
        return dict(DEFAULTS)
    try:
        s = json.loads(f.read_text())
    except ValueError as e:
        raise SystemExit(f"{f} is not valid JSON: {e}")
    if not isinstance(s, dict) or set(s) - KEYS:
        raise SystemExit(f"{f}: unknown setting(s) {sorted(set(s) - KEYS) if isinstance(s, dict) else s}; allowed: {', '.join(sorted(KEYS))}")
    extra = css.parent / s["extra_css"] if s.get("extra_css") else None
    if extra and not (extra.is_file() and extra.resolve().parent == css.parent.resolve()):  # its text goes into the page: never a file from elsewhere
        raise SystemExit(f"{f}: extra_css '{s['extra_css']}' is not beside it")
    return {**DEFAULTS, **s}


def player_vars(settings):
    """The CSS variable text of the review player for light and dark, from the pack's player_colors over the neutral palette."""
    out = {}
    for mode, base in PLAYER_COLORS.items():
        c = {**base, **settings["player_colors"].get(mode, {})}
        out[mode.upper()] = "".join(f"--{k}:{c[k]};" for k in ("bg", "ink", "muted", "accent", "line"))
    return out


def pack_names(folder):
    """Theme names in a folder: every .css except the ones a settings file names as its extra CSS."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    extras = {settings_of(j.with_suffix(".css")).get("extra_css") for j in folder.glob("*.json") if j.with_suffix(".css").is_file()}
    return sorted(p.stem for p in folder.glob("*.css") if p.name not in extras)


def git_top():
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None


def plugin_packs():
    """The theme folders beside the plugins that the user installed. Those plugins already run code here; a marketplace that was only added does not count."""
    home = Path.home() / ".claude" / "plugins"
    try:
        shops = {k.rpartition("@")[2] for k in json.loads((home / "installed_plugins.json").read_text())["plugins"]}
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [d for d in sorted((home / "marketplaces").glob("*/.claude/video-themes")) if d.parent.parent.name in shops]


def levels():
    """(label, folders) in lookup order, after a path given to --theme."""
    top = git_top()
    return [
        ("LV_THEMES", [Path(os.path.expanduser(p)) for p in os.environ.get("LV_THEMES", "").split(os.pathsep) if p]),
        ("repo .claude/video-themes", [top / ".claude" / "video-themes"] if top else []),
        ("sibling skills assets/video-theme", sorted(p for p in HERE.parent.glob("*/assets/video-theme") if p.parent.parent != HERE)),
        ("engine design/themes", [ENGINE_THEMES]),
        ("installed plugins", plugin_packs()),  # last: never in place of a theme above
    ]


def listing():
    return "themes found:\n" + "\n".join(f"  {label}: {', '.join(n for d in dirs for n in pack_names(d)) or '(none)'}" for label, dirs in levels())


def stop(msg):
    raise SystemExit(f"{msg}\n{listing()}")


class Theme:
    def __init__(self, name, css, level, ref):
        self.name, self.css, self.level, self.ref = name, Path(css), level, ref
        self.settings = settings_of(self.css)

    @property
    def extra_css(self):
        e = self.settings["extra_css"]
        return self.css.parent / e if e else None

    @property
    def brand(self):
        if self.settings["brand"] is not None:
            return self.settings["brand"] or None
        m = re.search(r"lv-brand:\s*([^)*\n]+?)\s*[)*]", self.css.read_text().split("*/", 1)[0])
        return m.group(1) if m else None

    def where(self):
        return f"theme {self.name}: {self.css} ({self.level})"


def is_path(ref):
    return ref.endswith(".css") or os.sep in ref or ref.startswith("~")


def find(ref):
    if is_path(ref):
        f = Path(os.path.expanduser(ref))
        if f.suffix != ".css" or not f.is_file():
            stop(f"theme file '{ref}' does not exist")
        return Theme(f.stem, f.resolve(), "path given", str(f.resolve()))
    for label, dirs in levels():
        hits = [d / f"{ref}.css" for d in dirs if ref in pack_names(d)]
        if len(hits) > 1 and label.startswith(("sibling", "installed")):
            stop(f"theme '{ref}' is in two {label.split(' assets')[0]}: {hits[0]} and {hits[1]}; rename one")
        if hits:
            return Theme(ref, hits[0], label, ref)
    stop(f"theme '{ref}' was not found; no other theme is used in its place")


def recorded(d):
    """(script.json exists, its theme key) for the project or, in a language folder, its English project."""
    for f in (Path(d) / "script.json", Path(d).parent / "script.json"):
        if f.exists():
            return True, json.loads(f.read_text()).get("theme")
    return False, None


def choose(d, explicit=None):
    """The theme of project d: --theme, the one in script.json, LV_DEFAULT_THEME, the repo's only pack, neutral (new projects only)."""
    exists, ref = recorded(d)
    ref = explicit or ref or os.environ.get("LV_DEFAULT_THEME")
    if ref:
        return find(ref)
    if exists:
        stop("script.json has no theme and LV_DEFAULT_THEME is not set: set LV_DEFAULT_THEME or pass --theme")
    top = git_top()
    repo = pack_names(top / ".claude" / "video-themes") if top else []
    if len(repo) > 1:
        stop(f"the repo has {len(repo)} theme packs ({', '.join(repo)}) and none was chosen: pass --theme or set LV_DEFAULT_THEME")
    if repo:
        return Theme(repo[0], top / ".claude" / "video-themes" / f"{repo[0]}.css", levels()[1][0], repo[0])
    return find("neutral")
