#!/usr/bin/env python3
"""Proves a rendered fleet page never shows tool jargon by default.

"Default visible" means what a reader sees without opening a fold: everything
inside a <details> element (its <summary> included — the whole fold is closed
on load, so none of it counts) and everything inside <script>/<style> is
stripped first. What is left is scanned for a short, deliberately curated list
of tool words that must never leak past a fold: enum names a session status
uses internally (DOING, TODO, WONTFIX, BLOCKED), the plan tool's own park and
land vocabulary (LAND PARKED, default-unresolved), file/command names a person
never types by hand (run_state, run.py), and the section sign — a debugging
tool's own footnote marker, never a sentence a person reads.

Attribute values (a button's copy-to-clipboard command, a title tooltip) are
never scanned: they are not text a reader sees without acting on the page, and
a "Copy retry command" button legitimately carries `run.py land ...` in its
copy payload — that is the actual command, not a word this page displays.

Usage: python3 plain_check.py FILE [FILE ...]
Prints one line per hit ("file: 'WORD' in default-visible text: ...context...")
and exits 1 if anything is found, unreadable, or empty. Exits 0 only when
every file was read, held text, and came back clean.
"""
import sys
from html.parser import HTMLParser

BANNED = ["DOING", "TODO", "WONTFIX", "BLOCKED", "LAND PARKED",
          "run_state", "run.py", "default-unresolved", "§"]
FOLDED_TAGS = {"details", "script", "style"}
CONTEXT = 40


class VisibleText(HTMLParser):
    """Collects text nodes, skipping anything nested inside a folded tag.

    A stack of open folded tags (not a bool) so a <details> nested inside
    another <details> — a page can nest one fold inside the
    card's "Details and evidence" fold — stays hidden until the OUTER one
    closes too, not just the inner one.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._open_folds = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in FOLDED_TAGS:
            self._open_folds.append(tag)

    def handle_startendtag(self, tag, attrs):
        pass  # self-closing (<br/>, <img/>) carries no text of its own

    def handle_endtag(self, tag):
        if tag not in FOLDED_TAGS:
            return
        for i in range(len(self._open_folds) - 1, -1, -1):
            if self._open_folds[i] == tag:
                del self._open_folds[i]
                break

    def handle_data(self, data):
        if not self._open_folds:
            self.parts.append(data)


def visible_text(html):
    parser = VisibleText()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts)


def find_hits(path):
    """-> (hits, error). `hits` is a list of (word, context); `error` is a
    reason string, or None. Exactly one of them is truthy-relevant: an error
    means `hits` was never computed, not that it is empty."""
    try:
        with open(path, encoding="utf-8") as f:
            html = f.read()
    except OSError as exc:
        return None, "cannot read: %s" % exc
    if not html.strip():
        return None, "empty file — nothing was rendered here"
    text = visible_text(html)
    hits = []
    for word in BANNED:
        start = 0
        while True:
            i = text.find(word, start)
            if i < 0:
                break
            ctx = text[max(0, i - CONTEXT):i + len(word) + CONTEXT].replace("\n", " ")
            hits.append((word, ctx))
            start = i + len(word)
    return hits, None


def main(argv):
    if not argv:
        print("usage: plain_check.py FILE [FILE ...]", file=sys.stderr)
        return 1
    ok = True
    for path in argv:
        hits, error = find_hits(path)
        if error:
            print("%s: %s" % (path, error), file=sys.stderr)
            ok = False
            continue
        for word, ctx in hits:
            print("%s: %r in default-visible text: ...%s..." % (path, word, ctx))
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
