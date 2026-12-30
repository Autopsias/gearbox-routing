"""Which LLM client packages a repo DECLARES (plan first-mate-fleet-dashboard, col-03).

Split out of collect_api_spend.py: that file sits on the 500-line production limit,
and reading a repo's manifests has nothing to do with talking to Phoenix.

Manifests only, never source and never a .env: a declared dependency is a fact about
the repo, while a key in an environment file is a secret this fleet never reads. The
scan goes three directories down (example-project's real manifest is apps/api/pyproject.toml)
and prunes node_modules and the worktree directories, whose manifests are copies of
the repo's own and would double-count.

Two rules hold this file together:

* ONE table. CLIENTS maps a client id to its PyPI names and its npm names in the same
  row. Two hand-kept lists, one per ecosystem, are what let `@google/generative-ai`
  read as "no client at all" while the Python spelling was recognised. A new package
  name goes in the row of the client it belongs to, and both ecosystems get it.
* An input the scan cannot read is reported, never counted as zero. `clients_of`
  returns (clients, unreadable) and every caller shows the second one: a manifest
  that fails to parse declares no clients, and on its own that is indistinguishable
  from a repo that genuinely has none.

Requirements files may pull in other files with `-r`/`--requirement`, and those are
followed the way pip follows them (pip/_internal/req/req_file.py): resolved against
the INCLUDING file's directory, a file already read is not read twice, and the chain
is bounded. A `-c` constraints file is not followed — it pins versions, it does not
declare a dependency. An include naming a dotfile is refused, so no `-r .env` can
ever talk this scan into opening one.
"""

import json
import os
import re
import tomllib
from pathlib import Path

MAX_DEPTH = 3
MAX_INCLUDES = 10  # how deep a -r chain may go before the rest is reported unread
PRUNE = {"node_modules", ".git", ".venv", "venv", "__pycache__", "dist", "build",
         ".plan-worktrees", ".claude-worktrees", ".worktrees"}
# client id -> (PyPI distribution names, npm package names). Every name here was
# checked against the registry; npm `groq` is deliberately absent, it
# is Sanity's GROQ query language and not the Groq client.
CLIENTS = {
    "anthropic": (("anthropic",),
                  ("@anthropic-ai/sdk", "@anthropic-ai/claude-agent-sdk",
                   "@anthropic-ai/bedrock-sdk", "@anthropic-ai/vertex-sdk")),
    "cohere": (("cohere",), ("cohere-ai",)),
    "google-genai": (("google-genai",), ("@google/genai",)),
    "google-generativeai": (("google-generativeai",), ("@google/generative-ai",)),
    "groq": (("groq",), ("groq-sdk",)),
    "litellm": (("litellm",), ("litellm",)),
    "mistralai": (("mistralai",), ("@mistralai/mistralai",)),
    "openai": (("openai", "openai-agents"), ("openai", "@openai/agents")),
}
DEP_SECTIONS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
COMMENT_RE = re.compile(r"(^|\s)#.*$")
INCLUDE_RE = re.compile(r"^(?:--requirement|-r)\s*=?\s*(\S.*?)$")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def normalise(name):
    """PEP 503: the one spelling a package name is compared under."""
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


PY_NAMES = {normalise(name): client for client, (py, _) in CLIENTS.items() for name in py}
JS_NAMES = {normalise(name): client for client, (_, js) in CLIENTS.items() for name in js}


def manifests(root, max_depth=MAX_DEPTH):
    """pyproject.toml / requirements*.txt / package.json down to `max_depth`."""
    root = Path(root)
    if not root.is_dir():
        return
    base = len(root.parts)
    for here, dirs, files in os.walk(root):
        depth = len(Path(here).parts) - base
        if depth >= max_depth:
            dirs[:] = []
        else:
            dirs[:] = [d for d in dirs if d not in PRUNE]
        for name in files:
            if (name in ("pyproject.toml", "package.json")
                    or (name.startswith("requirements") and name.endswith(".txt"))):
                yield Path(here) / name


def requirement_names(requirements):
    """The bare package names in PEP 508 requirement strings, normalised per PEP 503."""
    names = set()
    for requirement in requirements:
        match = NAME_RE.match(requirement.strip().lstrip("\"'"))
        if match:
            names.add(normalise(match.group(0)))
    return names


