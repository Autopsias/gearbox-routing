# Open plans in one order (`/plans-tidy`)

Puts the open plans of all your repos in one numbered order, on one local page. Plans
with the same number can run at the same time. A plan gets a higher number when it waits
for another plan, or when both change the same file. Type `/plans-tidy` when plans
changed: it shows what is wrong in the order and repairs it after your yes.

A plan here is a folder `_plans/<name>/` that [`/plan-builder`](plan-pipeline.md) wrote.

| | |
|---|---|
| **Status** | Optional · experimental — has its own tests |
| **Platform** | macOS, Linux |
| **Needs** | The [plan pipeline](plan-pipeline.md) module, `git` and Python 3.11 or newer. Optional: the [Orca](https://github.com/stablyai/orca) app. With Orca it also gives each session tab its number. |

## What you get

- `harness/skills/plans-tidy/SKILL.md` — the steps of `/plans-tidy`, with one approval before any change.
- `harness/skills/plans-tidy/scripts/plans_scan.py` — finds your plans, and what is wrong in the order. It changes nothing without `--write`.
- `harness/skills/plans-tidy/scripts/open_plans_page.py` — writes the page.

## Install

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/plans-tidy ~/.claude/skills/
```

Set it up once with your own plans:

1. Type `python3 ~/.claude/skills/plans-tidy/scripts/plans_scan.py --init ~/code`, with the
   folder that holds your repos. It shows an order made from the plans that exist, oldest
   first, and writes nothing.
2. Type the same command with `--write` at the end. It saves the order in
   `~/.gearbox-state/dispatch/open-plans-order.json`. This file is yours: change it when you want.
3. Type `python3 ~/.claude/skills/plans-tidy/scripts/open_plans_page.py`, then open
   `~/.gearbox-state/dispatch/open-plans.html`.

Optional: to write the page every 5 minutes, add this line with `crontab -e`. Put the path that
`command -v python3` prints at the place of `<python3>`.

```text
*/5 * * * * <python3> ~/.claude/skills/plans-tidy/scripts/open_plans_page.py
```

## Check it works

```bash
python3 ~/.claude/skills/plans-tidy/scripts/open_plans_page.py
```

It prints one line with each plan number and its state, for example `#1=harden #2=run`. A new plan shows `harden`: run `/plan-harden` on it before you start it.

## Remove

```bash
rm -r ~/.claude/skills/plans-tidy
```

Delete the line in `crontab -e` if you added it. Your order file stays in `~/.gearbox-state/dispatch/`.

## Cautions

- With Orca, each run of the page job renames the session tabs that your order file names. A
  name that you typed by hand on such a tab goes away: change `label` in the order file.
- Plans that did not change for 14 days are not in the first order. The command lists them.
