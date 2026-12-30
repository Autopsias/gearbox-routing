"""The pictures of the Layer 2 page: diagram_picture.py, layout_diagram.cjs, the reader that feeds them,
and the badges, sources and technologies beside them."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

import diagram_picture
from render_tech_blueprint_diagrams import render_mermaid_block
from test_render_tech_blueprint import _run_cli, _write_full_endeavour

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="the layout engine needs Node")
APP = """flowchart LR
    Clerk[Warehouse clerk] --> Update
    Tech[Field technician] --> Lookup
    subgraph App["Spare parts app"]
        Lookup["Lookup - part search"]
        Update["Update - new counts"]
        Report[Weekly report]
        Store[(Stock table)]
    end
    subgraph Cloud["A cloud account with a name that is much longer than its only box"]
        Files[Files]
        Mail[Mail]
    end
    Lookup -->|reads| Store
    Update -->|writes the new count| Store
    Report -->|reads all| Store
    Update -->|photo of the label| Files
    Lookup -->|request for a part| Mail
    Report -->|weekly file| Files
"""
BOX = r'<rect x="([\d.-]+)" y="([\d.-]+)" width="([\d.]+)" height="([\d.]+)" rx="{rx}"'


def _boxes(html_text: str, rx: int) -> list[tuple[float, ...]]:
    return [tuple(map(float, m)) for m in re.findall(BOX.format(rx=rx), html_text)]


def _line_points(d: str) -> list[tuple[float, ...]]:
    """Points on a path of cubic curves, 25 for each curve."""
    n = [float(v) for v in re.findall(r"-?[\d.]+", d)]
    at, out = (n[0], n[1]), []
    for i in range(2, len(n), 6):
        a, b, end = (n[i], n[i + 1]), (n[i + 2], n[i + 3]), (n[i + 4], n[i + 5])
        for k in range(25):
            t = k / 24
            u = 1 - t
            out.append(tuple(u**3 * p + 3 * u * u * t * q + 3 * u * t * t * r + t**3 * s for p, q, r, s in zip(at, a, b, end)))
        at = end
    return out


def _hits(points: list[tuple[float, ...]], box: tuple[float, ...]) -> bool:
    x, y, w, h = box
    return any(x + 1 < px < x + w - 1 and y + 1 < py < y + h - 1 for px, py in points)


@needs_node
@pytest.mark.parametrize(
    ("code", "words"),
    [
        ("flowchart TB\n A[Phone] -->|asks| B[(Stock)]\n B -.-> C{Enough?}", ["Phone", "asks", "Stock", "Enough?"]),
        ("sequenceDiagram\n participant A as Clerk\n A->>B: Store the count\n B-->>A: Stored", ["Clerk", "1. Store the count", "2. Stored"]),
        ("stateDiagram-v2\n [*] --> Queued\n Queued --> Queued: wait\n Queued --> Ready: done", ["Start", "Queued", "wait", "done"]),
        ("erDiagram\n PART ||--o{ STOCK_COUNT : tracked_by", ["PART", "STOCK_COUNT", "tracked by", "(one to many)"]),
    ],
)
def test_each_diagram_is_a_picture_with_all_its_words_and_a_list(code: str, words: list[str]) -> None:
    page = render_mermaid_block(code, 3, "Title")
    picture = page[page.index('class="diagram-picture"') : page.index("</svg>")]
    for word in words:
        assert f">{word}</text>" in picture, word
    assert 'marker id="diag-3-pic-arr"' in picture and "url(#diag-3-pic-arr)" in picture
    assert '<details class="diagram-list">' in page and "diag-3-arr-1" in page
    assert "<foreignObject" not in page


@needs_node
@pytest.mark.parametrize("direction", ["LR", "TB"])
def test_no_arrow_passes_behind_a_box_or_the_label_of_another_arrow(direction: str) -> None:
    page = render_mermaid_block(APP.replace("LR", direction, 1), 1, "Title")
    picture = page[: page.index("</svg>")]
    lines = [_line_points(d) for d in re.findall(r'<path d="([^"]+)" fill="none"[^>]*marker-end', picture)]
    nodes, labels = _boxes(picture, 8), _boxes(picture, 4)
    assert (len(lines), len(nodes), len(labels)) == (8, 7, 6)
    assert not [box for box in nodes for pts in lines if _hits(pts, box)]
    assert max(sum(_hits(pts, box) for box in labels) for pts in lines) == 1


@needs_node
def test_a_group_title_stays_inside_its_group() -> None:
    page = render_mermaid_block(APP, 1, "Title")
    x, _, w, _ = _boxes(page, 10)[1]
    lines = re.findall(r'<text x="([\d.]+)"[^>]*fill="var\(--bp-accent-text\)">([^<]+)<', page)[1:]
    assert " ".join(t for _, t in lines) == "A cloud account with a name that is much longer than its only box"
    for middle, text in lines:
        half = diagram_picture._width(text, bold=True) / 2
        assert x <= float(middle) - half and float(middle) + half <= x + w


def test_a_wide_sequence_fits_on_the_page() -> None:
    names = {k: f"Service {k}" for k in "ABCDEFGH"}
    msgs = [(a, b, "sends the count of each part and its place", False) for a, b in zip("ABCDEFG", "BCDEFGH")]
    svg = diagram_picture.draw_sequence("d-", "Title", names, msgs)
    assert int(re.findall(r'width="(\d+)"', svg)[0]) <= diagram_picture.PAGE_WIDTH


def test_a_box_that_an_arrow_uses_first_keeps_its_name(capsys: pytest.CaptureFixture[str]) -> None:
    page = render_mermaid_block("flowchart TD\n L[Link] --> T\n Q[Ask] ---> T[Text of the file]", 1, "Title")
    assert page.count('<span class="edge-end">Text of the file</span>') == 2
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "code",
    [
        "flowchart TD\n A[One] --> B[Two]\n A <--> B",
        "sequenceDiagram\n A->>B: Hello\n Note over A: odd line",
        "stateDiagram-v2\n [*] --> A\n state odd {",
        "erDiagram\n A ||--o{ B : has\n odd line",
    ],
)
def test_a_line_that_is_not_drawn_gives_a_warning(code: str, capsys: pytest.CaptureFixture[str]) -> None:
    render_mermaid_block(code, 1, "Title")
    assert f"warning: a diagram line is not on the page: {code.splitlines()[-1].strip()}" in capsys.readouterr().err


def test_without_node_the_page_keeps_the_list_and_says_so(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(diagram_picture.shutil, "which", lambda _: None)
    page = render_mermaid_block("flowchart TD\n A[One] --> B[Two]", 1, "My title")
    assert "diagram-picture" not in page and "<details" not in page and 'class="edge-row"' in page
    assert "warning: Node is not installed, so 'My title' is a list" in capsys.readouterr().err


def test_targets_sources_and_technologies_are_on_the_page(tmp_path: Path) -> None:
    spec, docs = _write_full_endeavour(tmp_path)
    prd, arch = docs / "prd.md", docs / "architecture.md"
    prd.write_text(prd.read_text().replace("| 300 | 60 | 45 | 30 |", "| OQ1 | OQ1 | OQ1 | OQ1 |"))
    arch.write_text(arch.read_text() + (
        "\n## Stack\n| Tool | Version | Why it is there | Source |\n|---|---|---|---|\n"
        "| PostgreSQL | 18 | Keeps the shared stock table (D2) | [L6] [S2] |\n"
    ))
    out = tmp_path / "blueprint.html"
    res = _run_cli("--spec", str(spec), "--docs", str(docs), "--out", str(out), "--brand", "neutral")
    assert (res.returncode, res.stderr) == (0, "")
    page = out.read_text(encoding="utf-8")

    # A badge names a target. It never reads as a result, and an open question is not a level.
    assert ">Target: good</span>" in page and ">No level yet</span>" in page
    assert ">GOOD<" not in page
    # Each Source cell shows the markers of its row.
    cells = re.findall(r'<td data-label="Source">(.*?)</td>', page)
    assert cells and all(cells), cells
    assert "L6 S2" in cells
    # Each technology has its reason.
    assert "Technologies, and why each one is there" in page
    assert '<td data-label="Why it is there">Keeps the shared stock table' in page
