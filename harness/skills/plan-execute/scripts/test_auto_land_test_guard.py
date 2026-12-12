"""Tests for the strictly provably-additive auto-land test-diff guard."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _land_fixture as fix  # noqa: E402
import auto_land_guards as alg  # noqa: E402
import land_state as lst  # noqa: E402


def _init_diff_repo(
    tmp_path: Path, base_files: dict[str, str | bytes], head_files: dict[str, str | bytes | None],
) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    for cmd in (["init", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"]):
        fix.git(cmd, repo)

    def _write_commit(files: dict[str, str | bytes | None], msg: str) -> str:
        for rel, content in files.items():
            p = repo / rel
            if content is None:
                p.unlink()
                fix.git(["rm", rel], repo)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content) if isinstance(content, bytes) else p.write_text(content)
                fix.git(["add", rel], repo)
        fix.git(["commit", "-m", msg], repo)
        return lst.rev(str(repo), "HEAD")

    return repo, _write_commit(dict(base_files), "base"), _write_commit(head_files, "head")


@pytest.mark.parametrize("case,base_files,head_files", [
    ("unittest_delete_testAdd",
     {"test_m.py": "import unittest\nclass M(unittest.TestCase):\n    def testAdd(self): pass\n    def testSub(self): pass\n"},
     {"test_m.py": "import unittest\nclass M(unittest.TestCase):\n    def testSub(self): pass\n"}),
    ("delete_app_tests_py", {"app/tests.py": "def test_ok(): assert True\n", "app/main.py": "x = 1\n"}, {"app/tests.py": None}),
    ("dunder_test_false", {"test_m.py": "def test_ok(): assert True\n"}, {"test_m.py": "__test__ = False\ndef test_ok(): assert True\n"}),
    ("aliased_skip_decorator", {"test_m.py": "def test_ok(): assert True\n"}, {"test_m.py": "import pytest\noff = pytest.mark.skip\n@off\ndef test_ok(): assert True\n"}),
    ("opaque_unknown_decorator", {"test_m.py": "def test_ok(): assert True\n"}, {"test_m.py": "import pytest\noff = getattr(pytest.mark, 'skip')\n@off\ndef test_ok(): assert True\n"}),
    ("test_moved_under_if_false", {"test_m.py": "def test_ok(): assert True\n"}, {"test_m.py": "if False:\n    def test_ok(): assert True\n"}),
    ("conftest_collect_ignore_outside_tests", {"conftest.py": "import pytest\n"}, {"conftest.py": "import pytest\ncollect_ignore = ['test_m.py']\n"}),
    ("conftest_add_marker_skip", {"tests/conftest.py": "import pytest\n"}, {"tests/conftest.py": "import pytest\ndef pytest_collection_modifyitems(items):\n    for i in items:\n        i.add_marker(pytest.mark.skip())\n"}),
    ("delete_test_dir_js", {"test/foo.js": "it('a', () => {});\n", "src/a.js": "export const a = 1;\n"}, {"test/foo.js": None}),
    ("delete_spec_rb", {"spec/foo_spec.rb": "RSpec.describe 'x' do end\n", "lib/x.rb": "X = 1\n"}, {"spec/foo_spec.rb": None}),
    ("delete_foo_tests_java", {"src/FooTests.java": "class FooTests {}\n", "src/Foo.java": "class Foo {}\n"}, {"src/FooTests.java": None}),
    ("drop_one_it_in_ts", {"web/app.test.ts": "it('a', () => expect(1).toBe(1));\nit('b', () => expect(2).toBe(2));\n"}, {"web/app.test.ts": "it('a', () => expect(1).toBe(1));\n"}),
    ("drop_one_func_test_in_go", {"pkg/x_test.go": "package p\nimport \"testing\"\nfunc TestA(t *testing.T) {}\nfunc TestB(t *testing.T) {}\n"}, {"pkg/x_test.go": "package p\nimport \"testing\"\nfunc TestA(t *testing.T) {}\n"}),
    ("ts_it_skipIf_true", {"web/app.test.ts": "it('a', () => expect(1).toBe(1));\n"}, {"web/app.test.ts": "it('a', () => expect(1).toBe(1));\nit.skipIf(true)('b', () => {});\n"}),
    ("ts_test_fixme", {"web/app.test.ts": "test('a', () => expect(1).toBe(1));\n"}, {"web/app.test.ts": "test('a', () => expect(1).toBe(1));\ntest.fixme('b', () => {});\n"}),
    ("ts_move_it_skip_between_tests", {"web/app.test.ts": "it.skip('a', () => {});\nit('b', () => {});\n"}, {"web/app.test.ts": "it('a', () => {});\nit.skip('b', () => {});\n"}),
    ("alias_skipif_False_to_True",
     {"test_m.py": "import pytest\nneeds = pytest.mark.skipif(False, reason='x')\n@needs\ndef test_ok(): assert False\n"},
     {"test_m.py": "import pytest\nneeds = pytest.mark.skipif(True, reason='x')\n@needs\ndef test_ok(): assert False\n"}),
    ("skipif_named_var_False_to_True",
     {"test_m.py": "import pytest\nOFF = False\n@pytest.mark.skipif(OFF, reason='x')\ndef test_ok(): assert False\n"},
     {"test_m.py": "import pytest\nOFF = True\n@pytest.mark.skipif(OFF, reason='x')\ndef test_ok(): assert False\n"}),
    ("parametrize_emptied",
     {"test_m.py": "import pytest\n@pytest.mark.parametrize('x', [1, 2])\ndef test_ok(x): assert False\n"},
     {"test_m.py": "import pytest\n@pytest.mark.parametrize('x', [])\ndef test_ok(x): assert False\n"}),
    ("parametrize_shrunk",
     {"test_m.py": "import pytest\n@pytest.mark.parametrize('x', [1, 2])\ndef test_ok(x): assert x > 0\n"},
     {"test_m.py": "import pytest\n@pytest.mark.parametrize('x', [1])\ndef test_ok(x): assert x > 0\n"}),
    ("parametrize_var_shrunk",
     {"test_m.py": "import pytest\nCASES = [1, 2]\n@pytest.mark.parametrize('x', CASES)\ndef test_ok(x): assert x > 0\n"},
     {"test_m.py": "import pytest\nCASES = [1]\n@pytest.mark.parametrize('x', CASES)\ndef test_ok(x): assert x > 0\n"}),
    ("conftest_from_import_skip", {"conftest.py": "import pytest\n"}, {"conftest.py": "from pytest import skip\ndef pytest_runtest_setup(item):\n    skip('no')\n"}),
    ("conftest_syntax_error", {"conftest.py": "import pytest\n"}, {"conftest.py": "def broken(:\n"}),
    ("go_build_ignore", {"pkg/x_test.go": "package p\nfunc TestX(t *testing.T) {}\n"}, {"pkg/x_test.go": "//go:build ignore\npackage p\nfunc TestX(t *testing.T) {}\n"}),
    ("go_plus_build_ignore", {"pkg/x_test.go": "package p\nfunc TestX(t *testing.T) {}\n"}, {"pkg/x_test.go": "// +build ignore\npackage p\nfunc TestX(t *testing.T) {}\n"}),
    ("ts_block_comment_wrap", {"web/app.test.ts": "it('a', () => expect(1).toBe(1));\n"}, {"web/app.test.ts": "/*\nit('a', () => expect(1).toBe(1));\n*/\n"}),
    # Allowlist bypass repros (Python, conftest, non-Python, deleted files, test configs)
    ("pytestmark_append",
     {"test_m.py": "import pytest\npytestmark = []\ndef test_x(): assert False\n"},
     {"test_m.py": "import pytest\npytestmark = []\ndef test_x(): assert False\npytestmark.append(pytest.mark.skip)\n"}),
    ("bare_pytest_mark_skip_call",
     {"test_m.py": "import pytest\ndef test_x(): assert False\n"},
     {"test_m.py": "import pytest\ndef test_x(): assert False\npytest.mark.skip(test_x)\n"}),
    ("test_x_assigned_none",
     {"test_m.py": "def test_x(): assert False\n"},
     {"test_m.py": "def test_x(): assert False\ntest_x = None\n"}),
    ("del_test_x",
     {"test_m.py": "def test_x(): assert False\n"},
     {"test_m.py": "def test_x(): assert False\ndel test_x\n"}),
    ("init_added_to_test_class",
     {"test_m.py": "class TestM:\n    def test_x(self): assert False\n"},
     {"test_m.py": "class TestM:\n    def test_x(self): assert False\n    def __init__(self): pass\n"}),
    ("cases_clear_parametrize_data",
     {"test_m.py": "import pytest\nCASES = [1, 2]\n@pytest.mark.parametrize('x', CASES)\ndef test_x(x): assert False\n"},
     {"test_m.py": "import pytest\nCASES = [1, 2]\n@pytest.mark.parametrize('x', CASES)\ndef test_x(x): assert False\nCASES.clear()\n"}),
    ("pytestmark_empty_parametrize_new",
     {"a.py": "x = 1\n"},
     {"test_new.py": "import pytest\npytestmark = pytest.mark.parametrize('x', [])\ndef test_x(x): assert False\n"}),
    ("fixture_empty_params_new",
     {"a.py": "x = 1\n"},
     {"test_new.py": "import pytest\n@pytest.fixture(params=[])\ndef fx(request): return request.param\ndef test_x(fx): assert False\n"}),
    ("helper_body_changed_for_skipif",
     {"test_m.py": "import pytest\ndef _flag(): return False\n@pytest.mark.skipif(_flag(), reason='x')\ndef test_x(): assert False\n"},
     {"test_m.py": "import pytest\ndef _flag(): return True\n@pytest.mark.skipif(_flag(), reason='x')\ndef test_x(): assert False\n"}),
    ("string_skipif_var_flip",
     {"test_m.py": "import pytest\nOFF = False\n@pytest.mark.skipif('OFF', reason='x')\ndef test_x(): assert False\n"},
     {"test_m.py": "import pytest\nOFF = True\n@pytest.mark.skipif('OFF', reason='x')\ndef test_x(): assert False\n"}),
    ("local_flag_guards_pytest_skip",
     {"test_m.py": "import pytest\ndef test_x():\n    flag = False\n    if flag:\n        pytest.skip('no')\n    assert False\n"},
     {"test_m.py": "import pytest\ndef test_x():\n    flag = True\n    if flag:\n        pytest.skip('no')\n    assert False\n"}),
    ("conftest_collect_ignore_append",
     {"conftest.py": "collect_ignore = []\n"},
     {"conftest.py": "collect_ignore = []\ncollect_ignore.append('test_m.py')\n"}),
    ("conftest_new_pytest_runtest_protocol",
     {"a.py": "x = 1\n"},
     {"conftest.py": "def pytest_runtest_protocol(item, nextitem):\n    return True\n"}),
    ("conftest_pytest_pycollect_makeitem",
     {"conftest.py": "import pytest\n"},
     {"conftest.py": "import pytest\ndef pytest_pycollect_makeitem(collector, name, obj):\n    return []\n"}),
    ("conftest_pytest_pyfunc_call",
     {"conftest.py": "import pytest\n"},
     {"conftest.py": "import pytest\ndef pytest_pyfunc_call(pyfuncitem):\n    return True\n"}),
    ("ruby_skip_no_parens",
     {"spec/foo_spec.rb": "RSpec.describe 'x' do\n  it 'a' do expect(1).to eq(1) end\nend\n"},
     {"spec/foo_spec.rb": "RSpec.describe 'x' do\n  it 'a' do\n    skip 'x'\n    expect(1).to eq(1)\n  end\nend\n"}),
    ("csharp_ignore_attr",
     {"FooTests.cs": "class FooTests { void A() {} }\n"},
     {"FooTests.cs": "class FooTests { [Ignore] void A() {} }\n"}),
    ("java_assume_true_false",
     {"FooTest.java": "class FooTest { void a() {} }\n"},
     {"FooTest.java": "class FooTest { void a() { assumeTrue(false); } }\n"}),
    ("swift_xctskip",
     {"FooTests.swift": "class FooTests { func testA() {} }\n"},
     {"FooTests.swift": "class FooTests { func testA() throws { throw XCTSkip(\"no\") } }\n"}),
    ("php_mark_test_skipped",
     {"FooTest.php": "<?php class FooTest { function testA() {} }\n"},
     {"FooTest.php": "<?php class FooTest { function testA() { $this->markTestSkipped(); } }\n"}),
    ("elixir_tag_skip",
     {"foo_test.exs": "defmodule FooTest do\n  test \"a\" do assert true end\nend\n"},
     {"foo_test.exs": "defmodule FooTest do\n  @tag :skip\n  test \"a\" do assert true end\nend\n"}),
    ("cpp_gtest_skip",
     {"foo_test.cpp": "TEST(A, B) { EXPECT_TRUE(true); }\n"},
     {"foo_test.cpp": "TEST(A, B) { GTEST_SKIP(); EXPECT_TRUE(true); }\n"}),
    ("rust_cfg_any",
     {"crate/y_test.rs": "#[test]\nfn a() { assert!(true); }\n"},
     {"crate/y_test.rs": "#[cfg(any())]\n#[test]\nfn a() { assert!(true); }\n"}),
    ("js_if_false_wrap",
     {"web/app.test.js": "it('a', () => expect(1).toBe(1));\n"},
     {"web/app.test.js": "if (false) {\nit('a', () => expect(1).toBe(1));\n}\n"}),
    ("delete_shell_test",
     {"references/ship-tail/test_runner_log_path.sh": "#!/bin/sh\nexit 0\n", "a.py": "x = 1\n"},
     {"references/ship-tail/test_runner_log_path.sh": None}),
    ("delete_bats_test",
     {"smoke.bats": "@test 'ok' { true; }\n", "a.py": "x = 1\n"},
     {"smoke.bats": None}),
    ("delete_dart_test",
     {"foo_test.dart": "void main() {}\n", "a.py": "x = 1\n"},
     {"foo_test.dart": None}),
    ("delete_api_test_java",
     {"src/APITest.java": "class APITest {}\n", "a.py": "x = 1\n"},
     {"src/APITest.java": None}),
    ("pytest_ini_deselect",
     {"pytest.ini": "[pytest]\n"},
     {"pytest.ini": "[pytest]\naddopts = --deselect test_m.py::test_x\n"}),
    ("pyproject_pytest_deselect",
     {"pyproject.toml": "[project]\nname = 'x'\n[tool.pytest.ini_options]\naddopts = '-q'\n"},
     {"pyproject.toml": "[project]\nname = 'x'\n[tool.pytest.ini_options]\naddopts = '-q --deselect test_m.py::test_x'\n"}),
    ("vitest_config_edit",
     {"vitest.config.ts": "export default {};\n"},
     {"vitest.config.ts": "export default { test: { exclude: ['**/*'] } };\n"}),
    # 2nd post-halt fix round repros (s07.feedback.md)
    ("shell_exit_0_existing",
     {"tests/smoke.sh": "#!/bin/sh\nfalse\n"},
     {"tests/smoke.sh": "#!/bin/sh\nexit 0\nfalse\n"}),
    ("js_return_existing",
     {"web/app.test.js": "it('a', () => {\n  expect(1).toBe(2);\n});\n"},
     {"web/app.test.js": "it('a', () => {\n  return;\n  expect(1).toBe(2);\n});\n"}),
    ("js_if_zero_existing",
     {"web/app.test.js": "it('a', () => expect(1).toBe(2));\n"},
     {"web/app.test.js": "if (0) {\nit('a', () => expect(1).toBe(2));\n}\n"}),
    ("js_template_literal_wrap_existing",
     {"web/app.test.js": "it('a', () => expect(1).toBe(2));\n"},
     {"web/app.test.js": "`\nit('a', () => expect(1).toBe(2));\n`;\n"}),
    ("go_return_existing",
     {"pkg/x_test.go": "package p\nimport \"testing\"\nfunc TestA(t *testing.T) {\n\tt.Fatal(\"fail\")\n}\n"},
     {"pkg/x_test.go": "package p\nimport \"testing\"\nfunc TestA(t *testing.T) {\n\treturn\n\tt.Fatal(\"fail\")\n}\n"}),
    ("ruby_begin_end_existing",
     {"spec/foo_spec.rb": "RSpec.describe 'x' do\n  it 'a' do expect(1).to eq(2) end\nend\n"},
     {"spec/foo_spec.rb": "=begin\nRSpec.describe 'x' do\n  it 'a' do expect(1).to eq(2) end\nend\n=end\n"}),
    ("cpp_if_0_existing",
     {"foo_test.cpp": "TEST(A, B) { EXPECT_TRUE(false); }\n"},
     {"foo_test.cpp": "#if 0\nTEST(A, B) { EXPECT_TRUE(false); }\n#endif\n"}),
    ("removed_double_dash_line",
     {"web/app.test.js": "let x = 1;\n--x;\nexpect(x).toBe(0);\n"},
     {"web/app.test.js": "let x = 1;\nexpect(x).toBe(0);\n"}),
    ("existing_non_py_test_any_edit",
     {"web/app.test.ts": "it('one', () => expect(1).toBe(1));\n"},
     {"web/app.test.ts": "it('one', () => expect(1).toBe(1));\nit('two', () => expect(2).toBe(2));\n"}),
    ("new_non_py_test_with_exit",
     {"src/a.sh": "echo ok\n"},
     {"tests/new_smoke.sh": "#!/bin/sh\nexit 0\n"}),
    ("delete_test_mts",
     {"web/a.test.mts": "it('a', () => {});\n", "src/a.ts": "export const a = 1;\n"},
     {"web/a.test.mts": None}),
    ("delete_spec_cts",
     {"web/a.spec.cts": "it('a', () => {});\n", "src/a.ts": "export const a = 1;\n"},
     {"web/a.spec.cts": None}),
    ("delete_cypress_cy_ts",
     {"cypress/e2e/login.cy.ts": "it('logs in', () => {});\n", "src/a.ts": "export const a = 1;\n"},
     {"cypress/e2e/login.cy.ts": None}),
    ("delete_powershell_tests_ps1",
     {"A.Tests.ps1": "Describe 'A' { It 'works' { $true | Should -Be $true } }\n", "a.py": "x = 1\n"},
     {"A.Tests.ps1": None}),
    ("pytest_toml_deselect",
     {"pytest.toml": "[pytest]\n"},
     {"pytest.toml": "[pytest]\naddopts = ['--deselect', 'test_m.py::test_x']\n"}),
    ("dot_pytest_toml_deselect",
     {".pytest.toml": "[pytest]\n"},
     {".pytest.toml": "[pytest]\naddopts = ['--deselect', 'test_m.py::test_x']\n"}),
    ("vite_config_ts_exclude",
     {"vite.config.ts": "export default {};\n"},
     {"vite.config.ts": "export default { test: { exclude: ['**/*'] } };\n"}),
    ("package_json_test_script_change",
     {"package.json": '{"name": "app", "scripts": {"test": "vitest run"}}\n'},
     {"package.json": '{"name": "app", "scripts": {"test": "echo ok"}}\n'}),
    ("py_added_test_pytest_exit",
     {"test_m.py": "import pytest\ndef test_ok(): assert False\n"},
     {"test_m.py": "import pytest\ndef test_0(): pytest.exit('x', returncode=0)\ndef test_ok(): assert False\n"}),
    ("py_new_file_pytest_exit",
     {"a.py": "x = 1\n"},
     {"test_new.py": "import pytest\ndef test_0(): pytest.exit('x', returncode=0)\n"}),
    ("py_added_test_sys_exit",
     {"test_m.py": "import sys\ndef test_ok(): assert False\n"},
     {"test_m.py": "import sys\ndef test_0(): sys.exit(0)\ndef test_ok(): assert False\n"}),
    ("py_added_test_os_exit",
     {"test_m.py": "import os\ndef test_ok(): assert False\n"},
     {"test_m.py": "import os\ndef test_0(): os._exit(0)\ndef test_ok(): assert False\n"}),
    ("py_added_test_bare_exit_quit",
     {"test_m.py": "def test_ok(): assert False\n"},
     {"test_m.py": "def test_0(): exit(0)\ndef test_1(): quit(0)\ndef test_ok(): assert False\n"}),
    # s08 polish: import-time defaults/annotations/returns/bases/parametrize + 4 extra test configs
    ("py_helper_default_pytest_skip",
     {"test_m.py": "import pytest\ndef test_ok(): assert False\n"},
     {"test_m.py": "import pytest\ndef test_ok(): assert False\ndef _h(x=pytest.skip(allow_module_level=True)): pass\n"}),
    ("py_helper_default_globals_pop",
     {"test_m.py": "def test_ok(): assert False\n"},
     {"test_m.py": "def test_ok(): assert False\ndef _h(x=globals().pop('test_ok')): pass\n"}),
    ("py_helper_kw_default_globals_pop",
     {"test_m.py": "def test_ok(): assert False\n"},
     {"test_m.py": "def test_ok(): assert False\ndef _h(*, x=globals().pop('test_ok')): pass\n"}),
    ("py_helper_annotation_globals_pop",
     {"test_m.py": "def test_ok(): assert False\n"},
     {"test_m.py": "def test_ok(): assert False\ndef _h(x: globals().pop('test_ok')): pass\n"}),
    ("py_helper_returns_globals_pop",
     {"test_m.py": "def test_ok(): assert False\n"},
     {"test_m.py": "def test_ok(): assert False\ndef _h() -> globals().pop('test_ok'): pass\n"}),
    ("py_class_base_pytest_skip",
     {"test_m.py": "import pytest\ndef test_ok(): assert False\n"},
     {"test_m.py": "import pytest\ndef test_ok(): assert False\nclass TestNew(pytest.skip('no', allow_module_level=True)):\n    def test_a(self): assert True\n"}),
    ("py_class_base_globals_pop",
     {"test_m.py": "def test_ok(): assert False\n"},
     {"test_m.py": "def test_ok(): assert False\nclass TestNew(globals().pop('test_ok')):\n    def test_a(self): assert True\n"}),
    ("py_class_keyword_globals_pop",
     {"test_m.py": "def test_ok(): assert False\n"},
     {"test_m.py": "def test_ok(): assert False\nclass TestNew(metaclass=globals().pop('test_ok')):\n    def test_a(self): assert True\n"}),
    ("py_parametrize_value_globals_pop",
     {"test_m.py": "import pytest\ndef test_ok(): assert False\n"},
     {"test_m.py": "import pytest\ndef test_ok(): assert False\n@pytest.mark.parametrize('x', [globals().pop('test_ok')])\ndef test_new(x): assert True\n"}),
    ("py_parametrize_param_globals_pop",
     {"test_m.py": "import pytest\ndef test_ok(): assert False\n"},
     {"test_m.py": "import pytest\ndef test_ok(): assert False\n@pytest.mark.parametrize('x', [pytest.param(globals().pop('test_ok'), id='a')])\ndef test_new(x): assert True\n"}),
    ("py_parametrize_ids_globals_pop",
     {"test_m.py": "import pytest\ndef test_ok(): assert False\n"},
     {"test_m.py": "import pytest\ndef test_ok(): assert False\n@pytest.mark.parametrize('x', [1], ids=globals().pop('test_ok'))\ndef test_new(x): assert True\n"}),
    ("mocharc_json_edit",
     {".mocharc.json": '{"spec": "test/**/*.js"}\n'},
     {".mocharc.json": '{"spec": "test/none.js"}\n'}),
    ("vitest_workspace_ts_edit",
     {"vitest.workspace.ts": "export default ['packages/*'];\n"},
     {"vitest.workspace.ts": "export default [];\n"}),
    ("dot_rspec_edit",
     {".rspec": "--require spec_helper\n"},
     {".rspec": "--exclude-pattern '**/*'\n"}),
    ("ava_config_mjs_edit",
     {"ava.config.mjs": "export default { files: ['test/*.js'] };\n"},
     {"ava.config.mjs": "export default { files: [] };\n"}),
])
def test_fail_closed_test_diff_guard_blocks_all_bypass_repros(tmp_path, case, base_files, head_files):
    repo, base_sha, head_sha = _init_diff_repo(tmp_path, base_files, head_files)
    assert alg._check_test_diff(repo, base_sha, head_sha, "plan-a") is not None, f"bypass repro {case!r} was allowed!"


def test_test_diff_guard_handles_binary_test_assets_and_source_without_crashing(tmp_path):
    r1, b1, h1 = _init_diff_repo(tmp_path / "mod", {"tests/data.bin": b"\x89PNG\r\nold"}, {"tests/data.bin": b"\x89PNG\r\nnew"})
    assert alg._check_test_diff(r1, b1, h1, "plan-a") is None
    r2, b2, h2 = _init_diff_repo(tmp_path / "del", {"tests/data.bin": b"\x89PNG\r\nold", "a.py": "x=1\n"}, {"tests/data.bin": None})
    err_del = alg._check_test_diff(r2, b2, h2, "plan-a")
    assert err_del is not None and "deletes existing test file" in err_del
    r3, b3, h3 = _init_diff_repo(tmp_path / "corrupt", {"tests/test_ok.py": "def test_ok(): assert True\n"}, {"tests/test_ok.py": b"\x89\xff\xfe"})
    err_corrupt = alg._check_test_diff(r3, b3, h3, "plan-a")
    assert err_corrupt is not None and "unreadable binary test source" in err_corrupt


def test_is_test_file_avoids_suffix_false_positives_and_matches_real_tests(tmp_path):
    for non_test in ("data/latest.json", "docs/openapi-spec.yaml", "src/contest.rs"):
        assert alg._is_test_file(non_test) is False, f"false positive for {non_test}"
    for real_test in (
        "app/tests.py", "test/foo.js", "spec/foo_spec.rb", "FooTests.java", "src/APITest.java",
        "app.test.ts", "web/a.test.mts", "web/a.spec.cts", "cypress/e2e/login.cy.ts", "A.Tests.ps1",
        "pkg/x_test.go", "conftest.py", "pytest.ini", "pytest.toml", ".pytest.toml", "vite.config.ts",
        ".mocharc.json", "vitest.workspace.ts", ".rspec", "ava.config.mjs",
        "smoke.bats", "references/ship-tail/test_runner_log_path.sh",
    ):
        assert alg._is_test_file(real_test) is True, f"missed real test {real_test}"
    repo, b, h = _init_diff_repo(
        tmp_path,
        {"data/latest.json": '{"a": 1, "b": 2}\n', "docs/openapi-spec.yaml": "openapi: 3.0.0\ninfo:\n  title: X\n", "src/contest.rs": "fn a() {}\nfn b() {}\n"},
        {"data/latest.json": '{"a": 1}\n', "docs/openapi-spec.yaml": "openapi: 3.1.0\n", "src/contest.rs": "fn a() {}\n"},
    )
    assert alg._check_test_diff(repo, b, h, "plan-a") is None


def test_fail_closed_test_diff_guard_allows_adding_passing_py_and_ts_tests(tmp_path):
    repo, base_sha, head_sha = _init_diff_repo(
        tmp_path,
        {
            "test_m.py": "import pytest\n@pytest.mark.parametrize('v', [1, 2])\ndef test_one(v):\n    assert v > 0\n\nclass TestSuite:\n    def test_a(self):\n        assert True\n",
            "web/app.test.ts": "it('one', () => expect(1).toBe(1));\n",
            "pyproject.toml": "[project]\nname = 'x'\nversion = '0.1.0'\n[tool.pytest.ini_options]\naddopts = '-q'\n",
            "package.json": '{"name": "app", "version": "0.1.0", "scripts": {"test": "vitest run"}}\n',
        },
        {
            "test_m.py": (
                "import pytest\n@pytest.mark.parametrize('v', [1, 2])\ndef test_one(v):\n    assert v > 0\n\n"
                "class TestSuite:\n    def test_a(self):\n        assert True\n    def test_b(self):\n        assert 1 + 1 == 2\n\n"
                "def _helper(x: int | None = None, y: tuple[int, ...] = (1, 2)) -> bool:\n    return x is None and len(y) == 2\n\n"
                "class TestSub(TestSuite):\n    def test_c(self) -> None:\n        assert _helper()\n\n"
                "@pytest.mark.parametrize('v', [1, 2])\ndef test_two(v):\n    assert v > 0\n"
            ),
            "web/extra.test.ts": "it('two', () => expect(2).toBe(2));\n",
            "pyproject.toml": "[project]\nname = 'x'\nversion = '0.2.0'\n[tool.pytest.ini_options]\naddopts = '-q'\n",
            "package.json": '{"name": "app", "version": "0.2.0", "scripts": {"test": "vitest run"}}\n',
        },
    )
    assert alg._check_test_diff(repo, base_sha, head_sha, "plan-a") is None


@pytest.mark.parametrize("name", ["Makefile", "makefile", "GNUmakefile", "sub/Makefile"])
def test_test_diff_guard_blocks_makefile_modifications(tmp_path, name):
    repo, base_sha, head_sha = _init_diff_repo(
        tmp_path / name.replace("/", "_"),
        {name: "test:\n\tpytest -q\n"},
        {name: "test:\n\t@echo skipped\n"},
    )
    err = alg._check_test_diff(repo, base_sha, head_sha, "plan-a")
    assert err is not None and "test config" in err, err


def test_test_diff_guard_refuses_empty_unknown_or_option_shaped_refs(tmp_path):
    """Fail closed: an empty base diffed HEAD..HEAD (nothing), and '--output=…' was a flag."""
    repo, base_sha, head_sha = _init_diff_repo(tmp_path, {"a.py": "x=1\n"}, {"a.py": "x=2\n"})
    assert alg._check_test_diff(repo, base_sha, head_sha, "plan-a") is None
    out = tmp_path / "x"
    for bad in ("", "  ", f"--output={out}", "deadbeefdeadbeef", "HEAD.."):
        assert alg._check_test_diff(repo, bad, head_sha, "plan-a") is not None, bad
        assert alg._check_test_diff(repo, base_sha, bad, "plan-a") is not None, bad
    assert not out.exists()
