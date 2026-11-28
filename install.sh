#!/bin/bash
# DeckOps Installer

# ── colours ───────────────────────────────────────────────────────────────────
RED='\033[0;31m'
YELLOW='\033[0;33m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
BOLD='\033[1m'
CLEAR='\033[0m'

info()    { printf "${CYAN}${BOLD}[DeckOps]${CLEAR} %s\n" "$1"; }
success() { printf "${GREEN}${BOLD}[  OK  ]${CLEAR} %s\n" "$1"; }
warn()    { printf "${YELLOW}${BOLD}[ WARN ]${CLEAR} %s\n" "$1"; }
die()     {
    printf "${RED}${BOLD}[ERROR ]${CLEAR} %s\n" "$1"
    echo ""
    # From the terminal, not stdin: the installer normally runs as
    # `curl ... | bash`, where stdin is the script itself -- read swallowed the
    # next script line and returned at once, and the terminal closed before
    # the error could be read. No terminal at all: just exit.
    printf "  Press Enter to close..."
    read -r _ </dev/tty 2>/dev/null || true
    echo ""
    exit 1
}

# ── config ────────────────────────────────────────────────────────────────────
# Source deckops_identity.sh if available (normal install path).
# Fallback for curl-piped installs where identity.sh isn't on disk yet.
# These fallback values must match deckops_identity.sh and be updated together.
#
# Only ever load THIS branch's identity. Never fall back to the other
# branch's install dir: with stable installed and nightly not, that made
# the nightly installer load stable's identity and install stable instead.
# SCRIPT_DIR comes from BASH_SOURCE, which is empty under `curl | bash`
# ($0 is then just "bash", which would make SCRIPT_DIR the current dir).
EXPECTED_BRANCH="nightly"
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
BRANCH=""
# Only a sibling that is part of a DeckOps tree we own: a script run from /tmp
# must never source a deckops_identity.sh someone else left there.
if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/deckops_identity.sh" ] && \
   [ -O "$SCRIPT_DIR/deckops_identity.sh" ] && [ -f "$SCRIPT_DIR/src/identity.py" ]; then
    source "$SCRIPT_DIR/deckops_identity.sh"
elif [ -f "$HOME/DeckOps-Nightly/deckops_identity.sh" ]; then
    source "$HOME/DeckOps-Nightly/deckops_identity.sh"
fi
if [ "$BRANCH" != "$EXPECTED_BRANCH" ]; then
    INSTALL_DIR="$HOME/DeckOps-Nightly"
    VENV_DIR="$INSTALL_DIR/.venv"
    VENV_PYTHON="$VENV_DIR/bin/python3"
    ENTRY_POINT="$INSTALL_DIR/src/main.py"
    ICON_PATH="$INSTALL_DIR/assets/images/icon.png"
    MUSIC_DIR="$INSTALL_DIR/assets/music"
    APP_TITLE="DeckOps Nightly"
    DESKTOP_COMMENT="DeckOps Nightly — Experimental build"
    BUILD_FALLBACK="nightly"
    DESKTOP_FILE="$HOME/.local/share/applications/deckops-nightly.desktop"
    DESKTOP_SHORTCUT="$HOME/Desktop/DeckOps-Nightly.desktop"
fi
# This script's own repo always wins. Under `curl | bash` the identity comes
# from ~/DeckOps-Nightly; on an install made from upstream (or from before the
# fork) that file has the same BRANCH but another GITHUB_USER, so the fork's
# installer downloaded and installed upstream instead.
GITHUB_USER="smeltzzz"
GITHUB_REPO="DeckOps-Nightly"

MUSIC_URL="https://archive.org/download/adrenaline-klickaud/Adrenaline_KLICKAUD.mp3"
MUSIC_FILE="background.mp3"

