"""Conditions 3 and 4 of keep_merge.py: which files a merge without a person may change, and how old each new
version is. Both start from "no": a kind of file or of version that is not known here is refused.

`files` is {path: (text before, text after)}; None stands for no file.
"""
import ast
import io
import itertools
import json
import re
import tokenize
import tomllib
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from urllib.parse import quote

import keep_repos
from common import loads
from keep_proof import DOCS, Refused

MIN_AGE = timedelta(days=3)
SOURCE = (".py", ".pyi", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".css", ".scss", ".html", ".swift", ".go",
          ".rs", ".sh", ".bash")
LISTS = {"accepted", "accept", "risks", "waiver", "waivers", "exception", "exceptions", "allowlist", "whitelist",
         "denylist", "baseline", "ignore", "ignores", "suppressions", "permission", "permissions"}
# a file with one of these words in its path can be a gate, a migration or a part of a deploy
GUARDED = LISTS | {
    "gate", "gates", "check", "checks", "checker", "checkers", "lint", "linter", "linters", "guard", "guards",
    "ratchet", "policy", "policies", "verify", "verifier", "validate", "validator", "ci", "hook", "hooks", "githooks",
    "precommit", "migration", "migrations", "migrate", "alembic", "deploy", "deploys", "deployment", "release",
    "releases", "publish", "install", "installer", "infra", "terraform", "cdk", "launchd", "setup", "noxfile",
    "merge"}
TEST_WORDS = {"test", "tests", "spec", "specs", "conftest", "testing", "fixture", "fixtures", "snapshots", "testdata",
              "e2e", "uat"}
TURNS_OFF = {"skip", "skipif", "skipIf", "skipUnless", "skipTest", "SkipTest", "Skipped", "importorskip", "xfail",
             "XFailed", "expectedFailure", "mark", "pytestmark", "fixture", "usefixtures", "hookimpl", "hookspec",
             "exit", "_exit"}
REQUIREMENTS = re.compile(r"requirements[\w.-]*\.(txt|in|lock)")
PACKAGE_KEYS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
WORKFLOW = re.compile(r"\.github/(workflows/[^/]+|actions/(.+/)?action)\.ya?ml")
USES = re.compile(r"""(?m)^(?P<start>[ \t]*(?:-[ \t]+)?uses:[ \t]*["']?)(?P<name>[\w.-]+/[\w./-]+)@(?P<version>[\w.-]+)"""
                  r"""(?P<rest>["']?)(?:[ \t]*#[ \t]*(?P<label>v?\d[\w.]*))?[ \t]*$""")
FROM = re.compile(r"(?m)^(?P<start>FROM[ \t]+(?:--platform=\S+[ \t]+)?)(?P<name>[a-z0-9][a-z0-9._/-]*)(?::(?P<label>[\w.-]+))?"
                  r"@(?P<version>sha256:[0-9a-f]{64})(?P<rest>(?:[ \t].*)?)$")
RANGE = re.compile(r"([A-Za-z0-9][\w.-]*)(?:\[[\w ,.-]*\])?\s*([^;]*?)\s*(?:;.*)?")
EXACT = re.compile(r"([A-Za-z0-9][\w.-]*)(?:\[[\w ,.-]*\])?\s*==\s*(\d[\w.!+]*)\s*(?:;.*)?")
PYPI, PYPI_FILES = "https://pypi.org/simple", "https://files.pythonhosted.org/"
NPM = "https://registry.npmjs.org/"


def words(path):
    return set(re.split(r"[^a-z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", path).lower()))


# --- condition 3 ---

def file_problems(files, entry, by_dependabot):
    found = [(path, _why_not(path, old, new, entry, by_dependabot)) for path, (old, new) in sorted(files.items())]
    return [f"{path}: {why}" for path, why in found if why] if found else ["no file is changed"]


