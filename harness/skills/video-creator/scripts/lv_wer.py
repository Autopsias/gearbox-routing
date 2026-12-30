"""Word error rate of a voice line against its script."""

import difflib
import re


def norm_words(s, pct="percent"):
    import unicodedata

    s = s.lower().replace("%", f" {pct}").replace("&", " and ")
    s = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")  # ignore accents
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    return s.split()


NUMS = {
    "en": "zero one two three four five six seven eight nine ten".split(),
    "pt": "zero um dois tres quatro cinco seis sete oito nove dez".split(),
    "es": "cero uno dos tres cuatro cinco seis siete ocho nueve diez".split(),
}
TENS = {
    "en": "twenty thirty forty fifty sixty seventy eighty ninety".split(),
    "pt": "vinte trinta quarenta cinquenta sessenta setenta oitenta noventa".split(),
    "es": "veinte treinta cuarenta cincuenta sesenta setenta ochenta noventa".split(),
}
TEENS = {
    "en": "eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(),
    "pt": "onze doze treze catorze quinze dezasseis dezassete dezoito dezanove".split(),
    "es": "once doce trece catorce quince dieciseis diecisiete dieciocho diecinueve".split(),
}
PCT = {"en": "percent", "pt": "por cento", "es": "por ciento"}
AND = {"en": "", "pt": "e", "es": "y"}
HALF = {"en": "and a half", "pt": "e meia", "es": "y media"}
SAME = {"pt": {"uma": "um", "duas": "dois"}, "es": {"una": "uno", "un": "uno"}}  # Whisper writes "2", the script says "duas"


def numwords(lang):
    lg = lang[:2] if lang[:2] in NUMS else "en"
    m: dict[str, str] = {str(i): w for i, w in enumerate(NUMS[lg])}
    m.update({str(i + 11): w for i, w in enumerate(TEENS[lg])})
    for t, w in enumerate(TENS[lg]):
        m[str((t + 2) * 10)] = w
        for u in range(1, 10):
            m[str((t + 2) * 10 + u)] = f"{w} {AND[lg]} {NUMS[lg][u]}"
    if lg == "es":
        m.update({str(20 + u): "veinti" + NUMS["es"][u] for u in range(1, 10)})  # veintiuno: one word
    return lg, m


HUNDREDS = {
    "pt": "cento duzentos trezentos quatrocentos quinhentos seiscentos setecentos oitocentos novecentos".split(),
    "es": "ciento doscientos trescientos cuatrocientos quinientos seiscientos setecientos ochocientos novecientos".split(),
}


def spell(n, lg, m):
    """Whisper writes "2029" and "265"; the script says them as words, the way a voice reads them."""
    if n < 100:
        return m[str(n)]
    if n < 1000:
        h, r = divmod(n, 100)
        if lg == "en":
            return f"{NUMS['en'][h]} hundred" + (f" {m[str(r)]}" if r else "")
        if r == 0:
            return {"pt": "cem", "es": "cien"}[lg] if h == 1 else HUNDREDS[lg][h - 1]
        return HUNDREDS[lg][h - 1] + (" e " if lg == "pt" else " ") + m[str(r)]
    t, r = divmod(n, 1000)
    if lg == "en" and t == 2 and r >= 10:
        return f"twenty {spell(r % 100, lg, m)}" if r < 100 else f"two thousand {spell(r, lg, m)}"  # a year
    head = {"en": f"{m[str(t)]} thousand", "pt": "mil", "es": "mil"}[lg] if lg == "en" or t == 1 else f"{m[str(t)]} mil"
    if not r:
        return head
    joint = " e " if lg == "pt" and (r < 100 or r % 100 == 0) else " "
    return head + joint + spell(r, lg, m)


def wer(ref, hyp, lang="en", names=()):
    """Word error rate of a voice line. names: words this language's recogniser cannot spell (English titles in a dub,
    pronounce respellings); they are not counted, the words around them are. A difference that sounds alike
    ("controlo"/"controle", "aprendes ia"/"aprendezia") is the recogniser's spelling, not the voice."""
    lg, m = numwords(lang)  # Whisper writes "45", the script says "forty-five": compare as words
    hyp = re.sub(r"\b(\d+)[.,]5\b", rf"\1 {HALF[lg]}", hyp)  # "3.5 hours" is "three and a half hours"
    if lg != "en":
        hyp = re.sub(r"\b(\d+)h30\b", rf"\1 horas {HALF[lg]}", hyp)

    def words(s):
        s = s.replace("€", " euros ")
        sp = [spell(int(x), lg, m) if x.isdigit() and len(x) <= 4 else x for x in norm_words(s, PCT[lg])]
        return [SAME.get(lg, {}).get(w, w) for x in sp for w in x.split()]

    ref, hyp, names = words(ref), words(hyp), set(words(" ".join(names)))
    sm = difflib.SequenceMatcher(a=ref, b=hyp, autojunk=False)
    errs, diffs = 0, []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        r, h = "".join(ref[i1:i2]), "".join(hyp[j1:j2])
        if op == "equal" or r == h or (r and h and difflib.SequenceMatcher(a=r, b=h).ratio() >= 0.75):
            continue  # "map maker" == "mapmaker"
        own = [w for w in ref[i1:i2] if w not in names]
        if i2 > i1 and not own:
            continue
        errs += len(own) if len(own) < i2 - i1 else max(i2 - i1, j2 - j1)
        diffs.append((" ".join(ref[i1:i2]), " ".join(hyp[j1:j2])))
    return errs / max(1, len(ref)), diffs
