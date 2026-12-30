#!/usr/bin/env python3
"""POSIX-subset shell lexer and fail-closed command analyzer for LEARN-01.

Split out of `hooks/improve-nudge.py` (same pattern as `hooks/governor_parse.py`)
to stay under the 500-LOC quality ratchet and share one fail-closed analyzer with
`scripts/improve_focus.py`. Pure stdlib; zero I/O, zero subprocesses, O(N) time.
"""
from __future__ import annotations

from dataclasses import dataclass

MAX_CMD = 4096
_DRY_RUN_FLAGS = frozenset({"--dry-run", "--what-if", "--no-act", "--check"})
_DRY_RUN_FALSE, _DRY_RUN_TRUE = frozenset({"false", "0", "no"}), frozenset({"1", "true", "yes"})
_GIT_VAL_OPTS = frozenset({"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"})
_GIT_INFO_OPTS = frozenset({"-v", "--version", "--html-path", "--man-path", "--info-path", "--exec-path"})
_GIT_PUSH_VAL_OPTS = frozenset({"--repo", "--receive-pack", "--exec", "--push-option", "--recurse-submodules"})
_GIT_MSG_VAL_OPTS = frozenset({"-m", "--message", "-F", "--file", "-C", "-c"})
_HELP_TOOLS = frozenset({"git", "gh", "gearbox", "npm", "pnpm", "yarn", "uv", "twine"})
_PUBLISH_TOOLS, _DEPLOY_SCRIPTS = frozenset({"npm", "pnpm", "yarn", "uv", "twine"}), frozenset({"deploy.sh", "publish_public.py"})
_SHELL_NAMES = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash"})
_SHELL_KEYWORDS = frozenset({"if", "then", "elif", "else", "while", "until", "do", "done", "fi", "!", "coproc"})
_ASSIGN_BUILTINS = frozenset({"export", "declare", "typeset", "readonly"})
_OPAQUE_CMDS, _SHORT_N_DRY_CMDS = frozenset({"xargs", "source", ".", "alias", "function"}), frozenset({"make", "rsync"})
_ENV_VAL_OPTS, _ENV_VAL_LETTERS = frozenset({"-u", "-C", "--unset", "--chdir"}), "uCP"
_REDIR_OPS = frozenset({">", "<", ">>", ">|", "<>", ">&", "<&", "&>", "&>>", "<<", "<<-", "<<<"})
_OP_PREFIXES_3 = frozenset({";;&", "<<-", "<<<", "&>>"})
_OP_PREFIXES_2 = frozenset({"&&", "||", "|&", ";;", ";&", ">>", ">|", "<>", ">&", "<&", "&>", "<<"})
_ANSI_SIMPLE = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"'}
_EXP_CHARS, _WORD_STOPS = "_{(@*?-$!#", frozenset(" \t\r\n;&|<>()`")
# Maps wrapper name to (long value opts, short value opt letters, accepts inline env, leading positional count).
_WRAPPER_SPECS: dict[str, tuple[frozenset[str], str, bool, int]] = {
    "builtin": (frozenset(), "", False, 0), "nohup": (frozenset(), "", False, 0), "setsid": (frozenset(), "", False, 0),
    "time": (frozenset({"-f", "-o", "--format", "--output"}), "fo", False, 0),
    "exec": (frozenset({"-a"}), "a", False, 0), "nice": (frozenset({"-n", "--adjustment"}), "n", False, 0),
    "caffeinate": (frozenset({"-t", "-w"}), "tw", False, 0),
    "stdbuf": (frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}), "ioe", False, 0),
    "sudo": (frozenset({"-u", "-g", "-C", "-p", "-r", "-t", "-U", "-h", "-T", "--user", "--group", "--close-from", "--prompt"}), "ugCprtUhT", True, 0),
    "timeout": (frozenset({"-s", "-k", "--signal", "--kill-after"}), "sk", False, 1),
    "gtimeout": (frozenset({"-s", "-k", "--signal", "--kill-after"}), "sk", False, 1),
}


