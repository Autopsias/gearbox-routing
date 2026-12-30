#!/usr/bin/env bash
# One-time setup for the video-creator skill. Safe to re-run. Linux or macOS.
set -e
C="${VIDEO_CREATOR_CACHE:-$HOME/.cache/video-creator}"
# reuse models and fonts downloaded by the old lesson-video toolkit
[ -d "$C" ] || [ ! -d "$HOME/.cache/lesson-video/models" ] || mv "$HOME/.cache/lesson-video" "$C"
mkdir -p "$C/fonts" "$C/models"
command -v ffmpeg >/dev/null || { if command -v brew >/dev/null; then brew install ffmpeg; else sudo apt-get install -y ffmpeg; fi; }
# sherpa-onnx pinned: 2.0.0 to 2.0.3 return no audio for the Spanish piper voice (1.13.8 does; tested 2026-12-08)
python3 -m pip install -q kokoro-onnx soundfile soxr playwright "sherpa-onnx==1.13.8" pymupdf numpy opencv-python-headless edge-tts
[ -x "${PW_CHROMIUM:-}" ] || [ -n "$PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD" ] || python3 -m playwright install chromium
G=https://github.com
get(){ [ -s "$2" ] || curl -fsSL -o "$2" "$1"; }
get $G/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx "$C/models/kokoro-v1.0.onnx"
get $G/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin  "$C/models/voices-v1.0.bin"
if [ ! -d "$C/models/whisper" ]; then
  curl -fsSL $G/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-whisper-base.en.tar.bz2 | tar xj -C "$C/models"
  mv "$C/models/sherpa-onnx-whisper-base.en" "$C/models/whisper"; fi
if [ ! -d "$C/models/whisper-small" ]; then  # checks Portuguese, Spanish and other languages
  curl -fsSL $G/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-whisper-small.tar.bz2 | tar xj -C "$C/models"
  mv "$C/models/sherpa-onnx-whisper-small" "$C/models/whisper-small"; rm -f "$C/models/whisper-small/"small-{en,de}coder.onnx; fi
if [ ! -s "$C/fonts/InterVariable.ttf" ]; then
  T=$(mktemp -d); curl -fsSL -o "$T/i.zip" $G/rsms/inter/releases/download/v4.1/Inter-4.1.zip
  unzip -q -o -j "$T/i.zip" InterVariable.ttf InterVariable-Italic.ttf -d "$C/fonts"; fi
if [ ! -s "$C/fonts/JetBrainsMono.ttf" ]; then
  T=$(mktemp -d); curl -fsSL -o "$T/j.zip" $G/JetBrains/JetBrainsMono/releases/download/v2.304/JetBrainsMono-2.304.zip
  unzip -q -o -j "$T/j.zip" "fonts/variable/JetBrainsMono\[wght\].ttf" -d "$T" && mv "$T/JetBrainsMono[wght].ttf" "$C/fonts/JetBrainsMono.ttf"; fi
echo "video-creator ready: $C"
