"""`--auto` names, before the first dispatch, the declared files it will refuse to commit."""

import auto_policy_paths as app
from test_auto_policy import _init_repo


def test_auto_commit_warning_names_open_sessions_with_refused_files(tmp_path):
    root = _init_repo(tmp_path, "up_front")
    (root / ".claude").mkdir()
    (root / ".claude" / "sensitive-paths.txt").write_text(".github/workflows/*\n")
    manifest = {
        "items": [{"id": "ci", "touches": ".github/workflows/checks.yml, src/a.py"},
                  {"id": "ok", "touches": "src/b.py"}],
        "sessions": [{"id": "s01", "items": ["ok"]}, {"id": "s02", "items": ["ci"]},
                     {"id": "s03", "items": ["ci"]}],
    }
    out = app.auto_commit_warning(manifest, {"s03": "DONE"}, root)
    assert out["auto_commit_refusals"] == {"s02": [".github/workflows/checks.yml"]}
    assert app.auto_commit_warning(manifest, {"s02": "DONE", "s03": "DONE"}, root) == {}
