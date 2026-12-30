"""The other languages of a film are spoken while the pictures are drawn: the pt-PT voice alone took 52 minutes after the drawing."""

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lv_common import VOICES
from lv_dub import cmd_dub

TRIES, PAUSE_S = 8, 180  # the online service speaks about 20 scenes, then answers 429; each run keeps the finished scenes


def speak(d, langs, full, stop):
    """Every language, one after the other (they share the lesson lock), the online voices last. A text that is too long is not tried again."""
    for lang in sorted(langs, key=lambda x: VOICES.get(x, "").startswith("edge:")):
        for n in range(TRIES):
            if stop.is_set() or cmd_dub(d, lang, full and n == 0) or not (Path(d) / lang / "pending.txt").exists():
                break
            if n < TRIES - 1:
                print(f"{lang}: run {n + 1} of {TRIES} was cut short; it goes on in {PAUSE_S} s")
                stop.wait(PAUSE_S)


class Voices:
    """with Voices(...) as v: draw; v.wait() before the tracks are joined. A fault in the drawing stops the voices after the language in work."""

    def __init__(self, d, langs, full=False):
        self.args, self.stop, self.pool = (d, list(langs), full), threading.Event(), ThreadPoolExecutor(1)

    def __enter__(self):
        self.job = self.pool.submit(speak, *self.args, self.stop)
        return self

    def wait(self):
        self.job.result()

    def __exit__(self, *_):
        self.stop.set()
        self.pool.shutdown()
