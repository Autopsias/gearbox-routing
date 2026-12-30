"""qa: the full check of a rendered video."""

from lv_deps import dep
from lv_browser import cmd_lint, cmd_stills
from lv_common import CACHE, GH, H, VOICES, W, ebur, load, probe, pronounce, sh
from lv_render import chapters_of
from lv_rules import cmd_factcheck
import lv_render_seg
from lv_voice import CUE, PAUSE
from lv_wer import norm_words, wer
import lv_cache
import hashlib
import json
import os
import random
import re
import subprocess
from pathlib import Path

NOISE_FLOOR = 1e-4  # s02 measured 0 differing samples between two English (Kokoro) voicings of a scene; this allows one 16-bit step


def whisper_dir(lang):
    """(model folder, file prefix) the speech check uses for a language."""
    if lang.startswith("en"):
        return CACHE / "models/whisper", "base.en"
    return CACHE / "models/whisper-small", "small"  # base mishears Portuguese and Spanish too often to judge a voice


def whisper_id(lang):
    """sha256 of the Whisper model files of a language, or None when they cannot be read (then nothing is reused or recorded)."""
    w, pre = whisper_dir(lang)
    try:
        return hashlib.sha256("".join(lv_cache.sha256_file(w / f"{pre}-{n}") for n in ("encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt")).encode()).hexdigest()
    except OSError:
        print(f"the Whisper model for {lang} cannot be read for hashing: its voices are transcribed again and nothing is recorded")
        return None


def transcribe(wav, lang="en"):
    np = dep("numpy")
    sherpa_onnx = dep("sherpa_onnx")
    sf = dep("soundfile")

    w, pre = whisper_dir(lang)
    if not lang.startswith("en"):
        if not w.exists():
            subprocess.run(
                f'curl -fsSL "{GH}/asr-models/sherpa-onnx-whisper-small.tar.bz2" | tar xj -C "{CACHE / "models"}" && '
                f'mv "{CACHE / "models" / "sherpa-onnx-whisper-small"}" "{w}" && rm -f "{w}/small-encoder.onnx" "{w}/small-decoder.onnx"',
                shell=True,
                check=True,
            )
    r = sherpa_onnx.OfflineRecognizer.from_whisper(
        encoder=str(w / f"{pre}-encoder.int8.onnx"),
        decoder=str(w / f"{pre}-decoder.int8.onnx"),
        tokens=str(w / f"{pre}-tokens.txt"),
        language=lang[:2],
        task="transcribe",
        num_threads=4,
    )
    a, sr = sf.read(wav, dtype="float32")
    if a.ndim > 1:
        a = a.mean(1)
    a = np.interp(np.arange(0, len(a), sr / 16000), np.arange(len(a)), a).astype("float32")
    out = []
    for i in range(0, len(a), 16000 * 28):  # whisper window is 30s
        s = r.create_stream()
        s.accept_waveform(16000, a[i : i + 16000 * 28])
        r.decode_stream(s)
        out.append(s.result.text)
    return " ".join(out)


class Scorer:
    """Transcribes a scene's audio and scores it against the script, or reuses the stored result when nothing it depends on changed."""

    def __init__(self, run):
        self.run, self.ids, self.new, self.kept = run, {}, 0, 0

    def score(self, key, wav, lang, ref, pron):
        """(hypothesis, WER, differences) of one scene. pron: the scoring settings (words the recogniser cannot spell)."""
        if lang not in self.ids:
            self.ids[lang] = whisper_id(lang)
        mid = self.ids[lang]
        inputs = {"audio_sha256": lv_cache.sha256_file(wav), "model": mid, "lang": lang, "expected": ref, "scoring": pron}
        z = self.run.lookup(key, inputs) if mid else None
        if z is not None:
            try:
                out = (str(z["hyp"]), float(z["wer"]), [tuple(x) for x in z["diffs"]])
                self.kept += 1
                return out
            except (KeyError, TypeError, ValueError):
                pass
        hyp = transcribe(wav, lang)
        w, diffs = wer(ref, hyp, lang, pron if isinstance(pron, dict) else list(pron))
        if mid:
            self.run.store(key, inputs, [], {"hyp": hyp, "wer": w, "diffs": [list(x) for x in diffs]})
        self.new += 1
        return hyp, w, diffs

    def row(self):
        return ("PASS", "voice/reuse", f"{self.new} scene(s) transcribed again, {self.kept} reused from earlier runs")


def checks_voice(lang):
    """qa transcribes a language's voice back unless LV_QA_VOICES (e.g. "pt-PT") lists others only: a re-dub leaves the other voices unchanged."""
    v = os.environ.get("LV_QA_VOICES", "").strip()
    return not v or lang in v.split(",")


