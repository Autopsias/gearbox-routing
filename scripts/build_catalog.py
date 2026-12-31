#!/usr/bin/env python3
"""Generate docs/CATALOG.md: every skill, command, subagent and hook in harness/ and claude/.

    python3 scripts/build_catalog.py            write docs/CATALOG.md
    python3 scripts/build_catalog.py --check    exit 1 if docs/CATALOG.md is stale

harness/ is re-exported from a private source, so a hand-written list of its
parts goes stale at the next export. This page is built from the files
themselves; scripts/test_docs.py fails CI when it is out of date.
Standard library only (CI installs nothing but pytest).
"""
import glob
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "harness"
OUT = ROOT / "docs" / "CATALOG.md"
CARDS = sorted((ROOT / "docs" / "modules").glob("*.md"))
MAX = 170


def frontmatter(path):
    """Return {key: value} for the simple keys of a YAML frontmatter block."""
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out, key, block = {}, None, []
    for line in lines[1:]:
        if line.strip() == "---":
            break
        m = re.match(r"([A-Za-z_-]+):\s*(.*)$", line)
        if m and not line.startswith((" ", "\t")):
            if key and block:
                out[key] = " ".join(block)
            key, val = m.group(1), m.group(2).strip()
            block = []
            if val in ("|", ">", "|-", ">-", "|+", ">+"):
                continue  # block scalar: collect the indented lines below
            out[key], key = val.strip("'\""), None
        elif key:
            block.append(line.strip())
    if key and block:
        out[key] = " ".join(block)
    return out


def summary(text, limit=MAX):
    """First sentence of a description, cut to `limit` characters, safe in a table."""
    text = re.sub(r"\s+", " ", text or "").strip()
    m = re.match(r"(.+?[.!?])(\s|$)", text)
    text = m.group(1) if m else text
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",;:—-– ") + " …"
    return text


def first_doc_line(path):
    """First paragraph of a hook's module docstring or leading comment block."""
    text = path.read_text(encoding="utf-8")
    m = re.search(r'(?:"""|\'\'\')\s*(.+?)(?:\n\s*\n|"""|\'\'\')', text, re.S)
    if m:
        para = m.group(1)
    else:
        lines = [ln.lstrip("# ").strip() for ln in text.splitlines()[1:12] if ln.startswith("#")]
        para = " ".join(lines[:3])
    # drop a "name — Event(matcher):" lead-in; the table already shows both
    para = re.sub(r"^[\w.-]+\s+—\s+\w+(\([^)]*\))?( hook)?:\s*", "", " ".join(para.split()))
    para = re.sub(r"^\w+ hook:\s*", "", para)
    return para[:1].upper() + para[1:]


def _card_globs(card):
    """harness/ paths a card names, braces and globs expanded (as scripts/test_docs.py does)."""
    found = set()
    text = card.read_text(encoding="utf-8")
    # paths relative to harness/ are invisible here, and the stem fallback then picks an unrelated card
    if re.search(r"^\s*cd\s+harness\b", text, re.M):
        sys.exit(f"{card.name}: write explicit harness/ paths instead of `cd harness`")
    for token in re.findall(r"harness/[A-Za-z0-9_.\-/{},*]*", text):
        token = token.rstrip(".,")
        stack = [token]
        while stack:
            tok = stack.pop()
            m = re.search(r"\{([^{}]*)\}", tok)
            if m:
                stack += [tok[:m.start()] + alt + tok[m.end():] for alt in m.group(1).split(",")]
            else:
                found |= {str(Path(g).relative_to(ROOT)) for g in glob.glob(str(ROOT / tok.rstrip("/")))}
    return found


def card_for(rel, stem):
    """The module card that names this harness path (or, failing that, its stem)."""
    for card in CARDS:
        if rel in _card_globs(card):
            return card
    for card in sorted(CARDS, key=lambda c: c.stem != stem):  # a card with the part's own name wins
        if re.search(rf"(?<![\w-]){re.escape(stem)}(?![\w-])", card.read_text(encoding="utf-8")):
            return card
    return None


def link(card):
    if not card:
        return "—"
    title = card.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").split(" (")[0]
    return f"[{title}](modules/{card.name})"


def rows_for(units, prefix=""):
    """[(name, first sentence of the description, who starts it, card link)]"""
    rows = []
    for path, name in units:
        meta = frontmatter(path if path.is_file() else path / "SKILL.md")
        starts = ("Claude" if meta.get("user-invocable") == "false" else
                  "You" if meta.get("disable-model-invocation", "").startswith("true") else "You or your agent")
        rows.append((prefix + name, summary(meta.get("description", "")), starts,
                     link(card_for(str(path.relative_to(ROOT)), name))))
    return rows


def hook_rows():
    settings = json.loads((HARNESS / "settings.json").read_text(encoding="utf-8"))
    seen = {}
    for event, groups in settings.get("hooks", {}).items():
        for group in groups:
            for hook in group.get("hooks", []):
                m = re.search(r"hooks/([\w.-]+)", hook.get("command", ""))
                if m and (HARNESS / "hooks" / m.group(1)).exists():  # another app's hook is not ours to list
                    seen.setdefault(m.group(1), []).append(event)
    return [(name, summary(first_doc_line(HARNESS / "hooks" / name)),
             "Claude Code, at " + ", ".join(f"`{e}`" for e in dict.fromkeys(events)),
             link(card_for(f"harness/hooks/{name}", Path(name).stem)))
            for name, events in sorted(seen.items())]


def table(rows, head=("Part", "What it does", "Who starts it", "Module")):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(re.sub(r"(?<!\\)\|", r"\\|", v) for v in (f"`{r[0]}`", *r[1:])) + " |" for r in rows]
    return "\n".join(out)


