# Open plans in one order (`/plans-tidy`)

Puts the open plans of all your repos in one numbered order, on one local page. With the
[Orca](https://github.com/stablyai/orca) app, it also renames your session tabs with those
numbers.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module plans-tidy
```

| | |
|---|---|
| **Status** | Experimental — has its own tests |
| **Platform** | macOS, Linux |
| **Needs** | The [plan pipeline](plan-pipeline.md) module, `git` and Python 3.11 or newer. Optional: the Orca app. |

A plan here is a folder `_plans/<name>/` that [`/plan-builder`](plan-pipeline.md) wrote.
Plans with the same number can run at the same time. A plan gets a higher number when it
waits for another plan, or when both change the same file.

## Use it

Type `/plans-tidy` when your plans changed.

| You say | What happens |
|---|---|
| `/plans-tidy`, the first time | It asks which folders hold your repos. It shows an order, oldest plan first, and saves it after your yes. |
| `/plans-tidy`, later | It finds where the order, the plan folders and the tabs disagree. It shows each change in one table and writes after your yes. |
| "Which plans are open in all my repos?" | Your agent starts the same steps. |

Your order is in `~/.gearbox-state/dispatch/open-plans-order.json`. This file is yours: change
it when you want. The page is `~/.gearbox-state/dispatch/open-plans.html`.

## Cautions

- **With Orca, each run of the page job renames the tabs that your order file names.** A name
  that you typed by hand on such a tab goes away. Change `label` in the order file instead.
- **The first order leaves out plans with no change for 14 days.** The command lists them.

## Install

`./install-module plans-tidy` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/plans-tidy ~/.claude/skills/
```

</details>

You can set up the order with `/plans-tidy`, or by hand:

1. Type `python3 ~/.claude/skills/plans-tidy/scripts/plans_scan.py --init ~/code`, with the
   folder that holds your repos. It shows an order and writes nothing.
2. Type the same command with `--write` at the end. It saves the order.
3. Type `python3 ~/.claude/skills/plans-tidy/scripts/open_plans_page.py`, then open the page.

Optional: to write the page every 5 minutes, add this line with `crontab -e`. Put the path that
`command -v python3` prints at the place of `<python3>`.

```text
*/5 * * * * <python3> ~/.claude/skills/plans-tidy/scripts/open_plans_page.py
```

## Check it works

```bash
python3 ~/.claude/skills/plans-tidy/scripts/open_plans_page.py
```

It prints one line with each plan number and its state, for example `#1=harden #2=run`. A new
plan shows `harden`: run `/plan-harden` on it before you start it.

## Remove

```bash
rm -r ~/.claude/skills/plans-tidy
```

Delete the line in `crontab -e` if you added it. Your order file stays in
`~/.gearbox-state/dispatch/`.

## Files

- `harness/skills/plans-tidy/SKILL.md`: the steps of `/plans-tidy`.
- `harness/skills/plans-tidy/scripts/plans_scan.py`: finds your plans and what is wrong in the
  order. It changes nothing without `--write`.
- `harness/skills/plans-tidy/scripts/open_plans_page.py`: writes the page and renames the tabs.
