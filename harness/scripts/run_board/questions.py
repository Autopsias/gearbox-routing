"""The words of a session's message as cards: the decisions with their options, the steps of a task, and what makes an
answer risky. Only text goes in and out; today.py reads the tabs and keeps the state."""
import hashlib
import json
import re
from typing import Any

from coordinate_state import PASTED, PASTED_PICK, about_more
from history import sj

OPTION = re.compile(r"^\s*(?:[-*]|\d+\.)\s+\*\*([A-Z]\d)\b[ .:]*(.*?)\*\*[ .:]*(.*)$")
PLAIN_OPTION = re.compile(r"^\s*[-*]\s+([A-Z]\d)(\s*\([^)]*\))?:\s+(\S.*)$")                          # "- D2: keep it", with no bold
ROW = re.compile(r"^\s*\|\s*\**([A-Z]\d\b|\d(?=[\s*|(]))\**([^|]*)\|(.*?)\|?\s*$")
NUMBER = re.compile(r"^\s*(\d)\.\s+(?:\*\*(.*?)\*\*)?[ .:]*(.*)$")
DECISION = re.compile(r"^[\s#>]*\*\*(?:[\w ]{1,20},? )?decision\b(?: ([A-Z])\d?\b)?(.*)$", re.I)
TITLE = r"^[\s>]*(?:#+\s*\**|\*\*|(?=Decision ))(?:Decision )?%s\d?\b(?:\s*\([^)]*\))?[^:.?\n]{0,30}[:.]\**\s*(.+?)\**\s*$"
IN_LINE = r"\b[Dd]ecision %s\b(?:[,:]? +([^.?]+\?)|[,:] +([^.?(]+))"     # "decision F, how wide shall it be?", or the same with no "?"
MY_PICK = re.compile(r"\s*\((?:my pick|recommended)(?:(?: is)?:? ?[A-Z]?\d)?\)|, my pick\W*$", re.I)
PICK_LINE = re.compile(r"\bmy pick(?: is)?:? \**([A-Z]?\d)\b", re.I)
LETTER = re.compile(r"^\s*[-*]\s+(?:\*\*)?([A-D])(?:\*\*)?[.:)]\s*(?:(.*?)\*\*)?[ .:]*(.*)$")     # "- **A. Delete it (my pick).** You get ..."
LETTER_ROW = re.compile(r"^\s*\|\s*\**([A-D])(?=[\s*|(.:])\**([^|]*)\|(.*?)\|?\s*$")                        # "| **A (my pick)** | one more round | 1 hour |"
LETTERS = re.compile(r"Needs you\W+.*\b[A-C]\b(?:, [B-D]\b)*,? or [B-D]\b")                  # "A and B" names two decisions, not two options
LETTER_PICK = re.compile(r"\bmy pick(?: is)?:? \**([A-D])\b", re.I)
STEP = re.compile(r"^\s*(\d+)\.\s+(.*)$")
POINTS = re.compile(r"\b(?:above|below|steps?|actions?|commands?|sign-ins?)\b", re.I)   # the line names a list, and the list says what to do
STEPS = re.compile(r"\b(?:steps?|actions?|commands?|sign-ins?)\b", re.I)            # "decision A above" names a card, not a list
NOTHING = re.compile(r"^\W*If you (?:do|change|answer) nothing\W+(.*)$", re.I)
FOLLOWUP = re.compile(r"(?<!\w)([A-Z]\d) (.+?)(?=[;.]\s+[A-Z]\d |[;.]?\s+my pick\b|$)", re.I | re.S)
RISKS = (("It deletes something for good", r"\bdelet|\berase|\bpurge|\bpermanent|\bremov(?:e|es|al|ing)\b|\bclean(?:s|ing)?[- ]?up\b|\bprun(?:e|es|ing)\b|\btrash\b"),
         ("It costs money", r"\bpay\b|\bpaid\b|\bbuy\b|\bpurchase|\bbilling|\bmoney\b|\bspend(?:ing)? limit|\bcost cap"),
         ("It uses a secret", r"\bpassword|\bcredential|\bapi key|\baccess key|\brotate\b"),
         ("It widens permissions", r"\bpermission|\ballowlist|\bbypass"),
         ("It is a public release", r"\bpublish|\bpublic\b|\brelease\b"))
