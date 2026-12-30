#!/usr/bin/env python3
"""review_findings_checks.py — exact, case-sensitive check-index and claim validation.

Stdlib-only. Indexes executed and conclusive packet checks as exact token tuples
(preserving case and quoted whitespace) and validates reviewer `checks` arrays and
full evidence sentences through one unified token scanner.
"""
from __future__ import annotations

import os
import re
import shlex
from typing import Any, Mapping, Sequence

CheckTokens = tuple[str, ...]
CheckIndex = set[CheckTokens] | frozenset[CheckTokens]
_Tok = tuple[str, str]  # ("word" | "quoted" | "backtick" | "op" | "delim", value)

EXECUTED_STATUSES: frozenset[str] = frozenset({"passed", "failed", "no_tests_executed", "timeout"})
CONCLUSIVE_CHECK_STATUSES: frozenset[str] = frozenset({"passed", "failed"})

_RAW_FALLBACK_SENTINEL = "__unparsed_raw_check__"
_EXEC_VERB_RE = re.compile(
    r"(?i)\b(?:ran|executed|verified\s+with|checked\s+with|check\s*[:=])(?:\s*:\s*|\s+)"
)
_PRECEDING_WORD_RE = re.compile(r"([A-Za-z']+)\s*$")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S+$")
_PLAIN_PROSE_WORD_RE = re.compile(r"^[a-z]+(?:'[a-z]+)?$")
_VERSION_RE = re.compile(r"^(?:\d+(?:\.\d+)+|\d+(?:\.\d+)?(?:ns|us|µs|ms|s|m|h|%)|\d{1,2}:\d{2}(?::\d{2})?)$")

_UNAMBIGUOUS_CHECK_TOOLS: frozenset[str] = frozenset((
    "python python3 uv poetry pip pipx pytest pytest-m unittest ruff mypy pyright flake8 black isort "
    "eslint tsc vitest jest mocha npx npm pnpm yarn cargo cmake ctest semgrep bandit gitleaks "
    "bash zsh tox nox rspec gradle mvn dotnet zig"
).split())
_AMBIGUOUS_CHECK_TOOLS: frozenset[str] = frozenset("go make env node swift py sh bun".split())
_KNOWN_CHECK_TOOLS: frozenset[str] = _UNAMBIGUOUS_CHECK_TOOLS | _AMBIGUOUS_CHECK_TOOLS
_KNOWN_SUBCOMMANDS: frozenset[str] = frozenset((
    "test tests unit e2e integration lint check checks build fmt format fix vet clippy run ci verify "
    "all clean install audit coverage typecheck types docs bench release publish sync mod generate doc "
    "tool spec specs smoke nightly daily weekly hourly monthly strict verbose quiet security static "
    "style typing diff status plan apply src lib app pkg scripts bin fast slow full"
).split())
_TARGET_PREPS: frozenset[str] = frozenset("on in against for at from with".split())
_FLAG_PREPS: frozenset[str] = frozenset({"without"})
_CHAIN_CONNECTORS: frozenset[str] = frozenset("and or then also plus before after next later first finally by".split())
_NEGATORS: frozenset[str] = frozenset((
    "not never neither nor without skip skipped skipping omit omitted omitting exclude excluded excluding "
    "instead rather unlike except unrun didn't didnt don't dont doesn't doesnt haven't hasn't wasn't weren't won't"
).split())
_NEG_BRIDGE_WORDS: frozenset[str] = frozenset((
    "did do does have has was were run running execute executing check checking verify verifying "
    "invoke invoking call calling of than the a an any to that this also even yet"
).split())
_CLAUSE_BREAK_WORDS: frozenset[str] = frozenset("and or but then yet so while whereas".split())
_PROSE_BOUNDARY_WORDS: frozenset[str] = frozenset((
    "and or but nor yet so which that while when where whereas because since before after until unless "
    "although though as if whether to with without for in on at against from during under over via by of "
    "per into through across within about then than -> => it it's this they we there here is was were are "
    "be has had did does can will would should could may might must not once twice again first last now "
    "today yesterday earlier later already still also too alone just right only even instead well ok okay "
    "fine offline back away else plus green red zero no pass fail succeed passes fails exits returns reports shows confirms "
    "produces reproduces throws raises prints emits outputs triggers crashes hangs times proves disproves "
    "yields catches skips completes finishes breaks works stops runs saw found got gave hit left met made "
    "ran took held led kept fell rose began came went"
).split())
_TWO_CHAR_OPS: frozenset[str] = frozenset({"&&", "||", ">>", "<<"})
_ONE_CHAR_OPS: frozenset[str] = frozenset({"|", ">", "<", "&"})


