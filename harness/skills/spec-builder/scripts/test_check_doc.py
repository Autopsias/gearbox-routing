"""Tests for check_doc.py: one matrix over statement x figure x section, then one parametrized
test per rule, each case a failing document and its passing control."""
import itertools
import json
import os
import re
import resource
import signal
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_doc  # noqa: E402

SKILL = HERE.parent
TPL = SKILL / "templates" / "brief.md"
SECTIONS = ["Problem", "Who has it", "Today", "Success", "Out of scope", "Risks"]
LOG = "# Log — test\n\n## L1 · 2026-11-20 · brief · problem · answer\nQ: q\nA: \"a\"\n\n## L2 · 2026-11-20 · brief · today · answer\nQ: q\nA: \"a\"\n"
SOURCES = "| Id | Source | Location | Date |\n|---|---|---|---|\n| S1 | input | run command | 2026-11-20 |\n"
NOPIPES = "Id | Source | Location | Date\n---|---|---|---\nS1 | input | run command | 2026-11-20\n"
TICK = "\x60"
FENCE = TICK * 3


def make(tmp, line="Technicians lose time. [L1]", drop=None, status="draft", path="coaching",
         extra="", sources=SOURCES, log=LOG, title="# T\n", pre="", ftitle="T", log_decl="docs/spec/log.md", other_log=None):
    d = tmp / "docs" / "spec"
    d.mkdir(parents=True, exist_ok=True)
    body = ""
    for s in SECTIONS:
        if s == drop:
            continue
        body += f"\n## {s}\n{line if s == 'Problem' else 'Fine. [ASSUMPTION]'}\n"
    doc = (f"---\ntemplate: brief\ntemplate_version: \"1.0\"\ntitle: {ftitle}\nstatus: {status}\npath: {path}\n"
           f"created: 2026-11-20\nupdated: 2026-11-20\nlog: {log_decl}\n---\n{title}{pre}{body}{extra}\n"
           f"## Sources\n{sources}")
    (d / "brief.md").write_text(doc)
    if log is not None:
        (d / "log.md").write_text(log)
    if other_log is not None:
        (d / "other.md").write_text(other_log)
    return d / "brief.md"


def run(doc, *args):
    return subprocess.run([sys.executable, str(HERE / "check_doc.py"), str(doc), *args],
                          capture_output=True, text=True)


# statement kind -> (text without figure, text with figure, with figure and a source)
KINDS = {
    "log-id": ("Lose time. [L1]", "Lose 3 hours. [L1]", "Lose 3 hours. [S1]"),
    "assumption": ("Lose time. [ASSUMPTION]", "Lose 3 hours. [ASSUMPTION]", "Lose 3 hours. [S1] [ASSUMPTION]"),
    "neither": ("Lose time.", "Lose 3 hours.", "Lose 3 hours. [S1]"),
    "missing-log-id": ("Lose time. [L9]", "Lose 3 hours. [L9]", "Lose 3 hours. [L9] [S1]"),
}
# Rule per cell. I1/I2: a line needs a marker whose id exists. I3: an [ASSUMPTION]-only line has no digit.
EXPECT = {
    ("log-id", "none"): True, ("log-id", "no-source"): True, ("log-id", "source"): True,
    ("assumption", "none"): True, ("assumption", "no-source"): False, ("assumption", "source"): True,
    ("neither", "none"): False, ("neither", "no-source"): False, ("neither", "source"): True,
    ("missing-log-id", "none"): False, ("missing-log-id", "no-source"): False, ("missing-log-id", "source"): False,
}


@pytest.mark.parametrize("kind,fig,present", list(itertools.product(KINDS, ["none", "no-source", "source"], [True, False])))
def test_matrix(tmp_path, kind, fig, present):
    line = KINDS[kind][["none", "no-source", "source"].index(fig)]
    doc = make(tmp_path, line=line, drop=None if present else "Success")
    r = run(doc, "--log-base", str(doc.with_name("log.md")))
    assert (r.returncode == 0) == (EXPECT[(kind, fig)] and present), r.stdout
    if not present:
        assert "S-section" in r.stdout


def entry(n, kind="answer", lines='Q: q\nA: "a"'):
    return f"\n## L{n} · 2026-11-20 · brief · today · {kind}\n{lines}\n"


