#!/usr/bin/env bash
# One headless run of a spec-builder mode on fixtures/<mode>.md (contract 5.2, 5.7).
# usage: run_fixture.sh <mode> <out-dir> [--template <id>] [--no-skill] [--timeout <seconds>]
# The out-dir must be new or empty; the runner refuses a folder that holds anything.
# The out-dir is the endeavour folder E. The skill may write there and nowhere else:
# the write grant is Write/Edit on that absolute path only. The tool rule needs a leading
# double slash for an absolute path.
# --no-skill gives the same input to a run that is not told to follow the skill (negative control).
set -euo pipefail
mode="${1:?mode}"; out="${2:?out-dir}"; shift 2
tpl=""; noskill=0; secs=600
while [ $# -gt 0 ]; do
  case "$1" in
    --template) tpl="$2"; shift 2 ;;
    --no-skill) noskill=1; shift ;;
    --timeout) secs="$2"; shift 2 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done
root="$(cd "$(dirname "$0")/../../.." && pwd)"
fx="skills/spec-builder/fixtures/$mode.md"
[ -f "$root/$fx" ] || { echo "no fixture $fx" >&2; exit 2; }
# A fresh or emptied out-dir only: an old document left there could pass as this run's.
if [ -e "$out" ] && [ -n "$(ls -A "$out" 2>/dev/null)" ]; then
  echo "out-dir $out is not empty: give a fresh or emptied folder" >&2; exit 2
fi
mkdir -p "$out"; out="$(cd "$out" && pwd -P)"
if [ -n "$tpl" ]; then
  input="$(awk -v t="## $tpl" '$0==t{on=1;next} /^## /{on=0} on' "$root/$fx")"
  [ -n "$input" ] || { echo "no section '## $tpl' in $fx" >&2; exit 2; }
else
  input="$(cat "$root/$fx")"
fi
# The skill picks each file's name and place inside E (contract 1: prd and ux write two files,
# research and small-docs add a date or a slug), so the runner names none.
tplnote=""; [ -z "$tpl" ] || tplnote=" Template: $tpl."
where="The endeavour folder E is $out. Write every file inside $out and nothing outside it."
if [ "$noskill" = 1 ]; then
  prompt="Write a $mode document (a short project document) from this owner input, as a headless run: ask nothing.$tplnote $where Owner input, given in the run command and dated $(date +%F):
$input"
else
  prompt="Read and follow skills/spec-builder/SKILL.md. Mode: $mode.$tplnote Intent: create. Path: headless. Read skills/spec-builder/references/engine.md, skills/spec-builder/references/mode-$mode.md and the template first. $where Owner input (this is source S1, given in the run command, dated $(date +%F)):
$input"
fi
# The control runs from the empty out-dir so it cannot find the skill files by looking around.
if [ "$noskill" = 1 ]; then cd "$out"; else cd "$root"; fi
# macOS has no timeout(1); perl alarm bounds the run.
perl -e 'alarm shift; exec @ARGV' "$secs" claude -p "$prompt" --model sonnet --safe-mode --output-format json \
  --max-budget-usd 1 --permission-mode dontAsk \
  --allowedTools Read "Write(/$out/**)" "Edit(/$out/**)" > "$out/run.json"
python3 - "$out" <<'PY'
import json, re, sys, pathlib
out = pathlib.Path(sys.argv[1])
r = json.load(open(out / "run.json"))
reply = r.get("result", "")
(out / "result.txt").write_text(reply)
# The out-dir started empty, so every Markdown file in it is this run's; the log is not a document.
docs = sorted(p for p in out.rglob("*.md") if p.name != "log.md")
if not docs:  # contract 5.7: no file written, so the reply is the document; a bare STATUS line is not one
    # a document has a frontmatter block that closes, and a "# title" line after it
    if not re.match(r"^---\n.*?\n---\n.*^# \S", reply, re.S | re.M):
        sys.exit("no document written, and the reply is not a document (no frontmatter and title)")
    docs = [out / "result.txt"]
print("denied:", [d["tool_input"].get("file_path") for d in r.get("permission_denials", [])])
for f in docs:
    print("document:", f)
PY
