# Auto-generated commit message heuristics

## Contents
- [Best Practices Reference](#best-practices-reference)
- [Good vs Bad Examples](#good-vs-bad-examples)
- [Generation logic](#generation-logic)

Read this when `USER_PROVIDED_MESSAGE` is empty (no message was supplied) — this is the
branch-only logic for synthesizing a Conventional Commits message from the staged diff.
When the user DID provide a message, skip this file entirely; the caller only needs the
validation block still inline in `commit-orchestrate.md` STEP 6.

## Best Practices Reference
Following Conventional Commits (conventionalcommits.org) and Git project standards:
- **Subject**: Imperative mood, ≤50 chars, no period, format: `<type>[scope]: <description>`
- **Body**: Explain WHY (not HOW), wrap at 72 chars, separate from subject with blank line
- **Footer**: Reference issues (`Closes #123`), note breaking changes
- **Types**: feat, fix, docs, style, refactor, perf, test, build, ci, chore

## Good vs Bad Examples
❌ BAD: "fix: address quality issues in auth.py" (vague, focuses on file not change)
✅ GOOD: "feat(auth): implement JWT refresh token endpoint" (specific, clear type/scope)

❌ BAD: "updated code" (past tense, no detail)
✅ GOOD: "refactor(api): simplify error handling middleware" (imperative, descriptive)

## Generation logic

```bash
echo "🤖 Generating intelligent commit message..."

# Analyze staged changes to determine type and scope
git diff --cached --name-only > /tmp/co-changed-$$.txt
git diff --cached --diff-filter=A --name-only | wc -l | tr -d ' ' > /tmp/co-cnt-$$.txt; IFS= read -r ADDED_FILES < /tmp/co-cnt-$$.txt
git diff --cached --diff-filter=M --name-only | wc -l | tr -d ' ' > /tmp/co-cnt-$$.txt; IFS= read -r MODIFIED_FILES < /tmp/co-cnt-$$.txt
git diff --cached --diff-filter=D --name-only | wc -l | tr -d ' ' > /tmp/co-cnt-$$.txt; IFS= read -r DELETED_FILES < /tmp/co-cnt-$$.txt
grep -cE "(test_|_test\.py|\.test\.|\.spec\.)" /tmp/co-changed-$$.txt > /tmp/co-cnt-$$.txt || printf '0\n' > /tmp/co-cnt-$$.txt; IFS= read -r TEST_FILES < /tmp/co-cnt-$$.txt
rm -f /tmp/co-cnt-$$.txt

# Detect commit type based on file patterns
TYPE="chore"  # default
SCOPE=""

if grep -qE "^docs/" /tmp/co-changed-$$.txt; then
  TYPE="docs"
elif grep -qE "^test/|^tests/|test_|_test\.py" /tmp/co-changed-$$.txt; then
  TYPE="test"
elif grep -qE "\.github/|ci/|\.gitlab-ci" /tmp/co-changed-$$.txt; then
  TYPE="ci"
elif [ "$ADDED_FILES" -gt 0 ] && [ "$TEST_FILES" -gt 0 ]; then
  TYPE="feat"  # New files + tests = feature
elif [ "$MODIFIED_FILES" -gt 0 ] && git diff --cached | grep -qE "^\+.*def |^\+.*class "; then
  # New functions/classes without breaking existing = likely feature
  if git diff --cached | grep -qE "^\-.*def |^\-.*class "; then
    TYPE="refactor"  # Modifying existing functions/classes
  else
    TYPE="feat"
  fi
elif git diff --cached | grep -qE "^\+.*#.*fix|^\+.*#.*bug"; then
  TYPE="fix"
elif git diff --cached | grep -qE "performance|optimize|speed"; then
  TYPE="perf"
fi

# Detect scope from directory structure
IFS= read -r FIRST_CHANGED < /tmp/co-changed-$$.txt || FIRST_CHANGED=""
PRIMARY_DIR="${FIRST_CHANGED%%/*}"
if [ "$PRIMARY_DIR" != "" ] && [ "$PRIMARY_DIR" != "." ] && [[ "$FIRST_CHANGED" == */* ]]; then
  # Extract meaningful scope (e.g., "auth" from "src/auth/login.py")
  REST_PATH="${FIRST_CHANGED#*/}"
  SCOPE_CANDIDATE="${REST_PATH%%/*}"
  if [ "$SCOPE_CANDIDATE" != "" ] && [ ${#SCOPE_CANDIDATE} -lt 15 ]; then
    SCOPE="($SCOPE_CANDIDATE)"
  fi
fi

# Extract issue number from branch name
git branch --show-current > /tmp/co-branch-$$.txt
IFS= read -r BRANCH_NAME < /tmp/co-branch-$$.txt
rm -f /tmp/co-branch-$$.txt
ISSUE_REF=""
if [[ "$BRANCH_NAME" =~ \#([0-9]+) ]] || [[ "$BRANCH_NAME" =~ issue[-_]([0-9]+) ]]; then
  ISSUE_NUM="${BASH_REMATCH[1]}"
  ISSUE_REF="Closes #$ISSUE_NUM"
elif [[ "$BRANCH_NAME" =~ story/([0-9]+\.[0-9]+) ]]; then
  STORY_NUM="${BASH_REMATCH[1]}"
  ISSUE_REF="Story $STORY_NUM"
fi

# Generate meaningful subject from code analysis
# Use git diff to find key changes (function names, class names, imports)
git diff --cached | grep -E "^\+.*def |^\+.*class |^\+.*import " | head -3 | sed 's/^+//' | sed 's/def //' | sed 's/class //' | sed 's/import //' | tr '\n' ', ' | sed 's/,$//' > /tmp/co-key-changes-$$.txt || true
KEY_CHANGES=""
IFS= read -r KEY_CHANGES < /tmp/co-key-changes-$$.txt || true
rm -f /tmp/co-key-changes-$$.txt

# Create descriptive subject (fallback to file-based if no key changes)
if [ -n "$KEY_CHANGES" ] && [ ${#KEY_CHANGES} -lt 40 ]; then
  SUBJECT="implement ${KEY_CHANGES}"
else
  PRIMARY_FILE="${FIRST_CHANGED##*/}"
  MODULE_NAME="${PRIMARY_FILE%.py}"
  MODULE_NAME="${MODULE_NAME//_/ }"
  SUBJECT="update ${MODULE_NAME} module"
fi

# Enforce 50-char limit on subject
FULL_SUBJECT="${TYPE}${SCOPE}: ${SUBJECT}"
if [ ${#FULL_SUBJECT} -gt 50 ]; then
  # Truncate subject intelligently
  (( MAX_DESC_LEN = 50 - ${#TYPE} - ${#SCOPE} - 2 ))
  SUBJECT="${SUBJECT:0:$MAX_DESC_LEN}"
  FULL_SUBJECT="${TYPE}${SCOPE}: ${SUBJECT}"
fi

# Generate commit body (WHY, not HOW)
COMMIT_BODY="Improves code quality and maintainability by addressing:"
if grep -qE "test" /tmp/co-changed-$$.txt; then
  COMMIT_BODY="${COMMIT_BODY}\n- Test coverage and reliability"
fi
rm -f /tmp/co-changed-$$.txt
if git diff --cached | grep -qE "type:|->"; then
  COMMIT_BODY="${COMMIT_BODY}\n- Type safety and error handling"
fi
if git diff --cached | grep -qE "import"; then
  COMMIT_BODY="${COMMIT_BODY}\n- Module organization and dependencies"
fi

# Construct full commit message
COMMIT_MSG="${FULL_SUBJECT}\n\n${COMMIT_BODY}"
if [ -n "$ISSUE_REF" ]; then
  COMMIT_MSG="${COMMIT_MSG}\n\n${ISSUE_REF}"
fi

# Validate message quality
if echo "$FULL_SUBJECT" | grep -qiE "stuff|things|update code|fix bug|changes"; then
  echo "⚠️  WARNING: Generated commit message may be too vague"
  echo "Consider providing specific message via: /commit-orchestrate 'type(scope): specific description'"
fi

echo "📝 Generated commit message:"
echo "$COMMIT_MSG"
```
