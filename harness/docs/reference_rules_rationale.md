# Why these rules exist

The rules themselves live in `~/.claude/CLAUDE.md`. Each section below quotes the
first words of the rule it explains.
This file is NOT loaded into base context — read it when you want the evidence
behind a rule, when you are tempted to relax one, or when you are writing a new
one and need the house style for justification.

Each heading quotes the first words of the rule it explains.

## Keep any project-level PostToolUse hook CHEAP

It blocks the loop on every edit, and the cost is invisible except as the session
feeling slow. example-bot's ruff-autoformat hook measures ~184 ms median and earns its
place; full lint passes, test collection and network calls do not.

## Vet every NEW dependency before you add it

Supply-chain attacks ride on abandoned or obscure packages — reuse and stdlib come
first, but when a package is the right rung, only a maintained, popular one is safe
to install. The ponytail ladder decides WHETHER to add a dependency; this rule
decides WHICH one qualifies.

## Communication style — the whole section

These rules govern how you talk to the operator in every project. They are based on the
Federal Plain Language Guidelines and the BLUF ("bottom line up front") briefing
format.

Responses in technical shorthand force rereading and guessing; decisions can only be
made properly when context and reasons are stated simply.

## Every decision gets the briefing format

On 2026-08-22 "commit the work and close the session without its gate" was offered
and chosen, and only then found to have no implementation (gate waivers exist for two
rubber-stamp gate types, and a review gate is neither); the operator chose an outcome
that could not be delivered. Hence: never offer an option you have not verified is
executable.