def parse_check_tokens(text: str) -> CheckTokens:
    """Parse a check name or command into a case-sensitive token tuple preserving quoted whitespace."""
    stripped = text.strip()
    if not stripped:
        return ()
    try:
        parts = shlex.split(stripped, posix=True)
    except ValueError:
        return (_RAW_FALLBACK_SENTINEL, stripped)
    return tuple(parts)


def _index_checks_by_statuses(checks: Sequence[Mapping[str, Any]], allowed: frozenset[str] | None) -> set[CheckTokens]:
    indexed: set[CheckTokens] = set()
    for chk in checks:
        status = str(chk.get("status", "")).strip().lower()
        if allowed is not None and status not in allowed:
            continue
        for key in ("name", "command"):
            val = chk.get(key)
            if isinstance(val, str) and val.strip():
                toks = parse_check_tokens(val)
                if toks:
                    indexed.add(toks)
    return indexed


def build_executed_check_index(checks: Sequence[Mapping[str, Any]]) -> set[CheckTokens]:
    """Return exact case-sensitive token tuples of checks that actually ran."""
    return _index_checks_by_statuses(checks, EXECUTED_STATUSES)


def build_conclusive_check_index(checks: Sequence[Mapping[str, Any]]) -> set[CheckTokens]:
    """Return exact case-sensitive token tuples of checks with conclusive pass/fail outcomes."""
    return _index_checks_by_statuses(checks, CONCLUSIVE_CHECK_STATUSES)


def build_all_packet_check_index(checks: Sequence[Mapping[str, Any]]) -> set[CheckTokens]:
    """Return exact case-sensitive token tuples of all checks listed in the packet."""
    return _index_checks_by_statuses(checks, None)


def _is_cli_flag(token: str) -> bool:
    if len(token) < 2 or not token.startswith("-"):
        return False
    return (token.startswith("--") and len(token) > 2) or token[1].isalpha()


def _looks_like_path_or_flag(token: str) -> bool:
    if _is_cli_flag(token):
        return True
    if _VERSION_RE.match(token):
        return False
    return any(ch in token for ch in ("/", "\\", ".", ":", "="))


def _matches_known_lower(tokens: Sequence[str], known_lower: set[CheckTokens]) -> bool:
    low = tuple(t.lower() for t in tokens)
    return any(low[:n] in known_lower for n in range(1, len(low) + 1))


def _is_ambiguous_tool_command(base: str, rest: Sequence[str]) -> bool:
    if not rest:
        return False
    first = rest[0]
    if base == "env":
        return bool(_ENV_ASSIGN_RE.match(first) or _is_cli_flag(first))
    if base == "make":
        return first.lower() in _KNOWN_SUBCOMMANDS or _is_cli_flag(first) or bool(_ENV_ASSIGN_RE.match(first)) or "/" in first or "." in first
    return first.lower() in _KNOWN_SUBCOMMANDS or _is_cli_flag(first) or "/" in first or "\\" in first or "." in first


def _looks_like_script_path(head: str) -> bool:
    return head.startswith(("./", "scripts/", "bin/")) or head.endswith((".sh", ".bash", ".zsh"))


def _looks_like_check_command(tokens: Sequence[str], known_lower: set[CheckTokens]) -> bool:
    if not tokens:
        return False
    if tokens[0] == _RAW_FALLBACK_SENTINEL:
        return True
    if _matches_known_lower(tokens, known_lower):
        return True
    idx = 0
    while idx < len(tokens) and _ENV_ASSIGN_RE.match(tokens[idx]):
        idx += 1
    if idx >= len(tokens):
        return False
    head = tokens[idx]
    base = os.path.basename(head).lower()
    rest = tokens[idx + 1 :]
    if base in _UNAMBIGUOUS_CHECK_TOOLS or _looks_like_script_path(head):
        return True
    if base in _AMBIGUOUS_CHECK_TOOLS:
        return _is_ambiguous_tool_command(base, rest)
    return (idx > 0 and bool(rest)) or any(_is_cli_flag(tok) for tok in rest)