HEADLESS = dict(line="Lose time. [S1]", path="headless", log=None)
# Documents that try to hide an unmarked claim from the statement check, each with its control.
HIDE = [
    ("    Uncited claim.", "    Claim. [ASSUMPTION]"),  # indented
    ("    ### Uncited claim", "    ### Claim [ASSUMPTION]"),  # an indented heading is not a heading
    ("<!-- x -->## Uncited claim", "### Claim\nFine. [ASSUMPTION]"),  # a heading behind a comment is not a heading
    ("<!-- x -->Uncited claim.", "<!-- x -->Claim. [ASSUMPTION]"),  # after a comment
    ("<!-->Uncited claim.", "<!-->Claim. [ASSUMPTION]"),  # after an empty comment
    ("> Uncited claim.", "> Claim. [ASSUMPTION]"),  # quote
    ("+ Uncited claim.", "+ Claim. [ASSUMPTION]"),  # list
    ("1) Uncited claim.", "1) Claim. [S1]"),  # [S1]: the list number is a digit (I3)  # numbered list
    ("Uncited claim\n===", "Claim [ASSUMPTION]"),  # setext underline
    ("####### Uncited claim", "###### Claim\nFine. [ASSUMPTION]"),  # seven hashes make no heading
    ("[OPEN] Uncited claim.", "[OPEN]"),  # an [OPEN] line holds nothing else
    ("<details>Uncited claim.</details>", "<details>Claim. [ASSUMPTION]</details>"),  # HTML
]
L1_ONLY = LOG.split("\n## L2")[0] + "\n"
CORRECT = LOG + entry(3, "correct", 'Supersedes: L1\nQ: q\nA: "b"')
# rule -> [(failing document, its passing control, text the failure must hold)]. Each failing
# document differs from its control in the one thing the rule reads.
RULES = {
    "frontmatter": [
        (dict(status="done"), dict(status="draft"), "S-frontmatter: status"),
        (dict(path="guided"), dict(path="fast"), "S-frontmatter: path"),
        (dict(log_decl=""), dict(), "I7: log file not found"),
    ],
    "title": [(dict(title=""), dict(title="# T\n"), "'# <title>'")],
    "sections": [
        (dict(drop="Risks"), dict(), "'risks' is missing"),
        (dict(extra="\n## Problem\nAgain. [ASSUMPTION]\n"), dict(extra="\n## Open questions\n- OQ1: who?\n"), "more than once"),
        (dict(extra="\n## Budget\nNone. [ASSUMPTION]\n"), dict(extra="\n## Table of Contents\nProblem\n"), "not in the template"),
        (dict(extra="\n## Problem ##\nAgain. [ASSUMPTION]\n"), dict(extra="\n## Open questions ##\n- OQ1: who?\n"), "more than once"),
        # a "##" line inside a fence is not a heading, so it adds no section
        (dict(line="Lose time. [L1]\n## Today\nX. [ASSUMPTION]"),
         dict(line=f"Lose time. [L1]\n{FENCE}\n## Today\n{FENCE}"), "more than once"),
        (dict(line="Lose time. [L1]\n\n## Success\nEarly. [ASSUMPTION]", drop="Success"), dict(), "template order"),
        # four spaces of indent make code, not a heading: it does not stand for the section
        (dict(drop="Risks", extra="\n    ## Risks\nFine. [ASSUMPTION]\n"), dict(drop="Risks", extra="\n## Risks\nFine. [ASSUMPTION]\n"),
         "'risks' is missing"),
    ],
    "filled": [
        (dict(line="### Detail"), dict(line="### Detail\nLose time. [L1]"), "'problem' is empty"),
        (dict(line=f"{FENCE}\nLose time. [L1]\n{FENCE}"), dict(line="[OPEN]"), "'problem' is empty"),
    ],
    "template-comments": [
        (dict(line="Lose time. [L1]\n<!-- stance: push -->"), dict(line="Lose time. [L1]\n<!-- a note -->"), "template comments left"),
        # a template comment after text on the same line is still one
        (dict(line="Lose time. [L1] <!-- stance: push -->"), dict(line="Lose time. [L1] <!-- a note -->"), "template comments left"),
    ],
    "markers": [
        (dict(line="### Detail\nLose time."), dict(line="### Detail\nLose time. [L1]"), "I1/I2"),
        (dict(pre="\nUncited claim of 40 hours.\n"), dict(pre="\nMode brief chosen. [ASSUMPTION]\n"), "I1/I2"),
        (dict(line="<!-- x --> Lose time."), dict(line="<!-- x --> Lose time. [L1]"), "I1/I2"),
        (dict(line="Lose time. <!-- [L1] -->"), dict(line="Lose time. [L1] <!-- note -->"), "I1/I2"),
        (dict(line="| a | b |\n|---|---|\n| 1 | 2 |"), dict(line="| a | b |\n|---|---|\n| 1 | 2 [L1] |"), "I1/I2"),
        (dict(line="~~~\ncode\n~~~\nLose time."), dict(line="~~~\nLose time.\n~~~\nReal. [L1]"), "I1/I2"),
        (dict(line=f"{FENCE}\ncode\n{FENCE}\nLose time."),
         dict(line=f"{FENCE}{TICK}\n{FENCE}\nLose time.\n{FENCE}{TICK}\nReal. [L1]"), "I1/I2"),
        (dict(line="~~~\ncode\n" + FENCE + "\nstill code\n~~~\nLose time."), dict(line="~~~\ncode\n" + FENCE + "\nLose time.\n~~~\nReal. [L1]"), "I1/I2"),
        (dict(HEADLESS, line="Lose time. [L1]"), dict(HEADLESS), "headless document holds a log marker"),
        # a "<!--" inside a code span opens no comment, so it hides nothing after it
        (dict(line="Use `<!--` here. [L1]\nUncited claim.\n<!-- x -->"),
         dict(line="Use `<!--` here. [L1]\nCited claim. [L1]\n<!-- x -->"), "I1/I2"),
        # a head and separator of different widths make no table: the head is prose
        (dict(line="| Uncited claim |\n|---|---|\n| x | y [L1] |"), dict(line="| a | b |\n|---|---|\n| x | y [L1] |"), "I1/I2"),
    ] + [(dict(line=bad), dict(line=good), "I1/I2") for bad, good in HIDE],
    "log-citations": [
        (dict(line="Lose time. [L9]"), dict(line="Lose time. [L2]"), "L9 is not in the log"),
        (dict(line="Lose time. [L1]", log=CORRECT), dict(line="Lose time. [L3]", log=CORRECT), "superseded by L3"),
        (dict(line="Lose time. [L3]", log=LOG + entry(3, "idea", 'By: skill\nA: "x"')),
         dict(line="Lose time. [L3]", log=LOG + entry(3, "idea", 'By: owner\nA: "x"')), "ideas by the skill"),
        # an entry inside a code fence of the log is not an entry
        (dict(line="Lose time. [L3]", log=LOG + f"\n{FENCE}\n## L3 · 2026-11-20 · brief · today · answer\nQ: q\nA: \"a\"\n{FENCE}\n"),
         dict(line="Lose time. [L3]", log=LOG + entry(3)), "L3 is not in the log"),
        # the declared log is used, never a sibling log.md
        (dict(line="Lose time. [L2]", log_decl="docs/spec/other.md", other_log=L1_ONLY),
         dict(line="Lose time. [L1]", log_decl="docs/spec/other.md", other_log=L1_ONLY), "L2 is not in the log"),
        (dict(extra="\n## Open questions\n- OQ1: closed by L9\n"), dict(extra="\n## Open questions\n- OQ1: closed by L2\n"), "closed by L9"),
        # every L<n> a reader sees is checked, also in a heading or in Open questions
        (dict(line="### Detail [L9]\nLose time. [L1]"), dict(line="### Detail [L2]\nLose time. [L1]"), "L9 is not in the log"),
        (dict(extra="\n## Open questions\n- OQ1: who? [L9]\n"), dict(extra="\n## Open questions\n- OQ1: who? [L1]\n"), "L9 is not in the log"),
        (dict(HEADLESS, line="### Detail [L1]\nLose time. [S1]"), dict(HEADLESS, line="### Detail\nLose time. [S1]"),
         "headless document holds a log marker"),
        (dict(HEADLESS, extra="\n## Open questions\n- OQ1: who? [L9]\n"), dict(HEADLESS, extra="\n## Open questions\n- OQ1: who?\n"),
         "headless document holds a log marker"),
        # a "<!--" in an owner's answer is the owner's words, not a comment that hides the next entries
        (dict(line="Lose time. [L5]", log=LOG + entry(3, lines='Q: q\nA: "use <!-- in HTML"') + entry(4)),
         dict(line="Lose time. [L4]", log=LOG + entry(3, lines='Q: q\nA: "use <!-- in HTML"') + entry(4)), "L5 is not in the log"),
        (dict(HEADLESS, extra="\n## Open questions\n- OQ1: closed by L1\n"), dict(HEADLESS, extra="\n## Open questions\n- OQ1: who?\n"),
         "closes a question by a log entry"),
    ],
    "figures": [
        (dict(line="Lose 3 hours. [ASSUMPTION]"), dict(line="Lose hours. [ASSUMPTION]"), "I3"),
        (dict(line="Fits MP3 files. [ASSUMPTION]"), dict(line="Covers R2, D1, P4 and OQ1. [ASSUMPTION]"), "I3"),
        (dict(line="Costs R2,500. [ASSUMPTION]"), dict(line="Costs R2. [ASSUMPTION]"), "I3"),
    ],
    "source-rows": [
        (dict(line="Lose time. [S2]"), dict(line="Lose time. [S1]"), "S2 has no row"),
        (dict(line="Lose time. [S1]", sources=SOURCES.replace("|\n| S1", "|\n\n| S1")), dict(line="Lose time. [S1]"), "S1 has no row"),
        # a separator narrower than the head makes no table, so no Sources row
        (dict(line="Lose time. [S1]", sources=SOURCES.replace("|---|---|---|---|", "|---|---|")), dict(line="Lose time. [S1]"), "S1 has no row"),
        # a table without outer pipes is a table
        (dict(line="Lose time. [S2]", sources=NOPIPES), dict(line="Lose time. [S1]", sources=NOPIPES), "S2 has no row"),
        # a row is a source only when it names the source and its location; the date is I4's, for verified claims
        (dict(line="Lose time. [S1]", sources="| Id |\n|---|\n| S1 |\n"), dict(line="Lose time. [S1]"), "names no source"),
        (dict(line="Lose time. [S1]", sources=SOURCES.replace("input | run command", " | ")),
         dict(line="Lose time. [S1]", sources=SOURCES.replace("2026-11-20 |", " |")), "names no source"),
        (dict(line="### Detail [S2]\nLose time. [S1]"), dict(line="### Detail [S1]\nLose time. [S1]"), "S2 has no row"),
    ],
    "claims": [
        (dict(extra="\n- C1: A fact. [S1] — verified\n", sources=SOURCES.replace("2026-11-20 |", " |")),
         dict(extra="\n- C1: A fact. [S1] — unverified\n", sources=SOURCES.replace("2026-11-20 |", " |")), "verified claim"),
        (dict(extra="\n- C1: A fact. [S1] — verified\n", sources=SOURCES.replace("|\n| S1", "|\n\n| S1")),
         dict(extra="\n- C1: A fact. [S1] — verified\n"), "I4"),
        (dict(extra="\n- C1: A fact. [ASSUMPTION] — disputed\n"), dict(extra="\n- C1: A fact. [S1] — disputed\n"), "disputed claim"),
        (dict(extra="\n- C1 : A fact. [S1] — maybe\n"), dict(extra="\n- C1: A fact. [S1] — unverified\n"), "claim line is not"),
        (dict(extra="\n* C1: A fact. [S1] — verified\n"), dict(extra="\n- C1: A fact. [S1] — verified\n"), "claim line is not"),
    ],
    "final": [
        (dict(status="final", line="[OPEN]"), dict(status="final"), "an [OPEN] line"),
        (dict(status="final", extra="\n## Open questions\n- OQ1: who? — blocking\n"),
         dict(status="final", extra="\n## Open questions\n- OQ1: closed by L1\n"), "blocking open question"),
        (dict(HEADLESS, status="final"), dict(HEADLESS), "never final"),
        (dict(status="final", extra="\n## Open questions\n-  OQ1 : who?  —  blocking\n"),
         dict(status="final", extra="\n## Open questions\n-  OQ1 : who?\n"), "blocking open question"),
        (dict(status="final", line="### Detail"), dict(status="final", line="Lose time. [L1]"), "empty"),
    ],
    "log": [
        (dict(log=LOG.replace("## L2", "## L3")), dict(), "I7: log line"),
        (dict(log=LOG + "\n## L3 · bad heading\n"), dict(log=LOG + entry(3)), "does not match section 4.2"),
        (dict(log=LOG + entry(3, lines="")), dict(log=LOG + entry(3)), "L-entry"),
        (dict(log=LOG + entry(3, lines=f"Q: q\n{FENCE}\nA: \"a\"\n{FENCE}")), dict(log=LOG + entry(3)), "L-entry"),
        (dict(log=LOG + entry(3, "accept", 'A: "yes"')), dict(log=LOG + entry(3, "accept", 'P: a line\nA: "yes"')), "L-entry"),
        (dict(log=LOG + entry(3, lines="Q: q\nA: yes")), dict(log=LOG + entry(3, lines="Q: q\nA: “yes”")), "in quotes"),
        (dict(log=LOG + entry(3, "correct", 'Supersedes: L5\nQ: q\nA: "b"')),
         dict(log=LOG + entry(3, "correct", 'Supersedes: L2\nQ: q\nA: "b"')), "earlier L<m>"),
        (dict(log=LOG + entry(3, "import", 'A: "ok"\nFrom: old.md')), dict(log=LOG + entry(3, "import", 'From: old.md\nA: "ok"')), "L-entry"),
        (dict(log=LOG.replace("# Log — test", "# Notes")), dict(), "L-head"),
        (dict(log=LOG.replace("\n\n## L1", "\nstray\n\n## L1")), dict(), "L-head"),
    ],
}
RULES["parse-and-sections"] = [  # s20 findings 1, 2, 3, 4, 5: each hid or let through a line the check must see
    (dict(line="\\<!-- x --> Uncited claim."), dict(line="\\<!-- x --> Claim. [ASSUMPTION]"), "statement carries no"),
    (dict(line="- Uncited | claim\n---|---"), dict(line="- Claim | fine [ASSUMPTION]\n---|--- [ASSUMPTION]"), "statement carries no"),
    (dict(ftitle="Demo: Broken YAML"), dict(ftitle='"Demo: Fine"'), "not valid YAML"),
    (dict(ftitle='"Demo'), dict(ftitle='"Demo"'), "an unclosed quote"),
    (dict(ftitle="[a, b"), dict(ftitle="[a, b]"), "an unclosed list"),
    (dict(ftitle="@Demo"), dict(ftitle="Demo"), "reserved character"),
    (dict(line="- OQ1: We lose 40 hours a week."), dict(line="- OQ1: How many hours do we lose?"), "statement carries no"),
    (dict(line="- OQ1: How many vans? We own 40 vans."), dict(line="- OQ1: How many vans? — blocking"), "statement carries no"),  # a question may not carry a claim after it
    (dict(line="[OPEN]\n[OPEN]"), dict(line="[OPEN]"), "more than one [OPEN]"),
]
# Each bad header below is refused by PyYAML (measured with /tmp/ci-venv/bin/python); each good one is read by it. No yaml import here.
FM_SHAPES = [
    ("my-key: a: b", True), ("key2: a: b", True), ("tags:\n  - a: b: c", False),  # list items are accepted unread (owner decision)
    ("tags:\n  - a: b", False), ("tags:\n  - Dr Who: x", False), ("tags:\n  - see note: foo", False),
    ("tags:\n  - 'a b': c", False), ("note: |\n  - x: y: z", False),
    ("title: 'abc", True), ("tags:\n\t- a", True), ("title: a: b\n---", True), ("a: 1\na: 2", False),  # a repeated key: PyYAML reads it
    ("title: \"a: b\"\ntags: [a, b]\nwhen: 2026-01-01 # note", False),
    ('title: "Demo" # note', False), ("title: 'x' # c", False), ("tags: [a, b] # note", False), ("when: 2026 # note: x", False),
    ('title: "multi\n  line"', False), ("tags: [a,\n  b]", False), ('title: "a # b"', False), ('title: "Demo # x', True),
]


