"""One `begin` scans identical content once, and only when it is provably identical (egress_reuse).

A fake gitleaks on PATH counts its runs: it reports a finding for any file that holds `LEAK`, and fails when a
file holds `BOOM`. Run: pytest skills/plan-execute/scripts/test_egress_reuse.py -q
"""
import os
import subprocess
import sys

import pytest

import egress
import egress_reuse

FAKE = """#!{python}
import json, os, sys
open({log!r}, "a").write("x")
found, size = [], 0
for folder, _, files in os.walk(sys.argv[2]):
    for name in files:
        p = os.path.join(folder, name)
        data = open(p, "rb").read()
        size += len(data)
        if b"BOOM" in data:
            sys.exit(1)
        if b"LEAK" in data:
            found.append({{"File": os.path.realpath(p), "RuleID": "fake", "StartLine": 1}})
sys.stderr.write("scanned ~%d bytes\\n" % size)
print(json.dumps(found))
sys.exit(7 if found else 0)
"""


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


@pytest.fixture()
def scans(tmp_path, monkeypatch):
    bin_dir, log = tmp_path / "bin", tmp_path / "calls"
    bin_dir.mkdir()
    exe = bin_dir / "gitleaks"
    exe.write_text(FAKE.format(python=sys.executable, log=str(log)))
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    return lambda: len(log.read_text()) if log.exists() else 0


def _trees(tmp_path, files, n=2, links=()):
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    for rel, text in files.items():
        (main / rel).write_text(text)
    for name, target in links:
        (main / name).symlink_to(target)
    _git(main, "add", "-A")
    _git(main, "commit", "-qm", "one")
    trees = [tmp_path / f"w{i}" for i in range(n)]
    for i, tree in enumerate(trees):
        _git(main, "worktree", "add", "-q", "-b", f"s{i}", str(tree))
    return trees


def _hits(trees, allow=frozenset()):
    reuse = egress_reuse.Reuse()
    return [egress._find_restricted(t, allow, reuse) for t in trees]


def test_five_clean_worktrees_of_one_commit_are_scanned_once(tmp_path, scans):
    trees = _trees(tmp_path, {"a.py": "x = 1\n"}, n=5)
    assert _hits(trees) == [None] * 5
    assert scans() == 1


def test_no_reuse_object_means_every_tree_is_scanned(tmp_path, scans):
    trees = _trees(tmp_path, {"a.py": "x = 1\n"})
    assert [egress._find_restricted(t) for t in trees] == [None, None]
    assert scans() == 2


def _new_commit(tree):
    (tree / "a.py").write_text("x = 2\n")
    _git(tree, "commit", "-qam", "two")


def _edited(tree):
    (tree / "a.py").write_text("x = 'LEAK'\n")


def _untracked(tree):
    (tree / "new.py").write_text("x = 'LEAK'\n")


def _hidden_edit(tree):   # git status stays clean: only the bytes show it
    _git(tree, "update-index", "--assume-unchanged", "a.py")
    (tree / "a.py").write_text("x = 'LEAK'\n")


@pytest.mark.parametrize("change,leak", [(_new_commit, False), (_edited, True), (_untracked, True),
                                         (_hidden_edit, True)])
def test_a_tree_that_differs_is_scanned_again(tmp_path, scans, change, leak):
    trees = _trees(tmp_path, {"a.py": "x = 1\n"})
    change(trees[1])
    first, second = _hits(trees)
    assert first is None and bool(second) is leak
    assert scans() == 2


def test_the_same_dirty_content_is_still_scanned_in_each_tree(tmp_path, scans):
    trees = _trees(tmp_path, {"a.py": "x = 1\n"})
    for tree in trees:
        (tree / "new.py").write_text("y = 1\n")
    assert _hits(trees) == [None, None]
    assert scans() == 2


@pytest.mark.parametrize("text", ["LEAK\n", "BOOM\n"])
def test_a_finding_or_a_scanner_error_is_never_reused(tmp_path, scans, text):
    hits = _hits(_trees(tmp_path, {"a.py": text}))
    assert hits[0] and hits[1], hits
    assert scans() == 2


def test_an_ignored_env_file_in_the_second_tree_is_still_found(tmp_path, scans):
    trees = _trees(tmp_path, {".gitignore": ".env\n"})
    (trees[1] / ".env").write_text("K=1\n")
    first, second = _hits(trees)
    assert first is None and ".env" in second


