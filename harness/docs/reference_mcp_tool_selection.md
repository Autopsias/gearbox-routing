---
name: MCP Research Tool Selection
description: Decision guide for choosing between Perplexity, Exa, Ref, Semgrep, Chrome DevTools for research tasks
type: reference
---

## Quick Decision Guide

**Perplexity** (`perplexity_ask`)
- Simple technical questions or explanations
- Quick synthesis with citations
- Cost-sensitive queries
- General "how does X work?" questions

**GitHub Grep** (`mcp__grep__searchGitHub`)
- Finding real-world code examples
- API usage patterns in production code
- Use literal code patterns (e.g., `useState(`, `async function`)
- NOT keywords (e.g., "react tutorial")

**Exa Agent** (`agent_run`)
- User explicitly requests "deep research" or "comprehensive analysis"
- Complex technical decisions requiring multiple sources
- Market research or detailed comparative analysis
- Pass `query` and `effort` (default `low`); prefer `medium`. Measured on one question: `medium` $0.10 in 60 s, `high` $0.50 in 131 s with no extra sources
- A long run returns a run ID; call again with `runId` to wait for it, never start a duplicate
- Replaces `deep_researcher_start` + `deep_researcher_check`: Exa retired its Research API (HTTP 410 `RESEARCH_RETIRED`)
- Missing from the tool list? `exa-mcp-server` 3.4.1 registers it only when `ENABLED_TOOLS` in the server's env names `agent_run`

**Exa Web Search** (`web_search_exa`)
- Technical implementation details
- When Perplexity lacks sufficient depth
- Code-focused technical search

**Ref Documentation** (`ref_search_documentation` + `ref_read_url`)
- User explicitly requests official docs
- Conflicting info from other sources needs verification
- After 2+ failed integration attempts
- ONLY for authoritative verification (use sparingly)

**Semgrep Security** (Guardian plugin, `mcp__plugin_semgrep_guardian__*`)
- Guardian scans every file write automatically, in Claude Code and in Codex (`semgrep@claude-plugins-official`); findings arrive at the end of the turn
- Its tools read findings (`get_semgrep_sast_findings`, `_secrets_`, `_supply_chain_`), check `status`, and log in; they do not scan a file on demand
- For an on-demand scan, run the CLI: `semgrep scan --config p/default <paths>`
- There is no `semgrep-hosted` server: the `mcp-remote` route to mcp.semgrep.ai failed to log in and was turned off in Codex on 2026-11-15
- Always offer to fix identified vulnerabilities

**Chrome DevTools** (`mcp__chrome-devtools__*`)
- Browser automation and testing
- Visual debugging with screenshots (`take_screenshot`)
- Network request inspection (`list_network_requests`)
- Console message monitoring (`list_console_messages`)
- Page navigation and interaction (`navigate_page`, `click`, `fill`)
- Always run `chrome-devtools-mcp` with `--isolated --no-usage-statistics --no-performance-crux`: Google Clearcut telemetry and CrUX trace-URL uploads are enabled by default otherwise, and an unisolated profile conflicts with the owner's Chrome.

**Browser and desktop work on the owner's Mac**
- Work in the background: a headless browser or the shell first. No new window over his work and no focus change (he complained 3 times).
- A Claude-in-Chrome call that makes a new tab group opens a window (`tabs_context_mcp` with `createIfEmpty`, or `navigate` without a tab). Ask before it.
- Give a short progress message in long runs. Ask for one action at a time, and only when no other way exists.

## Standard Flow

1. Simple question → **Perplexity**
2. Code examples → **GitHub Grep**
3. "Deep research" request → **Exa Agent** (`agent_run`)
4. Technical details → **Exa Web Search**
5. Docs verification → **Ref** (last resort)
6. Security scanning → **Semgrep** (before commits)
7. Browser testing → **Chrome DevTools** (UI validation)

## CLI/AXI-first for high-volume domains

For tool domains hit many times per session, a dedicated CLI beats the equivalent MCP server on success rate, cost, and speed — benchmarked by the AXI project (kunchenguid/axi) at 915 runs total (490 browser + 425 GitHub): 100% task success at $0.050-0.074/task, vs. 82-87% success at $0.101-0.148/task for MCP, with up to 12x cost advantage on complex GitHub investigations.

**Installed on this machine** (verified, smoke-checked against a real repo and a real page — see provenance below):

- **GitHub operations** → prefer `gh` (already installed/authenticated), or `gh-axi` where its agent-ergonomic output pays for itself (TOON-style structured output, pre-computed CI status, contextual next-step hints).
- **Browser automation** → prefer `chrome-devtools-axi` over the `chrome-devtools` MCP server.

**MCP stays the right tool for:**
- Research tools without a good CLI equivalent (Exa, Ref, Perplexity)
- One-shot integrations not worth installing a CLI for
- Anything where no agent-ergonomic CLI exists yet

**Install provenance (pinned, not curl|sh):**

| Tool | Version | Binary path | Install method | Registry shasum |
|---|---|---|---|---|
| `gh-axi` | 0.1.25 | `~/.npm-global/bin/gh-axi` | `npm install -g gh-axi@0.1.25` | `15b37bb2eafda05ccef5f3a8b3f05413ce7b59a5` (tarball) |
| `chrome-devtools-axi` | 0.1.26 | `~/.npm-global/bin/chrome-devtools-axi` | `npm install -g chrome-devtools-axi@0.1.26` | `81401931f6cdd9b02f96a3190113d34d09535ff6` (tarball) |

Smoke-checked: `gh-axi issue list -R Autopsias/gearbox-routing` (real public repo, confirmed via `gh repo view`, returned 0 issues correctly); `chrome-devtools-axi open https://example.com` (returned accessibility snapshot with actionable refs).

## Never use per-app MCPs for analytics or cross-source joins

Per-application SaaS and raw BI NL-to-SQL MCP servers (Salesforce, Jira, Slack, analytics MCP) are for **taking operational actions** or **fetching fresh individual records** — never for aggregations, analytical questions, or cross-source joins:
- Source-system schemas are unmodeled, per-app query dialects (`SOQL`, `JQL`, Slack search, NL-to-SQL wrappers) silently drop filters or inflate multi-hierarchy `SUM()` grains, and joins across separate MCP servers are impossible.
- Route analytical, aggregated, and cross-domain context queries to a modeled SQL store (SQLite, Postgres, or warehouse with an in-DB `agents_root` / `agents_notes` catalog) or governed index (`example-project`, `your-vault`).
- When no modeled store exists yet for a dataset, stage the tables into SQLite/DuckDB/Postgres with explicit grain and unit notes before running aggregations.

## Best Practices

- Keep queries specific and focused
- Prefer multiple small queries over one broad query
- Use Perplexity first for cost optimization
- Reserve Ref for tiebreakers when sources conflict
- Include version numbers when relevant