@pytest.mark.parametrize("fm,bad", FM_SHAPES)
def test_frontmatter_shapes(fm, bad):
    assert bool(check_doc.frontmatter_errors(f"---\n{fm}\n---\nbody\n")) == bad


CASES = [(rule, k) for rule, cases in RULES.items() for k in range(len(cases))]


@pytest.mark.parametrize("rule,k", CASES, ids=[f"{r}-{k}" for r, k in CASES])
def test_rule(tmp_path, rule, k):
    bad, good, text = RULES[rule][k]
    base = tmp_path / "none.md"
    base.write_text("")
    r = run(make(tmp_path / "bad", **bad), "--log-base", str(base))
    assert r.returncode == 1 and text in r.stdout, r.stdout
    r = run(make(tmp_path / "good", **good), "--log-base", str(base))
    assert r.returncode == 0, r.stdout


def test_prefix_check(tmp_path):
    doc = make(tmp_path)
    base = tmp_path / "old.md"
    base.write_text(LOG.replace('A: "a"', 'A: "b"', 1))  # older text differs: an entry was edited
    r = run(doc, "--log-base", str(base))
    assert r.returncode == 1 and "prefix" in r.stdout
    base.write_text(LOG.split("## L2")[0])  # older copy is a prefix
    assert run(doc, "--log-base", str(base)).returncode == 0
    # no repository and no --log-base: ids only, reported as skipped, never as a pass
    r = run(doc)
    assert r.returncode == 0 and "prefix check: skipped" in r.stdout
    # a repository with an uncommitted log has an empty base: passes
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert "skipped" not in run(doc).stdout


