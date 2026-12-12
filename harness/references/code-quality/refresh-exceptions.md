# --refresh-exceptions branch

Read this ONLY when `$ARGUMENTS` contains `--refresh-exceptions`. This flag runs a
single self-contained action (regenerate exception baselines) and exits immediately —
it does not participate in the rest of the command's analysis/fix/report flow.

If `--refresh-exceptions` flag provided, ONLY refresh exception files and exit:

Both baselines are refreshed (same behavior as the post-`--fix` refresh in
`analysis-rules.md` — the two paths must not diverge):

```bash
echo "=== REFRESHING EXCEPTION BASELINES ==="

# Count before
grep -c '"file":' .file-size-exceptions 2>/dev/null > /tmp/cq-before-file-$$.txt || printf '0\n' > /tmp/cq-before-file-$$.txt
IFS= read -r BEFORE_FILE < /tmp/cq-before-file-$$.txt
python3 -c "import json; print(len(json.load(open('.function-length-exceptions')).get('exceptions',{})))" 2>/dev/null > /tmp/cq-before-func-$$.txt || printf '0\n' > /tmp/cq-before-func-$$.txt
IFS= read -r BEFORE_FUNC < /tmp/cq-before-func-$$.txt
rm -f /tmp/cq-before-file-$$.txt /tmp/cq-before-func-$$.txt

# Regenerate file size exceptions
if [ -f ~/.claude/scripts/quality/check_file_sizes.py ]; then
    if command -v uv &> /dev/null; then
        uv run --no-project python ~/.claude/scripts/quality/check_file_sizes.py --project "$PWD" --generate-baseline
    else
        python3 ~/.claude/scripts/quality/check_file_sizes.py --project "$PWD" --generate-baseline
    fi
fi

# Regenerate function length exceptions
if [ -f ~/.claude/scripts/quality/check_function_lengths.py ]; then
    if command -v uv &> /dev/null; then
        uv run --no-project python ~/.claude/scripts/quality/check_function_lengths.py --project "$PWD" --generate-baseline
    else
        python3 ~/.claude/scripts/quality/check_function_lengths.py --project "$PWD" --generate-baseline
    fi
fi

# Count after
grep -c '"file":' .file-size-exceptions 2>/dev/null > /tmp/cq-after-file-$$.txt || printf '0\n' > /tmp/cq-after-file-$$.txt
IFS= read -r AFTER_FILE < /tmp/cq-after-file-$$.txt
python3 -c "import json; print(len(json.load(open('.function-length-exceptions')).get('exceptions',{})))" 2>/dev/null > /tmp/cq-after-func-$$.txt || printf '0\n' > /tmp/cq-after-func-$$.txt
IFS= read -r AFTER_FUNC < /tmp/cq-after-func-$$.txt
rm -f /tmp/cq-after-file-$$.txt /tmp/cq-after-func-$$.txt

(( REMOVED_FILE = BEFORE_FILE - AFTER_FILE )) || true
(( REMOVED_FUNC = BEFORE_FUNC - AFTER_FUNC )) || true
echo ""
echo "Exception file updates:"
echo "  File size:       $BEFORE_FILE -> $AFTER_FILE ($REMOVED_FILE stale entries removed)"
echo "  Function length: $BEFORE_FUNC -> $AFTER_FUNC ($REMOVED_FUNC stale entries removed)"
echo ""
echo "Done. Exception files updated."
```

Exit after refresh (no other steps executed).