@dataclass(frozen=True)
class CommandAnalysis:
    finishing: bool = False
    dry_run: bool = False
    help_cmd: bool = False
    opaque: bool = False


def _decode_ansi_escape(text: str, i: int) -> tuple[str, int]:
    ch, n = text[i], len(text)
    if ch in _ANSI_SIMPLE:
        return _ANSI_SIMPLE[ch], i + 1
    if ch in ("x", "u", "U"):
        limit, j = {"x": 2, "u": 4, "U": 8}[ch], i + 1
        while j < n and j - (i + 1) < limit and text[j] in "0123456789abcdefABCDEF":
            j += 1
        if j > i + 1:
            return (chr(cp) if (cp := int(text[i + 1:j], 16)) <= 0x10FFFF else ""), j
    elif "0" <= ch <= "7":
        j = i
        while j < n and j - i < 3 and "0" <= text[j] <= "7":
            j += 1
        return chr(int(text[i:j], 8) & 0xFF), j
    return "\\" + ch, i + 1


def _read_ansi_quote(text: str, i: int) -> tuple[str, int, bool]:
    buf, n = [], len(text)
    while i < n and text[i] != "'":
        if text[i] != "\\":
            buf.append(text[i])
            i += 1
            continue
        if i + 1 >= n:
            return "".join(buf), n, True
        decoded, i = _decode_ansi_escape(text, i + 1)
        buf.append(decoded)
    return "".join(buf), (i + 1 if i < n else n), (i >= n)


def _read_double_quote(text: str, i: int) -> tuple[str, int, bool, bool]:
    buf, n, expanded = [], len(text), False
    while i < n and text[i] != '"':
        ch = text[i]
        if ch == "\\":
            if i + 1 >= n:
                return "".join(buf), n, expanded, True
            if text[i + 1] != "\n":
                buf.append(text[i + 1] if text[i + 1] in '"\\$`' else "\\" + text[i + 1])
            i += 2
            continue
        if ch == "`" or (ch == "$" and i + 1 < n and (text[i + 1].isalnum() or text[i + 1] in _EXP_CHARS)):
            expanded = True
        buf.append(ch)
        i += 1
    return "".join(buf), (i + 1 if i < n else n), expanded, (i >= n)


def _read_word_chunk(text: str, i: int) -> tuple[str, int, bool, bool, bool]:
    ch, n = text[i], len(text)
    if ch == "$" and i + 1 < n and text[i + 1] == "'":
        chunk, nxt, err = _read_ansi_quote(text, i + 2)
        return chunk, nxt, True, False, err
    if ch == "'":
        return (text[i + 1:], n, True, False, True) if (end := text.find("'", i + 1)) < 0 else (text[i + 1:end], end + 1, True, False, False)
    if ch == '"':
        chunk, nxt, exp, err = _read_double_quote(text, i + 1)
        return chunk, nxt, True, exp, err
    if ch == "\\":
        return ("", n, True, False, True) if i + 1 >= n else (("", i + 2, False, False, False) if text[i + 1] == "\n" else (text[i + 1], i + 2, True, False, False))
    return ch, i + 1, False, (ch == "$" and i + 1 < n and (text[i + 1].isalnum() or text[i + 1] in _EXP_CHARS + '"')), False


def _read_word(text: str, i: int) -> tuple[tuple[str, str, bool], int, bool]:
    buf, n, quoted, expanded = [], len(text), False, False
    while i < n:
        ch = text[i]
        if ch in _WORD_STOPS or (ch == "$" and i + 1 < n and text[i + 1] == "("):
            break
        chunk, i, q, exp, err = _read_word_chunk(text, i)
        quoted, expanded = quoted or q, expanded or exp
        buf.append(chunk)
        if err:
            return ("WORD", "".join(buf), expanded), i, True
    val = "".join(buf)
    if not quoted and not expanded:
        if val in ("{", "}"):
            return ("SEP", val, False), i, False
        if val.isdigit() and i < n and text[i] in "<>":
            return ("FD", val, False), i, False
    return ("WORD", val, expanded), i, False


