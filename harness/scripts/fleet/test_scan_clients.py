"""scan_clients.py against planted manifests: what a repo DECLARES, and nothing else.

Every case here is a way the scan could report a client that is not one (a model id,
a settings key, a prose mention, a worktree copy, npm's `groq`) or miss one that is
(a one-line dependency array, a poetry group, a scoped npm name, a -r include) —
plus the third state the scan owes the caller: input it could not read at all, which
must never come back as a confident empty list.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import scan_clients as scan  # noqa: E402


def plant(root, name, text):
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)


def found(root):
    """The client ids, asserting the scan read every input it opened."""
    clients, unread = scan.clients_of(root)
    assert unread == [], unread
    return clients


def test_env_files_are_never_opened(tmp_path):
    plant(tmp_path / "r", ".env", "OPENAI_API_KEY=sk-not-a-real-key\nANTHROPIC_API_KEY=x\n")
    plant(tmp_path / "r", "pyproject.toml", '[project]\ndependencies = ["httpx"]\n')
    assert list(scan.manifests(tmp_path / "r")) == [tmp_path / "r" / "pyproject.toml"]
    assert found(tmp_path / "r") == []


def test_worktree_and_node_modules_copies_are_skipped(tmp_path):
    plant(tmp_path / "r", "pyproject.toml", '[project]\ndependencies = ["httpx"]\n')
    plant(tmp_path / "r" / ".plan-worktrees" / "p", "pyproject.toml",
          '[project]\ndependencies = ["openai"]\n')
    plant(tmp_path / "r" / "node_modules" / "x", "package.json",
          '{"dependencies": {"openai": "1"}}')
    assert found(tmp_path / "r") == []


def test_the_scan_stops_three_directories_down(tmp_path):
    """example-project's real manifest sits at apps/api/pyproject.toml; nothing deeper is a repo's own."""
    plant(tmp_path / "r" / "a" / "b" / "c", "pyproject.toml",
          '[project]\ndependencies = ["openai"]\n')
    plant(tmp_path / "r" / "a" / "b" / "c" / "d", "pyproject.toml",
          '[project]\ndependencies = ["cohere"]\n')
    assert found(tmp_path / "r") == ["openai"]


def test_a_one_line_dependency_array_is_still_read(tmp_path):
    """The whole array on one line is ordinary pyproject; a line scan would miss it."""
    plant(tmp_path / "r", "pyproject.toml",
          '[project]\ndependencies = ["httpx", "openai>=1", "anthropic"]\n')
    assert found(tmp_path / "r") == ["anthropic", "openai"]


def test_poetry_and_group_dependencies_are_read(tmp_path):
    plant(tmp_path / "r", "pyproject.toml",
          '[tool.poetry.dependencies]\nlitellm = "^1.0"\n'
          '[tool.poetry.group.dev.dependencies]\ncohere = "*"\n')
    assert found(tmp_path / "r") == ["cohere", "litellm"]


def test_the_legacy_poetry_dev_dependencies_table_is_read(tmp_path):
    plant(tmp_path / "r", "pyproject.toml",
          '[tool.poetry.dev-dependencies]\nanthropic = "*"\n')
    assert found(tmp_path / "r") == ["anthropic"]


def test_a_model_id_or_settings_key_is_not_a_client(tmp_path):
    plant(tmp_path / "r", "pyproject.toml",
          '[tool.x]\nopenai_api_key = "env"\nmodel = "mistralai/mistral-large"\n'
          '# anthropic is great\n')
    plant(tmp_path / "r", "requirements.txt",
          "# anthropic is great\nhttpx==1\nsomething-openai-ish==2\n")
    assert found(tmp_path / "r") == []


def test_requirements_files_are_read_line_by_line(tmp_path):
    plant(tmp_path / "r", "requirements-dev.txt", "mistralai>=1.0  # the SDK\nhttpx\n")
    assert found(tmp_path / "r") == ["mistralai"]


# --------------------------------------------------------------------------
# One table, both ecosystems: a client is recognised under every spelling it ships
# --------------------------------------------------------------------------
def test_javascript_clients_are_found_by_package_name(tmp_path):
    plant(tmp_path / "r", "package.json",
          '{"dependencies": {"@anthropic-ai/sdk": "1", "react": "18"},'
          ' "devDependencies": {"openai": "4", "@google/genai": "1"}}')
    assert found(tmp_path / "r") == ["anthropic", "google-genai", "openai"]


def test_the_google_client_is_found_under_its_javascript_spelling(tmp_path):
    """@google/generative-ai is the npm name of the package PyPI calls google-generativeai."""
    plant(tmp_path / "js", "package.json", '{"dependencies": {"@google/generative-ai": "^0.24"}}')
    plant(tmp_path / "py", "requirements.txt", "google-generativeai==0.8.5\n")
    assert found(tmp_path / "js") == ["google-generativeai"]
    assert found(tmp_path / "py") == ["google-generativeai"]


def test_every_client_has_both_of_its_spellings_in_one_row(tmp_path):
    """The two lookups are BUILT from CLIENTS, so they cannot drift apart again."""
    for client, (py_names, js_names) in scan.CLIENTS.items():
        for name in py_names:
            assert scan.PY_NAMES[scan.normalise(name)] == client
        for name in js_names:
            assert scan.JS_NAMES[scan.normalise(name)] == client
    assert scan.JS_NAMES["@google/generative-ai"] == "google-generativeai"


def test_the_npm_package_named_groq_is_not_the_groq_client(tmp_path):
    """npm `groq` is Sanity's query language; the Groq client is `groq-sdk`."""
    plant(tmp_path / "r", "package.json",
          '{"dependencies": {"groq": "3.0.0", "@sanity/client": "6"}}')
    assert found(tmp_path / "r") == []
    plant(tmp_path / "s", "package.json", '{"dependencies": {"groq-sdk": "0.7"}}')
    assert found(tmp_path / "s") == ["groq"]