NO_REQUEST = re.compile(r"[<\[/]|You have \d+ orchestration message|This session is being continued", re.I)      # a command, a pasted notice, Orca, another session
GO_ON = re.compile(r"\W*(?:retry|continue|go on|resume|try again|status|eta|check(?: and (?:eta|update))?)?\W*|[<\[].*|/[\w:-]+(?:\s.*)?|You have \d+ orchestration message.*", re.I | re.S)     # no words about a question; Orca types the last one
NAMES = re.compile(r"\b[Dd]ecisions? ((?:[A-Z]\d?\b(?:, and |, | and | or )?)+)|\b([A-Z])\d\b")      # the decisions that a "Needs you" line names
CHANGES_NOTHING = re.compile(r"\W*(?:no|nothing|keep|leave|later|do not|don't)\b", re.I)


def plain(text):
    """Markdown marks out: the page shows words, never markup from a session."""
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1", text)
    return " ".join(re.sub(r"\*\*|`|^#+\s*", "", text).split())


def upper(text):
    """The first letter as a capital: a session writes "**A1:** yes, merge it", and here that is a sentence."""
    return text[:1].upper() + text[1:]


def sentences(text, limit=170):
    """The first words that say something, cut at the end of a sentence when that is possible. A line that ends in a colon
    announces text that is not here, so its last part goes."""
    first = next((line for line in text.split("\n") if re.search(r"\w", line) and not line.lstrip().startswith(("|", "#", "```"))), "")
    first = plain(first)
    if len(first) <= limit and not first.endswith(":"):
        return first
    cut = first[:limit] + (" " if len(first) <= limit else "")
    if (end := cut.rfind(". ")) > 40:
        return cut[:end + 1]
    end = cut.rfind(": ")
    return cut[:end if end > 40 or len(first) <= limit else cut.rfind(" ")] + " …"


def risk(words):
    """What makes a slip of the hand expensive here, or None: then the page asks for a second click."""
    words = " ".join(re.sub(r"[*`\[\]]", "", words).replace("_", " ").split())
    words = re.sub(r"\b(?:with no|without(?: a| any)?) (?:delete|remove|deletion|removal) (?:rights?|permissions?|access)\b", "", words, flags=re.I)
    return next((reason for reason, pattern in RISKS if re.search(pattern, words, re.I)), None)


def option_risk(card, one):
    """The risk of one option, with the words of its question: "Yes" says nothing alone. "Nothing" under "Which folders do I
    delete?" has only its own words to warn about."""
    own = "%s %s" % (one["text"], one["detail"])
    return risk(own if CHANGES_NOTHING.match(one["text"]) else " ".join([card["title"], *card["why"], own]))


def own_words(card):
    """The words of the question itself. `raw` can hold the rest of the message too, and that can name any tab."""
    return " ".join([card["title"], *card["why"], card["idle"], *(o["text"] + " " + o["detail"] for o in card["options"])])


def followup_label(title):
    """The number of the follow-up that a question asks, or None: its title starts with "Follow-up aa11aa:"."""
    m = re.match(r"follow-up (\w+):", title, re.I)
    return m[1] if m else None


def ident(*parts):
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:12]


def append(path, rec):
    """One record on a line of its own. A write that stopped in the middle left a line with no end: joined to it, this record would be lost too."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as f:                   # single-writer: the one Run Board server
        end = f.seek(0, 2)
        f.seek(max(end - 1, 0))
        rest = f.read(1) not in (b"", b"\n")
        f.write(b"\n" * rest + json.dumps(rec, ensure_ascii=False).encode() + b"\n")


def seen(card):
    """A mark of all words of the item. A click sends back the mark that was on the screen, so it never answers changed words."""
    return ident(card.get("raw"), card["text"], card["title"], card["why"], card["options"], card["steps"], card["idle"])


def waiting(shown):
    """How many of these cards wait for an answer: the one number of the page and of each line that names it."""
    return sum(1 for c in shown if not c.get("sent") and not c.get("wrote") and not c.get("typed"))


def typed_after(said, asked, letter=None):
    """The time of the newest text that a person typed in the tab after `asked`, from its owner_word.answers, or None.
    A notice, a command and a pasted summary are not typed text, nor is the answer to another question box. A text that only
    asks for the status or says to go on (GO_ON), or names decisions and is not codes alone for this one, answers nothing. A pasted or dictated text counts, unless it asks something. It can be no answer, so the card stays and only leaves the number."""
    return max((at for at, _, _, words, before in said if at > asked and not before.startswith('[{"')
                and (text := PASTED.sub("", words).strip()) and not NO_REQUEST.match(text) and not GO_ON.fullmatch(text) and not about_more(words, letter)
                and not ("?" in text and PASTED.search(words))), default=None)


def request(said):
    """The last request in a tab, from its owner_word.answers, or None. An agent can type into a tab too, so nobody may call
    these the owner's words. The answer to a question box is no request: its question is JSON."""
    texts = [text for _, _, _, words, asked in said if len(text := PASTED.sub("", words).strip()) >= 40 and not NO_REQUEST.match(text) and not asked.startswith('[{"')]
    return texts[-1][:600] if texts else None