def _match_operator(text: str, i: int) -> tuple[str, str, int]:
    for width, ops in ((3, _OP_PREFIXES_3), (2, _OP_PREFIXES_2)):
        if (op := text[i:i + width]) in ops:
            return ("REDIR" if op in _REDIR_OPS else "SEP"), op, i + width
    return ("REDIR" if text[i] in _REDIR_OPS else "SEP"), text[i], i + 1


def _lex_shell(text: str) -> tuple[list[tuple[str, str, bool]], bool]:
    tokens: list[tuple[str, str, bool]] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r":
            i += 1
        elif ch == "\\" and i + 1 < n and text[i + 1] == "\n":
            i += 2
        elif ch == "#":
            i = n if (end := text.find("\n", i + 1)) < 0 else end
        elif ch == "$" and i + 1 < n and text[i + 1] == "(":
            tokens.append(("SEP", "$(", True))
            i += 2
        elif ch == "`":
            tokens.append(("SEP", "`", True))
            i += 1
        elif ch in ";|&<>()\n":
            kind, op, i = _match_operator(text, i)
            tokens.append((kind, op, False))
        else:
            tok, i, err = _read_word(text, i)
            tokens.append(tok)
            if err:
                return tokens, True
    return tokens, False


def _strip_redirs(seg: list[tuple[str, str, bool]]) -> tuple[list[str], bool]:
    words, i, n, opaque = [], 0, len(seg), False
    while i < n:
        kind, val, _ = seg[i]
        if kind == "FD":
            i += 1
        elif kind == "REDIR":
            has_target = i + 1 < n and seg[i + 1][0] == "WORD"
            opaque, i = opaque or not has_target, i + (2 if has_target else 1)
        else:
            words.append(val)
            i += 1
    return words, opaque


def _flush_segment(cur: list[tuple[str, str, bool]], segments: list[list[str]]) -> bool:
    if not cur:
        return False
    words, seg_opq = _strip_redirs(cur)
    if words:
        segments.append(words)
    return seg_opq


def _split_tokens_to_segments(tokens: list[tuple[str, str, bool]]) -> tuple[list[list[str]], bool]:
    segments, cur, opaque, prev_sep = [], [], False, ""
    for kind, val, exp in tokens:
        opaque = opaque or exp
        if kind != "SEP":
            cur.append((kind, val, exp))
            prev_sep = ""
            continue
        flushed_opq = _flush_segment(cur, segments)
        opaque, cur, prev_sep = opaque or flushed_opq or (prev_sep == "(" and val == ")" and not cur), [], val
    tail_opq = _flush_segment(cur, segments)
    return segments, opaque or tail_opq


def _is_env_assignment(tok: str) -> bool:
    eq = tok.find("=")
    return eq > 0 and not tok[0].isdigit() and tok[:eq].replace("_", "").isalnum()


def _dry_run_env_state(tok: str) -> bool | None:
    if not _is_env_assignment(tok):
        return None
    name, val = tok.split("=", 1)
    low = val.strip().lower()
    return None if name.lower() != "dry_run" else (True if low in _DRY_RUN_TRUE else (False if low in _DRY_RUN_FALSE else None))


def _opt_takes_next(tok: str, val_opts: frozenset[str], val_letters: str) -> bool:
    if tok.startswith("--"):
        return tok in val_opts and "=" not in tok
    for pos, ch in enumerate(tok[1:], start=2):
        if ch in val_letters:
            return pos == len(tok)
    return False


def _skip_wrapper_opts(
    rest: list[str], val_opts: frozenset[str], val_letters: str, env_toks: list[str] | None = None, skip_pos: int = 0,
) -> list[str]:
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--":
            return rest[i + 1 + skip_pos:]
        if tok.startswith("-") and tok != "-":
            i += 2 if _opt_takes_next(tok, val_opts, val_letters) else 1
        elif env_toks is not None and _is_env_assignment(tok):
            env_toks.append(tok)
            i += 1
        else:
            break
    return rest[i + skip_pos:]


