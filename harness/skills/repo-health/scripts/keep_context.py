"""The CODE block of the reviewer: existing code at the head of a pull request that the change names.

Built from the head commit of our own clone, never from a checkout. Only plain text files: no link, no binary file,
no submodule. In this order: each changed file, the files that the hunks name, the definitions of the names that the
hunks use, the definitions of the names inside those and inside the changed files. What is cut or left out is named in
the block. A git call that fails raises, so there is no approval.
"""
import ast
import json
import posixpath
import re
import subprocess
import sys
from pathlib import Path

import keep_call

sys.path.append(str(Path(__file__).resolve().parents[3] / "skills" / "plan-execute" / "scripts"))
from auto_policy_paths import _matches_secret_pattern  # noqa: E402  (the shared list of secret file names)

LIMIT = 150_000             # bytes of the whole block
NAMED_MAX = 30_000          # bytes of one named file, so that one big file does not push out the definitions
READ_MAX = 1_000_000        # a bigger file is not read
LEAST = 4_000               # with less room for the block there is no review
NOTES_MAX = 4_000           # of LIMIT, kept for the list of what is not shown
SAME_NAME = 5               # more files than this under one name: none is shown
HITS = 3                    # more definitions than this of one name: none is shown
BEFORE, AFTER = 2, 60       # lines of a definition; in Python it stops at its own end
DEFINITION = (r"^[[:space:]]*((export|default|async|pub)[[:space:]]+)*(def|class|function|func|fn)[[:space:]]+[A-Za-z_]"
              r"|^((export[[:space:]]+)?(const|let|var)[[:space:]]+)?[A-Za-z_][A-Za-z0-9_]*[[:space:]]*(:[^=]*)?=([^=]|$)"
              r"|^[A-Za-z_][A-Za-z0-9_]*[[:space:]]*\(\)[[:space:]]*\{")
NAME = re.compile(r"\s*(?:(?:export|default|async|pub)\s+)*(?:def|class|function|func|fn)\s+(\w+)"
                  r"|(?:(?:export\s+)?(?:const|let|var)\s+)?(\w+)", re.ASCII)       # the name in a DEFINITION line
IN_TESTS = re.compile(r"(^|/)(tests?|__tests__)/|(^|/)(test_|conftest\.)[^/]*$|[._-](test|spec)\.[^/.]+$")
SCOPE = ("CODE holds the changed files, files the change names, and definitions that a text search finds for its "
         f"names. A definition is cut at {AFTER} lines; the line numbers show it. A name that is not here was not found or "
         "is in the list below. Each line of a file starts with \"| \": a line with no such mark is ours. A "
         "path in an unusual spelling can be missing, or can show another file with the same ending: compare the full "
         "path in each header with the path that you need, and refuse when the file you need is not here.\n")
SPACED = re.compile(r"[^/]*[^\w.\-/][^/]*(/[\w.\-]+)*$")      # the end of a path from its last part with a special character
PROTECTED = re.compile(r"(^|/)\.(env|gitleaks)|\.env(\.|/|$)", re.IGNORECASE)       # not in the shared list: prod.env
NOT_CODE = (".md", ".rst", ".adoc", ".txt", ".log")  # no definition is taken from these, or from _plans/


