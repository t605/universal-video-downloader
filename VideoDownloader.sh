#!/bin/bash
# Universal Video Downloader - launcher for Linux Mint / Ubuntu.
# First run: installs what is missing (asks for your password), then makes its own Python environment.
# Later runs: just starts the program.

HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APP="$DATA/VideoDownloader"
VENV="$APP/venv"

fail() {
    echo
    echo "PROBLEM: $*"
    command -v zenity >/dev/null 2>&1 && zenity --error --no-wrap --text="$*" 2>/dev/null
    [ -t 0 ] && read -r -p "Press Enter to close..." _
    exit 1
}

need=()
if ! command -v python3 >/dev/null 2>&1; then
    need=(python3 python3-tk python3-venv)
else
    python3 -c 'import tkinter' >/dev/null 2>&1 || need+=(python3-tk)
    python3 -c 'import ensurepip, venv' >/dev/null 2>&1 || need+=(python3-venv)
fi
command -v ffmpeg >/dev/null 2>&1 || need+=(ffmpeg)

if [ ${#need[@]} -gt 0 ]; then
    [ -t 0 ] || fail "First start: open a terminal in this folder and run:  bash VideoDownloader.sh"
    echo "Some system parts are missing: ${need[*]}"
    echo "They are installed once, with your password."
    sudo apt-get update
    sudo apt-get install -y "${need[@]}" || fail "Could not install: ${need[*]}"
fi

python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1 ||
    fail "Python 3.10 or newer is needed (Linux Mint 21 or newer)."

# the program keeps its logins and settings here: only you can read the folder
mkdir -p "$APP" || fail "Cannot create the folder $APP"
chmod 700 "$APP"

if ! "$VENV/bin/python" -c 'import yt_dlp, truststore' >/dev/null 2>&1; then
    echo "First start: preparing the program (needs the internet, a minute or two)..."
    python3 -m venv --clear "$VENV" &&
        "$VENV/bin/python" -m pip install --quiet "yt-dlp[default]" truststore ||
        fail "Could not prepare the program. Check the internet connection and start it again."
fi

# menu entry, so that the terminal is not needed again. The installed (.deb) program already has one.
MENU="$DATA/applications"
case "$HERE" in
    /opt/*) rm -f "$MENU/universal-video-downloader.desktop" ;;
    *) mkdir -p "$MENU" &&
        printf '[Desktop Entry]\nType=Application\nName=Universal Video Downloader\nExec=bash "%s/VideoDownloader.sh"\nTerminal=false\nCategories=AudioVideo;Network;\n' \
            "$HERE" > "$MENU/universal-video-downloader.desktop" ;;
esac

export LOCALAPPDATA="$DATA"
exec "$VENV/bin/python" "$HERE/VideoDownloader.py" "$@"