def _extract_env_split_s(rest: list[str], i: int) -> tuple[str, list[str]] | None:
    tok = rest[i]
    if tok in {"-S", "--split-string"}:
        return (rest[i + 1] if i + 1 < len(rest) else ""), rest[i + 2:]
    if tok.startswith("--split-string="):
        return tok.split("=", 1)[1], rest[i + 1:]
    if tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
        for pos, ch in enumerate(tok[1:], start=1):
            if ch == "S":
                attached = tok[pos + 1:]
                return (attached, rest[i + 1:]) if attached else ((rest[i + 1] if i + 1 < len(rest) else ""), rest[i + 2:])
            if ch in _ENV_VAL_LETTERS:
                return None
    return None


def _consume_env(rest: list[str], env_toks: list[str]) -> tuple[list[str], bool, bool]:
    i, cleared = 0, False
    while i < len(rest):
        tok = rest[i]
        if tok == "--":
            return rest[i + 1:], cleared, False
        if tok in {"-i", "--ignore-environment"} or (tok.startswith("-") and not tok.startswith("--") and "i" in tok[1:]):
            cleared = True
        if (split := _extract_env_split_s(rest, i)) is not None:
            toks, err = _lex_shell(split[0])
            segs, opq = _split_tokens_to_segments(toks)
            return (segs[0] if segs else []) + split[1], cleared, (err or opq or len(segs) != 1)
        if tok.startswith("-") and tok != "-":
            i += 2 if _opt_takes_next(tok, _ENV_VAL_OPTS, _ENV_VAL_LETTERS) else 1
        elif _is_env_assignment(tok):
            env_toks.append(tok)
            i += 1
        else:
            break
    return rest[i:], cleared, False


def _consume_command_builtin(rest: list[str]) -> list[str] | None:
    for i, tok in enumerate(rest):
        if tok == "--":
            return rest[i + 1:]
        if not (tok.startswith("-") and tok != "-"):
            return rest[i:]
        if "v" in tok[1:] or "V" in tok[1:]:
            return None
    return []


def _unwrap_command(seg: list[str]) -> tuple[list[str], list[str], bool, bool]:
    env_toks, args, cleared, opaque, steps = [], list(seg), False, False, 0
    while args and steps < 16:
        steps += 1
        if args[0] in _SHELL_KEYWORDS:
            args = args[1:]
        elif _is_env_assignment(args[0]):
            env_toks.append(args[0])
            args = args[1:]
        else:
            cmd = args[0].rsplit("/", 1)[-1].lower()
            if cmd == "env":
                args, ec, eo = _consume_env(args[1:], env_toks)
                cleared, opaque = cleared or ec, opaque or eo
            elif cmd == "command":
                nxt = _consume_command_builtin(args[1:])
                if nxt is None:
                    return env_toks, args, cleared, opaque
                args = nxt
            elif (spec := _WRAPPER_SPECS.get(cmd)) is not None:
                args = _skip_wrapper_opts(args[1:], spec[0], spec[1], env_toks if spec[2] else None, spec[3])
            else:
                break
    return env_toks, args, cleared, opaque or steps >= 16


def _git_scan_global(args: list[str]) -> tuple[int, bool, bool]:
    i, help_flag, opaque = 1, False, False
    while i < len(args):
        tok = args[i]
        if tok == "--" or not tok.startswith("-"):
            return (len(args) if tok == "--" else i), help_flag, opaque
        low = tok.lower()
        if low in _GIT_INFO_OPTS:
            return len(args), True, opaque
        help_flag = help_flag or low in {"-h", "--help"}
        if low.startswith("--config-env") or (tok == "-c" and i + 1 < len(args) and args[i + 1].lower().startswith("alias.")) or (
            tok.startswith("-c") and len(tok) > 2 and tok[2:].lower().startswith("alias.")
        ):
            opaque = True
        i += 2 if tok in _GIT_VAL_OPTS else 1
    return len(args), help_flag, opaque


def _is_dry_run_long_flag(tok: str) -> bool:
    low = tok.lower()
    return low in _DRY_RUN_FLAGS or any(low.startswith(f + "=") and low.split("=", 1)[1] not in _DRY_RUN_FALSE for f in _DRY_RUN_FLAGS)