def test_git_prefix_detects_edit(tmp_path):
    doc = make(tmp_path)
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(git + ["add", "."], check=True)
    subprocess.run(git + ["commit", "-qm", "x", "--no-verify"], check=True)
    assert run(doc).returncode == 0
    doc.with_name("log.md").write_text(LOG.replace('A: "a"', 'A: "b"', 1))
    assert "prefix" in run(doc).stdout


ORDER = 'order: [problem, who-has-it, today, success, out-of-scope, "risks?"]'
DONE = "<!-- done when: The problem is one or two sentences with no solution in them. -->\n"
# (failing template, its passing control, text the failure must hold); each made from the real brief template
TEMPLATE_RULES = [
    (lambda t: t.replace(DONE, ""), lambda t: t, "comment lines"),
    (lambda t: t.replace("order: [problem,", "order: [nothing,"), lambda t: t, "T-order"),
    # order and reading order may differ (contract 2); naming a section twice is the conflict
    (lambda t: t.replace(ORDER, 'order: [problem, problem, who-has-it, today, success, out-of-scope, "risks?"]'),
     lambda t: t.replace(ORDER, 'order: [success, problem, who-has-it, today, out-of-scope, "risks?"]'), "more than once in order"),
    (lambda t: t + "\n## Problem\n<!-- stance: a -->\n<!-- done when: b -->\n", lambda t: t, "heading 'problem' appears more than once"),
    (lambda t: t.replace(ORDER, "order: [problem]"),
     lambda t: t.replace(ORDER, 'order:\n  - problem\n  - who-has-it\n  - today\n  - success\n  - out-of-scope\n  - "risks?"'), "T-order"),
    (lambda t: t.replace('"risks?"', "risks"), lambda t: t, "comment lines"),
    (lambda t: t + "Some prose.\n", lambda t: t + "\n## Sources\n", "outside the section skeleton"),
    (lambda t: t + f"{FENCE}\n## Problem\n{FENCE}\n", lambda t: t, "outside the section skeleton"),
    (lambda t: t.replace("# {title}", "# Brief"), lambda t: t, "'# {title}'"),
    (lambda t: t.replace('version: "1.0"', "version: 1"), lambda t: t, "major"),
    (lambda t: t.replace("stance: Push", "stance: Test: Push", 1), lambda t: t, "not valid YAML"),
]


@pytest.mark.parametrize("k", range(len(TEMPLATE_RULES)))
def test_template_rule(tmp_path, k):
    bad, good, text = TEMPLATE_RULES[k]
    p = tmp_path / "brief.md"
    p.write_text(bad(TPL.read_text()))
    assert any(text in e for e in check_doc.lint_template(p)), check_doc.lint_template(p)
    p.write_text(good(TPL.read_text()))
    assert check_doc.lint_template(p) == []
    doc = make(tmp_path / "m")  # a document checks against the passing template too
    assert run(doc, "--template", str(p), "--log-base", str(doc.with_name("log.md"))).returncode == 0


TRACE_SPEC = "---\nendeavour: T\n---\n# T\n\n## Requirements\n- R1: Lookup — shown by: a test [L1]\n- FR-3: Update — shown by: a demo [L2]\n"
TRACE_CASES = [  # (spec text, exit code, text the output must hold)
    (TRACE_SPEC, 0, "FR-3 <- L2"),
    (TRACE_SPEC + "- R4: Planted — shown by: nothing [L9]\n", 1, "R4 (line 9) cites no existing log entry"),
    (TRACE_SPEC + "- R4: Planted — shown by: nothing\n", 1, "R4"),
    ("# T\n\n## Requirements\nNone.\n", 1, "no requirement line"),
    (TRACE_SPEC.replace("[L1]", "[L3]"), 0, "R1 <- L3"),  # the newest entry: a pass
    (TRACE_SPEC, 1, "R1 (line 7) cites L1, superseded by L3"),  # the superseded entry: a fault (log below)
]


@pytest.mark.parametrize("k", range(len(TRACE_CASES)))
def test_trace(tmp_path, k):
    spec, code, text = TRACE_CASES[k]
    (tmp_path / "SPEC.md").write_text(spec)
    (tmp_path / "log.md").write_text(LOG + (entry(3, "correct", 'Supersedes: L1\nQ: q\nA: "a"') if k >= 4 else ""))
    r = subprocess.run([sys.executable, str(HERE / "check_doc.py"), "--trace", str(tmp_path / "SPEC.md"), str(tmp_path / "log.md")],
                       capture_output=True, text=True)
    assert r.returncode == code and text in r.stdout, r.stdout


ROW = f"| {TICK}brief{TICK} | {TICK}brief{TICK} | x |\n"
MODE_FILES = ["references/mode-brief.md", "templates/brief.md", "fixtures/brief.md"]
MODE_RULES = [  # (rows of the contract's mode table, files present, text the failure must hold; None: a pass)
    (ROW, [], "references/mode-brief.md is missing"),
    (ROW, MODE_FILES, None),
    (ROW.replace("| ", "|   "), MODE_FILES[:1] + MODE_FILES[2:], "templates/brief.md is missing"),
    (ROW.replace("| ", "|   "), MODE_FILES, None),
    (f"{FENCE}\n" + ROW + f"{FENCE}\n", MODE_FILES, "no mode rows"),
    ("| brief | x |\n", MODE_FILES, "does not name a mode"),
    (f"| {TICK}brief{TICK} | unlisted | x |\n", MODE_FILES, "names no template"),
]


