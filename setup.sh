#!/usr/bin/env bash
# setup.sh -- one-shot environment setup for the Dubstitute app on macOS.
#
# For every dependency (ffmpeg, yt-dlp, piper, faster-whisper, requests):
# check it actually works first -- if so, skip it and move straight to the
# next one, no re-downloading or re-installing. Only if the check fails
# does it install (or reinstall), then re-check. Safe to run any number of
# times; a second run with everything already in place is fast.
#
# Usage:
#   chmod +x setup.sh
#   ./setup.sh

set -euo pipefail

# Recent Homebrew versions ask "Do you want to proceed with the
# installation? [y/n]" before installing a formula's dependencies. That's
# fine in an interactive terminal, but this script is meant to run
# unattended (double-clicked), so left alone it just hangs forever waiting
# for input nobody's there to give. HOMEBREW_NO_ASK skips that prompt.
# HOMEBREW_NO_AUTO_UPDATE skips Homebrew's own self-update check, which
# just wastes time on every run once ffmpeg is already installed.
export HOMEBREW_NO_ASK=1
export HOMEBREW_NO_AUTO_UPDATE=1

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
ok()   { echo -e "${GREEN}OK${NC}    $1"; }
info() { echo -e "      $1"; }
warn() { echo -e "${YELLOW}WARN${NC}  $1"; }
fail() { echo -e "${RED}FAIL${NC}  $1"; exit 1; }

# Retries a flaky (usually network-dependent) command a few times with a
# short pause between attempts, instead of failing on one transient hiccup.
retry() {
  local attempt=1
  local max=3
  until "$@"; do
    if [[ $attempt -ge $max ]]; then
      return 1
    fi
    warn "step failed (attempt $attempt/$max) -- retrying in 3s..."
    attempt=$((attempt + 1))
    sleep 3
  done
}

# Core pattern: check first: if it already works, skip; if not, install
# then check again. `check_fn` and `install_fn` are function names.
ensure() {
  local name="$1" check_fn="$2" install_fn="$3"
  if "$check_fn" >/dev/null 2>&1; then
    ok "$name already installed and working -- skipping"
    return 0
  fi
  info "$name missing or not working -- installing..."
  if ! "$install_fn"; then
    fail "couldn't install $name -- see the output above for why."
  fi
  if "$check_fn" >/dev/null 2>&1; then
    ok "$name installed and verified"
  else
    fail "$name was installed but still doesn't work. With the venv active ('source venv/bin/activate'), try running it directly to see the real error underneath this message."
  fi
}

