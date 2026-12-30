"""`--auto` names, before the first dispatch, the declared files it will refuse to commit."""

import auto_policy_paths as app
from test_auto_policy import _init_repo


def test_auto_commit_warning_names_open_sessions_with_refused_files(tmp_path):
    root = _init_repo(tmp_path, "up_front")
    manifest = {
        "items": [{"id": "ci", "touches": ".github/workflows/checks.yml, hooks/dispatch.py"},
                  {"id": "cfg", "touches": "settings.json, src/a.py"},
                  {"id": "ok", "touches": "src/b.py"}],
        "sessions": [{"id": "s01", "items": ["ok"]}, {"id": "s02", "items": ["ci"]},
                     {"id": "s03", "items": ["cfg"]}, {"id": "s04", "items": ["cfg"]}],
    }
    # Review-elevated paths (.github/workflows/*, hooks/*) do NOT trigger auto_commit_refusals;
    # only secrets and self-permission/policy files (settings.json) do.
    out = app.auto_commit_warning(manifest, {"s04": "DONE"}, root)
    assert out["auto_commit_refusals"] == {"s03": ["settings.json"]}
    assert app.auto_commit_warning(manifest, {"s03": "DONE", "s04": "DONE"}, root) == {}
