"""dub: translated narration fitted to the English scene times."""

from typing import Any

from lv_deps import dep
from lv_common import EdgeFailed, SR, VOICES, load
from lv_narrate import write_srt, write_vtt
from lv_voice import CUE, PAUSE, Voice, caption_chunks, model_id, sentences, speech_weights, trim
import lv_cache
import json
import re
from pathlib import Path


def set_dubs(d, lang, done, why=""):
    """Keep script.json honest: a finished dub is listed in "dubs", a failed one in "pending" (never with a stand-in voice)."""
    f = Path(d) / "script.json"
    S = load(d)
    old = json.dumps(S, sort_keys=True)
    dubs = [x for x in S.get("dubs", []) if x != lang or done] + ([lang] if done and lang not in S.get("dubs", []) else [])
    pend = [x for x in S.get("pending", []) if x != lang] + ([] if done else [lang])
    S["dubs"] = dubs
    if pend:
        S["pending"] = pend
    else:
        S.pop("pending", None)
    if json.dumps(S, sort_keys=True) != old:
        f.write_text(json.dumps(S, indent=2, ensure_ascii=False))
    p = Path(d) / lang / "pending.txt"
    if done:
        p.unlink(missing_ok=True)
    else:
        p.parent.mkdir(exist_ok=True)
        p.write_text(why + "\n")


def cmd_dub(d, lang, full=False):
    """DIR/LANG/script.json (same scene ids, translated narration) -> a voice track fitted to the English scene times."""
    try:
        M = json.loads((Path(d) / "timing.json").read_text())
        with lv_cache.Run(d, "dub", [f"{lang}/{s['id']}" for s in M["scenes"]], full) as run:
            ok = _dub(d, lang, run)
    except EdgeFailed as e:
        set_dubs(d, lang, False, str(e))
        print(
            f'{lang}: {e}\nStopped. The {lang} track is PENDING (no stand-in voice used): it is listed under "pending" in script.json; '
            f"run `lv.py dub {d} {lang}` again when edge-tts answers, then `lv.py tracks {d}`."
        )
        return False
    if ok:
        set_dubs(d, lang, True)
    return ok


def shift(caps, start):
    """Captions timed from the scene start, moved to the video timeline (the same rounding on a fresh and a reused scene)."""
    return [{**c, "start": round(c["start"] + start, 3), "end": round(c["end"] + start, 3)} for c in caps]