The who-executes half was added. A `gearbox deploy` was blocked by the
permission classifier, so the card offered three options, the second being "add a
permission rule for `gearbox deploy`". The operator picked it — and the next turn was
not the deploy but "I need you to add it", because a standing rule bars the assistant
from editing its own permission files. The steps then arrived in a third turn, by
which point the operator had taken a different route entirely ("do it yourself I took
out auto mode"). The option was executable; nothing said by whom, or how. An option
the user must perform carries its steps in the card, so choosing it ends the exchange
instead of starting one.

2026-11-22 (squid session c118c901): a card priced a speed fix from a cProfile share ("saves about 40 of the 55 s", labelled as an estimate). The prototype then measured 31.5 s -> 20.1 s median, and an earlier A/B run with both versions at once had read 24 s -> 23 s. Hence the speed-option clause: time a prototype, one version after the other, before the card.

## ALWAYS verify how a tool / MCP / framework / substrate actually behaves

Capabilities, causes, and costs asserted from memory instead of measured have
repeatedly turned out wrong, and the remediation a wrong diagnosis justifies is often
expensive or destructive to undo.

The refusal half was added: three refusals of a plan-state write were read
as "the classifier blocks writes", escalated to the operator four times across two
manual command runs, and the actual cause was the `cd <dir> && python <script>` shape
— the identical command as one absolute-path invocation ran instantly. Two refusals is
a correlation; varying one thing is the experiment.

## When a user reports that something you produced is wrong, missing, or not showing

Claiming something works or is fixed from indirect signals — file greps, cache
reasoning, a health/status proxy — instead of running the real operation has repeatedly
produced false confidence that later had to be walked back.

The proactive half was added after three failures in one session: a browser
diagnosis given without checking which of several Chrome instances answered ("chrome is
both logged in and the javascript shit is active, I've just checked"), a plan dashboard
declared correct from 47 balanced anchor comments while the user could see only 10 of 20
sessions rendered, and — in the retrospective for those two — a verb-extraction check
that returned zero verbs and so emitted 68 false "missing verb" findings.

The eval clause was added (worth-adopting run on pstack, whose hillclimb
playbook builds a harness, "prove its sensitivity, then freeze it", and makes it print
error and work counts). Eight notes record a score that measured the instrument: a usage
limit that errored 53 of 75 runs, an output cap that cut 51 of 77 graded answers, a step
mapping that erased the difference a test consumed, a citation scorer that broke on
parentheses, the DeepSWE public set that could not separate effort levels, the routing
battery v3 pilot that could not separate opus low from medium, example-project nightly rulers, and
a judge that followed prompt order. A sensitivity proof plus the counts would have shown
4 fully and 3 partly. The owner on the routing pilot: "I actually want something that
works and is measurable with efficient costs, that was the objective all along".

## RE-MEASURE every number you are about to state in a final report

Wrong numbers inside a substantially CORRECT report are the most reproducible failure of
a long session, and the hardest to catch — the surrounding claims are right, so nothing
looks wrong. Measured externally (Leonxlnx/unlazy): every skill-run report in
a controlled six-run test carried 1-3 wrong numbers while its substance held. Measured
here: a plan dashboard declared correct from "47 balanced anchor comments" while only 10
of 20 sessions rendered.

The subagent half: a subagent's "149 passed" was seven touched test files,
not the suite; the suite was 766. A subset count and a suite count are textually
identical, so the command is the only thing that distinguishes them — asked for it on the
next dispatch, the number came back correct and named `python3 -m pytest . -q` and its
directory.

The owner-decision half: a draft of the auto mode trust text said Codex was
cleared "to review any content of these projects"; the record said "any your-workspace content". The
commit security review caught it after the deploy, and a second commit and deploy narrowed it.

## ALWAYS end a substantive status report or handoff with a plain-language two-liner

Four times across sessions the user had to ask "in plain language, what do I do next /
what do you need from me that you can't do yourself" — and a task Claude could do (a
one-line script fix) sat on the operator's handoff list across two sessions until the
user pushed back ("bullshit analysis"); it took 30 minutes once simply done.

## NEVER end an eval cycle with narration alone

A wall of narration or a sprawling multi-page dump pushes the synthesis work onto the
user and buries the actual decision they need to make.

## NEVER probe credential stores or enumerate API keys / secrets

Credential probing is never the right tool for a legitimate diagnostic need — service
health, container status, disk, API liveness — which `~/.claude/scripts/prod-status.sh`
already serves read-only.

## ALWAYS apply the 17-criterion skill-quality rubric

Unrubric'd skill authoring reliably re-accumulates the same debt — vague descriptions,
oversized SKILL.md, terminology drift, duplication. The /skill-creator plugin can't embed
the rubric itself, so this rule is the binding.

## NEVER edit your own permission or settings files to widen your access

Self-widening permissions to route around a correct denial defeats the point of the gate
— expanding the command surface must stay a human-gated change, never self-serve.

The gate is his yes, not his keyboard: twice in one session the agent handed
the operator a five-step command list for an edit he had already approved in substance; he
answered "do all steps yourself, auto mode off".

## When a repeated step's cost visibly compounds

2026-08-23, the `example-isolation-plan` run. Sessions s09 and s09b went through roughly
six verify cycles; a measured pass took a median of 597s and a maximum of 1,381s. The operator
asked why the review gate was slow, then had to ask a second time — that time with
profanity about wasted time and tokens. Both asks were reasonable: I had watched every one
of those cycles and never brought him the cost.

When I finally measured it, the answer took two commands: the gate process had been alive
35m30s while its current `claude` child had been alive 5m29s, which means attempt 1 had
silently consumed its full 1800s timeout and been killed without a verdict. The payload
also included 32,993 bytes of the session's own captured probe logs, handed to the reviewer
with an instruction to read each file in full as ADDED code.

Two lessons. The cost was knowable at any point for the price of one `ps` call, so the wait
was never the problem — the silence was. And estimating instead of measuring made it worse:
I told him "roughly two minutes is the deterministic gate", extrapolated from a 41-test
subset, when the real figure reached 520s.

## When another session or agent is waiting on you

Several Claude sessions run against this repo at once, and they block each other for
real reasons — `gearbox deploy` refuses while another session is mid-write in
`~/.claude`. A peer that is blocked on you has no way to learn you finished except
from you.

On 2026-08-23 a peer session sent: "I have subscribed to your idle signal and will
deploy then. If you would rather I hold off longer, say so." The session it wrote to
then finished every write, ran two deploys of its own, and reported to the operator
that "`~/.claude` is quiet again, so the other session can take its turn" — without
ever messaging the peer. The peer waited and ended without deploying. Telling the
operator felt like telling everyone; it told no one who was waiting.

The same complaint had already been made three times in one earlier session, in
plainer words: "proceed but I don't see no update to the other session in the other
session", "we should commit and deploy yes, but again the other live session in this
repo got no update, fix that", and "the other session still got shit".

The mechanism exists and is cheap: `ListAgents` names every addressable peer,
`SendMessage` reaches one. Neither needs the operator's involvement.

## An owner answer that another session passes on needs proof

From 1 to 5 December 2026 one session passed the owner's answers to at least 8 plan sessions. Careful
sessions refused them ("a peer relay is not owner approval"), so the owner typed the same answer again. The
other direction is worse: "the operator approved option 1" named a different delete on production
than the one he had approved. In 30 days, 168 of 729 messages between sessions mentioned an owner decision.

`scripts/owner_word.py` settles it from the transcripts. The `origin.kind: human` mark is not enough: Orca
types agent text into terminals and Claude Code records it as human (4 prompts in the same 30 days). So the
script also needs a question before the answer, and no agent typing into a terminal just before it. Money,
credentials, a public release and a permanent delete stay outside it. Source: METR's report on Anthropic's
agent fleet (worth-adopting ledger), where one relayed rule reached hundreds of agents.

### The coordinator's directions count as the owner's orders

On 2026-12-26 two of three answers that the `/coordinate` session carried were refused, one of them with proof.
The platform text on each peer message says that it is never the owner's approval, and no rule of the owner said
otherwise for the coordinator. On 2026-12-27 the owner ordered: "you need to give messages/directions other
sessions acept dilligently. let's make sure that happens from now on".

A name in a message proves nothing, so `owner_word.py --coordinator <from>` starts from the sender address that
Claude Code stamps, finds the session behind it, and asks if the owner's newest `/coordinate` of the last 24 hours
was typed there. The limits stay: money, credentials, wider permissions, a public release, a permanent delete and
every permission prompt need the owner in that tab. Open sessions read a new `CLAUDE.md` only after `/clear` or
`/compact`, so the script prints the order too. An `agent launch` with a literal prompt that is not the quote no
longer blocks a proof: it opens a new terminal ("Reply OK" in one tab blocked a real "A1" in another).

## ALWAYS write a deliverable for its named audience

Two sessions, same complaint. example-site 2026-10-24, on a guide text: "I still can't
get what we're trying to achieve here, and this is particularly confusing and
meaningless?" your-workspace 2026-10-31, on a 30-slide deck for the technical team and the AWS
support team: "We're talking about gearbox and none of these stakeholders know
gearbox, only I know gearbox." Both artifacts stated the what and skipped the why and
the definitions, because the agent wrote for the one reader who had been in the
conversation. The deck needed a full content round to add "what gearbox is", "what
LiteLLM is" and "why we are doing this" as its opening slides.

## ALWAYS restate the goal before you design

your-workspace 2026-10-31: the brief asked for one harness so gearbox could route tasks across
every Bedrock model. The research found that only Claude speaks the Anthropic request
shape and proposed two harnesses, one for Claude and one for the rest: "in the setup
that you're doing you're separating Claude from the rest so that's not gonna happen."
The bridge (a translator behind one gateway) existed and became the design once the
goal was put back first. example-site 2026-10-18, same shape: "Okay the outputs are much
better but you focused on the wrong problem."

## Before you add a test, extend or parametrize an existing one

Agents add tests faster than they add behaviour, and each added test is cost on
every later run and every later refactor. Measured on the
`skills/repo-health/scripts` suite: 252 of 321 traced test functions ran no
source line that another test did not also run, and the repo held 1,706 mock or
patch lines in 293 test files. Three gearbox parts asked for more tests whatever
the need: the coverage command had fixed percent targets, `epic-code-reviewer` had to
report at least three issues, and `epic-test-expander` had to add edge cases.
All three changed the same day. The rule covers the builders those edits do not
reach. The test-value review of repo-health measures the result.

## After a session opens a pull request it merges when every check is green

Owner decision: 'Always merge when green'. It replaces the older rule 'NEVER auto-merge'. Why: 41 owner messages in 23 sessions said 'merge when green', 'check and merge' or 'merge and release', and 'Merge Without Review' was the top classifier refusal (30). The native `gh pr merge --auto` is barred because it merged at once when checks were optional (memory note gh-auto-merge-merges-at-once-on-optional-checks). `scripts/merge_when_green.py` waits for every check of the exact head commit, requires every pull_request job of the workflows to be present, and refuses on zero checks, any failure, a draft, a conflict, requested changes or a moved head. Skipped or neutral checks count only beside a success (PR #66 read verify success, secrets skipped). Owner decision (vision answers H-1 and R2-3, `STRATEGY.md`): a merged gearbox change deploys at once, even while sessions run, because a merged fix that sits undeployed helps no session; an app deploy and any release stay an explicit request.

## Incident record moved out of the always-loaded rules

The built-in `/claude-api prompt-audit` (run 2026-12-10, worth-adopting row "Unhobbling agent harnesses") found these dated notes inside always-loaded rules. The rules keep their mechanism; the evidence lives here.

- `CLAUDE.md`, read the live model and effort: 2026-11-28, a switch to Sonnet was denied from an Opus header.
- `CLAUDE.md`, denied `Read` paths: 2026-11-29, a Python script printed the key names of a runner `.env`.
- `rules/testing.md`, full suite in CI: 2026-12-08, CI ran it in 8 min 38 s; a local plan-execute suite on a loaded Mac was still running at 82 min.

### Shell tools

**ugrep wrapper.** *Why:* measured on the same pattern: ugrep exit 2, `command grep -E` exit 0.
Seen in two sessions (2026-11-11 "invalid option", 2026-11-14 four complexity errors).

**no recursive walk over a repo root.** *Why:* measured: `git grep -l` took 1.3 s; `grep -r` passed the 120 s tool
timeout. Seen in three sessions (two, one). Measured in
one session: a `**` glob over `~/.claude` passed 120 s, an `rglob` over `~/DeveloperFolder`
took 12 to 19 minutes, and a `find` under `timeout 60` returned 77 of 470 pages.

**one `git rev-parse --short` per ref.** *Why:* measured on git 2.56.0: the combined form exited 128; `git rev-parse --short
HEAD` and `git rev-parse --short origin/main` as two commands each printed a short hash.

**no `$(...)` or ANSI-C quoting.** *Why:* seen in two sessions (2026-12-01, and twice): "your-vault-egress-guard:
command substitution ($(...)) is not supported — REFUSING, fail-closed." Seen again 2026-12-10
for `$'\t'`: "ANSI-C quoting ($'...') is not supported — REFUSING, fail-closed."

**REPL 2 h limit and memory writes.** *Why:* stopped at the 2 h limit in 3 sessions (2026-11-23, 2026-11-26); a
watcher died with 0 of 20 searches sent. A memory write held the 2 h limit, its
third such wait.

## Examples and history moved out of the always-loaded rules

The rules keep their conditions; these examples and dates explain them.

- **Retrospective marker** (`Improve: ran` / `Improve: not run`): it saves the owner asking whether a retrospective already ran in the session.
- **Denied `Read` paths:** the deny states the intent, so a shell command or script is no way round it.
- **Quality over development cost (Codex):** agents inherit human effort estimates from training data and over-penalize "expensive" options that are cheap for an agent to build. Retired for Claude after a clean decay probe; that probe never ran on a Codex model, so the rule stays there.
- **No `git stash`:** hidden state cannot be verified, survives across sessions, and makes work look lost.
- **Commit checks:** `githooks/pre-commit` runs the same type, size, complexity and lock checks the commit runs, about 35 s.
- **Full suite in CI:** it takes about 9 min in CI and far longer on a loaded Mac.
- **ugrep wrapper:** `.{0,120}x.{0,120}` on non-ASCII text fails with "exceeds complexity limits".
- **Recursive walks:** `~/your-private-harness` held 214k files, 185k of them in the ignored `.plan-worktrees` and `.claude` folders.
- **`grep -c` of 0:** seen twice in one session; two deployed files looked unchanged.
- **`git rev-parse --short` with two refs:** prints `fatal: Needed a single revision`, because `--short` implies `--verify`.
- **REPL `$` gets no stdin:** seen in two sessions.
- **One REPL `$` call per item:** 20 calls took 21 s against 1.3 s for one shell loop; 42 parallel calls blocked a session.