def _read_delimited(text: str, pos: int, quote: str) -> tuple[str, int, bool]:
    pos += 1
    buf: list[str] = []
    while pos < len(text):
        ch = text[pos]
        if quote == '"' and ch == "\\" and pos + 1 < len(text):
            buf.append(text[pos + 1])
            pos += 2
            continue
        if ch == quote:
            return "".join(buf), pos + 1, True
        buf.append(ch)
        pos += 1
    return "".join(buf), pos, False


def _is_sentence_end(text: str, pos: int) -> bool:
    ch = text[pos]
    if ch in ("\n", "\r", "!", "?"):
        return True
    if ch == ".":
        nxt = text[pos + 1] if pos + 1 < len(text) else ""
        return not nxt or nxt.isspace()
    return False


def _is_delim_char(text: str, pos: int, at_start: bool, bracket_depth: int) -> bool:
    ch = text[pos]
    nxt = text[pos + 1] if pos + 1 < len(text) else ""
    if ch == ";" or ch in ("—", "–"):
        return True
    if ch in (",", ":") and (not nxt or nxt.isspace()):
        return True
    if ch in ("(", "[") and at_start:
        return True
    return ch == ")" or (ch == "]" and bracket_depth == 0)


def _match_shell_op(text: str, pos: int, buf: Sequence[str]) -> str | None:
    two = text[pos : pos + 2]
    if two in _TWO_CHAR_OPS:
        return two
    ch = text[pos]
    if ch in _ONE_CHAR_OPS and not (ch == ">" and buf and buf[-1] in ("-", "=")):
        return ch
    return None


def _consume_delimited(tail: str, pos: int, ch: str, buf: list[str], tokens: list[_Tok]) -> tuple[int, bool]:
    span, nxt_pos, balanced = _read_delimited(tail, pos, ch)
    if not balanced:
        return nxt_pos, False
    if buf:
        buf.append(span)
    else:
        tokens.append(("backtick" if ch == "`" else "quoted", span))
    return nxt_pos, True


def _flush_buf(buf: list[str], tokens: list[_Tok]) -> None:
    if buf:
        tokens.append(("word", "".join(buf)))
        buf.clear()


def _tokenize_sentence(tail: str) -> tuple[list[_Tok], str, bool]:
    """Tokenize one full sentence after an execution verb into typed tokens."""
    tokens: list[_Tok] = []
    buf: list[str] = []
    bracket_depth = 0
    pos = 0
    while pos < len(tail):
        ch = tail[pos]
        if ch in (" ", "\t"):
            _flush_buf(buf, tokens)
            pos += 1
        elif _is_sentence_end(tail, pos):
            break
        elif _is_delim_char(tail, pos, not buf, bracket_depth):
            _flush_buf(buf, tokens)
            tokens.append(("delim", ch))
            pos += 1
        elif (op := _match_shell_op(tail, pos, buf)) is not None:
            _flush_buf(buf, tokens)
            tokens.append(("op", op))
            pos += len(op)
        elif ch in ("`", '"', "'") and (not buf or (ch != "`" and buf[-1] == "=")):
            pos, balanced = _consume_delimited(tail, pos, ch, buf, tokens)
            if not balanced:
                return [], tail[:pos].strip(), False
        else:
            bracket_depth = max(0, bracket_depth + (1 if ch == "[" else (-1 if ch == "]" else 0)))
            buf.append(ch)
            pos += 1
    _flush_buf(buf, tokens)
    return tokens, tail[:pos].strip(), True


def _longest_executed_prefix(plain: Sequence[str], executed_checks: CheckIndex) -> int:
    for length in range(len(plain), 0, -1):
        if tuple(plain[:length]) in executed_checks:
            return length
    return 0


def _collect_unquoted_run(tokens: Sequence[_Tok], start: int) -> list[_Tok]:
    run: list[_Tok] = []
    pos = start
    while pos < len(tokens) and tokens[pos][0] in ("word", "quoted"):
        run.append(tokens[pos])
        pos += 1
    return run


def _is_prose_boundary_word(word: str) -> bool:
    if word in _PROSE_BOUNDARY_WORDS:
        return True
    if not _PLAIN_PROSE_WORD_RE.match(word):
        return False
    if word in _KNOWN_CHECK_TOOLS or word in _KNOWN_SUBCOMMANDS:
        return False
    if len(word) >= 4 and (word.endswith("ly") or word.endswith("ed")):
        return True
    return len(word) >= 5 and word.endswith("ing")


