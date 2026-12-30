"""Does a command of an agent drive the browser or the window of Orca? The click check of owner_word.py asks this.

It finds an agent that presses without a thought for the owner's page. It stops nobody who hides the command (a script file,
a name built from parts), so a new way to hide one is no reason to add a rule: see `page_uses` in owner_word.py."""
import re

# The owner keeps the page open in a tab of Orca, so there an agent can press without naming the page. Commands that only look do not count,
# and neither does an app that the command names, when it is not Orca. A new command of Orca counts until it is in a list of LOOKS.
# `orca click` is the short form of `orca browser click`, and stands beside other commands: so for it the acting ones are listed.
LOOKS = {"browser": {"tab", "snapshot", "screenshot", "full-screenshot", "pdf", "get", "is", "console", "network", "wait", "viewport"},
         "computer": {"get-app-state", "list-apps", "list-windows", "wait", "capabilities", "permissions", "launch-app"}}
ACTS = "click dblclick keypress type inserttext eval exec find fill select select-all check uncheck mouse goto focus drag clear upload".split()
ORCA_ITSELF = re.compile(r"\\?(?:\S*/)?orca|\$\{?(?i:orca)\w*\}?")
ITS_APP = re.compile(r"--app[\"'`,\s=]+([\w.]+:?|\$)")
# One look at a whole transcript finds the short form: a word more in PAGE_WORDS for each of ACTS took 5 times as long.
SHORT = re.compile(rb"(?i:orca)\w*(?![/-])(?:\\n|\W){1,12}(?:--?\w.{0,200}?\W)?(?:%s)\b" % "|".join(ACTS).encode())


def after_flags(words):
    """The words from the first command on: flags go, and so does the value of a flag, when it is no command that this file knows."""
    while words and words[0].startswith("-") and words[0] != "--help":
        known = words[1:] and (words[1] in LOOKS or words[1] in ACTS or words[1].startswith("-") or any(words[1] in looks for looks in LOOKS.values()))
        words = words[1:] if known else words[2:]
    return words


def in_orca(text):
    """True when this command drives the browser or the window of Orca, or an app that it does not name."""
    named = ITS_APP.findall(text)
    for part in re.split(r"[\n;|&]+", text.replace("\\\n", " ")):
        words = [w for w in re.split(r"[\s\"'`,\[\]()]+", part) if w]
        for i in (i for i, word in enumerate(words) if ORCA_ITSELF.fullmatch(word)):
            group, *rest = after_flags(words[i + 1:i + 40]) or [""]
            if group in ACTS:
                group, rest = "browser", [group, *rest]
            verb, *rest = after_flags(rest) or ["?" if rest else ""]          # a command word that went as the value of a flag still counts
            if group not in LOOKS or verb in ("", "--help") or rest[:1] == ["--help"] or verb in LOOKS[group] and not (verb == "wait" and "--fn" in text):
                continue
            apps = {a.casefold() for a in ITS_APP.findall(part) or named}
            if group == "browser" or not apps or apps & {"orca", "com.stablyai.orca", "pid:", "$"}:
                return True
    return False


def used_in(uses, since, until):
    """True when the agent with these page_uses (owner_word.py) could press the page's button in that time. NaN is in each time."""
    before = [u for u in uses if not u[0] > until]
    now = [u for u in before if not u[0] < since]
    return any(presses for *_, presses in now) or any(opens for _, opens, _, _ in before) and any(browser for _, _, browser, _ in now)