# ── header ────────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}  ██████╗ ███████╗ ██████╗██╗  ██╗ ██████╗ ██████╗ ███████╗${CLEAR}"
echo -e "${BOLD}  ██╔══██╗██╔════╝██╔════╝██║ ██╔╝██╔═══██╗██╔══██╗██╔════╝${CLEAR}"
echo -e "${BOLD}  ██║  ██║█████╗  ██║     █████╔╝ ██║   ██║██████╔╝███████╗${CLEAR}"
echo -e "${BOLD}  ██║  ██║██╔══╝  ██║     ██╔═██╗ ██║   ██║██╔═══╝ ╚════██║${CLEAR}"
echo -e "${BOLD}  ██████╔╝███████╗╚██████╗██║  ██╗╚██████╔╝██║     ███████║${CLEAR}"
echo -e "${BOLD}  ╚═════╝ ╚══════╝ ╚═════╝╚═╝  ╚═╝ ╚═════╝ ╚═╝     ╚══════╝${CLEAR}"
echo ""
echo -e "  ${YELLOW}${APP_TITLE:-DeckOps Nightly} — Installer${CLEAR}"
echo ""

# ── step 1: check core dependencies ──────────────────────────────────────────
info "Checking dependencies..."

command -v python3 &>/dev/null || die "Python 3 is not installed."
command -v curl    &>/dev/null || die "curl is not installed."
command -v unzip   &>/dev/null || die "unzip is not installed."

PYTHON_VER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
    || die "Python 3.10 or newer is required (found $PYTHON_VER)."
success "Python $PYTHON_VER found."

# ── step 2: download one immutable commit ────────────────────────────────────
info "Downloading DeckOps..."

# Pin the archive before downloading. Asking for main.zip first and the
# current main SHA after copying it can mark old files as a newer build when
# a push happens between requests; the launcher would then skip the update.
INITIAL_SHA=$(curl -sf --max-time 10 \
    "https://api.github.com/repos/$GITHUB_USER/$GITHUB_REPO/commits/main" \
    | grep -m1 '"sha"' | cut -d'"' -f4)
if [[ "$INITIAL_SHA" =~ ^[0-9a-f]{40}$ ]]; then
    ARCHIVE_REF="$INITIAL_SHA"
else
    INITIAL_SHA=""
    ARCHIVE_REF="refs/heads/main"
    warn "Could not pin a version; DeckOps will verify it on the next update."
fi
TMPZIP="$(mktemp /tmp/deckops_XXXXXX.zip)"
TMPDIR_EXTRACT=""
# `die` exits from many places below: don't leave the archive and its extraction in /tmp
trap 'rm -f "$TMPZIP"; [ -n "$TMPDIR_EXTRACT" ] && rm -rf "$TMPDIR_EXTRACT"' EXIT
# Give up on a connection that never opens or a transfer that stalls (under 1 KB/s for
# 60 s) instead of leaving the installer frozen on a dead Wi-Fi link; a slow but moving
# download is not cut off.
curl -fL --progress-bar --connect-timeout 15 --speed-limit 1024 --speed-time 60 \
    "https://github.com/$GITHUB_USER/$GITHUB_REPO/archive/$ARCHIVE_REF.zip" -o "$TMPZIP" \
    || die "Download failed. Check your internet connection, or try again in about an hour (GitHub may be limiting downloads)."
success "Download complete."

# ── step 3: extract ───────────────────────────────────────────────────────────
info "Installing to $INSTALL_DIR..."

TMPDIR_EXTRACT="$(mktemp -d /tmp/deckops_extract_XXXXXX)"
unzip -qq "$TMPZIP" -d "$TMPDIR_EXTRACT" || die "Failed to extract archive."
rm "$TMPZIP"

EXTRACTED=$(find "$TMPDIR_EXTRACT" -maxdepth 1 -mindepth 1 -type d | head -1)
[ -z "$EXTRACTED" ] && EXTRACTED="$TMPDIR_EXTRACT"

