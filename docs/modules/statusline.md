# Status line

Shows your rate limits, context use, prompt cache and model at the bottom of Claude Code.
You see how much room is left before you hit a limit.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module statusline
```

| | |
|---|---|
| **Status** | Stable |
| **Platform** | `bash` on macOS or Linux |
| **Needs** | `jq`. Rate limits show only on Pro and Max plans. |

## Use it

You do nothing. The status line has two rows. Row 1 looks like this:

```text
5h:12% (2h26m) 7d:31% (6d7h) | Ctx:18% | Cache:94% warm
```

Row 2 looks like this:

```text
[discount codes] Sonnet 5.6 (medium) | acorn-shop
```

| Field | What it means |
|---|---|
| `5h:12% (2h26m)` | Share of your 5-hour limit used, and the time until it resets |
| `7d:31% (6d7h)` | Share of your 7-day limit used, and the time until it resets |
| `Ctx:18%` | Share of the context window used |
| `Cache:94%` | Cache hit ratio of the main conversation (Claude Code 2.1.251 or newer) |
| `warm` / `cold` | `cold` means the cached part has expired |
| `[discount codes]` | Session name, when it has one |
| `Sonnet 5.6 (medium)` | Model and effort level |
| `acorn-shop` | Current folder |
| `miss:<cause>` | Likely cause of the last cache miss, shortened (Claude Code 2.1.260 or newer) |

A field with no data does not show. Rate limits appear after the first reply of a session.

## Cautions

- **It replaces any status line you have now.**
- **It writes one small file for each session** under `~/.gearbox-state/routing/nudge/live/`, with the model and effort. To stop this, write `off` into `~/.gearbox-state/routing/nudge/mode`.

## Install

`./install-module statusline` does the whole install. It backs up `settings.json` first.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/scripts
cp harness/scripts/statusline.sh ~/.claude/scripts/
```

Set this key in `~/.claude/settings.json`:

```json
{
  "statusLine": {"type": "command", "command": "bash ~/.claude/scripts/statusline.sh"}
}
```

</details>

## Check it works

Start a new session. You see the two rows at the bottom.

## Remove

Run `./install-module --remove statusline`, then `rm ~/.claude/scripts/statusline.sh`.

## Files

- `harness/scripts/statusline.sh`: reads the data that Claude Code sends to a status line command. It uses no network.