# --------------------------------------------------------------------------
# -r includes: pip resolves them against the including file, and so does this
# --------------------------------------------------------------------------
def test_an_included_requirements_file_is_followed(tmp_path):
    plant(tmp_path / "r", "requirements.txt", "-r requirements/base.txt\nhttpx\n")
    plant(tmp_path / "r" / "requirements", "base.txt", "openai>=1.0\n")
    assert found(tmp_path / "r") == ["openai"]


def test_the_long_flag_and_an_include_of_an_include_are_followed(tmp_path):
    plant(tmp_path / "r", "requirements.txt", "--requirement reqs/base.txt\n")
    plant(tmp_path / "r" / "reqs", "base.txt", "-r extra.txt\nhttpx\n")
    plant(tmp_path / "r" / "reqs", "extra.txt", "anthropic\n")  # relative to reqs/, not the repo
    assert found(tmp_path / "r") == ["anthropic"]


def test_an_include_cycle_terminates(tmp_path):
    plant(tmp_path / "r", "requirements.txt", "-r a.txt\n")
    plant(tmp_path / "r", "a.txt", "-r requirements.txt\ncohere\n")
    assert found(tmp_path / "r") == ["cohere"]


def test_an_include_never_opens_a_dotfile(tmp_path):
    plant(tmp_path / "r", ".env", "OPENAI_API_KEY=sk-not-a-real-key\n")
    plant(tmp_path / "r", "requirements.txt", "-r .env\n")
    clients, unread = scan.clients_of(tmp_path / "r")
    assert clients == []
    assert len(unread) == 1 and "never opens a dotfile" in unread[0]


# --------------------------------------------------------------------------
# What the scan could not read is reported as unknown, never as zero
# --------------------------------------------------------------------------
def test_an_unreadable_package_json_is_reported_not_counted_as_zero(tmp_path):
    plant(tmp_path / "r", "package.json", '{"dependencies": {"openai": "4",,,}')
    clients, unread = scan.clients_of(tmp_path / "r")
    assert clients == []
    assert len(unread) == 1 and "not valid JSON" in unread[0]


def test_a_package_json_that_is_not_an_object_is_reported(tmp_path):
    """Valid JSON, wrong shape: guard the parsed TYPE, not just the parse."""
    plant(tmp_path / "r", "package.json", "[]")
    clients, unread = scan.clients_of(tmp_path / "r")
    assert clients == [] and len(unread) == 1 and "not an object" in unread[0]


def test_an_unparseable_pyproject_falls_back_to_the_line_scan_and_says_so(tmp_path):
    plant(tmp_path / "r", "pyproject.toml", '[project\ndependencies = [\n  "openai>=1",\n]\n')
    clients, unread = scan.clients_of(tmp_path / "r")
    assert clients == ["openai"]  # best effort
    assert len(unread) == 1 and "TOML did not parse" in unread[0]  # but not a verified answer


def test_a_missing_include_is_reported(tmp_path):
    plant(tmp_path / "r", "requirements.txt", "-r requirements/base.txt\n")
    clients, unread = scan.clients_of(tmp_path / "r")
    assert clients == []
    assert len(unread) == 1 and "base.txt" in unread[0] and "FileNotFoundError" in unread[0]


def test_a_repo_path_that_does_not_exist_is_unknown_not_empty(tmp_path):
    clients, unread = scan.clients_of(tmp_path / "gone")
    assert clients == []
    assert len(unread) == 1 and "not a directory" in unread[0]
