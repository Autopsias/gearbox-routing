#!/usr/bin/env python3
"""The locked-down headless call: the ONE argv, the child's environment, the run.

Split out of diagnose.py (s07 rework round 3) at its 500-line bound, along the seam
the invariants already draw — I1 is this file and nothing else. diagnose.py
re-exports every name here, so `from diagnose import build_argv` still works and s10
can keep importing it from either.

THE ARGV IS THE WHOLE OF I1. It REMOVES tools rather than leaving them unlisted, and
build_argv refuses a tools value outside SAFE_TOOLS, so there is no Bash, Edit, Write
or NotebookEdit for the run to reach for. Each flag answers a specific way the
promise could be broken: `--allowedTools` would only PRE-APPROVE, the global settings
set the permission mode to `auto`, the user config loads 9 MCP servers, and
`git log`/`git diff`/`git show` all accept `--output=<file>`, so no Bash prefix rule
is read-only.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from collect_alerts import REPO_ROOT  # noqa: E402
from diagnose_ledger import RUN_TIMEOUT_S  # noqa: E402

# proc_group.run is `subprocess.run`-shaped but kills the child's whole PROCESS
# GROUP on timeout. subprocess.run kills the direct child only, and `claude -p`
# spawns helpers, so a timeout REPARENTED them to init: the repository's own
# test_plain_subprocess_run_leaks_it is the known positive for that leak. Reused
# rather than re-implemented: the module is two halves (a new session AND signal
# handlers that kill the group before this process dies), and half of it is worse
# than none. APPENDED to sys.path, never inserted: run.py's siblings live in that
# directory and import each other by bare name, so at the front they could shadow
# this package's own modules.
sys.path.append(str(Path(REPO_ROOT) / "skills" / "plan-execute" / "scripts"))
import proc_group  # noqa: E402

# The only tools the headless run is given. Nothing in this set can write.
SAFE_TOOLS = ("Read", "Grep", "Glob")
SAFE_TOOL_NAMES = ",".join(SAFE_TOOLS)
MODEL = "sonnet"
MAX_TURNS = 12              # ADR 0003: the measured run used 8 of 12.
MAX_BUDGET_USD = 1.00       # ADR 0003: keep the ceiling; the day cap is the cost control.


def build_argv(mcp_config, *, cli="claude", model=MODEL, tools=SAFE_TOOL_NAMES,
               max_turns=MAX_TURNS, max_budget_usd=MAX_BUDGET_USD):
    """The ONE function that builds the headless argv. s10 imports this.

    `--permission-mode dontAsk` is inert under the env scrub (ADR 0003 finding 1:
    the scrub forces the mode back to `default`) and is passed anyway — the
    explicit tool list is what holds the run down, and the flag must be there for
    a run without the scrub. Raises ValueError when `tools` names anything
    outside SAFE_TOOLS, so a write-capable tool cannot be planted here.

    `--safe-mode` defends I6 from the other side. The run's cwd is the repository
    being DIAGNOSED, and its skills, hooks, plugins, MCP servers, agents and custom
    commands would otherwise load as behaviour this run obeys, outside the prompt
    where the DATA markers cannot reach. It is NOT what keeps that repository's
    CLAUDE.md out: measured in _evidence/s07/safe-mode-probe.json, `--setting-sources
    ""` already stops auto-discovery, and with Read allowed the model can open that
    file either way — so the prompt's DATA framing is the defence there. `--bare` is
    NOT the flag: it makes Anthropic auth strictly ANTHROPIC_API_KEY or apiKeyHelper
    and never reads OAuth or the keychain, so it would either fail to authenticate or
    move the run off the subscription this machine's scheduled runs use and ADR 0003
    measured the billing on.
    """
    named = [t.strip() for t in str(tools).split(",") if t.strip()]
    if not named or not set(named) <= set(SAFE_TOOLS):
        raise ValueError("fleet diagnose is read-only: --tools must be a subset of %s, got %r"
                         % (SAFE_TOOL_NAMES, tools))
    return [str(cli), "-p",
            "--model", str(model),
            "--output-format", "json",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--safe-mode",
            "--permission-mode", "dontAsk",
            "--setting-sources", "",
            "--strict-mcp-config",
            "--mcp-config", str(mcp_config),
            "--tools", ",".join(named),
            "--max-turns", str(int(max_turns)),
            "--max-budget-usd", str(float(max_budget_usd))]


# The ONLY environment variables the headless run inherits. An ALLOWLIST, not a
# copy: this run reads another repository's content, and a scheduled job's
# environment carries whatever else the machine has set — tokens, endpoints,
# proxies, per-project keys — none of which a read-only diagnosis needs.
# HOME is the one that must be here: the Anthropic credential lives in the
# interactive login under it, which is the subscription ADR 0003 measured the
# billing on. PATH lets the CLI find node; TMPDIR, LANG and the LC_* pair keep it
# from falling back to C defaults on a non-UTF-8 path.
CHILD_ENV_KEEP = ("HOME", "PATH", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME")


def child_env():
    """The child's environment: CHILD_ENV_KEEP, plus the subprocess scrub.

    The scrub removes the credential from anything the CLI itself launches, so the
    absence of a shell is structural, not prompted.
    """
    kept = {name: os.environ[name] for name in CHILD_ENV_KEEP if name in os.environ}
    return {**kept, "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1"}


def run_headless(prompt, cwd, *, runner=proc_group.run, cli="claude", timeout=RUN_TIMEOUT_S,
                 max_turns=MAX_TURNS, max_budget_usd=MAX_BUDGET_USD):
    """Run the diagnosis. `runner` is the seam the tests use; no test starts the CLI.

    The default runner is proc_group.run, not subprocess.run: on timeout it kills
    the child's whole process group, so the helpers `claude -p` spawns die with it
    instead of being reparented to init and left holding a model connection.

    `max_turns`/`max_budget_usd` default to this module's own constants, so every
    existing caller (diagnose.py's diagnose_one()) is unaffected. Added for s10
    (a document review, since removed): a real run measured 12 turns as NOT ENOUGH to review even 2
    documents against the code (terminal_reason "max_turns", $0.40 spent and
    nothing written -- see _evidence/s10/real-run.md) -- a caller reviewing
    several documents needs a larger budget than a single alert's git-log read.
    """
    with tempfile.TemporaryDirectory(prefix="fleet-diagnose-") as tmp:
        mcp = Path(tmp) / "empty-mcp.json"
        mcp.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
        return runner(build_argv(mcp, cli=cli, max_turns=max_turns, max_budget_usd=max_budget_usd),
                      cwd=str(cwd), input=prompt, timeout=timeout, env=child_env())
