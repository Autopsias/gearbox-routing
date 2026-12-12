# Skills the sync holds back, and why

Every skill here diverges from its Claude source on purpose. The sync reports each one
and refuses to overwrite it. This file is the reason column — a skill held back with no
entry here is an oversight, not a decision.

## Contents

- [Codex editions](#codex-editions) — the mirror is right and the canon is not
- [Reviewed the other way](#reviewed-the-other-way) — canon wins despite divergence
- [Skipped for a different reason](#skipped-for-a-different-reason)
- [How to change a verdict](#how-to-change-a-verdict)

## Codex editions

The renderer moves each protected folder intact to `~/.agents/skills-disabled/`.
It installs the tracked Codex instructions from `skills/<name>/codex/`. These point
to the shared workflow and its current references. Keep the names in `PROTECTED`
so a standalone sync before the first deployment leaves local editions intact.

- `improve-harness`, `myusage-self-assessment` and `routing-retro` use Codex session evidence.
- `voice-personal` uses the current personal profile. `routing-update` uses the vendor’s
  published pages when the Claude API skill is unavailable.
- `ci-orchestrate`, `test-orchestrate`, `code-quality` and `usertestgates` use project
  discovery or the installed Gearbox helpers.
- `clean-my-ai-harness`, `epic-dev-conductor`, `flake-detective`, `ingest`, `nlm-skill`,
  `transcripts-from-voice-memos` and `trust-run` keep the Codex client instructions.
- `review-adversarial-general` remains protected for older installations.

## Reviewed the other way

These diverged too, and the divergence was read line by line and judged pure staleness —
zero Codex-specific content — so they sit in `CANON_WINS` and the sync overwrites them.

| Skill | What the divergence turned out to be |
|---|---|
| `coverage` | Numbered lists and "specialist agents" wording that the Claude source has since rewritten. |
| `epic-dev` | Ralph-loop flags and a STEP 1.5 the Claude source gained after the original import. |

## Skipped for a different reason

Not a divergence at all — the sync never considers these.

| Skill | Reason |
|---|---|
| Dedicated Codex ports | `gearbox deploy` renders each `skills/*/codex/manifest.toml` into `~/.codex/skills` before this sync. Until that first render, the sync still protects local editions of `ship-tail`, `review` and `commit-orchestrate`. |
| `tdd`, `diagnose`, `write-a-skill`, `grill-me`, `grill-with-docs`, `improve-codebase-architecture`, `setup-matt-pocock-skills`, `ego-browser`, `orca-cli`, `orca-computer-use`, `orchestration` | Installed in `~/.agents` (or `~/.local/share/ego/ego-skills`) and symlinked into `~/.claude`. Those trees are their canon. |
| The thirteen `tier-*` agents | They pin a Claude model and effort for `/plan-execute` dispatch. Codex expresses effort as `-c model_reasoning_effort=`, so a mirror would advertise a tier nothing can dispatch. |

## Renamed on the way in

Codex has no project-over-user precedence: a user-level skill and a project skill
sharing a name are BOTH offered, and the selector picks blind. Where the two do
genuinely different jobs, the sync renames the user-level mirror through `RENAME`.

| Canon name | Mirrored as | Why |
|---|---|---|
| `improve` | `improve-harness` | A vault project's skill of the same name runs a vault retrospective; this one audits the AI harness config. |

Gearbox checkouts also supply `$improve` and `$voice` in `.agents/skills/`.
These shortcuts require explicit selection and pass the request to the enabled long name.
Keep them project-local. your-vault supplies its own `$improve` for vault reviews.
Use the long names outside Gearbox to select the personal workflows.

## How to change a verdict

**A held-back skill should adopt canon.** Read its diff first:

```bash
python3 - <<'PY'
import difflib, pathlib, sys
name = "<name>"
mirror = pathlib.Path.home() / ".agents/skills" / name / "SKILL.md"
canon = pathlib.Path.home() / ".claude/skills" / name / "SKILL.md"
m_lines = mirror.read_text().partition("## Imported Instructions\n")[2].splitlines(True)
c_lines = canon.read_text().splitlines(True)
sys.stdout.writelines(difflib.unified_diff(m_lines, c_lines, fromfile=str(mirror), tofile=str(canon)))
PY
```

If nothing Codex-specific is lost, add the name to `CANON_WINS` in the script, move its
row to *Reviewed the other way* with what the divergence was, and re-run the sync.

**A Codex edition needs to keep diverging permanently.** Add it to `PROTECTED` with a
one-line reason and give it a row above. `PROTECTED` and the automatic guard do the same
job; the list exists so the intent is readable without running anything.

**The adaptation is worth having on both sides.** Then it is not an edition — fix the
Claude source through `~/your-private-harness`, deploy, and re-run the sync so both converge.
