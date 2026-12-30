"""What stands behind a question on the Today page: the tab's own message, what led to it, and what the owner answered in the tab.

The page shows the words of the tab, never a summary by a model. today.py calls these with the records of an open tab."""
import json
import re
import time
from datetime import datetime

import coordinate_state as cs
import owner_word as ow
from questions import GO_ON, LETTERS, NO_REQUEST, cards, plain, spoken

REPORT = 400                           # a shorter message of a tab says what it does next; a longer one is a report
LED, MOST = 8, 9000                    # so many earlier messages for a question, and so many characters of each
NEWS = (b'"human"', b'"answers"', b"Needs you:", b"AskUserQuestion")       # only these records open or close a question
PICKS = r"\W*(?:(?:yes|ok|okay|go with|take|pick|do|option|decision)\b[ ,:]*)*(?:[A-Z]\d\b[ ,;+&]*(?:and )?)*%s\d\b(?!\s*\?|\s+(?:or|vs)\b)"      # "B1, but ...", "A3: Opus"; not "A1?" or "A1 or A2?"


def messages(data):
    """[(epoch, text)] of what the session itself said, oldest first."""
    found = {(ow.epoch(r["timestamp"]), text) for r in ow.records(data, (b'"text"',)) if r.get("type") == "assistant" and not r.get("isSidechain") and r.get("timestamp")
             and (text := "\n".join(b.get("text") or "" for b in ow.blocks(r, "text")).strip())}
    return sorted(found)


def last_words(data):
    """(epoch, text) of the newest message of the session itself."""
    return next(iter(messages(data)[-1:]), (0.0, ""))


def question_text(data, when, back=True):
    """(the message of the question at `when`, its cards). "Needs you: I1 or I2." can point at a card in an
    earlier message: then that message counts, because it holds what the owner needs to decide. Not for the coordinator
    (`back` False): its line names the picks of other tabs, and an answered card of its own came back."""
    said = [t for r in ow.records(data, (b"Needs you:",)) if r.get("type") == "assistant" and 0 < ow.epoch(r.get("timestamp")) <= when
            if (t := "\n".join(b.get("text") or "" for b in ow.blocks(r, "text")).strip())]
    if not said:
        return "", []
    needs = cs.NEEDS.findall(said[-1])
    letters = cs.letters(needs[-1]) | set(re.findall(r"\b([A-Z]) \(1 =", needs[-1])) if needs else set()     # also "A (1 = yes; 2 = no)"
    named = set(re.findall(r"\b[A-D]\b", needs[-1])) if needs and not letters and LETTERS.search("Needs you: " + needs[-1]) else set()      # "A, B or C"
    for text in reversed(said if (letters or named) and back else said[-1:]):
        found = cards(text)
        if found and (text is said[-1] or {o["key"] for o in found[-1]["options"]} == named):
            return text, found
        if found and letters & {c["letter"] for c in found}:
            return text, [c for c in found if c["letter"] in cs.asked_for(needs[-1], text) | letters]
        if found and named:                             # plain letters can only mean the newest question before
            break
    return said[-1], []


# ---- the background of a question ----
def short(text):
    return text if len(text) <= MOST else text[:MOST].rsplit(" ", 1)[0] + " …\n\n(The rest stands in the tab.)"


def story(tab, asked, asks):
    """{parts: the message that asks, and a newer one that only points to it; led: the reports and the typed texts before it}.
    `asks` is the message with the question. It is empty for a question box: then the last message before the box counts."""
    said = [m for m in messages(tab["asks"] + b"\n" + tab.get("data", b"")) if m[0] <= asked]
    parts = [m for m in said if m[1] == asks][-1:]
    parts += [m for m in said[-1:] if m not in parts]
    typed = [(at, text) for at, _, _, raw, before in ow.answers(tab["asks"]) if at < asked and not before.startswith('[{"')
             and (text := cs.PASTED.sub("", raw).strip()) and not NO_REQUEST.match(text) and not GO_ON.fullmatch(text)]
    led = [{"at": at, "who": "tab", "text": short(t)} for at, t in said if len(t) >= REPORT and (at, t) not in parts] + [{"at": at, "who": "typed", "text": short(t)} for at, t in typed]
    return {"parts": [{"head": "", "at": at, "text": short(t)} for at, t in parts], "led": sorted(led, key=lambda m: m["at"])[-LED:]}


