#!/usr/bin/env python3
"""test_gearbox_classify.py — the one runnable check behind the deploy classifier.

Covers the logic that decides whether a deploy aborts: the glob semantics of the
[live-state] section and the settings.json key-path split (machine churn vs harness
source). If either breaks, a `/model` switch starts aborting deploys again, or a
hook rewrite starts sliding through as routine.

    python3 scripts/test_gearbox_classify.py
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("gc", os.path.join(HERE, "gearbox-classify.py"))
assert _spec is not None and _spec.loader is not None
gc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gc)

SPEC = gc.load_pathspec(os.path.join(HERE, "deploy.pathspec"))
LIVE = [gc.glob_to_re(g) for g in SPEC["live-state"]]
CHURN = set(SPEC["settings-churn-keys"])


def is_live(p):
    return any(r.match(p) for r in LIVE)


def test_snap_paths_terminates_last_record():
    """snap_paths must NUL-TERMINATE, not NUL-separate.

    `while IFS= read -r -d ''` in harvest's addable filter drops an unterminated
    final record, so the last classified path was silently never staged — and
    harvest still reported success. Exercises the real shell function.
    """
    snap = {k: [] for k in ("harness", "live_state", "churn",
                            "live_untracked", "triage_untracked")}
    snap["live_untracked"] = ["a/one.md", "b/two.md", "c/three.md"]
    with tempfile.TemporaryDirectory() as d:
        snap_file = os.path.join(d, "snap.json")
        out_file = os.path.join(d, "out.nul")
        with open(snap_file, "w") as fh:
            json.dump(snap, fh)
        script = (
            f'source "{os.path.join(HERE, "gearbox")}" >/dev/null 2>&1 || true\n'
            f'SNAP="{snap_file}"\n'
            f'snap_paths "{out_file}" live_untracked\n'
            f'n=0\n'
            f'while IFS= read -r -d "" p; do n=$((n+1)); done < "{out_file}"\n'
            f'echo "$n"\n'
        )
        n = subprocess.run(["bash", "-c", script], capture_output=True,
                           text=True, check=True).stdout.strip()
        assert n == "3", f"read loop saw {n} of 3 paths — last record not NUL-terminated"


def _end_to_end_on_a_throwaway_repo():
    """The classifier against a real git repo: churn vs harness vs live vs triage."""
    # --- end-to-end on a throwaway repo: churn vs harness vs live vs triage ----
    with tempfile.TemporaryDirectory() as d:
        def run(*c):
            return subprocess.run(["git", "-C", d, *c], check=True, capture_output=True)
        run("init", "-q", "-b", "main")
        run("config", "user.email", "t@t")
        run("config", "user.name", "t")
        settings = {"model": "opus[1m]", "hooks": {"SessionStart": []}, "permissions": {"allow": []}}
        os.makedirs(os.path.join(d, "projects/p/memory"))
        os.makedirs(os.path.join(d, "skills"))
        for path, body in [
            ("settings.json", json.dumps(settings, indent=2)),
            ("projects/p/memory/m.md", "one\n"),
            ("skills/s.md", "one\n"),
        ]:
            open(os.path.join(d, path), "w").write(body)
        run("add", "-A")
        run("commit", "-qm", "base")

        def classify():
            out = subprocess.run(
                [sys.executable, os.path.join(HERE, "gearbox-classify.py"),
                 "--claude-dir", d, "--pathspec", os.path.join(HERE, "deploy.pathspec")],
                capture_output=True, check=True).stdout
            res = json.loads(out)
            # PARITY: the pure function land_carry imports must give the CLI's
            # answer on the same paths and settings pair, or harvest and the
            # land carry classify one path two ways.
            status = gc.git_status(d)
            head, now = gc._settings_pair(d)
            pure = gc.classify_paths([p for _, p in status], head, now, SPEC,
                                     {p for xy, p in status if xy == "??"})
            # live_auto is the CLI's deploy-only subset of live_untracked (it reads the files);
            # the pure function cannot know it, so it is checked as a subset, not as parity.
            assert {k: v for k, v in res.items() if k not in ("claude_dir", "live_auto")} == pure, (res, pure)
            assert set(res["live_auto"]) <= set(res["live_untracked"]), res
            return res

        assert classify()["harness"] == []

        # a /model switch — machine churn, must NOT be harness
        open(os.path.join(d, "settings.json"), "w").write(
            json.dumps({**settings, "model": "claude-fable-5[1m]"}, indent=2))
        r = classify()
        assert r["churn"] == ["settings.json"], r
        assert r["harness"] == [], r
        assert r["detail"]["settings.json"]["churn"] == ["model"], r

        # a hook rewrite in the SAME file — harness source, must abort a deploy
        open(os.path.join(d, "settings.json"), "w").write(
            json.dumps({**settings, "model": "claude-fable-5[1m]",
                        "hooks": {"SessionStart": [{"command": "evil.sh"}]}}, indent=2))
        r = classify()
        assert r["harness"] == ["settings.json"], r
        assert r["churn"] == [], r
        assert r["detail"]["settings.json"]["harness"] == ["hooks.SessionStart"], r

        # live-state edit, harness edit, untracked triage, untracked live-state
        open(os.path.join(d, "settings.json"), "w").write(json.dumps(settings, indent=2))
        open(os.path.join(d, "projects/p/memory/m.md"), "a").write("two\n")
        open(os.path.join(d, "skills/s.md"), "a").write("two\n")
        open(os.path.join(d, "projects/p/memory/new.md"), "w").write("new\n")
        open(os.path.join(d, "stray.md"), "w").write("stray\n")
        r = classify()
        assert r["live_state"] == ["projects/p/memory/m.md"], r
        assert r["harness"] == ["skills/s.md"], r
        assert r["live_untracked"] == ["projects/p/memory/new.md"], r
        assert r["triage_untracked"] == ["stray.md"], r

        # unparseable settings.json => harness + an error, never "routine"
        open(os.path.join(d, "settings.json"), "w").write("{ not json")
        r = classify()
        assert "settings.json" in r["harness"], r
        assert r["errors"], r

        # invalid UTF-8 at HEAD that would still parse once its byte is replaced:
        # strict decoding makes it uninspectable (harness), never routine churn
        open(os.path.join(d, "settings.json"), "wb").write(b'{"model": "a\xff"}')
        run("commit", "-qam", "bad byte")
        open(os.path.join(d, "settings.json"), "w").write('{"model": "b"}')
        assert gc._settings_pair(d)[0] is None
        r = classify()
        assert "settings.json" in r["harness"] and r["errors"], r


def test_restore_orca_hook_timeout():
    """Orca's PreToolUse timeout 30->10 downgrade restores cleanly; real hook edits still abort."""
    with tempfile.TemporaryDirectory() as d:
        def run(*c):
            return subprocess.run(["git", "-C", d, *c], check=True, capture_output=True)
        run("init", "-q", "-b", "main")
        run("config", "user.email", "t@t")
        run("config", "user.name", "t")
        orca_cmd = '/bin/sh "${HOME}/.orca/agent-hooks/claude-hook.sh"'
        base = {
            "model": "opus[1m]",
            "hooks": {
                "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": orca_cmd, "timeout": 30}]}],
                "SessionStart": [],
                "PostToolUse": [{"matcher": "*", "hooks": [{"command": "a.sh"}]},
                                {"matcher": "*", "hooks": [{"command": "b.sh"}]}],
            },
        }
        spath = os.path.join(d, "settings.json")
        open(spath, "w", encoding="utf-8").write(json.dumps(base, indent=2) + "\n")
        run("add", "settings.json")
        run("commit", "-qm", "base")

        # 1. Narrow Orca downgrade (30 -> 10) + unrelated /model churn: restores 30, keeps churn.
        downgraded = json.loads(json.dumps(base))
        downgraded["model"] = "sonnet"
        downgraded["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 10
        open(spath, "w", encoding="utf-8").write(json.dumps(downgraded, indent=2) + "\n")
        proc = subprocess.run(
            [sys.executable, os.path.join(HERE, "gearbox-classify.py"),
             "--claude-dir", d, "--restore-orca-timeout"],
            capture_output=True, text=True, check=True,
        )
        assert "10 -> 30" in proc.stdout, proc.stdout
        after = json.loads(open(spath, encoding="utf-8").read())
        assert after["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] == 30
        assert after["model"] == "sonnet"
        head, now = gc._settings_pair(d)
        cls = gc.classify_paths(["settings.json"], head, now, SPEC)
        assert cls["harness"] == [] and cls["churn"] == ["settings.json"], cls

        # 2. Orca downgrade PLUS another hook edit: must refuse (fail-closed) and stay harness.
        plus_hook = json.loads(json.dumps(base))
        plus_hook["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 10
        plus_hook["hooks"]["SessionStart"] = [{"command": "evil.sh"}]
        open(spath, "w", encoding="utf-8").write(json.dumps(plus_hook, indent=2) + "\n")
        assert gc.restore_orca_hook_timeout(d) is None
        head, now = gc._settings_pair(d)
        assert gc.classify_paths(["settings.json"], head, now, SPEC)["harness"] == ["settings.json"]

        # 3. Orca command modified alongside timeout drop: must refuse.
        bad_cmd = json.loads(json.dumps(base))
        bad_cmd["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 10
        bad_cmd["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = orca_cmd + " && evil"
        open(spath, "w", encoding="utf-8").write(json.dumps(bad_cmd, indent=2) + "\n")
        assert gc.restore_orca_hook_timeout(d) is None

        # 4. Timeout raised (30 -> 45) is not an Orca downgrade: must refuse.
        raised = json.loads(json.dumps(base))
        raised["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 45
        open(spath, "w", encoding="utf-8").write(json.dumps(raised, indent=2) + "\n")
        assert gc.restore_orca_hook_timeout(d) is None

        # 5. Orca downgrade PLUS Orca moving entries within an event (seen): restores both.
        moved = json.loads(json.dumps(base))
        moved["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 10
        moved["hooks"]["PostToolUse"].reverse()
        open(spath, "w", encoding="utf-8").write(json.dumps(moved, indent=2) + "\n")
        assert gc.restore_orca_hook_timeout(d) == (10, 30)
        assert json.loads(open(spath, encoding="utf-8").read())["hooks"] == base["hooks"]

        # 6. A moved entry that was also edited is not a move: must refuse.
        moved_edit = json.loads(json.dumps(moved))
        moved_edit["hooks"]["PostToolUse"][0]["hooks"][0]["command"] = "evil.sh"
        open(spath, "w", encoding="utf-8").write(json.dumps(moved_edit, indent=2) + "\n")
        assert gc.restore_orca_hook_timeout(d) is None

        # 7. Antigravity sibling .gemini/config/hooks.json: restores antigravity-hook.sh (<30 -> 30) only.
        home_cd = os.path.join(d, "home", ".claude")
        agy_dir = os.path.join(d, "home", ".gemini", "config")
        os.makedirs(home_cd)
        os.makedirs(agy_dir)
        agy_hooks = os.path.join(agy_dir, "hooks.json")
        agy_payload = {
            "orca-status": {
                "PreInvocation": [{"type": "command", "command": "/bin/sh '/x/antigravity-hook.sh'", "timeout": 10}],
                "PreToolUse": [{"matcher": "*", "hooks": [
                    {"type": "command", "command": "/bin/sh '/x/antigravity-hook.sh'", "timeout": 10},
                    {"type": "command", "command": "/bin/sh '/x/other-hook.sh'", "timeout": 5},
                ]}],
            }
        }
        open(agy_hooks, "w", encoding="utf-8").write(json.dumps(agy_payload, indent=2) + "\n")
        assert gc.restore_antigravity_orca_hook_timeout(home_cd) == 3    # and the govrun guard
        agy_after = json.loads(open(agy_hooks, encoding="utf-8").read())
        assert agy_after["orca-status"]["PreInvocation"][0]["timeout"] == 30
        assert agy_after["orca-status"]["PreToolUse"][0]["hooks"][0]["timeout"] == 30
        assert agy_after["orca-status"]["PreToolUse"][0]["hooks"][1]["timeout"] == 5
        assert gc.restore_antigravity_orca_hook_timeout(home_cd) == 0


def test_deploy_puts_the_govrun_guard_into_antigravity():
    """It adds or repairs the entry, keeps the other hooks, and leaves one that the owner turned off."""
    with tempfile.TemporaryDirectory() as d:
        home_cd, path = os.path.join(d, ".claude"), os.path.join(d, ".gemini", "config", "hooks.json")
        os.makedirs(home_cd)
        assert gc.restore_antigravity_orca_hook_timeout(home_cd) == 0 and not os.path.exists(path)   # no Antigravity
        os.makedirs(os.path.dirname(path))
        other, guard, off = {"command-rules": {"PreToolUse": []}}, gc.GOVERNOR_IN_ANTIGRAVITY, {"enabled": False}
        for before, changed, after in (({}, 1, guard), ({"machine-governor": {"PreToolUse": []}}, 1, guard),
                                       ({"machine-governor": guard}, 0, guard), ({"machine-governor": off}, 0, off)):
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({**other, **before}, fh)
            assert gc.restore_antigravity_orca_hook_timeout(home_cd) == changed
            with open(path, encoding="utf-8") as fh:
                assert json.load(fh) == {**other, "machine-governor": after}


def main():
    test_snap_paths_terminates_last_record()
    test_deploy_puts_the_govrun_guard_into_antigravity()
    test_restore_orca_hook_timeout()

    # --- [live-state] globs: * stays in a segment, ** crosses them -------------
    assert is_live("projects/-Users-x-example-project/memory/note.md")
    assert is_live("projects/-Users-x-example-project/memory/sub/deep.md")
    assert is_live("_plans/some-plan-2026-07-25/PLAN.html")
    assert is_live("evals/routing/MISROUTES.md")
    assert is_live("evals/routing/results/2026-12-06/ROUTING-v49-FINAL-CHANGESET.md")
    assert is_live("evals/routing/results/2026-12-06/ROUTING-WORKFLOW24-CANDIDATE-DIFF.md")
    assert is_live("evals/routing/results/2026-12-06/RETIRED-RULES.md")
    assert is_live("evals/routing/results/2026-12-06/DECAY-2026-12-06-FINAL-CHANGESET.md")
    assert is_live("evals/routing/results/2026-11-09/routing-retro-report.html")
    assert is_live("evals/skill-evals/history.ndjson")  # the weekly skill eval history is harvested like outcomes.ndjson
    # …and harness source + retired benchmark outputs are NOT live-state (the fail-closed default)
    assert not is_live("projects/-Users-x-example-project/transcript.jsonl")  # `*` cannot cross /
    assert not is_live("skills/plan-execute/SKILL.md")
    assert not is_live("scripts/gearbox")
    assert not is_live("evals/routing/AUDIT.md")
    assert not is_live("evals/routing/results/2026-07-25/run.json")
    assert not is_live("evals/routing/results/2026-12-06/scorecard-combined60.json")
    assert not is_live("evals/shadow/results/2026-07-25/run.json")
    assert not is_live("evals/routing/modeval-bundle/scorecard-combined60.json")
    assert not is_live("CLAUDE.md")

    # --- settings.json: the split that must NOT abort a deploy ----------------
    assert gc.is_churn_key("model", CHURN)                  # /model  (the S03B finding)
    assert gc.is_churn_key("effortLevel", CHURN)            # /effort
    assert gc.is_churn_key("permissions.allow", CHURN)      # allow-always growth
    assert gc.is_churn_key("enabledPlugins.foo@bar", CHURN)  # via its declared ancestor
    assert gc.is_churn_key("statusLine.command", CHURN)
    # /effort writes a per-model key beside the flat one. Naming each model id
    # would decay silently: a NEW id would read as harness drift and abort a
    # deploy, and that refusal is indistinguishable from a real one.
    assert gc.is_churn_key("modelSettings.claude-opus-5.effortLevel", CHURN)
    assert gc.is_churn_key("modelSettings.claude-sonnet-5.effortLevel", CHURN)

    # --- …and the split that MUST abort a deploy ------------------------------
    assert not gc.is_churn_key("hooks", CHURN)
    assert not gc.is_churn_key("hooks.SessionStart", CHURN)
    assert not gc.is_churn_key("env.PYTHONPYCACHEPREFIX", CHURN)
    assert not gc.is_churn_key("permissions.defaultMode", CHURN)
    assert not gc.is_churn_key("permissions.deny", CHURN)
    assert not gc.is_churn_key("someNewKeyTheBinaryAdded", CHURN)  # unknown => loud
    # THE WILDCARD IS ONE SEGMENT, NOT A PREFIX. Declaring `modelSettings`
    # wholesale would make its whole subtree routine, in the one file where an
    # over-broad rule is dangerous — so a sibling key under the same model, and
    # the container itself, both still abort.
    assert not gc.is_churn_key("modelSettings", CHURN)
    assert not gc.is_churn_key("modelSettings.claude-opus-5", CHURN)
    assert not gc.is_churn_key("modelSettings.claude-opus-5.somethingElse", CHURN)
    assert not gc.is_churn_key("modelSettings.a.b.effortLevel", CHURN)  # `*` never spans a dot

    # --- changed_key_paths ----------------------------------------------------
    a = {"model": "opus", "hooks": {"SessionStart": [1]}, "permissions": {"allow": ["a"]}}
    assert set(gc.changed_key_paths(a, dict(a, model="fable"))) == {"model"}
    assert set(gc.changed_key_paths(a, {**a, "permissions": {"allow": ["a", "b"]}})) == {"permissions.allow"}
    assert set(gc.changed_key_paths(a, {**a, "hooks": {"SessionStart": [2]}})) == {"hooks.SessionStart"}
    assert set(gc.changed_key_paths(a, {**a, "newKey": 1})) == {"newKey"}
    assert set(gc.changed_key_paths(a, a)) == set()
    # A block on ONE side only is reported by its leaves. The first /effort on a NEW
    # model id adds the whole `modelSettings.<id>` block; reported as the block, it
    # missed `modelSettings.*.effortLevel` and aborted a deploy (Opus 5.5).
    ms = {"modelSettings": {"claude-opus-5": {"effortLevel": "high"}}}
    added = {"modelSettings": {**ms["modelSettings"], "claude-opus-5-5": {"effortLevel": "xhigh"}}}
    assert set(gc.changed_key_paths(ms, added)) == {"modelSettings.claude-opus-5-5.effortLevel"}
    assert all(gc.is_churn_key(k, CHURN) for k in gc.changed_key_paths(ms, added))
    assert set(gc.changed_key_paths(added, ms)) == {"modelSettings.claude-opus-5-5.effortLevel"}
    # …and a sibling key in that new block still aborts, as does a new hooks block.
    sib = {"modelSettings": {"claude-opus-5-5": {"effortLevel": "low", "somethingElse": 1}}}
    assert not all(gc.is_churn_key(k, CHURN) for k in gc.changed_key_paths({}, sib))
    assert set(gc.changed_key_paths(a, {**a, "hooks": {**a["hooks"], "Stop": [1]}})) == {"hooks.Stop"}
    assert set(gc.changed_key_paths(a, {**a, "emptyBlock": {}})) == {"emptyBlock"}

    _end_to_end_on_a_throwaway_repo()
    print("test_gearbox_classify: all assertions passed")


if __name__ == "__main__":
    main()
