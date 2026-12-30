"""The review page of a draft: the video, and for each scene the picture, the words, the facts with their passage, and one note field."""

import base64
import html
import json
import re
import shutil
import subprocess
from pathlib import Path

from lv_common import put, read_json

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Draft: __TITLE__</title><style>
*{box-sizing:border-box}body{margin:0;background:#eceef1;color:#16181c;font:16px/1.5 -apple-system,"Segoe UI",system-ui,sans-serif;padding-bottom:96px}main{max-width:1100px;margin:0 auto;padding:28px 20px}
h1{font-size:28px;line-height:1.2;margin:0 0 6px}p{margin:0}.soft{color:#555b66}video{width:100%;border-radius:10px;margin:18px 0;background:#000;display:block}
article{background:#fff;border-radius:12px;padding:16px;margin-top:14px;display:grid;grid-template-columns:300px 1fr;gap:18px}article img{width:100%;border-radius:6px;display:block}
button{font:inherit;font-weight:600;min-height:44px;padding:8px 16px;border-radius:10px;border:1px solid #868c97;background:#fff;cursor:pointer}button.main{background:#0b57d0;border-color:#0b57d0;color:#fff}.jump{margin-top:8px;width:100%}
ul{margin:8px 0 0;padding-left:20px;font-size:15px;color:#444a55}textarea{width:100%;font:inherit;min-height:44px;margin-top:10px;padding:9px 12px;border:1px solid #868c97;border-radius:10px}
.bar{position:fixed;inset:auto 0 0 0;background:#fff;border-top:1px solid #c9ccd2;padding:12px 20px;display:flex;gap:10px;justify-content:flex-end;align-items:center;flex-wrap:wrap}:focus-visible{outline:3px solid #0b57d0;outline-offset:2px}
@media(max-width:760px){article{grid-template-columns:1fr}}</style></head><body><main><h1>Draft: __TITLE__</h1>
<p class="soft">Check the story, the facts and the pictures now. The draft is small and moves less smoothly than the final video. Write a note only where something is wrong.</p>
<video id="v" controls playsinline preload="metadata" src="data:video/mp4;base64,__VIDEO__"></video>__ROWS__</main>
<div class="bar"><span id="msg" class="soft" role="status"></span><button id="notes">Copy my notes</button><button class="main" id="ok">Copy “approved”</button></div>
<script>const v=document.getElementById("v"),K="draft-__KEY__",T=[...document.querySelectorAll("textarea")];let S={};try{S=JSON.parse(localStorage.getItem(K))||{}}catch(e){}
T.forEach(t=>{t.value=S[t.id]||"";t.oninput=()=>{S[t.id]=t.value;try{localStorage.setItem(K,JSON.stringify(S))}catch(e){}}});
document.querySelectorAll(".jump").forEach(b=>b.onclick=()=>{v.currentTime=+b.dataset.t;v.scrollIntoView({block:"center"});v.play()});
async function put(x){let ok=false;try{await navigator.clipboard.writeText(x);ok=true}catch(e){const a=document.createElement("textarea");a.value=x;document.body.append(a);a.select();ok=document.execCommand("copy");a.remove()}document.getElementById("msg").textContent=ok?"Copied. Paste it in the chat.":x}
const notes=()=>T.filter(t=>t.value.trim()).map(t=>"- "+t.id+": "+t.value.trim()).join("\\n");
document.getElementById("notes").onclick=()=>put(notes()?"Notes on the draft “__TITLE__”:\\n"+notes():"No notes on the draft “__TITLE__”.");
document.getElementById("ok").onclick=()=>put("The draft “__TITLE__” is approved."+(notes()?" Change only this:\\n"+notes():""));</script></body></html>"""


LIMIT = 12  # of 255 grey steps at any point; the same scene drawn twice differs by 4 at most, a changed one by 150 or more


def b64(p):
    return base64.b64encode(Path(p).read_bytes()).decode()


def keep_seen(d):
    """The owner saw the last draft: the next page marks what changed from it."""
    now, seen = Path(d) / "draft" / "now", Path(d) / "draft" / "seen"
    if (now / "say.json").is_file():  # written last: the page of that draft was complete
        shutil.rmtree(seen, ignore_errors=True)
        now.rename(seen)  # single-writer: one run owns its project folder


def grey(p):
    """a picture as 64 x 36 grey points: enough to see that something in it changed"""
    return subprocess.run(["ffmpeg", "-v", "error", "-i", str(p), "-vf", "scale=64:36:flags=area,format=gray", "-f", "rawvideo", "-"], check=True, capture_output=True).stdout


def words(sc):
    """what the viewer hears in a scene, and the question at its end"""
    return [sc["say"], sc.get("check")]


def what_changed(sc, new, seen):
    """"New scene", "Other words" or "Other picture" against the draft that the owner saw; "" when the scene is the same"""
    old, said = seen / f"{sc['id']}.jpg", read_json(seen / "say.json")
    if sc["id"] not in said or not old.is_file():
        return "New scene"
    a, b = grey(new), grey(old)
    out = ["Other words"] if said[sc["id"]] != words(sc) else []
    if len(a) != len(b) or max(abs(x - y) for x, y in zip(a, b)) > LIMIT:
        out.append("Other picture")
    return ", ".join(out)


def write_page(d, F, T, o):
    """One self-contained HTML file: it plays from disk and on a phone."""
    at = {s["id"]: s for s in T["scenes"]}
    rows, news, now, seen = [], [], o / "now", o / "seen"
    shutil.rmtree(now, ignore_errors=True)
    now.mkdir()
    for n, sc in enumerate(F["scenes"], 1):
        s = at[sc["id"]]
        img = o / f"s{n}.jpg"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{max(s['start'], s['end'] - 0.9):.2f}", "-i", str(o / "draft.mp4"), "-frames:v", "1", "-vf", "scale=600:-2", "-q:v", "5", str(img)], check=True)
        say = html.escape(re.sub(r"\[\d\]\s*|\[pause [\d.]+\]\s*", "", sc["say"]))
        facts = "".join(f"<li>{html.escape(str((f.get('said') if isinstance(f, dict) else f[0]) or ''))} <span class=soft>— source: “{html.escape(str((f.get('passage') if isinstance(f, dict) else f[1]) or ''))}”</span></li>" for f in sc.get("facts") or [])
        if c := sc.get("check"):
            opts = "".join(f"<li>{html.escape(o)}{' <b>(right)</b>' if k == c['right'] else ''}</li>" for k, o in enumerate(c["options"], 1))
            facts += f"<li>Question at the end of this chapter: <b>{html.escape(c['ask'])}</b><ul>{opts}</ul>{html.escape(c['why'])}</li>"
        sid = html.escape(sc["id"])
        shutil.copy(img, now / f"{sc['id']}.jpg")  # path-contained: read_film allows only [a-z0-9-] in an id
        what = what_changed(sc, img, seen) if (seen / "say.json").is_file() else ""
        old = seen / f"{sc['id']}.jpg"
        news += [f'<a href="#at-{sid}">{n}</a>'] if what else []
        before = f'<p class="soft">Before:</p><img src="data:image/jpeg;base64,{b64(old)}" alt="Scene {n} before">' if "picture" in what else ""
        rows.append(f'<article id="at-{sid}"><div>{f"<p><b>{what}</b></p>" if what else ""}<img src="data:image/jpeg;base64,{b64(img)}" alt="Picture of scene {n}"><button class="jump" data-t="{s["start"]:.2f}">Play from {int(s["start"] // 60)}:{int(s["start"] % 60):02d}</button>{before}</div><div><p>{say}</p>{"<ul>" + facts + "</ul>" if facts else ""}<textarea id="{sid}" aria-label="Note on scene {n}" placeholder="What is wrong here?"></textarea></div></article>')
    cols = 3 if len(rows) < 13 else 4
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-start_number", "1", "-i", str(o / "s%d.jpg"), "-vf", f"tile={cols}x{-(-len(rows) // cols)}:padding=6:color=black", "-frames:v", "1", "-q:v", "4", str(o / "sheet.jpg")], check=True)
    for n in range(1, len(rows) + 1):
        (o / f"s{n}.jpg").unlink()
    put(now, "say.json", json.dumps({sc["id"]: words(sc) for sc in F["scenes"]}))
    if (seen / "say.json").is_file():
        rows.insert(0, f"<p><b>{'Changed since the draft that you saw: scenes ' + ', '.join(news) if news else 'No scene changed since the draft that you saw'}.</b>{' The other scenes are the same.' if news and len(news) < len(rows) else ''}</p>")
    title = html.escape(F["title"])
    page = PAGE.replace("__TITLE__", title).replace("__KEY__", re.sub(r"\W+", "-", F["title"])).replace("__ROWS__", "".join(rows)).replace("__VIDEO__", b64(o / "draft.mp4"))
    put(o, "index.html", page)