def spoken(text, letter):
    """The words of an answer. A pasted or dictated text loses its tags only when it is nothing but a pick of this card, like
    "A1". Any other paste keeps them and closes nothing: the free ones also held program output and texts of others."""
    inner = PASTED.sub("", text).strip()
    return inner if letter and PASTED_PICK.fullmatch(inner) and re.search(r"\b%s\d\b" % letter, inner, re.I) else text


def heading(line, letter=None):
    """(letter, title) when this line opens a decision (the one of `letter`, when given), else None."""
    m = (DECISION.match(line) or (letter and re.match(TITLE % letter, line)))
    if not m:
        return None
    found, rest = (m[1] or "", m[2]) if m.re is DECISION else (letter, m[1])
    lead = re.match(r"\s*(?:\([^)]*\))?(?:, from (?:the tab )?[\"“][^\"”]*[\"”]|[^:?]{0,30}):\s+", rest) if m.re is DECISION else None
    if lead and (lead[0].startswith(", from") or not risk(lead[0])):      # else "delete the folders: go on?" loses what it does
        rest = rest[lead.end():]
    return found, plain(rest).strip(" .:")


def table_row(line, header, row=ROW):
    """An option in a table, "| A1 | trim the disk | 5 GB |", or with no bold, as the list line that OPTION reads."""
    if m := PLAIN_OPTION.match(line):
        return "- **%s%s:** %s" % (m[1], m[2] or "", m[3])
    m = row.match(line)
    if not m:
        return line
    names, cells = [plain(x) for x in header.strip().strip("|").split("|")][1:], [plain(x) for x in m[3].split("|")]
    if own := plain(MY_PICK.sub("", m[2])).strip(" .:*"):      # "| **F1. Lean (my pick)** | 180 runs |": the name stands beside the key
        names, cells = ["", *names], [own, *cells]
    more = ["%s: %s." % (n, c.rstrip(".")) if n else c for n, c in zip(names[1:] + [""] * len(cells), cells[1:]) if c]
    return ("%s. **%s%s** %s" if m[1].isdigit() else "- **%s: %s%s** %s") % (m[1], MY_PICK.sub("", cells[0]), " (my pick)" if MY_PICK.search(m[2] + m[3]) else "", " ".join(more))


def new_card(before, at, letter=None):
    """The card that the newest decision heading in `before` opens; `at` is the number of the line after `before`.
    With no heading: None, or a card of `letter`, whose title is the line that asks. A card with options always has a title."""
    opens = [(i, h[1], "", h[0]) for i, line in enumerate(before) if (h := heading(line, letter))]
    named = [o for o in opens if letter in (None, o[3])][-1:]
    if not named and letter:
        asks = [(i, m[1] or m[2], line[m.end():].lstrip(" .:"), "") for i, line in enumerate(before) if (m := re.search(IN_LINE % letter, line))]
        lines = [(i, line, "", "") for i, line in enumerate(before) if re.search(r"\w", line) and not line.lstrip().startswith("|")]
        named = ([a for a in asks if a[1].endswith("?")][:1] or [o for o in opens if not o[3]][-1:] or asks[:1]      # "**Decision: merge it?**" has no letter
                 or [a for a in lines if "?" in a[1]][-1:] or lines[-1:] or [(len(before), "", "", "")])
    if not named:
        return None
    i, title, rest, found = named[0]
    first = min([i, *(o[0] for o in opens if o[3] in ("", letter or found))])            # an earlier heading can hold the word "delete": it stays on the card
    return {"letter": letter or found, "title": plain(title).strip(" .:,"), "why": [rest, *before[first:i], *before[i + 1:]], "options": [], "pick": None, "idle": "",
            "at": at - len(before) + first}


