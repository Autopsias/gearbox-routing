"""The two size checks read the repo's exception lists (.file-size-exceptions,
.function-length-exceptions): a listed size is accepted, a new or grown one is not.
"""
import json

import pytest

import quality_checks

FILES = ".file-size-exceptions"
FUNCS = ".function-length-exceptions"


def _repo(tmp_path, files, lists=None):
    for rel, text in {**files, **(lists or {})}.items():
        (tmp_path / rel).write_text(text)
    return tmp_path


def _long_file(n):
    return "x = 1\n" * n


def _func(name, n, indent=""):
    return f"{indent}def {name}():\n" + f"{indent}    x = 1\n" * (n - 1)


def _file_list(*entries):
    return json.dumps({"exceptions": [{"file": f, "loc": n} for f, n in entries]})


def _func_list(*entries):
    return json.dumps({"exceptions": {
        f"{f}:{i}": {"file": f, "lineno": 999, "name": name, "lines": n}
        for i, (f, name, n) in enumerate(entries)}})


def _size(tmp_path, listed, lines=600):
    lists = {} if listed is None else {FILES: listed}
    repo = _repo(tmp_path, {"big.py": _long_file(lines)}, lists)
    return quality_checks.cq_file_size(repo, ["big.py"])


def _length(tmp_path, listed, source=None):
    lists = {} if listed is None else {FUNCS: listed}
    repo = _repo(tmp_path, {"m.py": source or _func("f", 150)}, lists)
    return quality_checks.cq_function_length(repo, {"py": ["m.py"]})


def test_listed_at_its_size_passes(tmp_path):
    got = _size(tmp_path, _file_list(("big.py", 600)))
    assert got["status"] == "pass" and "1 accepted" in got["detail"], got
    got = _length(tmp_path, _func_list(("m.py", "f", 150)))
    assert got["status"] == "pass" and "1 accepted" in got["detail"], got


def test_listed_but_larger_warns(tmp_path):
    got = _size(tmp_path, _file_list(("big.py", 599)))
    assert got["status"] == "warn" and "big.py (600)" in got["detail"], got
    got = _length(tmp_path, _func_list(("m.py", "f", 149)))
    assert got["status"] == "warn" and "m.py:f() (150)" in got["detail"], got


@pytest.mark.parametrize("entry", [None, "other"])
def test_not_listed_or_another_file_warns(tmp_path, entry):
    got = _size(tmp_path, _file_list(*([("other.py", 9999)] if entry else [])))
    assert got["status"] == "warn" and "0 accepted" in got["detail"], got
    got = _length(tmp_path, _func_list(*([("other.py", "f", 9999)] if entry else [])))
    assert got["status"] == "warn" and "0 accepted" in got["detail"], got


@pytest.mark.parametrize("listed", [
    None, "{ broken", "[]", '{"exceptions": 3}', '{"exceptions": "x"}'])
def test_unusable_list_accepts_nothing_and_is_named(tmp_path, listed):
    got = _size(tmp_path, listed)
    assert got["status"] == "warn" and FILES in got["detail"], got
    got = _length(tmp_path, listed)
    assert got["status"] == "warn" and FUNCS in got["detail"], got


def test_one_entry_accepts_one_function(tmp_path):
    source = (_func("f", 150) + "class C:\n" + _func("f", 140, "    "))
    got = _length(tmp_path, _func_list(("m.py", "f", 150)), source)
    assert got["status"] == "warn" and "1 accepted" in got["detail"], got
    assert "m.py:f() (140)" in got["detail"], got


def test_entries_above_the_real_size_are_counted(tmp_path):
    got = _size(tmp_path, _file_list(("big.py", 700), ("gone.py", 900)))
    assert "2 listed above present size" in got["detail"], got
    got = _length(tmp_path, _func_list(("m.py", "f", 452), ("m.py", "gone", 200)))
    assert "2 listed above present size" in got["detail"], got


def _own_limits(tmp_path, toml):
    repo = _repo(tmp_path, {"m.py": _func("f", 600), "pyproject.toml": toml})
    return (quality_checks.cq_file_size(repo, ["m.py"]),
            quality_checks.cq_function_length(repo, {"py": ["m.py"]}))


@pytest.mark.parametrize("limit,status", [(600, "pass"), (599, "warn")])
def test_the_limits_of_the_repo_are_used_and_named(tmp_path, limit, status):
    got = _own_limits(tmp_path, f"[tool.claude-quality.file-size]\nlimit = {limit}\n"
                                f"[tool.claude-quality.function-length]\nlimit = {limit}\n")
    assert [g["status"] for g in got] == [status, status], got
    assert f"under {limit} lines" in got[0]["title"] and f"under {limit} lines" in got[1]["title"], got


@pytest.mark.parametrize("limit", ['"900"', "true", "0", "-1", "900.5"])
def test_a_limit_that_is_no_whole_number_is_ignored(tmp_path, limit):
    got = _own_limits(tmp_path, f"[tool.claude-quality.file-size]\nlimit = {limit}\n"
                                f"[tool.claude-quality.function-length]\nlimit = {limit}\n")
    assert [g["status"] for g in got] == ["warn", "warn"], got
    assert "under 500 lines" in got[0]["title"] and "under 100 lines" in got[1]["title"], got
