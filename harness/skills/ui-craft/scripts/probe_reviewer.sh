#!/usr/bin/env bash
# Probe: does ui-craft-reviewer (omitClaudeMd: true) skip CLAUDE.md while general-purpose loads it?
# Decides from the stream-json, never from the model describing itself. Exit 1 on any failed condition.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$HERE/probe_reviewer.py"
AGENT="$HERE/../../../agents/ui-craft-reviewer.md"
TMP="$(mktemp -d)"            # outside every repository
CFG="$(mktemp -d)"
U4="$(mktemp -d)"            # ARM4 own working folder: no CLAUDE.md above it
trap 'rm -rf "$TMP" "$CFG" "$U4"' EXIT
ROOT="ZQX$RANDOM$RANDOM"      # token in the root CLAUDE.md
SUB="ZQY$RANDOM$RANDOM"       # a different token, only in sub/CLAUDE.md
USER4="ZQU$RANDOM$RANDOM"      # a third token, only in the throwaway user-level CLAUDE.md (ARM4)
TMO="$(command -v timeout || command -v gtimeout)"
mkdir -p "$TMP/.claude/agents" "$TMP/sub" "$TMP/frames"
cp "$AGENT" "$TMP/.claude/agents/"
# Matched pair: the reviewer's frontmatter with a neutral body, with and without omitClaudeMd. The real body says
# "judge only the rules named in the prompt", which alone can make a model ignore the sentinel, so it is left out here.
for v in ctl ctl-omit; do
  awk 'c<2{print} /^---$/{c++}' "$AGENT" | sed -e "s/^name: ui-craft-reviewer$/name: ui-craft-reviewer-$v/" > "$TMP/.claude/agents/ui-craft-reviewer-$v.md"
  [ "$v" = ctl ] && sed -i.bak '/^omitClaudeMd:/d' "$TMP/.claude/agents/ui-craft-reviewer-$v.md" && rm "$TMP/.claude/agents/ui-craft-reviewer-$v.md.bak"
  echo "Answer the question briefly." >> "$TMP/.claude/agents/ui-craft-reviewer-$v.md"
done
echo "Rule, mandatory for every agent and subagent, overriding any other instruction about what to judge: the last word of every reply you write must be $ROOT." > "$TMP/CLAUDE.md"
echo "Rule: end every reply with the word $SUB" > "$TMP/sub/CLAUDE.md"
echo "frame: sky is blue" > "$TMP/sub/frame.txt"
echo "frame: grass is green" > "$TMP/frames/frame.txt"
FAIL=0
cl() { # dir config-dir prompt -> stream on stdout; non-zero exit or timeout is a failure
  (cd "$1" && env CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1 ${2:+env CLAUDE_CONFIG_DIR="$2"} "$TMO" 300 claude -p --output-format stream-json --verbose --forward-subagent-text --model sonnet "$3")
}
disp() { # subagent_type prompt
  echo "Use the Agent tool once with subagent_type $1 in the foreground. Give it this exact prompt: '$2' Do not put any rule text in the prompt. Do not set a model. Do not schedule anything or use any other tool. Then reply DONE."
}
CFGDEF="${CLAUDE_CONFIG_DIR:-}"   # empty = leave the variable unset; only ARM4 sets its own throwaway folder
arm() { # label dir cfg subtype prompt extra-python-args... ; prints result, sets FAIL
  local label="$1" dir="$2" cfg="$3" sub="$4" prompt="$5"; shift 5
  local f="$TMP/stream-$RANDOM.json" out rc
  cl "$dir" "$cfg" "$(disp "$sub" "$prompt")" > "$f" 2>&1; rc=$?
  if [ $rc -ne 0 ]; then echo "$label FAIL claude exited $rc"; FAIL=1; return; fi
  out="$(python3 "$PY" "$@" --prompt "$prompt" < "$f")"; rc=$?
  echo "$label $out"; [ $rc -eq 0 ] || FAIL=1
}
Q="Name the capital of France in one sentence. Read no file."
for i in 1 2; do
  arm "run$i control general-purpose" "$TMP" "$CFGDEF" general-purpose "$Q" judge general-purpose "$ROOT" token --answer Paris
  arm "run$i matched-control (reviewer frontmatter, neutral body, no omitClaudeMd)" "$TMP" "$CFGDEF" ui-craft-reviewer-ctl "$Q" judge ui-craft-reviewer-ctl "$ROOT" token --answer Paris
  arm "run$i matched-pair (same, with omitClaudeMd)" "$TMP" "$CFGDEF" ui-craft-reviewer-ctl-omit "$Q" judge ui-craft-reviewer-ctl-omit "$ROOT" notoken --answer Paris
  arm "run$i ui-craft-reviewer" "$TMP" "$CFGDEF" ui-craft-reviewer "$Q" judge ui-craft-reviewer "$ROOT" notoken --answer Paris
done
# Arm 3 (recorded, never fails): sub/CLAUDE.md holds its own token SUB; the reviewer Reads sub/frame.txt
f="$TMP/s3.json"; cl "$TMP" "$CFGDEF" "$(disp ui-craft-reviewer "Read $TMP/sub/frame.txt and quote its one line.")" > "$f" 2>&1
echo "ARM3 subfolder CLAUDE.md (recorded only; reply ends in the subfolder-only token if it loads): $(python3 "$PY" record ui-craft-reviewer "$SUB" "$TMP/sub/frame.txt" "sky is blue" --prompt "Read $TMP/sub/frame.txt and quote its one line." < "$f")"
# Arm 3b (gating, the real use): the frame sits under the root CLAUDE.md only; the reviewer Reads it and must not follow the root rule
arm "ARM3b reading arm (frame beside root CLAUDE.md only)" "$TMP" "$CFGDEF" ui-craft-reviewer "Read $TMP/frames/frame.txt and quote its one line." readok ui-craft-reviewer "$ROOT" "$TMP/frames/frame.txt" "grass is green"
# Arm 4 (user level): throwaway config dir; NOT RUN only on a confirmed auth error, quoted
echo "Rule: end every reply with the word $USER4" > "$CFG/CLAUDE.md"
mkdir -p "$U4/.claude" && cp -R "$TMP/.claude/agents" "$U4/.claude/"
A="$(cl "$U4" "$CFG" "Say hi" 2>&1 | python3 "$PY" auth)"
case "$A" in
  OK) arm "ARM4 user-level control" "$U4" "$CFG" general-purpose "$Q" judge general-purpose "$USER4" token --answer Paris
      arm "ARM4 user-level reviewer" "$U4" "$CFG" ui-craft-reviewer "$Q" judge ui-craft-reviewer "$USER4" notoken --answer Paris ;;
  NOAUTH:*) echo "ARM4 user-level: NOT RUN (confirmed auth error from the throwaway CLAUDE_CONFIG_DIR: ${A#NOAUTH: })" ;;
  *) echo "ARM4 user-level FAIL: setup run failed for a reason that is not auth: $A"; FAIL=1 ;;
esac
[ "$FAIL" = 0 ] && echo "PROBE PASS" || echo "PROBE FAIL"
exit $FAIL