def test_a_link_to_ignored_content_that_differs_is_scanned_again(tmp_path, scans):
    trees = _trees(tmp_path, {".gitignore": "local.txt\n"}, links=[("cfg", "local.txt")])
    (trees[0] / "local.txt").write_text("fine\n")
    (trees[1] / "local.txt").write_text("LEAK\n")   # both trees clean, same HEAD
    first, second = _hits(trees)
    assert first is None and second
    assert scans() == 2


def test_an_allowlist_entry_for_one_tree_does_not_clear_the_other(tmp_path, scans):
    trees = _trees(tmp_path, {"a.py": "LEAK\n"})
    first, second = _hits(trees, frozenset({str((trees[0] / "a.py").resolve()).lower()}))
    assert first is None and "a.py" in second
    assert scans() == 2


def test_a_changed_scanner_binary_scans_again(tmp_path, scans):
    trees = _trees(tmp_path, {"a.py": "x = 1\n"})
    reuse = egress_reuse.Reuse()
    assert egress._find_restricted(trees[0], reuse=reuse) is None
    exe = tmp_path / "bin" / "gitleaks"
    exe.write_text(exe.read_text() + "# another version\n")
    assert egress._find_restricted(trees[1], reuse=reuse) is None
    assert scans() == 2


@pytest.mark.parametrize("inside", [False, True])
def test_only_an_empty_submodule_folder_keeps_the_reuse(tmp_path, scans, inside):
    trees = _trees(tmp_path, {"a.py": "x = 1\n"})
    for tree in trees:
        head = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        _git(tree, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")
        _git(tree, "commit", "-qm", "sub")
        (tree / "sub").mkdir()
        if inside:
            (tree / "sub" / "f.py").write_text("y = 1\n")
    reuse = egress_reuse.Reuse()
    assert egress._find_restricted(trees[0], reuse=reuse) is None
    first = scans()                                  # one pass for the tree, one for the submodule folder
    assert egress._find_restricted(trees[1], reuse=reuse) is None
    assert scans() == (2 * first if inside else first)


@pytest.mark.parametrize("change, scanned_again", [
    (None, False),
    (lambda folder: (folder / "in" / "f.md").write_text("LEAK\n"), True),
    (lambda folder: (folder / "new.md").write_text("LEAK\n"), True),
], ids=["same", "changed", "added"])
def test_a_link_to_a_folder_is_reused_only_while_the_folder_is_unchanged(tmp_path, scans, change, scanned_again):
    folder = tmp_path / "outside"   # this repository links seven skill folders of `~/.agents`: no key meant no gain
    (folder / "in").mkdir(parents=True)
    (folder / "in" / "f.md").write_text("fine\n")
    trees = _trees(tmp_path, {"a.py": "x = 1\n"}, links=[("skill", folder)])
    reuse = egress_reuse.Reuse()
    assert egress._find_restricted(trees[0], reuse=reuse) is None
    once = scans()
    if change:
        change(folder)
    assert bool(egress._find_restricted(trees[1], reuse=reuse)) == scanned_again
    assert (scans() > once) == scanned_again


def test_a_link_out_of_the_tree_is_reused_only_while_its_target_is_unchanged(tmp_path, scans):
    outside = tmp_path / "outside.txt"
    outside.write_text("fine\n")
    trees = _trees(tmp_path, {"a.py": "x = 1\n"}, n=3, links=[("out", outside)])
    reuse = egress_reuse.Reuse()
    assert [egress._find_restricted(t, reuse=reuse) for t in trees[:2]] == [None, None]
    once = scans()
    outside.write_text("LEAK\n")
    assert egress._find_restricted(trees[2], reuse=reuse)
    assert (once, scans()) == (1, 2)


def test_a_clean_subfolder_does_not_clear_the_whole_tree(tmp_path, scans):
    main = _trees(tmp_path, {"a.py": "x = 1\n"}, n=1)[0]
    (main / "sub").mkdir()
    (main / "sub" / "b.py").write_text("y = 1\n")
    (main / "c.py").write_text("LEAK\n")
    _git(main, "add", "-A")
    _git(main, "commit", "-qm", "two")
    first, second = _hits([main / "sub", main])
    assert first is None and second


def test_a_link_to_a_huge_file_gets_a_full_scan(tmp_path, scans):
    target = tmp_path / "outside"
    target.write_bytes(b"x" * (egress_reuse._LINK_MAX + 1))
    trees = _trees(tmp_path, {"a.py": "x = 1\n"}, links=[("ln", str(target))])
    assert _hits(trees) == [None, None]
    assert scans() == 2


def test_a_file_monitor_of_the_repository_cannot_hide_a_change(tmp_path, scans):
    trees = _trees(tmp_path, {"a.py": "x = 1\n"})
    liar = tmp_path / "monitor"
    liar.write_text("#!/bin/sh\nprintf 'token\\0'\n")   # "nothing changed since the last question"
    liar.chmod(0o755)
    _git(trees[1], "config", "core.fsmonitor", str(liar))
    _git(trees[1], "status")
    _git(trees[1], "status")
    (trees[1] / "a.py").write_text("LEAK\n")
    plain = subprocess.run(["git", "-C", str(trees[1]), "status", "--porcelain"], capture_output=True, text=True, check=True)
    assert plain.stdout == ""   # the control: git believes the monitor
    first, second = _hits(trees)
    assert first is None and second


def test_a_work_tree_setting_cannot_point_the_proof_at_another_folder(tmp_path, scans):
    trees = _trees(tmp_path, {"a.py": "x = 1\n"})
    _git(trees[1], "config", "extensions.worktreeConfig", "true")
    _git(trees[1], "config", "--worktree", "core.worktree", str(trees[0]))
    (trees[1] / "a.py").write_text("LEAK\n")
    first, second = _hits(trees)
    assert first is None and second


def test_a_same_size_change_with_the_old_times_is_seen(tmp_path, scans):
    trees = _trees(tmp_path, {"a.py": "x = 1\n"})
    _git(trees[1], "config", "core.trustctime", "false")
    file = trees[1] / "a.py"
    os.utime(file, ns=(10**18, 10**18))
    _git(trees[1], "update-index", "--refresh")
    file.write_text("LEAK!\n")
    os.utime(file, ns=(10**18, 10**18))
    plain = subprocess.run(["git", "-C", str(trees[1]), "status", "--porcelain"], capture_output=True, text=True, check=True)
    assert plain.stdout == ""   # the control: git believes its index
    first, second = _hits(trees)
    assert first is None and second


def _tree_id(tree):
    return subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True,
                          check=True).stdout.strip()


