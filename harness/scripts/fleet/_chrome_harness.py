"""Headless Chrome driver helpers for Fleet renderer tests."""
import os
import selectors
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import unquote

CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
]


def find_chrome():
    for path in CHROME_CANDIDATES:
        if Path(path).exists():
            return path
    return shutil.which("google-chrome") or shutil.which("chromium")


def _flags(profile, dark):
    out = ["--headless=new", "--disable-gpu", "--no-sandbox", "--disable-extensions",
           "--no-first-run", "--no-default-browser-check", "--disable-sync",
           # CI runs with an empty HOME: without this, macOS shows a
           # "Keychain Not Found" dialog on the desktop for every launch.
           "--use-mock-keychain",
           "--allow-file-access-from-files", "--hide-scrollbars",
           "--force-device-scale-factor=1", "--virtual-time-budget=4000",
           "--user-data-dir=%s" % profile]
    if dark:
        # measured on Chrome 153: 0 == prefers-color-scheme: dark
        out.append("--blink-settings=preferredColorScheme=0")
    else:
        # measured on Chrome 153: 1 == prefers-color-scheme: light (no flag follows macOS)
        out.append("--blink-settings=preferredColorScheme=1")
    return out


def _harness(tmp, page, width, height):
    """The page inside a fixed-width iframe.

    macOS clamps a Chrome window to ~500 px, so --window-size cannot give a real
    400 px viewport; an iframe can, and the inner document measures itself.
    """
    path = tmp / ("harness-%s-%s.html" % (width, page.stem))
    path.write_text(
        '<!doctype html><html><head><meta charset="utf-8"><style>'
        'html,body{margin:0;padding:0;background:#f9f9f7}'
        '@media (prefers-color-scheme: dark){html,body{background:#0d0d0d}}'
        'iframe{display:block;border:0;width:%dpx;height:%dpx}</style></head><body>'
        '<iframe id="f" src="%s"></iframe><script>addEventListener("load",function(){'
        'var f=document.getElementById("f"),d=f.contentDocument;'
        'document.documentElement.setAttribute("data-probe",'
        'd.documentElement.scrollWidth+"/"+f.contentWindow.innerWidth+"/"+'
        'd.documentElement.scrollHeight+"/"+getComputedStyle(d.body).backgroundColor);'
        '});</script></body></html>' % (width, height, page.as_uri()),
        encoding="utf-8")
    return path


def _run(cmd, done, timeout=90):
    """Chrome does not exit after --dump-dom/--screenshot; stop it once it is done."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    assert proc.stdout is not None
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ)
    buf, deadline = b"", time.time() + timeout
    try:
        while time.time() < deadline:
            for _ in sel.select(timeout=0.5):
                buf += os.read(proc.stdout.fileno(), 1 << 16)
            if done(buf):
                return buf.decode("utf-8", "replace")
            if proc.poll() is not None and not sel.select(timeout=0):
                break
    finally:
        sel.close()
        proc.kill()
        proc.wait(timeout=20)
        proc.stdout.close()
    return buf.decode("utf-8", "replace")


def interact(chrome, tmp, page, body_js, width=1280):
    """Load the page in Chrome, run body_js against it, read back what it says."""
    path = tmp / ("interact-%s.html" % page.stem)
    path.write_text(
        '<!doctype html><html><head><meta charset="utf-8"><style>'
        'iframe{border:0;width:%dpx;height:1400px}</style></head><body>'
        '<iframe id="f" src="%s"></iframe><script>addEventListener("load",function(){'
        'var f=document.getElementById("f"),d=f.contentDocument,w=f.contentWindow;'
        'var out;try{out=(function(){%s})();}catch(e){out="ERROR "+e.message;}'
        'document.documentElement.setAttribute("data-probe",'
        'encodeURIComponent(String(out)));});</script></body></html>'
        % (width, page.as_uri(), body_js), encoding="utf-8")
    out = _run([chrome] + _flags(tmp / "profile", False) +
               ["--window-size=%d,1440" % (width + 120), "--dump-dom", path.as_uri()],
               lambda b: b'data-probe="' in b)
    assert 'data-probe="' in out, "Chrome ran nothing for %s" % page
    return unquote(out.split('data-probe="', 1)[1].split('"', 1)[0])


def measure(chrome, tmp, page, width, dark=False, height=1000):
    harness = _harness(tmp, page, width, height)
    out = _run([chrome] + _flags(tmp / "profile", dark) +
               ["--window-size=%d,%d" % (max(width + 120, 520), height + 40),
                "--dump-dom", harness.as_uri()],
               lambda b: b'data-probe="' in b)
    assert 'data-probe="' in out, "Chrome produced no measurement for %s" % page
    raw = out.split('data-probe="', 1)[1].split('"', 1)[0]
    sw, iw, sh, bg = raw.split("/", 3)
    return int(sw), int(iw), int(sh), bg


def screenshot(chrome, tmp, page, width, dark, dest, height):
    harness = _harness(tmp, page, width, height)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    _run([chrome] + _flags(tmp / "profile", dark) +
         ["--window-size=%d,%d" % (max(width + 120, 520), height),
          "--screenshot=%s" % dest, harness.as_uri()],
         lambda _b: dest.exists() and dest.stat().st_size > 0)
    assert dest.exists() and dest.stat().st_size > 0, "no screenshot at %s" % dest
    try:                                    # crop the macOS window-width padding off
        from PIL import Image
        with Image.open(dest) as img:
            if img.width > width:
                img.crop((0, 0, width, img.height)).save(dest)
    except ImportError:                     # keep the uncropped shot
        pass
    return dest