def _why_not(path, old, new, entry, by_dependabot):
    """Why the job may not merge this change; "" when it may."""
    pure = PurePosixPath(path)
    lower, said = pure.name.lower(), words(path)
    if keep_repos.is_owner_path(entry, path) or path == entry["repo_gate"]:
        return "an owner path"
    if pin_form(path):
        if by_dependabot and old and new and _masked(path, old) == _masked(path, new):
            return ""
        return "a workflow or an image file, and not a version-only change by Dependabot"
    if is_dependency_file(path):
        if new is None or old is None and lower in ("pyproject.toml", "package.json"):
            return "a dependency file that comes or goes"
        return "" if _settings(lower, old) == _settings(lower, new) else "a setting outside the dependency lists"
    if said & TEST_WORDS:
        return new_tests_problem(pure.name, old, new)
    document = lower.endswith(DOCS)
    if document and any(path == d or path.startswith(d.rstrip("/") + "/") for d in entry["docs"]):
        return ""
    if any(part.startswith(".") for part in pure.parts):
        return "a hidden file or folder"
    if said & (LISTS if document else GUARDED):
        return f"can be a gate, a list of exceptions, a migration or a deploy file ({', '.join(sorted(said & GUARDED))})"
    if ".config." in lower:
        return "a settings file"
    return "" if document or pure.suffix in SOURCE else "not a kind of file that the job may merge"


def pin_form(path):
    """The pattern of the pinned versions in a workflow or a Dockerfile; None for any other file."""
    if WORKFLOW.fullmatch(path):
        return USES
    return FROM if PurePosixPath(path).name.lower().startswith("dockerfile") else None


def _masked(path, text):
    return pin_form(path).sub(lambda m: f"{m['start']}{m['name']}@{m['rest']}", text)


def is_dependency_file(path):
    name = PurePosixPath(path).name
    return name in ("pyproject.toml", "uv.lock", "package.json", "package-lock.json") or bool(REQUIREMENTS.fullmatch(name))


def _settings(name, text):
    """What a dependency file holds beside its lists of dependencies."""
    if name == "pyproject.toml":
        data = tomllib.loads(text)
        for key in ("dependencies", "optional-dependencies"):
            data.get("project", {}).pop(key, None)
        data.pop("dependency-groups", None)
        return data
    if name == "package.json":
        return {k: v for k, v in loads(text).items() if k not in PACKAGE_KEYS}
    return None         # a lock file holds nothing else; condition 4 reads each of its entries


def new_tests_problem(name, old, new):
    """"" when the change of this test file is whole new tests and nothing else."""
    if new is None or not re.fullmatch(r"test_\w+\.py|\w+_test\.py", name) or name == "conftest.py":
        return "test code that is not a Python test file, or a test file that goes away"
    tree, added = ast.parse(new), []
    rest = _without_new_tests(tree.body, ast.parse(old).body if old else [], added, whole_file=not old)
    if rest:
        return rest
    if not added:
        return "changes something other than whole new tests"
    if old:
        lines = new.split("\n")
        for node in added:
            lines[node.lineno - 1:node.end_lineno] = [""] * (node.end_lineno - node.lineno + 1)
        if [x for x in lines if x.strip()] != [x for x in old.split("\n") if x.strip()]:
            return "changes something other than whole new tests"
    known = {t.string for t in tokenize.generate_tokens(io.StringIO(old or "").readline) if t.type == tokenize.NAME}
    names = [node.name for node in added]
    if len(set(names)) != len(names) or known & set(names):
        return "a new test has a name that the file already has"
    return next((why for why in map(_test_problem, added) if why), "")


def _without_new_tests(body, before, added, whole_file=False):
    """Collect the new tests of `body`; a text when anything else differs from `before`."""
    before = list(before)
    for node in body:
        if before and ast.dump(node) == ast.dump(before[0]):
            before.pop(0)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            added.append(node)
        elif (isinstance(node, ast.ClassDef) and before and isinstance(before[0], ast.ClassDef)
              and _head_of(node) == _head_of(before[0])):
            # a new method could replace one that comes from a base class in another file
            if any(ast.unparse(b) not in ("object", "TestCase", "unittest.TestCase") for b in node.bases):
                return "a new test in a class that has a base class"
            why = _without_new_tests(node.body, before.pop(0).body, added)
            if why:
                return why
        elif whole_file and _plain_start(node):
            continue
        else:
            return "changes something other than whole new tests"
    return "changes something other than whole new tests" if before else ""


def _head_of(node):
    return [node.name, *map(ast.dump, [*node.bases, *node.keywords, *node.decorator_list])]