# A pinned archive is checked file by file against GitHub's tree for that
# commit (catches a corrupted or altered download). Without the tree, HTTPS is relied on.
if [ -n "$INITIAL_SHA" ]; then
    TREE_JSON="$TMPDIR_EXTRACT.tree.json"
    if curl -sf --max-time 20 \
            "https://api.github.com/repos/$GITHUB_USER/$GITHUB_REPO/git/trees/${INITIAL_SHA}?recursive=1" \
            -o "$TREE_JSON"; then
        python3 "$EXTRACTED/src/update_manifest.py" verify-tree "$EXTRACTED" < "$TREE_JSON" \
            || { rm -f "$TREE_JSON"; die "The downloaded archive does not match GitHub. Try the install again."; }
    else
        warn "Could not fetch GitHub's file list to verify the download; relying on HTTPS."
    fi
    rm -f "$TREE_JSON"
fi

mkdir -p "$INSTALL_DIR"

# Hold the update lock while files are copied over the install. launcher.sh lets go of
# it before running this script, so without it a second launcher or a running DeckOps
# could recover or apply an update into a half-copied tree. Released (fd 8 closed)
# before DeckOps is started at the end. No flock: same as launcher.sh, carry on unlocked.
# A root-owned lock file (left by a `sudo` run) can't be opened for writing, but flock
# works on a read-only descriptor too. Without either, copying unlocked could race an
# update, so stop and say how to fix it.
if command -v flock >/dev/null 2>&1; then
    { exec 8> "$INSTALL_DIR/.deckops_update.lock"; } 2>/dev/null \
        || { exec 8< "$INSTALL_DIR/.deckops_update.lock"; } 2>/dev/null \
        || die "Could not open the DeckOps update lock ($INSTALL_DIR/.deckops_update.lock). Check that $INSTALL_DIR belongs to you (e.g. sudo chown -R $(id -un): \"$INSTALL_DIR\"), then try again."
    flock -n 8 || die "DeckOps is updating in another window. Wait for it to finish, then try again."
    # A repair replaces live modules; never do it beneath an open app.
    if [ -f "$INSTALL_DIR/.deckops_instance.lock" ]; then
        flock -n -E 75 "$INSTALL_DIR/.deckops_instance.lock" true 2>/dev/null
        [ $? -eq 75 ] && die "DeckOps is already open. Close it before repairing the installation."
    fi
fi

# A repair over an existing install: first undo an interrupted update so the
# recorded version matches the files on disk, then remember that version to
# find files the new one no longer ships.
PREVIOUS_SHA=""
if [ -f "$INSTALL_DIR/.update/transaction.json" ]; then
    RECOVER_SCRIPT="$INSTALL_DIR/src/update_manifest.py"
    [ -f "$RECOVER_SCRIPT" ] || RECOVER_SCRIPT="$EXTRACTED/src/update_manifest.py"
    [ -f "$RECOVER_SCRIPT" ] && \
        python3 "$RECOVER_SCRIPT" recover "$INSTALL_DIR" >/dev/null 2>&1 \
        && [ ! -f "$INSTALL_DIR/.update/transaction.json" ] \
        || die "Could not undo an interrupted update. Your files were kept; contact DeckOps support before reinstalling."
fi
[ -f "$INSTALL_DIR/VERSION" ] && PREVIOUS_SHA=$(tr -d '[:space:]' < "$INSTALL_DIR/VERSION")

# Find old tracked files before applying, so removals are part of the same
# rollback journal as additions. A failed/truncated tree only leaves old files.
PREVIOUS_LIST="none"
if [[ "$PREVIOUS_SHA" =~ ^[0-9a-f]{40}$ ]] && [ "$PREVIOUS_SHA" != "$INITIAL_SHA" ]; then
    PREVIOUS_LIST="$(mktemp /tmp/deckops_previous_XXXXXX)"
    if ! (set -o pipefail; curl -sf --max-time 20 \
            "https://api.github.com/repos/$GITHUB_USER/$GITHUB_REPO/git/trees/${PREVIOUS_SHA}?recursive=1" \
            | python3 "$EXTRACTED/src/update_manifest.py" tree > "$PREVIOUS_LIST" 2>/dev/null); then
        rm -f "$PREVIOUS_LIST"
        PREVIOUS_LIST="none"
    fi