def _iter_git_push_flags(push_args: list[str]):
    i = 0
    while i < len(push_args) and push_args[i] != "--":
        tok = push_args[i]
        if tok in _GIT_PUSH_VAL_OPTS:
            i += 2
            continue
        if tok.startswith("--"):
            yield tok.lower()
        elif tok.startswith("-") and len(tok) > 1:
            for pos, ch in enumerate(tok[1:]):
                if ch == "o":
                    i += 1 if pos == len(tok) - 2 else 0
                    break
                yield "-" + ch
        i += 1


def _analyze_git_push(push_args: list[str]) -> tuple[bool, bool]:
    dry, help_flag = False, False
    for flag in _iter_git_push_flags(push_args):
        base, _, val = flag.partition("=")
        if flag in {"--dry-run=false", "--dry-run=0", "--dry-run=no"} or (not val and base.startswith("--no-dr") and "--no-dry-run".startswith(base)):
            dry = False
        elif flag == "-n" or _is_dry_run_long_flag(flag) or (not val and base.startswith("--dr") and "--dry-run".startswith(base)):
            dry = True
        elif flag == "-h" or (not val and base.startswith("--h") and "--help".startswith(base)):
            help_flag = True
    return dry, help_flag


def _scan_flags(scan: list[str], skip_vals: frozenset[str], short_n_dry: bool) -> tuple[bool, bool]:
    dry, help_flag, i = False, False, 0
    while i < len(scan) and scan[i] != "--":
        tok = scan[i]
        if tok in skip_vals:
            i += 2
            continue
        dry = dry or _is_dry_run_long_flag(tok) or (short_n_dry and tok.startswith("-") and not tok.startswith("--") and "n" in tok[1:])
        help_flag = help_flag or tok.lower() in {"--help", "-h"}
        i += 1
    return dry, help_flag


def _inspect_shell_invocation(args: list[str]) -> tuple[str | None, bool, bool]:
    i = 1
    while i < len(args):
        tok = args[i]
        if tok == "--":
            i += 1
            break
        if not (tok.startswith(("-", "+")) and len(tok) > 1):
            break
        is_short = tok.startswith("-") and not tok.startswith("--")
        if tok == "-c" or (is_short and "c" in tok[1:]):
            return (None, True, False) if i + 1 >= len(args) else (args[i + 1], i + 2 < len(args), False)
        if tok == "-s" or (is_short and "s" in tok[1:]):
            return None, True, False
        i += 2 if _opt_takes_next(tok, frozenset({"-o", "+o"}), "o") else 1
    return (None, True, False) if i >= len(args) else (None, False, args[i].rsplit("/", 1)[-1].lower() in _DEPLOY_SCRIPTS)


def _is_finishing_cmd(cmd: str, args: list[str]) -> bool:
    if (cmd == "gearbox" and args[1:2] == ["deploy"]) or (cmd == "gh" and args[1:3] in (["pr", "merge"], ["release", "create"])):
        return True
    if cmd in _DEPLOY_SCRIPTS or (cmd in _PUBLISH_TOOLS and len(args) >= 2 and args[1] in {"publish", "upload"}):
        return True
    if cmd == "python" or cmd.startswith(("python2", "python3")):
        i = 1
        while i < len(args) and args[i].startswith("-") and args[i] != "--":
            i += 1
        i += 1 if i < len(args) and args[i] == "--" else 0
        return i < len(args) and args[i].rsplit("/", 1)[-1].lower() in _DEPLOY_SCRIPTS
    return False


def _fold_dry_env(tokens: list[str], initial: bool) -> bool:
    active = initial
    for tok in tokens:
        if (st := _dry_run_env_state(tok)) is not None:
            active = st
    return active


def _update_exported_dry(args: list[str], env_toks: list[str], env_dry: bool) -> bool:
    if not args:
        return _fold_dry_env(env_toks, env_dry)
    cmd = args[0].rsplit("/", 1)[-1].lower()
    if cmd in _ASSIGN_BUILTINS:
        return _fold_dry_env(args[1:], env_dry)
    return False if cmd == "unset" and any(t.lower() == "dry_run" for t in args[1:]) else env_dry