MODULES = ROOT / "docs" / "MODULES.md"
LINES = ROOT / "docs" / "catalog-lines.json"  # lines for people; descriptions stay as Claude reads them
FAMILIES = {  # many parts of one kind: one row in the tables, so a reader can scan them
    "/bmad-": ("/bmad-…", "{n} commands of the BMAD method, from product brief to tested code. [List](#bmad-commands)"),
    "tier-": ("tier-…", "{n} agents, one for each model and effort. A plan picks one for each session."),
}


def areas():
    """[(area heading, [card file names])] in docs/MODULES.md order."""
    out = []
    for line in MODULES.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            out.append((line[3:].strip(), []))
        elif out:
            out[-1][1].extend(re.findall(r"\]\(modules/([\w.-]+\.md)\)", line))
    return [a for a in out if a[1]]


def anchor(heading):
    """GitHub's heading anchor."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


def people_lines(names):
    """{catalogue name: short line} from docs/catalog-lines.json, keys starting with _ skipped."""
    own = {k: v for k, v in json.loads(LINES.read_text(encoding="utf-8")).items() if not k.startswith("_")}
    stale = sorted(set(own) - set(names))
    if stale:  # a renamed or removed part must not keep a line nobody shows
        sys.exit(f"docs/catalog-lines.json names no part: {', '.join(stale)}")
    return own


def fold(rows):
    """Replace the rows of each family with one row, at the place of the first."""
    out, done = [], set()
    for r in rows:
        prefix = next((f for f in FAMILIES if r[0].startswith(f)), None)
        if prefix is None:
            out.append(r)
        elif prefix not in done:
            done.add(prefix)
            name, text = FAMILIES[prefix]
            out.append((name, text.format(n=sum(x[0].startswith(prefix) for x in rows)), *r[2:]))
    return out


def by_area(rows):
    """One table for each area of the module index, in the order of its cards."""
    out, jump, placed = [], [], set()
    for heading, cards in areas():
        mine = [r for card in cards for r in rows if f"(modules/{card})" in r[3] and r[0] not in placed]
        placed |= {r[0] for r in mine}
        if mine:
            jump.append(f"[{heading}](#{anchor(heading)})")
            out.append(f"## {heading}\n\n{table(fold(mine))}")
    rest = [r for r in rows if r[0] not in placed]
    if rest:  # a part whose card is not in the module index still gets a line
        out.append(f"## Not in the module index\n\n{table(rest)}")
    return " · ".join(jump), "\n\n".join(out)


def render():
    # claude/skills holds a few that harness/ does not have; the same name in both is one part
    folders = {p.name: p for base in (ROOT / "claude", HARNESS) for p in (base / "skills").iterdir()
               if (p / "SKILL.md").exists()}
    skills = rows_for(sorted((p, n) for n, p in folders.items()), "/")
    commands = rows_for(sorted((p, p.stem) for p in (HARNESS / "commands").glob("*.md")), "/")
    agents = [(n, d, "A skill, a command or your agent", m)
              for n, d, _, m in rows_for(sorted((p, p.stem) for p in (HARNESS / "agents").glob("*.md")))]
    hooks = hook_rows()
    own = people_lines([r[0] for r in skills + commands + agents + hooks])
    s, c, a, h = ([(r[0], own.get(r[0], r[1]), *r[2:]) for r in rows] for rows in (skills, commands, agents, hooks))
    jump, grouped = by_area(s + c + h)
    bmad = "\n".join(f"- `{r[0]}`: {r[1]}" for r in c if r[0].startswith("/bmad-"))
    return f"""<!-- Generated by scripts/build_catalog.py from harness/ and claude/. Do not edit by hand. -->
# Catalogue

Every skill, command, subagent and hook, one line each:
{len(s)} skills, {len(c)} commands, {len(a)} subagents and {len(h)} hooks.
To look for a word, use your browser's find (Ctrl+F or Cmd+F).

The last column opens the module card. It says how to install the part, how to check it and
how to remove it.

{jump} · [Subagents](#subagents)

**Who starts it**

- **You**: type the name, for example `/repo-health`.
- **You or your agent**: type the name, or say what you want. Your agent starts it when your
  request fits. In Codex, type `$` in place of `/`.
- **Claude Code, at …**: a hook. It runs at that moment, after you install its module.

{grouped}

## Subagents

You do not start these. A skill, a command or your agent gives them work.

{table([(n, d, m) for n, d, _, m in fold(a)], ("Subagent", "What it does", "Module"))}

## BMAD commands

<details>
<summary>All commands that start with <code>/bmad-</code></summary>

{bmad}

</details>
"""


def main():
    text = render()
    if "--check" in sys.argv:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print("docs/CATALOG.md is stale: run python3 scripts/build_catalog.py", file=sys.stderr)
            return 1
        return 0
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