fi

# An unpinned archive is marked 0, not the tracked VERSION from the zip. The
# journal backs up every replaced file before writing anything (including
# VERSION). A failed copy rolls back now; a power cut is recovered at startup.
if [ -n "$INITIAL_SHA" ]; then
    INSTALLED_VERSION="$INITIAL_SHA"
else
    INSTALLED_VERSION="0"
fi
if ! python3 "$EXTRACTED/src/update_manifest.py" apply \
        "$INSTALL_DIR" "$EXTRACTED" "$INSTALLED_VERSION" full "$PREVIOUS_LIST"; then
    [ "$PREVIOUS_LIST" = "none" ] || rm -f "$PREVIOUS_LIST"
    die "Could not install DeckOps. Your previous files were kept; retry the install."
fi
[ "$PREVIOUS_LIST" = "none" ] || rm -f "$PREVIOUS_LIST"
# Only after a committed apply may leftover staging from an older update go.
rm -rf "$INSTALL_DIR/.update"
rm -rf "$TMPDIR_EXTRACT"

chmod +x "$ENTRY_POINT" 2>/dev/null || warn "Could not make $ENTRY_POINT executable (noexec mount?)."
success "DeckOps installed to $INSTALL_DIR"

# ── step 3b: write build info ─────────────────────────────────────────────
# Short commit hash + date, read by the Settings screen's About section.
# Uses the downloaded archive's HEAD, not a local git repo.
BUILD_DATE=$(date '+%b %d, %Y')
BUILD_HASH="${BUILD_FALLBACK:-nightly}"
if command -v git &>/dev/null && [ -d "$INSTALL_DIR/.git" ]; then
    BUILD_HASH=$(cd "$INSTALL_DIR" && git rev-parse --short HEAD 2>/dev/null || echo "${BUILD_FALLBACK:-nightly}")
fi
if echo "$BUILD_HASH ($BUILD_DATE)" > "$INSTALL_DIR/BUILD"; then
    success "Build info written: $BUILD_HASH ($BUILD_DATE)"
else
    warn "Could not write build info; Settings will not show the build."
fi

# ── step 4: download background music ────────────────────────────────────────
info "Downloading background music..."

mkdir -p "$MUSIC_DIR"

if [ ! -f "$MUSIC_DIR/$MUSIC_FILE" ]; then
    # Into a .part file, moved into place only once curl finished. Straight into
    # background.mp3, a dropped connection left a cut-off file that the check above then
    # treated as "already present" on every later install, so the music stayed broken.
    # Stall limits as for the archive: the music is optional and must not hang the install.
    MUSIC_PART="$MUSIC_DIR/$MUSIC_FILE.part"
    if curl -fsSL --connect-timeout 15 --speed-limit 1024 --speed-time 60 "$MUSIC_URL" -o "$MUSIC_PART" \
            && mv -f "$MUSIC_PART" "$MUSIC_DIR/$MUSIC_FILE"; then
        success "Background music downloaded."
    else
        rm -f "$MUSIC_PART"
        warn "Could not download background music — app will run without it."
    fi
else
    success "Background music already present."
fi

# ── step 5: set up Python venv + install packages ────────────────────────────
info "Setting up Python environment..."

# A venv folder can exist and still be unusable: after a SteamOS Python
# update its lib/pythonX.Y no longer matches (pip and PyQt can't be
# imported), or `python3 -m venv` failed half way and left no pip. Only the
# folder was checked, so every reinstall then died with a misleading "check
# your internet connection" until the user deleted .venv by hand.
if [ -d "$VENV_DIR" ] && ! "$VENV_PYTHON" -c "import pip" &>/dev/null; then
    warn "Python environment is broken (Python was updated?) -- rebuilding it."
    rm -rf "$VENV_DIR"
fi

