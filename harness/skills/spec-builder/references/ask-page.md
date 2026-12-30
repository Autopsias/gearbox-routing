# spec-builder question page (opt-in ask surface)

How `spec-builder` drives the vendored local question page (`vendor/grill-with-ui/server.mjs` and `page.html`) through the hardened CLI wrapper `scripts/ask_page.py`. Spec-builder keeps its own interview method, log, and checks. This file is self-contained: the upstream `SKILL.md` and `visual-brief.md` are not vendored.

## Contents

Eligibility and fallback · CLI reference · Start and runtime state · Cards and patching state.json · Wait mode · Handling each Send and logging to docs/spec/log.md · Interactive prototypes · Resume from docs/spec/log.md · Stopping the server

## Eligibility and fallback

- **Opt-in only:** use the page only when the owner asks for it (for example "on the page" or `--page`). The terminal stays the default.
- **`freeform` path only:** coaching asks one question per turn (I5) and fast has its own batch turn. If the owner asks for the page on `coaching` or `fast`, offer to switch to `freeform` using `<!-- path: freeform -->` (`contract.md` §9) and write no page round until the owner agrees.
- **Headless runs never use the page.**
- **Fallback:** if `ask_page.py` or `server.mjs` fails to start or a shell command is refused, say so in one line and continue in the terminal. Never stop the interview for it.

## CLI reference (`scripts/ask_page.py`)

Always invoke `python3 skills/spec-builder/scripts/ask_page.py` rather than calling `vendor/grill-with-ui/server.mjs` directly. `ask_page.py` validates patch schemas strictly (reporting all errors together), filters repeat sends across turns, checks server liveness during `wait`, and provides `health` and `stop` without shell command substitution.

