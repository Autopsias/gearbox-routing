#!/usr/bin/env python3
"""Embed the full source document (a PDF) inside a tldr explainer page.

The page stays one self-contained file: the PDF rides along as a base64 data
URL. The script adds two things:

  1. a "Full document (PDF)" link in the page header that jumps to the card;
  2. a closing "Read the full document" card, before the sources block, with a
     Download button and an "Open it here" button.

Why both buttons: the Claude app shows HTML in a sandboxed frame. A frame
without `allow-downloads` drops a download without an error, and Chrome shows
no PDF at all inside a sandboxed frame (its viewer is a plugin). So "Open it
here" shows the pages as images rendered now with pdftoppm: they display in
every context. Measured results per context: references/full-document.md.

Usage:
  embed_full_doc.py page.html full.pdf --title "<document title>" \
      [--file-name Name_v05.pdf] [--out page.html] [--no-page-images]

Markup contract (assets/explainer.css styles it): <header class="mark"> holds
the header link; the card goes before <p class="src">, else before </main>.
Run it after the page is final and before ledger_check.py. Re-running it
replaces the earlier card (idempotent).
"""
import argparse
import base64
import html
import json
import re
import sys
from pathlib import Path

START, END = "<!-- tldr:full-doc -->", "<!-- /tldr:full-doc -->"
HSTART, HEND = "<!-- tldr:full-doc-link -->", "<!-- /tldr:full-doc-link -->"

CARD = """{start}
<section class="doc-card" id="full-document" aria-labelledby="full-document-h">
  <div class="doc-card__icon" aria-hidden="true"><svg viewBox="0 0 40 48"><path d="M4 2h22l10 10v32a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2z" fill="var(--surface)" stroke="currentColor" stroke-width="2.5"/><path d="M26 2v10h10" fill="none" stroke="currentColor" stroke-width="2.5"/><text x="19" y="36" text-anchor="middle" font-size="10" font-weight="700" fill="currentColor">PDF</text></svg></div>
  <div class="doc-card__body">
    <p class="doc-card__kicker">The full document</p>
    <h2 id="full-document-h">{title}</h2>
    <p class="doc-card__meta">{pages}PDF, {size}. Every figure on this page comes from it, with its sources and working.</p>
    <div class="doc-card__actions">
      <a class="btn btn--primary" id="fd-download" href="data:application/pdf;base64,{b64}" download="{fname}">Download the PDF</a>
      <button class="btn" type="button" id="fd-open" aria-expanded="false" aria-controls="fd-view">Open it here</button>
    </div>
    <p class="doc-card__hint" id="fd-hint" hidden>If the download does not start, this preview blocks downloads: use <b>Open it here</b>, or open this page in a browser.</p>
  </div>
  <div class="doc-card__view" id="fd-view" hidden></div>
  <template id="fd-pages">{pages_html}</template>
</section>
<script>
(function () {{
  var a = document.getElementById('fd-download'), o = document.getElementById('fd-open'),
      v = document.getElementById('fd-view'), h = document.getElementById('fd-hint'), url;
  function blobUrl() {{
    if (url) return url;
    var b = atob(a.href.split(',')[1]), n = b.length, u = new Uint8Array(n);
    while (n--) u[n] = b.charCodeAt(n);
    return (url = URL.createObjectURL(new Blob([u], {{ type: 'application/pdf' }})));
  }}
  var framed = false; try {{ framed = window.self !== window.top; }} catch (e) {{ framed = true; }}
  if (framed) h.hidden = false;
  a.addEventListener('click', function (e) {{
    try {{ a.href = blobUrl(); }} catch (err) {{ /* keep the data URL */ }}
  }});
  // The app preview and sandboxed frames break plain #links: scroll in script for every in-page link.
  var calm = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
  Array.prototype.forEach.call(document.querySelectorAll('a[href^="#"]'), function (l) {{
    var id = l.getAttribute('href').slice(1), c = id && document.getElementById(id);
    if (!c) return;
    l.addEventListener('click', function (e) {{
      e.preventDefault();
      c.scrollIntoView({{ behavior: calm ? 'auto' : 'smooth', block: 'start' }});
      var f = id === 'full-document' ? a : c;
      if (f !== a && !f.hasAttribute('tabindex')) f.setAttribute('tabindex', '-1');
      f.focus({{ preventScroll: true }});
    }});
  }});
  o.addEventListener('click', function () {{
    var open = v.hidden;
    if (open && !v.firstChild) {{
      var t = document.getElementById('fd-pages');
      if (t.content.childElementCount) v.appendChild(t.content.cloneNode(true));
      else {{ var f = document.createElement('iframe'); f.title = {title_js}; f.src = blobUrl(); v.appendChild(f); }}
    }}
    v.hidden = !open; o.setAttribute('aria-expanded', String(open));
    o.textContent = open ? 'Close the document' : 'Open it here';
  }});
}})();
</script>
{end}"""