if [ ! -d "$VENV_DIR" ]; then
    python3 -m venv "$VENV_DIR" || die "Failed to create Python virtual environment."
    success "Virtual environment created."
else
    success "Virtual environment already exists."
fi

QT6_OK=0
if "$VENV_PYTHON" -c "from PyQt6.QtWidgets import QApplication" &>/dev/null; then
    QT6_OK=1
    success "PyQt6 (Qt $("$VENV_PYTHON" -c "from PyQt6.QtCore import QT_VERSION_STR; print(QT_VERSION_STR)")) already installed."
else
    info "Installing PyQt6 (this will take about a minute)..."
    if "$VENV_DIR/bin/pip" install --quiet --disable-pip-version-check PyQt6; then
        # A wheel that installs but can't load its platform plugin here would crash the app
        # With no display (an SSH or TTY install) opening a real window can't work
        # whatever the wheel is like, which used to uninstall PyQt6 for good. Check
        # against Qt's offscreen platform then: it still catches a wheel that can't load.
        if ( [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] || export QT_QPA_PLATFORM=offscreen
             "$VENV_PYTHON" -c "from PyQt6.QtWidgets import QApplication; QApplication([])"; exit $?) &>/dev/null; then
            QT6_OK=1
            success "PyQt6 installed."
        else
            "$VENV_DIR/bin/pip" uninstall -y -q PyQt6 PyQt6-Qt6 PyQt6-sip &>/dev/null
            touch "$VENV_DIR/.qt6_unsupported"
            warn "PyQt6 can't open a window on this system, using PyQt5 instead."
        fi
    else
        warn "PyQt6 install failed, using PyQt5 instead."
    fi
fi

if [ "$QT6_OK" = 0 ] && ! "$VENV_PYTHON" -c "from PyQt5.QtWidgets import QApplication" &>/dev/null; then
    info "Installing PyQt5..."
    "$VENV_DIR/bin/pip" install --quiet --disable-pip-version-check PyQt5 \
        || die "Failed to install PyQt6 or PyQt5. Check your internet connection and try again."
    success "PyQt5 installed."
fi

# ── step 6: .desktop entry ────────────────────────────────────────────────────
info "Creating application shortcut..."

mkdir -p "$(dirname "$DESKTOP_FILE")"

# Through the launcher, not the venv's python directly: a venv broken by a
# SteamOS Python update can then still be repaired from the icon.
if cat > "$DESKTOP_FILE" << DEOF
[Desktop Entry]
Name=${APP_TITLE:-DeckOps Nightly}
Comment=${DESKTOP_COMMENT:-DeckOps Nightly — Experimental build}
Exec=bash "$INSTALL_DIR/launcher.sh" --desktop
Icon=$ICON_PATH
Terminal=false
Type=Application
Categories=Game;
StartupNotify=true
DEOF
then
    chmod +x "$DESKTOP_FILE"
    success "App launcher shortcut created."

    if [ -d "$HOME/Desktop" ]; then
        if cp "$DESKTOP_FILE" "$DESKTOP_SHORTCUT" && chmod +x "$DESKTOP_SHORTCUT"; then
            success "Desktop shortcut created."
        else
            warn "Could not create the desktop shortcut."
        fi
    fi
else
    warn "Could not create the app launcher shortcut ($DESKTOP_FILE); start DeckOps with: bash \"$INSTALL_DIR/launcher.sh\""
fi

# ── step 7: sweep stale plut_lan.sh sidecars ─────────────────────────────────
# Pre-Pass-1 installs wrote <gametag>plut_lan.sh into game install dirs at
# install time (OLED offline-mode plumbing). Pass 1 stopped creating them but
# left existing files on disk. Sweep all known Steam libraries (internal +
# libraryfolders.vdf entries + SD card mounts) and remove them.
#
# Only the old shared names (t4/t5/t6plut_lan.sh, see
# _OLD_OLED_LAN_WRAPPER_NAMES in src/plutonium.py) are stale. Do NOT widen
# this to a "*plut_lan.sh" glob: iw5plut_lan.sh is the live MW3 offline
# wrapper (OLED_LAN_WRAPPER_NAMES) and must survive a reinstall.
info "Sweeping stale plut_lan.sh sidecars..."