def _analyze_git_segment(args: list[str], dry: bool, opaque: bool) -> CommandAnalysis:
    sub, g_help, g_opq = _git_scan_global(args)
    if sub >= len(args) or args[sub].lower() == "help":
        return CommandAnalysis(False, dry, g_help or sub < len(args), opaque or g_opq)
    if args[sub] == "push":
        p_dry, p_help = _analyze_git_push(args[sub + 1:])
        return CommandAnalysis(True, dry or p_dry, g_help or p_help, opaque or g_opq)
    f_dry, f_help = _scan_flags(args[sub + 1:], _GIT_MSG_VAL_OPTS, False)
    return CommandAnalysis(False, dry or f_dry, g_help or f_help, opaque or g_opq)


def _analyze_shell_segment(args: list[str], dry: bool, opaque: bool, depth: int) -> CommandAnalysis:
    script, sh_opq, is_dep = _inspect_shell_invocation(args)
    if script is not None:
        inner = analyze_command(script, max_len=None, _depth=depth + 1) if depth < 2 else CommandAnalysis(opaque=True)
        return CommandAnalysis(inner.finishing, dry or inner.dry_run, inner.help_cmd, opaque or sh_opq or inner.opaque)
    f_dry, f_help = _scan_flags(args[1:], frozenset(), False)
    return CommandAnalysis(is_dep, dry or f_dry, f_help, opaque or sh_opq)


def _analyze_segment(seg: list[str], env_dry: bool, depth: int) -> tuple[CommandAnalysis, bool]:
    env_toks, args, cleared, opaque = _unwrap_command(seg)
    next_env_dry = _update_exported_dry(args, env_toks, env_dry)
    cmd = args[0].rsplit("/", 1)[-1].lower() if args else ""
    if not cmd or cmd in _ASSIGN_BUILTINS or cmd == "unset":
        return CommandAnalysis(opaque=opaque), next_env_dry
    dry = _fold_dry_env(env_toks, False if cleared else env_dry)
    if cmd == "eval":
        inner = analyze_command(" ".join(args[1:]), max_len=None, _depth=depth + 1) if args[1:] and depth < 2 else CommandAnalysis()
        return CommandAnalysis(inner.finishing, dry or inner.dry_run, inner.help_cmd, True), next_env_dry
    if cmd in _SHELL_NAMES:
        return _analyze_shell_segment(args, dry, opaque, depth), next_env_dry
    if cmd in _OPAQUE_CMDS:
        f_dry, f_help = _scan_flags(args[1:], frozenset(), False)
        return CommandAnalysis(False, dry or f_dry, f_help, True), next_env_dry
    if cmd == "git":
        return _analyze_git_segment(args, dry, opaque), next_env_dry
    f_dry, f_help = _scan_flags(args[1:], frozenset(), cmd in _SHORT_N_DRY_CMDS)
    f_help = f_help or (cmd in _HELP_TOOLS and len(args) >= 2 and args[1].lower() == "help")
    return CommandAnalysis(_is_finishing_cmd(cmd, args), dry or f_dry, f_help, opaque), next_env_dry


def analyze_command(command: str, max_len: int | None = MAX_CMD, _depth: int = 0) -> CommandAnalysis:
    """Single-pass POSIX-subset command analyzer. Fail-closed via `opaque=True`."""
    text = command if max_len is None else command[:max_len]
    tokens, parse_error = _lex_shell(text)
    segments, seg_opaque = _split_tokens_to_segments(tokens)
    finishing, dry, help_cmd, opaque, env_dry = False, False, False, parse_error or seg_opaque, False
    for seg in segments:
        res, env_dry = _analyze_segment(seg, env_dry, _depth)
        finishing, dry = finishing or res.finishing, dry or res.dry_run
        help_cmd, opaque = help_cmd or res.help_cmd, opaque or res.opaque
    return CommandAnalysis(finishing, dry, help_cmd, opaque)