| Subcommand | Flags | Purpose |
|---|---|---|
| `new` | `--topic`, `--intent`, `--doc` | Create a session directory under `GRILL_HOME` |
| `serve` | `--session` (required), `--port`, `--host`, `--lan`, `--open`, `--open-command`, `--detach` | Start the local page server; refuses when a server already runs for the session, and refuses `--lan` or a non-loopback `--host` on a prototype session |
| `url` | `--session` (required), `--timeout`, `--all` | Print the running server URL (`--all` adds LAN URL) |
| `patch` | `--session` (required), `--file` | Validate and apply a JSON patch (stdin or `--file`) to `state.json`; refuses to set `visual.kind` to `prototype` or to change `visual.kind`/`visual.version` on a prototype session |
| `preview` | `--session` (required), `--file`, `--note`, `--seq` | Publish an interactive HTML prototype (stdin or `--file`) as a locked-down `visual.html` and bump `visual.version` (see [Interactive prototypes](#interactive-prototypes-sandboxed)) |
| `pending` | `--session` (required) | Replay unacknowledged Sends, filtering duplicate handled answers |
| `wait` | `--session` (required), `--after`, `--timeout` | Block for the next non-duplicate Send (exit `0` Send, `3` `IDLE_TIMEOUT`, `4` `SERVER_DEAD`) |
| `health` | `--session` (required) | Verify server PID liveness, port reachability, valid `state.json`, and on a prototype session that `visual.html` still matches what `preview` wrote |
| `stop` | `--session` (required) | Verify the PID runs `server.mjs` and stop it with SIGTERM |

## Start and runtime state

Set `GRILL_HOME` to `<E>/docs/spec/.question-page/` so no state goes to the user's home directory. Tell the owner that `docs/spec/.question-page/` holds runtime files only, should stay out of commits, and should be added to the endeavour's `.gitignore` when one exists (`check_doc.py` reads only explicit file arguments and walks no folder).

```sh
ASK=skills/spec-builder/scripts/ask_page.py
export GRILL_HOME="<E>/docs/spec/.question-page"
python3 "$ASK" new --topic "<document title>" --intent "<1-2 sentence goal>" --doc "<doc path>"
# Keep the printed `session` path and pass `--session <session>` to every later command.
```

Patch round 1 in (below), then start the detached server, verify health, and print the URL:

```sh
python3 "$ASK" serve --session "<session>" --detach --open
python3 "$ASK" health --session "<session>"
python3 "$ASK" url --session "<session>"
```

Post a 1-line chat notice with the URL and the count of open cards whenever a gate waits on the page (and whenever a wait exits or restarts), so the owner can always click back into the live page without scrolling. On resume, omit `--open` so an existing browser tab reconnects.

## Cards and patching `state.json`

Change `state.json` **only** through `python3 "$ASK" patch --session "<session>"` (never edit the file directly). `ask_page.py patch` enforces `server.mjs`'s exact top-level allowlist (`topic`, `intent`, `doc`, `project`, `created`, `note`, `finished`, `agent`, `terms`, `questions`, `axes`, `visual`) and question shapes, reporting all validation errors together and refusing unknown keys (such as `cards`) before touching `state.json`.

- **At most 3 independent cards per round** (matches `freeform` I5).
- **The page header is not yours to write.** On every patch with `questions`, `ask_page.py` replaces `intent` with the stage, the questions left and the time left (`progress.py`, engine "The route"). So write the documents first, then patch. When it says on stderr that no route is agreed, agree the route first. Use `note` for what this round is about; never put a round count or a forecast in it.
- **Draft answer as option A:** every open question card carries a draft answer in the owner's voice as `options: [{ "k": "A", "text": "<draft>" }]` with `rec: { "option": "A", "why": "<reason>" }`. The pinned `page.html` gives an Accept click only to a lettered option (lines 721 and 751); a `rec.text`-only draft shows as a suggestion with no Accept. The owner edits by typing free text.
- A new card requires `id` (lowercase `q1`, `q2`, …), `round`, `title`, and `rec`. If `level` (`skim|check|careful|yours`) is set, `levelReason` is required. Omit timestamps (`since`, `at`); the server stamps them.

### Worked example — patch adding 2 cards with draft as option A

```sh
python3 "$ASK" patch --session "<session>" <<'GRILL_PATCH'
{
  "agent": { "status": "waiting" },
  "questions": [
    {
      "id": "q1", "round": 1, "title": "Who has this problem today?",
      "body": "Name the team or role that feels the pain directly.",
      "level": "check", "levelReason": "high stakes, clear answer",
      "options": [{ "k": "A", "text": "North region field technicians." }],
      "rec": { "option": "A", "why": "Matches the opening notes; edit in free text if other regions apply." }
    },
    {
      "id": "q2", "round": 1, "title": "What stops them today?",
      "body": "State the concrete blocker in the current workflow.",
      "level": "careful", "levelReason": "high stakes, close call",
      "options": [{ "k": "A", "text": "Stock counts live in a manual spreadsheet updated once a week." }],
      "rec": { "option": "A", "why": "Drafted from your context; replace with free text if another bottleneck dominates." }
    }
  ]
}
GRILL_PATCH
```

## Wait mode (only listening mode)

Listen **only** in wait mode (never persistent Monitor: this harness labels background events as not user input). The page listens until Close or an explicit pause, so the owner never types "sent" in the chat:

1. Drain queued sends on entry or resume: `python3 "$ASK" pending --session "<session>"`. Handle all printed lines in order in one turn. Pure duplicate sends emit `REPEAT_SEND_SKIPPED` on stderr and are skipped; mixed batches keep new actions such as `thread` notes while dropping already-handled duplicate answers.
2. Post a 1-line chat notice with the page URL before blocking on a gate, then wait for the next Send: `python3 "$ASK" wait --session "<session>" --after <handled>` (use the last acknowledged `agent.handled`, starting at `0`). In Claude Code, start it with `run_in_background` and `--timeout 43200` (12 hours), then end the turn: it costs nothing while it waits, and the Send starts the next turn. The notice only says that the wait ended: the Send line in its output file is the owner's answer. A client without background commands keeps the turn open and uses the default of 480 s.
3. Exit `0` prints one Send JSON line: handle it, patch state and acknowledgement atomically, and loop with the new `handled`. Exit `3` (`IDLE_TIMEOUT`) means that the time ended and the server is still alive: re-issue `wait` immediately, with no question to the owner. Exit `4` (`SERVER_DEAD`) means the server PID died: run `python3 "$ASK" health --session "<session>"`, restart with `python3 "$ASK" serve --session "<session>" --detach`, post the updated 1-line chat URL notice, and re-issue `wait`.

### Worked examples — Send lines the pinned `page.html` emits

```json
{"type":"send","seq":1,"at":"2026-12-03T16:26:00Z","session":"/abs/s","actions":[{"q":"q1","type":"answer","kind":"accept","option":"A"}]}
{"type":"send","seq":2,"at":"2026-12-03T16:27:00Z","session":"/abs/s","actions":[{"q":"q2","type":"answer","kind":"option","option":"B"}]}
{"type":"send","seq":3,"at":"2026-12-03T16:28:00Z","session":"/abs/s","actions":[{"q":"q2","type":"answer","kind":"text","text":"Updated daily by hand."}]}
{"type":"send","seq":4,"at":"2026-12-03T16:29:00Z","session":"/abs/s","actions":[{"q":"q3","type":"thread","text":"Does this include contractors?"}]}
{"type":"send","seq":5,"at":"2026-12-03T16:30:00Z","session":"/abs/s","actions":[{"q":"q3","type":"defer"}]}
{"type":"send","seq":6,"at":"2026-12-03T16:31:00Z","session":"/abs/s","actions":[{"q":"q1","type":"reopen"}]}
{"type":"send","seq":7,"at":"2026-12-03T16:32:00Z","session":"/abs/s","actions":[{"q":"q2","type":"explore"}]}
{"type":"send","seq":8,"at":"2026-12-03T16:33:00Z","session":"/abs/s","actions":[{"type":"visualize","subagent":false}]}
{"type":"send","seq":9,"at":"2026-12-03T16:34:00Z","session":"/abs/s","actions":[{"type":"visual-feedback","text":"Add the retry queue box.","subagent":false}]}
{"type":"send","seq":10,"at":"2026-12-03T16:35:00Z","session":"/abs/s","actions":[{"type":"finish","subagent":false}]}
```

## Handling each Send and logging to `docs/spec/log.md`

Start by patching `{"agent":{"status":"working"}}`. Process every item in `actions` in order, update `docs/spec/log.md` and the document on disk before the next round (I6), then send ONE atomic patch that includes the acknowledgement:

```json
{"agent": {"status": "waiting", "handled": 1}}
```

- **`answer` (`kind: "accept"`):** log an `accept` entry in `docs/spec/log.md` (`contract.md` §4.2): `P:` holds the draft text exactly as option A showed it; `Click: answer q<k> accept #<n>: <card title>` sits between `P:` and `A:` (`<n>` counts Accept clicks on `q<k>` from `1`, and `<card title>` lets resume rebuild the card from `log.md` alone); `A: "[click]"` (fixed token for a click, never typed words). Patch the card `status: "answered"`, `answer: { "kind": "accept", "option": "A" }`.
- **`answer` (`kind: "option"` or `"text"`):** log an `answer` entry (`Q:` = card title, `A:` = `"<chosen option text or owner free text>"`). Patch `status: "answered"` and `answer` as received.
- **`thread`:** append `{ "who": "user", "text": "<msg>", "at": "<send.at>" }` and your reply `{ "who": "agent", "text": "<reply>" }` to the card's `thread`. Thread notes do not answer the card and are not logged as settled answers.
- **`defer`:** patch `status: "deferred"`. The question remains open (becomes `OQ<n>` if unsettled at close).
- **`reopen`:** patch `status: "reopened"`, `answer: null`. A later answer logs a new `correct` entry (or `accept` with `#2` if re-accepted) superseding the earlier `L<n>`.
- **`explore`:** patch `explore: { "rows": [{ "option": "A", "pros": ["..."], "cons": ["..."] }] }` with honest pros and cons grounded in the endeavour.
- **`visualize`:** by default draw **only the main diagram of the document**, on click, in the Mermaid form of the v2 templates (mock-ups stay with `/ui-craft`). Write `<session>/visual.html` directly (no network calls, zero CDN scripts): render the diagram as inline SVG using the offline HTML-over-SVG method in `scripts/render_tech_blueprint.py` (`render_tech_blueprint_diagrams.py`), with the Mermaid source in a `<pre>` block below it.
  When the owner asks to try an interaction (a screen flow, a control), publish an interactive prototype instead, through `preview` only (see [Interactive prototypes](#interactive-prototypes-sandboxed)).
- **`visual-feedback`:** append the owner's note and your reply to `visual.thread`, redraw `<session>/visual.html`, and bump `visual.version` (on a prototype session, redraw and bump through `preview --seq <n>` instead). If feedback contradicts an answered card, patch that card `status: "reopened"` and do not silently change the answer.
- **`finish`:** run `spec-builder`'s own **Close** (`engine.md` Close: length check, fresh reader, three least-sure decisions — never the upstream design doc), patch `"finished": { "doc": "<doc path>" }` with `"agent": { "status": "waiting", "handled": <seq> }`, and stop the server.

### Worked example — `visual` patches (first draw and redraw)

The page displays a visual only when `visual.version` is `1` or higher.

First draw (before writing `visual.html`, then after writing it):
```json
{"visual": {"kind": "diagram", "version": 0, "thread": [], "stale": false, "drawing": {"seq": 8}}}
```
```json
{"agent": {"status": "waiting", "handled": 8}, "visual": {"version": 1, "note": "v1: main system diagram", "drawing": null}}
```

Redraw (on `visual-feedback` or Regenerate):
```json
{"visual": {"stale": false, "drawing": {"seq": 9}, "thread": [{"who": "user", "text": "Add the retry queue box.", "at": "2026-12-03T16:34:00Z"}, {"who": "agent", "text": "Added the retry queue between ingest and worker."}]}}
```
```json
{"agent": {"status": "waiting", "handled": 9}, "visual": {"version": 2, "note": "v2: added retry queue", "drawing": null}}
```

## Interactive prototypes (sandboxed)

An interactive prototype is HTML with inline scripts that the owner can click inside the visual pane. Publish one only through `preview`; never write a prototype `visual.html` by hand. `preview` refuses empty input and input with no inline `<script>`: static content is a diagram.

**One-way per session:** once a session shows a prototype, it stays a prototype. Plain `patch` cannot set `visual.kind` back to `diagram`, and `visual.html` must never be written directly again; `health` flags any such write. To show a diagram after a prototype, start a new session.

```sh
python3 "$ASK" preview --session "<session>" --file prototype.html --note "v1: checkout flow" [--seq <n>]
```

`preview` (logic in `scripts/sandbox_preview.py`) refuses the input, naming the line and the fix, when it:

- is larger than 64 KB (65,536 bytes);
- loads anything from outside: `<script src>`, an `http(s)://` or `//` URL in `src`, `href`, `action`, `formaction`, `srcset` and similar attributes, or a CSS `url()`/`@import` pointing out; inline assets as `data:` URLs instead;
- has an inline event handler (`onclick=` and every other `on*=`), a `<base>`, or a `<meta http-equiv="refresh">`; attach listeners from an inline `<script>`.

It strips any author `Content-Security-Policy` meta, strips a leading BOM, turns CRLF and CR into LF, hashes every inline `<script>` body with SHA-256, and writes `<!DOCTYPE html>` followed by this meta as the first element of the document:

```text
default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; form-action 'none'; base-uri 'none'; script-src 'sha256-…'
```

This policy adds to the vendor's own `/visual` header (`content-security-policy: sandbox allow-scripts`, unchanged): only the exact published scripts run, and any edit of a script body stops it. `preview` records the SHA-256 of the file it wrote; `health` reports `prototype visual.html changed outside preview` when the file differs.

Guards (all under the same session lock that `patch`, `serve` and `health` take):

- **Loopback only:** `preview` publishes only while exactly one `server.mjs` for this session runs bound to loopback (no `--lan`, any `--host` is `127.0.0.1`, `localhost` or `::1`, and the `host` the server recorded in `server.json` is loopback). It refuses when the server's command line cannot be read. `serve` refuses `--lan` or a non-loopback `--host` on a prototype session, refuses a `--port` that is not an integer and any option value that starts with `-` (`server.mjs` would read `--port=--lan` as `--lan`), and stops a prototype session's server that registers a non-loopback host. A foreground `serve` waits at most 12 s for the server to register, then stops it and releases the session lock. Reason: in LAN mode the iframe URL carries the access token. A server started by calling `server.mjs` directly is outside these guards.
- **One draw at a time:** if `visual.drawing` is set, pass `--seq <n>` of the draw you are answering. A matching seq publishes and clears the draw in the same patch (`drawing` cleared). It does not touch `agent`: patch `agent.handled` yourself after every action in that Send (such as Finish) is done, so a stop between the redraw and Finish replays the Send; another seq is refused.
- **Publish order (stage, patch, rename):** `preview` writes the new file to `visual.html.staged` beside `visual.html` (the server never serves it) and records its version and SHA-256 as pending in `ask_page_state.json`. It then patches `visual` to `{kind: "prototype", version: <next>, stale: false, note}`. Only after that does it rename the staged file over `visual.html`, so the page never serves HTML that `state.json` has not recorded.
- **What decides the outcome:** after the patch, `preview` reads `state.json`, not the exit code. If the version did not move (the patch failed, Node could not start, or the run was interrupted), it deletes the staged file and exits non-zero; `visual.html`, the version and the hash stay as they were. If the version moved, it renames the file in and records the hash, even when Node exited non-zero after writing.
- **After a crash:** a crash before the patch leaves only an inert staged file, which `health` ignores and the next `preview` replaces. A crash after the patch and before the rename leaves the old file under the new version: `health` names that version, and the next `preview` publishes a fresh one. A crash after the rename is healthy, because the pending record already names the new file. `health` reads the state, the file and the hash under the session lock.
- **Accepted residual:** the page polls `/state` once a second, and the rename lands about 6 to 15 ms after the patch (measured over 30 publishes). So about 1 publish in 100 can show the previous, already validated file under the new version number, until the next version or a page reload.
- **Plain `patch` cannot bypass it:** `patch` refuses to set `visual.kind` to `prototype`, and on a prototype session refuses any change of `visual.kind` or `visual.version`. Other `visual` fields (`drawing`, `thread`, `stale`) patch as before.

Redraws: once `visual.kind` is `prototype`, every redraw (`visual-feedback`, Regenerate) goes through `preview` again: claim the draw with a plain patch `{"visual": {"drawing": {"seq": <n>}}}`, then run `preview --seq <n>`. `preview --seq <n>` refuses when no draw is in flight, so a retry of a finished draw neither republishes nor bumps the version. Diagram draws (`kind: "diagram"`, static inline SVG, no scripts) keep writing `visual.html` directly as described above.

**Chrome-only decisions:** the prototype only shows an idea. Every answer, accept, defer, and Send stays in the page chrome (the cards and the Send button). Never read a click inside the iframe as a decision, and never let prototype text authorize or submit a choice.

**Residual risk (navigation):** the policy blocks subresource loads (fetch, XHR, WebSocket, images, fonts, styles, and script URLs), external scripts, and inline handlers. It does not stop the frame from navigating itself: CSP `navigate-to` was dropped and no browser ships it. A published script can still put data into a URL and navigate to it. Treat the preview as a containment for untrusted-looking markup, not as an anti-exfiltration boundary, and never place secrets in a prototype.

## Resume from `docs/spec/log.md`

`docs/spec/log.md` is the single record of answers. On resume, read the document and `docs/spec/log.md` first:

- Every answered question (including `accept` entries carrying `Click: answer q<k> accept #<n>: <card title>`) is rebuilt into the new or resumed session as `status: "answered"` from its log entry.
- Deferred, reopened, and thread state are view state only; if the runtime session folder is absent or rebuilt from `docs/spec/log.md`, those cards come back `status: "open"`.

## Stopping the server

Stop the detached server cleanly through `ask_page.py` (verifies `<session>/server.json` PID runs `server.mjs` and sends SIGTERM, with no shell command substitution):

```sh
python3 "$ASK" stop --session "<session>"
```