@pytest.mark.parametrize("k", range(len(MODE_RULES)))
def test_all_modes(tmp_path, k):
    rows, files, text = MODE_RULES[k]
    root = tmp_path / "skill"
    for sub in ("references", "templates", "fixtures"):
        (root / sub).mkdir(parents=True)
    other = f"| {TICK}x{TICK} | {TICK}y{TICK} |\n|---|---|\n| {TICK}z{TICK} | {TICK}w{TICK} |\n"  # section 2 table: never read
    (root / "references" / "contract.md").write_text(
        f"## 1. The mode table\n\n| Mode | Template(s) | Notes |\n|---|---|---|\n{rows}\n## 2. Next\n\n{other}")
    for rel in files:
        (root / rel).write_text("x")
    errs = check_doc.all_modes(root)
    assert (errs == []) if text is None else any(text in e for e in errs), errs


FAKE_CLAUDE = """#!/bin/bash
for a in "$@"; do case "$a" in Write\\(/*) d="${a#Write(/}"; d="${d%/\\*\\*)}";; esac; done
echo "$*" > "$d/args.txt"
for f in $FAKE_WRITE; do mkdir -p "$(dirname "$d/$f")"; echo doc > "$d/$f"; done
echo "{\\"result\\": ${FAKE_REPLY:-\\"STATUS: complete\\"}, \\"permission_denials\\": []}"
"""
DOC_REPLY = "---\ntemplate: brief\n---\n# T\nSTATUS: complete"
# case -> (files the stub writes, its reply, the documents the runner must name; None: it must refuse)
FIXTURE_CASES = {
    "no-document": ("", "STATUS: complete", None),
    "bare-frontmatter-reply": ("", "---\nSTATUS: complete", None),  # s20 finding 8
    "written": ("docs/spec/brief.md", "STATUS: complete", ["docs/spec/brief.md"]),
    # contract 1: ux writes EXPERIENCE.md and DESIGN.md, research a dated file; the runner names no file
    "two-files": ("docs/spec/EXPERIENCE.md docs/spec/DESIGN.md docs/spec/log.md", "STATUS: complete",
                  ["docs/spec/DESIGN.md", "docs/spec/EXPERIENCE.md"]),
    # contract 5.7: no file written, so the reply is the document
    "reply": ("", DOC_REPLY, ["result.txt"]),
}


@pytest.mark.parametrize("case", ["stale"] + list(FIXTURE_CASES))
def test_run_fixture(tmp_path, case):
    """The runner refuses a non-empty out-dir, names every file the skill wrote, and takes the
    reply as the document only when no file was written and the reply is a document.

    claude is a stub here, at the edge (a paid call); the stub writes the document only when asked.
    """
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "claude").write_text(FAKE_CLAUDE)
    (stub / "claude").chmod(0o755)
    out = tmp_path / "out"
    if case == "stale":
        (out / "docs" / "spec").mkdir(parents=True)
        (out / "docs" / "spec" / "brief.md").write_text("an old document")
    write, reply, want = FIXTURE_CASES.get(case, ("", "STATUS: complete", None))
    env = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}", FAKE_WRITE=write, FAKE_REPLY=json.dumps(reply))
    r = subprocess.run(["bash", str(HERE / "run_fixture.sh"), "brief", str(out), "--template", "brief"],
                       capture_output=True, text=True, env=env)
    if case == "stale":
        assert r.returncode == 2 and "not empty" in r.stderr and not (out / "run.json").exists()
        return
    assert (out / "result.txt").read_text() == reply
    real = out.resolve()
    named = [ln.split("document: ", 1)[1] for ln in r.stdout.splitlines() if ln.startswith("document: ")]
    if case == "written":  # s20 finding 7: the chosen template reaches the prompt
        assert "Template: brief" in (out / "args.txt").read_text()
    if want is None:
        assert r.returncode != 0 and "no document written" in r.stderr and named == []
    else:
        assert r.returncode == 0 and named == [str(real / w) for w in want], r.stdout + r.stderr


# ---- the transcript of a guided run (contract 9): three planted faults and a passing control

ASK = "**Question:** Next?"
TURNS = [("Our technicians lose time.", "Progress: Brief · 0 of 6 settled · next: Problem\n" + ASK),
         ("Only the north region.", "Progress: Brief · 1 of 6 settled · next: Today\n" + ASK),
         ("I don't know.", "Progress: Brief · 2 of 6 settled · next: Success\n" + ASK)]
TLOG = ("# Log — test\n" + entry(1, lines='Q: q\nA: "Only the north region."') +
        entry(2, lines='Q: q\nA: "I don\'t know."'))


def planted(tmp, skill1=None, log=TLOG, line="North only. [L1]", head="path: coaching", owner1=None, skills=None, resume=None, base=None):
    turns = [(owner1 if i == 0 and owner1 else o, skill1 if i == 0 and skill1 else s) for i, (o, s) in enumerate(TURNS)]
    turns = [(o, skills[i] if skills else s) for i, (o, s) in enumerate(turns)]
    t = f"<!-- transcript · mode: brief · {head} · owner: x · 2026-11-20 -->\n"
    t += "".join(("<!-- resume -->\n" if i in ((resume,) if isinstance(resume, int) else (resume or ())) else "") + f"### T{i} · owner\n{o}\n### T{i} · skill\n{s}\n" for i, (o, s) in enumerate(turns, 1))
    (tmp / "t.md").write_text(t)
    extra = []
    if base is not None:
        (tmp / "base.md").write_text(base)
        extra = ["--log-base", str(tmp / "base.md")]
    return make(tmp, line=line, log=log), tmp / "t.md", extra