def finish(card):
    for mark in ("numbered", "at"):
        card.pop(mark, None)
    if m := PICK_LINE.search(card["title"]):          # "Do I merge it? My pick is E1, because ..."
        card["pick"], card["title"] = card["pick"] or m[1], card["title"][:m.start()].strip()
    if m := re.match(r"(.{10,}?\?)\s+(\S.*)$", card["title"]):      # the question is the title; what follows explains it
        card["title"], card["why"] = m[1], [m[2], *card["why"]]
    card["title"] = upper(card["title"])
    card["why"] = [plain(x) for x in card["why"] if re.search(r"\w", x) and not x.lstrip().startswith("|")]
    return card


def take_option(card, key, name, more):
    if MY_PICK.search(name + more) or key in PICK_LINE.findall(name + " " + more):
        card["pick"] = key
        name, more = (re.sub(r"\s*\**\bmy pick(?: is)?:? \**" + key + r"\b[*.]*", "", MY_PICK.sub("", x), flags=re.I) for x in (name, more))
    name, more = (plain(MY_PICK.sub("", x)).strip(" :") for x in (name, more))
    card["options"].append({"key": key, "text": upper(name or more).rstrip("."), "detail": upper(more) if name else ""})


def cards(text):
    """Each decision of a message: {letter, title, why, options [{key, text, detail}], pick, idle, raw}. `raw` is all its
    text, from its heading to the next decision: it decides if a click may answer, so no parsing can hide a word from it."""
    found: list[dict[str, Any]] = []
    before: list[str] = []                              # the lines since the last option
    card: dict[str, Any] = {"letter": "", "options": []}
    header, lines = "", text.split("\n")
    own_keys = {m[1][0] for line in lines if (m := OPTION.match(table_row(line, "")))}      # "A1" options: then a numbered list under "Decision A" explains
    for at, line in enumerate(lines):
        if line.lstrip().startswith("|") and not ROW.match(line) and re.search(r"\w", line):
            header = line
        line = table_row(line, header)
        lettered = OPTION.match(line)                           # also "1. **J1: ...**"
        numbered = None if lettered else NUMBER.match(line)
        opened = new_card(before, at) if numbered else None
        if opened and opened["letter"] in own_keys:             # it explains the next decision: no option of this card or the one before
            before.append(line)
            continue
        known = [o["key"] for o in card["options"]]
        if lettered and (card["letter"] != lettered[1][0] or not known or lettered[1] in known):      # a key again: a second decision of that letter
            found.append(card := new_card(before, at, lettered[1][0]))
        elif opened:
            found.append(card := {**opened, "numbered": True})
        if one := lettered or (numbered if card.get("numbered") else None):
            take_option(card, one[1] if lettered else card["letter"] + one[1], one[2] or "", one[3])
            before = []
            continue
        before.append(line)
        if m := NOTHING.match(line):
            card["idle"] = plain(m[1])
        elif (m := PICK_LINE.search(line)) and m[1] in known:
            card["pick"] = m[1]
    kept = [c for c in found if len(c["options"]) > 1]
    for card, end in zip(kept, [c["at"] for c in kept[1:]] + [len(lines)]):
        # shortcut: a warning above the first question does not count, because that would take the button from 65 of 441 real
        # questions; the proof of a click tells the asking tab to refuse a delete. Widen it when such a click really arrives.
        card["raw"] = "\n".join(lines[card["at"]:end]) if card["title"] else text
    return [finish(c) for c in decisions(kept, lines)] or letter_card(text)


