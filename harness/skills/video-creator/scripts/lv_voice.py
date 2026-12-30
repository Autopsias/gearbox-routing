"""Text to speech: sentence splitting, caption chunks and the three voice engines."""

from lv_deps import dep
from lv_common import CACHE, EdgeFailed, GH, KOKORO_LANG, SR
import hashlib
import os
import re
import subprocess
import time

CUE = re.compile(r"\[\[([\w-]+)\]\]")
PAUSE = re.compile(r"\[pause ([\d.]+)\]")


def sentences(text):
    text = re.sub(r"\s+", " ", text.strip())
    parts = re.split(r"(?<=[.!?])\s+(?=[\[A-Z0-9\"“(])", text)
    return [p for p in parts if p.strip()]


def speech_weights(s):
    # rough duration model inside one sentence: letters ~1, pauses at punctuation longer
    w = []
    for ch in s:
        w.append(10 if ch in ",;:—–" else 0.6 if ch == " " else 1 if ch.isalnum() else 0.3)
    return w


def trim(a, thr=0.008, pad=0.04):
    np = dep("numpy")

    idx = np.where(np.abs(a) > thr)[0]
    if not len(idx):
        return a
    p = int(pad * SR)
    return a[max(0, idx[0] - p) : idx[-1] + p]


def chunk_caption(text, maxw=11):
    words = text.split()
    if len(words) <= maxw:
        return [text]
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        rest = len(words) - i - 1
        if (len(cur) >= maxw) or (len(cur) >= 5 and re.search(r"[,;:—]$", w) and rest >= 3):
            out.append(" ".join(cur))
            cur = []
    if cur:
        if len(cur) <= 2 and out:
            out[-1] += " " + " ".join(cur)
        else:
            out.append(" ".join(cur))
    return out


GLUE = chr(0xE000)  # stands for a space inside a phrase, so chunk_caption sees one word


def caption_chunks(shown: str, repl: dict[str, str]):
    """(chunk as it stands in shown, chunk as displayed). A caption_replace phrase stays whole, or its replacement would not match."""
    g = shown
    for a in sorted(repl, key=len, reverse=True):
        g = g.replace(a, a.replace(" ", GLUE))
    for ch in chunk_caption(g):
        ch = txt = ch.replace(GLUE, " ")
        for a, b in repl.items():
            txt = txt.replace(a, b)
        yield ch, txt


def model_id(spec):
    """sha256 of the voice model files (edge: the edge-tts version, there is no file). None when a file cannot be read: nothing is reused then."""
    from lv_cache import sha256_file

    eng, _, name = spec.partition(":") if ":" in spec else ("kokoro", "", spec)
    try:
        if eng == "edge":
            import importlib.metadata as im

            return "edge-tts " + im.version("edge-tts")
        if eng == "kokoro":
            files = [CACHE / "models/kokoro-v1.0.onnx", CACHE / "models/voices-v1.0.bin"]
        elif eng == "piper":
            md = CACHE / "models" / f"vits-piper-{name.partition('#')[0]}"
            files = [next(md.glob("*.onnx")), md / "tokens.txt"]
        else:
            return None
        return hashlib.sha256("".join(sha256_file(f) for f in files).encode()).hexdigest()
    except (OSError, StopIteration, ImportError):
        print(f"the voice model of {spec} cannot be read for hashing: every scene is voiced again and nothing is recorded")
        return None