def _plain_start(node):
    """In a new file: the text at the top, and imports that bring in no fixture, hook or other test."""
    if isinstance(node, ast.Expr):
        return isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
    return isinstance(node, (ast.Import, ast.ImportFrom)) and not any(
        a.name == "*" or a.name in TURNS_OFF or "conftest" in f"{getattr(node, 'module', '')}.{a.name}"
        or (a.asname or a.name).startswith(("pytest_", "test", "Test")) for a in node.names)


def _test_problem(node):
    if node.decorator_list:
        return f"{node.name} has a marker or another decorator"
    for part in ast.walk(node):
        said = [getattr(part, key, None) for key in ("id", "attr", "arg", "name", "value")]
        off = [s for s in said if isinstance(s, str) and (s in TURNS_OFF or s.startswith("pytest_"))]
        if off:
            return f"{node.name} uses {off[0]}"
        if isinstance(part, (ast.Yield, ast.YieldFrom)):
            return f"{node.name} is a generator, and pytest does not run it"
    return ""


# --- condition 4 ---

def _name(text):
    return re.sub(r"[-_.]+", "-", text).lower()


def _release(text):
    return tuple(int(n) for n in text.split(".")) + (0,) * (6 - text.count(".")) \
        if re.fullmatch(r"\d{1,9}(\.\d{1,9}){0,5}", text) else None


def _fits(version, wanted):
    """Is this plain version inside the range? A form that is not known here is no."""
    have = _release(version)
    for part in (p.strip() for p in wanted.split(",") if wanted):
        found = re.fullmatch(r"(>=|<=|>|<|==|!=|~=|\^|~|)\s*([\d.]+)", part)
        if not found:
            return False
        bound = _release(found[2])
        if have is None or bound is None:
            return False
        sign, given = found[1], found[2].count(".") + 1
        if sign in ("~=", "~", "^"):        # the first `same` numbers may not change
            same = given - 1 if sign == "~=" else min(given, 2) if sign == "~" else \
                next((n for n in range(given) if bound[n]), given - 1) + 1
            ok = same > 0 and have >= bound and have[:same] == bound[:same]
        else:
            ok = {">=": have >= bound, "<=": have <= bound, ">": have > bound, "<": have < bound,
                  "!=": have != bound}.get(sign, have == bound)
        if not ok:
            return False
    return have is not None


def _in_lock(resolved, name, wanted):
    """Does the lock file of the same change name this package, and only versions inside the range? Then those
    versions are the ones to check."""
    versions = resolved.get(name)
    return bool(versions) and all(_fits(v, wanted) for v in versions)


def _resolved(path, files):
    """{name: versions} that the changed lock file beside this manifest gives to it."""
    pure, found = PurePosixPath(path), {}
    lock = str(pure.with_name("uv.lock" if pure.name == "pyproject.toml" else "package-lock.json"))
    text = files.get(lock, (None, None))[1]
    if text is None:
        return found
    if lock.endswith("uv.lock"):
        rows = [(_name(name), version) for (_, name, version), _ in _uv_lock(text)]
    else:       # a manifest gets the version at the top; a deeper one belongs to another package
        rows = [(place.removeprefix("node_modules/"), key[2]) for place, key, _ in _package_lock(text)
                if place == f"node_modules/{key[1]}"]
    for name, version in rows:
        found.setdefault(name, []).append(version)
    return found


def _requirement(text, resolved):
    """The key of one requirement; None when the lock file of the same change names the version."""
    exact = EXACT.fullmatch(text.strip())
    if exact:
        return "PyPI", _name(exact[1]), exact[2]
    ranged = RANGE.fullmatch(text.strip())
    if ranged and _in_lock(resolved, _name(ranged[1]), ranged[2]):
        return None
    return "other", text.strip(), ""


def _uv_lock(text):
    for row in tomllib.loads(text).get("package", []):
        parts = [p for p in (row.get("sdist"), *row.get("wheels", [])) if p]
        if row["source"] == {"registry": PYPI} and parts and all(p["url"].startswith(PYPI_FILES) for p in parts):
            yield ("PyPI", _name(row["name"]), row["version"]), {p["hash"] for p in parts}
        else:
            yield ("other", row["name"], str(row["source"])), set()


def _package_lock(text):
    """(place in node_modules, key, hashes) of each package."""
    for path, row in loads(text)["packages"].items():
        name = row.get("name") or path.rpartition("node_modules/")[2]
        if not path:
            continue
        if str(row.get("resolved")).startswith(NPM) and row.get("integrity"):
            yield path, ("npm", name, row["version"]), {row["integrity"]}
        else:
            yield path, ("other", path, f"{row.get('resolved')} {row.get('version')}"), set()


