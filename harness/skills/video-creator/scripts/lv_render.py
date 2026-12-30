"""render and tracks: frames to video.mp4, loudness, chapters, extra language tracks."""

from lv_common import LANG_NAMES, ebur, load, sh
from lv_render_seg import bar_pass, render_scenes
from lv_rules import cmd_factcheck
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


# ---------------------------------------------------------------- chapters
def chapters_of(S, T):
    """[{title, start, end}] from the scenes marked "chapter"; a video without any is one chapter; one is always at 0."""
    ch = [{"title": c["title"], "start": round(c["start"], 3)} for c in T.get("chapters", [])]
    if not ch:
        ch = [{"title": S.get("title") or "Lesson", "start": 0.0}]
    elif ch[0]["start"] > 0.05:
        ch.insert(0, {"title": "Introduction", "start": 0.0})
    for i, c in enumerate(ch):
        c["end"] = ch[i + 1]["start"] if i + 1 < len(ch) else round(T["duration"], 3)
    return ch


def write_ffmeta(S, T, path):
    """ffmetadata CHAPTER list; ffmpeg -map_metadata/-map_chapters from it puts the chapters in the MP4 (VLC, QuickTime, YouTube)."""

    def esc(x):
        return re.sub(r"([=;#\\\n])", r"\\\1", x)

    L = [";FFMETADATA1"]
    for c in chapters_of(S, T):
        L += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={round(c['start'] * 1000)}", f"END={round(c['end'] * 1000)}", f"title={esc(c['title'])}"]
    Path(path).write_text("\n".join(L) + "\n")


# ---------------------------------------------------------------- render
def loudnorm(src, dst, target=-16, kbps="160k", tp=-3.0):
    # TP=-3, not -1.5: AAC encoding lifts the true peak by up to ~1 dB and qa allows -1 dBTP (one lesson hit -0.7)
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", src, "-af", f"loudnorm=I={target}:TP={tp}:LRA=11:print_format=json", "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=True,
    ).stderr
    m = json.loads(r[r.rindex("{") : r.rindex("}") + 1])
    af = (
        f"loudnorm=I={target}:TP={tp}:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
        f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true"
    )
    sh(["ffmpeg", "-y", "-i", src, "-af", af + ",aresample=48000", "-ar", "48000", dst])
    # AAC can still overshoot far past the PCM peak: TTS voices leave strong ~11 kHz edges (measured: -2.9 dBTP PCM -> +2.8 dBTP
    # after AAC). So encode for real, measure, and if needed cut above 11 kHz, then limit the sample peak lower each round.
    base = Path(dst).with_suffix(".pre.wav")
    shutil.move(dst, base)
    probe_ = Path(dst).with_suffix(".probe.m4a")
    fix, lim = "anull", tp
    for _ in range(5):
        sh(["ffmpeg", "-y", "-v", "error", "-i", str(base), "-af", fix, "-ar", "48000", dst])
        sh(["ffmpeg", "-y", "-v", "error", "-i", dst, "-c:a", "aac", "-b:a", kbps, str(probe_)])
        got = ebur(probe_)[1]
        if got <= -1.5:
            break  # qa passes at -1 dBTP; chasing tp with the limiter only made the voice quieter (047: -18.8 LUFS)
        if fix == "anull":
            fix = "lowpass=f=11000"
        else:
            lim -= got - tp + 0.3
            fix = f"lowpass=f=11000,alimiter=limit={10 ** (lim / 20):.4f}:level=false"
    else:
        print(f"warning: {src}: true peak after AAC still {got} dBTP (wanted <= -1.5); qa will flag it")
    base.unlink()
    probe_.unlink()


def render_video(d, T, fps, workers, burn, tmp, name, full=False):
    """Every scene as its own H.264 piece (only the scenes whose key changed are captured), joined, then the bar and chapter marks drawn
    over the joined picture -> tmp/name.mp4 (no audio). burn = captions drawn into the picture by the design system."""
    joined = render_scenes(d, T, fps, workers, burn, tmp, full)
    out = tmp / f"{name}.mp4"
    bar_pass(d, T, fps, joined, out)
    return out


def mix_music(S, voice, tmp):
    """Optional bed, ducked under the voice."""
    mv = S.get("music_volume", 0.12)
    fc = (
        f"[1:a]volume={mv},aresample=48000[m];[m][0:a]sidechaincompress=threshold=0.05:ratio=8:attack=10:release=400[d];"
        f"[0:a][d]amix=inputs=2:duration=first:normalize=0[a]"
    )
    sh(["ffmpeg", "-y", "-i", voice, "-stream_loop", "-1", "-i", S["music"], "-filter_complex", fc, "-map", "[a]", str(tmp / "mix.wav")])
    return str(tmp / "mix.wav")


