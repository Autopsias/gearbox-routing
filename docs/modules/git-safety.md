# Git safety guard

Stops Claude Code from running a git command that throws away your uncommitted work.
It acts on `git reset --hard`, `git checkout .`, `git restore .` and `git clean -f`, and
only when a file that git tracks has changes. A rule file also tells agents how to handle
stashes and deletes.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module git-safety
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | Any with `git` and `python3` |
| **Needs** | Nothing |

## Use it

You do nothing. When Claude tries to discard work, the command does not run, and Claude
gets this answer:

```text
BLOCKED: `git reset --hard` would discard 1 tracked modification(s) in ~/code/acorn-shop.

Unstaged edits are not in git's object database. Once discarded they are
gone — `git fsck` cannot recover them. A command like this has destroyed
uncommitted work that the session did not create.

At risk:
   M README.md

Do one of these instead:
  1. Scope it to your own paths:   git checkout -- <the paths you changed>
  2. Undo one operation properly:  git revert --abort  /  git merge --abort
  3. Keep the work first:          git switch -c wip/<name> && git commit -am wip
  4. Genuinely intend the discard: re-run with GEARBOX_ALLOW_DIRTY_RESET=1
```

To allow one reset on purpose, start the command with `GEARBOX_ALLOW_DIRTY_RESET=1`.

## Cautions

- **It is a seat belt, not a security boundary.** It reads the text of the command. A command
  built from variables, an alias or a script gets past it.
- **It does not protect new files that git does not track yet.** When only such files are
  there, `git clean -f` runs and deletes them.
- **When the guard itself fails, git commands are refused.** The message says
  `the guard itself failed, not the command`, and you can try again. If `python3` is gone,
  each command with `git` in its text stays refused until you repair `python3` or remove
  the entry from `settings.json`.
- **When the guard file is missing, commands run as usual.**

## Install

`./install-module git-safety` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/hooks ~/.claude/rules
cp harness/hooks/git-tree-guard.py ~/.claude/hooks/
cp harness/rules/git-safety.md ~/.claude/rules/
mkdir -p ~/.claude/docs && cp harness/docs/reference_git_safety_playbook.md ~/.claude/docs/   # optional: the worked patterns the rule points to
```

Add this entry to the matching list under `"hooks"` in `~/.claude/settings.json`, and keep
your own entries:

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "p=\"$HOME/.claude/hooks/git-tree-guard.py\"; [ -f \"$p\" ] || exit 0; f(){ echo \"git-tree-guard: $p failed ($1) - the guard itself failed, not the command. Refusing this Bash call; the same command can be tried again.\" >&2; exit 2; }; in=$(cat) || f read; t=$(printf '%s' \"$in\" | LC_ALL=C tr -d '\\042\\047\\134') || f strip; [ -z \"$in\" ] || [ -n \"$t\" ] || f strip; case \"$t\" in *[gG][iI][tT]*) ;; *) case \"$in\" in *'\\u'*) ;; *) exit 0;; esac;; esac; { printf '%s %s %s start\\n' \"$(date +%s)\" \"${p##*/}\" $$ >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; printf '%s' \"$in\" | python3 \"$p\"; s=$?; { printf '%s %s %s end %s\\n' \"$(date +%s)\" \"${p##*/}\" $$ $s >> \"$HOME/.gearbox-state/hook-timing.log\"; } 2>/dev/null; [ $s -eq 0 ] && exit 0; [ $s -eq 2 ] && exit 2; f \"exit $s\"", "timeout": 60, "onFailure": "block"}]}
    ]
  }
}
```

</details>

## Check it works

1. Start a new session in a repo that has an uncommitted change.
2. Ask Claude to run `git reset --hard`.
3. The command is refused with the `BLOCKED` message above.

In a clean repo the same command runs.

## Remove

```bash
rm ~/.claude/hooks/git-tree-guard.py ~/.claude/rules/git-safety.md
```

Run `./install-module --remove git-safety` to take the `PreToolUse` entry out of `settings.json`.

## Files

- `harness/hooks/git-tree-guard.py`: the hook. It runs before each Bash command and blocks
  only when `git status` shows changed tracked files.
- `harness/rules/git-safety.md`: rules that Claude reads in every session:
  - no `git stash` without a way to clean it up
  - no delete of a file it did not create without your confirmation. A delete with a saved
    copy needs only a normal yes
  - read `origin/main` before it answers a question about the code
  - bring your checkout up to date after a merge
  - never hide the output of `git commit`, because a hook can refuse the commit while the
    rest of the command continues
- `harness/docs/reference_git_safety_playbook.md` (optional): worked examples for these rules.
