"""What the command of a gate starts: pytest, govrun, or neither (the queue rule in references/verify-gates.md)."""

import os
import re
import shlex

_SHELLS = ("sh", "bash", "zsh", "dash")
_PRINTS = ("echo", "printf", "grep", "rg", "which", "type")                  # these only name pytest
_BEFORE = ("if", "then", "else", "elif", "do", "while", "until", "!", "{", "time", "exec", "command")
_PYTEST = re.compile(r"""(?:^|[\s/(`"'=;&|]|-m)(?:pytest|py\.test)(?:-m)?(?![\w./=-])""")
_READS = ("grep", "log", "diff", "show", "ls-files", "blame")               # git commands that only name pytest
#: govrun as the program: first in the command, before an option (`python3 x/govrun.py --class ci`), or `G=x/govrun`.
_GOVRUN = re.compile(r"""^(?:\S*/)?govrun(?:\.py)?(?=\s|$)|(?:^|[\s/(`"'=])govrun(?:\.py)?["']?(?=\s+-)|(?:^|\s)\w+=(?:\S*/)?govrun(?:\.py)?$""")


def _script(argv):
    """The text that a `bash -c` argv runs, or None for a direct command."""
    for i, w in enumerate(argv[:-1]):
        if re.fullmatch(r"-\w*c", w) and any(os.path.basename(x) in _SHELLS for x in argv[:i]):
            return argv[i + 1]
    return None


def _commands(argv):
    """The commands of ARGV as word lists, without comments and what stands before the program. This is a word split, not
    a shell parser: a script that cannot be split comes back as one command, its whole text."""
    text, commands = _script(argv), [list(argv)]
    if text is not None:
        lex = shlex.shlex(text.replace("\\\n", " "), posix=True, punctuation_chars="();<>|&\n")
        lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
        try:
            words = list(lex)
        except ValueError:
            return [[text]]
        commands, comment = [[]], False
        hidden = re.search(r"""['"\\]#""", text)          # a quoted # is no comment, and the split lost the quotes: keep all
        for w in words:
            ends = bool(w) and set(w) <= set("();<>|&\n")
            comment = "\n" not in w if comment and ends else comment or (w.startswith("#") and not hidden)
            if ends:
                commands.append([])
            elif not comment:
                commands[-1].append(w)
    for k, c in enumerate(commands):
        while c and (c[0] in _BEFORE or re.match(r"\w+=", c[0]) and len(c) > 1):
            c = c[1:]
        commands[k] = c
    return [c for c in commands if c]


def _only_names(c):
    """True for a command that prints or searches words, unless a command substitution runs inside it."""
    names = os.path.basename(c[0]) in _PRINTS or c[0] == "-v" or (c[0] == "git" and c[1:2] and c[1] in _READS)
    return names and not any("$(" in w or "`" in w for w in c)


def runs_tests(argv):
    """True when a command of ARGV starts pytest. A command that only prints or searches the word does not count.
    In doubt it counts: a needless wait is better than a run outside the queue."""
    return any(not _only_names(c) and any(map(_PYTEST.search, c)) for c in _commands(argv))


def calls_govrun(argv):
    """True when a command of ARGV starts govrun itself. The word after pytest is an argument of pytest (`-k govrun`)."""
    for c in _commands(argv):
        line = " ".join(c)
        call, test = _GOVRUN.search(line), _PYTEST.search(line)
        if call and not _only_names(c) and not (test and test.start() < call.start()):
            return True
    return False
