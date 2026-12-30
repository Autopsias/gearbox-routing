"""ViewHTMLParser guard tests (plan fail-closed-guards-2026-12-08, s04; findings a338942595, 5f275d983b).

The parser pops back to the matching end tag and never emulates HTML implied-close rules. A
data-structural / data-waive-log element that another tag ends, or that is still open at the
end of input, is refused with UNCLOSED_GUARDED_ELEMENT instead of guessed.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from test_check_view_fidelity import _clean_layer2_html, _run_gate, _write_layer1  # noqa: E402


def test_view_parser_pops_implicitly_closed_tags_to_the_matching_end_tag() -> None:
    """Fail-closed fix (a338942595): an unclosed <p>/<li>/<td>/<tr> inside a structural
    block must not keep later visible text hidden; an unmatched end tag is ignored."""
    from _view_fidelity_waivers import ViewHTMLParser

    def visible(html: str) -> str:
        p = ViewHTMLParser()
        p.feed(html)
        p.close()
        return p.render(set())[0]

    for frag in ('<div data-structural="true"><p>x</div>', '<ul data-structural="true"><li>x</ul>',
                 '<table data-structural="true"><tr><td>x</tr></table>',
                 '<table data-structural="true"><tr><td>x</td></table>',
                 '<div data-structural="true">x</span></div>'):
        out = visible(f"<html><body>{frag}<p>LATERTEXT</p></body></html>")
        assert "LATERTEXT" in out and "x" not in out.replace("LATERTEXT", ""), frag


_GUARD_BYPASSES = {  # one per bypass class: (html, guarded tag, how it ends)
    "omitted-p": ('<div><p data-structural="true">x<div>LATER</div></div>', "p", "closed by </div>"),
    "omitted-li": ('<ul><li data-waive-log="L1">a<li>LATER</li></ul>', "li", "closed by </ul>"),
    "omitted-td": ('<table><tr><td data-waive-log="L1">a<td>LATER</td></tr></table>', "td", "closed by </tr>"),
    "omitted-tr": ('<table><tr data-structural="true"><td>a</td><tr><td>LATER</td></tr></table>', "tr",
                   "closed by </table>"),
    "svg-foreignobject": ('<p data-structural="true">x<svg><foreignObject><div>y</div></foreignObject></svg>LATER',
                          "p", "closed by </body>"),
    "optgroup": ('<select><optgroup data-waive-log="L1" label="a"><option>a</option><optgroup label="b">'
                 "<option>LATER</option></select>", "optgroup", "closed by </select>"),
    "tbody": ('<table><tbody data-structural="true"><tr><td>a</td></tr><tbody><tr><td>LATER</td></tr></table>',
              "tbody", "closed by </table>"),
}


def _parse(html: str):
    from _view_fidelity_waivers import ViewHTMLParser

    p = ViewHTMLParser()
    p.feed(html)
    p.close()
    return p


@pytest.mark.parametrize("case", sorted(_GUARD_BYPASSES))
def test_view_parser_refuses_a_guarded_element_closed_by_another_tag(case: str) -> None:
    """Stuck-protocol redesign (a338942595, 5f275d983b): no implied-close emulation. A
    data-structural / data-waive-log element ended by any other tag is refused, not guessed."""
    frag, tag, how = _GUARD_BYPASSES[case]
    errs = _parse(f"<html><body>{frag}</body></html>").errors
    assert len(errs) == 1 and errs[0].startswith(f"UNCLOSED_GUARDED_ELEMENT: <{tag} "), errs
    assert how in errs[0] and f"add its end tag </{tag}>" in errs[0]


def test_view_parser_refuses_a_guarded_element_open_at_end_of_input() -> None:
    errs = _parse('<html><body><div data-structural="true">x<p>LATER</p>').errors
    assert errs == ["UNCLOSED_GUARDED_ELEMENT: <div data-structural> still open at end of input; add its end tag </div>"]


def test_view_parser_accepts_properly_closed_guarded_elements() -> None:
    """Positive controls: each bypass shape with its end tag written is not refused."""
    for frag in ('<p data-structural="true">x<svg><foreignObject><div>y</div></foreignObject></svg></p>',
                 '<ul><li data-waive-log="L1">a</li><li>b</li></ul>',
                 '<select><optgroup data-waive-log="L1" label="a"><option>a</option></optgroup></select>',
                 '<table><tbody data-structural="true"><tr><td>a</td></tr></tbody></table>'):
        p = _parse(f"<html><body>{frag}<p>LATERTEXT</p></body></html>")
        assert p.errors == [] and "LATERTEXT" in p.render(set())[0], frag
    assert _parse(_clean_layer2_html()).errors == []


def test_unclosed_guarded_element_blocks_the_html_gate(tmp_path: Path) -> None:
    spec, docs = _write_layer1(tmp_path)
    v = tmp_path / "unclosed.html"
    v.write_text(_clean_layer2_html().replace("77 items</span>", "77 items"), encoding="utf-8")
    res = _run_gate(spec, docs, v, 2, "html")
    assert res.returncode == 1
    assert "UNCLOSED_GUARDED_ELEMENT: <span data-structural> closed by </header>" in res.stdout
