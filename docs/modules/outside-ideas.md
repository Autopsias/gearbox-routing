# Outside-idea triage (`/worth-adopting`, `/jev-fit-scan`)

Tells you which ideas from an article, video, post or repo are worth adding to your own
repo. `/worth-adopting` gives each idea a verdict: ADOPT, TRIAL, PARK or DROP.
`/jev-fit-scan` finds places in your repo where TypeSafe's Jev, a model that only returns
verdicts, can replace a model call.

In your copy of Gearbox ([how to get it](../GETTING-STARTED.md#1-get-gearbox)):

```bash
./install-module outside-ideas
```

| | |
|---|---|
| **Status** | `worth-adopting`: stable. `jev-fit-scan`: niche, useful only if you consider that vendor. |
| **Platform** | Any with `python3`, `git` and web access |
| **Needs** | A web fetch tool for URLs. `/worth-adopting` needs a repo with `origin/main`, and `yt-dlp` and `ffmpeg` for videos. `jev-fit-scan --deep` needs Claude Code's Workflow tool, `gh` and `curl`. |

## Use it

| You say | What happens |
|---|---|
| `/worth-adopting <URL>`, or "is this worth adopting" with a link or pasted text | It reads the whole source and searches your repo for each idea. You get a short answer, a report and, when there is something to decide, at most three options. |
| `/worth-adopting <URL> --repo <path>` | The same, judged against another repo. |
| `/jev-fit-scan` | It reads the current Jev docs and your repo. It reports where Jev fits, or that it fits nowhere. |

Neither command builds the changes that it proposes.

## Cautions

- **`/worth-adopting` writes to your repo and opens a pull request.** It works in a new
  worktree from `origin/main`. After you answer, it opens one pull request with the report
  and the ledger row, under `docs/worth-adopting/`. It also saves a preview in `~/Downloads/`.
- **A large repo turns on the deep scan of `/jev-fit-scan`.** It happens over 90 candidate
  places and starts parallel agents. Pass `--no-deep` to stop that. Those agents read web
  pages, so keep permission prompts on.
- **An X link goes to a third party.** `x_source.py` asks `api.fxtwitter.com` for the post.
- **The skill files name a placeholder repo, `~/your-private-harness`.** Name your target
  repo, or pass `--repo <path>`.
- **A second opinion from another vendor is optional.** It needs [Council](council.md) with
  `council_auto_policy` set to `enabled: true`. Without them it is skipped.
- **`/jev-fit-scan` sends no repo content to TypeSafe or a search engine.** Only you can
  start it.
- **The stored copy of the Jev docs goes stale.** The scan reads the live docs, and marks
  each fact that it could not check.

## Install

`./install-module outside-ideas` does the whole install.

<details>
<summary>Install by hand</summary>

```bash
mkdir -p ~/.claude/skills
cp -R harness/skills/worth-adopting harness/skills/jev-fit-scan ~/.claude/skills/
rm -r ~/.claude/skills/jev-fit-scan/evals     # optional: test fixtures
```

</details>

## Check it works

```bash
python3 ~/.claude/skills/jev-fit-scan/scripts/jev_docs.py --self-test
```

It prints `self-test ok`. For the other skill, type `/worth-adopting <a blog post URL>`:
you get one verdict for each idea, or "nothing here".

## Remove

```bash
rm -r ~/.claude/skills/worth-adopting ~/.claude/skills/jev-fit-scan
```

## Files

- `harness/skills/worth-adopting/`: a 7-step checklist, a report template and the ledger (the list of sources you judged before).
  - `scripts/wa_ledger.py` reads and writes the ledger.
  - `scripts/x_source.py` saves one X post as text, with pictures.
  - `scripts/youtube_source.py` saves a YouTube video's captions and screen changes.
- `harness/skills/jev-fit-scan/`: the scan, the fit rules, a dated copy of the vendor docs and the scripts (`jev_docs.py`, `scan_sites.py`, `site_signals.py`, `deep_scan.workflow.js`). Its `evals/` folder holds test data only.