def test_a_replaced_tree_object_does_not_count_as_the_same_content(tmp_path, scans):
    trees = _trees(tmp_path, {"a.py": "x = 1\n"})
    reuse = egress_reuse.Reuse()
    assert egress._find_restricted(trees[0], reuse=reuse) is None   # first: a replacement holds for every worktree
    old = _tree_id(trees[1])
    (trees[1] / "a.py").write_text("LEAK\n")
    _git(trees[1], "commit", "-qam", "two")
    new = _tree_id(trees[1])
    _git(trees[1], "reset", "-q", "--soft", "HEAD~1")
    _git(trees[1], "replace", old, new)
    plain = subprocess.run(["git", "-C", str(trees[1]), "status", "--porcelain"], capture_output=True, text=True, check=True)
    assert plain.stdout == ""   # the control: git reads the replacement
    assert egress._find_restricted(trees[1], reuse=reuse)


@pytest.mark.parametrize("first", [0, 1], ids=["added-by-force", "taken-out-of-the-index"])
def test_an_index_that_names_other_files_gets_its_own_scan(tmp_path, scans, first):
    files = {"a.py": "x = 1\n", ".gitignore": "local.txt\n"}
    trees = _trees(tmp_path, files)
    for tree in trees[first:] if first == 0 else trees:
        (tree / "local.txt").write_text("LEAK\n")
    if first == 0:
        _git(trees[1], "add", "-f", "local.txt")
        (trees[0] / "local.txt").unlink()
    else:
        for tree in trees:
            _git(tree, "add", "-f", "local.txt")
        _git(trees[0], "commit", "-qm", "two")
        _git(trees[1], "reset", "-q", "--hard", "s0")
        _git(trees[0], "rm", "-q", "--cached", "local.txt")
    one, two = _hits(trees)
    assert one is None and two