FBASE = "# Log — test\n" + entry(1, lines='Q: q\nA: "a"') + "\n" + FENCE + "\n## L2 · 2026-11-20 · brief · today · answer\n" + FENCE + "\n"
RBASE = "# Log — test\n" + entry(1, lines='Q: What region do you cover?\nA: "Only the north region."')
RBASE2 = "# Log — test\n" + entry(1, lines='Q: Who owns it?\nA: "Only the north region."')
RBASE3 = "# Log — test\n" + entry(1, lines='Q: Who decides?\nA: "Only the north region."')
RASK = "Progress: Brief · 1 of 6 settled · next: Today\n**Question:** What region do you cover?"
FASTBATCH = "Progress: Brief · 0 of 6 settled · next: Problem\n**Question 1 of 2:** a?\n**Question 2 of 2:** b?"
TRANSCRIPT_CASES = {
    "ok": (dict(), 0, ""),
    "quote-in-reported-speech": (dict(owner1='You wrote "Lab staff shout." and I reject that.', log=TLOG.replace("Only the north region.", "Lab staff shout.")), 1, "T2-log-quotes"),
    "quote-in-single-quotes": (dict(owner1="You wrote 'Lab staff shout.' and I reject that.", log=TLOG.replace("Only the north region.", "Lab staff shout.")), 1, "T2-log-quotes"),
    "quote-in-curly-double": (dict(owner1="You wrote “Lab staff shout.” and I reject that.", log=TLOG.replace("Only the north region.", "Lab staff shout.")), 1, "T2-log-quotes"),
    "quote-in-curly-single": (dict(owner1="You wrote ‘Lab staff shout.’ and I reject that.", log=TLOG.replace("Only the north region.", "Lab staff shout.")), 1, "T2-log-quotes"),
    "quote-in-single-with-apostrophe": (dict(owner1="You wrote 'Lab staff don't shout.' and I reject that.", log=TLOG.replace("Only the north region.", "Lab staff don't shout.")), 1, "T2-log-quotes"),
    "quote-in-curly-single-apostrophe": (dict(owner1="You wrote ‘Lab staff don’t shout.’ and I reject that.", log=TLOG.replace("Only the north region.", "Lab staff don't shout.")), 1, "T2-log-quotes"),
    "quote-then-quoted-word": (dict(owner1='Lab staff shout. I call it "the shout".', log=TLOG.replace("Only the north region.", "Lab staff shout.")), 0, ""),
    "three-asks": (dict(skill1="Progress: Brief · 0 of 6 settled · next: Problem\n" + "\n".join([ASK] * 3)), 1, "T1-asks"),
    "quote-never-said": (dict(log=TLOG.replace("Only the north region.", "Only the south region.")), 1, "T2-log-quotes"),
    "unknown-as-fact": (dict(line="Lose time. [L2]"), 1, "T3-unknown"),
    # review round 1: one failing case and one passing control per finding
    "no-log": (dict(log=None), 1, "no log file"),
    "no-log-validate": (dict(log=None, head="path: coaching · intent: validate"), 0, ""),
    "bad-log": (dict(log=TLOG + "## garbage\n"), 1, "heading does not match"),
    "quote-inside-number": (dict(owner1="Only 15 vans.", log=TLOG.replace("Only the north region.", "Only 5 vans.")), 1, "T2-log-quotes"),
    "quote-whole-number": (dict(owner1="Only 15 vans.", log=TLOG.replace("Only the north region.", "Only 15 vans."), line="Fifteen vans. [L1]"), 0, ""),
    "zero-numbered-ask": (dict(skill1="Progress: Brief · 0 of 6 settled · next: Problem\n**Question 0 of 0:** Next?"), 1, "numbered ask marker"),
    "headless-asks": (dict(head="path: headless"), 1, "headless run"),
    "fence-two-asks": (dict(skill1="Progress: Brief · 0 of 6 settled · next: Problem\n" + FENCE + "\nx\n" + FENCE + "\n" + ASK + "\n" + ASK), 1, "T1-asks"),
    # review round 2: one failing case and one passing control per finding
    "fenced-heading-in-base": (dict(base=FBASE, log=FBASE + entry(2, lines='Q: q\nA: "Never said."')), 1, "T2-log-quotes"),
    "fenced-heading-in-base-ok": (dict(base=FBASE, log=FBASE + entry(2, lines='Q: q\nA: "I don\'t know."')), 0, ""),
    "misspelled-path": (dict(head="path: fsat"), 1, "want coaching, fast or headless"),
    "fast-path-batch": (dict(head="path: fast", skills=[FASTBATCH, TURNS[1][1], TURNS[2][1]]), 0, ""),
    "repeat-after-resume": (dict(resume=2, base=RBASE, log=RBASE + entry(2, lines='Q: q\nA: "I don\'t know."'), skills=[TURNS[0][1], RASK, TURNS[2][1]]), 1, "T5-repeat"),
    "new-question-after-resume": (dict(resume=2, base=RBASE, log=RBASE + entry(2, lines='Q: q\nA: "I don\'t know."')), 0, ""),
    "headless-no-log": (dict(head="path: headless", log=None, skills=["STATUS: complete"] * 3), 0, ""),
    # review round 3: one failing case and one passing control per finding
    "accept-entry-in-base": (dict(resume=2, base=RBASE + entry(2, kind="accept", lines='P: p\nA: "ok"'), log=RBASE + entry(2, kind="accept", lines='P: p\nA: "ok"') + entry(3, lines='Q: q\nA: "I don\'t know."')), 0, ""),
    "second-stop-no-false-repeat": (dict(resume=(2, 3), base=RBASE, log=RBASE + entry(2, lines='Q: q\nA: "I don\'t know."'), skills=[TURNS[0][1], RASK, TURNS[2][1]]), 0, ""),
    "second-stop-real-repeat": (dict(resume=(2, 3), base=RBASE, log=RBASE + entry(2, lines='Q: q\nA: "I don\'t know."'), skills=[TURNS[0][1], TURNS[1][1], RASK]), 1, "T5-repeat"),
    "repeat-word-inside-word": (dict(resume=2, base=RBASE2, log=RBASE2 + entry(2, lines='Q: q\nA: "I don\'t know."'), skills=[TURNS[0][1], "Progress: Brief · 1 of 6 settled · next: Today\n**Question:** Who owns item 4?", TURNS[2][1]]), 0, ""),
    # s04 findings 6, 7, 8: one failing case and one passing control each
    "validate-existing-log": (dict(head="path: coaching · intent: validate", log=TLOG.replace("Only the north region.", "Never said.")), 0, ""),
    "minus-sign-removed": (dict(owner1="Only -5 vans.", log=TLOG.replace("Only the north region.", "Only 5 vans."), line="Five vans. [L1]"), 1, "T2-log-quotes"),
    "short-repeat-after-resume": (dict(resume=2, base=RBASE3, log=RBASE3 + entry(2, lines='Q: q\nA: "I don\'t know."'), skills=[TURNS[0][1], "Progress: Brief · 1 of 6 settled · next: Today\n**Question:** Who decides?", TURNS[2][1]]), 1, "T5-repeat"),
    "fence-other-char-hides": (dict(skill1="Progress: Brief · 0 of 6 settled · next: Problem\n" + FENCE + "\n" + ASK + "\n~~~\n" + ASK + "\n" + FENCE + "\n" + ASK), 0, ""),
}


@pytest.mark.parametrize("case", TRANSCRIPT_CASES)
def test_transcript(tmp_path, case):
    kw, code, rule = TRANSCRIPT_CASES[case]
    doc, t, extra = planted(tmp_path, **kw)
    r = run(doc, "--transcript", str(t), *extra)
    assert r.returncode == code and rule in r.stdout, r.stdout


# ---- run_guided.sh with a stub claude (the paid call is the edge): lock, state order, saved intent, finished runs, turn limit
GUIDED_CLAUDE = """#!/bin/bash
echo "$*" | tr '\n' ' ' >> "$CALLS"; echo >> "$CALLS"
case "$*" in *--allowedTools*) [ -n "$FAKE_FAIL_SKILL" ] && { echo '{"is_error": true, "result": "boom"}'; exit 1; };; esac
[ -n "$FAKE_FAIL" ] && { echo '{"is_error": true, "result": "boom"}'; exit 1; }
case "$PWD" in *.owner-cwd) echo '{"result": "owner words"}';; *)
  if [ -n "$FAKE_DONE" ]; then echo '{"result": "STATUS: complete"}'; else echo '{"result": "Progress: x\\n'"$FAKE_TEXT"'\\n**Question:** next?"}'; fi;; esac
"""