def lint_results(d):
    """1. layout + timing lint."""
    return [
        (
            i["level"],
            f"layout/{i['kind']}",
            f"{i.get('scene', '')} {i.get('el', '')} {i.get('detail', '')} {('@' + str(i['t']) + 's') if 't' in i else ''}".strip(),
        )
        for i in cmd_lint(d, quiet=True)
    ]


def chapter_results(v, S, T):
    R = []
    want_ch = chapters_of(S, T)
    for f in [v]:  # captions are never burned in, so there is no second copy to check
        got = json.loads(sh(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(f)]).stdout).get("chapters", [])
        bad = [
            w["title"]
            for i, w in enumerate(want_ch)
            if i >= len(got) or got[i].get("tags", {}).get("title") != w["title"] or abs(float(got[i]["start_time"]) - w["start"]) > 0.05
        ]
        R.append(
            (
                "PASS" if len(got) == len(want_ch) and not bad else "FAIL",
                f"chapters/{f.stem}",
                f"ffprobe -show_chapters lists {len(got)} of {len(want_ch)}" + (f"; wrong or missing: {bad}" if bad else ""),
            )
        )
    return R


def container_results(d, S, T, v, j):
    """2. container: durations, fps, size, A/V sync. Returns (results, video seconds, subtitle streams)."""
    vs = next(s for s in j["streams"] if s["codec_type"] == "video")
    as_ = next(s for s in j["streams"] if s["codec_type"] == "audio")
    dv, da = float(vs["duration"]), float(as_["duration"])
    subs = [s for s in j["streams"] if s["codec_type"] == "subtitle"]
    R = [("PASS" if subs else "FAIL", "captions/track", f"{len(subs)} switchable subtitle track(s)")]
    R += chapter_results(v, S, T)
    R.append(("PASS" if abs(dv - da) < 0.1 else "FAIL", "av/duration", f"video {dv:.2f}s, audio {da:.2f}s"))
    R.append(
        ("PASS" if (int(vs["width"]), int(vs["height"])) == (W, H) else "FAIL", "video/size", f"{vs['width']}x{vs['height']} @ {vs['r_frame_rate']}")
    )
    R.append(("PASS" if abs(dv - T["duration"]) < 0.2 else "FAIL", "av/timeline", f"timeline {T['duration']:.2f}s vs video {dv:.2f}s"))
    return R, dv, subs


def loudness_results(v):
    """3. loudness. Returns (results, integrated LUFS)."""
    loud, tp = ebur(v)
    return [
        ("PASS" if -17.5 <= loud <= -14.5 else "FAIL", "audio/loudness", f"{loud} LUFS integrated (target -16)"),
        ("PASS" if tp <= -1.0 else "FAIL", "audio/true-peak", f"{tp} dBTP (max -1)"),
    ], loud


def dead_air_results(v, T):
    """4. dead air: long silences inside the narration."""
    sil = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(v), "-af", "silencedetect=n=-45dB:d=2.2", "-f", "null", "-"], capture_output=True, text=True, check=True
    ).stderr
    gaps = [g for g in re.findall(r"silence_start: ([\d.]+)", sil) if float(g) < T["duration"] - 3]  # the closing hold is fine
    return [("PASS" if not gaps else "WARN", "audio/dead-air", f"silences over 2.2s at {gaps}" if gaps else "none over 2.2s")]


def voice_results(d, S, T, sc_):
    """5. narration transcribed back, per scene; the transcript is saved for the coverage check."""
    R = []
    lang = S.get("lang", "en")
    ttl = {c["start"]: c["title"] for c in T.get("chapters", [])}
    transcript = [f"# {S.get('title', '')} (transcript from the rendered voice)", ""]
    if not checks_voice(lang):
        R.append(("SKIP", f"voice/{lang}", f"not transcribed back: LV_QA_VOICES={os.environ['LV_QA_VOICES']} (voice unchanged since its last qa)"))
    for sc, ts_ in zip(S["scenes"] if checks_voice(lang) else [], T["scenes"]):
        ref = CUE.sub("", PAUSE.sub("", sc["narration"]))
        if not ref.strip():
            continue  # silent scene: nothing to compare
        hyp, w, diffs = sc_.score(sc["id"], str(d / "audio" / f"{sc['id']}.wav"), lang, ref, pronounce(S))
        if ts_["start"] in ttl:
            transcript += [f"## {ttl[ts_['start']]}", ""]
        transcript += [f"[{sc['id']} {ts_['start']:.1f}s] {hyp.strip()}", ""]
        lim = (0.08, 0.15) if lang.startswith("en") else (0.12, 0.22)  # multilingual model: allow a little more
        lvl = "PASS" if w <= lim[0] else "WARN" if w <= lim[1] else "FAIL"
        R.append((lvl, f"voice/{sc['id']}", f"WER {w:.0%}" + (f"; differences {diffs[:6]}" if diffs else "")))
    if checks_voice(lang):
        (d / f"transcript-{lang[:2]}.txt").write_text("\n".join(transcript))
    return R