LINK = '{hs}<a class="mark__doc" href="#full-document">Full document (PDF)</a>{he}'


def pdf_pages(data: bytes) -> int:
    # shortcut: counts /Type /Page objects; exact for Chromium prints, may over-count edited PDFs
    return len(re.findall(rb"/Type\s*/Page[^s]", data))


def page_images(pdf: bytes, title: str) -> str:
    """JPEG per page via pdftoppm, as <img> tags; empty string when pdftoppm is missing."""
    import shutil
    import subprocess
    import tempfile
    if not shutil.which("pdftoppm"):
        print("embed_full_doc: pdftoppm not found; 'Open it here' falls back to the browser PDF viewer, "
              "which a sandboxed frame does not show (brew install poppler)", file=sys.stderr)
        return ""
    with tempfile.TemporaryDirectory() as d:
        src = Path(d, "in.pdf")
        src.write_bytes(pdf)  # single-writer: private temp dir of this run
        subprocess.run(["pdftoppm", "-jpeg", "-scale-to-x", "1000", "-scale-to-y", "-1", "-jpegopt", "quality=62", str(src), str(Path(d, "p"))], check=True)
        files = sorted(Path(d).glob("p-*.jpg"), key=lambda f: int(f.stem.split("-")[-1]))
        n = len(files)
        return "".join(f'<img src="data:image/jpeg;base64,{base64.b64encode(f.read_bytes()).decode()}" '
                       f'alt="{html.escape(title)}, page {i} of {n}" loading="lazy">' for i, f in enumerate(files, 1))


def human(n: int) -> str:
    return f"{n / 1_048_576:.1f} MB" if n >= 1_048_576 else f"{max(1, round(n / 1024))} KB"


def embed(page: str, pdf: bytes, title: str, fname: str, images: bool = True) -> str:
    page = re.sub(re.escape(START) + ".*?" + re.escape(END) + r"\n?", "", page, flags=re.S)
    page = re.sub(re.escape(HSTART) + ".*?" + re.escape(HEND), "", page, flags=re.S)
    n = pdf_pages(pdf)
    card = CARD.format(
        start=START, end=END, title=html.escape(title), fname=html.escape(fname),
        pages=f"{n} pages, " if n else "", size=human(len(pdf)),
        b64=base64.b64encode(pdf).decode(), pages_html=page_images(pdf, title) if images else "", title_js=json.dumps(title).replace("</", "<\\/"),
    )
    # Anchors are searched only in the body: the kit CSS comment quotes the same markup.
    body = re.compile(r"<body[\s>]", re.I).search(page)
    b0 = body.start() if body else 0
    src, main_end = re.compile(r'<p class="src"'), re.compile(r"</main>")
    m = src.search(page, b0) or main_end.search(page, b0)
    if not m:
        sys.exit("embed_full_doc: no <p class=\"src\"> and no </main> to anchor the card")
    page = page[: m.start()] + card + "\n" + page[m.start():]
    link = LINK.format(hs=HSTART, he=HEND)
    hm = re.compile(r'<header class="mark"[^>]*>').search(page, b0)
    end = page.find("</header>", hm.end()) if hm else -1
    if end == -1:
        sys.exit('embed_full_doc: no <header class="mark"> for the top link (see assets/explainer.css)')
    return page[:end] + link + page[end:]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("page")
    ap.add_argument("pdf")
    ap.add_argument("--title", required=True)
    ap.add_argument("--file-name")
    ap.add_argument("--out")
    ap.add_argument("--no-page-images", action="store_true",
                    help="skip the page images (about 210 KB a page in the HTML); 'Open it here' then fails in a sandboxed frame")
    a = ap.parse_args()
    pdf = Path(a.pdf).read_bytes()
    if not pdf.startswith(b"%PDF"):
        sys.exit(f"embed_full_doc: {a.pdf} is not a PDF")
    out = embed(Path(a.page).read_text(encoding="utf-8"), pdf, a.title, a.file_name or Path(a.pdf).name, not a.no_page_images)
    Path(a.out or a.page).write_text(out, encoding="utf-8")  # single-writer: one CLI run writes its own output file
    print(f"embedded {Path(a.pdf).name} ({human(len(pdf))}, {pdf_pages(pdf)} pages) into {a.out or a.page}"
          f" ({human(len(out.encode()))} in all)")


if __name__ == "__main__":
    main()