# Like ensure(), but a failure here warns and moves on instead of aborting
# the whole setup -- for optional dependencies (the cloned-voice feature)
# where the rest of the app should keep working either way. Unlike
# ensure(), the final verification's real error output is captured and
# printed on failure (instead of thrown away) -- optional installs involve
# more moving parts than the core ones above, so seeing *why* it still
# doesn't work matters here.
ensure_optional() {
  local name="$1" check_fn="$2" install_fn="$3"
  if "$check_fn" >/dev/null 2>&1; then
    ok "$name already installed and working -- skipping"
    return 0
  fi
  info "$name missing or not working -- installing..."
  if ! "$install_fn"; then
    warn "couldn't install $name -- the cloned-voice option won't work, but the rest of the app is unaffected. Re-run ./setup.sh later to retry."
    return 1
  fi
  local check_output
  if check_output="$("$check_fn" 2>&1)"; then
    ok "$name installed and verified"
  else
    warn "$name installed but still doesn't work -- the cloned-voice option won't work, but the rest of the app is unaffected."
    warn "the actual error was:"
    echo "$check_output" | tail -15 | sed 's/^/      /'
    return 1
  fi
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_VERSION="$(cat "$SCRIPT_DIR/VERSION" 2>/dev/null || echo "unknown")"

echo "== Dubstitute v$APP_VERSION setup =="
echo

# OS check ------------------------------------------------------------------
if [[ "$(uname)" != "Darwin" ]]; then
  warn "This script is written for macOS. It may still work elsewhere as long as you have ffmpeg and python3.10+ already, but you're off the tested path."
fi

# Homebrew (hard prerequisite -- we don't auto-install this one) ------------
if ! command -v brew >/dev/null 2>&1; then
  fail "Homebrew not found. Install it from https://brew.sh first (paste the command from that page into Terminal), then re-run ./setup.sh"
fi
ok "Homebrew found"

# ffmpeg ----------------------------------------------------------------------
check_ffmpeg()   { ffmpeg -version && ffprobe -version; }
install_ffmpeg() { retry brew install ffmpeg; }
ensure "ffmpeg" check_ffmpeg install_ffmpeg

# python3.11 -- the whole app (including the optional cloned-voice feature,
# which needs 3.10+) runs on this now, instead of whatever old system
# python3 happens to be on PATH (was 3.9, too old for that feature; and
# newer than 3.11 isn't reliably supported by it yet either, so 3.11 is the
# deliberate target, not just "whatever's newest"). ------------------------
check_python311()   { command -v python3.11 >/dev/null 2>&1 && python3.11 -c ""; }
install_python311() { retry brew install python@3.11; }
ensure "python3.11" check_python311 install_python311
PY_BIN="$(command -v python3.11)"
PY_VERSION="$("$PY_BIN" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
ok "using python$PY_VERSION at $PY_BIN"

# Virtual environment ---------------------------------------------------------
VENV_DIR="$SCRIPT_DIR/venv"
venv_is_current() {
  [[ -d "$VENV_DIR" ]] || return 1
  "$VENV_DIR/bin/python3" -c "" >/dev/null 2>&1 || return 1
  # a venv built on an older Dubstitute version may exist here on Python
  # 3.9 -- packages installed under one Python version's venv don't work
  # from another, so that has to be rebuilt, not just "found and skipped".
  "$VENV_DIR/bin/python3" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
}
if venv_is_current; then
  ok "virtual environment already set up on python3.11 -- skipping"
else
  if [[ -d "$VENV_DIR" ]]; then
    info "Existing virtual environment is on an older Python -- rebuilding it on python3.11 (this re-installs everything below once)..."
  else
    info "Creating virtual environment at ./venv ..."
  fi
  rm -rf "$VENV_DIR"
  "$PY_BIN" -m venv "$VENV_DIR"
  ok "virtual environment created on python3.11"
fi

# A venv records the folder it was made in, inside its scripts (activate,
# pip, yt-dlp, piper...). If the Dubstitute folder is renamed or moved, those
# all still point at the old place and break ("pip: command not found").
# Rewrite them to the folder's current location instead of rebuilding the
# whole venv (which would mean re-downloading several GB).
relocate_venv() {
  "$PY_BIN" - "$VENV_DIR" <<'PYEOF'
import os, re, sys
venv = sys.argv[1]
act = os.path.join(venv, "bin", "activate")
try:
    text = open(act, encoding="utf-8").read()
except OSError:
    sys.exit(0)
# e.g. VIRTUAL_ENV="/Users/me/old place/venv" (3.11) or
#      export VIRTUAL_ENV='/Users/me/old place/venv' (3.13)
m = re.search(r'^\s*(?:export\s+)?VIRTUAL_ENV=["\']?(/[^"\'\n]+?)["\']?\s*$', text, re.M)
old = m.group(1) if m else None
if not old or os.path.realpath(old) == os.path.realpath(venv) or os.path.isdir(old):
    sys.exit(0)  # not moved (or the old copy still exists: leave it alone)
print(f"INFO  The Dubstitute folder was moved or renamed -- updating the virtual environment for its new location...")
changed = 0
bindir = os.path.join(venv, "bin")
for name in os.listdir(bindir):
    path = os.path.join(bindir, name)
    if os.path.islink(path) or not os.path.isfile(path):
        continue
    try:
        data = open(path, "rb").read()
    except OSError:
        continue
    if b"\0" in data[:1024] or old.encode() not in data:
        continue
    st = os.stat(path)
    with open(path, "wb") as f:
        f.write(data.replace(old.encode(), venv.encode()))
    os.chmod(path, st.st_mode)
    changed += 1
print(f"OK    updated {changed} file(s) in ./venv for the new folder location")
PYEOF
}
relocate_venv || warn "couldn't update the virtual environment for the new folder location -- continuing anyway."

# shellcheck disable=SC1091
source "$VENV_DIR/bin/activate"
# Belt and braces: always use this folder's venv, even if activate disagrees.
export VIRTUAL_ENV="$VENV_DIR"
export PATH="$VENV_DIR/bin:$PATH"
hash -r
# Always the venv's own pip, via its Python (works even if the pip launcher
# script itself is broken).
pip() { "$VENV_DIR/bin/python3" -m pip "$@"; }

# On a fresh venv, pip itself is often an old bundled version and nags with
# a "you should consider upgrading" warning on every install below. Just
# upgrade it silently instead of leaving that warning to stare back at you.
if [[ ! -f "$VENV_DIR/.pip_upgraded" ]]; then
  info "Updating pip..."
  if retry pip install --quiet --upgrade pip; then
    touch "$VENV_DIR/.pip_upgraded"
    ok "pip updated"
  else
    warn "couldn't update pip -- continuing anyway, the installs below still work fine on the older version."
  fi
fi

# Python packages, each checked individually so an already-installed one
# never gets re-downloaded -----------------------------------------------
check_yt_dlp()   { yt-dlp --version; }
install_yt_dlp() { retry pip install --quiet "yt-dlp[default]"; }
ensure "yt-dlp" check_yt_dlp install_yt_dlp

# yt-dlp is the one exception to "never re-download": YouTube changes its
# site every few weeks and an old yt-dlp quietly stops working ("This video
# is unavailable", missing formats, HTTP 403...). So check for a newer one
# on every launch -- it's a small, quick download when there is one. A
# failure (e.g. offline) just keeps the version already installed.
info "Checking for a newer yt-dlp (YouTube changes often, so this stays current)..."
if pip install --quiet --upgrade "yt-dlp[default]" >/dev/null 2>&1; then
  ok "yt-dlp is up to date ($(yt-dlp --version 2>/dev/null))"
else
  warn "couldn't check for a yt-dlp update (offline?) -- keeping version $(yt-dlp --version 2>/dev/null)."
fi

# deno -- yt-dlp now needs a JavaScript runtime to unlock all of YouTube's
# video formats (without one, some videos fail or come down in low quality).
# Optional: a failure here warns and moves on.
if command -v deno >/dev/null 2>&1; then
  ok "deno (JavaScript runtime for yt-dlp) already installed -- skipping"
else
  info "Installing deno (a JavaScript runtime yt-dlp uses to read YouTube's pages)..."
  if retry brew install deno >/dev/null; then
    ok "deno installed"
  else
    warn "couldn't install deno -- YouTube downloads still mostly work without it, but some videos may fail."
  fi
fi

check_piper()   { piper --help; }
install_piper() { retry pip install --quiet piper-tts; }
ensure "piper" check_piper install_piper

# Piper's default voice model -- Piper does NOT auto-download voice models
# on first use, it only fetches them via a separate `download_voices`
# command. Do that now (once), so the very first dub someone runs doesn't
# stall/fail on a hidden download -- app.py/redub.py look for it in this
# same ./piper_voices folder.
PIPER_VOICES_DIR="$SCRIPT_DIR/piper_voices"
check_piper_voice()   { [[ -f "$PIPER_VOICES_DIR/en_US-bryce-medium.onnx" ]]; }
install_piper_voice() {
  mkdir -p "$PIPER_VOICES_DIR"
  retry python3 -m piper.download_voices en_US-bryce-medium --data-dir "$PIPER_VOICES_DIR"
}
ensure "Piper's default voice (en_US-bryce-medium)" check_piper_voice install_piper_voice

check_faster_whisper()   { python3 -c "import faster_whisper"; }
install_faster_whisper() { retry pip install --quiet faster-whisper; }
ensure "faster-whisper (this one's the big download, give it a few minutes the first time)" check_faster_whisper install_faster_whisper

check_requests()   { python3 -c "import requests"; }
install_requests() { retry pip install --quiet requests; }
ensure "requests" check_requests install_requests

# pypdf -- pulls the text out of PDFs for the "Read a PDF aloud" tab. Small,
# pure Python, no extra system packages needed.
check_pypdf()   { python3 -c "import pypdf"; }
install_pypdf() { retry pip install --quiet pypdf; }
ensure "pypdf (for reading PDFs aloud)" check_pypdf install_pypdf

# torch + torchaudio + coqui-tts -- only needed for the optional "your
# cloned voice" TTS option, and a much bigger install than everything above
# (a GB or more combined). A failure here shouldn't block the rest of the
# app from working, so this warns and moves on instead of aborting.
#
# coqui-tts needs BOTH torch and torchaudio -- torch alone isn't enough
# (its own package init checks for torchaudio specifically and refuses to
# import without it), so these are two separate steps, not one.
#
# Both are pinned below 2.9 on purpose: from torch 2.9 onward, coqui-tts's
# package init additionally requires a third package (torchcodec) for
# audio loading, which brings its own version-matching headaches (it has
# to be built against the exact torch/FFmpeg version pair in use). Staying
# on the last pre-2.9 line avoids needing that package at all -- coqui-tts
# itself only asks for "torch>=2.2", so 2.8.x is a deliberately-chosen,
# fully-supported version, not a workaround pinned to something obscure.
check_torch() {
  python3 -c "
import torch
major, minor = (int(x) for x in torch.__version__.split('.')[:2])
raise SystemExit(0 if (major, minor) < (2, 9) else 1)
"
}
install_torch() { retry pip install --quiet "torch>=2.2,<2.9"; }
ensure_optional "torch (large download, needed only for the cloned-voice option)" check_torch install_torch || true

check_torchaudio() {
  python3 -c "
import torchaudio
major, minor = (int(x) for x in torchaudio.__version__.split('.')[:2])
raise SystemExit(0 if (major, minor) < (2, 9) else 1)
"
}
install_torchaudio() { retry pip install --quiet "torchaudio>=2.2,<2.9"; }
ensure_optional "torchaudio (needed only for the cloned-voice option)" check_torchaudio install_torchaudio || true

# coqui-tts declares "transformers>=4.57" with no upper bound, so a plain
# install pulls whatever's newest -- but transformers 5.x deleted a helper
# function (isin_mps_friendly) that coqui-tts's XTTS code still imports,
# so a bare `import TTS` blows up with an ImportError even though every
# package involved "installed successfully". Pinning below 5 first means
# pip sees the requirement already satisfied and leaves it alone when
# coqui-tts installs right after -- and if a previous run already pulled
# in a bad 5.x (leaving coqui-tts installed but broken, like it was here),
# this step downgrades it back to a working version.
check_transformers() {
  python3 -c "
import transformers
raise SystemExit(0 if int(transformers.__version__.split('.')[0]) < 5 else 1)
"
}
install_transformers() { retry pip install --quiet "transformers>=4.57,<5"; }
ensure_optional "transformers<5 (coqui-tts needs this pin -- newer transformers removed something it depends on)" check_transformers install_transformers || true

check_coqui()   { python3 -c "import TTS"; }
install_coqui() { retry pip install --quiet coqui-tts; }
ensure_optional "coqui-tts (needed only for the cloned-voice option)" check_coqui install_coqui || true

# demucs -- powers automatic background-audio preservation: every dub
# isolates the original video's instrumental/background track and overlays
# the new narration on top of it instead of replacing the audio outright,
# with no separate opt-in needed. Same "best-effort, don't block the rest
# of the app" treatment as the cloned-voice packages above -- if this
# doesn't install, dubbing still works fine, it just falls back to
# replacing the audio outright (silence behind the narration) the way the
# app always used to. Demucs pulls in torch/torchaudio itself if they're
# not already present (the coqui-tts block above usually already installed
# a compatible pinned version, so this is normally a small download on top
# of that -- demucs's own model weights, ~80MB for the default model, are
# downloaded separately the first time it actually runs).
check_demucs()   { python3 -c "import demucs"; }
install_demucs() { retry pip install --quiet demucs; }
ensure_optional "demucs (large download -- powers automatic background-audio preservation during dubbing)" check_demucs install_demucs || true

# Tailscale -- the free app that lets your iPhone & other devices use
# Dubstitute ("Use on iPhone & other devices"). Already there (App Store,
# standalone download or Homebrew, any of them)? Skipped, nothing is
# re-downloaded. Missing? Installed with Homebrew, or -- if that's not
# available or doesn't work -- with Tailscale's own official installer.
# Optional like the cloned-voice packages: if it can't be installed, the
# app still works on this Mac. Set DUBSTITUTE_SKIP_TAILSCALE=1 to skip.
TS_PKG_URL="https://pkgs.tailscale.com/stable/Tailscale-latest-macos.pkg"
check_tailscale() {
  [[ -d "/Applications/Tailscale.app" ]] && return 0
  [[ -d "$HOME/Applications/Tailscale.app" ]] && return 0
  command -v tailscale >/dev/null 2>&1
}
install_tailscale_pkg() {
  # Tailscale's official installer package, opened in the normal macOS
  # Installer window (it asks for your Mac password in its own dialog).
  local tmp
  tmp="$(mktemp -d)"
  info "Downloading Tailscale's official installer..."
  if ! curl -fsSL --retry 3 -o "$tmp/Tailscale.pkg" "$TS_PKG_URL"; then
    warn "couldn't download Tailscale (no internet?)."
    return 1
  fi
  # Only open it if it's really signed by Tailscale (and notarized by Apple).
  local sig
  sig="$(pkgutil --check-signature "$tmp/Tailscale.pkg" 2>/dev/null || true)"
  if ! grep -qi "Developer ID Installer: Tailscale" <<<"$sig"; then
    warn "the downloaded Tailscale installer isn't signed by Tailscale -- not opening it, to be safe."
    rm -rf "$tmp"
    return 1
  fi
  info "The Tailscale installer window is opening -- click Continue / Install"
  info "(it asks for your Mac password), then Close. Setup carries on after that."
  open -W "$tmp/Tailscale.pkg" || true
  rm -rf "$tmp"
}
install_tailscale() {
  if [[ "$(uname)" != "Darwin" ]]; then
    warn "automatic Tailscale install is only set up for macOS -- see https://tailscale.com/download"
    return 1
  fi
  if command -v brew >/dev/null 2>&1; then
    info "Installing Tailscale with Homebrew. macOS may ask for your Mac password here:"
    info "that's Tailscale's installer -- type it and press Return (the letters don't show as you type)."
    # (The Homebrew cask is called tailscale-app; plain "tailscale" is only
    # the command-line tool, without the menu-bar app.)
    if brew install --cask tailscale-app; then
      return 0
    fi
    warn "Homebrew couldn't install Tailscale -- trying Tailscale's own installer instead..."
  fi
  install_tailscale_pkg
}
if [[ "${DUBSTITUTE_SKIP_TAILSCALE:-0}" == "1" ]]; then
  info "Tailscale: skipped (DUBSTITUTE_SKIP_TAILSCALE=1)"
elif check_tailscale; then
  ok "Tailscale already installed -- skipping"
else
  info "Tailscale missing -- installing (lets your iPhone & other devices use Dubstitute)..."
  if install_tailscale && check_tailscale; then
    ok "Tailscale installed. It opens by itself whenever Dubstitute starts --"
    info "the first time, click its icon in the menu bar (top right) and sign in."
  else
    warn "Tailscale didn't get installed -- everything works on this Mac, but your iPhone & other"
    warn "devices can't reach Dubstitute until it is. Get it from https://tailscale.com/download/mac,"
    warn "or just run \"1. Install and Run\" again later to retry."
  fi
fi

echo
echo -e "${GREEN}Everything's installed and working.${NC}"
echo
echo "From now on, every time you want to use the app, open Terminal in this folder and run:"
echo
echo "    source venv/bin/activate"
echo "    python3 app.py"
echo
echo "(The 'source' line just switches Terminal into this project's Python environment -- you need it once per Terminal session, not once per use.)"
