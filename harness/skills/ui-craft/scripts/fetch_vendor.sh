#!/usr/bin/env bash
# Put a pinned vendored tree at vendor/<name> when it is missing (a copy that
# does not ship it, for example the public export: Stageshow's artwork is not MIT).
# Usage: fetch_vendor.sh [name]   (default: stageshow; names are in vendor.json)
# Downloads upstream at the pinned commit and refuses a tree whose git hash is
# not the pinned one. No-op when the folder exists.
set -euo pipefail
SKILL="$(cd "$(dirname "$0")/.." && pwd)"
NAME="${1:-stageshow}"
V="$SKILL/vendor/$NAME"
[ -d "$V" ] && { echo "$V"; exit 0; }
read -r repo pin path tree < <(python3 -c 'import json,sys
for e in json.load(open(sys.argv[1])):
    if e["name"]==sys.argv[2]: print(e["repo"], e["pin"], e["path"], e["tree"]); break
else: sys.exit("fetch_vendor: no entry named "+sys.argv[2])' "$SKILL/vendor.json" "$NAME")
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
git -C "$tmp" init -q
# FETCH_URL_BASE lets a test point at a local bare repo; the default is GitHub.
git -C "$tmp" fetch -q --depth 1 "${FETCH_URL_BASE:-https://github.com}/$repo.git" "$pin"
got="$(git -C "$tmp" rev-parse "FETCH_HEAD:$path")"
[ "$got" = "$tree" ] || { echo "fetch_vendor: $repo@$pin:$path has tree $got, pinned $tree; refusing" >&2; exit 1; }
mkdir -p "$V.part" && git -C "$tmp" archive FETCH_HEAD "$path" | tar -x -C "$V.part" --strip-components=$(awk -F/ '{print NF}' <<<"$path")
mv "$V.part" "$V"
echo "$V"
