"""The prototypes of a project: which files show each one, and the section of the page."""
import re
from html import escape as e
from pathlib import Path

HOME = Path.home()
PAGES = {".html", ".pdf", ".png", ".svg", ".mp4", ".md"}       # not .txt or .json: a trial keeps its raw data in these
TRIALS = re.compile(r"~/[\w.-]+/prototypes(?=/)")             # the one kind of folder outside the project that a record can open
NAMED = re.compile(r"~?/?[\w.-]+(?:/[\w.-]+)+/?|[\w-]+\.\w{2,4}\b")
LIMIT = 12
SEEN = ("screen", "output", "flow", "process")           # a person looks at these; for a technical test the pages beside it say nothing
RESULT = {"yes": "Works", "no": "Does not work", "unclear": "Not clear"}
KIND = {"screen": "Screen", "output": "Output", "flow": "Flow", "process": "Process", "technical": "Technical test", "data": "Data test"}


def trial_roots(records, home=HOME):
    """The trial folders that the records name. Agents write these names, so only `~/<name>/prototypes` counts."""
    found = {m[0] for r in records for m in TRIALS.finditer(str(r.get("evidence") or ""))}
    return [str(home / name[2:]) for name in sorted(found)]


def program(path):
    """True for a program of a trial folder: the board shows no program, but often its drafts lie beside it."""
    return path.is_file() and path.suffix.lower() not in PAGES and "prototypes" in path.parts


def shown_files(r, roots, inside, home=HOME):
    """The pages and pictures that show this prototype: the named file or folder; beside a program, the pages in its folder."""
    out = []
    for word in NAMED.findall(str(r.get("evidence") or "")):
        for base in (Path(r["folder"]), Path(roots[0])):
            path = home / word[2:] if word.startswith("~/") else base / word
            if path.name == "prototypes":
                path = path / str(r.get("id"))                 # "Files: ~/X/prototypes/": the folder of this one
            folder = path if path.is_dir() else path.parent if program(path) and r.get("kind") in SEEN else None
            found = [path] if path.is_file() and folder is None else sorted(folder.iterdir()) if folder else []
            out += [f for f in found if f.suffix.lower() in PAGES and f not in out and inside(f, *roots)]
            if out:
                break
    return sorted(out, key=lambda f: (f.suffix.lower() == ".md", f.name != "index.html", f.name))[:LIMIT]


def label(path):
    words = path.stem.replace("-", " ").replace("_", " ")
    return {".md": "Notes: ", ".png": "Picture: ", ".mp4": "Film: "}.get(path.suffix.lower(), "Page: ") + words


def card(r, p, button):
    files = [(i, Path(f[1])) for i, f in enumerate(p["files"]) if f[2] == "look" and f[0] == str(r.get("id")) and f[3:] == (r["folder"],)]
    look = str(r.get("owner_look") or "")
    lines = [("What it showed", r.get("changed")), ("Your words", look if not look.startswith(("waiting", "not needed")) else ""),
             ("Where it is", r.get("evidence") if not any(str(f).endswith(str(r.get("evidence")).lstrip("~")) for _, f in files) else "")]
    return '<li class="proto"><p class="mark %s">%s</p><h3>%s</h3><p>%s</p>%s%s</li>' % (
        e(str(r.get("status"))), RESULT.get(str(r.get("status")), "Tried"), e(str(r.get("question") or r.get("id"))), KIND.get(str(r.get("kind")), "Prototype"),
        "".join("<p><b>%s:</b> %s</p>" % (name, e(str(words))) for name, words in lines if words),
        '<p class="open">%s</p>' % "".join(button(p, i, label(f), "visit") for i, f in files) if files else '<p class="none">There is no page to open: the result is in the text above.</p>')


def section(p, records, to_look, tried, button):
    """Each prototype that somebody tried, with its files; those to come and those left out stay folded."""
    done = [r for r in records if r.get("status") in tried or to_look(r)]
    done.sort(key=lambda r: (not to_look(r), r.get("kind") != "screen", not any(f[2] == "look" and f[0] == str(r.get("id")) and f[3:] == (r["folder"],) for f in p["files"])))
    rest = [("to come", [r for r in records if r.get("status") == "planned" and r not in done], lambda r: ""),
            ("left out, with the reason", [r for r in records if r.get("status") == "skipped"], lambda r: str(r.get("why_skipped") or ""))]
    fold = "".join('<details><summary><b>%d</b> %s</summary><ul>%s</ul></details>' % (len(rows), words, "".join(
        "<li>%s%s</li>" % (e(str(r.get("question") or r.get("id"))), "<br><span>%s</span>" % e(why(r)) if why(r) else "") for r in rows)) for words, rows, why in rest if rows)
    head = "%d of %d tried." % (len(done), len(records)) if done else "None of the %d is tried yet, so there is nothing to open." % len(records)
    return '<section class="protos" id="prototypes"><h2>Prototypes</h2><p>%s</p>%s%s</section>' % (head, '<ul class="cards">%s</ul>' % "".join(card(r, p, button) for r in done) if done else "", fold)
