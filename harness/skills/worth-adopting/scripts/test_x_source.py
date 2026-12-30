import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import x_source as xs  # noqa: E402

BASE = {"url": "https://x.com/a/status/1", "author": {"name": "A", "screen_name": "a"}, "created_at": "today"}


def test_article_keeps_every_block_link_code_and_picture_in_order():
    media = [{"media_id": "7", "media_info": {"original_img_url": "https://p/7.jpg"}},
             {"media_id": "8", "media_info": {"preview_image": {"original_img_url": "https://p/8.jpg"}}}]
    ents = [{"key": 0, "value": {"type": "LINK", "data": {"url": "https://l"}}},
            {"key": 1, "value": {"type": "MEDIA", "data": {"caption": "a chart", "mediaItems": [{"mediaId": "8"}]}}},
            {"key": 2, "value": {"type": "MARKDOWN", "data": {"markdown": "```\n/ship\n```"}}},
            {"key": 3, "value": {"type": "MEDIA", "data": {"mediaItems": [{"mediaId": "7"}]}}},
            {"key": 4, "value": {"type": "TWEET", "data": {"tweetId": "99"}}}]

    def block(text, kind="unstyled", key=None, length=0):
        ranges = [] if key is None else [{"key": key, "offset": 0, "length": length}]
        return {"text": text, "type": kind, "entityRanges": ranges}
    blocks = [block("One", "header-one"), block("see here", key=0, length=3), block(" ", "atomic", 1),
              block(" ", "atomic", 2), block(" ", "atomic", 3), block(" ", "atomic", 4)]
    lines, pics = xs.render({**BASE, "article": {"title": "T", "content": {"blocks": blocks, "entityMap": ents},
                                                 "media_entities": media}})
    text = "\n".join(lines)
    assert pics == ["https://p/8.jpg", "https://p/7.jpg"]
    for part in ("# T", "# One", "see here", "[link: see -> https://l]", "[picture 00] a chart", "/ship",
                 "[picture 01]", '[TWEET: {"tweetId": "99"}]'):
        assert part in text


def test_plain_post_keeps_text_pictures_and_quoted_post():
    lines, pics = xs.render({**BASE, "text": "hi", "media": {"photos": [{"url": "https://p/1.jpg"}]},
                             "quote": {"author": {"screen_name": "b"}, "text": "quoted"}})
    assert pics == ["https://p/1.jpg"] and {"hi", "[picture 00]", "quoted"} <= set(lines)


def test_fetch_opens_no_local_file():
    with pytest.raises(ValueError, match="not an https address"):
        xs.fetch("file:///etc/hosts")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")
def test_sheets_hold_pictures_of_mixed_size_and_colour_and_a_failed_one_is_named(tmp_path, monkeypatch):
    def fake(url):
        if url == "bad":
            raise OSError("404")
        size, fmt = url.split("/")
        return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=white:s={size}", "-frames:v", "1",
                               "-pix_fmt", fmt, "-f", "image2pipe", "-c:v", "mjpeg", "-"], capture_output=True, check=True).stdout
    monkeypatch.setattr(xs, "fetch", fake)
    pics = ["300x100/yuvj420p", "97x211/gray", "bad", "640x480/yuvj444p"]
    assert xs.save_pictures(pics, tmp_path) == [2]
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(tmp_path / "sheet_00.jpg"), "-vf", "scale=3:3:flags=area",
                          "-pix_fmt", "gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    assert [v > 25 for v in raw] == [True] * 3 + [False] * 6