def toml_requirements(data):
    """Every declared dependency in a pyproject.toml, PEP 621 / poetry / uv / groups."""
    project = data.get("project") or {}
    tool = data.get("tool") or {}
    poetry = tool.get("poetry") or {}
    out = list(project.get("dependencies") or [])
    for group in (project.get("optional-dependencies") or {}).values():
        out += list(group or [])
    for group in (data.get("dependency-groups") or {}).values():
        out += list(group or [])
    out += list(poetry.get("dependencies") or {})
    out += list(poetry.get("dev-dependencies") or {})  # legacy pre-1.2 table, still read by poetry-core
    for group in (poetry.get("group") or {}).values():
        out += list((group or {}).get("dependencies") or {})
    out += list((tool.get("uv") or {}).get("dev-dependencies") or [])
    return [item for item in out if isinstance(item, str)]


def parse_requirements_text(text):
    """-> (client ids, the files this text includes with -r). One dependency per line.

    The line start is the anchor, and the name is matched whole against PY_NAMES: that
    is what keeps a model id ("mistralai/mistral-large"), a settings key
    ("openai_api_key") and a prose mention out of the list.
    """
    found, includes = set(), []
    for raw in text.splitlines():
        line = COMMENT_RE.sub("", raw).strip()
        if not line:
            continue
        include = INCLUDE_RE.match(line)
        if include:
            includes.append(include.group(1).strip().strip("\"'"))
            continue
        if line.startswith("-"):  # -e, -c, --index-url: an option, never a package
            continue
        match = NAME_RE.match(line.lstrip("\"'"))
        client = PY_NAMES.get(normalise(match.group(0))) if match else None
        if client:
            found.add(client)
    return found, includes


def clients_in_requirements(path, text, depth=0, seen=None):
    """-> (client ids, unreadable) for a requirements file AND everything it includes."""
    seen = {os.path.realpath(path)} if seen is None else seen
    found, includes = parse_requirements_text(text)
    unread = []
    for ref in includes:
        target = Path(os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), ref)))
        key = os.path.realpath(target)
        if key in seen:
            continue  # already read on this chain: a cycle costs nothing and misses nothing
        seen.add(key)
        if depth + 1 >= MAX_INCLUDES:
            unread.append(f"{target} (-r chain deeper than {MAX_INCLUDES})")
        elif target.name.startswith("."):
            unread.append(f"{target} (refused: this scan never opens a dotfile)")
        else:
            try:
                nested = target.read_text(errors="replace")
            except OSError as error:
                unread.append(f"{target} (included by {path.name}: {type(error).__name__})")
                continue
            got, bad = clients_in_requirements(target, nested, depth + 1, seen)
            found |= got
            unread += bad
    return found, unread


def clients_in_pyproject(path, text):
    """Parsed, so that a model id or a settings key can never read as a dependency."""
    try:
        names = requirement_names(toml_requirements(tomllib.loads(text)))
    except (tomllib.TOMLDecodeError, AttributeError, TypeError):
        found, _ = parse_requirements_text(text)  # best effort, but not a verified answer
        return found, [f"{path} (TOML did not parse; the line scan may have missed dependencies)"]
    return {PY_NAMES[name] for name in names if name in PY_NAMES}, []


def clients_in_package_json(path, text):
    """Node clients, matched on the dependency NAME so a version string cannot count."""
    try:
        data = json.loads(text)
    except ValueError:
        return set(), [f"{path} (not valid JSON)"]
    if not isinstance(data, dict):  # guard the parsed TYPE, not just the parse
        return set(), [f"{path} (top level is {type(data).__name__}, not an object)"]
    found = set()
    for section in DEP_SECTIONS:
        names = data.get(section)
        for name in names if isinstance(names, dict) else ():
            client = JS_NAMES.get(normalise(name))
            if client:
                found.add(client)
    return found, []


def clients_of(root):
    """-> (client ids, the inputs the scan could not read). Never opens a .env.

    The second list is the honest 'unknown'. A manifest that cannot be read or parsed
    declares no clients, and on its own that reads exactly like a repo that declares
    none — so it is reported instead, and the caller says so rather than counting zero.
    """
    root = Path(root)
    if not root.is_dir():
        return [], [f"{root} (not a directory: nothing was scanned)"]
    found, unread = set(), []
    for path in manifests(root):
        try:
            text = path.read_text(errors="replace")
        except OSError as error:
            unread.append(f"{path} ({type(error).__name__})")
            continue
        if path.name == "package.json":
            got, bad = clients_in_package_json(path, text)
        elif path.name == "pyproject.toml":
            got, bad = clients_in_pyproject(path, text)
        else:
            got, bad = clients_in_requirements(path, text)
        found |= got
        unread += bad
    return sorted(found), unread