class Dubber:
    """One dub run: fits each translated scene into its English time slot and collects captions, audio and the report."""

    def __init__(self, d, lang, run):
        self.d, self.lang, self.run = Path(d), lang, run
        self.t = self.d / lang
        self.S = load(self.t)
        self.M = json.loads((self.d / "timing.json").read_text())
        S = self.S
        spec = S.get("voice") or VOICES.get(lang, "kokoro:af_heart")
        self.V = Voice(spec, S.get("speed", 1.0))
        self.model = model_id(spec)  # None when a model file cannot be read: nothing is reused and nothing is recorded
        self.base, self.pron = S.get("speed", 1.0), S.get("pronounce", {})
        self.lead, self.gap0, self.tail_min, self.max_speed = S.get("lead_in", 0.45), S.get("gap", 0.32), 0.5, S.get("max_speed", 1.12)
        self.track, self.caps, self.report, self.over = [], [], [], []

    def synth(self, sc, speed, gap):
        self.V.speed = speed
        out: list[tuple[Any, ...]] = []
        for raw in sentences(sc["narration"]):
            for seg in PAUSE.split(raw):
                if re.fullmatch(r"[\d.]+", seg or ""):
                    out.append(("pause", float(seg)))
                    continue
                shown = CUE.sub("", seg).strip()
                if not shown:
                    continue
                spoken = shown
                for a, b in self.pron.items():
                    spoken = re.sub(rf"\b{re.escape(a)}\b", b, spoken)
                out.append(("say", shown, trim(self.V.say(spoken))))
        says = [x for x in out if x[0] == "say"]
        total = sum(len(x[2]) / SR for x in says) + sum(x[1] for x in out if x[0] == "pause") + gap * max(0, len(says) - 1)
        return out, total

    def fit(self, sc, window):
        """Speak at the base speed; if the scene is too long, speak a little faster, then tighten the gaps."""
        speed, gap = self.base, self.gap0
        parts, total = self.synth(sc, speed, gap)
        if total > window:
            speed = min(self.max_speed, self.base * (total / window) * 1.02)
            parts, total = self.synth(sc, speed, gap)
            if total > window:
                says = sum(1 for x in parts if x[0] == "say")
                gap = max(0.1, gap - (total - window) / max(1, says - 1))
                total = sum(len(x[2]) / SR for x in parts if x[0] == "say") + sum(x[1] for x in parts if x[0] == "pause") + gap * max(0, says - 1)
        return speed, gap, parts, total

    def add_captions(self, shown, pos, dur):
        acc = 0
        W_ = speech_weights(shown)
        tot = sum(W_) or 1
        for ch, txt in caption_chunks(shown, self.S.get("caption_replace", {})):
            j = shown.find(ch, acc)
            self.caps.append(
                {"start": round(pos + dur * sum(W_[:j]) / tot, 3), "end": round(pos + dur * sum(W_[: j + len(ch)]) / tot + 0.15, 3), "text": txt}
            )
            acc = j + len(ch)

    def lay_out(self, parts, start, gap):
        """Lead-in silence, then every part in order with its gap; captions are timed on the way."""
        np = dep("numpy")

        a = [np.zeros(int(self.lead * SR), dtype=np.float32)]
        pos = start + self.lead
        for i, x in enumerate(parts):
            if x[0] == "pause":
                a.append(np.zeros(int(x[1] * SR), dtype=np.float32))
                pos += x[1]
                continue
            shown, au = x[1], x[2]
            dur = len(au) / SR
            self.add_captions(shown, pos, dur)
            a.append(au)
            pos += dur
            if i < len(parts) - 1:
                a.append(np.zeros(int(gap * SR), dtype=np.float32))
                pos += gap
        return np.concatenate(a)

    def reuse(self, ms, inputs):
        """A scene finished in an earlier run (same inputs, file intact) is reused, so a run the service cut short can continue."""
        sf = dep("soundfile")

        z = self.run.lookup(f"{self.lang}/{ms['id']}", inputs) if self.model else None
        if z is None:
            return False
        try:
            a, _ = sf.read(self.t / "audio" / f"{ms['id']}.wav", dtype="float32")
            caps, report, over = list(z["caps"]), dict(z["report"]), str(z["over"])
        except (KeyError, TypeError, ValueError, OSError):
            return False
        self.track.append(a)
        self.caps.extend(shift(caps, ms["start"]))
        self.report.append(report)
        if over:
            self.over.append(over)
        print(f"  {ms['id']:<6} reused from the earlier run")
        return True

    def scene(self, ms, by_id):
        np = dep("numpy")
        sf = dep("soundfile")

        S, t = self.S, self.t
        sc = by_id.get(ms["id"])
        n = int(round(ms["end"] * SR)) - int(round(ms["start"] * SR))  # sample-exact with the English timeline
        if not sc:
            raise SystemExit(f"{self.lang}: scene {ms['id']} missing from script.json")
        last = ms is self.M["scenes"][-1]
        window = n / SR - self.lead - (0 if last else self.tail_min)
        inputs = {
            "narration": sc["narration"],
            "voice": S.get("voice"),
            "model": self.model,
            "base": self.base,
            "samples": n,  # the scene's length, not its place: a scene that only moves keeps its dub
            "gap0": self.gap0,
            "lead": self.lead,
            "max_speed": self.max_speed,
            "pron": self.pron,
            "caption_replace": S.get("caption_replace", {}),
        }
        if self.reuse(ms, inputs):
            return
        n_caps0, n_over0 = len(self.caps), len(self.over)
        speed, gap, parts, total = self.fit(sc, window)
        a = self.lay_out(parts, 0, gap)  # captions relative to the scene start: the record stays valid when the scene moves
        rel = self.caps[n_caps0:]
        self.caps[n_caps0:] = shift(rel, ms["start"])
        if len(a) > n:
            self.over.append(f"{ms['id']} {len(a) / SR:.1f}s > {n / SR:.1f}s")
            a = a[:n]  # never spill into the next scene
        a = np.concatenate([a, np.zeros(n - len(a), dtype=np.float32)])
        sf.write(t / "audio" / f"{ms['id']}.wav", a, SR)
        self.track.append(a)
        self.report.append({"id": ms["id"], "speed": round(speed, 3), "gap": round(gap, 2), "fill": round(total / (n / SR), 2)})
        print(
            f"  {ms['id']:<6} speed {speed:.2f}  gap {gap:.2f}  fills {total:5.1f}s of {n / SR:5.1f}s" + ("  tight" if total > window + 0.01 else "")
        )
        if self.model:
            self.run.store(
                f"{self.lang}/{ms['id']}",
                inputs,
                [f"{self.lang}/audio/{ms['id']}.wav"],
                {"caps": rel, "report": self.report[-1], "over": (self.over[-1] if len(self.over) > n_over0 else "")},
            )


def _dub(d, lang, run):
    np = dep("numpy")
    sf = dep("soundfile")

    D = Dubber(d, lang, run)
    t, caps, over = D.t, D.caps, D.over
    by_id = {sc["id"]: sc for sc in D.S["scenes"]}
    (t / "audio").mkdir(exist_ok=True)
    for ms in D.M["scenes"]:
        D.scene(ms, by_id)
    for i in range(len(caps) - 1):
        caps[i]["end"] = min(caps[i]["end"], caps[i + 1]["start"])
    sf.write(t / "narration.wav", np.concatenate(D.track), SR)
    write_srt(caps, t / "captions.srt")
    write_vtt(caps, t / "captions.vtt")
    (t / "dub.json").write_text(json.dumps({"lang": lang, "voice": D.S.get("voice"), "scenes": D.report, "over": over}, indent=1))
    if over:
        print(f"{lang}: shorten the narration of {', '.join(over)} (cut words, not meaning) and run dub again")
    return not over
