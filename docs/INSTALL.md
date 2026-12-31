# Install, update and remove

Gearbox has two halves. You can use one without the other.

| Half | What it is | Install it with |
|---|---|---|
| **Routing policy** | The file that says which model and effort each kind of task gets, and the scripts that check it | `./install.sh` |
| **Modules** | Skills, commands, subagents and hooks for Claude Code. Each has [a card](MODULES.md) | `./install-module <name>` |

New here? [Get started](GETTING-STARTED.md) does both in 10 minutes. This page has every
option.

- [Before you start](#before-you-start)
- [Install the routing policy](#install-the-routing-policy)
- [Change the provider](#change-the-provider)
- [Update the routing policy](#update-the-routing-policy)
- [Remove the routing policy](#remove-the-routing-policy)
- [Modules](#modules): [the steps for one module](#the-steps-for-one-module)

## Before you start

You need `bash`, `git` and Python 3, on macOS or Linux. The status line and a few modules
also need `jq`. The scripts use only the Python standard library.

Both installers save a copy of a file before they change it. To save the main files of Claude Code
yourself:

```bash
mkdir -p ~/claude-backup
cp -Rp ~/.claude/{CLAUDE.md,settings.json,skills,agents,commands,hooks,scripts,rules} \
    ~/claude-backup/
ls ~/claude-backup
```

`No such file or directory` is normal for a part that you do not have. The last line shows what
the copy holds.

## Install the routing policy

### 1. Try it in a scratch folder

Without `--target-home`, the installer makes a new folder and leaves your real setup alone:

```bash
git clone https://github.com/Autopsias/gearbox-routing.git
cd gearbox-routing
./install.sh --accept-example-profile
```

The end of the output says if it worked:

```text
install.sh summary
  platform:         claude (CLAUDE.md)
  target home:      /path/to/gearbox-routing/gearbox-install-20261230082043
  active_provider:  anthropic
  files copied:     134
  files backed up:  0
  guard:            PASS
```

`guard: PASS` means that the routing block and the policy file agree.

### 2. Install it for real

Your real setup needs two more flags: `--target-home` names the folder, and
`--i-understand-this-mutates-live-home` says that you want the change. Use the command for your
agent.

**Claude Code**

```bash
./install.sh --platform claude --target-home "$HOME/.claude" \
  --i-understand-this-mutates-live-home --accept-example-profile
```

**OpenAI Codex**

```bash
./install.sh --platform codex --target-home "$HOME/.codex" \
  --i-understand-this-mutates-live-home --accept-example-profile
```

**Google Antigravity**

```bash
./install.sh --platform antigravity --target-home "$HOME/.gemini/config" \
  --i-understand-this-mutates-live-home --accept-example-profile
```

Your `CLAUDE.md` or `AGENTS.md` keeps its text. The installer adds one block, between
`<!-- BEGIN ROUTING -->` and `<!-- END ROUTING -->`. Then start a new session.

### What it installs

| In the target folder | What it is |
|---|---|
| `claude/model-routing.yaml` | The routing policy |
| `claude/model-routing.digest.md` | The template of the routing block |
| `claude/scripts/` | The check, the resolver and the renderer |
| `claude/evals/`, `claude/fixtures/` | Test data, and an empty list for wrong routes |
| `skills/` | Four skills: `/routing-update`, `/routing-retro`, `/repo-review`, `/rust-migration-review` |
| `CLAUDE.md` or `AGENTS.md` | Gets the routing block |

A changed file gets a copy, `<file>.bak-<date and time>`. A second run with the same flags
changes nothing.

### Options

| Flag | Use it to |
|---|---|
| `--platform NAME` | Choose `claude` (default), `codex` or `antigravity`. This also sets the rules file and the default provider |
| `--target-home DIR` | Choose the folder. `--claude-home DIR` is the same |
| `--provider NAME` | Choose `anthropic`, `openai`, `gemini` or `zai`. See [Providers](PROVIDERS.md) |
| `--accept-example-profile` | Say that you know that the model names and prices are dated examples |
| `--profile FILE` | Install your own policy file in place of the example |
| `--force` | Replace a policy file that the installer keeps by default: one with a higher version, or one without the word `EXAMPLE` in it |
| `--i-understand-this-mutates-live-home` | Allow a real home: `~/.claude`, `~/.codex`, `~/.gemini` or `~/.gemini/config` |
| `--uninstall` | [Remove the routing policy](#remove-the-routing-policy) |

**Exit codes of `install.sh`**

| Code | What it means |
|---|---|
| `0` | Installed, and the check passed |
| `1` | Installed, but the check found a difference |
| `2` | Refused before the first change, or a tool failed. After a failed tool, `--uninstall` takes back what was written |

### Check it later

Run these in the target folder, for example `~/.claude`:

```bash
CLAUDE_HOME="$PWD" SSOT="$PWD/claude/model-routing.yaml" bash \
    claude/scripts/verify-routing.sh --full
python3 claude/scripts/resolve_route.py
```

The first ends with `PASS: verify-routing.sh clean`. The second prints a sample route for
each provider.

## Change the provider

**If you use the example policy:** run `install.sh` again with the same flags and the new
`--provider`.

**If you changed the policy yourself:** do not run `install.sh` again. It replaces an example
that you edited, after it saves a copy. It keeps only a file with a higher version, or one
without the word `EXAMPLE`. Do this in the target folder:

1. Set `active_provider:` in `claude/model-routing.yaml`. This is the only line to change.
2. Write the routing block again:

   ```bash
   python3 claude/scripts/render-routing-digest.py --repo-dir "$PWD" \
     --yaml "$PWD/claude/model-routing.yaml" \
     --source "$PWD/claude/model-routing.digest.md"
   ```

3. Run the [check](#check-it-later). It fails if the new provider has no model for a class.

## Update the routing policy

Do this in your copy of Gearbox, the folder `gearbox-routing`. See first what an update does,
without a change to your files:

```bash
python3 scripts/update.py
```

Then get the newest version and update each routing install that it lists:

```bash
python3 scripts/update.py --apply --i-understand-this-mutates-live-home
```

- It keeps your policy and your provider. Changed files get a copy first.
- It finds Claude Code, Codex, Antigravity, and Claude Code with GLM (`~/.claude-glm`) in their
  usual folders. For another folder, run `install.sh` again with your flags.
- Your copy of Gearbox must be on its `master` branch, with no changes of yours. `--offline` uses the files that you have.
- When one install fails, it stops. The installs before it keep their update.

**Modules** do not update with this command. Run `./install-module <name>` again. It replaces
the files and does not add a settings entry twice. Did you edit one of these files? Your copy
is in `~/.claude/gearbox-backups/<time>/`, and the output says so.

## Remove the routing policy

```bash
./install.sh --target-home "$HOME/.claude" --i-understand-this-mutates-live-home --uninstall
```

For Codex or Antigravity, give that folder as `--target-home`.

- Each file that the installer changed goes back to its state before your first install.
- The routing block goes away.
- New files stay. `claude/.gearbox-install-ledger` lists them as `created`, so you can delete
  them. Do not delete whole folders: they can also hold your own files.

A very old install does not have this list, only its `.bak-` copies. Uninstall then uses the
oldest copy of each file. If the routing block is still there after that, delete it by hand.

## Modules

### The steps for one module

1. Choose one: `./install-module --list`, or [the modules page](MODULES.md).
2. Read its card. Install what is under **Needs**, and read **Cautions**.
3. Look first, then install:

   ```bash
   ./install-module --dry-run <name>
   ./install-module <name>
   ```

4. Start a new Claude Code session.
5. Follow the section **Check it works** of the card.

`install-module` copies the files into `~/.claude` and adds the hook entries to
`settings.json`. It keeps your own entries, and it saves a copy of each file that it changes. It writes
only into `~/.claude`, or into the folder that you give with `--claude-home`. When a card has other steps, it prints them, and you run them.

| Option | Use it to |
|---|---|
| `--list` | See all modules |
| `--dry-run` | See the steps, change nothing |
| `--with-optional` | Include the parts that the card marks as optional |
| `--claude-home DIR` | Install into another folder, for example to try a module |
| `--remove` | Take the entries out of `settings.json` and print the delete steps |

### Remove a module

```bash
./install-module --remove <name>
```

It takes the settings out and prints the delete commands. You run those yourself, because some
files belong to two modules, and some steps delete your own data.

### Good to know

- **Install only what you use.** Claude Code reads the name and the description of each
  installed skill and command in each session. That costs a little context each time.
- **Do not copy `harness/settings.json` or `harness/CLAUDE.md.template` over your own files.**
  They hold one person's full setup.
- **Install into `~/.claude`.** Many files look for their parts there.
- **Some skills tell you to run `gearbox deploy`.** That is a tool of the author, and it is
  not here. Skip that step, and change the files in `~/.claude`.
- **To check your setup,** type `/doctor` in Claude Code.

Something failed? [Troubleshooting](TROUBLESHOOTING.md)
