"""A step for the owner that does not say why only the owner can do it goes back to its tab, once.

The run only names the step ({card, step}); the program checks it and sends fixed words. coordinator.py calls this.

Each return has the same careful words, also for a harmless step: nobody can list all the steps that are safe to order
(three reviews, 2026-12-29; the owner's choice of that day). So no return ever tells a tab to do a step.
"""
import time

import coordinate_state as cs
import owner_word as ow
from today import wrote

ON = True                               # False: no card starts a run and nothing goes back
WAIT_S = 86400                          # a tab gets no other return for so long, unless the owner answers one of its cards
WHOLE = 8000                            # a longer card never fits the input whole, so no run reads it: it stays with the owner
SCHEMA = {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["card", "step"],
                                     "properties": {"card": {"type": "string"}, "step": {"type": "integer"}}}}
RULE = """- "returns": the part "TASKS FOR THE OWNER" lists steps that tabs gave the owner to do by hand. The agents can run commands on
  that computer, use its browser with the owner's open sign-ins, read and move files, use AWS and GitHub, and send messages to
  other agents. Put {"card", "step"} for each step whose text does not say why only the owner can do it, also a step about
  money, a sign-in or a delete: the program only asks the tab for the reason. Judge a step by its own words: the card's reasons do not
  count for it. Do not name a step that by itself shows that it needs the owner's body: to connect a thing, to write on paper, or
  to press a key to try it on his own screen. Write no order and no other word about these steps."""
ASK = "Say in the step below why you cannot do it yourself. Do not act on the step before the owner answers."
REASON = "The step does not say why only the owner can do it."


def line(value):
    return " ".join(str(value or "").split())


def short(value, limit):
    return line(value)[:limit]


def blocked(log, picks, session, live):
    """True after a return to this tab, for 24 hours or until the owner answers one of its cards."""
    given = [d["ts"] for d in log if d["type"] == "direction" and d.get("card") and d.get("session") == session
             and (d["sent"] or d["proposed"] and not live) and d["ts"] > time.time() - WAIT_S]
    return bool(given) and not any(p.get("session") == session and p["ts"] > max(given) for p in ow.picks(picks))


def waiting(desk, live):
    """The open, unanswered cards with steps from an open tab that may get a return now."""
    if not ON:
        return []
    open_ = {t["session"] for t in desk.today.open}
    return [c for c in desk.today.state()["cards"] if c.get("steps") and not c.get("sent") and not c.get("wrote")
            and c.get("session") in open_ and len(rows([c])[0]) <= WHOLE and not blocked(desk.log, desk.today.picks, c["session"], live)]


def events(cards, seen):
    """A card that no good run saw starts a run."""
    return {"card-" + c["id"]: "The tab “%s” gave the owner steps to do by hand." % c["tab"] for c in cards if "card-" + c["id"] not in seen}


def rows(cards):
    """What the run reads of these cards, each one whole: no part of a card is cut. The replay of past steps uses it too."""
    return ["- card %s of the tab %s. Its title: %s. Its reasons: %s\n%s" % (
        c["id"], short(c["tab"], 120), line(c.get("title")) or "none", line(" ".join(c["why"])) or "none",
        "\n".join("  step %d: %s" % (i, line(s["text"])) for i, s in enumerate(c["steps"], 1))) for c in cards]


def still_asks(home, card):
    """True while the newest question of the tab is the one of this card and has no answer. It reads the transcript from the disk now:
    the facts of the page are some seconds old. The time of the question counts, because a tab that asks the same step again after
    the owner's "No, stop" makes a card with the same id."""
    paths = list(home.glob(".claude/projects/*/%s.jsonl" % card["session"]))
    if not paths:
        return False
    data = cs.asks().lines(max(paths, key=lambda p: p.stat().st_mtime))       # a new reader: it remembers nothing
    asked = cs.question(data)
    return bool(asked) and asked[0] == card["asked"] and not wrote(data, asked[0], None)


def orders(answer, listed, now):
    """[(card, message)]: one message for each card that was listed, is still open (`now`) and has a named step."""
    named = [r for r in answer.get("returns") or [] if isinstance(r, dict)]
    out, tabs = [], set()
    for card in listed:
        steps = sorted({r["step"] for r in named if r.get("card") == card["id"] and isinstance(r.get("step"), int) and 0 < r["step"] <= len(card["steps"])})
        if not steps or card["session"] in tabs or all(c["id"] != card["id"] for c in now):
            continue
        tabs.add(card["session"])       # one return for a tab, also when it has two cards
        texts, room = [line(card["steps"][i - 1]["text"]) for i in steps], 1800 // len(steps)
        out.append((card, "\n".join([ASK, *("- " + t[:room] for t in texts)])[:2400]))
    return out