def _git(work, *args, ok=(0,)):
    try:
        done = subprocess.run(["git", "-C", str(work), *args], cwd="/", env=keep_call.env(), stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise ValueError(f"git {args[0]} ran longer than 300 s") from None
    if done.returncode not in ok:
        raise ValueError(f"git {args[0]} failed: {done.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    return done.stdout


def _tree(work, head):
    """{path: (mode, object, size)} of the head commit. A submodule has no size."""
    rows = _git(work, "ls-tree", "-r", "-l", "-z", "--full-tree", head).decode("utf-8", "surrogateescape").split("\0")
    tree = {}
    for row in rows[:-1]:
        meta, path = row.split("\t", 1)
        mode, _, sha, size = meta.split()
        tree[path] = (mode, sha, int(size) if size.isdigit() else 0)
    return tree


def _hunks(diff):
    """(all lines of the hunks, the changed ones), without the sign."""
    lines, changed, inside = [], [], False
    for line in diff.split("\n"):
        if line.startswith("@@"):
            inside = True
        elif line.startswith("diff --git "):
            inside = False
        elif inside and line[:1] in ("+", "-", " "):
            lines.append(line[1:])
            if line[0] != " ":
                changed.append(line[1:])
    return lines, changed


def _spaced(tree, text, left_out):
    """{path: None} of the named files whose path has a space or another special character: such a path is no token."""
    ends = {}
    for path in tree:
        end = SPACED.search(path)
        if end and end[0] in text:
            ends.setdefault(end[0], []).append(path)
    for end, found in ends.items():
        if len(found) > SAME_NAME:
            left_out.append(f"{json.dumps(end)}: {len(found)} files end with this path, none is shown")
    return {path: None for found in ends.values() if len(found) <= SAME_NAME for path in found}


def _named(tree, lines, changed_files, left_out):
    """The files that the hunks name by path or by file name; a full path first."""
    by_name = {}
    for path in tree:
        by_name.setdefault(path.rsplit("/", 1)[-1], []).append(path)
    full, short = {}, {}
    for token in dict.fromkeys(re.findall(r"[\w.\-/]+", "\n".join(lines))):
        if token in tree:
            full[token] = None
            others = sum(p.endswith("/" + token) for p in by_name[token.rsplit("/", 1)[-1]])
            if others:
                left_out.append(f"{json.dumps(token)}: {others} more files end with this path")
            continue
        # relative to a folder that we do not know, so each file that it can mean is shown
        token = re.sub(r"^(\.\./)+", "", posixpath.normpath(token.rstrip("./") or "."))
        if token in by_name and token.isalnum() and token.islower():     # "run" or "install" is mostly a plain word
            left_out.append(f"{json.dumps(token)}: a file has this name, not shown")
            continue
        found = [p for p in by_name.get(token.rsplit("/", 1)[-1], []) if p == token or p.endswith("/" + token)]
        if len(found) > SAME_NAME:
            left_out.append(f"{json.dumps(token)}: {len(found)} files have this name, none is shown")
        else:
            short.update(dict.fromkeys(found))
    short.update(_spaced(tree, "\n".join(lines), left_out))
    return [p for p in {**full, **short} if p not in changed_files]


def _names(lines, changed):
    """The names of the hunks that look like code: those of changed lines first."""
    text = "\n".join(changed + lines)
    found = {}
    for m in re.finditer(r"(?<![\w])([A-Za-z_]\w{2,})", text):
        name, before, after = m[1], text[m.start() - 1:m.start()], text[m.end():m.end() + 1]
        if "_" in name.strip("_") or name[1:] != name[1:].lower() or before in (".", "`") or after in ("(", "`"):
            found[name] = None
    return list(found)


def _read(work, tree, path, left_out):
    """The text of a plain file of the head, or None with the reason in `left_out`."""
    if path not in tree:
        left_out.append(f"{json.dumps(path)}: not in the head commit (the change removes it)")
        return None
    if _protected(path):
        left_out.append(f"{json.dumps(path)}: a protected file, not shown")
        return None
    mode, sha, size = tree[path]
    if mode not in ("100644", "100755"):
        left_out.append(f"{json.dumps(path)}: a link or a submodule, not shown")
    elif size > READ_MAX:
        left_out.append(f"{json.dumps(path)}: {size} bytes, too big to show")
    else:
        data = _git(work, "cat-file", "blob", sha)
        try:
            if b"\0" not in data:
                return data.decode("utf-8")
        except UnicodeDecodeError:
            pass
        left_out.append(f"{json.dumps(path)}: a binary file, not shown")
    return None


def _index(work, head):
    """{name: [(path, line number)]} of every definition in the head tree, from one git grep."""
    out = _git(work, "grep", "-n", "-z", "-I", "-E", "--no-color", "--full-name", "-e", DEFINITION, head, ok=(0, 1))
    index = {}
    for row in out.decode("utf-8", "surrogateescape").split("\n"):
        if not row:
            continue
        where, _, rest = row.partition("\0")
        number, sep, line = rest.partition("\0")
        path = where.removeprefix(head + ":")
        if not sep or path == where:
            raise ValueError("git grep gave a file name with a line break, so a definition can be in the wrong file")
        found = NAME.match(line)
        if found and not (path.startswith("_plans/") or path.lower().endswith(NOT_CODE)):
            index.setdefault(found[1] or found[2], []).append((path, int(number)))
    return index


def _definitions(index, names, left_out):
    """[(name, path, line number)]. Definitions in tests count only for a name with no other definition."""
    found = []
    for name in names:
        rows = index.get(name, [])
        rows = [r for r in rows if not IN_TESTS.search(r[0])] or rows
        if len(rows) > HITS:
            left_out.append(f"{name}: {len(rows)} definitions, none is shown")
        else:
            found += [(name, path, number) for path, number in rows]
    return found


def _ends(path, body):
    """{first line: last line} of the definitions of a Python file; empty for another file."""
    text = "\n".join(body)
    if not path.endswith(".py") or re.search(r"\r(?!\n)", text):     # a lone CR is a line end for ast, not for `body`
        return {}
    try:
        nodes = ast.walk(ast.parse(text))
    except (SyntaxError, ValueError, RecursionError):
        return {}
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Assign, ast.AnnAssign)
    return {n.lineno: n.end_lineno for n in nodes if isinstance(n, kinds)}


def _protected(path):
    return bool(PROTECTED.search(path)) or _matches_secret_pattern(path)


def _marked(line):
    """A file line as the block shows it: with our mark, and with no character that starts a new line in it."""
    return "| " + re.sub(r"[\r\v\f\x1c-\x1e\x85\u2028\u2029]", lambda m: ascii(m[0])[1:-1], line)


def _fit(lines, room):
    """How many of the lines fit in `room` bytes."""
    used = 0
    for n, line in enumerate(lines):
        used += len(line.encode("utf-8")) + 1
        if used > room:
            return n
    return len(lines)


def _notes(left_out, room):
    """The head of the block: each cut and each file left out."""
    notes = ""
    for n, note in enumerate(left_out):
        line = f"- {note}\n"
        if len((notes + line).encode("utf-8")) > room - 100:
            notes += f"- and {len(left_out) - n} more cuts or files left out\n"
            break
        notes += line
    return "NOT SHOWN OR CUT:\n" + notes if notes else "No file was cut.\n"


class _Block:
    """The parts of the CODE block, and the room that is left for more."""

    def __init__(self, work, tree, room, left_out):
        self.work, self.tree, self.room, self.left_out = work, tree, room, left_out
        self.parts, self.shown, self.texts, self.ends = [], {}, {}, {}

    def text_of(self, path):
        if path not in self.texts:
            text = _read(self.work, self.tree, path, self.left_out)
            self.texts[path] = None if text is None else text.removesuffix("\n").split("\n")
            self.ends[path] = _ends(path, self.texts[path] or [])
        return self.texts[path]

    def add(self, path, start, stop, why, most):
        """Show lines start..stop of the file (from 0), cut to the room that is left. Gives the lines shown."""
        body = self.texts[path]
        head_of = f"--- {json.dumps(path)} {why}, lines {start + 1}-"
        text = [_marked(line) for line in body[start:stop]]
        fit = _fit(text, min(self.room, most) - len(head_of.encode("utf-8")) - 40)
        if not fit:
            self.left_out.append(f"{json.dumps(path)} {why}: no room, not shown")
            return []
        if fit < len(text):
            self.left_out.append(f"{json.dumps(path)} {why}: cut after line {start + fit} of {len(body)}")
        part = f"{head_of}{start + fit} of {len(body)}\n" + "\n".join(text[:fit]) + "\n"
        self.room -= len(part.encode("utf-8")) + 1
        self.parts.append(part)
        self.shown.setdefault(path, []).append((start, start + fit))
        return body[start:start + fit]

    def add_definition(self, name, path, number, most):
        """Show one definition, unless it is in view already. Gives its lines in both cases."""
        body = self.text_of(path)
        if body is None:
            return []
        end = self.ends[path].get(number, 0)
        stop = min(end or len(body), number + AFTER, len(body))
        if any(a < number and stop <= b for a, b in self.shown.get(path, ())):
            return body[number - 1:stop]
        if end > stop or (not end and stop < len(body)):
            self.left_out.append(f"{json.dumps(path)} (definition of {name}): cut after line {stop}, "
                                 f"it ends at line {end or 'unknown'}")
        return self.add(path, max(0, number - 1 - BEFORE), stop, f"(definition of {name})", most)


def build(work, head, changed_files, diff, limit=LIMIT):
    """The text of the CODE block, at most `limit` bytes."""
    tree, left_out = _tree(work, head), []
    lines, changed = _hunks(diff)
    if limit < LEAST:
        raise ValueError(f"only {limit} bytes are left for CODE")
    for path in changed_files:        # its diff would go out too, so a person looks at it
        if _protected(path):
            raise ValueError(f"the change touches a protected file: {json.dumps(path)}")
    notes_room = min(NOTES_MAX, limit // 4)
    block = _Block(work, tree, limit - notes_room - len(SCOPE), left_out)

    inside_changed = []
    for path in sorted(changed_files):
        body = block.text_of(path)
        seen = [] if body is None else block.add(path, 0, len(body), "(changed file)", limit)
        if not path.lower().endswith(NOT_CODE):
            inside_changed += seen
    for path in _named(tree, lines, changed_files, left_out):
        body = block.text_of(path)
        if body is not None:
            block.add(path, 0, len(body), "(named in the change)", NAMED_MAX)

    index, names, inner = _index(work, head), _names(lines, changed), []
    for found in _definitions(index, names, left_out):
        inner += block.add_definition(*found, limit)
    searched = set(names)       # then, once, the names inside the code that is shown for them
    more = [n for n in _names(inner + inside_changed, []) if n not in searched]
    for found in _definitions(index, more, left_out):
        block.add_definition(*found, limit)

    return SCOPE + _notes(left_out, notes_room) + "".join("\n" + p for p in block.parts)