STEAM_ROOT_FOR_SWEEP=""
# The same places the uninstaller looks (detect_games.STEAM_PATHS): Flatpak and Snap
# Steam and the Debian package keep their root elsewhere
for r in "$HOME/.local/share/Steam" "$HOME/.steam/steam" "$HOME/.steam/root" \
         "$HOME/.steam/debian-installation" \
         "$HOME/.var/app/com.valvesoftware.Steam/data/Steam" \
         "$HOME/.var/app/com.valvesoftware.Steam/.local/share/Steam" \
         "$HOME/snap/steam/common/.local/share/Steam"; do
    if [ -d "$r/steamapps" ]; then
        STEAM_ROOT_FOR_SWEEP="$r"
        break
    fi
done

LAN_SWEEP_DIRS=()
[ -n "$STEAM_ROOT_FOR_SWEEP" ] && LAN_SWEEP_DIRS+=("$STEAM_ROOT_FOR_SWEEP/steamapps/common")

LF_VDF_SWEEP="$STEAM_ROOT_FOR_SWEEP/steamapps/libraryfolders.vdf"
if [ -n "$STEAM_ROOT_FOR_SWEEP" ] && [ -f "$LF_VDF_SWEEP" ]; then
    while IFS= read -r libpath; do
        [ -d "$libpath/steamapps/common" ] && LAN_SWEEP_DIRS+=("$libpath/steamapps/common")
        [ -d "$libpath/SteamLibrary/steamapps/common" ] && LAN_SWEEP_DIRS+=("$libpath/SteamLibrary/steamapps/common")
    done < <(sed -n 's/.*"path"[[:space:]]*"\([^"]*\)".*/\1/p' "$LF_VDF_SWEEP")
fi

for mount in /run/media/deck/*/steamapps/common /run/media/deck/*/SteamLibrary/steamapps/common; do
    [ -d "$mount" ] && LAN_SWEEP_DIRS+=("$mount")
done

lan_removed=0
for common_dir in "${LAN_SWEEP_DIRS[@]}"; do
    while IFS= read -r -d '' sidecar; do
        if rm -f "$sidecar" 2>/dev/null; then
            info "  Removed: $sidecar"
            lan_removed=$((lan_removed + 1))
        fi
    done < <(find "$common_dir" -maxdepth 2 \( -name "t4plut_lan.sh" -o -name "t5plut_lan.sh" -o -name "t6plut_lan.sh" \) -print0 2>/dev/null)
done

if [ "$lan_removed" -gt 0 ]; then
    success "Removed $lan_removed stale plut_lan.sh sidecar(s)."
else
    success "No stale plut_lan.sh sidecars found."
fi

# ── step 8: confirm the version committed with the files ─────────────────────
if [ "$(tr -d '[:space:]' < "$INSTALL_DIR/VERSION")" != "$INSTALLED_VERSION" ]; then
    die "DeckOps version does not match the installed files; please retry the install."
elif [ -n "$INITIAL_SHA" ]; then
    success "Version recorded."
else
    warn "Version unknown — DeckOps will refresh its files on the next update."
fi

# DeckOps checks the update lock itself when it starts: let go of it first
if command -v flock >/dev/null 2>&1; then
    flock -u 8 2>/dev/null
    exec 8>&-
fi

# ── step 9: done ─────────────────────────────────────────────────────────────
echo ""
echo -e "${GREEN}${BOLD}  Download Complete! Welcome to DeckOps.${CLEAR}"
echo ""
echo -e "  ${CYAN}Launching DeckOps...${CLEAR}"
echo ""

nohup "$VENV_PYTHON" "$ENTRY_POINT" > /dev/null 2>&1 &
disown
exit 0