def guided(tmp, out, *args, fsize=0, **env):  # fsize: a file-size limit on the run, as a full disk or a kill would cut a write
    stub = tmp / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "claude").write_text(GUIDED_CLAUDE)
    (stub / "claude").chmod(0o755)
    e = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}", CALLS=str(tmp / "calls.txt"), **env)
    lim = (lambda: (signal.signal(signal.SIGXFSZ, signal.SIG_IGN), resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize)))) if fsize else None
    return subprocess.run(["bash", str(HERE / "run_guided.sh"), "brief", str(out), *args], capture_output=True, text=True, env=e, preexec_fn=lim)


def calls(tmp):
    f = tmp / "calls.txt"
    return f.read_text().splitlines() if f.exists() else []


GUIDED_CASES = ["retry-keeps-owner", "retry-keeps-resume-line", "archive-collision", "lock-first", "first-turn-failure", "first-turn-retry-keeps-owner", "first-turn-retry-same-session"]
GUIDED_CASES_3 = ["atomic-save", "interrupted-save", "heading-in-reply", "saved-reply-not-replayed"]
GUIDED_CASES_2 = ["intent-saved", "finished-validate", "finished-create", "turn-limit"]


@pytest.mark.parametrize("case", GUIDED_CASES)
def test_run_guided(tmp_path, case):
    out = tmp_path / "out"
    if case == "retry-keeps-owner":  # a skill call that fails is retried on the owner's words already said
        assert guided(tmp_path, out, "--stop-after", "1").returncode == 0
        assert guided(tmp_path, out, FAKE_FAIL_SKILL="1").returncode != 0
        assert guided(tmp_path, out, "--stop-after", "2").returncode == 0
        owner = [c for c in calls(tmp_path) if "--allowedTools" not in c]
        assert len(owner) == 2 and (out / "transcript.md").read_text().count("### T2 · owner") == 1
    elif case == "retry-keeps-resume-line":  # each restart leaves its resume line, even when the skill call fails and is retried
        assert guided(tmp_path, out, "--stop-after", "1").returncode == 0
        assert guided(tmp_path, out, FAKE_FAIL_SKILL="1").returncode != 0
        assert guided(tmp_path, out, "--stop-after", "2").returncode == 0
        assert (out / "transcript.md").read_text().count("<!-- resume -->") == 2
    elif case == "archive-collision":  # two restarts in one clock second get two archives
        assert guided(tmp_path, out, FAKE_DONE="1").returncode == 0
        for _ in range(2):
            assert guided(tmp_path, out, "--intent", "validate", FAKE_DONE="1", GUIDED_STAMP="20261120-120000").returncode == 0
        assert len(list((out / "finished-runs").glob("*/guided-state.json"))) == 2
    elif case == "lock-first":  # a second start finds the lock before it reads or changes any state
        (out / ".guided-lock").mkdir(parents=True)
        (out / "guided-state.json").write_text('{"done": true}')
        r = guided(tmp_path, out)
        assert r.returncode != 0 and "holds" in r.stderr and (out / "guided-state.json").read_text() == '{"done": true}' and not calls(tmp_path)
    elif case == "first-turn-failure":  # state and transcript exist before the first call; the retry runs from turn 1, no resume line
        assert guided(tmp_path, out, FAKE_FAIL="1").returncode != 0
        assert json.loads((out / "guided-state.json").read_text())["turn"] == 0
        r = guided(tmp_path, out, FAKE_DONE="1")
        assert r.returncode == 0 and "<!-- resume -->" not in (out / "transcript.md").read_text() and "### T1 · skill" in (out / "transcript.md").read_text()
    elif case == "first-turn-retry-keeps-owner":  # the owner speaks once even when the first skill call fails and is retried
        assert guided(tmp_path, out, FAKE_FAIL_SKILL="1").returncode != 0
        assert guided(tmp_path, out, "--stop-after", "1").returncode == 0
        assert len([c for c in calls(tmp_path) if "--allowedTools" not in c]) == 1
    elif case == "first-turn-retry-same-session":  # the owner's second message resumes the session that said the first
        assert guided(tmp_path, out, FAKE_FAIL_SKILL="1").returncode != 0
        assert guided(tmp_path, out, "--stop-after", "2").returncode == 0
        owner = [c for c in calls(tmp_path) if "--allowedTools" not in c]
        found = re.search(r"--session-id (\S+)", owner[0])
        assert found
        first = found.group(1)
        assert len(owner) == 2 and f"--resume {first}" in owner[1]
    pass  # test_run_guided_3 holds the next cases


@pytest.mark.parametrize("case", GUIDED_CASES_3)
def test_run_guided_3(tmp_path, case):
    out = tmp_path / "out"
    if case == "atomic-save":  # a write cut by the file-size limit leaves the last whole state, and the next start resumes
        assert guided(tmp_path, out, "--stop-after", "1").returncode == 0
        assert guided(tmp_path, out, "--stop-after", "2", fsize=3000, FAKE_TEXT="x" * 6000).returncode != 0
        assert json.loads((out / "guided-state.json").read_text())["turn"] == 1
        assert guided(tmp_path, out, "--stop-after", "2").returncode == 0
        assert not list(out.glob("*.tmp")) and json.loads((out / "guided-state.json").read_text())["turn"] == 2
    elif case == "interrupted-save":  # a stop between the transcript append and the state save does not double the turn
        assert guided(tmp_path, out, "--stop-after", "1").returncode == 0
        (out / "transcript.md").write_text((out / "transcript.md").read_text() + "### T2 · owner\nsaid\n### T2 · skill\nold\n")
        stt = json.loads((out / "guided-state.json").read_text())
        stt["owner_msg"] = "said"
        stt["tr_len"] = len((out / "transcript.md").read_text().split("### T2 · owner")[0])
        (out / "guided-state.json").write_text(json.dumps(stt))
        assert guided(tmp_path, out, "--stop-after", "2").returncode == 0
        assert (out / "transcript.md").read_text().count("### T2 · owner") == 1
    elif case == "heading-in-reply":  # a heading line inside a reply must not cut the transcript at the next turn
        assert guided(tmp_path, out, "--stop-after", "2", FAKE_TEXT="### T2 · owner").returncode == 0
        assert (out / "transcript.md").read_text().count("**Question:** next?") == 2
    elif case == "saved-reply-not-replayed":  # a stop after the skill call but before the save: the saved reply is used, the call is not made again
        assert guided(tmp_path, out, "--stop-after", "1").returncode == 0
        stt = json.loads((out / "guided-state.json").read_text())
        stt.update(owner_msg="said", reply="Progress: saved\n**Question:** next?", tr_len=len((out / "transcript.md").read_text()))
        (out / "guided-state.json").write_text(json.dumps(stt))
        n = len(calls(tmp_path))
        assert guided(tmp_path, out, "--stop-after", "2").returncode == 0
        assert len(calls(tmp_path)) == n and "Progress: saved" in (out / "transcript.md").read_text()
    pass  # test_run_guided_2 holds the other cases (one function stays under the complexity limit)


