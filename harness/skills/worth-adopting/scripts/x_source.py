#!/usr/bin/env python3
"""Save one X post or long X article as text, with its pictures on contact sheets.

Usage: x_source.py <post url> <out-dir>

Writes <out-dir>/source.md, <out-dir>/pictures/NN.jpg and <out-dir>/sheet_NN.jpg (9 pictures each).
Reads the public mirror api.fxtwitter.com. A thread gives only the post in the URL. Needs ffmpeg for the sheets.
"""
import json
import re
import subprocess
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HEAD = {"header-one": "# ", "header-two": "## ", "header-three": "### ",
        "unordered-list-item": "- ", "ordered-list-item": "1. ", "blockquote": "> "}


def fetch(url):
    if not url.startswith("https://"):  # the mirror's answer is outside data: urllib also opens file://
        raise ValueError(f"not an https address: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def media_url(m):
    info = m.get("media_info") or {}
    return info.get("original_img_url") or (info.get("preview_image") or {}).get("original_img_url")


def render(tweet):
    """Return (markdown lines, [picture url in reading order])."""
    out = [f"URL: {tweet['url']}", f"Author: {tweet['author']['name']} @{tweet['author']['screen_name']}",
           f"Date: {tweet['created_at']}", "Method: api.fxtwitter.com", ""]
    art, pics = tweet.get("article"), []
    if not art:
        out.append(tweet.get("text") or "")
        media = tweet.get("media") or {}
        pics = [p["url"] for p in media.get("photos") or []] + [v["thumbnail_url"] for v in media.get("videos") or []]
        out += [f"[picture {i:02d}]" for i in range(len(pics))]
        if tweet.get("quote"):
            out += ["", f"Quoted post, @{tweet['quote']['author']['screen_name']}:", tweet["quote"].get("text") or ""]
        return out, pics
    out += [f"# {art['title']}", ""]
    ents = art["content"].get("entityMap") or {}
    ents = {str(e["key"]): e["value"] for e in ents} if isinstance(ents, list) else ents
    urls = {str(m.get("media_id")): media_url(m) for m in art.get("media_entities") or []}
    for b in art["content"]["blocks"]:
        text, extra = b["text"], []
        for r in b.get("entityRanges") or []:
            e = ents.get(str(r["key"])) or {}
            d = e.get("data") or {}
            for item in d.get("mediaItems") or []:
                extra.append(f"[picture {len(pics):02d}] {d.get('caption', '')}".rstrip())
                pics.append(urls.get(str(item["mediaId"])))
            if e.get("type") == "MARKDOWN":
                extra.append(d.get("markdown", ""))
            elif d.get("url"):
                extra.append(f"[link: {text[r['offset']:r['offset'] + r['length']]} -> {d['url']}]")
            elif not d.get("mediaItems") and e.get("type") != "DIVIDER":
                extra.append(f"[{e.get('type', 'unknown part')}: {json.dumps(d)[:300]}]")
        out += [(HEAD.get(b["type"], "") + text).rstrip(), *extra, ""]
    return out, pics


def save_pictures(pics, out):
    """Download the pictures; return the numbers that failed."""
    folder = out / "pictures"
    folder.mkdir(parents=True, exist_ok=True)

    def one(item):
        i, url = item
        try:
            (folder / f"{i:02d}.jpg").write_bytes(  # single-writer: one run, one folder
                fetch(url))  # path-contained: the name is a number
        except (OSError, TypeError, ValueError, AttributeError):
            return i
        # one size and one pixel format: ffmpeg starts a new sheet, and loses pictures, when either changes
        done = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(folder / f"{i:02d}.jpg"), "-vf",
                               "scale=880:660:force_original_aspect_ratio=decrease,pad=880:660:(ow-iw)/2:(oh-ih)/2,setsar=1,format=rgb24",
                               str(folder / f"{i:02d}.png")], capture_output=True, text=True)
        return i if done.returncode else None
    with ThreadPoolExecutor(8) as ex:
        bad = [i for i in ex.map(one, enumerate(pics)) if i is not None]
    good = [i for i in range(len(pics)) if i not in bad]
    for n in range(0, len(good), 9):
        args = [a for i in good[n:n + 9] for a in ("-i", str(folder / f"{i:02d}.png"))]
        k = len(good[n:n + 9])
        graph = "".join(f"[{j}:v]" for j in range(k)) + f"concat=n={k}:v=1[a];[a]tile=3x3[o]"
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args, "-filter_complex", graph, "-map", "[o]", "-frames:v", "1",
                        str(out / f"sheet_{n // 9:02d}.jpg")], check=True)
    for p in folder.glob("*.png"):
        p.unlink()
    return bad


def main(argv):
    m = re.search(r"(?:x|twitter)\.com/(\w+)/status/(\d+)", argv[1]) if len(argv) == 3 else None
    if not m:
        sys.exit(__doc__)
    out = Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    data = json.loads(fetch(f"https://api.fxtwitter.com/{m[1]}/status/{m[2]}").decode("utf-8"))
    if not data.get("tweet"):
        sys.exit(f"x_source: the mirror gave no post ({data.get('code')} {data.get('message')}); ask for a paste")
    lines, pics = render(data["tweet"])
    (out / "source.md").write_text("\n".join(lines) + "\n", encoding="utf-8")  # single-writer: one run, one folder
    bad = save_pictures(pics, out) if pics else []
    print(f"x_source: {len(lines)} lines, {len(pics) - len(bad)} of {len(pics)} pictures"
          + (f"; NOT saved: {bad}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