def _requirements(text):
    # pip ends a line at each of these characters, and a comment line never goes on: a package could hide there
    if re.search(r"\r(?!\n)|[\v\f\x1c-\x1e\x85\u2028\u2029]|(?m:^[^\S\n]*#.*\\\r?$)", text):
        raise Refused("a requirements file with a line that pip reads in another way")
    for line in re.sub(r"\\\r?\n", " ", text).split("\n"):
        line = re.sub(r"(^|\s)#.*", "", line)
        hashes = set(re.findall(r"--hash=(sha256:[0-9a-f]{64})", line))
        line = re.sub(r"--hash=\S+", "", line).strip()
        if line:
            yield _requirement(line, {}), hashes


def _pyproject(text, resolved):
    data = tomllib.loads(text)
    project = data.get("project", {})
    groups = [project.get("dependencies", []), *project.get("optional-dependencies", {}).values(),
              *data.get("dependency-groups", {}).values()]
    for item in (i for group in groups for i in group):
        key = _requirement(item, resolved) if isinstance(item, str) else ("other", str(item), "")
        if key:
            yield key, set()


def _package_json(text, resolved):
    for key in PACKAGE_KEYS:
        for name, wanted in loads(text).get(key, {}).items():
            if not (re.fullmatch(r"[\^~]?\d[\d.]*", wanted) and _in_lock(resolved, name, wanted)):
                yield ("other", name, wanted), set()


def listed(path, text, files):
    """{(ecosystem, name, version): hashes} of one file. "other": a source that has no age for us."""
    if text is None:
        return {}
    pure, found = PurePosixPath(path), {}
    if pin_form(path):
        kind = "action" if pin_form(path) is USES else "image"
        rows = (((kind, m["name"], m["version"]), {m["label"] or ""}) for m in pin_form(path).finditer(text))
    elif pure.name == "uv.lock":
        rows = _uv_lock(text)
    elif pure.name == "package-lock.json":
        rows = (row[1:] for row in _package_lock(text))
    elif pure.name == "pyproject.toml":
        rows = _pyproject(text, _resolved(path, files))
    elif pure.name == "package.json":
        rows = _package_json(text, _resolved(path, files))
    elif REQUIREMENTS.fullmatch(pure.name):
        rows = _requirements(text)
    else:
        rows = ()
    for key, hashes in rows:
        found.setdefault(key, set()).update(hashes)
    return found


def new_versions(files):
    """[(key, hashes)] of each version that the change brings in."""
    found = []
    for path, (old, new) in sorted(files.items()):
        before = listed(path, old, files)
        for key, hashes in listed(path, new, files).items():
            if key not in before or not hashes <= before[key]:
                found.append((key, hashes))
    return found


def adds_pin(path, patch, name, version):
    """Does this part of a commit add a line that pins exactly this action or image to exactly this version?"""
    form = pin_form(path)
    return form is not None and any((m["name"], m["version"]) == (name, version) for line in patch.split("\n")
                                    if line.startswith("+") for m in form.finditer(line[1:]))


def version_problems(files, first_named):
    """`first_named(name, version)`: the date of the first Dependabot commit that names both in one line."""
    found = {}
    for key, hashes in new_versions(files):
        why = _version_problem(key, hashes, first_named)
        if why:
            found[" ".join(key)[:160]] = why
    return [f"{name}: {why}" for name, why in found.items()]


def _version_problem(key, hashes, first_named):
    kind, name, version = key
    if kind == "other":
        return "not an exact version from the public registry"
    if kind == "action" and not re.fullmatch(r"[0-9a-f]{40}", version):
        return "a tag or a branch, which can move to other code: only a full commit id has an age"
    if kind in ("action", "image"):
        since = first_named(name, version)
    elif kind == "PyPI":
        rows = http(f"https://pypi.org/pypi/{quote(name, safe='')}/{quote(version, safe='')}/json")["urls"]
        if not hashes <= {"sha256:" + r["digests"]["sha256"] for r in rows}:
            return "a hash that the registry does not have"
        since = max(_date(r["upload_time_iso_8601"]) for r in rows)
    else:
        row = http(NPM + quote(name, safe="@"))
        if hashes != {row["versions"][version]["dist"]["integrity"]}:
            return "a hash that the registry does not have"
        since = _date(row["time"][version])
    if datetime.now(timezone.utc) - since < MIN_AGE:
        return f"public for less than {MIN_AGE.days} days (since {since.isoformat()[:16]})"
    return "" if kind == "image" else _malware(kind, name, version)


