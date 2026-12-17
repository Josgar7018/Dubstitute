#!/usr/bin/env bash
# Double-click this file in Finder: it installs everything (if not already
# installed) and then launches the app, so you can go straight to dropping
# in a video.
#
# (Named "1. ..." so it's always the first thing in the Dubstitute folder.)
#
# First time only: macOS Gatekeeper may say this file "cannot be opened
# because it is from an unidentified developer." If that happens, right-
# click (Control-click) this file, choose "Open", then confirm "Open" in
# the dialog. You only need to do that once.

cd "$(dirname "$0")" || exit 1

# Don't litter the folder with Python's __pycache__ cache folders (they'd
# sort above this file in Finder); the app starts just as fast without them.
export PYTHONDONTWRITEBYTECODE=1
rm -rf __pycache__

clear
echo "================================================"
echo " Dubstitute -- setting up"
echo " (first run only: mostly downloading"
echo " faster-whisper, can take a few minutes)"
echo "================================================"
echo

chmod +x setup.sh

if ! ./setup.sh; then
  echo
  echo "Setup didn't finish -- see the error above for what to fix."
  echo "Press Return to close this window."
  read -r _
  exit 1
fi

echo
echo "================================================"
echo " Setup complete -- launching the app now."
echo " A browser tab will open where you can drop a video,"
echo " and Tailscale (for your iPhone & other devices)"
echo " opens in the menu bar alongside it."
echo " Keep this window open while you use the app --"
echo " closing it stops the app. (To keep it running"
echo " without this window, even after a restart: Phone"
echo " alerts > Start Dubstitute by itself when I log in.)"
echo "================================================"
echo

# Run with this folder's own venv directly (works even if the folder was
# moved or renamed since the venv was made).
export VIRTUAL_ENV="$PWD/venv"
export PATH="$VIRTUAL_ENV/bin:$PATH"
# Keep the Mac from going to sleep while the app runs, so it stays
# reachable from your iPhone & other devices (plugged in: even with the
# screen off). Normal sleep comes back as soon as the app stops.
if command -v caffeinate >/dev/null 2>&1; then
  caffeinate -is "$VIRTUAL_ENV/bin/python3" app.py
else
  "$VIRTUAL_ENV/bin/python3" app.py
fi

echo
echo "App stopped. Press Return to close this window."
read -r _
