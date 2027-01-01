#!/bin/bash
# shellcheck disable=SC2034
# The assignments below are this file's API: launcher.sh, install.sh and
# deckops_uninstall.sh source it and read the variables, so a per-file
# ShellCheck run cannot see the uses.
# deckops_identity.sh — Branch identity for shell scripts
#
# Sourced by install.sh, launcher.sh, and deckops_uninstall.sh.
# Change BRANCH to switch between nightly and stable.
# Everything else derives from it.
#
# Usage in any shell script (see install.sh for the full pattern):
#   SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
#   source "$SCRIPT_DIR/deckops_identity.sh"
#   [ "$BRANCH" = "<this branch>" ] || <use built-in fallback values>
# Never fall back to the OTHER branch's install dir: stable and nightly can
# be installed side by side, and loading the wrong identity makes a script
# install, update or manage the wrong branch.

# ── The one value you change per branch ──────────────────────────────────────

BRANCH="nightly"  # "nightly" or "stable"

# ── Everything below is derived ──────────────────────────────────────────────

GITHUB_USER="smeltzzz"

if [ "$BRANCH" = "nightly" ]; then
    GITHUB_REPO="DeckOps-Nightly"
    INSTALL_DIR_NAME="DeckOps-Nightly"
    XDG_ID="deckops-nightly"
    APP_TITLE="DeckOps Nightly"
    DESKTOP_COMMENT="DeckOps Nightly — Experimental build"
    BUILD_FALLBACK="nightly"
else
    GITHUB_REPO="DeckOps"
    INSTALL_DIR_NAME="DeckOps"
    XDG_ID="deckops"
    APP_TITLE="DeckOps"
    DESKTOP_COMMENT="DeckOps — Call of Duty on SteamOS"
    BUILD_FALLBACK="stable"
fi

GITHUB_RAW="https://raw.githubusercontent.com/$GITHUB_USER/$GITHUB_REPO/main"
INSTALL_DIR="$HOME/$INSTALL_DIR_NAME"
VENV_DIR="$INSTALL_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python3"
ENTRY_POINT="$INSTALL_DIR/src/main.py"
ICON_PATH="$INSTALL_DIR/assets/images/icon.png"
DESKTOP_FILE="$HOME/.local/share/applications/${XDG_ID}.desktop"
DESKTOP_SHORTCUT="$HOME/Desktop/${INSTALL_DIR_NAME}.desktop"
