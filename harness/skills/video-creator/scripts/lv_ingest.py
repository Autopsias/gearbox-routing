"""ingest: an article, web page or PDF to source/article.md and assets/."""

from lv_deps import dep
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from html import unescape
from pathlib import Path

from lv_common import sh

IMG_TOKENS = r"(?is)(<img\b[^>]*>|<h[1-4]\b[^>]*>.*?</h[1-4]>|<p\b[^>]*>.*?</p>|<li\b[^>]*>.*?</li>|<figcaption\b[^>]*>.*?</figcaption>)"


class Ingest:
    """One ingest run: the images saved so far (imgs) and the markdown lines (md)."""

    def __init__(self, d, src):
        self.d, self.src = Path(d), src
        self.imgs, self.md = [], []
        self.web = bool(re.match(r"https?://", src))
        self.folder = None if self.web else Path(src).resolve().parent  # a saved page: relative image paths are relative to its folder
        self.heading = ""

    def save_img(self, data, ext, ctx, alt=""):
        n = len(self.imgs) + 1
        f = self.d / "assets" / f"img-{n:02d}{ext}"
        f.write_bytes(data)
        w, h = self.size_of(data, ext, f)
        self.imgs.append({"file": f"assets/{f.name}", "width": w, "height": h, "alt": alt, "context": ctx})
        self.md.append(f"\n[IMAGE {n}: assets/{f.name} · {w}x{h} · {alt or 'no alt text'}]\n")

    @staticmethod
    def size_of(data, ext, f):
        w = h = None
        if ext == ".svg" and (m := re.search(rb'viewBox="[\d.\s-]*?([\d.]+)\s+([\d.]+)"', data)):
            w, h = float(m.group(1)), float(m.group(2))
        if not w:  # ffprobe reads every picture format, also a WebP file with the name .png
            try:
                w, h = map(
                    int, sh(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(f)]).stdout.split(",")[:2]
                )
            except (subprocess.SubprocessError, OSError, ValueError):
                pass
        return w, h

    def fetch(self, u):
        if re.match(r"(https?|data):", u):
            return urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=60).read()
        if self.folder is None:
            raise ValueError("relative image path on a web page")
        p = urllib.parse.unquote(urllib.parse.urlparse(u).path)
        f = (self.folder / p.lstrip("/")).resolve()
        if u.startswith("file:") or not f.is_relative_to(self.folder):  # a saved page may only use images in its own folder
            raise ValueError(f"image outside the saved page's folder: {u}")
        return f.read_bytes()

    def pdf(self):
        pymupdf = dep("pymupdf")

        doc = pymupdf.open(self.src)
        seen = set()
        for pno, page in enumerate(doc):
            self.md.append(f"\n<!-- page {pno + 1} -->\n" + page.get_text())
            for im in page.get_images(full=True):
                if im[0] in seen:
                    continue
                seen.add(im[0])
                x = doc.extract_image(im[0])
                if x["width"] < 300 or x["height"] < 200:
                    continue  # icons, rules, logos
                self.save_img(x["image"], "." + x["ext"], f"page {pno + 1}")

    def raw_page(self):
        if self.web:
            req = urllib.request.Request(self.src, headers={"User-Agent": "Mozilla/5.0 video-creator"})
            return urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "ignore")
        return Path(self.src).read_text(errors="ignore")

    def page(self):
        raw = self.raw_page()
        if not re.search(r"<(html|body|p|div)\b", raw, re.I):
            self.md.append(raw)
            return
        body = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header)\b.*?</\1>", " ", raw)
        for tok in re.split(IMG_TOKENS, body):
            if not tok or not tok.startswith("<"):
                continue
            if tok.lower().startswith("<img"):
                self.image(tok)
            else:
                self.text_token(tok)

    def image(self, tok):
        src = self.src
        m = re.search(r'src="([^"]+)"', tok)
        alt = re.search(r'alt="([^"]*)"', tok)
        if not m:
            return
        u = unescape(m.group(1))
        proxied = urllib.parse.urljoin(src, u) if self.web else u
        q = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)
        if "url" in q:
            u = q["url"][0]  # Next.js image proxy -> original file
        u = urllib.parse.urljoin(src, u) if self.web else u
        data = None
        for cand in dict.fromkeys([u, proxied]):  # original first, the site's own proxy as fallback
            try:
                data = self.fetch(cand)
                break
            except (OSError, ValueError) as e:  # URLError, HTTPError and timeouts are OSError
                err = e
        if data is None:
            self.md.append(f"\n[IMAGE not downloaded: {u} ({err})]\n")
            return
        if data[:4] == b"\x89PNG":
            u = u if u.lower().endswith(".png") else u + ".png"
        elif data[:4] == b"RIFF":
            u += ".webp"
        elif data[:3] == b"\xff\xd8\xff":
            u += ".jpg"
        ext = os.path.splitext(urllib.parse.urlparse(u).path)[1].lower() or ".png"
        if len(data) > 8000:
            self.save_img(data, ext, self.heading, unescape(alt.group(1)) if alt else "")

    def text_token(self, tok):
        text = unescape(re.sub(r"(?s)<[^>]+>", "", tok)).strip()
        if not text:
            return
        heading = re.match(r"(?i)<h(\d)", tok)
        if heading:
            self.heading = text
            self.md.append("\n" + "#" * int(heading.group(1)) + " " + text + "\n")
        elif tok.lower().startswith("<li"):
            self.md.append("- " + text)
        elif tok.lower().startswith("<figcaption"):
            self.md.append(f"*Figure caption: {text}*")
        else:
            self.md.append(text + "\n")


def cmd_ingest(d, src):
    d = Path(d)
    (d / "source").mkdir(parents=True, exist_ok=True)
    (d / "assets").mkdir(exist_ok=True)
    run = Ingest(d, src)
    if src.lower().endswith(".pdf"):
        run.pdf()
    else:
        run.page()
    (d / "source" / "article.md").write_text(f"Source: {src}\n\n" + "\n".join(run.md))
    (d / "source" / "images.json").write_text(json.dumps(run.imgs, indent=1))
    words = len(" ".join(run.md).split())
    print(f"ingested {words} words, {len(run.imgs)} images -> {d / 'source' / 'article.md'}; look at every image in assets/ before scripting")
