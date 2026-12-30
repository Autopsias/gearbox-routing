#!/usr/bin/env python3
"""Where a spec-builder run is: the stage, the sections, the questions and the time left. Read-only.

  progress.py <endeavour> --route "vision, prd, architecture"   the route to show before the owner agrees
  progress.py <endeavour> --route                                the agreed route, with what is done
  progress.py <endeavour>                                        the one progress line

The agreed route is the newest `P: Stages: ...` line of docs/spec/log.md (contract.md section 4.2).
Everything else comes from the documents on disk, so a resumed run shows the same line.
"""
from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path
from typing import Any, NamedTuple

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


class Stage(NamedTuple):
    title: str
    gives: str
    template: str | None
    files: tuple[str, ...]
    questions: int
    minutes: int


# shortcut: one measured run (2026-12-25: 81 questions, 29 rounds, breaks over 30 min left out).
# Replace the numbers when a second full run has been measured. 0 = not measured: 3 questions per section.
BASIS = "Measured on one full run of 25 December 2026 (81 questions)."
STAGES = {
    "vision": Stage("Vision", "what the project is for, and what it refuses", "vision", ("VISION.md",), 18, 36),
    "brainstorm": Stage("Brainstorm", "the idea, tested", "intent-note", ("docs/spec/intent-note.md",), 0, 0),
    "research": Stage("Research", "the evidence for one decision", "research-report", ("docs/spec/research/*.md",), 0, 0),
    "brief": Stage("Brief", "the problem on one page", "brief", ("docs/spec/brief.md",), 0, 0),
    "prd": Stage("PRD", "what must be true at the end, and how we measure it", "prd", ("docs/spec/prd.md",), 30, 110),
    "architecture": Stage("Architecture", "the choices that all plans share", "architecture",
                          ("docs/spec/architecture.md",), 12, 50),
    "ux": Stage("Experience", "what a user sees and does", "experience", ("docs/spec/EXPERIENCE.md", "docs/spec/DESIGN.md"), 0, 0),
    "prd-epic": Stage("Detailed block", "the rules and the failures of one hard part", "prd-epic",
                      ("docs/spec/prd-epic-*.md",), 11, 49),
    "business-case": Stage("Business case", "the money", "business-case", ("docs/spec/business-case.md",), 0, 0),
    "views": Stage("Pages for readers", "pages, slides or a video made from the documents", None, ("docs/spec/views/*",), 8, 106),
}
CLOSE = (2, 7)  # a written document that waits for the owner's last read: questions, minutes
_ROUTE = re.compile(r"^P: Stages: ([a-z, -]+?)(?: — .*)?$", re.M)


def _sections(name: str) -> list[str]:
    """The required section ids of a stage's template, in the order the skill takes them up."""
    text = (TEMPLATES / f"{name}.md").read_text(encoding="utf-8")
    m = re.search(r"^order: \[(.*)\]$", text, re.M)
    ids = [x.strip().strip('"') for x in m[1].split(",")] if m else []
    return [x for x in ids if not x.endswith("?")]


def _full(stage: Stage) -> tuple[int, int]:
    if stage.questions or not stage.template:
        return stage.questions, stage.minutes
    n = 3 * len(_sections(stage.template))
    return n, round(n * 3.5)


def _open_sections(text: str, wanted: list[str]) -> list[str]:
    body: dict[str, str] = {}
    for part in re.split(r"(?m)^## ", text)[1:]:
        head, _, rest = part.partition("\n")
        body[re.sub(r"[^\w\s-]", "", head.lower()).strip().replace(" ", "-")] = rest
    return [s for s in wanted if s not in body or re.search(r"(?m)^\[OPEN\]\s*$", body[s])]


def _look(root: Path, slug: str, nth: int) -> dict:
    """One stage as it is on disk: done or not, sections written, questions and minutes left."""
    st = STAGES[slug]
    q, mins = _full(st)
    files = sorted(f for pat in st.files for f in root.glob(pat) if f.is_file())
    out = {"slug": slug, "title": st.title, "gives": st.gives, "questions": q, "minutes": mins, "done": False,
           "written": 0, "sections": 0, "next": ""}
    if slug == "views":
        return {**out, "done": bool(files)}
    if slug == "vision" and not files and _has_strategy_vision(root):
        return {**out, "done": True}
    if slug == "architecture" and not files and _decided_in_spec(root):
        return {**out, "done": True}
    if slug == "prd-epic":  # the route may name it twice: the second mention is the second file
        files = files[nth:nth + 1]
    wanted = _sections(st.template or slug)
    out["sections"], out["next"] = len(wanted), _words(wanted[0])
    if not files:
        return out
    texts = [f.read_text(encoding="utf-8") for f in files]
    if len(files) >= (len(st.files) if slug == "ux" else 1) and all(_final(t) for t in texts):
        return {**out, "done": True, "written": len(wanted)}
    left = _open_sections(texts[0], wanted)
    out["written"] = len(wanted) - len(left)
    if left:
        share = len(left) / len(wanted)
        return {**out, "questions": math.ceil(q * share), "minutes": round(mins * share), "next": _words(left[0])}
    return {**out, "questions": CLOSE[0], "minutes": CLOSE[1], "next": "your read of the whole document"}