def mux_soft(d, tmp, audio, out, lang3, meta, duration):
    """The picture, the voice, captions as a switchable subtitle track (CC button in QuickTime, VLC) and the chapters, in one MP4."""
    inputs = ["-i", str(tmp / "video.mp4"), "-i", audio, "-i", str(d / "captions.srt"), "-i", str(tmp / "chapters.ffmeta")]
    maps = ["-map", "0:v", "-map", "1:a", "-map", "2:s", "-map_metadata", "3", "-map_chapters", "3"]
    codecs = ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-c:s", "mov_text"]
    langs = ["-metadata:s:s:0", f"language={lang3}", "-metadata:s:a:0", f"language={lang3}"]
    tail = ["-t", f"{duration:.3f}", "-movflags", "+faststart", *meta, str(out)]
    sh(["ffmpeg", "-y", *inputs, *maps, *codecs, *langs, *tail])


def cmd_render(d, workers=None, full=False):
    d = Path(d)
    S = load(d)
    if cmd_factcheck(d, S):  # the fact-check is a gate: no frame is captured while a claim is unsupported
        raise SystemExit("render stopped: fix claims.json (see claims.md), then render again")
    T = json.loads((d / "timing.json").read_text())
    fps = T.get("fps", 30)
    n = int(math.ceil(T["duration"] * fps))
    workers = workers or max(1, min(4, (os.cpu_count() or 2) - 1))
    tmp = Path(tempfile.mkdtemp(prefix="lv-"))
    if S.get("captions", "soft") != "soft":
        print(f'captions "{S["captions"]}" is no longer made: captions are never burned in; video.mp4 carries them as switchable subtitles')
    render_video(d, T, fps, workers, False, tmp, "video", full)
    voice = str(tmp / "voice.wav")
    loudnorm(str(d / "narration.wav"), voice, kbps="192k")
    audio = mix_music(S, voice, tmp) if S.get("music") else voice
    write_ffmeta(S, T, tmp / "chapters.ffmeta")
    out = d / "video.mp4"
    lang3 = {"en": "eng", "pt": "por", "es": "spa", "fr": "fra", "it": "ita"}.get(S.get("lang", "en")[:2], "und")
    meta = ["-metadata", f"title={S.get('title', '')}", "-metadata", "comment=AI-generated narration and visuals"]
    mux_soft(d, tmp, audio, out, lang3, meta, T["duration"])
    thumb_t = S.get("thumbnail_at", T["scenes"][0]["end"] - 0.5)
    sh(["ffmpeg", "-y", "-ss", str(thumb_t), "-i", str(out), "-frames:v", "1", str(d / "thumbnail.png")])
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"rendered {out} ({n} frames @ {fps}fps, {workers} workers)")
    if S.get("dubs"):
        cmd_tracks(d)


def cmd_tracks(d):
    """Mux the English video with every dub listed in script.json "dubs": one audio + one subtitle track per language."""
    d = Path(d)
    S = load(d)
    T = json.loads((d / "timing.json").read_text())
    langs = [S.get("lang", "en")] + S.get("dubs", [])
    tmp = Path(tempfile.mkdtemp(prefix="lv-"))
    src = d / "video.mp4"
    ins, maps, meta = ["-i", str(src)], ["-map", "0:v"], []
    for k, lg in enumerate(langs):
        ld = d if k == 0 else d / lg
        loudnorm(str(ld / "narration.wav"), str(tmp / f"a{k}.wav"))
        ins += ["-i", str(tmp / f"a{k}.wav")]
    for k, lg in enumerate(langs):
        ld = d if k == 0 else d / lg
        ins += ["-i", str(ld / "captions.srt")]
    for k, lg in enumerate(langs):
        iso = {"en": "eng", "pt": "por", "es": "spa", "fr": "fra", "it": "ita"}.get(lg[:2], "und")
        name = LANG_NAMES.get(lg, lg)
        maps += ["-map", f"{1 + k}:a"]
        meta += [f"-metadata:s:a:{k}", f"language={iso}", f"-metadata:s:a:{k}", f"title={name}", f"-disposition:a:{k}", "default" if k == 0 else "0"]
    for k, lg in enumerate(langs):
        iso = {"en": "eng", "pt": "por", "es": "spa", "fr": "fra", "it": "ita"}.get(lg[:2], "und")
        name = LANG_NAMES.get(lg, lg)
        maps += ["-map", f"{1 + len(langs) + k}:s"]
        meta += [f"-metadata:s:s:{k}", f"language={iso}", f"-metadata:s:s:{k}", f"title={name}", f"-disposition:s:{k}", "0"]
    out = tmp / "multi.mp4"
    write_ffmeta(S, T, tmp / "chapters.ffmeta")
    ins += ["-i", str(tmp / "chapters.ffmeta")]
    cm = str(1 + 2 * len(langs))
    sh(
        [
            "ffmpeg",
            "-y",
            *ins,
            *maps,
            "-map_metadata",
            cm,
            "-map_chapters",
            cm,
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-c:s",
            "mov_text",
            *meta,
            "-t",
            f"{T['duration']:.3f}",
            "-movflags",
            "+faststart",
            "-metadata",
            f"title={S.get('title', '')}",
            "-metadata",
            "comment=AI-generated narration and visuals",
            str(out),
        ]
    )
    shutil.move(str(out), src)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"{src}: audio {', '.join(langs)}; subtitles {', '.join(langs)} (off by default)")
