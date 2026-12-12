#!/usr/bin/env python3
"""Phone-preview lint for the layered pack (build_pack.py output).

    pack_lint.py PACK.html [--ledger LEDGER.md]

The iPhone file preview (AirDrop, Mail, Files) runs no script and loads nothing from outside
the file. These rules were each found on a real iPhone (owner tests, 2026-12-08/09). Exit 1 on
any FAIL. Standard library plus ffprobe.
"""
import base64
import html
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ledger_check import html_text, load, numbers  # noqa: E402

fails = []


def check(ok, msg):
    print(('  ok   ' if ok else '  FAIL ') + msg)
    if not ok:
        fails.append(msg)


def outside_templates(s):
    return re.sub(r'(?is)<template\b.*?</template>', ' ', s)


def lint(path, ledger=None):
    s = open(path, encoding='utf-8').read()
    bare = outside_templates(re.sub(r'(?is)<(script|style)[^>]*>.*?</\1>', ' ', s))
    visible = html.unescape(re.sub(r'<[^>]+>', ' ', bare))

    # one file, nothing beside it
    ext = [u for u in re.findall(r'\b(?:src|href|poster)="([^"]*)"', s) if not re.match(r'(data:|#|$)', u)]
    ext += re.findall(r'url\((?![\'"]?data:)([^)]*)\)', s)
    check(not ext, f'one file: no outside resource ({ext[:3]})')
    check(not re.search(r'(?i)\b(sent|send) (with|alongside)|open (this file|it) in safari|separate(ly)? file', visible),
          'no text points to a second file or to "open in Safari" (an iPhone cannot hand a received HTML file to Safari)')
    # viewport
    vp = re.search(r'<meta name="viewport" content="([^"]*)"', s)
    check(bool(vp) and 'viewport-fit' not in vp.group(1), 'viewport without viewport-fit=cover (it slides the page under the preview bar)')
    # video
    vids = re.findall(r'<video\b[^>]*>', s)
    check(len(vids) <= 1, f'at most one <video> ({len(vids)})')
    if vids:
        v = vids[0]
        check(all(a in v for a in ('controls', 'playsinline', 'preload="none"')), 'video has native controls, playsinline, preload="none"')
        check(not re.search(r'<track\b', bare), 'no <track> in the markup (it stops playback in the preview; subtitles live in a <template>)')
        srcs = re.findall(r'<source src="data:video/mp4;base64,([^"]+)" type="video/mp4">', s)
        check(len(srcs) == 1, 'exactly one data-URI MP4 <source>')
        if srcs:
            with tempfile.NamedTemporaryFile(suffix='.mp4', delete=False) as f:
                f.write(base64.b64decode(srcs[0]))
                mp4 = f.name
            st = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', mp4], capture_output=True, text=True, check=True).stdout)['streams']
            vs = [x for x in st if x['codec_type'] == 'video']
            au = [x for x in st if x['codec_type'] == 'audio']
            check(len(vs) == 1 and vs[0]['codec_name'] == 'h264' and vs[0].get('profile') in ('High', 'Main', 'Constrained Baseline') and vs[0].get('level', 99) <= 40,
                  f'video is H.264 at level 4.0 or below ({[(x["codec_name"], x.get("profile"), x.get("level")) for x in vs]})')
            check(len(au) == 1 and au[0]['codec_name'] == 'aac', 'one AAC audio stream')
            check(len(st) == len(vs) + len(au), f'no other streams in the MP4 ({[x["codec_type"] for x in st]})')
            head = open(mp4, 'rb').read(1 << 20)
            check(0 <= head.find(b'moov') < (head.find(b'mdat') if b'mdat' in head else 1 << 30), 'faststart: moov before mdat')
            os.unlink(mp4)
    check(not re.search(r'<a\b[^>]*href="data:video', s), 'no link to a data-URI video (does not play in the preview)')
    check(not re.search(r'<(object|embed)\b', s, re.I), 'no <object> or <embed> (does not play in the preview)')
    # slides full screen without script
    if 'id="mx-strip"' in s:
        check(bool(re.search(r'<input type="checkbox" class="mx-fs-cb"', s)) and s.count('for="mx-fs-cb"') >= 2, 'slides full screen is a CSS checkbox with an open and a close label')
        check(bool(re.search(r'html:not\(\.mx-js\) \.mx-fs-cb:checked ~ \.mx-strip\{padding:calc\(env\(safe-area-inset-top,0px\) \+ 64px\)', s)),
              'script-off full screen keeps a 64 px top margin (the preview bar covers the top)')
        check(bool(re.search(r'html:not\(\.mx-js\) \.mx-fs-cb:checked ~ \.mx-fs-x\{[^}]*bottom:', s)), 'script-off Close sits at the bottom')
    # in-page links: targets exist, and script handles them (plain #links fail in app preview frames)
    ids = set(re.findall(r'\bid="([^"]+)"', s))
    miss = sorted({h for h in re.findall(r'href="#([^"]+)"', bare)} - ids)
    check(not miss, f'every in-page link has its target ({miss[:5]})')
    check("a[href^=\"#\"]" in s and 'preventDefault' in s, 'a script handles in-page links (no address change)')
    # numbers trace to the ledger
    if ledger:
        have = numbers(load(Path(ledger)))
        cover = re.search(r'<h1 class="mx-anchor"[^>]*>(.*?)</h1>', s, re.S)
        parts = {'cover': html_text(cover.group(1)) if cover else ''}
        for m in re.finditer(r'id="mx-doc-([^"]+)"[^>]*data-derived="1"><template[^>]*>(.*?)</template>', s, re.S):
            parts[m.group(1)] = html_text(m.group(2))
        for k, b in re.findall(r'srclang="([^"]+)"[^>]*src="data:text/vtt;base64,([^"]+)"', s)[:1]:
            parts['subtitles ' + k] = '\n'.join(x for x in base64.b64decode(b).decode().split('\n') if '-->' not in x)
        for k, t in parts.items():
            bad = sorted(numbers(t) - have, key=lambda x: (len(x), x))
            check(not bad, f'every number in {k} is in the ledger ({bad[:8]})')
    print('PASS' if not fails else f'FAILED {len(fails)}')
    return 1 if fails else 0


if __name__ == '__main__':
    a = sys.argv[1:]
    if not a:
        raise SystemExit(__doc__)
    led = a[a.index('--ledger') + 1] if '--ledger' in a else None
    sys.exit(lint(a[0], led))
