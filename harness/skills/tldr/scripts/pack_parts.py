"""Matrioska parts: the phone video, the slides and the small drawings (split from build_pack.py)."""
import base64
import glob
import html
import io
import json
import os
import subprocess
import tempfile

E = html.escape


def b64(b):
    return base64.b64encode(b).decode()


# ---------- the video (from `lv.py phone`) ----------
def watch_media(vdir):
    """The phone export plays natively with scripts off. Other voices are small AAC files the script swaps in.
    Subtitles go in a <template>: a <track> in the markup stops the iPhone file preview from playing the video."""
    try:
        with open(os.path.join(vdir, 'lesson.json'), encoding='utf-8') as f:
            lesson = json.load(f)
    except (OSError, ValueError) as e:
        raise SystemExit(f'video: cannot read lesson.json in {vdir} (run lv.py phone first): {e}')
    voices = list(lesson['voices'])

    def ts(t):
        return '%02d:%02d:%06.3f' % (t // 3600, t % 3600 // 60, t % 60)

    tracks = ''.join(
        f'<track kind="subtitles" srclang="{k}" label="{E(lesson["voices"][k]["name"])}" src="data:text/vtt;base64,'
        + b64(('WEBVTT\n\n' + '\n\n'.join(f'{ts(a)} --> {ts(b)}\n{t}' for a, b, t in lesson['subs'][k]) + '\n').encode()) + '">'
        for k in voices if k in lesson.get('subs', {}))
    poster = 'data:image/jpeg;base64,' + b64(open(os.path.join(vdir, 'poster.jpg'), 'rb').read())
    vid = b64(open(os.path.join(vdir, 'video.mp4'), 'rb').read())
    audios = ''.join(f'<audio id="mx-voice-{k}" preload="none" src="data:audio/mp4;base64,{b64(open(os.path.join(vdir, f"voice-{k}.m4a"), "rb").read())}"></audio>'
                     for k in voices[1:])
    btns = ''.join(f'<button type="button" data-voice="{k}" aria-pressed="{str(i == 0).lower()}">{E(lesson["voices"][k]["name"])}</button>' for i, k in enumerate(voices))
    markup = (f'<figure class="mx-video"><video id="mx-v" controls playsinline preload="none" poster="{poster}" aria-label="{E(lesson["title"])}">'
              f'<source src="data:video/mp4;base64,{vid}" type="video/mp4"></video></figure><template id="mx-tracks">{tracks}</template>')
    meta = f'<div class="mx-voice" id="mx-voice" hidden><span>Voice</span>{btns}</div>{audios}'
    return markup, meta, lesson


def deck_slides(pdf):
    """Slides as WebP quality 76 from the PDF at 120 dpi: about half the size of JPEG, shown by every current browser and the iPhone preview."""
    from PIL import Image
    d = tempfile.mkdtemp()
    subprocess.run(['pdftoppm', '-r', '120', '-png', pdf, d + '/s'], check=True)
    out = []
    for f in sorted(glob.glob(d + '/s*.png')):
        b = io.BytesIO()
        Image.open(f).convert('RGB').save(b, 'WEBP', quality=76, method=6)
        out.append(b64(b.getvalue()))
    return out


# ---------- page parts ----------
def rings(n, total, size=52):
    c = size / 2
    step = (c - 3) / total
    out = [f'<svg class="mx-rings" viewBox="0 0 {size} {size}" aria-hidden="true">']
    for i in range(1, n + 1):
        here = i == n
        out.append(f'<circle cx="{c}" cy="{c}" r="{c - 1.5 - (i - 1) * step:.1f}" fill="{"#FFF0E6" if here else "none"}" '
                   f'stroke="{"#FF5A00" if here else "#D3CFC6"}" stroke-width="{1.8 if here else 1.3}"/>')
    return ''.join(out) + '</svg>'


def doll(n, on):
    h = 14 + n * 4
    w = h * 22 / 32
    f, st = ('#FFE3CE', '#FF5A00') if on else ('#fff', '#C9C5BC')
    return (f'<svg viewBox="0 0 22 32" width="{w:.0f}" height="{h}" aria-hidden="true">'
            f'<path d="M3 27C3 17 6 14 11 14S19 17 19 27C19 30 15 31 11 31S3 30 3 27Z" fill="{f}" stroke="{st}" stroke-width="1.5"/>'
            f'<circle cx="11" cy="8.5" r="6.5" fill="{f}" stroke="{st}" stroke-width="1.5"/></svg>')


def slides_body(slides):
    """The deck strip: a CSS checkbox gives script-off full screen (64 px top, Close at the bottom)."""
    k = len(slides)
    deck = ''.join(f'<figure class="mx-slide"><img loading="lazy" decoding="async" width="1600" height="900" alt="Slide {i + 1} of {k}" '
                   f'src="data:image/webp;base64,{s}"><figcaption>{i + 1} / {k}</figcaption></figure>' for i, s in enumerate(slides))
    fs = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 4h6v2H6v4H4zm10 0h6v6h-2V6h-4zM4 14h2v4h4v2H4zm14 0h2v6h-6v-2h4z"/></svg>'
    return (f'<div class="mx-deck" id="mx-deck"><input type="checkbox" class="mx-fs-cb" id="mx-fs-cb" aria-label="Show the slides full screen">'
            f'<label for="mx-fs-cb" class="mx-fsbtn mx-fs-lab">{fs}Full screen</label>'
            f'<div class="mx-strip" id="mx-strip" tabindex="0" aria-label="Slides">{deck}</div>'
            '<label for="mx-fs-cb" class="mx-fs-x" aria-label="Close full screen">✕ Close</label>'
            '<p class="mx-fs-tip">Swipe sideways for the next slide · turn your phone for a bigger view</p>'
            f'<div class="mx-strip__nav" id="mx-strip-nav" hidden><button type="button" class="mx-round" id="mx-prev" aria-label="Previous slide">←</button><span id="mx-count">1 / {k}</span>'
            f'<button type="button" class="mx-round" id="mx-next" aria-label="Next slide">→</button><button type="button" class="mx-fsbtn" id="mx-fs-open">{fs}Full screen</button></div>'
            f'<div class="mx-lb" id="mx-lb" role="dialog" aria-modal="true" aria-label="Slides, full screen" hidden>'
            f'<div class="mx-lb__top"><span id="mx-lb-count">1 / {k}</span><span class="mx-lb__tip" id="mx-lb-tip">Turn your phone sideways for a bigger view</span>'
            '<button type="button" class="mx-lb__x" id="mx-lb-close" aria-label="Close full screen">✕</button></div>'
            '<div class="mx-lb__stage" id="mx-lb-stage"><img id="mx-lb-img" alt=""></div>'
            '<button type="button" class="mx-lb__nav mx-lb__nav--p" id="mx-lb-prev" aria-label="Previous slide">←</button>'
            '<button type="button" class="mx-lb__nav mx-lb__nav--n" id="mx-lb-next" aria-label="Next slide">→</button></div>'
            '<p class="mx-help mx-strip__hint">Swipe or scroll sideways to move through the slides.</p></div>')
