"""The printed words of a film. No Blender here, so a test can read it."""

import json


class Words(dict):
    """A word that film.json does not list gets a stand-in, so that one drawing finds every missing word of a scene and not only the first."""

    def __init__(self, known):
        super().__init__(known)
        self.missing = []

    def __missing__(self, text):
        self.missing.append(text)
        self[text] = {"ratio": max(1, len(text)) * 0.5, "file": next((v["file"] for v in self.values() if "file" in v), "")}
        return self[text]

    def fault(self, scene):
        return f'Error: scene {scene} prints words that film.json does not list. Add them to "words" of this scene: {json.dumps(self.missing, ensure_ascii=False)}' if self.missing else ""