def dub_voice_results(d, S, lg, DS, sc_):
    """One dubbed language: its voice transcribed back against the translation."""
    if not checks_voice(lg):
        return [("SKIP", f"dub/{lg}/voice", f"not transcribed back: LV_QA_VOICES={os.environ['LV_QA_VOICES']}")]
    R = []
    en = {s["id"]: s["narration"] for s in S["scenes"]}
    for sc in DS["scenes"]:
        ref = CUE.sub("", PAUSE.sub("", sc["narration"]))
        if not ref.strip():
            continue  # silent scene: nothing to compare
        kept = set(norm_words(ref)) & {w for w in norm_words(en.get(sc["id"], "")) if len(w) > 2}  # English titles the dub keeps
        _, w, diffs = sc_.score(f"{lg}/{sc['id']}", str(d / lg / "audio" / f"{sc['id']}.wav"), lg, ref, sorted({*DS.get("pronounce", {}), *kept}))
        R.append(
            (
                "PASS" if w <= 0.12 else "WARN" if w <= 0.22 else "FAIL",
                f"dub/{lg}/{sc['id']}",
                f"WER {w:.0%}" + (f"; differences {diffs[:6]}" if diffs else ""),
            )
        )
    return R


def dub_results(d, S, j, subs, sc_):
    """5b. dubbed languages: one audio + one subtitle track each, voice checked against the translation."""
    R = []
    dubs = S.get("dubs", [])
    if dubs:
        na = sum(1 for s in j["streams"] if s["codec_type"] == "audio")
        R.append(
            (
                "PASS" if na == 1 + len(dubs) and len(subs) >= 1 + len(dubs) else "FAIL",
                "dub/tracks",
                f"{na} audio and {len(subs)} subtitle tracks for {', '.join([S.get('lang', 'en')] + dubs)}",
            )
        )
    for lg in S.get("pending", []):  # declared pending (the voice service failed): a reminder, not a failure
        why = (d / lg / "pending.txt").read_text().strip() if (d / lg / "pending.txt").exists() else "no reason saved"
        R.append(("WARN", f"dub/{lg}/pending", f"{lg} voice pending, re-dub later: {why}"))
    for lg in dubs:
        DS = load(d / lg)
        info = json.loads((d / lg / "dub.json").read_text())
        if info.get("over"):
            R.append(("FAIL", f"dub/{lg}/fit", f"cut short: {info['over']}"))
        fast = [x["id"] for x in info["scenes"] if x["speed"] > DS.get("speed", 1.0) + 0.08]
        R.append(("WARN" if fast else "PASS", f"dub/{lg}/fit", f"sped up in {fast}" if fast else "every scene fits at natural speed"))
        R += dub_voice_results(d, S, lg, DS, sc_)
    return R


def stale_check(d, S):
    """Rule 5: narrate lists the scenes whose audio it kept; one of them is voiced again and compared with the kept file."""
    from lv_narrate import revoice

    sf = dep("soundfile")
    np = dep("numpy")

    by_id = {sc["id"]: sc for sc in S["scenes"] if sc["narration"].strip()}
    kept = [s for s in lv_cache.read_reused(d) if s in by_id]
    if not kept:
        return ("SKIP", "voice/stale-check", "narrate kept no scene audio in its last run: nothing to spot-check")
    voice = S.get("voice") or VOICES.get(S.get("lang", "en"), "kokoro:af_heart")
    if not voice.startswith("kokoro") and ":" in voice:
        return ("SKIP", "voice/stale-check", f"{voice} gives different audio each run: a re-voicing cannot be compared")
    seed = int(os.environ.get("LV_QA_SEED") or random.randrange(2**32))
    sid = random.Random(seed).choice(sorted(kept))
    print(f"spot check: voicing scene {sid} again (seed {seed})")
    tmp = d / ".lvcache" / f"spot-{sid}.wav"
    revoice(S, sid, tmp)
    a, _ = sf.read(tmp, dtype="float32")
    b, _ = sf.read(d / "audio" / f"{sid}.wav", dtype="float32")
    tmp.unlink()
    diff = float(np.abs(a - b).max()) if len(a) == len(b) else float("inf")
    ok = diff <= NOISE_FLOOR
    return (
        "PASS" if ok else "FAIL",
        "voice/stale-check",
        f"scene {sid} voiced again (seed {seed}): " + (f"max difference {diff:.6f}" if ok else f"differs from the kept audio ({len(a)} vs {len(b)} samples, max difference {diff}); re-run narrate --full"),
    )


