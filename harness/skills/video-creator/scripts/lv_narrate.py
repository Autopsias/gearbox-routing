"""narrate: script.json to narration.wav, timing, captions and storyboard."""

from lv_deps import dep
from lv_common import SR, VOICES, load, pronounce
from lv_voice import CUE, PAUSE, Voice, caption_chunks, model_id, sentences, speech_weights, trim
import lv_cache
import json
import re
from pathlib import Path


TP = 9  # decimals of the times in timing.json: the page reads cue minus start, and rounding to ms made that differ by 1 ms from one edit to the next, so the scenes after an edited one got a new key and could look different


class Narrator:
    """Walks the scenes of one script and keeps the running clock t, the captions and the scene records."""

    def __init__(self, S, V, run=None, model=None):
        self.S, self.V, self.run, self.model = S, V, run, model
        self.replay, self.lens, self.reused = None, [], []
        self.pron = pronounce(S)
        self.gap, self.lead, self.tail0 = S.get("gap", 0.32), S.get("lead_in", 0.45), S.get("tail", 1.0)
        self.t = 0.0
        self.fps = S.get("fps", 30)
        self.track, self.scenes, self.caps = [], [], []

    @staticmethod
    def zeros(secs):
        np = dep("numpy")

        return np.zeros(int(secs * SR), dtype=np.float32)

    def cue_times(self, seg, dur, cues):
        """Cue positions: proportional to the weighted characters before each marker."""
        plain = ""
        marks = []
        for part in re.split(r"(\[\[[\w-]+\]\])", seg.strip()):
            m = CUE.fullmatch(part)
            if m:
                marks.append((m.group(1), len(plain)))
            else:
                plain += part
        wts = speech_weights(plain)
        tot = sum(wts) or 1
        for name, pos in marks:
            cues[name] = round(self.t + dur * sum(wts[:pos]) / tot, TP)

    def caption_chunks(self, shown, dur):
        """Captions: chunks timed by weight."""
        wts = speech_weights(shown)
        acc = 0
        for ch, txt in caption_chunks(shown, self.S.get("caption_replace", {})):
            i = shown.find(ch, acc)
            a0 = sum(wts[:i]) / (sum(wts) or 1)
            a1 = sum(wts[: i + len(ch)]) / (sum(wts) or 1)
            self.caps.append({"start": round(self.t + dur * a0, TP), "end": round(self.t + dur * a1 + 0.15, TP), "text": txt})
            acc = i + len(ch)

    def segment(self, seg, pieces, cues, sents):
        if re.fullmatch(r"[\d.]+", seg or ""):
            pieces.append(self.zeros(float(seg)))
            self.t += float(seg)
            return
        if not seg.strip():
            return
        shown = CUE.sub("", seg).strip()
        spoken = shown
        for a, b in self.pron.items():
            spoken = re.sub(rf"\b{re.escape(a)}\b", b, spoken)
        if self.replay is None:
            audio = trim(self.V.say(spoken))
            self.lens.append(len(audio))
            n = len(audio)
        else:  # a kept scene: the stored length of each voiced piece gives the same clock without the voice
            audio, n = None, self.replay.pop(0)
        dur = n / SR
        self.cue_times(seg, dur, cues)
        self.caption_chunks(shown, dur)
        sents.append({"start": round(self.t, TP), "end": round(self.t + dur, TP), "text": shown})
        if audio is not None:
            pieces.append(audio)
        self.t += dur
        pieces.append(self.zeros(self.gap))
        self.t += self.gap

    def scene_inputs(self, sc):
        return {
            "id": sc["id"],
            "narration": sc["narration"],
            "pronounce": self.pron,
            "voice": self.S.get("voice") or VOICES.get(self.S.get("lang", "en"), "kokoro:af_heart"),
            "model": self.model,
            "speed": self.S.get("speed", 1.0),
            "gap": self.gap,
            "lead_in": self.lead,
        }

    def scene(self, sc, d):
        """Keep the audio of an unchanged scene, voice a new or changed one; a kept scene whose record does not fit its file is voiced again."""
        rel = f"audio/{sc['id']}.wav"
        hit = None
        if self.run is not None and self.model:  # no model hash: nothing is reused and nothing is recorded
            inputs = self.scene_inputs(sc)
            hit = self.run.lookup(sc["id"], inputs)
        snap = (self.t, len(self.track), len(self.scenes), len(self.caps))
        if hit is not None:
            try:
                self.lay(sc, d / rel, list(hit["lens"]))
                self.reused.append(sc["id"])
                return
            except (IndexError, KeyError, ValueError, TypeError):
                self.t = snap[0]
                del self.track[snap[1] :], self.scenes[snap[2] :], self.caps[snap[3] :]
        self.lay(sc, d / rel, None)
        if self.run is not None and self.model:
            self.run.store(sc["id"], inputs, [rel], {"lens": self.lens})

    def lay(self, sc, out, replay):
        """One scene: voiced (replay None, writes out) or replayed from the stored piece lengths and the kept file."""
        sf = dep("soundfile")

        self.replay, self.lens = replay, []
        start = self.t
        cues, sents = {}, []
        pieces = [self.zeros(self.lead)]
        self.t += self.lead
        for raw in sentences(sc["narration"]):
            for seg in PAUSE.split(raw):  # alternate text / pause seconds
                self.segment(seg, pieces, cues, sents)
        self.t -= self.gap
        pieces = pieces[:-1]
        np = dep("numpy")

        if replay is None:
            a = np.concatenate(pieces)
            sf.write(out, a, SR)
        else:
            a, _ = sf.read(out, dtype="float32")
            if replay or abs(len(a) / SR - (self.t - start)) > 0.01:
                raise ValueError("the stored lengths do not fit the kept audio")
        # the silence after the voice is not in the kept file: a longer pause then voices nothing again
        quiet = sc.get("tail", self.tail0)
        quiet += max(0.0, (sc.get("min_dur") or 0) - (self.t - start + quiet))
        a = np.concatenate([a, self.zeros(quiet)])
        # every scene ends on a whole frame (the kept file stays as voiced): a scene then starts on a frame, so the render of a scene does
        # not depend on the length of the scenes before it (at most one frame, 1/fps s, is added per scene)
        a = np.pad(a, (0, round(-(-len(a) * self.fps // SR) * SR / self.fps) - len(a)))
        self.track.append(a)
        self.t = start + len(a) / SR  # keep timeline sample-exact
        words = len(CUE.sub("", PAUSE.sub("", sc["narration"])).split())
        self.scenes.append(
            {
                "id": sc["id"],
                "start": round(start, TP),
                "end": round(self.t, TP),
                "cues": cues,
                "sentences": sents,
                "words": words,
                "wpm": round(words / (self.t - start) * 60),
            }
        )


def cmd_narrate(d, full=False):
    """Voices every new or changed scene and keeps the audio of the others (lv_cache); --full voices all again."""
    d = Path(d)
    S = load(d)
    with lv_cache.Run(d, "narrate", [sc["id"] for sc in S["scenes"]], full) as run:
        _narrate(d, S, run)


def _narrate(d, S, run):
    np = dep("numpy")
    sf = dep("soundfile")

    lang = S.get("lang", "en")
    voice = S.get("voice") or VOICES.get(lang, "kokoro:af_heart")
    V = Voice(voice, S.get("speed", 1.0))  # no readable model here: voicing fails as it always did
    N = Narrator(S, V, run, model_id(voice))
    (d / "audio").mkdir(exist_ok=True)
    for sc in S["scenes"]:
        N.scene(sc, d)
    scenes, caps = N.scenes, N.caps
    full = np.concatenate(N.track)
    sf.write(d / "narration.wav", full, SR)
    for i in range(len(caps) - 1):  # no overlapping captions
        caps[i]["end"] = min(caps[i]["end"], caps[i + 1]["start"])
    chapters = [{"title": sc["chapter"], "start": tm["start"]} for sc, tm in zip(S["scenes"], scenes) if sc.get("chapter")]
    timing = {
        "title": S.get("title"),
        "lang": lang,
        "chapters": chapters,
        "voice": voice,
        "duration": round(len(full) / SR, 3),
        "fps": S.get("fps", 30),
        "scenes": scenes,
        "captions": caps,
    }
    (d / "timing.json").write_text(json.dumps(timing, indent=1))
    (d / "timing.js").write_text("window.TIMING=" + json.dumps(timing) + ";")
    write_srt(caps, d / "captions.srt")
    write_vtt(caps, d / "captions.vtt")
    write_storyboard(S, timing, d / "storyboard.md")
    run.check_fresh()  # an all-hit run too: a deploy since the start means no list of an earlier engine state
    lv_cache.write_reused(d, N.reused)
    print(f"{len(scenes) - len(N.reused)} scene(s) voiced, {len(N.reused)} kept from an earlier run")
    print(f"narrate made {[s['id'] for s in scenes if s['id'] not in N.reused]}, reused {N.reused}")
    print(f"narration {timing['duration']:.1f}s, {len(scenes)} scenes, {sum(s['words'] for s in scenes) / timing['duration'] * 60:.0f} wpm overall")
    for s in scenes:
        print(f"  {s['id']:<6} {s['start']:6.2f}-{s['end']:6.2f}  {s['wpm']:3d} wpm  cues {s['cues']}")


def revoice(S, scene_id, out):
    """Voice one scene again into the file out, the way narrate does (the stale check of qa)."""
    lang = S.get("lang", "en")
    voice = S.get("voice") or VOICES.get(lang, "kokoro:af_heart")
    N = Narrator(S, Voice(voice, S.get("speed", 1.0)))
    N.lay(next(sc for sc in S["scenes"] if sc["id"] == scene_id), out, None)


def ts(x):
    h, r = divmod(x, 3600)
    m, s = divmod(r, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}".replace(".", ",")


def write_srt(caps, p):
    p.write_text("\n".join(f"{i + 1}\n{ts(c['start'])} --> {ts(c['end'])}\n{c['text']}\n" for i, c in enumerate(caps)))


def write_vtt(caps, p):
    p.write_text("WEBVTT\n\n" + "\n".join(f"{ts(c['start']).replace(',', '.')} --> {ts(c['end']).replace(',', '.')}\n{c['text']}\n" for c in caps))


def write_storyboard(S, T, p):
    L = [
        f"# {S.get('title', '')}: storyboard",
        "",
        f"Language `{T.get('lang', 'en')}` · voice `{T.get('voice')}` · {T['duration']:.1f}s · {len(T['scenes'])} scenes",
        "",
        "| # | Time | Purpose | Layout | Narration | Visual |",
        "|---|---|---|---|---|---|",
    ]
    for sc, tm in zip(S["scenes"], T["scenes"]):
        L.append(
            f"| {sc['id']} | {tm['start']:.1f}–{tm['end']:.1f}s | {sc.get('purpose', '')} | {sc.get('layout', '')} | "
            f"{CUE.sub(lambda m: '⟨' + m.group(1) + '⟩', sc['narration'])} | {sc.get('visual', '')} |"
        )
    p.write_text("\n".join(L) + "\n")
