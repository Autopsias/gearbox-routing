#!/usr/bin/env bash
# The slow voice, cache and engine tests on a clean Linux machine (cirun --target voice): they need the voice models, Chromium and ffmpeg,
# and a queue script to read the limits from. On the Mac run them with scripts/pytest-m; nothing here is for a developer machine.
set -euo pipefail
[ -n "${GITHUB_ACTIONS:-}" ] || { echo "voice-tests-remote.sh: only for a CI machine; it installs packages"; exit 2; }
root=$PWD V=$HOME/.cache/video-creator/venv
python3 -m pip install -q uv
uv venv -q --seed --python 3.12 "$V"
export PATH=$V/bin:$PATH
sudo apt-get install -y -qq --no-install-recommends ffmpeg >/dev/null
bash skills/video-creator/scripts/setup.sh
python3 -m playwright install-deps chromium >/dev/null
python3 -m pip install -q pytest pytest-xdist
mkdir -p "$HOME/.claude" "$HOME/ci-media/work"
ln -sfn "$root/scripts" "$HOME/.claude/scripts"
echo '# limits only: LV_MIN_CPU_FREE:-25 LV_MIN_FREE:-20 --cores 4' > "$HOME/ci-media/work/lvlock.sh"
cd skills/video-creator/scripts
# --confcutdir: the repository's conftest skips the engine tests where the voice setup is missing; here it was installed above
# the parity test compares the voice byte for byte with a recording made on macOS; Linux differs in the last digits, so it stays on the Mac
python3 -m pytest -q -p no:cacheprovider --confcutdir=. --deselect test_lv_engine.py::test_engine_narrate_matches_the_old_engine -rfEs test_lv_cache.py test_lv_chapter_cache.py test_lv_render_cache.py test_lv_engine.py test_lv_motion.py "$@"