def _prep_takes_rejected_target(word: str, nxt: _Tok | None, known_lower: set[CheckTokens]) -> bool:
    if nxt is None or nxt[0] not in ("word", "quoted", "backtick"):
        return False
    target = nxt[1]
    if word in _FLAG_PREPS:
        return _is_cli_flag(target)
    if word in _TARGET_PREPS:
        return _looks_like_path_or_flag(target) or (target.lower(),) in known_lower
    return False


def _is_valid_command_boundary(
    tokens: Sequence[_Tok], after_idx: int, matched_prefix: Sequence[str],
    known_lower: set[CheckTokens], known_prefixes: set[CheckTokens],
) -> bool:
    if after_idx >= len(tokens):
        return True
    kind, val = tokens[after_idx]
    if kind == "delim":
        return True
    if kind != "word":
        return False  # Reject shell operators and unseparated quoted/backticked arguments.
    if matched_prefix and (*tuple(t.lower() for t in matched_prefix), val.lower()) in known_prefixes:
        return False
    if not _is_prose_boundary_word(val):
        return False
    nxt = tokens[after_idx + 1] if after_idx + 1 < len(tokens) else None
    return not _prep_takes_rejected_target(val, nxt, known_lower)


def _is_command_arg_start(tok: _Tok) -> bool:
    kind, val = tok
    if kind == "quoted":
        return True
    if kind != "word":
        return False
    return _looks_like_path_or_flag(val) or val.lower() in _KNOWN_SUBCOMMANDS


def _preceded_by_connector(tokens: Sequence[_Tok], idx: int) -> bool:
    if idx <= 0:
        return False
    kind, val = tokens[idx - 1]
    if kind == "op":
        return True
    if kind == "delim":
        return val not in (")", "]")
    return kind == "word" and val.lower() in _CHAIN_CONNECTORS


def _should_check_unquoted_at(tokens: Sequence[_Tok], idx: int, known_lower: set[CheckTokens]) -> bool:
    run = _collect_unquoted_run(tokens, idx)
    plain = [val for _, val in run]
    if _matches_known_lower(plain, known_lower):
        return True
    k = 0
    while k < len(plain) and _ENV_ASSIGN_RE.match(plain[k]):
        k += 1
    if k >= len(plain):
        return False
    head = plain[k]
    base = os.path.basename(head).lower()
    if base in _AMBIGUOUS_CHECK_TOOLS:
        return _is_ambiguous_tool_command(base, plain[k + 1 :])
    if _looks_like_script_path(head):
        return True
    if base not in _UNAMBIGUOUS_CHECK_TOOLS:
        return False
    has_arg = k + 1 < len(run) and _is_command_arg_start(run[k + 1])
    return k > 0 or has_arg or _preceded_by_connector(tokens, idx)


def _is_negated(tokens: Sequence[_Tok], idx: int) -> bool:
    steps = 0
    j = idx - 1
    while j >= 0 and steps < 4:
        kind, val = tokens[j]
        if kind != "word":
            break
        low = val.lower()
        if low in _CLAUSE_BREAK_WORDS:
            break
        if low in _NEGATORS:
            return True
        if low not in _NEG_BRIDGE_WORDS:
            break
        steps += 1
        j -= 1
    return False


def _validate_delimited_at(
    tokens: Sequence[_Tok], idx: int, executed_checks: CheckIndex,
    known_lower: set[CheckTokens], known_prefixes: set[CheckTokens], raw_span: str,
) -> str | None:
    cmd = tokens[idx][1].strip()
    toks = parse_check_tokens(cmd)
    if not toks or not _looks_like_check_command(toks, known_lower):
        return None
    if toks not in executed_checks:
        return f"invented_check_in_evidence:{cmd}"
    if not _is_valid_command_boundary(tokens, idx + 1, (), known_lower, known_prefixes):
        return f"invented_check_in_evidence:{raw_span}"
    return None