def picture_stale_check(d, T, run=None):
    """Rule 5 for the picture: up to 3 scenes the render kept are captured again and compared with the frames the render recorded."""
    seed = int(os.environ.get("LV_QA_SEED") or random.randrange(2**32))
    level, detail = lv_render_seg.stale_check(d, T, seed, run)
    return level, "video/stale-check", detail


def still_picture(raw, cell=2880):
    """raw: gray 80x36 frames, two a second. Returns (share of half seconds in which the picture changes, [(start, seconds)] of the stretches of 4 s or more in which it does not)."""
    frames = [raw[i : i + cell] for i in range(0, len(raw) - cell + 1, cell)]
    # 0.25 of 255: the slow scene drift stays under it, a new line of text does not (measured on 21 videos)
    moves = [sum(abs(x - y) for x, y in zip(a, b)) / cell >= 0.25 for a, b in zip(frames, frames[1:])]
    stills, start = [], 0
    for i, m in enumerate([*moves, True]):
        if m:
            if i - start >= 8:
                stills.append((start / 2, (i - start) / 2))
            start = i + 1
    return (sum(moves) / len(moves) if moves else 1.0), stills


def frozen_results(v):
    """6. motion: a picture that hardly changes. The bottom fifth is left out: the progress bar moves there in every video."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(v), "-vf", "fps=2,crop=iw:ih*0.8:0:0,scale=80:36", "-an", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True
    ).stdout
    share, stills = still_picture(raw)
    at = ", ".join(f"{s:.0f}s ({n:.1f}s)" for s, n in stills)
    detail = f"the picture changes in {share:.0%} of half seconds (aim 65%); still for 4s+ at: {at or 'none'}"
    return [("PASS" if share >= 0.65 and not stills else "WARN", "video/frozen", detail)]


def write_report(d, S, R, dv, loud):
    fails = [r for r in R if r[0] == "FAIL"]
    warns = [r for r in R if r[0] == "WARN"]
    md = [
        f"# QA: {S.get('title', '')}",
        "",
        f"**{'FAIL' if fails else 'PASS'}**: {len(fails)} fail, {len(warns)} warn · {dv:.1f}s · {loud} LUFS",
        "",
        "| Result | Check | Detail |",
        "|---|---|---|",
    ]
    md += [f"| {a} | {b} | {c.replace('|', '/')} |" for a, b, c in sorted(R, key=lambda r: ["FAIL", "WARN", "TODO", "SKIP", "PASS"].index(r[0]))]
    (d / "qa.md").write_text("\n".join(md) + "\n")
    (d / "qa.json").write_text(json.dumps([{"level": a, "check": b, "detail": c} for a, b, c in R], indent=1))
    print("\n".join(md))
    return not fails


def cmd_qa(d, full=False):
    d = Path(d)
    S = load(d)
    ids = [sc["id"] for sc in S["scenes"]]
    with lv_cache.Run(d, "qa-voice", ids, full) as run:
        return _qa(d, S, run)


def _qa(d, S, run):
    T = json.loads((d / "timing.json").read_text())
    v = d / "video.mp4"
    studio = S.get("look") == "studio"  # its picture is drawn by Blender: there is no page to lint or to capture again
    R = [] if studio else lint_results(d)  # (level, check, detail)
    fc = cmd_factcheck(d, S, quiet=True)
    R += [("FAIL", "facts/claim", f"{i.get('scene', '')} {i['detail']}".strip()) for i in fc] or [("PASS", "facts/claims", "every claim in claims.json is supported")]
    j = probe(str(v))
    box, dv, subs = container_results(d, S, T, v, j)
    R += box
    loud_rows, loud = loudness_results(v)
    sc_ = Scorer(run)
    R += loud_rows + dead_air_results(v, T) + voice_results(d, S, T, sc_) + dub_results(d, S, j, subs, sc_) + frozen_results(v)
    R += [sc_.row(), stale_check(d, S)] + ([] if studio else [picture_stale_check(d, T, run)])
    run.check_fresh()
    # 7. stills for the visual review
    if not studio:
        files, sheets = cmd_stills(d)
        R.append(("TODO", "visual/review", f"look at {', '.join(s.name for s in sheets)} and the stills/ folder against the checklist"))
    return write_report(d, S, R, dv, loud)
