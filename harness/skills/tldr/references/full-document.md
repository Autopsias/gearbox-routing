# The full document inside the explainer page

`scripts/embed_full_doc.py` puts the full source document (a PDF) inside the
explainer page, so the page stays one file. Read this before you promise the
reader that a button works.

## What the script adds

- A "Full document (PDF)" link in `<header class="mark">`. A script scrolls to
  the card: the Claude app preview breaks plain `#links` in a frame.
- A closing card before `<p class="src">`: title, page count, size,
  "Download the PDF" and "Open it here".
- "Open it here" shows the pages as JPEG images, made at build time with
  `pdftoppm` (Homebrew `poppler`). Without `pdftoppm` it falls back to the
  browser's PDF viewer, which a sandboxed frame does not show.
- A one-line hint, shown only when the page runs inside a frame: "If the
  download does not start, this preview blocks downloads: use Open it here,
  or open this page in a browser."

`ledger_check.py` skips the card and the `Full document:` lines: they state
file facts, not ledger claims.

## Measured results (2026-12-08, Chrome through Playwright, 5-page stand-in PDF)

| Where the page runs | Download | Open it here | Header link |
|---|---|---|---|
| Browser tab (file URL) | works | 5 of 5 pages shown | scrolls to the card |
| Frame, blob URL, `sandbox="allow-scripts"` (the Claude app preview) | nothing happens, no error | 5 of 5 pages shown | scrolls to the card |
| Frame, blob URL, `sandbox="allow-scripts allow-downloads"` | works | 5 of 5 pages shown | scrolls to the card |
| Frame, `srcdoc`, `sandbox="allow-scripts"` | nothing happens, no error | 5 of 5 pages shown | scrolls to the card |
| Frame, blob URL, no sandbox | works | 5 of 5 pages shown | scrolls to the card |

Re-measured on the real 11-page document (2.4 MB page): tab,
sandboxed blob frame and sandboxed `srcdoc` frame gave the same results as the
rows above (11 of 11 pages shown; download only in the tab). The other in-page
links ("Owners and timing", the skip link) did nothing in the sandboxed frames
until the script handled every `#link`; now they scroll in all three.
In Playwright, a sandboxed `srcdoc` frame set from `page.set_content()` crashed
Chrome (`site_instance_impl.cc` check failed): load the host page from a file
URL instead.

Before the page images, "Open it here" put the PDF in an inner frame. Chrome
showed the PDF in a tab and in an unsandboxed frame, and showed an empty
grey box with a broken-file icon in both sandboxed frames.

Not measured: Safari, Firefox, the Claude mobile apps, Outlook and Teams
previews. Re-run the test (below) when a viewer matters for the audience.

## Size

The page grows by the PDF (base64, about 1.33 times its size) plus about
210 KB per page for the images. Measured: a 276 KB, 5-page PDF took the page
from 24 KB to 1.4 MB. A 40-page document adds about 9 MB. Over about 30 pages,
pass `--no-page-images` and tell the reader that "Open it here" needs a
browser tab.

## How to re-test

Use any PDF. Open the page with Playwright in a tab and inside an iframe with
each sandbox value above. Click `#fd-download` and listen for the page's
`download` event. Click `#fd-open` and count `#fd-view img` elements with
`naturalWidth > 0`. Click `.mark__doc` and read the card's
`getBoundingClientRect().top`.