def day(text):
    """"6 December" for a date of the ledger, or "" when it holds none."""
    try:
        return datetime.fromisoformat(str(text)).strftime("%-d %B")
    except ValueError:
        return ""


def followup_story(item):
    """The same shape for a follow-up: what its check found, what it checked, and where it comes from."""
    parts = [{"head": head, "at": None, "text": short(item[key])} for head, key in (("What the check found", "result"), ("What it checked", "check")) if item.get(key)]
    facts = [("Booked on %s." % day(item.get("created"))) * bool(day(item.get("created"))), ("It waited for: %s" % item.get("waits_for")) * bool(item.get("waits_for")),
             ("Repository: %s." % str(item.get("repo")).rstrip("/").rsplit("/", 1)[-1]) * bool(item.get("repo"))]
    if any(facts):
        parts.append({"head": "Where it comes from", "at": None, "text": "\n".join(f for f in facts if f)})
    return {"parts": parts, "led": []}


# ---- the owner's answer in the tab itself ----
def picks_one(words, letter):
    """True when this text picks an option of this decision: it starts with a pick and one of its sentences starts with an option of
    this decision, or one of its sentences is nothing but codes ("Why did it get worse?\\n\\nA1, B3"). The owner answers with a condition or
    a question too, "B1, but can we improve this?", and such a card stayed in the number. A pasted text can hold the
    words of others, so there only a text that is nothing but codes counts."""
    if cs.PASTED.search(words):
        return spoken(words, letter) != words
    text = words.strip()
    parts = [p.strip() for p in re.split(r"[.;\n]", text)]
    starts = re.match(PICKS % "[A-Z]", text, re.I) and any(re.match(PICKS % letter, p, re.I) for p in parts)
    return bool(letter) and bool(starts or any(cs.PASTED_PICK.fullmatch(p) and letter in cs.letters(p) for p in parts))


def wrote(data, asked, letter):
    """The owner's newest words in the tab after it asked, when they can be about this question, or None.

    Only words like "A1" close a question. Others can be an answer too ("Decision A, I like it, but ..."), so the card shows
    them and no longer counts, and the owner can still answer it here."""
    for at, _, _, words, _ in reversed(ow.answers(data)):
        text = spoken(words, letter)
        if at > asked and (picks_one(words, letter) or not GO_ON.fullmatch(text) and not cs.about_more(text, letter)):
            return {"ts": at, "text": cs.PASTED.sub("", text).strip()[:300]}
    return None


def closed(before, shown, tabs, keep_s):
    """The questions of the last read that an answer in their own tab closed since: they go to the answered ones for `keep_s`.
    They left the page with no word, so the owner could not see that the page knows the answer."""
    here, open_, found = {c["id"] for c in shown}, {t["session"]: t for t in tabs}, []
    for c in before:
        if c["id"] in here or not c["tab"] or c["session"] not in open_:
            continue
        asks = json.dumps(plain(c.get("raw") or ""), ensure_ascii=False)[1:-1] if c.get("box") else None
        said = [(at, text) for at, _, _, words, question in ow.answers(open_[c["session"]]["asks"]) if at > c["asked"] and (text := cs.PASTED.sub("", words).strip())
                and (question.startswith('[{"') and asks in plain(question) if asks else not GO_ON.fullmatch(text) and not NO_REQUEST.match(text))]
        one: dict | None = c["wrote"] if c.get("wrote") else {"ts": said[0][0], "text": said[0][1][:300]} if said else None
        if one and time.time() - one["ts"] < keep_s:
            found.append({**c, "wrote": one, "closed": True})
    return found


def news(reader, tab):
    """True when the transcript of this tab holds a new record that can open or close a question. It reads only the new bytes."""
    path, had = tab["path"], tab["asks"]
    if reader.known.get(path, (0,))[0] == path.stat().st_size:
        return False
    return any(n in reader.lines(path)[had.rfind(b"\n") + 1:] for n in NEWS)