class Voice:
    """kokoro:<voice>, piper:<model>[#speaker] or edge:<MS voice>. Returns float32 mono at SR."""

    def __init__(self, spec, speed=1.0):
        self.speed = speed
        eng, _, name = spec.partition(":") if ":" in spec else ("kokoro", "", spec)
        self.eng, self.name = eng, name
        if eng == "edge":  # online; synthesised per call in say()
            import importlib.metadata as im

            try:
                print(f"edge-tts {im.version('edge-tts')}")
            except im.PackageNotFoundError:
                print("edge-tts (version unknown)")
        elif eng == "kokoro":
            Kokoro = dep("kokoro_onnx").Kokoro

            self.k = Kokoro(str(CACHE / "models/kokoro-v1.0.onnx"), str(CACHE / "models/voices-v1.0.bin"))
            self.name, self.lang = name, KOKORO_LANG[name[0]]
        elif eng == "piper":
            sherpa_onnx = dep("sherpa_onnx")

            model, _, sid = name.partition("#")
            self.sid = int(sid or 0)
            md = CACHE / "models" / f"vits-piper-{model}"
            if not md.exists():
                subprocess.run(f'curl -fsSL "{GH}/tts-models/vits-piper-{model}.tar.bz2" | tar xj -C "{CACHE / "models"}"', shell=True, check=True)
            onnx = next(md.glob("*.onnx"))
            cfg = sherpa_onnx.OfflineTtsConfig(
                model=sherpa_onnx.OfflineTtsModelConfig(
                    vits=sherpa_onnx.OfflineTtsVitsModelConfig(model=str(onnx), tokens=str(md / "tokens.txt"), data_dir=str(md / "espeak-ng-data")),
                    num_threads=4,
                )
            )
            self.t = sherpa_onnx.OfflineTts(cfg)
        else:
            raise SystemExit(f"unknown voice engine {eng}")

    def say(self, text):
        np = dep("numpy")
        soxr = dep("soxr")

        if self.eng == "edge":
            try:
                return self.edge(text)
            except Exception as e:
                raise EdgeFailed(f"edge-tts failed: {type(e).__name__}: {e}") from e
        if self.eng == "kokoro":
            a, sr = self.k.create(text, voice=self.name, speed=self.speed, lang=self.lang)
        else:
            g = self.t.generate(text, sid=self.sid, speed=self.speed)
            a, sr = np.array(g.samples, dtype=np.float32), g.sample_rate
        a = a.astype(np.float32)
        return soxr.resample(a, sr, SR).astype(np.float32) if sr != SR else a

    def edge(self, text):
        import asyncio
        import ssl

        edge_tts = dep("edge_tts")
        ec = dep("edge_tts.communicate")
        np = dep("numpy")

        if os.environ.get("SSL_CERT_FILE"):
            ec._SSL_CTX = ssl.create_default_context(cafile=os.environ["SSL_CERT_FILE"])
        aiohttp = dep("aiohttp")
        WSServerHandshakeError, ClientConnectorError = aiohttp.WSServerHandshakeError, aiohttp.ClientConnectorError
        TRUSTED_CLIENT_TOKEN = dep("edge_tts.constants").TRUSTED_CLIENT_TOKEN

        # Microsoft is retiring the legacy speech.platform.bing.com host region by region (403 or a reset connection since 2026-10-10,
        # rany2/edge-tts#490); its own new host takes the same token and throttles bursts with 429.
        v2 = f"wss://api.msedgeservices.com/tts/cognitiveservices/websocket/v1?Ocp-Apim-Subscription-Key={TRUSTED_CLIENT_TOKEN}"
        for attempt in range(6):
            c = edge_tts.Communicate(text, self.name, rate=f"{round((self.speed - 1) * 100):+d}%", proxy=os.environ.get("HTTPS_PROXY"))

            async def go():
                return b"".join([ch["data"] async for ch in c.stream() if ch["type"] == "audio"])

            try:
                mp3 = asyncio.run(go())
                break
            except ClientConnectorError:
                # the legacy host may also just reset the connection (seen); treat it like its 403
                if ec.WSS_URL != v2:
                    ec.WSS_URL = v2
                    continue
                raise
            except WSServerHandshakeError as e:
                if e.status == 403 and ec.WSS_URL != v2:
                    ec.WSS_URL = v2
                    continue
                if e.status == 429 and attempt < 5:
                    time.sleep(5 * 2**attempt)
                    continue
                raise
            except (edge_tts.exceptions.ConnectionClosedBeforeAudio, edge_tts.exceptions.NoAudioReceived):
                # the legacy host drops throttled requests with no status (measured, pt-PT: 9 of 50 sentences
                # failed 3 tries each); the new host answers the same load with a 429 that the backoff above handles
                if ec.WSS_URL != v2:
                    ec.WSS_URL = v2
                    continue
                if attempt < 5:
                    time.sleep(5 * 2**attempt)
                    continue
                raise
        a = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", "-", "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"], input=mp3, capture_output=True, check=True
        ).stdout
        return np.frombuffer(a, dtype=np.float32).copy()