def _final(text: str) -> bool:
    status = re.search(r"(?m)^status: (\w+)", text.split("\n---", 1)[0])
    return status[1] == "final" if status else bool(text.strip()) and "[OPEN]" not in text


def _has_strategy_vision(root: Path) -> bool:
    f = root / "STRATEGY.md"
    m = re.search(r"(?ms)^## Vision\s*\n(.*?)(?=^## |\Z)", f.read_text(encoding="utf-8")) if f.is_file() else None
    return bool(m and m[1].strip())


def _decided_in_spec(root: Path) -> bool:
    f = root / "SPEC.md"
    return f.is_file() and bool(re.search(r"(?m)^- D\d+: ", f.read_text(encoding="utf-8")))


def _words(section: str) -> str:
    return section.replace("-", " ")


def _time(minutes: float) -> str:
    n = max(5, round(minutes / 5) * 5)
    return f"{n} min" if n < 90 else f"{n // 60} h {n % 60:02d} min"


def parse_route(text: str) -> list[str]:
    slugs = [x.strip() for x in text.split(",") if x.strip()]
    if bad := [x for x in slugs if x not in STAGES]:
        raise ValueError(f"unknown stage {', '.join(bad)}; known: {', '.join(STAGES)}")
    return slugs


def agreed(root: Path) -> list[str]:
    """The route in the log, or an empty list when the owner agreed to none yet."""
    log = root / "docs/spec/log.md"
    found = _ROUTE.findall(log.read_text(encoding="utf-8")) if log.is_file() else []
    return parse_route(found[-1]) if found else []


def look(root: Path, slugs: list[str]) -> list[dict]:
    return [_look(root, s, slugs[:i].count(s)) for i, s in enumerate(slugs)]


def line(root: Path) -> str | None:
    """The progress line, or None when no route is agreed."""
    stages = look(root, agreed(root))
    if not stages:
        return None
    left = [s for s in stages if not s["done"]]
    if not left:
        return f"Progress: all {len(stages)} stages done · next: the first plan"
    now = left[0]
    at = f" · {now['written']} of {now['sections']} sections written" if now["sections"] else ""
    nxt = f" · next: {now['next']}" if now["next"] else ""
    return (f"Progress: stage {stages.index(now) + 1} of {len(stages)} ({now['title']}){at}"
            f" · about {sum(s['questions'] for s in left)} questions left,"
            f" about {_time(sum(s['minutes'] for s in left))} without breaks{nxt}")


def with_header(patch: Any, session: Path) -> Any:
    """A question-page patch, with the progress line as the page header (`intent`) when it carries questions.

    Unchanged outside <E>/docs/spec/.question-page/ and before a route is agreed.
    """
    home = next((p for p in session.parents if p.name == ".question-page" and p.parent.parts[-2:] == ("docs", "spec")), None)
    if home is None or not isinstance(patch, dict) or not patch.get("questions"):
        return patch
    try:
        shown = line(home.parents[2])
    except (OSError, ValueError) as exc:  # UnicodeDecodeError is a ValueError
        print(f"ask_page: no progress line on the page: {exc}", file=sys.stderr)
        return patch
    if shown is None:
        print("ask_page: the page shows no stage and no time left: agree the route first (progress.py --route)", file=sys.stderr)
        return patch
    shown = shown.removeprefix("Progress: ")
    return {**patch, "intent": shown[0].upper() + shown[1:]}


def route(root: Path, slugs: list[str]) -> str:
    stages = look(root, slugs)
    left = [s for s in stages if not s["done"]]
    q, mins = sum(s["questions"] for s in left), sum(s["minutes"] for s in left)
    out = [f"The route: {len(stages)} stages. Left: about {q} questions, about {_time(mins)} without breaks. "
           "You can stop after any answer and continue on another day." if left else
           f"The route: {len(stages)} stages, all done."]
    for i, s in enumerate(stages, 1):
        state = "done" if s["done"] else f"about {s['questions']} questions, {_time(s['minutes'])}"
        if left and s is left[0]:
            state += " (now)"
        out.append(f"{i}. {s['title']}: {s['gives']}. {state[0].upper()}{state[1:]}.")
    rough = [s["title"] for s in left if s["slug"] != "views" and not STAGES[s["slug"]].questions]
    out.append(BASIS + (f" Not measured, so a rough number: {', '.join(rough)}." if rough else ""))
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("endeavour", type=Path)
    ap.add_argument("--route", nargs="?", const="", metavar="STAGES")
    a = ap.parse_args(argv)
    if not a.endeavour.is_dir():
        ap.error(f"no such folder: {a.endeavour}")
    try:
        slugs = parse_route(a.route) if a.route else agreed(a.endeavour)
        if not slugs:
            print('progress: no route in docs/spec/log.md. Show one first: --route "vision, prd, ..."', file=sys.stderr)
            return 3
        print(line(a.endeavour) if a.route is None else route(a.endeavour, slugs))
    except ValueError as exc:
        print(f"progress: {exc}", file=sys.stderr)
        return 2
    if a.route:
        n = sum(s["questions"] for s in look(a.endeavour, slugs) if not s["done"])
        print(f"when the owner agrees, log: P: Stages: {', '.join(slugs)} — about {n} questions", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