def _validate_unquoted_at(
    tokens: Sequence[_Tok], idx: int, executed_checks: CheckIndex,
    known_lower: set[CheckTokens], known_prefixes: set[CheckTokens], raw_span: str,
) -> tuple[int, str | None]:
    run = _collect_unquoted_run(tokens, idx)
    plain = [val for _, val in run]
    prefix_len = _longest_executed_prefix(plain, executed_checks)
    if prefix_len == 0:
        return idx + 1, (f"invented_check_in_evidence:{raw_span}" if _looks_like_check_command(plain, known_lower) else None)
    after_idx = idx + prefix_len
    ok = _is_valid_command_boundary(tokens, after_idx, plain[:prefix_len], known_lower, known_prefixes)
    return after_idx, (None if ok else f"invented_check_in_evidence:{raw_span}")


def _validate_structured_checks(raw_checks: Any, executed_checks: CheckIndex) -> tuple[tuple[str, ...], str | None]:
    if raw_checks is None:
        return (), None
    if not isinstance(raw_checks, list) or not all(isinstance(c, str) for c in raw_checks):
        return (), "invalid_checks_field"
    cited: list[str] = []
    for item in raw_checks:
        stripped = item.strip()
        if not stripped:
            continue
        if parse_check_tokens(stripped) not in executed_checks:
            return (), f"invented_check:{stripped}"
        cited.append(stripped)
    return tuple(cited), None


def _validate_primary_token(
    tokens: Sequence[_Tok], executed_checks: CheckIndex,
    known_lower: set[CheckTokens], known_prefixes: set[CheckTokens], raw_span: str,
) -> tuple[int, str | None]:
    first_kind = tokens[0][0]
    if first_kind == "op":
        return 1, f"invented_check_in_evidence:{raw_span}"
    if first_kind in ("backtick", "quoted"):
        return 1, _validate_delimited_at(tokens, 0, executed_checks, known_lower, known_prefixes, raw_span)
    if first_kind == "word":
        return _validate_unquoted_at(tokens, 0, executed_checks, known_lower, known_prefixes, raw_span)
    return 1, None


def _validate_evidence_tail(
    tail: str, executed_checks: CheckIndex,
    known_lower: set[CheckTokens], known_prefixes: set[CheckTokens],
) -> str | None:
    tokens, raw_span, balanced = _tokenize_sentence(tail)
    if not balanced:
        lead = raw_span.strip("'\"`").split()
        return f"invented_check_in_evidence:{raw_span}" if lead and _looks_like_check_command(lead, known_lower) else None
    if not tokens:
        return None
    scan_pos, err = _validate_primary_token(tokens, executed_checks, known_lower, known_prefixes, raw_span)
    if err:
        return err
    while scan_pos < len(tokens):
        kind = tokens[scan_pos][0]
        if kind in ("backtick", "quoted") and not _is_negated(tokens, scan_pos):
            err = _validate_delimited_at(tokens, scan_pos, executed_checks, known_lower, known_prefixes, raw_span)
            scan_pos += 1
        elif kind == "word" and _should_check_unquoted_at(tokens, scan_pos, known_lower) and not _is_negated(tokens, scan_pos):
            next_pos, err = _validate_unquoted_at(tokens, scan_pos, executed_checks, known_lower, known_prefixes, raw_span)
            scan_pos = max(scan_pos + 1, next_pos)
        else:
            scan_pos += 1
            continue
        if err:
            return err
    return None


def validate_cited_checks(
    finding: Mapping[str, Any],
    executed_checks: CheckIndex,
    *,
    all_packet_checks: CheckIndex | None = None,
) -> tuple[tuple[str, ...], str | None]:
    """Reject claims that cite checks or test runs absent from executed packet checks."""
    cited, err = _validate_structured_checks(finding.get("checks"), executed_checks)
    if err:
        return (), err
    known_all = all_packet_checks if all_packet_checks is not None else executed_checks
    known_lower = {tuple(t.lower() for t in cmd) for cmd in known_all if cmd}
    known_prefixes = {cmd[:n] for cmd in known_lower for n in range(1, len(cmd) + 1)}
    evidence_text = str(finding.get("evidence", ""))
    for match in _EXEC_VERB_RE.finditer(evidence_text):
        prev = _PRECEDING_WORD_RE.search(evidence_text[: match.start()])
        if prev and prev.group(1).lower() in ("not", "never", "neither"):
            continue
        tail_err = _validate_evidence_tail(evidence_text[match.end() :], executed_checks, known_lower, known_prefixes)
        if tail_err:
            return (), tail_err
    return cited, None