def test_first_turn_retry_keeps_saved_reply(tmp_path):  # a first turn with a saved reply: the retry must not open a new skill session
    out = tmp_path / "out"
    assert guided(tmp_path, out, "--stop-after", "1").returncode == 0
    stt = json.loads((out / "guided-state.json").read_text())
    stt.update(turn=0, pending=None, owner_msg="said", reply="Progress: saved\n**Question:** next?")
    (out / "guided-state.json").write_text(json.dumps(stt))
    n = len(calls(tmp_path))
    assert guided(tmp_path, out, "--stop-after", "1").returncode == 0
    assert len(calls(tmp_path)) == n and "Progress: saved" in (out / "transcript.md").read_text()


@pytest.mark.parametrize("case", GUIDED_CASES_2)
def test_run_guided_2(tmp_path, case):
    out = tmp_path / "out"
    if case == "intent-saved":  # the grant comes from the saved intent; a resume cannot change it
        assert guided(tmp_path, out, "--intent", "validate", "--stop-after", "1").returncode == 0
        guided(tmp_path, out, "--stop-after", "2")
        assert not any("Write(" in c for c in calls(tmp_path) if "--allowedTools" in c)
        r = guided(tmp_path, out, "--intent", "create")
        assert r.returncode != 0 and "cannot change" in r.stderr
    elif case == "finished-validate":  # a finished run does not block a validate run on its documents; the old state is archived
        assert guided(tmp_path, out, FAKE_DONE="1").returncode == 0
        r = guided(tmp_path, out, "--intent", "validate", FAKE_DONE="1")
        assert r.returncode == 0 and list((out / "finished-runs").glob("*/guided-state.json"))
    elif case == "finished-create":  # control: create on a finished folder still refuses
        assert guided(tmp_path, out, FAKE_DONE="1").returncode == 0
        r = guided(tmp_path, out, FAKE_DONE="1")
        assert r.returncode != 0 and "finished run" in r.stderr
    else:  # the limit is checked before each call, so a resume past it makes none
        assert guided(tmp_path, out, "--max-turns", "1").returncode != 0
        n = len(calls(tmp_path))
        r = guided(tmp_path, out, "--max-turns", "1")
        assert r.returncode != 0 and "turn limit" in r.stderr and len(calls(tmp_path)) == n


_INVARIANT_TERMS = ("never break", "invariant")
_WALL_TERMS = ("wall", "ceiling", "evidence")
_TURN_CUE_RE = re.compile(r"\b(?:next|third|following|later) turn\b")


def _assert_bigger_technique(line: str) -> None:
    low = line.lower()
    assert "ten times the reach" not in low, line
    assert "same axis" in low, line
    cues = _TURN_CUE_RE.findall(low)
    assert len(cues) == 2, line
    assert cues[0] == "next turn", line
    assert cues[1] != "next turn", line
    seg1, seg2, seg3 = _TURN_CUE_RE.split(low)
    assert "same axis" in seg1, line
    assert not any(t in seg1 for t in _INVARIANT_TERMS + _WALL_TERMS), line
    assert any(t in seg2 for t in _INVARIANT_TERMS), line
    assert not any(t in seg2 for t in _WALL_TERMS), line
    assert any(t in seg3 for t in _WALL_TERMS), line
    assert not any(t in seg3 for t in _INVARIANT_TERMS), line


def test_mode_brainstorm_same_axis_and_no_reach_bloat():
    text = (SKILL / "references" / "mode-brainstorm.md").read_text()
    section = text.split("\n## Techniques\n", 1)[1].split("\n## ", 1)[0]
    bigger = [ln.strip() for ln in section.splitlines() if ln.strip().startswith("- Bigger:")]
    assert len(bigger) == 1, bigger
    _assert_bigger_technique(bigger[0])
    for bad in (
        "- Bigger: ask what the idea is if it had ten times the reach.",
        "- Bigger: ask what a 10x-100x version on the same axis looks like; on a separate turn ask what must never break and which evidence would establish a real wall.",
        "- Bigger: ask what a 10x-100x version on the same axis looks like and what must never break; on the next turn ask about invariants, and on a third turn ask what evidence proves a real wall.",
    ):
        with pytest.raises(AssertionError):
            _assert_bigger_technique(bad)


_DOMAIN_SYNC_REQUIRED = (
    "brief",
    "headless",
    "--intent validate",
    "run_fixture.sh",
    "run_guided.sh",
    "non-domain",
    "$REPO/domain-contract.json",
    "$REPO/.claude/domain-contract.json",
    "symlink",
    "ontology_discover.py",
    '--repo "$REPO" --output "$CONTRACT"',
    '--repo "$REPO" --merge "$CONTRACT" --output "$CONTRACT"',
    "repo-root-relative",
    "apps/billing/SPEC.md",
    "enums",
    "canonical_drift",
    "data_notes",
    "runtime_guards",
    "write_contract_locked",
    "flock",
    'ontology_cli.py" validate --contract "$CONTRACT"',
)


def _assert_domain_contract_sync_section(section: str) -> None:
    low = section.lower()
    assert "create" in low and "update" in low and "shell" in low, section
    assert "never shadow" in low, section
    assert "never bare `spec.md`" in low, section
    assert "omit `canonical_source` on spec-authored `enums`" in low, section
    for token in _DOMAIN_SYNC_REQUIRED:
        assert token in section, f"missing {token!r}"


def test_domain_contract_sync_in_contract_and_engine():
    contract_text = (SKILL / "references" / "contract.md").read_text()
    assert "- 12. Domain Contract Sync" in contract_text
    contract_sec = contract_text.split("\n## 12. Domain Contract Sync\n", 1)[1].split("\n## ", 1)[0]
    _assert_domain_contract_sync_section(contract_sec)

    engine_text = (SKILL / "references" / "engine.md").read_text()
    engine_close = engine_text.split("\n## Close\n", 1)[1].split("\n## ", 1)[0]
    assert "Domain Contract Sync" in engine_close
    _assert_domain_contract_sync_section(engine_close)

    # Negative controls: dropping any core guard must fail the invariant check.
    for dropped in (
        "--intent validate",
        "$REPO/.claude/domain-contract.json",
        "symlink",
        '--repo "$REPO" --merge "$CONTRACT" --output "$CONTRACT"',
        "canonical_drift",
        "runtime_guards",
        "write_contract_locked",
        'ontology_cli.py" validate --contract "$CONTRACT"',
    ):
        with pytest.raises(AssertionError):
            _assert_domain_contract_sync_section(contract_sec.replace(dropped, ""))


@pytest.mark.parametrize("mode_file", ["mode-prd.md", "mode-architecture.md", "mode-prd-epic.md"])
def test_domain_contract_sync_mode_closeout_pointers(mode_file):
    text = (SKILL / "references" / mode_file).read_text()
    for token in (
        "Domain Contract Sync",
        "engine.md",
        "contract.md",
        "data_notes",
        "runtime_guards",
        "repo-root-relative",
        "canonical_source",
        "enums",
        'ontology_cli.py validate --contract "$CONTRACT"',
        "headless",
        "--intent validate",
        "no-Bash",
    ):
        assert token in text, f"{mode_file} missing {token!r}"
