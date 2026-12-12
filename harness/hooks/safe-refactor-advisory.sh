#!/bin/bash
# Safe Refactor Advisory Hook
# Detects potential file splitting/refactoring and blocks direct Write calls so the safe-refactor workflow is used.
#
# Returns:
# - exit 0: Continue with original operation
# - exit 2: Block operation and report the reason on stderr

set -euo pipefail

refuse() {  # one fixed line on stderr that names what is wrong; never a value parsed from the input
    echo "safe-refactor-advisory: refusing this Write: $1" >&2
    exit 2
}

read_write() {
    # Hook receives tool info via stdin as JSON
    INPUT=$(cat) || refuse "its hook input could not be read"

    # Validate every record before reading any value. Fail closed (plans fail-closed-guards-2026-12-08
    # and fail-closed-followups-2026-12-09): text that is not JSON, a scalar, a tool_input that is not
    # an object (null included) or a file_path that is not a string (false and null included) is refused.
    # Empty input, an array, null, an object with no tool_input or no file_path, and an empty file_path
    # carry no tool call and pass (declared allows in scripts/fail_closed_guards.json).
    command -v jq >/dev/null || refuse "jq is not installed"
    BAD=$(printf '%s' "$INPUT" | jq -r '
        if type == "object" then
            if has("tool_input") | not then empty
            elif (.tool_input | type) != "object" then "tool_input"
            elif .tool_input | has("file_path") | not then empty
            elif (.tool_input.file_path | type) != "string" then "file_path"
            else empty end
        elif type == "array" or type == "null" then empty
        else "input" end' 2>/dev/null) || refuse "the hook input is not valid JSON"
    case "${BAD%%$'\n'*}" in
        "") ;;
        tool_input) refuse "tool_input is not an object" ;;
        file_path) refuse "tool_input.file_path is not a string" ;;
        *) refuse "the hook input is not a JSON object" ;;
    esac

    FILE_PATH=$(printf '%s' "$INPUT" | jq -r 'if type == "object" then .tool_input.file_path // empty else empty end' \
        2>/dev/null) || refuse "the hook input is not valid JSON"

    if [[ -z "$FILE_PATH" ]]; then
        # No tool call or no file_path key or an empty file_path, continue
        exit 0
    fi
}

# Check if this looks like a module refactoring scenario
is_refactor_scenario() {
    # Indicators of file splitting:
    case "$FILENAME" in
        __init__.py|index.ts|index.js|mod.rs)
            # Creating a facade file - likely splitting a module
            # Check if parent directory name matches an existing file

            # Check for existing file that would be split
            # Only treat this as a split when an actual sibling source file
            # of the same name exists (i.e. <dirname>.py is being turned into
            # <dirname>/__init__.py). The previous broad `grep "from.*<dir>"`
            # heuristic false-positived on every NEW package whose directory
            # name appeared as a substring of any unrelated import.
            if [[ -f "${grandparent}/${parent_name}.py" ]] || \
               [[ -f "${grandparent}/${parent_name}.ts" ]] || \
               [[ -f "${grandparent}/${parent_name}.go" ]] || \
               [[ -f "${grandparent}/${parent_name}.rs" ]]; then
                return 0
            fi
            ;;
        _legacy.py|_legacy.ts|_legacy.js|internal.py|internal.go|internal.rs)
            # Creating legacy/internal file - definitely a refactor
            return 0
            ;;
    esac

    # Check if creating files in a new directory that mirrors an existing file
    if [[ ! -d "$DIR" ]]; then
        if [[ -f "${grandparent}/${parent_name}.py" ]] || \
           [[ -f "${grandparent}/${parent_name}.ts" ]]; then
            return 0
        fi
    fi

    return 1
}

# Codex sends all absolute destination paths in one call. Claude sends one JSON Write on stdin.
if [[ "${1:-}" == --paths ]]; then
    shift
else
    read_write
    set -- "$FILE_PATH"
fi
for target in "$@"; do
    FILENAME=${target##*/}
    DIR=${target%/*}
    if [[ "$DIR" == "$target" ]]; then DIR=.; fi
    if [[ -z "$DIR" ]]; then DIR=/; fi
    parent_name=${DIR##*/}
    grandparent=${DIR%/*}
    if [[ "$grandparent" == "$DIR" ]]; then grandparent=.; fi
    if ! is_refactor_scenario; then continue; fi
    cat >&2 << EOF
Blocked write of $FILENAME in $DIR: this looks like a file split that can break tests.
Use the safe-refactor agent instead.
If you are the safe-refactor agent, follow agents/references/safe-refactor/facade-pattern.md, which creates this file with mv and cat > in Bash.
EOF
    exit 2  # Block operation and send stderr reason to Claude
done

# Not a refactor scenario, continue normally
exit 0