def _malware(kind, name, version):
    ask = {"package": {"name": name, "ecosystem": kind}, "version": version}
    if kind == "action":        # OSV knows no commit ids: any malware entry of this action counts
        ask = {"package": {"name": "/".join(name.split("/")[:2]), "ecosystem": "GitHub Actions"}}
    while True:
        answer = http("https://api.osv.dev/v1/query", ask)
        if not isinstance(answer, dict) or not isinstance(answer.get("vulns", []), list):
            raise Refused("OSV gave no clear answer")
        for row in answer.get("vulns", []):
            if any(i.startswith("MAL-") for i in (row["id"], *row.get("aliases", []))):
                return f"malware: {row['id']}"
        if not answer.get("next_page_token"):
            return ""
        ask = {**ask, "page_token": answer["next_page_token"]}


def _date(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def http(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    asked = urllib.request.Request(url, data, {"Content-Type": "application/json", "User-Agent": "keep-job"})
    with urllib.request.urlopen(asked, timeout=30) as answer:   # noqa: S310 - every caller names a fixed https host
        return loads(answer.read().decode("utf-8"))


# --- condition 5: what kind of update is it? ---

def only_versions(files):
    return bool(files) and all(pin_form(p) or is_dependency_file(p) for p in files)


def is_small_update(files):
    """True when each change of a version is a minor or patch step up. 0.x: only a patch step."""
    steps = [step for path, (old, new) in files.items() for step in _steps(path, old, new, files)]
    return bool(steps) and all(_small_step(*step) for step in steps)


def _steps(path, old, new, files):
    """(kind, before, after) of what left and what came, each with each: a file can hold two versions of one package,
    and only a version that left can be the one that was updated. A workflow can name one version twice: each line counts."""
    before, after = _by_package(path, old, files), _by_package(path, new, files)
    none = Counter()
    for package in sorted(set(before) | set(after)):
        left = before.get(package, none) - after.get(package, none)
        came = after.get(package, none) - before.get(package, none)
        if came or left and package[0] != "other":      # an old range that is gone says nothing
            yield from ((package[0], a, b) for a, b in itertools.product(left or {None}, came or {None}))


def _by_package(path, text, files):
    """{(kind, name, place): Counter of (version, hashes)}. Only package-lock.json has places."""
    if text is not None and PurePosixPath(path).name == "package-lock.json":
        rows = [(key, place, hashes) for place, key, hashes in _package_lock(text)]
    elif text is not None and pin_form(path):
        kind = "action" if pin_form(path) is USES else "image"
        rows = [((kind, m["name"], m["version"]), "", {m["label"] or ""}) for m in pin_form(path).finditer(text)]
    else:
        rows = [(key, "", hashes) for key, hashes in listed(path, text, files).items()]
    found = {}
    for (kind, name, version), place, hashes in rows:
        found.setdefault((kind, name, place), Counter())[version, frozenset(hashes)] += 1
    return found


def _small_step(kind, old, new):
    if kind == "other" or old is None or new is None:       # a package that comes or goes is no step
        return False
    if kind == "image":         # the same numbered tag, built again
        return old[1] == new[1] and all(re.match(r"v?\d", label) for label in new[1])
    before, after = ([_numbers(t) for t in ([version] if kind != "action" or _numbers(version) else labels)]
                     for version, labels in (old, new))
    if not before or not after or None in before + after:
        return False
    # the same words beside another commit of an action: the words were not kept up, or they name a moving tag
    return all((b > a or b == a and kind != "action") and a[0] == b[0] and (a[0] > 0 or a[1] == b[1])
               for a, b in itertools.product(before, after))


def _numbers(text):
    found = re.fullmatch(r"v?(\d{1,6})(?:\.(\d{1,6}))?(?:\.(\d{1,6}))?", text)
    return tuple(int(n or 0) for n in found.groups()) if found else None
