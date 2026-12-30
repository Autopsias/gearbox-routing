"""Helper utilities for render_tech_blueprint.py (VW-01).

Extracted to keep render_tech_blueprint.py strictly <= 500 LOC.
"""

from __future__ import annotations

import sys
from html.parser import HTMLParser
from pathlib import Path

from _check_doc_plan_a import is_target_blocking_current, parse_oq_meta, resolve_doc_template
from render_tech_blueprint_diagrams import esc

JS_RUNTIME = """(function () {
  var openedForPrint = [];
  function setAll(open) {
    document.querySelectorAll("details.atlas-drawer").forEach(function (d) { d.open = open; });
  }
  var printBtn = document.getElementById("print-btn");
  if (printBtn) { printBtn.addEventListener("click", function () { window.print(); }); }
  var toggleBtn = document.getElementById("toggle-all-btn");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", function () {
      var anyClosed = Array.prototype.some.call(document.querySelectorAll("details.atlas-drawer"), function (d) { return !d.open; });
      setAll(anyClosed);
      toggleBtn.textContent = anyClosed ? "Collapse all" : "Expand all";
    });
  }
  document.querySelectorAll(".tab-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var target = btn.getAttribute("data-tab") || "all";
      document.querySelectorAll(".tab-btn").forEach(function (b) { b.classList.toggle("active", b === btn); });
      document.querySelectorAll(".atlas-panel").forEach(function (panel) {
        var group = panel.getAttribute("data-tab-group") || "";
        var show = target === "all" || group === target;
        panel.classList.toggle("hidden-by-tab", !show);
        if (show && target !== "all") {
          var d = panel.querySelector("details.atlas-drawer");
          if (d) { d.open = true; }
        }
      });
    });
  });
  document.addEventListener("click", function (ev) {
    var target = ev.target instanceof Element
      ? ev.target
      : (ev.target && ev.target.parentElement instanceof Element ? ev.target.parentElement : null);
    if (!target) { return; }
    var link = target.closest("a[href^='#id-']");
    if (!link) { return; }
    ev.preventDefault();
    var rawId = (link.getAttribute("href") || "").slice(1);
    var targetId = rawId;
    try { targetId = decodeURIComponent(rawId); } catch (_e) { targetId = rawId; }
    var el = document.getElementById(targetId);
    if (!el) { return; }
    var panel = el.closest(".atlas-panel");
    if (panel) { panel.classList.remove("hidden-by-tab"); }
    var node = el;
    while (node) {
      var d = node.closest ? node.closest("details") : null;
      if (!d) { break; }
      d.open = true;
      node = d.parentElement;
    }
    if (typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  });
  window.addEventListener("beforeprint", function () {
    openedForPrint = [];
    document.querySelectorAll("details.atlas-drawer").forEach(function (d) {
      if (!d.open) { d.open = true; openedForPrint.push(d); }
    });
  });
  window.addEventListener("afterprint", function () {
    openedForPrint.forEach(function (d) { d.open = false; });
    openedForPrint = [];
  });
})();"""

class _DataAddedCounter(HTMLParser):
    """Count HTML elements carrying a genuine data-added attribute."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if any(name.lower() == "data-added" for name, _ in attrs):
            self.count += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if any(name.lower() == "data-added" for name, _ in attrs):
            self.count += 1


def classify_oq_status(txt: str, doc_stem: str = "", template: str = "") -> str:
    """Classify an open-question line as CLOSED, BLOCKING, or OPEN (U46 grammar)."""
    stripped = txt.strip()
    if stripped.lower().startswith("closed by "):
        return "CLOSED"
    meta = parse_oq_meta(stripped)
    if meta["legacy_blocking"]:
        return "BLOCKING"
    if not meta["has_any_blocks"]:
        return "OPEN"
    cur_tpl = resolve_doc_template(doc_stem, template) or None
    if any(is_target_blocking_current(t, cur_tpl) for t in meta["blocks_targets"]):
        return "BLOCKING"
    return "OPEN"


def resolve_classification(spec_meta: dict[str, str], extra_metas: list[dict[str, str]]) -> str:
    """Return the first non-empty classification from SPEC.md or loaded Layer 1 docs."""
    for meta in [spec_meta, *extra_metas]:
        val = (meta.get("classification") or "").strip()
        if val:
            return val
    return ""


def render_classification_chip(classification: str, *, variant: str = "header") -> str:
    """Render a structural classification pill/mark when frontmatter sets classification."""
    if not classification:
        return ""
    if variant == "footer":
        return f'<span class="classification-mark" data-structural="true">Classification: {esc(classification)}</span>'
    return f'<span class="chip classification-pill" data-structural="true">Classification: {esc(classification)}</span>'


def warn_if_data_added_overwrite(out_path: Path) -> int:
    """Inspect an existing output file for data-added blocks and warn on stderr."""
    if not out_path.is_file():
        return 0
    existing = out_path.read_text(encoding="utf-8", errors="replace")
    parser = _DataAddedCounter()
    parser.feed(existing)
    parser.close()
    count = parser.count
    if count > 0:
        print(
            f"warning: overwriting {out_path} which contains {count} hand-added data-added block(s)",
            file=sys.stderr,
        )
    return count