def decisions(found, lines):
    """`found` without a list that is no question: a table of faults has rows like "O1", and the "Needs you" line asks for A and B.
    A list goes only when each decision of that line has its own card here, and the list is a table with no heading of its
    letter, no pick and no "if you do nothing". In each other case it stays."""
    needs = next((line.partition("Needs you:")[2] for line in reversed(lines) if "Needs you:" in line), "")
    named = {letter for m in NAMES.finditer(needs) for letter in (re.findall(r"[A-Z]", m[1]) if m[1] else m[2])}
    if not named or named - {c["letter"] for c in found} or STEPS.search(needs):     # "actions 1 to 3" can point at the list
        return found
    return [c for c in found if c["letter"] in named or c["pick"] or c["idle"] or any((h := heading(x, c["letter"])) and h[0] == c["letter"] for x in lines)
            or not any((m := ROW.match(x)) and m[1].startswith(c["letter"]) for x in lines)]


def letter_card(text):
    """The card of one decision whose options are plain letters, or []."""
    lines, header = text.split("\n"), ""
    for i, line in enumerate(lines):
        lines[i] = table_row(line, header, LETTER_ROW)
        header = line if lines[i] == line and line.lstrip().startswith("|") and re.search(r"\w", line) else header
    found = [(i, m) for i, line in enumerate(lines) if (m := LETTER.match(line))]
    if len(found) < 2 or [m[1] for _, m in found] != list("ABCD")[:len(found)] or not LETTERS.search(text):
        return []
    before = [x for x in lines[:found[0][0]] if re.search(r"\w", x) and not x.lstrip().startswith("|")]
    at = max((i for i, x in enumerate(before) if "?" in x), default=len(before) - 1)             # no heading: the last question, or else the last line, is the title
    context = before[max(at - 2, 0):max(at, 0)] + before[at + 1:]
    card = new_card(before, len(before)) or {"letter": "", "title": plain("".join(before[at:at + 1])).strip(" .:"), "why": context, "options": [], "pick": None, "idle": ""}
    for _, m in found:
        take_option(card, m[1], m[2] or "", m[3])
    if m := LETTER_PICK.search(text):
        card["pick"] = card["pick"] or m[1]
    card["idle"] = next((plain(m[1]) for x in lines if (m := NOTHING.match(x))), "")
    return [{**finish(card), "raw": text}]


def box_cards(needs):
    """The questions of an open question box. Only its own tab takes the answer: a message to that tab waits until the box
    is closed (tested 2026-12-27)."""
    found = []
    for q in (sj.load_dict(needs.partition(": ")[2]) or {}).get("questions") or []:
        asks = plain(str(q.get("question") or ""))
        m = re.match(r"(.+?[?.])(?:\s+(.*)|$)", asks)
        title, more = m.groups() if m else (asks, "")
        card = {"letter": "", "title": title.rstrip("."), "why": [more or ""], "options": [], "pick": None, "idle": "", "raw": q.get("question") or "", "box": True}
        for n, one in enumerate(q.get("options") or [], 1):
            take_option(card, str(n), one.get("label") or "", one.get("description") or "")
        found.append(finish(card))
    return found


def steps(text, needs, options=()):
    """The numbered actions of the message, when its "Needs you" line only points to them ("step 1 above").
    A step that only asks for one of `options` is left out: the page shows that choice as a card."""
    runs = []
    for line in text.split("\n") if (STEPS if options else POINTS).search(needs) else ():
        if m := STEP.match(line):
            if m[1] == "1" or not runs:
                runs.append([])
            runs[-1].append(re.sub(r"\*\*", "", re.sub(r"\[([^\]]+)\]\((https://[^)]+)\)", r"\1 (\2)", m[2])).strip())
    return [s for s in (runs[-1] if runs else []) if not set(options) & set(re.findall(r"\b[A-Z]?\d\b", s))]


def followup_card(item):
    """A follow-up that waits for the owner keeps its options in one line: "A1 ...; A2 ...; my pick: A1"."""
    asks = item.get("needs_you") or ""
    options = [{"key": k, "text": upper(plain(t)).rstrip(".;"), "detail": ""} for k, t in FOLLOWUP.findall(asks)]
    pick, before = PICK_LINE.search(asks), re.split(r"(?<!\w)[A-Z]1 ", asks)[0]
    return {"letter": "", "title": plain(item.get("title") or ""), "why": [plain(x) for x in (item.get("result"), before) if x],
            "options": options, "pick": pick[1] if pick else None, "idle": "", "raw": " ".join([item.get("title") or "", item.get("result") or "", asks])}
