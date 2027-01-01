#!/bin/bash
# shellcheck disable=SC2034
# The identity fallbacks below mirror deckops_identity.sh (the sync is
# test-enforced) and are read after that file is sourced, so they look
# unused to a per-file ShellCheck run.
# deckops_uninstall.sh

RED='\033[0;31m'
YELLOW='\033[0;33m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
BOLD='\033[1m'
CLEAR='\033[0m'

info()    { printf "${CYAN}${BOLD}[DeckOps]${CLEAR} %s\n" "$1"; }
success() { printf "${GREEN}${BOLD}[  OK  ]${CLEAR} %s\n" "$1"; }
warn()    { LAST_WARN="$1"; printf "${YELLOW}${BOLD}[ WARN ]${CLEAR} %s\n" "$1"; }
skip()    { printf "         %s\n" "$1"; }

# The app opens this script with `konsole -e` / `xterm -e`, whose window closes
# the moment it exits: every early stop (Steam would not close, no Steam root,
# a failed hand-over) flashed its reason past and vanished. A failed exit now
# says why in a dialog and, in a terminal, waits for Enter (from the terminal,
# like install.sh's die(); without one -- a test, a pipe -- it never blocks).
LAST_WARN=""
CLEAN_PY_HELPERS=""
pause_if_terminal() {
    [ -t 1 ] || return 0
    printf "  Press Enter to close..."
    read -r _ </dev/tty 2>/dev/null || true
    echo ""
}
# ask_no_default <text> <yes-label> <no-label>: a Yes/No question whose answer
# defaults to No. Without zenity the missing command's status (127) used to
# read as No without asking; now it asks in the terminal, like the save backup
# question. No terminal either: No.
ask_no_default() {
    if command -v zenity >/dev/null 2>&1; then
        zenity --question --title="$APP_TITLE Uninstaller" --text="$1" \
            --ok-label="$2" --cancel-label="$3" 2>/dev/null
        return $?
    fi
    local ans=""
    printf '\n%b\n' "$1"
    printf "  %s? [y/N] " "$2"
    read -r ans </dev/tty 2>/dev/null || ans=""
    echo ""
    case "$ans" in [yY]*) return 0 ;; esac
    return 1
}
on_exit() {
    local rc=$?
    [ -z "$CLEAN_PY_HELPERS" ] || rm -rf "$CLEAN_PY_HELPERS"
    [ -z "$LCD_APPIDS_FILE" ] || rm -f "$LCD_APPIDS_FILE"
    if [ "$rc" -ne 0 ]; then
        local msg="${LAST_WARN:-The uninstaller stopped before it finished.}"
        if command -v zenity >/dev/null 2>&1; then
            zenity --error --no-markup --title="${APP_TITLE:-DeckOps} Uninstaller" \
                --text="Uninstall did not finish."$'\n\n'"$msg" 2>/dev/null
        fi
        pause_if_terminal
    fi
    exit "$rc"
}
trap on_exit EXIT

# Set by any step that could not remove or restore something. Keep the
# installation and its cleanup ledger for a retry if any step fails.
FAILED=0
# Set when the player chose to keep the IW4x DLC maps (the summary then says so)
IW4X_DLC_KEPT=""
# rm_path <path> <label> [dir]: remove a file (or with "dir", a folder) and
# say so; a failed removal is a warning and sets FAILED, never "not found".
rm_path() {
    local p="$1" label="$2" kind="${3:-file}"
    if { [ "$kind" = dir ] && [ -d "$p" ]; } || { [ "$kind" != dir ] && [ -f "$p" ]; }; then
        if rm -rf -- "$p"; then
            success "Removed $label"
        else
            warn "Failed to remove $label"
            FAILED=1
        fi
    else
        skip "$label not found"
    fi
}

# ── Branch identity ──────────────────────────────────────────────────────────
# Only ever load THIS branch's identity -- never the other branch's install
# dir (see install.sh). BASH_SOURCE is empty under `curl | bash`.
EXPECTED_BRANCH="nightly"
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
# Never execute identity files to choose deletion targets. An adjacent identity
# in a DeckOps tree may confirm the branch, but cannot override paths or names.
if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/deckops_identity.sh" ] && \
   [ -O "$SCRIPT_DIR/deckops_identity.sh" ] && [ -f "$SCRIPT_DIR/src/identity.py" ] && \
   [ ! -L "$SCRIPT_DIR/deckops_identity.sh" ]; then
    if grep -Eq '^BRANCH="stable"([[:space:]]|$)' "$SCRIPT_DIR/deckops_identity.sh"; then
        warn "This Nightly uninstaller is beside a Stable identity; nothing was removed."
        exit 1
    fi
fi
GITHUB_USER="smeltzzz"
GITHUB_REPO="DeckOps-Nightly"
INSTALL_DIR_NAME="DeckOps-Nightly"
APP_TITLE="DeckOps Nightly"
XDG_ID="deckops-nightly"

SAFE_HOME=$(realpath -e -- "${HOME:-/}" 2>/dev/null)
if [[ ${HOME:-} != /* || -z "$SAFE_HOME" || "$SAFE_HOME" = / || ! -d "$SAFE_HOME" || ! -O "$SAFE_HOME" ]]; then
    warn "Cannot verify your home directory; nothing was removed."
    exit 1
fi
# Keep the original spelling for comparisons with paths recorded in VDFs and
# wrappers. Check each path below HOME against its physical spelling instead.
HOME="${HOME%/}"
INSTALL_DIR="$HOME/$INSTALL_DIR_NAME"
VENV_PYTHON="$INSTALL_DIR/.venv/bin/python3"
ENTRY_POINT="$INSTALL_DIR/src/main.py"

# For destructive paths, a missing leaf is OK; a symlink, including one in a
# parent or a dangling link, is not. Pass a physical Steam/library path or a
# path beneath the verified home. Never reinterpret a relative path.
plain_path() {
    local p="$1" expected resolved
    [[ "$p" = /* && "$p" != / && "$p" != */../* && "$p" != */./* && "$p" != */.. && "$p" != */. ]] || return 1
    expected="$p"
    [[ "$p" != "$HOME/"* ]] || expected="$SAFE_HOME/${p#"$HOME/"}"
    resolved=$(realpath -m -- "$p") && [ "$resolved" = "$expected" ] && [ ! -L "$p" ]
}

# Print only configured Steam library roots that are real directories, not
# redirected paths. libraryfolders.vdf and app manifests are mutable metadata:
# never let their path strings steer cleanup through traversal or symlinks.
steam_library_steamapps() {
    local vdf="$STEAM_ROOT/steamapps/libraryfolders.vdf" line libpath candidate
    [ -n "$STEAM_ROOT" ] && plain_path "$STEAM_ROOT/steamapps" \
        && [ -d "$STEAM_ROOT/steamapps" ] && printf '%s\n' "$STEAM_ROOT/steamapps"
    if [ -f "$vdf" ] && [ ! -L "$vdf" ]; then
        while IFS= read -r line; do
            libpath=$(sed -n 's/.*"path"[[:space:]]*"\([^"]*\)".*/\1/p' <<< "$line")
            [[ "$libpath" = /* && "$libpath" != *$'\n'* && "$libpath" != *$'\r'* ]] || continue
            plain_path "$libpath" || continue
            for candidate in "$libpath/steamapps" "$libpath/SteamLibrary/steamapps"; do
                plain_path "$candidate" && [ -d "$candidate" ] && printf '%s\n' "$candidate"
            done
        done < "$vdf"
    fi
    for candidate in /run/media/deck/*/steamapps /run/media/deck/*/SteamLibrary/steamapps; do
        plain_path "$candidate" && [ -d "$candidate" ] && printf '%s\n' "$candidate"
    done
}

safe_game_install_dir() {
    local steamapps="$1" appid="$2" acf common name target
    [[ "$appid" =~ ^[0-9]+$ ]] || return 1
    plain_path "$steamapps" && [ -d "$steamapps" ] || return 1
    common="$steamapps/common"
    plain_path "$common" && [ -d "$common" ] || return 1
    acf="$steamapps/appmanifest_${appid}.acf"
    [ -f "$acf" ] && [ ! -L "$acf" ] || return 1
    name=$(sed -n 's/.*"installdir"[[:space:]]*"\([^"]*\)".*/\1/p' "$acf")
    [[ -n "$name" && "$name" != */* && "$name" != *\\* && "$name" != . && "$name" != .. \
       && "$name" != *$'\n'* && "$name" != *$'\r'* ]] || return 1
    target="$common/$name"
    plain_path "$target" && [ -d "$target" ] || return 1
    printf '%s\n' "$target"
}

# Also covers data-only trees and paths used as inputs by save-backup and the
# sibling hand-over. Refuse before locking, reading config or closing Steam.
for p in "$INSTALL_DIR" "$INSTALL_DIR/deckops.json" "$INSTALL_DIR/src" \
         "$HOME/.config/$XDG_ID" "$HOME/.config/$XDG_ID/vdf_edits.json" \
         "$HOME/.config/$XDG_ID/vdf_edits.json.applied" \
         "$HOME/.local/share/$XDG_ID" "$HOME/.local/share/deckops" \
         "$HOME/.local/share/deckops/save_backup"; do
    plain_path "$p" || { warn "Refusing redirected uninstall path: $p"; exit 1; }
done
if [ -e "$INSTALL_DIR" ] && { [ ! -d "$INSTALL_DIR" ] || [ ! -O "$INSTALL_DIR" ]; }; then
    warn "The Nightly install directory is not a directory you own; nothing was removed."
    exit 1
fi

# Same inodes and update→instance order as launcher.sh/main.py. In the local
# launcher route fd 9 may already own the update lock; only reuse it if it
# refers to this exact file and flock succeeds on that open description.
# Close the descriptors (do not unlock an inherited description) on return.
open_lifecycle_lock() {
    local fd="$1" p="$2"
    plain_path "$p" || return 1
    if [ -e "$p" ] && { [ ! -f "$p" ] || [ "$(stat -c %h -- "$p")" != 1 ]; }; then
        return 1
    fi
    case "$fd" in
        9) { exec 9>> "$p"; } 2>/dev/null || { exec 9< "$p"; } 2>/dev/null ;;
        8) { exec 8>> "$p"; } 2>/dev/null || { exec 8< "$p"; } 2>/dev/null ;;
    esac
}
lock_uninstall() {
    local update="$INSTALL_DIR/.deckops_update.lock" instance="$INSTALL_DIR/.deckops_instance.lock"
    if ! command -v flock >/dev/null 2>&1 || ! plain_path "$update" ||
       { [ -e "$update" ] && { [ ! -f "$update" ] || [ "$(stat -c %h -- "$update")" != 1 ]; }; }; then
        warn "Cannot verify the DeckOps update lock; nothing was removed."
        return 1
    fi
    if ! [ "$update" -ef /dev/fd/9 ]; then
        open_lifecycle_lock 9 "$update" || { warn "Cannot open the DeckOps update lock."; return 1; }
    fi
    flock -n 9 || { warn "DeckOps is updating or uninstalling in another window. Try again when it finishes."; return 1; }
    open_lifecycle_lock 8 "$instance" || { warn "Cannot open the DeckOps application lock."; return 1; }
    # Settings starts the terminal, then quits. Give its app instance time to
    # exit, but never proceed if that hand-over does not happen.
    flock -w 5 8 || { warn "Close DeckOps before uninstalling it, then try again."; return 1; }
    if [ -e "$INSTALL_DIR/.update/transaction.json" ] || [ -L "$INSTALL_DIR/.update/transaction.json" ]; then
        warn "Finish or recover the interrupted DeckOps update before uninstalling."
        return 1
    fi
}

# ── The other branch ─────────────────────────────────────────────────────────
# Stable (~/DeckOps) and Nightly (~/DeckOps-Nightly) can be installed side by
# side. While the other one is installed, its install dir, config, VDF ledger,
# desktop entries, its own Steam shortcut and its Offline launcher shortcut are
# left alone, and so is ~/.local/share/deckops, which both branches use
# (Plutonium prefix, Offline Mode, save backups). Even an incomplete sibling
# is protected: its absence of src/main.py does not authorize deleting its
# directory, config or shortcuts.
if [ "$INSTALL_DIR_NAME" = "DeckOps-Nightly" ]; then
    OTHER_DIR_NAME="DeckOps";         OTHER_XDG_ID="deckops";         OTHER_TITLE="DeckOps"
else
    OTHER_DIR_NAME="DeckOps-Nightly"; OTHER_XDG_ID="deckops-nightly"; OTHER_TITLE="DeckOps Nightly"
fi
OTHER_DIR="$HOME/$OTHER_DIR_NAME"
KEEP_OTHER=""
# An incomplete install (or an unknown directory with this name) is not ours to
# delete. Treat any existing sibling as protected; repointing will refuse to
# remove this branch if the sibling lacks files needed by Steam.
{ [ -e "$OTHER_DIR" ] || [ -L "$OTHER_DIR" ]; } && KEEP_OTHER=1
# For the embedded Python steps below
export DECKOPS_INSTALL_DIR="$INSTALL_DIR" DECKOPS_OTHER_DIR="$OTHER_DIR" \
       DECKOPS_OTHER_XDG_ID="$OTHER_XDG_ID" DECKOPS_OTHER_TITLE="$OTHER_TITLE" \
       DECKOPS_KEEP_OTHER="$KEEP_OTHER"

echo ""
echo -e "${BOLD}  $APP_TITLE -- Full Uninstaller${CLEAR}"
echo ""

# Only an explicit "Yes, Uninstall" goes ahead. The buttons used to be swapped
# (OK labelled "Cancel"), so Escape, the window's X or a zenity failure -- all
# non-zero -- started the uninstall, and without zenity it ran unasked.
if [ -n "$KEEP_OTHER" ]; then
    CONFIRM_TEXT="This removes only $APP_TITLE. Shared games, Steam entries, Plutonium data and $OTHER_TITLE stay in place. If Steam has to be closed so your games keep launching, it is closed first.\n\nContinue?"
else
    CONFIRM_TEXT="This will remove DeckOps' client files, shortcuts and launch options. Your Steam games and backed-up saves will be kept. Unrelated Plutonium data will be left alone.\n\nContinue?"
fi
if command -v zenity >/dev/null 2>&1; then
    zenity --question \
        --title="$APP_TITLE Uninstaller" \
        --text="$CONFIRM_TEXT" \
        --ok-label="Yes, Uninstall" \
        --cancel-label="Cancel" 2>/dev/null
    CONFIRM=$?
else
    echo -e "$CONFIRM_TEXT"
    CONFIRM=1
    read -r -p "  Type yes to uninstall: " CONFIRM_ANSWER </dev/tty 2>/dev/null || CONFIRM_ANSWER=""
    [ "$CONFIRM_ANSWER" = "yes" ] && CONFIRM=0
fi

if [ "$CONFIRM" -ne 0 ]; then
    echo "  Uninstall cancelled."
    command -v zenity >/dev/null 2>&1 && \
        zenity --info --title="$APP_TITLE" --text="Uninstall cancelled." 2>/dev/null
    exit 0
fi

echo ""

# Settings runs this script directly; it does not pass through launcher.sh.
if [ -d "$INSTALL_DIR" ]; then
    lock_uninstall || exit 1
fi

# Use Steam's own shutdown command for a clean exit. This ensures Steam
# flushes config files and syncs cloud saves before exiting.
# The Steam client itself, not its helpers (wrapper.kill_steam's pattern): a bare
# "ubuntu12_32/steam" also matches steam-launch-wrapper and steam-runtime-*.
STEAM_CLIENT_PATTERN='ubuntu12_32/steam( |$)'
steam_running() {
    pgrep -x "steam" > /dev/null 2>&1 || pgrep -f "steam.sh" > /dev/null 2>&1
}
# SIGTERM makes the client shut down cleanly and write its config, like
# `steam -shutdown`; never SIGKILL (that can corrupt localconfig.vdf).
term_steam() {
    pkill -TERM -f "$STEAM_CLIENT_PATTERN" > /dev/null 2>&1
}
close_steam() {
    if steam_running; then
        # Flatpak Steam has no `steam` on PATH: the bare `steam -shutdown` did
        # nothing there, and the wait below ran out after 120 s and stopped the
        # uninstall every time.
        local asked=""
        if command -v steam > /dev/null 2>&1; then
            steam -shutdown 2>/dev/null && asked=1
        elif command -v flatpak > /dev/null 2>&1; then
            if command -v timeout > /dev/null 2>&1; then
                timeout 30 flatpak run com.valvesoftware.Steam -shutdown > /dev/null 2>&1 && asked=1
            else
                flatpak run com.valvesoftware.Steam -shutdown > /dev/null 2>&1 && asked=1
            fi
        fi
        [ -n "$asked" ] || term_steam

        # Wait for Steam to finish closing
        local deadline=$((SECONDS + 120))
        local nudge=$((SECONDS + 20))
        while steam_running; do
            # The shutdown request was accepted but Steam is still up (an old
            # client, a command that only reached a helper): ask the client once
            if [ -n "$asked" ] && [ $SECONDS -ge $nudge ]; then
                term_steam
                asked=""
            fi
            if [ $SECONDS -ge $deadline ]; then
                warn "Steam did not close within 120 seconds."
                warn "Please close Steam manually and re-run the uninstaller."
                exit 1
            fi
            sleep 1
        done
        sleep 3
        sync
        success "Steam closed."
    else
        skip "Steam was not running."
    fi
}

STEAM_ROOTS=(
    "$HOME/.local/share/Steam"
    "$HOME/.steam/steam"
    "$HOME/.steam/root"
    "$HOME/.steam/debian-installation"
    # Steam from Flatpak (detect_games.STEAM_PATHS has the same two)
    "$HOME/.var/app/com.valvesoftware.Steam/data/Steam"
    "$HOME/.var/app/com.valvesoftware.Steam/.local/share/Steam"
    # Steam from Snap (detect_games.STEAM_PATHS, after the Flatpak paths)
    "$HOME/snap/steam/common/.local/share/Steam"
    "/run/media/mmcblk0p1/.local/share/Steam"
    "/home/deck/.local/share/Steam"
)

# The Steam folder DeckOps was set up with comes first. The list above is only a
# guess: with Steam somewhere else it found nothing and the uninstaller refused to
# run ("Install kept") for anyone with a custom location.
CONFIGURED_STEAM_ROOT=$(python3 - "$INSTALL_DIR/deckops.json" 2>/dev/null <<'PY'
import json, sys
try:
    with open(sys.argv[1]) as f:
        root = json.load(f).get("steam_root")
    print(root if isinstance(root, str) else "")
except Exception:
    pass
PY
)
[ -z "$CONFIGURED_STEAM_ROOT" ] || STEAM_ROOTS=("${CONFIGURED_STEAM_ROOT/#\~/$HOME}" "${STEAM_ROOTS[@]}")

STEAM_ROOT=""
for r in "${STEAM_ROOTS[@]}"; do
    [[ "$r" = /* ]] || continue
    if [ -d "$r/steamapps" ]; then
        # Native Steam aliases (~/.steam/steam, ~/.steam/root) are normal. Once
        # the root is chosen, do not follow redirects *beneath* that root.
        STEAM_ROOT=$(realpath -e -- "$r")
        break
    fi
done

export DECKOPS_STEAM_ROOT="$STEAM_ROOT"
if [ -n "$STEAM_ROOT" ]; then
    for p in "$STEAM_ROOT/steamapps" "$STEAM_ROOT/steamapps/common" \
             "$STEAM_ROOT/steamapps/libraryfolders.vdf" "$STEAM_ROOT/config" \
             "$STEAM_ROOT/config/config.vdf" "$STEAM_ROOT/config/config.vdf.deckops_uninstall.bak" \
             "$STEAM_ROOT/appcache" "$STEAM_ROOT/appcache/appinfo.vdf" \
             "$STEAM_ROOT/appcache/appinfo.vdf.deckops_uninstall.bak" \
             "$STEAM_ROOT/userdata" "$STEAM_ROOT/userdata/"[0-9]* \
             "$STEAM_ROOT/userdata/"[0-9]*/config \
             "$STEAM_ROOT/userdata/"[0-9]*/config/{localconfig.vdf,shortcuts.vdf,grid,controller_configs} \
             "$STEAM_ROOT/userdata/"[0-9]*/config/{localconfig,shortcuts}.vdf{.bak,.deckops_uninstall.bak}; do
        [[ "$p" != *\** || -e "$p" || -L "$p" ]] || continue
        plain_path "$p" || { warn "Refusing redirected Steam path: $p"; exit 1; }
    done
fi

# Whatever this branch set up last points into its own folder: Steam launch
# options (prelaunch.sh, and on LCD the venv's python + src/cache_cleanup.py),
# non-Steam shortcuts (their program, start folder and launch options; the
# Plutonium Offline launcher) and DeckOps's scripts in game folders (the
# offline scripts call assets/LAN/lan_server.sh, the online ones prelaunch.sh).
# Once that folder is deleted those games no longer start. Point every such
# path at the same file in the other branch. If any path has no replacement,
# change nothing and keep this branch installed. Only prelaunch.sh may fall back
# to a shared copy: without the Python environment it just starts the game.
REPOINT_PY='
import glob, json, os, re, shutil, sys, tempfile
mode = sys.argv[1]
ours = os.environ["DECKOPS_INSTALL_DIR"].rstrip("/")
other = os.environ["DECKOPS_OTHER_DIR"].rstrip("/")
sr = os.environ.get("DECKOPS_STEAM_ROOT", "")
shared = os.path.expanduser("~/.local/share/deckops/prelaunch.sh")
# Exactly this folder (not "DeckOps-Nightly2") plus an optional sub path, up to
# the end of the quoted value / NUL-terminated shortcuts.vdf string
END = rb"\s\"\x27\\\x00"
pat = re.compile(re.escape(ours.encode()) + rb"(/[^" + END + rb"]*)?(?=[" + END + rb"]|$)")
# DeckOps game-folder scripts (plutonium.STEAM_MENU_EXES, OLED_OWN_WRAPPER_EXES,
# OLED_LAN_WRAPPER_NAMES)
NAMES = {f"{g}plut{m}{s}.exe" for g in ("t4", "t5", "t6") for m in ("sp", "mp", "zm") for s in ("", "_lan")}
NAMES |= {"iw5plutmp.exe", "iw5plutmp_lan.exe", "iw5plutds.exe", "iw5plutds_lan.exe", "iw5plut_lan.sh"}
NAMES |= {f"{g}plut_lan_{m}.sh" for g in ("t4", "t5", "t6") for m in ("sp", "mp", "zm")}

steam_files = []
if sr:
    for n in ("localconfig.vdf", "shortcuts.vdf"):
        steam_files += sorted(glob.glob(os.path.join(sr, "userdata", "*", "config", n)))

def read(p, required=False):
    try:
        with open(p, "rb") as f:
            return f.read()
    except OSError:
        if required:
            raise
        return b""

def shortcut_strings(data):
    """Validate the entire typed VDF before editing; return string byte ranges.
    Refuse unknown types/truncation rather than replacing bytes in integers."""
    if not data.startswith(b"\x00shortcuts\x00") or not data.endswith(b"\x08\x08"):
        raise ValueError("invalid shortcuts.vdf header/footer")
    pos, depth, ranges = len(b"\x00shortcuts\x00"), 1, []
    while pos < len(data) and depth:
        t = data[pos]; pos += 1
        if t == 8:
            depth -= 1
            continue
        if t not in (0, 1, 2, 3, 4, 6, 7, 10):
            raise ValueError("unknown shortcuts.vdf type")
        key_end = data.index(b"\x00", pos)
        if depth == 1 and (t != 0 or not data[pos:key_end].isdigit()):
            raise ValueError("invalid shortcuts.vdf entry key")
        pos = key_end + 1
        if t == 0:
            depth += 1
        elif t == 1:
            end = data.index(b"\x00", pos)
            ranges.append((pos, end))
            pos = end + 1
        else:
            pos += 8 if t in (7, 10) else 4
            if pos > len(data):
                raise ValueError("truncated shortcuts.vdf")
    if pos != len(data) - 1 or data[pos:] != b"\x08":
        raise ValueError("invalid shortcuts.vdf structure")
    return ranges

# Where DeckOps scripts can be: what this branch recorded, every Steam library,
# and the folders non-Steam shortcuts start from (own copies)
dirs, scripts = set(), set()
try:
    with open(os.path.join(ours, "deckops.json"), encoding="utf-8") as f:
        ours_config = json.load(f)
except FileNotFoundError:
    ours_config = {}  # never configured: nothing of ours to repoint
except (OSError, ValueError) as ex:
    raise ValueError(f"Nightly deckops.json is unreadable ({ex}); install kept for retry")
if not isinstance(ours_config, dict):
    raise ValueError("Nightly deckops.json is damaged; install kept for retry")
sg = ours_config.get("setup_games") or {}
if not isinstance(sg, dict):
    raise ValueError("Nightly setup_games is damaged; install kept for retry")
for e in sg.values():
    if isinstance(e, dict):
        for k in ("wrapper_path", "lan_wrapper_path"):
            if isinstance(e.get(k), str) and e[k]:
                scripts.add(e[k])
# Repointing files alone is not enough: the offline launcher and game library of
# the other branch enumerate only its own deckops.json. Do not remove this branch
# until the other has corresponding game setups and Offline Mode enabled.
try:
    with open(os.path.join(other, "deckops.json"), encoding="utf-8") as f:
        other_config = json.load(f)
except (OSError, ValueError):
    other_config = {}
other_setup = other_config.get("setup_games") or {}
if not isinstance(other_setup, dict):
    other_setup = {}
missing_setup = []
for key, entry in sg.items():
    if not isinstance(entry, dict):
        missing_setup.append(key)
        continue
    replacement = other_setup.get(key)
    if not isinstance(replacement, dict) or any(
        replacement.get(field, default) != entry.get(field, default)
        for field, default in (("client", ""), ("source", "steam"))
    ) or (entry.get("lan_wrapper_path") and (
        not isinstance(replacement.get("lan_wrapper_path"), str)
        or not os.path.isfile(replacement["lan_wrapper_path"])
        or os.path.realpath(replacement["lan_wrapper_path"]).startswith(os.path.realpath(ours) + os.sep)
    )):
        missing_setup.append(key)
if missing_setup or (ours_config.get("offline_mode") is True and other_config.get("offline_mode") is not True):
    print("Set up these games in the other DeckOps build before uninstalling this one: "
          + ", ".join(sorted(missing_setup)) if missing_setup else
          "Enable Offline Mode in the other DeckOps build before uninstalling this one.")
    sys.exit(3)
libs = [os.path.join(sr, "steamapps")] if sr else []
lf = read(os.path.join(sr, "steamapps", "libraryfolders.vdf")) if sr else b""
libs += [os.path.join(m.decode(errors="surrogateescape"), "steamapps")
         for m in re.findall(rb"\"path\"\s+\"([^\"]+)\"", lf)]
libs += glob.glob("/run/media/*/steamapps") + glob.glob("/run/media/*/*/steamapps")
for lib in libs:
    dirs.update(glob.glob(os.path.join(lib, "common", "*")))
for p in steam_files:
    if p.endswith("shortcuts.vdf"):
        for m in re.findall(rb"\x01(?:exe|StartDir)\x00\"?([^\x00\"]+)", read(p), re.I):
            d = m.decode(errors="surrogateescape")
            dirs.add(d if os.path.isdir(d) else os.path.dirname(d))
for d in dirs:
    for n in NAMES:
        scripts.add(os.path.join(d, n))
script_files = []
for p in sorted(scripts):
    data = read(p)
    if os.path.isfile(p) and 0 < len(data) < 65536 and data.startswith(b"#!/bin/bash") \
            and os.path.basename(p) in NAMES:
        script_files.append(p)

hits, missing, mapping = {}, set(), {}
for p in steam_files + script_files:
    data = read(p, required=True)
    if p.endswith("shortcuts.vdf"):
        ranges = shortcut_strings(data)
        matches = list(pat.finditer(data))
        if any(not any(start <= m.start() and m.end() <= end for start, end in ranges)
               for m in matches):
            raise ValueError(f"unsafe shortcut replacement in {p}")
    else:
        matches = list(pat.finditer(data))
    found = {m.group(0) for m in matches}
    if not found:
        continue
    hits[p] = data
    for old in found:
        rel = old[len(ours.encode()):].decode(errors="surrogateescape")
        if os.path.exists(other + rel):
            mapping[old] = (other + rel).encode(errors="surrogateescape")
        elif rel == "/prelaunch.sh" and (os.path.isfile(shared) or os.path.isfile(ours + rel)):
            mapping[old] = shared.encode()
        else:
            missing.add(ours + rel)

if missing:
    for m in sorted(missing):
        print(m)
    sys.exit(3)
if mode == "check":
    if any(p in steam_files for p in hits):
        print("NEED_STEAM")
    for p in hits:
        print("will update " + p)
    sys.exit(0)

if shared.encode() in mapping.values() and not os.path.isfile(shared):
    os.makedirs(os.path.dirname(shared), exist_ok=True)
    shutil.copy2(os.path.join(ours, "prelaunch.sh"), shared)
    os.chmod(shared, 0o755)
for p, data in hits.items():
    new = pat.sub(lambda m: mapping[m.group(0)], data)
    if new == data:
        continue
    if p in steam_files:
        shutil.copy2(p, p + ".bak")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".deckops-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, os.stat(p).st_mode & 0o7777)
        os.replace(tmp, p)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    print("updated " + p)
'

repoint_to_other() {
    local out rc
    export DECKOPS_STEAM_ROOT="$STEAM_ROOT"
    out=$(python3 -c "$REPOINT_PY" check 2>&1); rc=$?
    if [ $rc -eq 3 ]; then
        warn "Some games and shortcuts use files that only $APP_TITLE has and $OTHER_TITLE does not:"
        printf '%s\n' "$out" | sed 's/^/           /'
        warn "Open $OTHER_TITLE and run Set Up for those games (or Repair Shortcuts), then uninstall $APP_TITLE again."
        return 1
    elif [ $rc -ne 0 ]; then
        printf '%s\n' "$out" | sed 's/^/           /'
        return 1
    fi
    [ -n "$out" ] || return 0
    info "Games and shortcuts still use $APP_TITLE's files; pointing them at $OTHER_TITLE ..."
    printf '%s\n' "$out" | grep -q '^NEED_STEAM' && close_steam
    python3 -c "$REPOINT_PY" apply | sed 's/^/           /'
    [ "${PIPESTATUS[0]}" -eq 0 ] || return 1
    success "Games and shortcuts now use $OTHER_TITLE's files"
}

if [ -z "$STEAM_ROOT" ]; then
    warn "Steam root not found; cannot verify launch options and shortcuts. Install kept."
    exit 1
fi

if [ -n "$KEEP_OTHER" ]; then
    if [ ! -f "$OTHER_DIR/src/main.py" ]; then
        warn "$OTHER_DIR is incomplete or unrecognized; cannot transfer game launches safely."
        warn "Repair $OTHER_TITLE before uninstalling $APP_TITLE. Both directories were kept."
        exit 1
    fi
    info "$OTHER_TITLE is also installed ($OTHER_DIR)."
    info "Keeping shared game files, Steam settings and Plutonium data for $OTHER_TITLE."
    repoint_to_other || { warn "Could not point your games at $OTHER_TITLE, so $APP_TITLE was left installed. Nothing was removed."; exit 1; }
    # Both branches configure the same games and Steam profiles. Removing
    # shared files or reversing Steam edits here would break the other branch.
    # Only remove this branch's own app and desktop shortcuts.
    for shortcut in "$HOME/.local/share/applications/${XDG_ID}.desktop" \
                    "$HOME/Desktop/${INSTALL_DIR_NAME}.desktop"; do
        [ ! -f "$shortcut" ] || rm -f "$shortcut" || warn "Could not remove $shortcut"
    done
    # This branch's VDF ledger records Steam edits that stay in place for the
    # other branch. Hand the records only this ledger has to the other one, so
    # its uninstaller can still reverse them; if that fails, keep this config.
    KEEP_OWN_CONFIG=""
    if [ -f "$HOME/.config/$XDG_ID/vdf_edits.json" ]; then
        if python3 - "$HOME/.config/$XDG_ID/vdf_edits.json" \
                "$HOME/.config/$OTHER_XDG_ID/vdf_edits.json" <<'PYEOF'
# Merge this branch's VDF ledger into the other branch's (wrapper.py format:
# nested JSON objects; the other ledger's existing values win)
import json, os, sys, tempfile
src, dst = sys.argv[1], sys.argv[2]
with open(src, encoding="utf-8") as f:
    ours = json.load(f)
if not isinstance(ours, dict):
    raise ValueError("ledger is not a JSON object")
try:
    with open(dst, encoding="utf-8") as f:
        theirs = json.load(f)
except FileNotFoundError:
    theirs = {}
if not isinstance(theirs, dict):
    raise ValueError("other ledger is not a JSON object")

def merge(into, new):
    added = 0
    for k, v in new.items():
        if k not in into:
            into[k] = v
            added += 1
        elif isinstance(into[k], dict) and isinstance(v, dict):
            added += merge(into[k], v)
    return added

added = merge(theirs, ours)
if added:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dst), prefix=".deckops-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(theirs, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dst)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
print(f"  {added} Steam edit record(s) handed over")
PYEOF
        then
            success "Steam edit records handed to $OTHER_TITLE"
        else
            warn "Could not hand Steam edit records to $OTHER_TITLE; kept $HOME/.config/$XDG_ID"
            KEEP_OWN_CONFIG=1
        fi
    fi
    if [ -n "$KEEP_OWN_CONFIG" ]; then
        rm -rf "$INSTALL_DIR" \
            || { warn "Could not fully remove $APP_TITLE; check $INSTALL_DIR"; exit 1; }
    else
        rm -rf "$INSTALL_DIR" "$HOME/.config/$XDG_ID" \
            || { warn "Could not fully remove $APP_TITLE; check $INSTALL_DIR"; exit 1; }
    fi
    if [ "$XDG_ID" != "deckops" ]; then
        rm -rf "$HOME/.local/share/$XDG_ID" \
            || warn "Could not remove $HOME/.local/share/$XDG_ID"
    fi
    success "$APP_TITLE removed. $OTHER_TITLE and shared game setup were kept."
    info "Steam games and shortcuts shared by both branches were left in place."
    # The terminal closes on exit, so this result used to be shown to nobody
    if command -v zenity >/dev/null 2>&1; then
        zenity --info --no-markup --title="$APP_TITLE Uninstaller" \
            --text="$APP_TITLE removed."$'\n\n'"$OTHER_TITLE and the game setup both branches share were kept." \
            --timeout=15 2>/dev/null
    fi
    pause_if_terminal
    exit 0
fi

if [ ! -d "$INSTALL_DIR" ]; then
    warn "No Nightly install directory was found; nothing was removed."
    exit 1
fi

# Normal uninstall edits Steam config and game files too. Steam must be fully
# closed before those writes, or its in-memory state can restore DeckOps launch
# options after the uninstaller has removed the files they reference.
close_steam

find_install_dir() {
    local appid="$1" dir found
    local search_dirs=()
    while IFS= read -r dir; do
        [ -n "$dir" ] && search_dirs+=("$dir")
    done < <(steam_library_steamapps)
    for dir in "${search_dirs[@]}"; do
        found=$(safe_game_install_dir "$dir" "$appid") || continue
        [ -n "$found" ] && { printf '%s\n' "$found"; return 0; }
    done
    printf '\n'
}

restore_exe() {
    local install_dir="$1"
    local exe_name="$2"
    local exe_path="$install_dir/$exe_name"
    local bak_path="$exe_path.bak"
    local old_path="$exe_path.old"
    # Stock copy kept before AlterWare's CDN build replaced it (alterware.py)
    local orig_path="$exe_path.deckops_orig"

    if [ -f "$orig_path" ]; then
        mv -f "$orig_path" "$exe_path" && success "Restored $exe_name (stock copy)" || { warn "Failed to restore $exe_name"; FAILED=1; }
    elif [ -f "$bak_path" ] || [ -f "$old_path" ]; then
        local backup="$bak_path" ext=".bak"
        [ -f "$bak_path" ] || { backup="$old_path"; ext=".old"; }
        # Mirrors plutonium._restore_original_exe: a backup only goes back over
        # a missing exe or DeckOps' wrapper script. A real exe there (Steam
        # verified the game, or the player replaced it) is left alone. The
        # old IW3SP/IW4x/T6SP-MOD swaps put the mod binary in place, and their
        # installers restore those backups unconditionally (iw3sp.py, iw4x.py,
        # t6sp_mod.py), so the uninstaller does too.
        if [ ! -e "$exe_path" ] || [ "$(head -c 2 "$exe_path" 2>/dev/null)" = "#!" ] \
                || [[ " iw3sp.exe iw4mp.exe t6sp.exe " == *" $exe_name "* ]]; then
            mv -f "$backup" "$exe_path" && success "Restored $exe_name (from $ext)" || { warn "Failed to restore $exe_name"; FAILED=1; }
        else
            skip "$exe_name is a real game file -- kept it and its $ext backup"
        fi
    elif [ -f "$exe_path" ]; then
        skip "$exe_name -- no backup found (may already be original)"
    else
        skip "$exe_name -- not found"
    fi
}

# CoD4's Miles audio DLL (mss32.dll) is replaced by both CoD4 clients:
#   - CoD4x: setup.exe drops a chain-loader mss32.dll and keeps the stock
#     one as miles32.dll (cod4x.py). Moving miles32.dll back restores it.
#   - CoD4R: overwrites iw3mp.exe, mss32.dll and miles32.dll with its own
#     builds and keeps no backup (cod4r.py), so only a Steam file
#     verification can bring the stock files back.
# miles32.dll is not a stock CoD4 file, so it never needs to survive.
# Must run before deckops_cod4x.json / deckops_cod4r.json are deleted.
# Sets COD4_NEEDS_VERIFY=1 when the stock files can't be restored here.
COD4_NEEDS_VERIFY=0
restore_cod4_audio() {
    local d="$1"
    local mss="$d/mss32.dll"
    local miles="$d/miles32.dll"

    if [ -f "$d/deckops_cod4r.json" ]; then
        # miles32.dll is CoD4R's patched build here, not the stock backup.
        [ -f "$miles" ] && rm -f "$miles" && success "Removed miles32.dll (CoD4R)"
        # Newer installs keep the stock files as .deckops_orig (cod4x.keep_stock_files)
        if [ -f "$d/iw3mp.exe.deckops_orig" ] && [ -f "$d/mss32.dll.deckops_orig" ]; then
            mv -f "$d/iw3mp.exe.deckops_orig" "$d/iw3mp.exe" && \
            mv -f "$d/mss32.dll.deckops_orig" "$d/mss32.dll" && \
                success "Restored the stock iw3mp.exe and mss32.dll" || \
                { warn "Failed to restore iw3mp.exe/mss32.dll -- verify Call of Duty 4 in Steam"; COD4_NEEDS_VERIFY=1; }
        else
            warn "CoD4R replaced iw3mp.exe and mss32.dll without a backup."
            warn "Verify Call of Duty 4 in Steam to restore them."
            COD4_NEEDS_VERIFY=1
        fi
    elif [ -f "$miles" ]; then
        if [ -f "$mss" ] && cmp -s "$mss" "$miles"; then
            # Chain-loader never landed; mss32.dll is already the original.
            rm -f "$miles" && success "Removed duplicate miles32.dll"
        elif mv -f "$miles" "$mss"; then
            success "Restored original mss32.dll (from miles32.dll)"
        else
            warn "Failed to restore mss32.dll -- verify Call of Duty 4 in Steam"
            COD4_NEEDS_VERIFY=1
        fi
    elif [ -f "$d/deckops_cod4x.json" ]; then
        # CoD4x was installed but its backup is gone: mss32.dll may still
        # be the chain-loader, which can't load anything once removed.
        warn "No miles32.dll backup found -- verify Call of Duty 4 in Steam"
        COD4_NEEDS_VERIFY=1
    fi
}

info "Restoring original game executables..."

if [ -n "$STEAM_ROOT" ]; then
    # iw3sp and iw4x now use the rename scheme — restore from .bak alongside Plutonium games.
    declare -A GAME_EXES=(
        [7940]="iw3sp.exe"
        [10190]="iw4mp.exe"
        [42690]="iw5mp.exe"
        [42750]="iw5mp_server.exe"
        [202970]="t6sp.exe"
    )
    declare -A GAME_EXES_MULTI=(
        [10090]="CoDWaW.exe CoDWaWmp.exe"
        [42700]="BlackOps.exe BlackOpsMP.exe"
        [202990]="t6mp.exe t6zm.exe"
        [209160]="iw6sp64_ship.exe iw6mp64_ship.exe"
        [209650]="s1_sp64_ship.exe s1_mp64_ship.exe"
    )

    for appid in "${!GAME_EXES[@]}"; do
        dir=$(find_install_dir "$appid") || true
        if [ -n "$dir" ]; then
            for exe in ${GAME_EXES[$appid]}; do
                restore_exe "$dir" "$exe"
            done
        fi
    done

    for appid in "${!GAME_EXES_MULTI[@]}"; do
        dir=$(find_install_dir "$appid") || true
        if [ -n "$dir" ]; then
            for exe in ${GAME_EXES_MULTI[$appid]}; do
                restore_exe "$dir" "$exe"
            done
        fi
    done
fi
echo ""
if [ "$FAILED" -ne 0 ]; then
    warn "Could not restore every game executable. DeckOps and its settings were kept so you can retry after fixing the errors above."
    exit 2
fi

# Helpers for reading Steam's binary shortcuts.vdf, shared by the Python blocks
# below that decide which shortcuts and game folders are DeckOps'. Those blocks cannot import from
# src/ (it is already gone by now), so the helpers are written to a temp dir and
# put on PYTHONPATH.
DECKOPS_PY_HELPERS="$(mktemp -d)" || { LAST_WARN="Could not create a temporary folder."; exit 1; }
# Removed by on_exit (the script's one EXIT trap)
CLEAN_PY_HELPERS="$DECKOPS_PY_HELPERS"
export PYTHONPATH="$DECKOPS_PY_HELPERS${PYTHONPATH:+:$PYTHONPATH}"
cat > "$DECKOPS_PY_HELPERS/deckops_vdf.py" <<'PYEOF'
"""Read Steam's binary shortcuts.vdf and tell DeckOps' shortcuts from the user's.

A shortcut counts as DeckOps' if its tags section contains "DeckOps" (every
shortcut DeckOps has written carries that tag), or if its exe, start dir or
launch options point into a place DeckOps manages. A shortcut that merely shares
a title with one of DeckOps' (a user's own Call of Duty shortcut, say) is not.
"""

import os
import re


def write_file(path, data):
    """Replace path with data (bytes) all at once: a temp file next to it, flushed to
    disk, then renamed over it, keeping the file's permissions. A crash or a full disk
    leaves the old file or the new one, never a cut-off Steam config."""
    import tempfile
    folder = os.path.dirname(path) or "."
    try:
        mode = os.stat(path).st_mode & 0o7777
    except OSError:
        mode = None
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".deckops-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# Where DeckOps' shortcuts point: its install dirs (Stable and Nightly), its data
# dir, and the launchers and wrappers it generates.
DECKOPS_PATHS = (
    "/DeckOps-Nightly/", "/DeckOps/", "/deckops/",
    "cache_cleanup.py", "/lcd_wrappers/", "DeckOps-T7X", "DeckOps_Offline", "launcher_offline.sh",
)


def split_entries(raw):
    """The shortcut entries of a shortcuts.vdf body, found by walking the typed
    binary format (0x08 also occurs inside integers, so splitting on it breaks).
    Each entry comes back whole: its 0x00 <index> 0x00 start up to its closing
    0x08. Returns None if the data is not the expected shape."""
    entries, pos = [], 0
    try:
        while raw[pos] != 0x08:                    # 0x08 ends the outer map
            if raw[pos] != 0x00:
                return None
            start = pos
            key_end = raw.index(b'\x00', pos + 1)
            if not raw[pos + 1:key_end].isdigit():
                return None
            pos = key_end + 1
            depth = 1
            while depth:
                t = raw[pos]
                pos += 1
                if t == 0x08:
                    depth -= 1
                    continue
                pos = raw.index(b'\x00', pos) + 1  # the field's key
                if t == 0x00:
                    depth += 1
                elif t == 0x01:
                    pos = raw.index(b'\x00', pos) + 1
                elif t in (0x02, 0x03, 0x04, 0x06):
                    pos += 4
                elif t in (0x07, 0x0A):
                    pos += 8
                else:
                    return None
                if pos > len(raw):
                    return None
            entries.append(raw[start:pos])
    except (IndexError, ValueError):
        return None
    return entries if raw[pos:] == b'\x08\x08' else None


def _read_map(b, pos):
    out = {}
    while True:
        t = b[pos]
        pos += 1
        if t == 0x08:
            return out, pos
        k_end = b.index(b'\x00', pos)
        key = b[pos:k_end].decode("utf-8", "replace")
        pos = k_end + 1
        if t == 0x00:
            out[key], pos = _read_map(b, pos)
        elif t == 0x01:
            v_end = b.index(b'\x00', pos)
            out[key] = b[pos:v_end].decode("utf-8", "replace")
            pos = v_end + 1
        elif t in (0x02, 0x03, 0x04, 0x06):
            out[key] = b[pos:pos + 4]
            pos += 4
        elif t in (0x07, 0x0A):
            out[key] = b[pos:pos + 8]
            pos += 8
        else:
            raise ValueError("unknown field type")


def entry_fields(blob):
    """{key: value} of one entry (top-level keys lower-cased, nested maps as
    dicts), or None if it does not parse cleanly."""
    try:
        fields, pos = _read_map(blob, blob.index(b'\x00', 1) + 1)
    except (IndexError, ValueError):
        return None
    if pos != len(blob):
        return None
    return {k.lower(): v for k, v in fields.items()}


def is_deckops(fields):
    tags = fields.get("tags")
    if isinstance(tags, dict) and "DeckOps" in tags.values():
        return True
    where = " ".join(fields[k] for k in ("exe", "startdir", "launchoptions")
                     if isinstance(fields.get(k), str))
    return any(p in where for p in DECKOPS_PATHS)


def reindex(blob, index):
    """Replace only the validated entry's numeric key, leaving its body intact."""
    if entry_fields(blob) is None:
        raise ValueError("invalid shortcut entry")
    end = blob.index(b'\x00', 1)
    return b'\x00' + str(index).encode() + blob[end:]


def is_deckops_entry(blob):
    """True only for an entry that parses and is DeckOps'. One that does not
    parse is not, so it is left alone."""
    fields = entry_fields(blob)
    return fields is not None and is_deckops(fields)


def has_sentinel(folder):
    """True if a DeckOps installer left its deckops_*.json marker file in folder.
    They write one only where they installed something."""
    try:
        return any(n.startswith("deckops_") and n.endswith(".json") for n in os.listdir(folder))
    except OSError:
        return False


def _plain_directory(path):
    """Reject traversal and symlink redirection in untrusted Steam library paths."""
    return (isinstance(path, str) and os.path.isabs(path) and os.path.normpath(path) == path
            and os.path.isdir(path) and os.path.realpath(path) == path and not os.path.islink(path))


def find_install_dir(steam_root, appid):
    """Return an app's real directory only when metadata resolves beneath common/."""
    if not re.fullmatch(r"[0-9]+", str(appid)) or not _plain_directory(steam_root):
        return None
    steamapps_dirs = []

    def add_library(path):
        if not _plain_directory(path):
            return
        for steamapps in (os.path.join(path, "steamapps"),
                          os.path.join(path, "SteamLibrary", "steamapps")):
            if _plain_directory(steamapps) and steamapps not in steamapps_dirs:
                steamapps_dirs.append(steamapps)

    add_library(steam_root)
    libraries = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
    try:
        if not os.path.islink(libraries):
            with open(libraries, encoding="utf-8", errors="replace") as stream:
                for path in re.findall(r'"path"\s+"([^"\r\n]+)"', stream.read()):
                    add_library(path)
    except OSError:
        pass
    import glob
    for pattern in ("/run/media/deck/*",):
        for path in glob.glob(pattern):
            add_library(path)

    for steamapps in steamapps_dirs:
        manifest = os.path.join(steamapps, f"appmanifest_{appid}.acf")
        if os.path.islink(manifest) or not os.path.isfile(manifest):
            continue
        try:
            with open(manifest, encoding="utf-8", errors="replace") as stream:
                match = re.search(r'"installdir"\s+"([^"\r\n]+)"', stream.read())
        except OSError:
            continue
        name = match.group(1) if match else ""
        if not name or "/" in name or "\\" in name or name in (".", "..") \
                or any(ord(char) < 32 for char in name):
            continue
        common = os.path.join(steamapps, "common")
        target = os.path.join(common, name)
        if (_plain_directory(common) and _plain_directory(target)
                and os.path.commonpath((common, target)) == common and target != common):
            return target
    return None


def readable(data):
    """True if data is a shortcuts.vdf that entries() can read."""
    header = b'\x00shortcuts\x00'
    return data.startswith(header) and split_entries(data[len(header):]) is not None


def entries(data):
    """(fields, is_deckops) for each shortcut in a whole shortcuts.vdf file.
    Yields nothing if the file is not in the expected shape."""
    header = b'\x00shortcuts\x00'
    if not data.startswith(header):
        return
    for blob in split_entries(data[len(header):]) or ():
        fields = entry_fields(blob)
        if fields is not None:
            yield fields, is_deckops(fields)
PYEOF

info "Restoring non-Steam (My Own) game executables..."

# Scan shortcuts.vdf for games added via the My Own flow. These were
# detected by exe name and may have had their exes replaced with wrapper
# scripts. We restore from .bak the same way we do for Steam games.
python3 - << 'PYEOF'
import os

import deckops_vdf

STEAM_DIR    = os.environ.get("DECKOPS_STEAM_ROOT") or os.path.expanduser("~/.local/share/Steam")
USERDATA_DIR = os.path.join(STEAM_DIR, "userdata")

# Same exe list as detect_shortcuts.py EXE_TO_KEYS
KNOWN_EXES = [
    "iw3mp.exe", "iw3sp.exe", "iw4mp.exe", "iw4sp.exe",
    "iw5mp.exe", "iw5sp.exe", "CoDWaW.exe", "CoDWaWmp.exe",
    "BlackOps.exe", "BlackOpsMP.exe", "t6zm.exe", "t6mp.exe", "t6sp.exe",
    # Mod client exes (own shortcuts point at these, not original game exes)
    "iw4x.exe", "iw3sp_mod.exe", "T6SP-Mod.exe",
    # AlterWare mod client exes (own shortcuts point at these)
    "iw6-mod.exe", "s1-mod.exe",
    # LCD own Plutonium wrapper exes (written by plutonium.py, not original game files)
    "t4plutsp.exe", "t4plutmp.exe", "t5plutsp.exe", "t5plutmp.exe",
    "t6plutmp.exe", "t6plutzm.exe", "iw5plutmp.exe",
]

def parse_shortcuts(path):
    """Exe paths of the shortcuts DeckOps made, plus those of any shortcut in a
    folder a DeckOps installer left its marker in. The user's own shortcut to the
    same game is not ours, and neither is a .bak file next to it."""
    if not os.path.exists(path):
        return []
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception:
        return []
    if not deckops_vdf.readable(data):
        print(f"  {path} is not in the expected format, skipping")
        return []
    results = []
    for fields, mine in deckops_vdf.entries(data):
        exe = fields.get("exe", "").strip('"')
        if exe and (mine or deckops_vdf.has_sentinel(os.path.dirname(exe))):
            results.append(exe)
    return results

if not os.path.isdir(USERDATA_DIR):
    print("  No userdata found, skipping.")
    exit(0)

# Old IW3SP/IW4x/T6SP-MOD swaps put the mod binary over these; their installers
# restore the .bak unconditionally (iw3sp.py, iw4x.py, t6sp_mod.py)
BINARY_SWAP_EXES = {"iw3sp.exe", "iw4mp.exe", "t6sp.exe"}

def may_restore(exe_path):
    """Mirrors plutonium._restore_original_exe: the .bak only goes back over a
    missing exe or DeckOps' wrapper script, never over a real game exe."""
    if os.path.basename(exe_path).lower() in BINARY_SWAP_EXES or not os.path.lexists(exe_path):
        return True
    try:
        with open(exe_path, "rb") as f:
            return f.read(2) == b"#!"
    except OSError:
        return False

def restore(exe_path, label):
    """True if the .bak went back (one atomic rename, no gap without an exe)."""
    if not may_restore(exe_path):
        print(f"  Kept {label} and its .bak ({label} is a real game file)")
        return False
    try:
        os.replace(exe_path + ".bak", exe_path)
        print(f"  Restored {label} (from .bak)")
        return True
    except OSError as ex:
        print(f"  Failed to restore {label}: {ex}")
        return False

restored = set()
for uid in os.listdir(USERDATA_DIR):
    if not uid.isdigit() or int(uid) < 10000:
        continue
    vdf_path = os.path.join(USERDATA_DIR, uid, "config", "shortcuts.vdf")
    for exe_path in parse_shortcuts(vdf_path):
        exe_name = os.path.basename(exe_path)
        # Check both exact case and lowercase since detect_shortcuts matches lowercase
        if exe_name not in KNOWN_EXES and exe_name.lower() not in [e.lower() for e in KNOWN_EXES]:
            continue
        if exe_path in restored:
            continue
        bak_path = exe_path + ".bak"
        if os.path.exists(bak_path):
            if restore(exe_path, exe_name):
                restored.add(exe_path)
        else:
            # Also check in the start_dir for the exe
            install_dir = os.path.dirname(exe_path)
            for known in KNOWN_EXES:
                candidate = os.path.join(install_dir, known)
                candidate_bak = candidate + ".bak"
                if candidate_bak not in restored and os.path.exists(candidate_bak):
                    if restore(candidate, known):
                        restored.add(candidate_bak)

if not restored:
    print("  No non-Steam game backups found.")
PYEOF
echo ""

info "Backing up player save data before cleanup..."
SAVE_BACKUP_FAILED=false

BACKUP_ANSWER=0
if command -v zenity >/dev/null 2>&1; then
    zenity --question \
        --title="$APP_TITLE Uninstaller" \
        --text="Would you like to back up your save data before uninstalling?\n\nThis preserves player configs, stats, and custom classes\nso they can be restored if you reinstall later." \
        --ok-label="Yes, Back Up" \
        --cancel-label="No, Skip" 2>/dev/null
    BACKUP_ANSWER=$?
else
    # Without zenity the missing command's status (127) read as "No, Skip", and the
    # saves were never backed up. Ask in the terminal; backing up is the default.
    printf "  Back up your save data before uninstalling? [Y/n] "
    read -r _backup_ans </dev/tty 2>/dev/null || _backup_ans=""
    echo ""
    case "$_backup_ans" in [nN]*) BACKUP_ANSWER=1 ;; esac
fi

if [ "$BACKUP_ANSWER" -ne 0 ]; then
    skip "Save backup skipped by user."
else

DECKOPS_SRC="$INSTALL_DIR/src"
DECKOPS_VENV="$VENV_PYTHON"

if [ -f "$DECKOPS_SRC/save_backup.py" ]; then
    # Prefer the venv Python (has PyQt5, all deps) but fall back to system
    if [ -x "$DECKOPS_VENV" ]; then
        _PYBIN="$DECKOPS_VENV"
    else
        _PYBIN="python3"
    fi

    cd "$DECKOPS_SRC" && "$_PYBIN" save_backup.py backup "$STEAM_ROOT" 2>&1 | while IFS= read -r line; do
        echo "         $line"
    done
    _backup_exit=${PIPESTATUS[0]}

    if [ "$_backup_exit" -eq 0 ]; then
        success "Save backup complete."
    else
        SAVE_BACKUP_FAILED=true
        warn "Some saves could NOT be backed up (see above). Your Plutonium player data will be kept."
    fi
else
    skip "save_backup.py not found — skipping save backup."
fi

fi
echo ""

# ── (existing code continues below: info "Removing iw4x / cod4x / cod4r client files...") ──

info "Removing iw4x / cod4x / cod4r client files..."

if [ -n "$STEAM_ROOT" ]; then
    mw2_dir=$(find_install_dir 10190) || true
    if [ -n "$mw2_dir" ]; then
        for f in "iw4x.dll" "iw4x.exe" "iw4x-launcher.exe" "Unlinker.exe" \
                 "steam_appid.txt" "zone-conversion.log" "zonebuilder.exe"; do
            rm_path "$mw2_dir/$f" "$f"
        done
        # Launcher cache
        [ -d "$mw2_dir/cache" ] && rm -rf "$mw2_dir/cache" && success "Removed cache/" || true
        # Ask before removing DLC (~3 GB of free maps)
        _remove_mw2_dlc=false
        _has_dlc_iwds=false
        # Check new layout (main/iw4x/x86/) and legacy layout (iw4x/)
        if [ -d "$mw2_dir/main/iw4x/x86" ] && ls "$mw2_dir/main/iw4x/x86/"*.iwd >/dev/null 2>&1; then
            _has_dlc_iwds=true
        elif [ -d "$mw2_dir/iw4x" ] && ls "$mw2_dir/iw4x/"*.iwd >/dev/null 2>&1; then
            _has_dlc_iwds=true
        fi
        if $_has_dlc_iwds; then
            ask_no_default "Remove free MW2 DLC maps (~3 GB)?\n\nThese can be re-downloaded if you reinstall later." \
                "Remove" "Keep" && _remove_mw2_dlc=true
            $_remove_mw2_dlc || IW4X_DLC_KEPT=1
        fi
        if $_remove_mw2_dlc; then
            for d in "main/iw4x/x86" "iw4x" "iw4x-updoot"; do
                rm_path "${mw2_dir:?}/$d" "$d/" dir
            done
            # Remove DLC .ff files (new path and legacy path)
            [ -d "$mw2_dir/zone/iw4x" ] && rm -rf "$mw2_dir/zone/iw4x" && success "Removed zone/iw4x/" || true
            [ -d "$mw2_dir/zone/dlc" ] && rm -rf "$mw2_dir/zone/dlc" && success "Removed zone/dlc/" || true
        else
            # Remove subdirs and non-iwd files, keep DLC .iwd files
            for _iw4x_iwd_dir in "$mw2_dir/main/iw4x/x86" "$mw2_dir/iw4x"; do
                if [ -d "$_iw4x_iwd_dir" ]; then
                    find "$_iw4x_iwd_dir" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
                    find "$_iw4x_iwd_dir" -maxdepth 1 -type f ! -name "*.iwd" -delete
                    success "Removed ${_iw4x_iwd_dir##*/}/ client files (kept DLC maps)"
                fi
            done
            [ -d "$mw2_dir/iw4x-updoot" ] && rm -rf "$mw2_dir/iw4x-updoot" && success "Removed iw4x-updoot/" || true
        fi
        # Zone directories (new + legacy)
        for _zd in "zone/iw4x/x86/patch" "zone/iw4x/x86/zonebuilder" "zone/patch" "zone/zonebuilder"; do
            [ -d "$mw2_dir/$_zd" ] && rm -rf "${mw2_dir:?}/$_zd" && success "Removed $_zd/" || true
        done
    fi

    cod4_dir=$(find_install_dir 7940) || true
    if [ -n "$cod4_dir" ]; then
        # Read before the loop below deletes the metadata: only an install
        # DeckOps set up with CoD4R has an Mods/mp_bots of ours.
        _had_cod4r=""
        [ -f "$cod4_dir/deckops_cod4r.json" ] && _had_cod4r=1
        # Before the metadata below is deleted -- it tells CoD4x and CoD4R apart.
        restore_cod4_audio "$cod4_dir"
        for f in "cod4x_021.dll" "cod4x_loader.exe" "cod4x.exe" "deckops_cod4x.json" "servercache.dat"; do
            rm_path "$cod4_dir/$f" "$f"
        done
        # CoD4R files (miles32.dll is handled by restore_cod4_audio)
        for f in "Cod4R-DedRun.exe" "CoD4R-Launcher.exe" "deckops_cod4r.json" "pbgame.htm" "eula.txt"; do
            rm_path "$cod4_dir/$f" "$f"
        done
        for f in "jcod4r_00.iwd" "xcommon_glyphs.iwd" "xcommon_cod4qol.iwd" "xcommon_cod4r_weapons.iwd"; do
            rm_path "$cod4_dir/main/$f" "main/$f"
        done
        for f in "cod4r_patchv2.ff" "cod4r_controls.ff" "cod4r_ambfix.ff" "qol.ff"; do
            rm_path "$cod4_dir/zone/english/$f" "zone/english/$f"
        done
        # userraw/ is the player's: CoD4R keeps their identity key there
        # (cod4r_id.key -- lose it and the account is gone) and DeckOps writes
        # nothing else into it. It used to be deleted along with everything.
        [ ! -d "$cod4_dir/userraw" ] || skip "Kept userraw/ (your CoD4R identity key and player files)"
        if [ -n "$_had_cod4r" ]; then
            rm_path "${cod4_dir:?}/Mods/mp_bots" "Mods/mp_bots/" dir
        elif [ -d "$cod4_dir/Mods/mp_bots" ]; then
            skip "Kept Mods/mp_bots/ (not installed by DeckOps)"
        fi
    fi

    # This is player data, not a DeckOps-owned cache. A skipped or incomplete
    # save backup must never silently erase it (and even a backup can omit mods).
    COD4_APPDATA="$STEAM_ROOT/steamapps/compatdata/7940/pfx/drive_c/users/steamuser/AppData/Local/CallofDuty4MW"
    [ ! -d "$COD4_APPDATA" ] || skip "Kept unbacked CoD4 Wine prefix AppData: $COD4_APPDATA"

    # Remove CoD4R launcher settings from Wine prefix
    COD4R_APPDATA="$STEAM_ROOT/steamapps/compatdata/7940/pfx/drive_c/users/steamuser/AppData/Local/CoD4R"
    if [ -d "$COD4R_APPDATA" ]; then
        rm -rf "$COD4R_APPDATA" && success "Removed CoD4R Wine prefix AppData" || warn "Failed to remove CoD4R Wine prefix AppData"
    else
        skip "CoD4R Wine prefix AppData not found"
    fi

    # Remove CoD4x ProgramData staging area (setup.exe + GitHub fallback)
    COD4_PROGDATA="$STEAM_ROOT/steamapps/compatdata/7940/pfx/drive_c/ProgramData/CallofDuty4MW"
    if [ -d "$COD4_PROGDATA" ]; then
        rm -rf "$COD4_PROGDATA" && success "Removed CoD4 Wine prefix ProgramData" || warn "Failed to remove CoD4 Wine prefix ProgramData"
    else
        skip "CoD4 Wine prefix ProgramData not found"
    fi
fi
echo ""

info "Removing IW3SP-MOD files from CoD4 folder..."

if [ -n "$STEAM_ROOT" ]; then
    cod4_dir=$(find_install_dir 7940) || true
    if [ -n "$cod4_dir" ]; then
        for f in "iw3sp_mod.exe" "iw3sp_mod.dll" "deckops_iw3sp.json"; do
            rm_path "$cod4_dir/$f" "$f"
        done
        rm_path "$cod4_dir/iw3sp_mod" "iw3sp_mod/" dir
    else
        skip "CoD4 install directory not found"
    fi
fi
echo ""

info "Removing Rattpak's T6SP-MOD files from Black Ops II folder..."

if [ -n "$STEAM_ROOT" ]; then
    bo2sp_dir=$(find_install_dir 202970) || true
    if [ -n "$bo2sp_dir" ]; then
        for f in "T6SP-Mod.exe" "t6sp-mod.dll" "deckops_t6sp_mod.json"; do
            rm_path "$bo2sp_dir/$f" "$f"
        done
    else
        skip "Black Ops II SP install directory not found"
    fi
fi
echo ""

info "Removing CleanOps files from Black Ops III folder..."

if [ -n "$STEAM_ROOT" ]; then
    bo3_dir=$(find_install_dir 311210) || true
    if [ -n "$bo3_dir" ]; then
        # The DLL name alone is not proof of ownership (ReShade and other mods
        # use it too). Only remove a binary whose hash is recorded by DeckOps.
        if [ -f "$bo3_dir/d3d11.dll" ]; then
            if python3 - "$bo3_dir" 2>/dev/null <<'PYEOF'
import hashlib, json, os, sys
folder = sys.argv[1]
with open(os.path.join(folder, "deckops_cleanops.json"), encoding="utf-8") as f:
    meta = json.load(f)
expected = meta.get("d3d11_sha256") or meta.get("sha256")
with open(os.path.join(folder, "d3d11.dll"), "rb") as f:
    actual = hashlib.sha256(f.read()).hexdigest()
sys.exit(0 if isinstance(expected, str) and expected.lower() == actual else 1)
PYEOF
            then
                rm -f "$bo3_dir/d3d11.dll" && success "Removed owned d3d11.dll" || warn "Could not remove d3d11.dll"
            else
                skip "Unverified d3d11.dll kept (no matching DeckOps hash)"
            fi
        fi
        [ ! -f "$bo3_dir/deckops_cleanops.json" ] || rm -f "$bo3_dir/deckops_cleanops.json"
    else
        skip "Black Ops III install directory not found"
    fi
fi
echo ""

info "Removing T7X (DeckOps-T7X sibling directory)..."

if [ -n "$STEAM_ROOT" ]; then
    bo3_dir=$(find_install_dir 311210) || true
    if [ -n "$bo3_dir" ]; then
        t7x_sibling="$(dirname "$bo3_dir")/DeckOps-T7X"
        if [ -d "$t7x_sibling" ]; then
            rm -rf "$t7x_sibling" && success "Removed DeckOps-T7X directory" || warn "Could not remove DeckOps-T7X"
        else
            skip "DeckOps-T7X directory not found"
        fi
        # Clean up legacy T7X files from stock BO3 dir (pre-sibling installs)
        for f in "t7x.exe" "deckops_t7x.json"; do
            [ -f "$bo3_dir/$f" ] && rm -f "$bo3_dir/$f" && success "Removed legacy $f"
        done
        [ -d "$bo3_dir/t7x" ] && rm -rf "$bo3_dir/t7x" && success "Removed legacy t7x/ directory"
    else
        skip "Black Ops III install directory not found"
    fi
fi
echo ""

info "Removing AlterWare files from Ghosts and Advanced Warfare folders..."

if [ -n "$STEAM_ROOT" ]; then
    # Ghosts (appid 209160 covers both SP and MP install dir)
    ghosts_dir=$(find_install_dir 209160) || true
    if [ -n "$ghosts_dir" ]; then
        for f in "iw6-mod.exe" "alterware-launcher.json" "awcache.json" "deckops_alterware.json"; do
            rm_path "$ghosts_dir/$f" "$f (Ghosts)"
        done
        # Remove AlterWare data/ subdirectories (mod scripts, not base game)
        for d in "data/dw" "data/maps" "data/scripts" "data/ui_scripts" "data/sound"; do
            [ -d "$ghosts_dir/$d" ] && rm -rf "${ghosts_dir:?}/$d" && success "Removed $d/ (Ghosts)"
        done
        [ -f "$ghosts_dir/data/open_source_software_disclosure.txt" ] && rm -f "$ghosts_dir/data/open_source_software_disclosure.txt"
    else
        skip "Ghosts install directory not found"
    fi

    # Advanced Warfare (appid 209650 covers both SP and MP install dir)
    aw_dir=$(find_install_dir 209650) || true
    if [ -n "$aw_dir" ]; then
        for f in "s1-mod.exe" "alterware-launcher.json" "awcache.json" "deckops_alterware.json"; do
            rm_path "$aw_dir/$f" "$f (AW)"
        done
        for d in "data/dw" "data/maps" "data/scripts" "data/ui_scripts" "data/sound"; do
            [ -d "$aw_dir/$d" ] && rm -rf "${aw_dir:?}/$d" && success "Removed $d/ (AW)"
        done
        [ -f "$aw_dir/data/open_source_software_disclosure.txt" ] && rm -f "$aw_dir/data/open_source_software_disclosure.txt"
    else
        skip "Advanced Warfare install directory not found"
    fi
fi
echo ""

info "Removing mod client files from non-Steam (My Own) game folders..."

# For games added via the My Own flow, the install dir isnt in any Steam
# library. We find them by scanning shortcuts.vdf for known exe names and
# cleaning up the same files we would for Steam installs.
DECKOPS_DLC_KEPT_FLAG="$DECKOPS_PY_HELPERS/iw4x_dlc_kept" python3 - << 'PYEOF'
import os, shutil, filecmp, hashlib, json

import deckops_vdf

STEAM_DIR    = os.environ.get("DECKOPS_STEAM_ROOT") or os.path.expanduser("~/.local/share/Steam")
USERDATA_DIR = os.path.join(STEAM_DIR, "userdata")

# Map exe filename (lowercase) to cleanup actions.
# "files" are removed, "dirs" are removed recursively.
# Must match what iw4x.py, cod4x.py, cod4r.py, and iw3sp.py install.
OWN_CLEANUP = {
    "iw4mp.exe": {
        "files": ["iw4x.dll", "iw4x.exe", "iw4x-launcher.exe",
                  "Unlinker.exe", "steam_appid.txt", "zone-conversion.log",
                  "zonebuilder.exe"],
        "dirs":  ["iw4x-updoot", "cache"],
        "dlc_dir": "main/iw4x/x86",
        "legacy_dlc_dir": "iw4x",
        "ff_dlc_dirs": ["zone/iw4x", "zone/dlc"],
        "zone_dirs": ["zone/iw4x/x86/patch", "zone/iw4x/x86/zonebuilder",
                      "zone/patch", "zone/zonebuilder"],
    },
    # Own shortcuts point at iw4x.exe, not iw4mp.exe
    "iw4x.exe": {
        "files": ["iw4x.dll", "iw4x.exe", "iw4x-launcher.exe",
                  "Unlinker.exe", "steam_appid.txt", "zone-conversion.log",
                  "zonebuilder.exe"],
        "dirs":  ["iw4x-updoot", "cache"],
        "dlc_dir": "main/iw4x/x86",
        "legacy_dlc_dir": "iw4x",
        "ff_dlc_dirs": ["zone/iw4x", "zone/dlc"],
        "zone_dirs": ["zone/iw4x/x86/patch", "zone/iw4x/x86/zonebuilder",
                      "zone/patch", "zone/zonebuilder"],
    },
    "iw3mp.exe": {
        "files": ["cod4x_021.dll", "cod4x_loader.exe", "cod4x.exe",
                  "deckops_cod4x.json", "servercache.dat",
                  "Cod4R-DedRun.exe", "CoD4R-Launcher.exe",
                  "deckops_cod4r.json",
                  "pbgame.htm", "eula.txt"],
        # Never userraw/: the player's CoD4R identity key (cod4r_id.key) lives there
        "dirs":  [],
        # Only when deckops_cod4r.json shows DeckOps installed CoD4R here
        "cod4r_dirs": ["Mods/mp_bots"],
        "subdirs": {
            "main": ["jcod4r_00.iwd", "xcommon_glyphs.iwd",
                     "xcommon_cod4qol.iwd", "xcommon_cod4r_weapons.iwd"],
            "zone/english": ["cod4r_patchv2.ff", "cod4r_controls.ff",
                             "cod4r_ambfix.ff", "qol.ff"],
        },
        # miles32.dll is handled by restore_cod4_audio() below
        "restore_cod4_audio": True,
    },
    "iw3sp.exe": {
        "files": ["iw3sp_mod.exe", "iw3sp_mod.dll", "deckops_iw3sp.json"],
        "dirs":  ["iw3sp_mod"],
    },
    # Own shortcuts point at iw3sp_mod.exe, not iw3sp.exe
    "iw3sp_mod.exe": {
        "files": ["iw3sp_mod.exe", "iw3sp_mod.dll", "deckops_iw3sp.json"],
        "dirs":  ["iw3sp_mod"],
    },
    # Current T6SP-MOD: the shortcut targets the stock t6sp.exe and a launch option swaps in
    # T6SP-Mod.exe. Very old installs replaced t6sp.exe in place (no T6SP-Mod.exe to remove).
    "t6sp.exe": {
        "files": ["T6SP-Mod.exe", "t6sp-mod.dll", "deckops_t6sp_mod.json"],
        "dirs":  [],
    },
    # Older own shortcuts that pointed at T6SP-Mod.exe directly
    "t6sp-mod.exe": {
        "files": ["T6SP-Mod.exe", "t6sp-mod.dll", "deckops_t6sp_mod.json"],
        "dirs":  [],
    },
    "blackops3.exe": {
        "files": ["deckops_cleanops.json"],
        "dirs":  [],
        "cleanops_dll": True,
    },
    "t7x.exe": {
        "files": [],
        "dirs":  [],
        "remove_install_dir": True,   # DeckOps-T7X sibling dir — nuke entirely
    },
    # AlterWare mod client exes (Ghosts / Advanced Warfare)
    "iw6-mod.exe": {
        "files": ["iw6-mod.exe", "alterware-launcher.json", "awcache.json",
                  "deckops_alterware.json", "data/open_source_software_disclosure.txt"],
        "dirs":  ["data/dw", "data/maps", "data/scripts", "data/ui_scripts", "data/sound"],
        # Stock copies kept before AlterWare's CDN build replaced them (alterware.py)
        "restore_orig": ["iw6mp64_ship.exe"],
    },
    "iw6mp64_ship.exe": {
        "files": ["iw6-mod.exe", "alterware-launcher.json", "awcache.json",
                  "deckops_alterware.json", "data/open_source_software_disclosure.txt"],
        "dirs":  ["data/dw", "data/maps", "data/scripts", "data/ui_scripts", "data/sound"],
        "restore_orig": ["iw6mp64_ship.exe"],
    },
    "s1-mod.exe": {
        "files": ["s1-mod.exe", "alterware-launcher.json", "awcache.json",
                  "deckops_alterware.json", "data/open_source_software_disclosure.txt"],
        "dirs":  ["data/dw", "data/maps", "data/scripts", "data/ui_scripts", "data/sound"],
    },
    "s1_mp64_ship.exe": {
        "files": ["s1-mod.exe", "alterware-launcher.json", "awcache.json",
                  "deckops_alterware.json", "data/open_source_software_disclosure.txt"],
        "dirs":  ["data/dw", "data/maps", "data/scripts", "data/ui_scripts", "data/sound"],
    },
    # Own MW2/MW3 SP: shortcut keeps the stock exe; IW-Pad + AlterWare SP client (sp_mod.py)
    "iw4sp.exe": {
        "files": ["iw-pad.exe", "iw-pad.dll", "iw-pad.log",
                  "iw4x-sp.exe", "data/iw4sp.exe"],
        "dirs":  [],
    },
    "iw5sp.exe": {
        "files": ["iw-pad.exe", "iw-pad.dll", "iw-pad.log",
                  "iw5-mod.exe", "iw5mp_server.exe", "raw/scripts/sp/_cp.gsc"],
        "dirs":  [],
    },
}

# LCD own Plutonium wrapper exes - these are DeckOps-created bash scripts,
# not original game files. Safe to delete. The shortcut exe field points at
# these so we find the game folder through them during cleanup.
PLUT_WRAPPER_EXES = [
    "t4plutsp.exe", "t4plutmp.exe", "t5plutsp.exe", "t5plutmp.exe",
    "t6plutmp.exe", "t6plutzm.exe", "iw5plutmp.exe",
]
# Add wrapper exes to cleanup map - each one just removes itself
for _wrapper in PLUT_WRAPPER_EXES:
    OWN_CLEANUP[_wrapper] = {
        "files": [_wrapper],
        "dirs":  [],
    }
# Own MW3: Offline Mode's server config in admin/ (the .dsr recipes may be the user's own)
for _mw3 in ("iw5mp.exe", "iw5plutmp.exe"):
    OWN_CLEANUP.setdefault(_mw3, {"files": [], "dirs": []})["files"].append("admin/deckops_lan.cfg")

def rmtree_safe(path, label):
    """Remove a folder (or a link to one); an error is reported and the cleanup of the
    other folders goes on, instead of a traceback that ends the whole pass."""
    try:
        if os.path.islink(path):
            os.remove(path)             # rmtree refuses a link
        else:
            shutil.rmtree(path)
        print(f"    Removed {label}")
    except OSError as ex:
        print(f"    Failed to remove {label}: {ex}")

def restore_cod4_audio(install_dir):
    """Mirror of the bash restore_cod4_audio(). CoD4x keeps the stock
    mss32.dll as miles32.dll; CoD4R overwrites iw3mp.exe/mss32.dll/
    miles32.dll with no backup. Must run before the deckops_cod4*.json
    metadata is removed."""
    mss = os.path.join(install_dir, "mss32.dll")
    miles = os.path.join(install_dir, "miles32.dll")
    try:
        if os.path.exists(os.path.join(install_dir, "deckops_cod4r.json")):
            if os.path.exists(miles):
                os.remove(miles)
                print("    Removed miles32.dll (CoD4R)")
            origs = [os.path.join(install_dir, n + ".deckops_orig") for n in ("iw3mp.exe", "mss32.dll")]
            if all(os.path.exists(p) for p in origs):
                for p in origs:
                    os.replace(p, p[:-len(".deckops_orig")])
                print("    Restored the stock iw3mp.exe and mss32.dll")
            else:
                print("    WARNING: CoD4R replaced iw3mp.exe and mss32.dll without a backup.")
                print("    Restore them from your original CoD4 game files.")
        elif os.path.exists(miles):
            if os.path.exists(mss) and filecmp.cmp(mss, miles, shallow=False):
                os.remove(miles)
                print("    Removed duplicate miles32.dll")
            else:
                os.replace(miles, mss)
                print("    Restored original mss32.dll (from miles32.dll)")
        elif os.path.exists(os.path.join(install_dir, "deckops_cod4x.json")):
            print("    WARNING: no miles32.dll backup found -- mss32.dll may still be")
            print("    the CoD4x chain-loader. Restore it from your original game files.")
    except Exception as ex:
        print(f"    Failed to restore mss32.dll: {ex}")

if not os.path.isdir(USERDATA_DIR):
    print("  No userdata found, skipping.")
    exit(0)

cleaned = set()
for uid in os.listdir(USERDATA_DIR):
    if not uid.isdigit() or int(uid) < 10000:
        continue
    vdf_path = os.path.join(USERDATA_DIR, uid, "config", "shortcuts.vdf")
    if not os.path.exists(vdf_path):
        continue
    try:
        with open(vdf_path, "rb") as f:
            data = f.read()
    except Exception:
        continue

    if not deckops_vdf.readable(data):
        print(f"  uid {uid}: shortcuts.vdf is not in the expected format, skipping")
        continue

    # Pull exe paths and start dirs from shortcuts.vdf
    for _fields, _mine in deckops_vdf.entries(data):
        exe_raw = _fields.get("exe", "")
        exe_path = exe_raw.strip('"')
        exe_name = os.path.basename(exe_path).lower()

        cleanup = OWN_CLEANUP.get(exe_name)
        if not cleanup:
            continue

        install_dir = os.path.dirname(exe_path)
        # Keyed per exe: own MW2 SP and IW4x share one folder but clean different files.
        if not install_dir or (install_dir, exe_name) in cleaned:
            continue
        if not os.path.isdir(install_dir):
            continue
        # Only clean a folder DeckOps installed into: its shortcut is DeckOps' (tag or
        # path), or an installer left its deckops_*.json marker here. Someone else's
        # IW4x, CoD4x, d3d11.dll or t7x beside a shortcut of their own is not ours.
        if not (_mine or deckops_vdf.has_sentinel(install_dir)):
            print(f"  Kept {install_dir} (not set up by DeckOps)")
            continue
        cleaned.add((install_dir, exe_name))

        print(f"  Cleaning {install_dir}...")

        # T7X uses a DeckOps-managed sibling dir — remove the entire directory.
        # Safety: only nuke if the directory is actually named DeckOps-T7X.
        # A stale shortcut from a pre-sibling install may still point at the
        # stock BO3 folder — we must never rmtree that.
        if cleanup.get("remove_install_dir"):
            if os.path.basename(install_dir) == "DeckOps-T7X":
                try:
                    shutil.rmtree(install_dir)
                    print(f"    Removed entire {os.path.basename(install_dir)}/ directory")
                except Exception as ex:
                    print(f"    Failed to remove {os.path.basename(install_dir)}/: {ex}")
            else:
                # Stale shortcut pointing at stock game dir — only remove
                # DeckOps-owned files, never the whole directory.
                for fname in ("t7x.exe", "deckops_t7x.json"):
                    fpath = os.path.join(install_dir, fname)
                    if os.path.exists(fpath):
                        try:
                            os.remove(fpath)
                            print(f"    Removed legacy {fname}")
                        except Exception as ex:
                            print(f"    Failed to remove {fname}: {ex}")
                t7x_data = os.path.join(install_dir, "t7x")
                if os.path.isdir(t7x_data):
                    try:
                        shutil.rmtree(t7x_data)
                        print("    Removed legacy t7x/ directory")
                    except Exception as ex:
                        print(f"    Failed to remove t7x/: {ex}")
            continue

        # Before the files loop below deletes the metadata it is read from
        had_cod4r = os.path.exists(os.path.join(install_dir, "deckops_cod4r.json"))

        if cleanup.get("restore_cod4_audio"):
            restore_cod4_audio(install_dir)

        for fname in cleanup.get("restore_orig", []):
            fpath = os.path.join(install_dir, fname)
            if os.path.exists(fpath + ".deckops_orig"):
                try:
                    os.replace(fpath + ".deckops_orig", fpath)
                    print(f"    Restored stock {fname}")
                except Exception as ex:
                    print(f"    Failed to restore {fname}: {ex}")

        if cleanup.get("cleanops_dll"):
            dll = os.path.join(install_dir, "d3d11.dll")
            marker = os.path.join(install_dir, "deckops_cleanops.json")
            try:
                with open(marker, encoding="utf-8") as f:
                    expected = json.load(f).get("d3d11_sha256")
                with open(dll, "rb") as f:
                    actual = hashlib.sha256(f.read()).hexdigest()
                if isinstance(expected, str) and expected.lower() == actual:
                    os.remove(dll)
                    print("    Removed owned d3d11.dll")
                else:
                    print("    Kept unverified d3d11.dll")
            except (OSError, ValueError, TypeError):
                print("    Kept unverified d3d11.dll")

        for fname in cleanup["files"]:
            fpath = os.path.join(install_dir, fname)
            if os.path.exists(fpath):
                try:
                    os.remove(fpath)
                    print(f"    Removed {fname}")
                except Exception as ex:
                    print(f"    Failed to remove {fname}: {ex}")

        for dname in cleanup["dirs"] + (cleanup.get("cod4r_dirs", []) if had_cod4r else []):
            dpath = os.path.join(install_dir, dname)
            if os.path.isdir(dpath):
                try:
                    shutil.rmtree(dpath)
                    print(f"    Removed {dname}/")
                except Exception as ex:
                    print(f"    Failed to remove {dname}/: {ex}")

        # DLC directories: ask before removing .iwd and .ff files
        # Check both new (main/iw4x/x86) and legacy (iw4x) paths
        dlc_dirs = []
        for key in ("dlc_dir", "legacy_dlc_dir"):
            dn = cleanup.get(key)
            if dn:
                dp = os.path.join(install_dir, dn)
                if os.path.isdir(dp):
                    dlc_dirs.append((dn, dp))

        remove_dlc = False
        has_iwds = any(
            any(f.endswith(".iwd") for f in os.listdir(dp))
            for _, dp in dlc_dirs
        ) if dlc_dirs else False

        if has_iwds:
            # From the terminal: this script reaches python3 as a heredoc, so
            # stdin is already used up and input() always read "no"
            try:
                with open("/dev/tty", "r+") as tty:
                    tty.write("    Remove free MW2 DLC maps (~3 GB)? [y/N] ")
                    tty.flush()
                    ans = tty.readline().strip()
            except OSError:
                ans = ""
            remove_dlc = ans.lower().startswith("y")
            # Tells the final summary not to claim the DLC maps were removed
            flag = os.environ.get("DECKOPS_DLC_KEPT_FLAG")
            if flag and not remove_dlc:
                try:
                    open(flag, "w").close()
                except OSError:
                    pass
        elif dlc_dirs:
            remove_dlc = True

        for dn, dp in dlc_dirs:
            if remove_dlc:
                rmtree_safe(dp, f"{dn}/")
            else:
                try:
                    for entry in os.listdir(dp):
                        p = os.path.join(dp, entry)
                        if os.path.isdir(p) and not os.path.islink(p):
                            shutil.rmtree(p)
                        elif not entry.endswith(".iwd"):
                            os.remove(p)
                    print(f"    Removed {dn}/ client files (kept DLC maps)")
                except OSError as ex:
                    print(f"    Failed to clean {dn}/: {ex}")

        # DLC .ff directories (zone/iw4x/ and legacy zone/dlc/)
        if remove_dlc:
            for ff_dir in cleanup.get("ff_dlc_dirs", []):
                ff_path = os.path.join(install_dir, ff_dir)
                if os.path.isdir(ff_path):
                    rmtree_safe(ff_path, f"{ff_dir}/")

        # Zone directories (patch, zonebuilder — new + legacy paths)
        for zd in cleanup.get("zone_dirs", []):
            zd_path = os.path.join(install_dir, zd)
            if os.path.isdir(zd_path):
                rmtree_safe(zd_path, f"{zd}/")

        # Remove files in subdirectories (e.g. main/*.iwd, zone/english/*.ff)
        for subdir, fnames in cleanup.get("subdirs", {}).items():
            for fname in fnames:
                fpath = os.path.join(install_dir, subdir, fname)
                if os.path.exists(fpath):
                    try:
                        os.remove(fpath)
                        print(f"    Removed {subdir}/{fname}")
                    except Exception as ex:
                        print(f"    Failed to remove {subdir}/{fname}: {ex}")

        # Also remove plutonium metadata if present
        plut_meta = os.path.join(install_dir, "deckops_plutonium.json")
        if os.path.exists(plut_meta):
            try:
                os.remove(plut_meta)
                print("    Removed deckops_plutonium.json")
            except Exception:
                pass

if not cleaned:
    print("  No non-Steam game folders found to clean.")
PYEOF
echo ""
[ ! -f "$DECKOPS_PY_HELPERS/iw4x_dlc_kept" ] || IW4X_DLC_KEPT=1

HAS_VDF_LEDGER=""
# vdf_edits.json.applied: a run that got past the ledger pass and stopped later.
# That install still had a ledger, so a re-run must not fall back to the
# heuristic sweeps either.
if [ -f "$HOME/.config/$XDG_ID/vdf_edits.json" ] || [ -f "$HOME/.config/$XDG_ID/vdf_edits.json.applied" ]; then
    HAS_VDF_LEDGER=1
fi
export HAS_VDF_LEDGER
info "Removing DeckOps VDF edits using edit ledger (if available)..."

# The VDF edit ledger records every edit DeckOps made to localconfig.vdf and
# config.vdf at install time. If present, we use it for precise removal
# instead of regex-sweeping. The legacy regex blocks below still run as
# fallback for installs that predate the ledger.
python3 - << 'PYEOF'
import os, re, json, shutil

LEDGER_PATH = os.path.expanduser("~/.config/deckops-nightly/vdf_edits.json")
# Never consume the sibling branch's ledger: an incomplete installation still
# owns its own Steam edits, and a missing directory proves nothing about them.
steam_dir   = os.environ.get("DECKOPS_STEAM_ROOT") or os.path.expanduser("~/.local/share/Steam")
userdata    = os.path.join(steam_dir, "userdata")

if not os.path.exists(LEDGER_PATH):
    print("  No VDF edit ledger found — falling back to legacy cleanup.")
    exit(0)

try:
    with open(LEDGER_PATH, "r", encoding="utf-8") as f:
        ledger = json.load(f)
except (json.JSONDecodeError, OSError) as ex:
    raise ValueError(f"Ledger read failed ({ex}); install kept for retry") from ex

def validate_vdf(data):
    """Check brace balance using a quote-aware parser."""
    # Inside quotes a backslash escapes the next character, so a value ending in an
    # escaped backslash ("C:\\") closes at its last quote; "quote not preceded by a
    # backslash" read that quote as escaped and failed every valid file after it.
    depth = 0; in_quote = False; i = 0
    while i < len(data):
        c = data[i]
        if in_quote:
            if c == '\\':
                i += 2
                continue
            if c == '"': in_quote = False
        elif c == '"':
            in_quote = True
        elif c == '{': depth += 1
        elif c == '}':
            depth -= 1
            if depth < 0: return False
        i += 1
    return depth == 0

def find_block_end(text, start):
    depth = 0; i = start; in_quote = False
    while i < len(text):
        c = text[i]
        if in_quote:
            if c == '\\':
                i += 2
                continue
            if c == '"': in_quote = False
        elif c == '"':
            in_quote = True
        elif c == '{': depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0: return i
        i += 1
    return -1

# Structural VDF reading, same as wrapper.py (_vdf_children / _app_block /
# _flat_values / _set_flat_value). The first "<appid>" { anywhere in the
# file can be a same-named block in another section, and Steam often writes
# LaunchOptions after the "cloud" { } sub-block, which the old flat-section
# regex never saw -- the prelaunch.sh option then outlived the uninstall.
def vdf_skip_ws(text, i, end):
    while i < end:
        if text[i].isspace():
            i += 1
        elif text.startswith("//", i):
            nl = text.find("\n", i, end)
            i = end if nl == -1 else nl + 1
        else:
            break
    return i

def vdf_quoted_end(text, i, end):
    i += 1
    while i < end:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            return i + 1
        i += 1
    raise ValueError("unterminated string in VDF")

def vdf_brace_end(text, i, end):
    depth = 0
    while i < end:
        c = text[i]
        if c == '"':
            i = vdf_quoted_end(text, i, end)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError("unbalanced braces in VDF")

def vdf_children(text, start, end):
    i = start
    while True:
        i = vdf_skip_ws(text, i, end)
        if i >= end:
            return
        if text[i] != '"':
            raise ValueError(f"unexpected {text[i]!r} in VDF at offset {i}")
        k_end = vdf_quoted_end(text, i, end)
        key = text[i + 1:k_end - 1]
        j = vdf_skip_ws(text, k_end, end)
        if j < end and text[j] == "{":
            close = vdf_brace_end(text, j, end)
            yield key, i, j, close, True
            i = close + 1
        elif j < end and text[j] == '"':
            v_end = vdf_quoted_end(text, j, end)
            yield key, i, j + 1, v_end - 1, False
            i = v_end
        else:
            raise ValueError(f"VDF key {key!r} has no value")

STEAM_APPS_PATH = ("UserLocalConfigStore", "Software", "Valve", "Steam", "apps")

def app_block(text, appid):
    """(open, close) of "<appid>" { under .../Steam/apps, or None. Raises
    ValueError if the file doesn't parse."""
    block = (-1, len(text))
    for key in STEAM_APPS_PATH + (str(appid),):
        open_, close = block
        block = next(((vs, ve) for k, _, vs, ve, is_block
                      in vdf_children(text, open_ + 1, close)
                      if is_block and k.lower() == key.lower()), None)
        if not block:
            return None
    return block

def flat_values(text, block, key):
    """[(key_start, value_start, value_end)] for every direct "key" "value"
    child of block, before or after its sub-blocks (never inside them)."""
    open_, close = block
    return [(ks, vs, ve) for k, ks, vs, ve, is_block
            in vdf_children(text, open_ + 1, close)
            if not is_block and k.lower() == key.lower()]

def set_flat_value(text, found, value):
    """Set the first of found to value and remove the duplicates."""
    for ks, vs, ve in reversed(found[1:]):
        line_start = text.rfind("\n", 0, ks) + 1
        line_end = text.find("\n", ve)
        line_end = len(text) if line_end == -1 else line_end
        if not text[line_start:ks].strip() and not text[ve + 1:line_end].strip():
            text = text[:line_start] + text[line_end + 1:]
        else:
            text = text[:ks] + text[ve + 1:]
    _, vs, ve = found[0]
    return text[:vs] + value + text[ve:]

# Only DeckOps' own part of a LaunchOptions value is removed. set_launch_options
# adds DeckOps' option after whatever was there, and the user can add more
# later; the whole value used to be emptied, taking -dx11, PROTON_* etc. with
# it. Values are as stored in localconfig.vdf (quotes escaped as \").
_BQ = r'\\"'
_QS = _BQ + r'[^"]*' + _BQ
_PREFIX = (r'(?:DECKOPS_MENU=' + _QS + r'|DECKOPS_MENU_ARGS=' + _QS +
           r'|bash ' + _BQ + r'[^"]*/prelaunch\.sh' + _BQ + r' \S+)\s+')
_TAIL = (r"bash -c 'exec " + _BQ + r'\$\{@/[^}]*\}' + _BQ + r"[^']*' -- %command%"
         r'|WINEDLLOVERRIDES=' + _BQ + r'd3d11=n,b' + _BQ + r' %command%'
         r'|' + _QS + r' ' + _BQ + r'[^"]*/cache_cleanup\.py' + _BQ + r' \S+ steam %command%')
# prelaunch / menu prefixes + exe swap / CleanOps / LCD cache_cleanup,
# or the prefixes in front of a bare %command% (IW4x, Plutonium menu)
DECKOPS_OPTION_RE = re.compile(r'\s*(?:(?:' + _PREFIX + r')*(?:' + _TAIL + r')|(?:' + _PREFIX + r')+%command%)')
# Whole values older DeckOps versions wrote
OLD_DECKOPS_VALUES = {
    "%command%", "PROTON_USE_NTSYNC=1 %command%",
    "PROTON_NO_FSYNC=1 PROTON_NO_ESYNC=1 %command%",
    "%command% -multiplayer", "%command% -singleplayer",
    "iw4x.exe %command%", "iw3sp_mod.exe %command%",
}
# Older DeckOps text that can't be split from the rest (LCD flatpak/Heroic
# launch with #%command%, plutonium:// URLs, exe swaps): the value is then
# cleared as a whole, as before, so the game can't keep a dead command.
DECKOPS_LEFTOVER_RE = re.compile(
    r'prelaunch\.sh|cache_cleanup|deckops|heroicgameslauncher|plutonium://'
    r'|iw3sp_mod\.exe|iw4x\.exe|iw4x-launcher\.exe|iw-pad\.exe|iw6-mod\.exe|s1-mod\.exe'
    r'|t6sp-mod\.exe|d3d11=n,b', re.IGNORECASE)

def strip_deckops_options(value, recorded=""):
    """value without DeckOps' launch option text; "" if nothing else is left."""
    if recorded and recorded in value:
        value = value.replace(recorded, " ")
    value = DECKOPS_OPTION_RE.sub("", value).strip()
    if value in OLD_DECKOPS_VALUES or DECKOPS_LEFTOVER_RE.search(value):
        return ""
    return value

def cleaned_launch_options(values, recorded=""):
    """One value for all LaunchOptions keys found (duplicates are merged)."""
    parts = [strip_deckops_options(v, recorded) for v in values]
    return " ".join(dict.fromkeys(p for p in parts if p))

# ── localconfig.vdf edits ────────────────────────────────────────────────
lc_edits = ledger.get("localconfig", {})
for uid, apps in lc_edits.items():
    vdf_path = os.path.join(userdata, uid, "config", "localconfig.vdf")
    if not os.path.exists(vdf_path):
        continue

    # surrogateescape both ways (as wrapper.py does): bytes that are not UTF-8
    # (a persona or game name) come back unchanged instead of turning into U+FFFD
    with open(vdf_path, "r", encoding="utf-8", errors="surrogateescape") as f:
        content = f.read()

    modified = False
    for appid, keys in apps.items():
        for key_name, recorded_value in keys.items():
            if key_name == "DefaultLaunchOption":
                # Remove the appid entry from the Deck configurator apps block
                interstitial_pattern = re.compile(
                    r'"Deck_ConfiguratorInterstitialApps_AppLauncherInteractionIssues"'
                    r'\s*"[^"]*"\s*"apps"\s*\{',
                    re.IGNORECASE
                )
                m = interstitial_pattern.search(content)
                if not m:
                    continue
                apps_open  = m.end() - 1
                apps_close = find_block_end(content, apps_open)
                if apps_close == -1:
                    raise ValueError(f"uid {uid}: malformed Deck configurator apps block")
                apps_block = content[apps_open + 1:apps_close]
                appid_pat = re.compile(r'"' + re.escape(appid) + r'"\s*\{', re.IGNORECASE)
                am = appid_pat.search(apps_block)
                if not am:
                    continue
                entry_open  = am.start()
                entry_close = find_block_end(apps_block, am.end() - 1)
                if entry_close == -1:
                    raise ValueError(f"uid {uid}: malformed Deck configurator app {appid}")
                entry = apps_block[entry_open:entry_close + 1]
                try:
                    expected = json.loads(recorded_value)
                    current = re.search(r'"DefaultLaunchOption"\s*\{\s*"([^"]+)"\s*"([^"]+)"\s*\}', entry)
                    matches = (current and current.group(1) == expected["hash_key"]
                               and current.group(2) == str(expected["index"]))
                except (ValueError, TypeError, KeyError):
                    matches = False
                if not matches:
                    print(f"  uid {uid}: [ledger] kept changed DefaultLaunchOption for appid {appid}")
                    continue
                apps_block = apps_block[:entry_open] + apps_block[entry_close + 1:]
                content = content[:apps_open + 1] + apps_block + content[apps_close:]
                modified = True
                print(f"  uid {uid}: [ledger] removed DefaultLaunchOption for appid {appid}")

            elif key_name in ("LaunchOptions", "UseSteamControllerConfig"):
                # The app's own key under .../Steam/apps/<appid>, wherever it
                # sits among the app's keys; never inside sub-blocks (cloud)
                try:
                    block = app_block(content, appid)
                    found = flat_values(content, block, key_name) if block else []
                except ValueError as ex:
                    raise ValueError(f"uid {uid}: cannot parse localconfig.vdf for appid {appid}") from ex
                if not found:
                    continue
                # Duplicates left by older DeckOps versions all count
                values = [content[vs:ve] for _, vs, ve in found]

                if key_name == "LaunchOptions":
                    # Remove DeckOps' part only; the user's own options stay
                    new_value = cleaned_launch_options(values, recorded_value)
                    if len(values) == 1 and new_value == values[0]:
                        continue
                    content = set_flat_value(content, found, new_value)
                    modified = True
                    if new_value:
                        print(f"  uid {uid}: [ledger] removed DeckOps launch options for appid {appid}, "
                              f"kept yours: {new_value}")
                    else:
                        print(f"  uid {uid}: [ledger] cleared LaunchOptions for appid {appid}")
                    continue

                # Undo only the value DeckOps actually wrote. A user may have
                # changed this since setup; never erase their controller choice.
                if any(v != str(recorded_value) for v in values):
                    print(f"  uid {uid}: [ledger] kept changed {key_name} for appid {appid}")
                    continue
                content = set_flat_value(content, found, "")
                modified = True
                print(f"  uid {uid}: [ledger] cleared {key_name} for appid {appid}")

    if modified:
        if not validate_vdf(content):
            raise ValueError(f"uid {uid}: invalid localconfig.vdf after cleanup")
        bak = vdf_path + ".deckops_uninstall.bak"
        if not os.path.exists(bak):
            try:
                shutil.copy2(vdf_path, bak)
            except Exception:
                pass
        import deckops_vdf
        deckops_vdf.write_file(vdf_path, content.encode("utf-8", "surrogateescape"))
        # Check the file as it is on disk, not the string that was just validated
        with open(vdf_path, encoding="utf-8", errors="surrogateescape") as f:
            on_disk = f.read()
        if not validate_vdf(on_disk):
            print(f"  uid {uid}: [ledger] VDF validation FAILED — restoring backup")
            if os.path.exists(bak):
                try:
                    shutil.copy2(bak, vdf_path)
                except Exception:
                    print(f"  uid {uid}: backup restore also failed")

# ── config.vdf CompatToolMapping edits ────────────────────────────────────
cv_edits = ledger.get("config_vdf", {})
compat_edits = cv_edits.get("CompatToolMapping", {})
if compat_edits:
    config_vdf = os.path.join(steam_dir, "config", "config.vdf")
    if os.path.exists(config_vdf):
        with open(config_vdf, "r", encoding="utf-8", errors="surrogateescape") as f:
            data = f.read()
        cv_modified = False
        for appid, recorded_version in compat_edits.items():
            pattern = rf'\t+"{re.escape(appid)}"\s*\{{[^{{}}]*\}}\n?'
            def undo_compat(match):
                current = re.search(r'"name"\s*"([^"]*)"', match.group(0), re.IGNORECASE)
                if not current or current.group(1) != recorded_version:
                    print(f"  [ledger] kept changed CompatToolMapping for appid {appid}")
                    return match.group(0)
                print(f"  [ledger] removed CompatToolMapping for appid {appid}")
                return ""
            new_data = re.sub(pattern, undo_compat, data)
            cv_modified |= new_data != data
            data = new_data
        if cv_modified:
            if not validate_vdf(data):
                raise ValueError("config.vdf invalid after compat cleanup")
            # Keep the first copy: overwriting it each run leaves a backup that already
            # holds our edits, just when someone would reach for it.
            bak = config_vdf + ".deckops_uninstall.bak"
            if not os.path.exists(bak):
                try:
                    shutil.copy2(config_vdf, bak)
                except Exception:
                    pass
            import deckops_vdf
            deckops_vdf.write_file(config_vdf, data.encode("utf-8", "surrogateescape"))

# ── configset VDF edits ───────────────────────────────────────────────────
cs_edits = ledger.get("configsets", {})
for cs_filename, keys in cs_edits.items():
    # Search across all UIDs for this configset file
    if not os.path.isdir(userdata):
        break
    for uid in os.listdir(userdata):
        if not uid.isdigit() or int(uid) < 10000:
            continue
        steam_cfg_root = os.path.join(
            steam_dir, "steamapps", "common",
            "Steam Controller Configs", uid, "config"
        )
        cs_path = os.path.join(steam_cfg_root, cs_filename)
        if not os.path.exists(cs_path):
            continue
        with open(cs_path, "r", encoding="utf-8", errors="surrogateescape") as f:
            cs_content = f.read()
        cs_modified = False
        for key, recorded_template in keys.items():
            pattern = rf'\t+"{re.escape(key)}"\s*\{{[^{{}}]*\}}\n?'
            def undo_configset(match):
                current = re.search(r'"template"\s*"([^"]*)"', match.group(0), re.IGNORECASE)
                if not current or current.group(1) != recorded_template:
                    print(f"  uid {uid}: [ledger] kept changed {key} in {cs_filename}")
                    return match.group(0)
                print(f"  uid {uid}: [ledger] removed {key} from {cs_filename}")
                return ""
            new_content = re.sub(pattern, undo_configset, cs_content)
            cs_modified |= new_content != cs_content
            cs_content = new_content
        if cs_modified:
            if not validate_vdf(cs_content):
                raise ValueError(f"invalid configset after cleanup: {cs_path}")
            import deckops_vdf
            deckops_vdf.write_file(cs_path, cs_content.encode("utf-8", "surrogateescape"))

# Set the ledger aside (the config dir holding it is removed at the very end).
# Its presence tells a re-run after a later failure that this install had a
# ledger, so the heuristic launch option sweep stays off.
try:
    os.replace(LEDGER_PATH, LEDGER_PATH + ".applied")
    print("  Ledger file applied.")
except Exception:
    pass

print("  Ledger-based VDF cleanup complete.")
PYEOF
[ $? -eq 0 ] || { warn "Steam ledger cleanup failed; install kept for retry."; exit 1; }

echo ""

info "Removing DeckOps Deck configurator launch defaults from localconfig.vdf..."

# Mirrors: wrapper.py set_default_launch_option()
python3 - << 'PYEOF'
import os, re, shutil

# Appids whose DefaultLaunchOption DeckOps writes via set_default_launch_option.
# These live in the Deck_ConfiguratorInterstitialApps "apps" block, not the
# standard LaunchOptions flat key, so they need separate removal.
# See: wrapper.py set_default_launch_option() for the write side.
# Without the ledger there is no reliable proof this is still DeckOps' choice.
# The ledger pass above handles verified entries; leave legacy choices alone.
DECK_APPIDS = set()

steam_dir = os.environ.get("DECKOPS_STEAM_ROOT") or os.path.expanduser("~/.local/share/Steam")
userdata  = os.path.join(steam_dir, "userdata")

if not os.path.isdir(userdata):
    print("  No Steam userdata found — skipping.")
    exit(0)

def find_block_end(text, start):
    depth = 0; i = start; in_quote = False
    while i < len(text):
        c = text[i]
        if in_quote:
            if c == '\\':
                i += 2
                continue
            if c == '"': in_quote = False
        elif c == '"':
            in_quote = True
        elif c == '{': depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0: return i
        i += 1
    return -1

def validate_vdf(data):
    """Check brace balance using the same quote-aware parser."""
    # Inside quotes a backslash escapes the next character, so a value ending in an
    # escaped backslash ("C:\\") closes at its last quote; "quote not preceded by a
    # backslash" read that quote as escaped and failed every valid file after it.
    depth = 0; in_quote = False; i = 0
    while i < len(data):
        c = data[i]
        if in_quote:
            if c == '\\':
                i += 2
                continue
            if c == '"': in_quote = False
        elif c == '"':
            in_quote = True
        elif c == '{': depth += 1
        elif c == '}':
            depth -= 1
            if depth < 0: return False
        i += 1
    return depth == 0

for uid in os.listdir(userdata):
    if not uid.isdigit() or int(uid) < 10000:
        continue
    vdf_path = os.path.join(userdata, uid, "config", "localconfig.vdf")
    if not os.path.exists(vdf_path):
        continue

    # surrogateescape both ways (as wrapper.py does): bytes that are not UTF-8
    # (a persona or game name) come back unchanged instead of turning into U+FFFD
    with open(vdf_path, "r", encoding="utf-8", errors="surrogateescape") as f:
        content = f.read()

    # Find the Deck configurator apps block
    interstitial_pattern = re.compile(
        r'"Deck_ConfiguratorInterstitialApps_AppLauncherInteractionIssues"'
        r'\s*"[^"]*"\s*"apps"\s*\{',
        re.IGNORECASE
    )
    m = interstitial_pattern.search(content)
    if not m:
        print(f"  uid {uid}: no Deck configurator block found — skipping")
        continue

    apps_open  = m.end() - 1
    apps_close = find_block_end(content, apps_open)
    if apps_close == -1:
        raise ValueError(f"uid {uid}: malformed Deck configurator apps block")

    apps_block = content[apps_open + 1:apps_close]
    modified   = False

    # The ledger compares the current value to what DeckOps wrote. Do not let
    # this legacy fallback subsequently erase a changed value.
    for appid in (() if os.environ.get("HAS_VDF_LEDGER") else DECK_APPIDS):
        appid_pat = re.compile(r'"' + re.escape(appid) + r'"\s*\{', re.IGNORECASE)
        am = appid_pat.search(apps_block)
        if not am:
            continue
        entry_open  = am.start()
        entry_close = find_block_end(apps_block, am.end() - 1)
        if entry_close == -1:
            raise ValueError(f"uid {uid}: malformed Deck configurator app {appid}")
        apps_block = apps_block[:entry_open] + apps_block[entry_close + 1:]
        modified = True
        print(f"  uid {uid}: removed DefaultLaunchOption for appid {appid}")

    if modified:
        new_content = content[:apps_open + 1] + apps_block + content[apps_close:]
        if not validate_vdf(new_content):
            raise ValueError(f"uid {uid}: invalid localconfig.vdf after default cleanup")

        # Backup before writing
        bak = vdf_path + ".deckops_uninstall.bak"
        if not os.path.exists(bak):
            try:
                shutil.copy2(vdf_path, bak)
            except Exception:
                pass

        import deckops_vdf
        deckops_vdf.write_file(vdf_path, new_content.encode("utf-8", "surrogateescape"))

        # Validate the file as written -- if corrupt, restore backup and leave edits in place
        with open(vdf_path, encoding="utf-8", errors="surrogateescape") as f:
            on_disk = f.read()
        if not validate_vdf(on_disk):
            print(f"  uid {uid}: VDF validation FAILED — restoring backup")
            if os.path.exists(bak):
                try:
                    shutil.copy2(bak, vdf_path)
                except Exception:
                    print(f"  uid {uid}: backup restore also failed")
    else:
        print(f"  uid {uid}: no DeckOps configurator defaults found")
PYEOF
[ $? -eq 0 ] || { warn "Steam launch defaults cleanup failed; install kept for retry."; exit 1; }

echo ""

info "Clearing DeckOps launch options from localconfig.vdf..."

# Mirrors: wrapper.py clear_launch_options()
# Removes DeckOps' launch options for ALL managed Steam appids so no stale
# launch commands survive uninstall: prelaunch.sh, AlterWare / IW-Pad /
# IW3SP bash substitutions, CleanOps DLL override, LCD Plutonium Heroic
# launch and older DeckOps forms. Options the user added are kept.
python3 - << 'PYEOF'
import os, re, shutil

MANAGED_STEAM_APPIDS = [
    "7940", "10090", "10180", "10190", "42680", "42690", "42750",
    "42700", "42710", "202970", "202990", "212910", "311210",
    "209160", "209170", "209650", "209660",
]

steam_dir = os.environ.get("DECKOPS_STEAM_ROOT") or os.path.expanduser("~/.local/share/Steam")
userdata  = os.path.join(steam_dir, "userdata")

# With a ledger, the ledger pass above already removed exactly what DeckOps
# wrote. This sweep only guesses (any d3d11=n,b or %command% looks like
# DeckOps'), so it would also clear options the player set, such as a
# ReShade WINEDLLOVERRIDES="d3d11=n,b" %command% for Black Ops III.
if os.environ.get("HAS_VDF_LEDGER"):
    print("  Edit ledger used -- launch options the player set are kept.")
    exit(0)

if not os.path.isdir(userdata):
    print("  No Steam userdata found — skipping.")
    exit(0)

def validate_vdf(data):
    """Check brace balance using a quote-aware parser."""
    # Inside quotes a backslash escapes the next character, so a value ending in an
    # escaped backslash ("C:\\") closes at its last quote; "quote not preceded by a
    # backslash" read that quote as escaped and failed every valid file after it.
    depth = 0; in_quote = False; i = 0
    while i < len(data):
        c = data[i]
        if in_quote:
            if c == '\\':
                i += 2
                continue
            if c == '"': in_quote = False
        elif c == '"':
            in_quote = True
        elif c == '{': depth += 1
        elif c == '}':
            depth -= 1
            if depth < 0: return False
        i += 1
    return depth == 0

# Structural VDF reading, same as the ledger pass above and wrapper.py:
# the app block under .../Steam/apps only, and LaunchOptions before or
# after its sub-blocks (Steam often writes it after "cloud" { }).
def vdf_skip_ws(text, i, end):
    while i < end:
        if text[i].isspace():
            i += 1
        elif text.startswith("//", i):
            nl = text.find("\n", i, end)
            i = end if nl == -1 else nl + 1
        else:
            break
    return i

def vdf_quoted_end(text, i, end):
    i += 1
    while i < end:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            return i + 1
        i += 1
    raise ValueError("unterminated string in VDF")

def vdf_brace_end(text, i, end):
    depth = 0
    while i < end:
        c = text[i]
        if c == '"':
            i = vdf_quoted_end(text, i, end)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError("unbalanced braces in VDF")

def vdf_children(text, start, end):
    i = start
    while True:
        i = vdf_skip_ws(text, i, end)
        if i >= end:
            return
        if text[i] != '"':
            raise ValueError(f"unexpected {text[i]!r} in VDF at offset {i}")
        k_end = vdf_quoted_end(text, i, end)
        key = text[i + 1:k_end - 1]
        j = vdf_skip_ws(text, k_end, end)
        if j < end and text[j] == "{":
            close = vdf_brace_end(text, j, end)
            yield key, i, j, close, True
            i = close + 1
        elif j < end and text[j] == '"':
            v_end = vdf_quoted_end(text, j, end)
            yield key, i, j + 1, v_end - 1, False
            i = v_end
        else:
            raise ValueError(f"VDF key {key!r} has no value")

STEAM_APPS_PATH = ("UserLocalConfigStore", "Software", "Valve", "Steam", "apps")

def app_block(text, appid):
    block = (-1, len(text))
    for key in STEAM_APPS_PATH + (str(appid),):
        open_, close = block
        block = next(((vs, ve) for k, _, vs, ve, is_block
                      in vdf_children(text, open_ + 1, close)
                      if is_block and k.lower() == key.lower()), None)
        if not block:
            return None
    return block

def flat_values(text, block, key):
    open_, close = block
    return [(ks, vs, ve) for k, ks, vs, ve, is_block
            in vdf_children(text, open_ + 1, close)
            if not is_block and k.lower() == key.lower()]

def set_flat_value(text, found, value):
    for ks, vs, ve in reversed(found[1:]):
        line_start = text.rfind("\n", 0, ks) + 1
        line_end = text.find("\n", ve)
        line_end = len(text) if line_end == -1 else line_end
        if not text[line_start:ks].strip() and not text[ve + 1:line_end].strip():
            text = text[:line_start] + text[line_end + 1:]
        else:
            text = text[:ks] + text[ve + 1:]
    _, vs, ve = found[0]
    return text[:vs] + value + text[ve:]

# Same DeckOps launch option matching as the ledger pass above: only
# DeckOps' part is removed, the user's own options stay.
_BQ = r'\\"'
_QS = _BQ + r'[^"]*' + _BQ
_PREFIX = (r'(?:DECKOPS_MENU=' + _QS + r'|DECKOPS_MENU_ARGS=' + _QS +
           r'|bash ' + _BQ + r'[^"]*/prelaunch\.sh' + _BQ + r' \S+)\s+')
_TAIL = (r"bash -c 'exec " + _BQ + r'\$\{@/[^}]*\}' + _BQ + r"[^']*' -- %command%"
         r'|WINEDLLOVERRIDES=' + _BQ + r'd3d11=n,b' + _BQ + r' %command%'
         r'|' + _QS + r' ' + _BQ + r'[^"]*/cache_cleanup\.py' + _BQ + r' \S+ steam %command%')
DECKOPS_OPTION_RE = re.compile(r'\s*(?:(?:' + _PREFIX + r')*(?:' + _TAIL + r')|(?:' + _PREFIX + r')+%command%)')
OLD_DECKOPS_VALUES = {
    "%command%", "PROTON_USE_NTSYNC=1 %command%",
    "PROTON_NO_FSYNC=1 PROTON_NO_ESYNC=1 %command%",
    "%command% -multiplayer", "%command% -singleplayer",
    "iw4x.exe %command%", "iw3sp_mod.exe %command%",
}
DECKOPS_LEFTOVER_RE = re.compile(
    r'prelaunch\.sh|cache_cleanup|deckops|heroicgameslauncher|plutonium://'
    r'|iw3sp_mod\.exe|iw4x\.exe|iw4x-launcher\.exe|iw-pad\.exe|iw6-mod\.exe|s1-mod\.exe'
    r'|t6sp-mod\.exe|d3d11=n,b', re.IGNORECASE)

def strip_deckops_options(value):
    value = DECKOPS_OPTION_RE.sub("", value).strip()
    if value in OLD_DECKOPS_VALUES or DECKOPS_LEFTOVER_RE.search(value):
        return ""
    return value

def cleaned_launch_options(values):
    parts = [strip_deckops_options(v) for v in values]
    return " ".join(dict.fromkeys(p for p in parts if p))

cleared = 0
for uid in os.listdir(userdata):
    if not uid.isdigit() or int(uid) < 10000:
        continue
    vdf_path = os.path.join(userdata, uid, "config", "localconfig.vdf")
    if not os.path.exists(vdf_path):
        continue

    # surrogateescape both ways (as wrapper.py does): bytes that are not UTF-8
    # (a persona or game name) come back unchanged instead of turning into U+FFFD
    with open(vdf_path, "r", encoding="utf-8", errors="surrogateescape") as f:
        content = f.read()

    modified = False
    for appid in MANAGED_STEAM_APPIDS:
        # Only the app's own LaunchOptions (any position), never sub-blocks
        try:
            block = app_block(content, appid)
            found = flat_values(content, block, "LaunchOptions") if block else []
        except ValueError as ex:
            raise ValueError(f"uid {uid}: cannot parse localconfig.vdf for appid {appid}") from ex
        if not any(content[vs:ve].strip() for _, vs, ve in found):
            continue

        # Remove DeckOps' part only (duplicates merged into one key); a value
        # with nothing of DeckOps in it is the user's and stays as it is
        values = [content[vs:ve] for _, vs, ve in found]
        new_value = cleaned_launch_options(values)
        if len(values) == 1 and new_value == values[0]:
            continue
        content = set_flat_value(content, found, new_value)
        modified = True
        cleared += 1
        if new_value:
            print(f"  uid {uid}: removed DeckOps launch options for appid {appid}, kept yours: {new_value}")
        else:
            print(f"  uid {uid}: cleared LaunchOptions for appid {appid}")

    if modified:
        if not validate_vdf(content):
            raise ValueError(f"uid {uid}: invalid localconfig.vdf after cleanup")
        bak = vdf_path + ".deckops_uninstall.bak"
        if not os.path.exists(bak):
            try:
                shutil.copy2(vdf_path, bak)
            except Exception:
                pass

        import deckops_vdf
        deckops_vdf.write_file(vdf_path, content.encode("utf-8", "surrogateescape"))

        # Validate the file as written -- if corrupt, restore backup and leave edits in place
        with open(vdf_path, encoding="utf-8", errors="surrogateescape") as f:
            on_disk = f.read()
        if not validate_vdf(on_disk):
            print(f"  uid {uid}: VDF validation FAILED — restoring backup")
            if os.path.exists(bak):
                try:
                    shutil.copy2(bak, vdf_path)
                    cleared = 0  # don't report cleared if we had to restore
                except Exception:
                    print(f"  uid {uid}: backup restore also failed")

if cleared == 0:
    print("  No DeckOps launch options found — nothing to clear.")
else:
    print(f"  Cleared {cleared} launch option(s) total.")
PYEOF
[ $? -eq 0 ] || { warn "Steam launch options cleanup failed; install kept for retry."; exit 1; }

echo ""

if [ -n "$STEAM_ROOT" ]; then
    # Close Heroic first if it's running, otherwise it may hold files in
    # ~/Games/Heroic/Prefixes/default open and the rm below will fail.
    info "Closing HGL if running..."
    if pgrep -f "com.heroicgameslauncher.hgl" > /dev/null 2>&1; then
        flatpak kill com.heroicgameslauncher.hgl 2>/dev/null
        sleep 1
        success "HGL closed"
    else
        skip "HGL was not running"
    fi
    echo ""

    # ── Sweep stale plut_lan.sh sidecars ──────────────────────────────────
    # Pre-Pass-1 OLED installs wrote <gametag>plut_lan.sh into each game's
    # install dir. Pass 1 stopped creating them but didn't sweep existing
    # files. Remove any that remain across all known Steam libraries.
    info "Sweeping stale plut_lan.sh sidecars..."

    LAN_SWEEP_DIRS=()
    while IFS= read -r steamapps; do
        common="$steamapps/common"
        plain_path "$common" && [ -d "$common" ] && LAN_SWEEP_DIRS+=("$common")
    done < <(steam_library_steamapps)

    lan_removed=0
    for common_dir in "${LAN_SWEEP_DIRS[@]}"; do
        while IFS= read -r -d '' sidecar; do
            # Today's per-mode names (plutonium.OLED_LAN_WRAPPER_NAMES, e.g.
            # t6plut_lan_mp.sh) were never swept. Only files DeckOps wrote.
            case "$(basename "$sidecar")" in
                *plut_lan_*.sh) grep -q "^# DeckOps offline" "$sidecar" 2>/dev/null || continue ;;
            esac
            if rm -f "$sidecar" 2>/dev/null; then
                info "  Removed: $sidecar"
                lan_removed=$((lan_removed + 1))
            fi
        done < <(find "$common_dir" -maxdepth 2 \( -name "*plut_lan.sh" -o -name "*plut_lan_*.sh" \) -print0 2>/dev/null)
    done

    if [ "$lan_removed" -gt 0 ]; then
        success "Removed $lan_removed stale plut_lan.sh sidecar(s)."
    else
        skip "No stale plut_lan.sh sidecars found."
    fi
    echo ""

    # --- MW3 Offline Mode server config
    # Mirrors: plutonium.setup_lan (copied into the game's admin/, downgrade/ on Steam).
    # Only deckops_lan.cfg: the .dsr recipes may be the user's own.
    for appid in 42690 42750; do
        # find_install_dir prints "" (and succeeds) when the game is not
        # installed; "$mw3_dir/admin/..." would then be /admin/...
        mw3_dir=$(find_install_dir "$appid")
        [ -n "$mw3_dir" ] || continue
        for f in "$mw3_dir/downgrade/admin/deckops_lan.cfg" "$mw3_dir/admin/deckops_lan.cfg"; do
            [ -f "$f" ] && rm -f "$f" && info "  Removed: $f"
        done
    done

    # --- Steam launch menu wrappers (OLED/Other wrappers, LCD placeholders)
    # Mirrors: plutonium.STEAM_MENU_EXES. Online/Offline files written
    # next to the untouched game exe for the Steam launch menu entries.
    info "Removing Plutonium launch menu wrappers..."
    MENU_EXES=(
        t4plutsp.exe t4plutsp_lan.exe t4plutmp.exe t4plutmp_lan.exe
        t5plutsp.exe t5plutsp_lan.exe t5plutmp.exe t5plutmp_lan.exe
        t6plutmp.exe t6plutmp_lan.exe t6plutzm.exe t6plutzm_lan.exe
        iw5plutmp.exe iw5plutmp_lan.exe iw5plutds.exe iw5plutds_lan.exe
    )
    menu_removed=0
    for common_dir in "${LAN_SWEEP_DIRS[@]}"; do
        for game_dir in "$common_dir"/*/; do
            for f in "${MENU_EXES[@]}"; do
                if [ -f "$game_dir$f" ] && rm -f "$game_dir$f" 2>/dev/null; then
                    info "  Removed: $game_dir$f"
                    menu_removed=$((menu_removed + 1))
                fi
            done
        done
    done
    if [ "$menu_removed" -gt 0 ]; then
        success "Removed $menu_removed launch menu wrapper(s)."
    else
        skip "No launch menu wrappers found."
    fi
    echo ""

    # --- Steam launch menu entries (appinfo.vdf)
    # Mirrors: steam_appinfo.py (src/ is gone by now). Removes only entries
    # whose executable is one DeckOps adds; stock entries are never touched.
    info "Removing DeckOps entries from Steam launch menus..."
    python3 - "$STEAM_ROOT" << 'PYEOF'
import hashlib, os, shutil, struct, sys

OURS = {b"iw4x-launcher.exe"} | {
    f"{g}plut{m}{s}.exe".encode()
    for g, ms in (("t4", ("sp", "mp")), ("t5", ("sp", "mp")), ("t6", ("mp", "zm")), ("iw5", ("mp", "ds")))
    for m in ms for s in ("", "_lan")}
APPIDS = {10090, 42700, 42710, 202990, 212910, 42690, 42750, 10190}
TAG = b"-deckops_vanilla"

path = os.path.join(sys.argv[1], "appcache", "appinfo.vdf")
try:
    data = bytearray(open(path, "rb").read())
except OSError:
    print("  appinfo.vdf not found -- nothing to clean."); sys.exit(0)
if len(data) < 16:
    raise ValueError("truncated appinfo.vdf; install kept for retry")
magic = struct.unpack_from("<I", data, 0)[0]
if magic not in (0x07564428, 0x07564429):
    raise ValueError(f"Unknown appinfo.vdf version {magic:#x}; install kept for retry")
v29 = magic == 0x07564429
strings = []
if v29:
    str_off = struct.unpack_from("<q", data, 8)[0]
    pos = str_off + 4
    for _ in range(struct.unpack_from("<I", data, str_off)[0]):
        end = data.index(b"\x00", pos); strings.append(data[pos:end].decode("utf-8", "surrogateescape")); pos = end + 1
index = {s: i for i, s in enumerate(strings)}
FIXED = {2: 4, 3: 4, 4: 4, 6: 4, 7: 8, 10: 8}

def parse(buf, pos=0):
    node = []
    while True:
        t = buf[pos]; pos += 1
        if t == 8: return node, pos
        if v29:
            key = strings[struct.unpack_from("<I", buf, pos)[0]]; pos += 4
        else:
            end = buf.index(b"\x00", pos); key = buf[pos:end].decode("utf-8", "surrogateescape"); pos = end + 1
        if t == 0: val, pos = parse(buf, pos)
        elif t == 1: end = buf.index(b"\x00", pos); val = bytes(buf[pos:end]); pos = end + 1
        elif t == 5:
            end = pos
            while buf[end:end + 2] != b"\x00\x00":
                # A cut-off value never reaches the terminator: slicing past the
                # end gives b"" for ever (steam_appinfo.py has the same bound)
                if end + 2 > len(buf): raise ValueError("unterminated wide string in appinfo")
                end += 2
            val = bytes(buf[pos:end]); pos = end + 2
        elif t in FIXED: val = bytes(buf[pos:pos + FIXED[t]]); pos += FIXED[t]
        else: raise ValueError(t)
        node.append([t, key, val])

def encode(node):
    out = bytearray()
    for t, key, val in node:
        out.append(t)
        out += struct.pack("<I", index[key]) if v29 else key.encode("utf-8", "surrogateescape") + b"\x00"
        out += encode(val) if t == 0 else val + (b"\x00" if t == 1 else b"\x00\x00" if t == 5 else b"")
    out.append(8); return bytes(out)

def text(node, d=0):
    tabs, out = b"\t" * d, b""
    for t, key, val in node:
        k = key.encode("utf-8", "surrogateescape").replace(b"\\", b"\\\\")
        if t == 0: out += tabs + b'"' + k + b'"\n' + tabs + b"{\n" + text(val, d + 1) + tabs + b"}\n"; continue
        v = val.replace(b"\\", b"\\\\") if t == 1 else str(struct.unpack("<I", val)[0]).encode() if t == 2 else \
            str(struct.unpack("<Q" if t == 7 else "<q", val)[0]).encode() if t in (7, 10) else \
            repr(struct.unpack("<f", val)[0]).encode() if t == 3 else val
        out += tabs + b'"' + k + b'"\t\t"' + v + b'"\n'
    return out

def child(node, key):
    return next((v for t, k, v in node if k == key and t == 0), None)

HDR = struct.Struct("<IIQ20sI20s")
removed, pos = 0, 16 if v29 else 8
while pos + 8 <= len(data):
    appid, size = struct.unpack_from("<II", data, pos)
    if appid == 0: break
    start, end = pos, pos + 8 + size
    pos = end
    if appid not in APPIDS: continue
    kv = bytes(data[start + 8 + HDR.size:end])
    try:
        node, used = parse(kv)
    except Exception as ex:
        raise ValueError(f"Cannot parse appinfo entry {appid}") from ex
    if used != len(kv) or encode(node) != kv:
        raise ValueError(f"Cannot validate appinfo entry {appid}")
    launch = child(child(child(node, "appinfo") or [], "config") or [], "launch")
    if launch is None: continue
    keep = [e for e in launch if not (e[0] == 0 and any(k == "executable" and v in OURS for _, k, v in e[2]))]
    # Mirrors: steam_appinfo.VANILLA_TAG on the stock entries
    tagged = 0
    for e in keep:
        for a in [x for x in (e[2] if e[0] == 0 else []) if x[1] == "arguments" and TAG in x[2].split()]:
            rest = b" ".join(w for w in a[2].split() if w != TAG)
            if rest: a[2] = rest
            else: e[2].remove(a)
            tagged += 1
    if len(keep) == len(launch) and not tagged: continue
    removed += len(launch) - len(keep) + tagged; launch[:] = keep
    kv = encode(node)
    state, last, token, _, change, _ = HDR.unpack_from(data, start + 8)
    body = HDR.pack(state, last, token, hashlib.sha1(text(node)).digest(), change, hashlib.sha1(kv).digest()) + kv
    blob = struct.pack("<II", appid, len(body)) + body
    delta = len(blob) - (end - start)
    data[start:end] = blob; pos += delta
    if v29:
        str_off += delta; struct.pack_into("<q", data, 8, str_off)

if removed:
    shutil.copy2(path, path + ".deckops_uninstall.bak")
    import deckops_vdf
    deckops_vdf.write_file(path, bytes(data))     # temp file + fsync + rename, keeps permissions
    print(f"  Removed {removed} launch menu entr{'y' if removed == 1 else 'ies'}.")
else:
    print("  No DeckOps launch menu entries found.")
for leftover in (path + ".bak",):
    if os.path.exists(leftover):
        os.remove(leftover); print("  Removed appinfo.vdf.bak left by DeckOps.")
PYEOF
    [ $? -eq 0 ] || { warn "Steam appinfo cleanup failed; install kept for retry."; exit 1; }
    echo ""

    info "Removing DeckOps-managed Plutonium from Wine prefixes..."

    # Build list of all compatdata dirs (internal + SD card + any extra libraries)
    COMPAT_DIRS=()
    while IFS= read -r steamapps; do
        compat="$steamapps/compatdata"
        plain_path "$compat" && [ -d "$compat" ] && COMPAT_DIRS+=("$compat")
    done < <(steam_library_steamapps)

    # Heroic Games Launcher's shared prefix root (LCD Plutonium target).
    # The LCD path puts Plutonium at:
    #   ~/Games/Heroic/Prefixes/default/pfx/drive_c/users/steamuser/AppData/Local/Plutonium
    # which has the same shape as a Steam compatdata prefix, so the loop
    # below catches it without special-casing.
    [ -d "$HOME/Games/Heroic/Prefixes" ] && COMPAT_DIRS+=("$HOME/Games/Heroic/Prefixes")

    # storage/ holds user mods, usermaps and players (configs, stats, classes)
    KEEP_PLUT_STORAGE=true
    if $SAVE_BACKUP_FAILED; then
        # Removing it now could lose saves that exist nowhere else.
        warn "Keeping Plutonium mods, custom maps and player data: the save backup was incomplete."
    else
        ask_no_default "Remove Plutonium mods, custom maps and player data?\n\nKeeping them lets a reinstall pick up where you left off.\nPlutonium itself is removed either way." \
            "Remove" "Keep" && KEEP_PLUT_STORAGE=false
    fi

    found_any=0
    if [ -n "$KEEP_OTHER" ]; then
        skip "Wine-prefix Plutonium kept -- $OTHER_TITLE still uses these files"
    else
        master_plut="$HOME/.local/share/deckops/plutonium_prefix/pfx/drive_c/users/steamuser/AppData/Local/Plutonium"
        [ ! -d "$master_plut" ] || master_plut="$(readlink -f "$master_plut")"
        for COMPATDATA in "${COMPAT_DIRS[@]}"; do
            for prefix_dir in "$COMPATDATA"/*/; do
                plut_dir="$prefix_dir/pfx/drive_c/users/steamuser/AppData/Local/Plutonium"
                [ -d "$plut_dir" ] || continue
                # DeckOps links the client binaries back to its dedicated master.
                # A Plutonium folder without one of those links may belong to
                # another install; never delete it just because of its name.
                owned=false
                for shared in bin launcher games; do
                    link="$plut_dir/$shared"
                    if [ -L "$link" ] && [ "$(readlink -f "$link")" = "$master_plut/$shared" ]; then
                        owned=true
                        break
                    fi
                done
                if ! $owned; then
                    skip "Unidentified Plutonium in $(basename "$prefix_dir") -- left alone"
                    continue
                fi
                prefix_id=$(basename "$prefix_dir")
                if $KEEP_PLUT_STORAGE && [ -d "$plut_dir/storage" ]; then
                    # storage/ is user data. Even symlinks inside it may be
                    # user-created; never prune by file type alone.
                    find "$plut_dir" -mindepth 1 -maxdepth 1 ! -name storage -exec rm -rf {} + \
                        && success "Removed DeckOps Plutonium from prefix $prefix_id (kept storage/)" \
                        || warn "Failed to clean Plutonium from prefix $prefix_id"
                    skip "Kept: $plut_dir/storage"
                else
                    rm -rf "$plut_dir" && success "Removed DeckOps Plutonium from prefix $prefix_id" || warn "Failed to remove Plutonium from prefix $prefix_id"
                fi
                found_any=1
            done
        done
        [ "$found_any" -eq 0 ] && skip "No identifiable DeckOps Plutonium folders found in Wine prefixes"
    fi

    for appid in 42690 42750 10090 42700 202990 212910; do
        game_dir=$(find_install_dir "$appid") || true
        if [ -n "$game_dir" ] && [ -f "$game_dir/deckops_plutonium.json" ]; then
            rm -f "$game_dir/deckops_plutonium.json" && success "Removed DeckOps metadata for appid $appid" || warn "Failed to remove metadata for appid $appid"
        fi
        # MW3: downgrade/ holds the 32-bit depot files. Keeping it (with its
        # receipt) lets a reinstall skip the depot download entirely.
        if [[ "$appid" = 42690 || "$appid" = 42750 ]] && [ -n "$game_dir" ] && [ -d "$game_dir/downgrade" ]; then
            # A folder name is not ownership proof, even inside MW3. Older or
            # user-created downgrade folders without our receipt stay untouched.
            if ! python3 - "$game_dir/downgrade/deckops_depot.json" 2>/dev/null <<'PYEOF'
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    receipt = json.load(f)
sys.exit(0 if receipt.get("game_id") == "iw5" and isinstance(receipt.get("files"), dict)
         and receipt["files"] else 1)
PYEOF
            then
                skip "Unverified MW3 downgrade folder kept for appid $appid"
                continue
            fi
            if ask_no_default "Remove MW3 32-bit depot files (~10 GB)?\n\nKeeping them lets a reinstall skip the depot download.\nThey do not affect the normal Steam version of MW3." \
                    "Remove" "Keep"; then
                rm -rf "$game_dir/downgrade" && success "Removed MW3 downgrade folder for appid $appid" || warn "Failed to remove downgrade folder for appid $appid"
            else
                skip "Kept MW3 downgrade folder for appid $appid"
            fi
        fi
    done

    # MW3 SP: leftovers from the removed AlterWare SP mod (sp_mod.py)
    game_dir=$(find_install_dir 42680) || true
    if [ -n "$game_dir" ]; then
        for f in "iw5-mod.exe" "raw/scripts/sp/_cp.gsc"; do
            if [ -f "$game_dir/$f" ]; then
                rm -f "$game_dir/$f" && success "Removed MW3 SP mod file $f" || warn "Failed to remove MW3 SP mod file $f"
            fi
        done
    fi
fi

# MW2/MW3 SP (Steam): IW-Pad files (sp_mod.py). Launch options are cleared with the other managed appids.
if [ -n "$STEAM_ROOT" ]; then
    for appid in 10180 42680; do
        game_dir=$(find_install_dir "$appid") || true
        [ -n "$game_dir" ] || continue
        for f in "iw-pad.exe" "iw-pad.dll" "iw-pad.log"; do
            [ -f "$game_dir/$f" ] && { rm -f "$game_dir/$f" && success "Removed $f (appid $appid)" || warn "Failed to remove $f (appid $appid)"; }
        done
    done
fi
echo ""

# ── Heroic Games Launcher state ───────────────────────────────────────────────
# LCD Plutonium installs use Heroic for the bootstrap login flow and to host
# Plutonium inside Heroic's shared default Wine prefix. The Wine-prefix walk
# above (extended with ~/Games/Heroic/Prefixes) already handles the
# AppData/Local/Plutonium dir inside that shared prefix. This block handles
# the remaining Heroic-specific artifacts that live OUTSIDE any Wine prefix:
#
#   1. ~/Games/Heroic/deckops_plutonium/  -- DeckOps' downloaded plutonium.exe
#                                            (a one-off, NOT a game install)
#   2. Heroic library.json sideload entries with app_name starting do_*
#      -- DeckOps-managed sideload registrations
#   3. Heroic GamesConfig do_*.json files -- per-entry config JSONs
#   4. ~/Games/Call of Duty * /deckops_plutonium.json metadata sentinels
#      from own-game (non-Steam) install dirs
#
# IMPORTANT: This block ONLY removes things matching "do_*" prefix (DeckOps
# naming convention) or files literally named deckops_plutonium.json. It
# does NOT touch any Heroic game install dirs, any other sideloaded games
# the user added themselves, or any non-DeckOps Heroic state. The user's
# own Heroic library is preserved completely.

info "Removing DeckOps artifacts from HGL..."

HGL_CONFIG="$HOME/.var/app/com.heroicgameslauncher.hgl/config/heroic"
HGL_LIB="$HGL_CONFIG/sideload_apps/library.json"
HGL_GAMESCONFIG="$HGL_CONFIG/GamesConfig"

# 1. DeckOps' downloaded plutonium.exe directory.
#    This is NOT a game install -- it's just where launch_bootstrapper_lcd
#    drops a copy of plutonium.exe so Heroic can sideload it. Safe to delete.
if [ -d "$HOME/Games/Heroic/deckops_plutonium" ]; then
    rm -rf "$HOME/Games/Heroic/deckops_plutonium" && success "Removed DeckOps plutonium.exe download dir" || warn "Failed to remove deckops_plutonium dir"
else
    skip "DeckOps plutonium download dir not found"
fi

# 2. Strip do_* sideload entries from Heroic's library.json.
#    Preserves any other sideloaded games the user added themselves --
#    we ONLY remove entries whose app_name starts with "do_" (DeckOps prefix).
if [ -f "$HGL_LIB" ]; then
    python3 - "$HGL_LIB" << 'PYEOF'
import json, os, sys, tempfile
p = sys.argv[1]
try:
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    games_before = data.get("games", [])
    games_after = [g for g in games_before
                   if not (isinstance(g, dict) and str(g.get("app_name", "")).startswith("do_"))]
    removed = len(games_before) - len(games_after)
    if removed:
        # The user's own Heroic library lives in this file: write a temp file and
        # rename it over, so a full disk or a crash can't leave it empty (open(p, "w")
        # truncated it first)
        data["games"] = games_after
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p) or ".", prefix=".deckops-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, os.stat(p).st_mode & 0o7777)
            os.replace(tmp, p)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
    if removed > 0:
        print(f"Removed {removed} DeckOps sideload entries from library.json")
    else:
        print("No DeckOps sideload entries found in library.json")
except Exception as ex:
    print(f"library.json edit failed: {ex}")
    sys.exit(1)
PYEOF
    if [ $? -eq 0 ]; then
        success "Heroic library.json cleaned"
    else
        warn "Heroic library.json edit failed"
        FAILED=1
    fi
else
    skip "Heroic library.json not found (Heroic may not be installed)"
fi

# 3. Per-entry GamesConfig JSON files.
#    Each DeckOps sideload entry has a matching <app_name>.json in
#    GamesConfig/. We delete only files matching the do_* prefix.
if [ -d "$HGL_GAMESCONFIG" ]; then
    gc_count=0
    # Use nullglob-safe iteration so an empty match doesn't trip the loop
    shopt -s nullglob
    for f in "$HGL_GAMESCONFIG"/do_*.json; do
        if [ -f "$f" ]; then
            rm -f "$f" && gc_count=$((gc_count + 1))
        fi
    done
    shopt -u nullglob
    if [ "$gc_count" -gt 0 ]; then
        success "Removed $gc_count DeckOps GamesConfig file(s)"
    else
        skip "No DeckOps GamesConfig files found"
    fi
else
    skip "Heroic GamesConfig dir not found"
fi

# 4. deckops_plutonium.json metadata sentinels in own-game install dirs.
#    LCD installs put these in ~/Games/Call of Duty * (own-game source).
#    The earlier per-appid loop only covers Steam-installed games -- this
#    catches the own-game installs without touching the game files
#    themselves. We ONLY remove files literally named deckops_plutonium.json.
own_sentinel_count=0
shopt -s nullglob
for sentinel in "$HOME/Games/Call of Duty "*"/deckops_plutonium.json"; do
    if [ -f "$sentinel" ]; then
        rm -f "$sentinel" && own_sentinel_count=$((own_sentinel_count + 1))
    fi
done
shopt -u nullglob
if [ "$own_sentinel_count" -gt 0 ]; then
    success "Removed $own_sentinel_count own-game DeckOps metadata sentinel(s)"
else
    skip "No own-game DeckOps metadata sentinels found"
fi
echo ""

info "Removing DeckOps non-Steam shortcuts from Steam library..."

# Mirrors: shortcut.py SHORTCUTS and the binary VDF format from _make_shortcut_entry()
# (appid CRC algorithm lives in steam_common.py calc_shortcut_appid)
remove_steam_shortcuts() {
    python3 - << 'PYEOF'
import os

import deckops_vdf

SHORTCUT_NAMES = {
    # Steam-path shortcuts (shortcut.py SHORTCUTS)
    "Call of Duty 4: Modern Warfare - Multiplayer",
    "Call of Duty: World at War - Multiplayer",
    "DeckOps",
    "DeckOps Nightly",
    # Plutonium offline launcher shortcut (shortcut.py LAUNCHER_TITLE)
    "DeckOps: Plutonium Offline",
    "DeckOps: Plutonium Launcher",  # old name, kept for migration
    # Own-path shortcuts (shortcut.py OWN_SHORTCUTS)
    "Call of Duty 4: Modern Warfare - Singleplayer",
    "Call of Duty: Modern Warfare 2 (2009) - Multiplayer",
    "Call of Duty: Modern Warfare 2 (2009) - Singleplayer",
    "Call of Duty: Modern Warfare 3 (2011) - Multiplayer",
    "Call of Duty: Modern Warfare 3 (2011) - Singleplayer",
    "Call of Duty: World at War",
    "Call of Duty: Black Ops",
    "Call of Duty: Black Ops - Multiplayer",
    "Call of Duty: Black Ops II - Singleplayer",
    "Call of Duty: Black Ops II - Zombies",
    "Call of Duty: Black Ops II - Multiplayer",
    "Call of Duty: Black Ops III",
    "Call of Duty: Black Ops 3 T7x",
    "Call of Duty: Ghosts - Singleplayer",
    "Call of Duty: Ghosts - Multiplayer",
    "Call of Duty: Advanced Warfare - Singleplayer",
    "Call of Duty: Advanced Warfare - Multiplayer",
}

# Other branch installed side by side: keep its own shortcut and its Offline
# launcher (same title in both branches, told apart by the exe path)
KEEP_OTHER = bool(os.environ.get("DECKOPS_KEEP_OTHER"))
OTHER_DIR  = os.environ.get("DECKOPS_OTHER_DIR", "")
LAUNCHER_NAMES = {"DeckOps: Plutonium Offline", "DeckOps: Plutonium Launcher"}
SHORTCUT_NAMES.discard(os.environ.get("DECKOPS_OTHER_TITLE", ""))

def other_branch_entry(blob):
    """True for a launcher shortcut whose exe lives in the other branch's dir."""
    if not OTHER_DIR:
        return False
    m = re.search(b'\x01(?:Exe|exe)\x00([^\x00]*)\x00', blob)
    exe = m.group(1).decode('utf-8', errors='replace').strip('"') if m else ""
    return exe.startswith(OTHER_DIR.rstrip("/") + "/")

steam_dir = os.environ.get("DECKOPS_STEAM_ROOT") or os.path.expanduser("~/.local/share/Steam")
userdata  = os.path.join(steam_dir, "userdata")

if not os.path.isdir(userdata):
    print("No Steam userdata found — skipping.")
    exit(0)

import re

for uid in os.listdir(userdata):
    vdf_path = os.path.join(userdata, uid, "config", "shortcuts.vdf")
    if not os.path.exists(vdf_path):
        continue

    with open(vdf_path, "rb") as f:
        data = f.read()

    # Refuse malformed or unsupported files rather than guessing at boundaries.
    header = b'\x00shortcuts\x00'
    entries = deckops_vdf.split_entries(data[len(header):]) if data.startswith(header) else None
    if entries is None:
        raise ValueError(f"uid {uid}: invalid shortcuts.vdf; no shortcut changes made")
    fields = [deckops_vdf.entry_fields(blob) for blob in entries]
    if any(f is None for f in fields):
        raise ValueError(f"uid {uid}: invalid shortcut entry; no shortcut changes made")

    kept = []
    removed = 0
    for blob, field in zip(entries, fields):
        name = field.get("appname", "")
        if name in LAUNCHER_NAMES and other_branch_entry(blob):
            print(f"  uid {uid}: kept \"{name}\" (other install)")
        elif name in SHORTCUT_NAMES and deckops_vdf.is_deckops(field):
            print(f"  uid {uid}: removed shortcut \"{name}\"")
            removed += 1
            continue
        kept.append(deckops_vdf.reindex(blob, len(kept)))

    if not removed:
        continue
    new_data = header + b''.join(kept) + b'\x08\x08'
    if not deckops_vdf.readable(new_data):
        raise ValueError(f"uid {uid}: rebuilt shortcuts.vdf failed validation")
    import shutil, tempfile
    bak = vdf_path + ".deckops_uninstall.bak"
    if not os.path.exists(bak):
        shutil.copy2(vdf_path, bak)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(vdf_path), prefix=".deckops-shortcuts-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(new_data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, vdf_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print(f"  uid {uid}: shortcuts.vdf updated ({removed} removed)")

PYEOF
}

# Snapshot every shortcuts.vdf BEFORE removing anything. The artwork,
# controller-config and LCD appid scans further down work out which appids
# to clean by reading DeckOps' entries out of shortcuts.vdf -- entries that
# remove_steam_shortcuts is about to delete. They read this snapshot
# (via $SHORTCUTS_SNAPSHOT/<uid>.vdf) as well as the live file.
# It lives in this branch's config dir, which is removed last: when a later
# step fails, a re-run still finds the shortcuts this run already removed
# (a fresh snapshot would only hold the cleaned file). A snapshot already
# there is kept, never overwritten by the cleaned file.
SHORTCUTS_SNAPSHOT="$HOME/.config/$XDG_ID/uninstall_shortcuts_snapshot"
export SHORTCUTS_SNAPSHOT
mkdir -p "$SHORTCUTS_SNAPSHOT" || { warn "Cannot snapshot Steam shortcuts; install kept for retry."; exit 1; }
# One resolved root (STEAM_ROOT is a single path, not a list): iterate it
# directly instead of looping over a quoted scalar (shellcheck SC2066).
_root="$STEAM_ROOT"
if [ -n "$_root" ] && [ -d "$_root/userdata" ]; then
    for _vdf in "$_root"/userdata/*/config/shortcuts.vdf; do
        [ -f "$_vdf" ] || continue
        _uid="$(basename "$(dirname "$(dirname "$_vdf")")")"
        # First root wins; both roots are usually the same dir via symlink.
        # Copied under a temp name and renamed, so a cut-off copy is never
        # taken for a snapshot on the next run.
        if [ ! -f "$SHORTCUTS_SNAPSHOT/$_uid.vdf" ]; then
            { cp -p "$_vdf" "$SHORTCUTS_SNAPSHOT/.$_uid.vdf.tmp" && \
              mv -f "$SHORTCUTS_SNAPSHOT/.$_uid.vdf.tmp" "$SHORTCUTS_SNAPSHOT/$_uid.vdf"; } || \
                { warn "Cannot snapshot Steam shortcuts; install kept for retry."; exit 1; }
        fi
    done
fi

remove_steam_shortcuts && success "Steam shortcuts cleaned up." || { warn "Steam shortcut cleanup failed; install kept for retry."; exit 1; }
echo ""

info "Removing non-Steam shortcut artwork from Steam grid..."

# Mirrors: shortcut.py _download_artwork() and steam_common.py calc_shortcut_appid()
python3 - << 'PYEOF'
import os, re, binascii, glob

import deckops_vdf

# Shortcut definitions — must match shortcut.py SHORTCUTS
SHORTCUTS = {
    "cod4mp": {
        "name":       "Call of Duty 4: Modern Warfare - Multiplayer",
        "exe_name":   "iw3mp.exe",
        "game_appid": "7940",
    },
    "t4mp": {
        "name":       "Call of Duty: World at War - Multiplayer",
        "exe_name":   "CoDWaWmp.exe",
        "game_appid": "10090",
    },
}

def find_install_dir(steam_root, appid):
    return deckops_vdf.find_install_dir(steam_root, appid)

def calc_shortcut_appid(exe_path, name):
    """Calculate Steam's shortcut appid from exe path and name."""
    key = (exe_path + name).encode("utf-8")
    crc = binascii.crc32(key) & 0xFFFFFFFF
    return str((crc | 0x80000000) & 0xFFFFFFFF)

steam_root = os.environ.get("DECKOPS_STEAM_ROOT") or os.path.expanduser("~/.local/share/Steam")
userdata   = os.path.join(steam_root, "userdata")

if not os.path.isdir(userdata):
    print("  No Steam userdata found — skipping.")
    exit(0)

# Calculate actual shortcut appids based on installed game paths
shortcut_appids = set()
for key, info in SHORTCUTS.items():
    install_dir = find_install_dir(steam_root, info["game_appid"])
    if install_dir:
        exe_path = os.path.join(install_dir, info["exe_name"])
        appid = calc_shortcut_appid(exe_path, info["name"])
        shortcut_appids.add(appid)
        print(f"  Found {info['name']} → appid {appid}")

# Also find "own" game shortcut appids by scanning shortcuts.vdf for
# known exe names. These were renamed to canonical names by DeckOps so
# we calculate the appid from exe_path + canonical_name.
OWN_EXE_MAP = {
    "iw3mp.exe":      "Call of Duty 4: Modern Warfare - Multiplayer",
    "iw3sp.exe":      "Call of Duty 4: Modern Warfare - Singleplayer",
    "iw4mp.exe":      "Call of Duty: Modern Warfare 2 (2009) - Multiplayer",
    "iw4sp.exe":      "Call of Duty: Modern Warfare 2 (2009) - Singleplayer",
    "iw5mp.exe":      "Call of Duty: Modern Warfare 3 (2011) - Multiplayer",
    "iw5sp.exe":      "Call of Duty: Modern Warfare 3 (2011) - Singleplayer",
    "codwaw.exe":     "Call of Duty: World at War",
    "codwawmp.exe":   "Call of Duty: World at War - Multiplayer",
    "blackops.exe":   "Call of Duty: Black Ops",
    "blackopsmp.exe": "Call of Duty: Black Ops - Multiplayer",
    "t6sp.exe":       "Call of Duty: Black Ops II - Singleplayer",
    "t6sp-mod.exe":   "Call of Duty: Black Ops II - Singleplayer",
    "t6zm.exe":       "Call of Duty: Black Ops II - Zombies",
    "t6mp.exe":       "Call of Duty: Black Ops II - Multiplayer",
    # Mod client exes (own shortcuts point at these, not original game exes)
    "iw4x.exe":       "Call of Duty: Modern Warfare 2 (2009) - Multiplayer",
    "iw3sp_mod.exe":  "Call of Duty 4: Modern Warfare - Singleplayer",
    # LCD own Plutonium wrapper exes
    "t4plutsp.exe":   "Call of Duty: World at War",
    "t4plutmp.exe":   "Call of Duty: World at War - Multiplayer",
    "t5plutsp.exe":   "Call of Duty: Black Ops",
    "t5plutmp.exe":   "Call of Duty: Black Ops - Multiplayer",
    "t6plutmp.exe":   "Call of Duty: Black Ops II - Multiplayer",
    "t6plutzm.exe":   "Call of Duty: Black Ops II - Zombies",
    "iw5plutmp.exe":  "Call of Duty: Modern Warfare 3 (2011) - Multiplayer",
    "blackops3.exe":  "Call of Duty: Black Ops III",
    "t7x.exe":        "Call of Duty: Black Ops 3 T7x",
}

def shortcuts_vdfs(uid):
    """The pre-removal snapshot (taken before remove_steam_shortcuts, maybe by an
    earlier interrupted run) and the live file, whichever exist."""
    paths = []
    if os.environ.get("SHORTCUTS_SNAPSHOT"):
        paths.append(os.path.join(os.environ["SHORTCUTS_SNAPSHOT"], uid + ".vdf"))
    paths.append(os.path.join(userdata, uid, "config", "shortcuts.vdf"))
    return [p for p in paths if os.path.exists(p)]

for uid in os.listdir(userdata):
    if not uid.isdigit() or int(uid) < 10000:
        continue
    for vdf_path in shortcuts_vdfs(uid):
        try:
            with open(vdf_path, "rb") as f:
                data = f.read()
            for _fields, _mine in deckops_vdf.entries(data):
                if not _mine:
                    continue    # the user's own shortcut: leave its artwork alone
                exe_raw = _fields.get("exe", "")
                if not exe_raw:
                    continue
                exe_name = os.path.basename(exe_raw.strip('"')).lower()
                canonical = OWN_EXE_MAP.get(exe_name)
                if canonical:
                    # Use exe_raw (with quotes) for appid calc to match Steam
                    appid = calc_shortcut_appid(exe_raw, canonical)
                    if appid not in shortcut_appids:
                        shortcut_appids.add(appid)
                        print(f"  Found own game {canonical} → appid {appid}")
        except Exception:
            pass

if not shortcut_appids:
    print("  No shortcut appids to clean up.")

def launcher_appids():
    """Appids of this branch's Offline launcher shortcut, from the quoted exe path
    + title (shortcut.create_launcher_shortcut). Today's shortcut runs
    assets/LAN/launcher_offline.sh; older ones ran DeckOps_Offline.exe or the
    venv's python3 directly, under the current or the old title. Only this
    branch's launcher is proven ours."""
    d = (os.environ.get("DECKOPS_INSTALL_DIR")
         or os.path.join(os.path.expanduser("~"), "DeckOps-Nightly"))
    ids = []
    for exe in (os.path.join(d, "assets", "LAN", "launcher_offline.sh"),
                os.path.join(d, "assets", "LAN", "DeckOps_Offline.exe"),
                os.path.join(d, ".venv", "bin", "python3")):
        for title in ("DeckOps: Plutonium Offline", "DeckOps: Plutonium Launcher"):
            ids.append(calc_shortcut_appid(f'"{exe}"', title))
    return ids

for _appid in launcher_appids():
    if _appid not in shortcut_appids:
        shortcut_appids.add(_appid)
        print(f"  Launcher shortcut → appid {_appid}")

# Also clean up custom artwork we applied to Steam MP/ZM games
STEAM_ART_APPIDS = {"10190", "42690", "42750", "42710", "202990", "212910"}
all_appids = shortcut_appids | STEAM_ART_APPIDS

if not all_appids:
    exit(0)

# Remove artwork files matching these appids
for uid in os.listdir(userdata):
    if not uid.isdigit() or int(uid) < 10000:
        continue
    grid_dir = os.path.join(userdata, uid, "config", "grid")
    if not os.path.isdir(grid_dir):
        continue
    for f in os.listdir(grid_dir):
        # The appid followed by a non-digit (p.png, _hero.jpg, .png, ...): a
        # plain prefix match also took other games' art (42690 -> 426900...),
        # and a second matching appid then crashed on the removed file.
        if not any(re.match(rf"{re.escape(str(a))}(?!\d)", f) for a in all_appids):
            continue
        try:
            os.remove(os.path.join(grid_dir, f))
            print(f"  Removed {f}")
        except OSError as ex:
            print(f"  Could not remove {f}: {ex}")
PYEOF
[ $? -eq 0 ] || { warn "Steam artwork cleanup failed; install kept for retry."; exit 1; }

echo ""

info "Removing DeckOps controller templates..."

# Steam's own templates folder (controller_profiles.templates_dir). Older builds used a
# fixed ~/.steam/steam path whatever Steam install was in use, so that one is cleaned too.
TEMPLATE_DIR="$STEAM_ROOT/controller_base/templates"
ALT_TEMPLATE_DIR="$HOME/.steam/steam/controller_base/templates"
for f in \
    "controller_neptune_deckops_cod.vdf" \
    "controller_neptune_deckops_hold.vdf" \
    "controller_neptune_deckops_toggle.vdf" \
    "controller_neptune_deckops_ads.vdf" \
    "controller_neptune_deckops_off.vdf" \
    "controller_neptune_deckops_other_hold.vdf" \
    "controller_neptune_deckops_other_toggle.vdf" \
    "controller_neptune_deckops_other_ads.vdf" \
    "controller_neptune_deckops_other_off.vdf" \
    "controller_neptune_deckops_legion_ads.vdf" \
    "controller_neptune_deckops_legion_off.vdf" \
    "controller_neptune_deckops_legion_other_ads.vdf" \
    "controller_neptune_deckops_legion_other_off.vdf" \
    "controller_steamos_handheld_deckops_legion_ads.vdf" \
    "controller_steamos_handheld_deckops_legion_off.vdf" \
    "controller_steamos_handheld_deckops_legion_other_ads.vdf" \
    "controller_steamos_handheld_deckops_legion_other_off.vdf" \
    "controller_neptune_deckops_2btn_ads.vdf" \
    "controller_neptune_deckops_2btn_off.vdf" \
    "controller_neptune_deckops_2btn_other_ads.vdf" \
    "controller_neptune_deckops_2btn_other_off.vdf" \
    "controller_ps5_deckops.vdf" \
    "controller_ps5_deckops_ads.vdf" \
    "controller_ps5_deckops_other.vdf" \
    "controller_ps5_deckops_other_ads.vdf" \
    "controller_ps5_edge_deckops.vdf" \
    "controller_ps5_edge_deckops_ads.vdf" \
    "controller_ps5_edge_deckops_other.vdf" \
    "controller_ps5_edge_deckops_other_ads.vdf" \
    "controller_ps4_deckops.vdf" \
    "controller_ps4_deckops_ads.vdf" \
    "controller_ps4_deckops_other.vdf" \
    "controller_ps4_deckops_other_ads.vdf" \
    "controller_ps5_deckops_bo3.vdf" \
    "controller_ps5_deckops_bo3_ads.vdf" \
    "controller_ps5_edge_deckops_bo3.vdf" \
    "controller_ps5_edge_deckops_bo3_ads.vdf" \
    "controller_ps4_deckops_bo3.vdf" \
    "controller_ps4_deckops_bo3_ads.vdf" \
    "controller_xbox360_deckops.vdf" \
    "controller_xbox360_deckops_other.vdf" \
    "controller_xboxone_deckops.vdf" \
    "controller_xboxone_deckops_other.vdf" \
    "controller_xboxelite_deckops.vdf" \
    "controller_xboxelite_deckops_other.vdf" \
    "controller_generic_deckops.vdf" \
    "controller_generic_deckops_other.vdf" \
    "controller_triton_deckops_ads.vdf" \
    "controller_triton_deckops_off.vdf" \
    "controller_triton_deckops_hold.vdf" \
    "controller_triton_deckops_toggle.vdf" \
    "controller_triton_deckops_other_ads.vdf" \
    "controller_triton_deckops_other_off.vdf" \
    "controller_triton_deckops_other_hold.vdf" \
    "controller_triton_deckops_other_toggle.vdf"; do
    # Stable and Nightly share old template filenames. Only the new bundled
    # Steam Deck layout belongs exclusively to this build.
    if [ -d "$OTHER_DIR" ] && [ "$f" != "controller_neptune_deckops_cod.vdf" ]; then
        continue
    fi
    found_template=false
    for tdir in "$TEMPLATE_DIR" "$ALT_TEMPLATE_DIR"; do
        target="$tdir/$f"
        [ -f "$target" ] || continue
        found_template=true
        rm -f "$target" && success "Removed $f" || warn "Failed to remove $f"
    done
    $found_template || skip "$f not found"
done
echo ""

info "Removing per-game controller configs..."

# Mirrors: controller_profiles.py assign_controller_profiles() and
#          shortcut.py _assign_controller_config()
# If you change APPID_NAMED_KEYS or MANAGED_STEAM_APPIDS in the source
# files, update the copies here too or uninstall will miss entries.
python3 - << 'PYEOF'
import os, shutil, re, binascii, glob, hashlib

import deckops_vdf

STEAM_DIR = os.environ.get("DECKOPS_STEAM_ROOT") or os.path.expanduser("~/.local/share/Steam")
USERDATA  = os.path.join(STEAM_DIR, "userdata")
STEAM_CONFIG = os.path.join(STEAM_DIR, "config", "config.vdf")

# Standard Steam appids managed by DeckOps
MANAGED_STEAM_APPIDS = [
    "7940", "10090", "10180", "10190", "42680", "42690", "42750",
    "42700", "42710", "202970", "202990", "212910", "311210",
    "209160", "209170", "209650", "209660",
]

# Named game keys used in configset files — must match controller_profiles.py
# Includes BOTH old (pre-fix) and new named keys so uninstall cleans up
# regardless of which version the user installed with.
APPID_NAMED_KEYS = {
    "7940":   ["call of duty 4 modern warfare (2007)"],
    "10090":  ["call of duty world at war",
               "call of duty world at war - multiplayer"],
    "10180":  ["call of duty modern warfare 2 (2009)",
               "call of duty modern warfare 2 (2009) - multiplayer"],
    "10190":  ["call of duty modern warfare 2 (2009) - multiplayer"],
    "42680":  ["call of duty modern warfare 3",
               "call of duty modern warfare 3 - multiplayer"],
    "42690":  ["call of duty modern warfare 3 - multiplayer"],
    "42750":  ["call of duty modern warfare 3 - dedicated server"],
    "42700":  ["call of duty black ops",
               "call of duty black ops - zombies"],
    "42710":  ["call of duty black ops - multiplayer"],
    "202970": [],
    "202990": ["call of duty black ops ii - multiplayer"],
    "212910": ["call of duty black ops ii - zombies"],
    "311210": ["call of duty black ops iii"],
    "209160": ["call of duty ghosts"],
    "209170": ["call of duty ghosts - multiplayer"],
    "209650": ["call of duty advanced warfare"],
    "209660": ["call of duty advanced warfare - multiplayer"],
}

# Shortcut definitions — must match shortcut.py
SHORTCUTS = {
    "cod4mp": {
        "name":       "Call of Duty 4: Modern Warfare - Multiplayer",
        "exe_name":   "iw3mp.exe",
        "game_appid": "7940",
    },
    "t4mp": {
        "name":       "Call of Duty: World at War - Multiplayer",
        "exe_name":   "CoDWaWmp.exe",
        "game_appid": "10090",
    },
}

def get_deck_serial():
    """Read the Steam Deck serial from config.vdf, else the DMI serial (Deck only)."""
    try:
        with open(STEAM_CONFIG, "r", encoding="utf-8", errors="replace") as f:
            match = re.search(r'"SteamDeckRegisteredSerialNumber"\s+"([^"]+)"', f.read())
        if match:
            return match.group(1)
    except OSError:
        pass
    # Mirrors steam_common.get_deck_serial; src/ is gone by now
    try:
        with open("/sys/class/dmi/id/product_name") as f:
            if f.read().strip() not in ("Jupiter", "Galileo"):
                return None
        with open("/sys/class/dmi/id/product_serial") as f:
            return f.read().strip() or None
    except OSError:
        return None

def find_install_dir(steam_root, appid):
    return deckops_vdf.find_install_dir(steam_root, appid)

def calc_shortcut_appid(exe_path, name):
    """Calculate Steam's shortcut appid from exe path and name."""
    key = (exe_path + name).encode("utf-8")
    crc = binascii.crc32(key) & 0xFFFFFFFF
    return str((crc | 0x80000000) & 0xFFFFFFFF)

def clean_configset(configset_path, keys_to_remove):
    """Remove only entries still pointing at DeckOps templates.

    A player may have selected another layout since setup; never erase it.
    """
    if not os.path.exists(configset_path):
        return False

    with open(configset_path, "r", encoding="utf-8", errors="surrogateescape") as f:
        content = f.read()

    original = content
    for key in keys_to_remove:
        pattern = rf'\t"{re.escape(key)}"\n\t\{{[^\}}]*\}}\n?'
        content = re.sub(pattern,
                         lambda m: "" if re.search(r'"template"\s+"controller_[^"\n]*_deckops[^"\n]*\.vdf"',
                                                   m.group(0), re.IGNORECASE) else m.group(0),
                         content, flags=re.MULTILINE)

    if content != original:
        import deckops_vdf
        deckops_vdf.write_file(configset_path, content.encode("utf-8", "surrogateescape"))
        return True
    return False

if not os.path.isdir(USERDATA):
    print("  No Steam userdata found — skipping.")
    exit(0)

# Build list of all appids to remove: Steam appids + dynamic shortcut appids
all_appids = set(MANAGED_STEAM_APPIDS)

for key, info in SHORTCUTS.items():
    install_dir = find_install_dir(STEAM_DIR, info["game_appid"])
    if install_dir:
        exe_path = os.path.join(install_dir, info["exe_name"])
        appid = calc_shortcut_appid(exe_path, info["name"])
        all_appids.add(appid)

# Also find "own" game shortcut appids from shortcuts.vdf
OWN_EXE_MAP = {
    "iw3mp.exe":      "Call of Duty 4: Modern Warfare - Multiplayer",
    "iw3sp.exe":      "Call of Duty 4: Modern Warfare - Singleplayer",
    "iw4mp.exe":      "Call of Duty: Modern Warfare 2 (2009) - Multiplayer",
    "iw4sp.exe":      "Call of Duty: Modern Warfare 2 (2009) - Singleplayer",
    "iw5mp.exe":      "Call of Duty: Modern Warfare 3 (2011) - Multiplayer",
    "iw5sp.exe":      "Call of Duty: Modern Warfare 3 (2011) - Singleplayer",
    "codwaw.exe":     "Call of Duty: World at War",
    "codwawmp.exe":   "Call of Duty: World at War - Multiplayer",
    "blackops.exe":   "Call of Duty: Black Ops",
    "blackopsmp.exe": "Call of Duty: Black Ops - Multiplayer",
    "t6sp.exe":       "Call of Duty: Black Ops II - Singleplayer",
    "t6sp-mod.exe":   "Call of Duty: Black Ops II - Singleplayer",
    "t6zm.exe":       "Call of Duty: Black Ops II - Zombies",
    "t6mp.exe":       "Call of Duty: Black Ops II - Multiplayer",
    # Mod client exes (own shortcuts point at these, not original game exes)
    "iw4x.exe":       "Call of Duty: Modern Warfare 2 (2009) - Multiplayer",
    "iw3sp_mod.exe":  "Call of Duty 4: Modern Warfare - Singleplayer",
    # LCD own Plutonium wrapper exes
    "t4plutsp.exe":   "Call of Duty: World at War",
    "t4plutmp.exe":   "Call of Duty: World at War - Multiplayer",
    "t5plutsp.exe":   "Call of Duty: Black Ops",
    "t5plutmp.exe":   "Call of Duty: Black Ops - Multiplayer",
    "t6plutmp.exe":   "Call of Duty: Black Ops II - Multiplayer",
    "t6plutzm.exe":   "Call of Duty: Black Ops II - Zombies",
    "iw5plutmp.exe":  "Call of Duty: Modern Warfare 3 (2011) - Multiplayer",
    "blackops3.exe":  "Call of Duty: Black Ops III",
    "t7x.exe":        "Call of Duty: Black Ops 3 T7x",
}

def shortcuts_vdfs(uid):
    """The pre-removal snapshot (taken before remove_steam_shortcuts, maybe by an
    earlier interrupted run) and the live file, whichever exist."""
    paths = []
    if os.environ.get("SHORTCUTS_SNAPSHOT"):
        paths.append(os.path.join(os.environ["SHORTCUTS_SNAPSHOT"], uid + ".vdf"))
    paths.append(os.path.join(USERDATA, uid, "config", "shortcuts.vdf"))
    return [p for p in paths if os.path.exists(p)]

# Titles the user's own shortcuts use. Controller config is keyed by title, so a
# title one of them shares with ours must be left alone.
user_titles = set()

for uid in os.listdir(USERDATA):
    if not uid.isdigit() or int(uid) < 10000:
        continue
    for vdf_path in shortcuts_vdfs(uid):
        try:
            with open(vdf_path, "rb") as f:
                data = f.read()
            for _fields, _mine in deckops_vdf.entries(data):
                if not _mine:
                    user_titles.add(_fields.get("appname", ""))
                    continue    # the user's own shortcut: keep its controller config
                exe_raw = _fields.get("exe", "")
                if not exe_raw:
                    continue
                exe_name = os.path.basename(exe_raw.strip('"')).lower()
                canonical = OWN_EXE_MAP.get(exe_name)
                if canonical:
                    # Use exe_raw (with quotes) for appid calc to match Steam
                    appid = calc_shortcut_appid(exe_raw, canonical)
                    all_appids.add(appid)
        except Exception:
            pass

# This branch's Offline launcher shortcut (shortcut.create_launcher_shortcut
# gives it a layout in Steam Controller Configs/<uid>/config/<appid>/, with
# the .deckops-owned marker). Same appids as the artwork step above.
_install = (os.environ.get("DECKOPS_INSTALL_DIR")
            or os.path.join(os.path.expanduser("~"), "DeckOps-Nightly"))
for _exe in (os.path.join(_install, "assets", "LAN", "launcher_offline.sh"),
             os.path.join(_install, "assets", "LAN", "DeckOps_Offline.exe"),
             os.path.join(_install, ".venv", "bin", "python3")):
    for _title in ("DeckOps: Plutonium Offline", "DeckOps: Plutonium Launcher"):
        all_appids.add(calc_shortcut_appid(f'"{_exe}"', _title))

# Build list of all keys to remove from configset files (appids + named keys)
all_configset_keys = set(all_appids)
for appid in MANAGED_STEAM_APPIDS:
    for named_key in APPID_NAMED_KEYS.get(appid, []):
        all_configset_keys.add(named_key)

# Shortcut title keys (Game Mode reads these, not the shortcut appid).
# Must match steam_common.shortcut_title_key and the shortcut.py titles.
SHORTCUT_TITLES = (set(OWN_EXE_MAP.values()) | {i["name"] for i in SHORTCUTS.values()} | {
    "Call of Duty: Ghosts - Multiplayer", "Call of Duty: Ghosts - Singleplayer",
    "Call of Duty: Advanced Warfare - Multiplayer", "Call of Duty: Advanced Warfare - Singleplayer",
    "DeckOps: Plutonium Offline",
})
for title in sorted(SHORTCUT_TITLES & user_titles):
    print(f"  kept controller config for \"{title}\" (a shortcut DeckOps did not create)")
SHORTCUT_TITLES -= user_titles
for title in SHORTCUT_TITLES:
    all_configset_keys.add(re.sub(r'[/\\?%*:|"<>.]', "", title.lower()))

# One file that cannot be read or removed is reported and the rest is still
# cleaned; the step then exits 4 so the uninstaller reports warnings.
partial = []

def warn_partial(msg):
    partial.append(msg)
    print(f"  WARNING: {msg}")

def guarded(op, path):
    try:
        op(path)
    except OSError as ex:
        warn_partial(f"could not remove {path}: {ex}")

def user_backups(path):
    """controller_profiles.install_layout keeps a layout the player changed as
    <path>.deckops-user-<time> before replacing it. Newest first."""
    folder, base = os.path.split(path)
    found = []
    for n in os.listdir(folder):
        stamp = n[len(base) + len(".deckops-user-"):]
        if n.startswith(base + ".deckops-user-") and stamp.isdigit():
            found.append((int(stamp), os.path.join(folder, n)))
    return [p for _, p in sorted(found, reverse=True)]

def clean_canonical(uid, path):
    old = path + ".deckops-original"
    marker = path + ".deckops-owned"
    if os.path.isfile(marker):
        with open(marker, "r", encoding="ascii") as f:
            expected = f.read().strip()
        with open(path, "rb") as f:
            actual = hashlib.sha256(f.read()).hexdigest()
        backups = user_backups(path)
        if expected == actual:
            if backups:
                # The player's own last version of this layout
                os.replace(backups[0], path)
                print(f"  uid {uid}: restored your changed layout {path}")
                backups = backups[1:]
            elif os.path.isfile(old):
                os.replace(old, path)
            else:
                os.remove(path)
        os.remove(marker)
        for b in backups + ([old] if os.path.isfile(old) else []):
            print(f"  uid {uid}: kept your earlier layout {b}")
    elif os.path.isfile(old):
        # Legacy build: this backup predates the owned-file marker.
        # Keep both rather than guess which one is the player's.
        print(f"  uid {uid}: kept {path} and its original backup")
    else:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                header = f.read(2048)
            if '"title"' in header and '"DeckOps -' in header:
                os.remove(path)
        except OSError:
            pass

# Get Deck serial for serial-specific configset cleanup
deck_serial = get_deck_serial()
if deck_serial:
    print(f"  Deck serial: {deck_serial}")

for uid in os.listdir(USERDATA):
    if not uid.isdigit() or int(uid) < 10000:
        continue
    
    # Never remove an entire appid directory: it may contain the player's
    # personal layouts (including ones saved before DeckOps was installed).
    configs_root = os.path.join(USERDATA, uid, "241100", "remote", "controller_config")
    if os.path.isdir(configs_root):
        for appid in all_appids:
            appid_dir = os.path.join(configs_root, appid)
            if not os.path.isdir(appid_dir):
                continue
            try:
                for name in os.listdir(appid_dir):
                    if re.fullmatch(r'controller_[a-z0-9_]+_deckops[a-z0-9_]*\.vdf', name):
                        guarded(os.remove, os.path.join(appid_dir, name))
                if not os.listdir(appid_dir):
                    guarded(os.rmdir, appid_dir)
            except OSError as ex:
                warn_partial(f"uid {uid}: could not clean {appid_dir}: {ex}")

    # Path 2: Steam Controller Configs/<uid>/config/<appid>/ (used by shortcut.py)
    steam_cfg_root = os.path.join(
        STEAM_DIR, "steamapps", "common",
        "Steam Controller Configs", uid, "config"
    )
    if os.path.isdir(steam_cfg_root):
        for appid in all_appids:
            appid_dir = os.path.join(steam_cfg_root, appid)
            if not os.path.isdir(appid_dir):
                continue
            try:
                names = os.listdir(appid_dir)
            except OSError as ex:
                warn_partial(f"uid {uid}: could not read {appid_dir}: {ex}")
                continue
            for name in names:
                path = os.path.join(appid_dir, name)
                if re.fullmatch(r'controller_[a-z0-9_]+_deckops[a-z0-9_]*\.vdf', name):
                    guarded(os.remove, path)
                    continue
                # Canonical controller_<type>.vdf is a Steam layout fallback.
                # Only restore/delete it if it still matches what DeckOps put
                # there. Do not remove a layout edited since the last apply.
                if not re.fullmatch(r'controller_[a-z0-9_]+\.vdf', name):
                    continue
                try:
                    clean_canonical(uid, path)
                except (OSError, UnicodeDecodeError) as ex:
                    warn_partial(f"uid {uid}: could not clean {path}: {ex}")
            try:
                if not os.listdir(appid_dir):
                    os.rmdir(appid_dir)
            except OSError as ex:
                warn_partial(f"uid {uid}: could not remove {appid_dir}: {ex}")

        # Clean configset files (neptune + serial-specific + all external types)
        configsets_to_clean = [
            "configset_controller_neptune.vdf",
            "configset_controller_steamos_handheld.vdf",
            "configset_controller_ps5.vdf",
            "configset_controller_ps4.vdf",
            "configset_controller_ps5_edge.vdf",
            "configset_controller_xbox360.vdf",
            "configset_controller_xboxone.vdf",
            "configset_controller_xboxelite.vdf",
            "configset_controller_generic.vdf",
            "configset_controller_triton.vdf",
        ]
        if deck_serial:
            configsets_to_clean.append(f"configset_{deck_serial}.vdf")
        
        for configset in configsets_to_clean:
            configset_path = os.path.join(steam_cfg_root, configset)
            if clean_configset(configset_path, all_configset_keys):
                print(f"  uid {uid}: cleaned {configset}")

if partial:
    exit(4)
PYEOF
_ctrl_rc=$?
if [ "$_ctrl_rc" -eq 4 ]; then
    warn "Some controller files could not be cleaned (see above)."
    FAILED=1
elif [ "$_ctrl_rc" -ne 0 ]; then
    warn "Steam controller cleanup failed; install kept for retry."; exit 1
else
    success "Per-game controller configs removed."
fi
echo ""

echo ""

# ── LCD Plutonium / Heroic cleanup ───────────────────────────────────────────
# Catches LCD-specific residue: wrapper scripts, Steam shortcuts pointing at
# LCD wrappers or the Heroic native flatpak pattern, LCD-specific
# shadercache/artwork keyed on LCD appids, and residual Plutonium data dirs.
# Heroic sideload entries, GamesConfig, staged plutonium.exe, and Heroic
# prefix cleanup are handled earlier in this script.

# ── Scan shortcuts.vdf for LCD shortcut appids (old wrapper + new flatpak) ───

info "Scanning for DeckOps LCD shortcut appids..."

LCD_APPIDS_FILE="$(mktemp)" || { LAST_WARN="Could not create a temporary file."; exit 1; }

if [ -n "$STEAM_ROOT" ] && [ -d "$STEAM_ROOT/userdata" ]; then
python3 - "$STEAM_ROOT" "$LCD_APPIDS_FILE" <<'PYEOF'
import os, re, sys, binascii
import deckops_vdf

steam_root = sys.argv[1]
out_path   = sys.argv[2]
userdata   = os.path.join(steam_root, "userdata")

# DeckOps' own Heroic shortcuts launch a sideload entry whose app name starts with
# "do_" (steam_common.heroic_app_name), as heroic://launch?appName=do_...&runner=sideload
# or heroic://launch/sideload/do_.... Matching any heroic:// URL also caught the
# user's own Heroic shortcuts (which use Heroic's own ids) and removed them.
DECKOPS_HEROIC_URL = re.compile(r"heroic://launch[^\s\"']*?(?:appName=|/)do_[A-Za-z0-9_-]+")

def calc_shortcut_appid(exe_path, name):
    key = (exe_path + name).encode("utf-8")
    crc = binascii.crc32(key) & 0xFFFFFFFF
    return str((crc | 0x80000000) & 0xFFFFFFFF)

def shortcuts_vdfs(uid):
    """The pre-removal snapshot (taken before remove_steam_shortcuts, maybe by an
    earlier interrupted run) and the live file, whichever exist."""
    paths = []
    if os.environ.get("SHORTCUTS_SNAPSHOT"):
        paths.append(os.path.join(os.environ["SHORTCUTS_SNAPSHOT"], uid + ".vdf"))
    paths.append(os.path.join(userdata, uid, "config", "shortcuts.vdf"))
    return [p for p in paths if os.path.exists(p)]

found = set()
if os.path.isdir(userdata):
    for uid in os.listdir(userdata):
        if not uid.isdigit() or int(uid) < 10000:
            continue
        for vdf in shortcuts_vdfs(uid):
            try:
                with open(vdf, "rb") as f:
                    data = f.read()
            except Exception:
                continue

            if not deckops_vdf.readable(data):
                raise ValueError(f"uid {uid}: invalid shortcuts file {vdf}")
            for fields, _mine in deckops_vdf.entries(data):
                name = fields.get("appname", "")
                exe = fields.get("exe", "")
                lo = fields.get("launchoptions", "")
                if not isinstance(name, str) or not isinstance(exe, str) or not isinstance(lo, str):
                    continue
                clean = exe.strip('"')
                if (("/lcd_wrappers/plut_" in clean and clean.endswith(".sh")) or
                    (clean in ("flatpak", "/usr/bin/flatpak") and DECKOPS_HEROIC_URL.search(lo))):
                    found.add(calc_shortcut_appid(exe, name))

with open(out_path, "w") as f:
    for appid in sorted(found):
        f.write(appid + "\n")

print(f"  Found {len(found)} DeckOps LCD shortcut appid(s)")
PYEOF
    [ $? -eq 0 ] || { warn "LCD shortcut scan failed; install kept for retry."; exit 1; }
fi

LCD_APPID_COUNT=$(wc -l <"$LCD_APPIDS_FILE" 2>/dev/null || echo 0)
if [ "$LCD_APPID_COUNT" -gt 0 ]; then
    success "Found $LCD_APPID_COUNT DeckOps LCD shortcut appid(s)."
else
    skip "No DeckOps LCD shortcut appids found."
fi
echo ""

# ── Remove stale shadercache and grid artwork for LCD appids ─────────────────

if [ -n "$STEAM_ROOT" ] && [ -s "$LCD_APPIDS_FILE" ]; then
    info "Removing LCD shadercache and grid artwork..."
    sc_count=0
    grid_count=0
    while IFS= read -r appid; do
        [[ "$appid" =~ ^[0-9]+$ ]] || continue
        sc_dir="$STEAM_ROOT/steamapps/shadercache/$appid"
        if [ -d "$sc_dir" ]; then
            rm -rf "$sc_dir" 2>/dev/null && sc_count=$((sc_count + 1))
        fi
        for uid_dir in "$STEAM_ROOT/userdata"/*/config/grid; do
            [ -d "$uid_dir" ] || continue
            shopt -s nullglob
            for f in "$uid_dir/${appid}"*.{png,jpg,jpeg,webp,ico}; do
                # Exactly this appid, like the artwork pass's (?!\d): a bare
                # "${appid}*" also matched a longer appid that starts with it
                _rest="${f##*/}"
                _rest="${_rest#"$appid"}"
                [[ "$_rest" == [0-9]* ]] && continue
                if [ -f "$f" ]; then
                    rm -f "$f" 2>/dev/null && grid_count=$((grid_count + 1))
                fi
            done
            shopt -u nullglob
        done
    done <"$LCD_APPIDS_FILE"
    if [ "$sc_count" -gt 0 ]; then
        success "Removed $sc_count LCD shadercache dir(s)."
    else
        skip "No LCD shadercache dirs."
    fi
    if [ "$grid_count" -gt 0 ]; then
        success "Removed $grid_count LCD grid artwork file(s)."
    else
        skip "No LCD grid artwork."
    fi
else
    skip "No LCD appids for shadercache/grid cleanup."
fi
echo ""

# ── Remove LCD Steam shortcuts from shortcuts.vdf ────────────────────────────

if [ -n "$STEAM_ROOT" ] && [ -d "$STEAM_ROOT/userdata" ]; then
    info "Removing DeckOps LCD shortcuts from Steam..."
python3 - "$STEAM_ROOT" <<'PYEOF'
import os, re, sys

steam_root = sys.argv[1]
userdata   = os.path.join(steam_root, "userdata")

if not os.path.isdir(userdata):
    sys.exit(0)

# DeckOps' own Heroic shortcuts launch a sideload entry whose app name starts with
# "do_" (steam_common.heroic_app_name), as heroic://launch?appName=do_...&runner=sideload
# or heroic://launch/sideload/do_.... Matching any heroic:// URL also caught the
# user's own Heroic shortcuts (which use Heroic's own ids) and removed them.
DECKOPS_HEROIC_URL = re.compile(r"heroic://launch[^\s\"']*?(?:appName=|/)do_[A-Za-z0-9_-]+")


import deckops_vdf


removed_total = 0
for uid in os.listdir(userdata):
    if not uid.isdigit() or int(uid) < 10000:
        continue
    vdf = os.path.join(userdata, uid, "config", "shortcuts.vdf")
    if not os.path.exists(vdf):
        continue
    try:
        with open(vdf, "rb") as f:
            data = f.read()
    except Exception:
        continue

    header = b'\x00shortcuts\x00'
    entries = deckops_vdf.split_entries(data[len(header):]) if data.startswith(header) else None
    if entries is None or any(deckops_vdf.entry_fields(part) is None for part in entries):
        raise ValueError(f"uid {uid}: invalid shortcuts.vdf; install kept for retry")

    kept = []
    removed_here = 0
    for part in entries:
        fields = deckops_vdf.entry_fields(part)
        exe_raw = fields.get("exe", "")
        if isinstance(exe_raw, str) and exe_raw:
            exe = exe_raw.strip('"')

            # Pattern 1: old wrapper scripts
            if "/lcd_wrappers/plut_" in exe and exe.endswith(".sh"):
                removed_here += 1
                continue

            # Pattern 2: old Heroic native (Exe=flatpak, LaunchOptions launch a do_ entry)
            if exe in ("flatpak", "/usr/bin/flatpak"):
                lo = fields.get("launchoptions", "")
                if isinstance(lo, str) and DECKOPS_HEROIC_URL.search(lo):
                    removed_here += 1
                    continue

        kept.append(part)

    if removed_here == 0:
        continue

    # Reindex remaining entries
    new_parts = [deckops_vdf.reindex(part, idx) for idx, part in enumerate(kept)]
    new_data = header + b''.join(new_parts) + b'\x08\x08'
    if not deckops_vdf.readable(new_data):
        raise ValueError(f"uid {uid}: rebuilt shortcuts.vdf failed validation")

    # Backup before writing
    bak = vdf + ".deckops_uninstall.bak"
    if not os.path.exists(bak):
        with open(bak, "wb") as f:
            f.write(data)

    deckops_vdf.write_file(vdf, new_data)
    removed_total += removed_here
    print(f"  uid {uid}: removed {removed_here} LCD shortcut(s)")

if removed_total > 0:
    print(f"  Total: {removed_total} LCD shortcut(s) removed")
else:
    print("  No DeckOps LCD shortcuts to remove")
PYEOF
    [ $? -eq 0 ] || { warn "LCD shortcut cleanup failed; install kept for retry."; exit 1; }
    success "LCD shortcut cleanup done."
fi
echo ""

# ── Remove LCD wrapper dir (safety catch) ────────────────────────────────────
# The main DeckOps dir removal at the end (rm -rf ~/.local/share/deckops)
# also catches this dir. Removing it here keeps LCD cleanup in one place in
# case that final removal fails or is skipped.

info "Removing DeckOps LCD wrapper directory..."
WRAPPER_DIR="$HOME/.local/share/deckops/lcd_wrappers"
if [ -d "$WRAPPER_DIR" ]; then
    rm -rf "$WRAPPER_DIR" && success "Removed $WRAPPER_DIR"
else
    skip "Wrapper dir not present."
fi
echo ""

# ── Unowned Plutonium data ────────────────────────────────────────────────────
# ~/.config/Plutonium, ~/.cache/Plutonium and /tmp/plutonium* are generic
# locations. Their names alone cannot prove DeckOps created them; sweeping
# them could erase a standalone Plutonium install or somebody else's session.
info "Leaving unowned Plutonium settings and cache untouched."

# Clean up temp file
rm -f "$LCD_APPIDS_FILE" 2>/dev/null

echo ""

# ── Partial downloads ─────────────────────────────────────────────────────────
# net.download() writes to <dest>.part and keeps the file on failure so a
# retry can resume it. An abandoned install leaves those behind.
info "Removing leftover partial downloads..."

part_hits=0
sweep_parts() {
    local dir="$1"
    [ -n "$dir" ] && [ -d "$dir" ] || return 0
    local f
    while IFS= read -r -d '' f; do
        rm -f "$f" && part_hits=$((part_hits + 1))
    done < <(find "$dir" -maxdepth 5 -type f \( -name '*.part' -o -name '*.part.meta' \) -print0 2>/dev/null)
}

# Game directories can contain another downloader's *.part files. Without an
# ownership marker, deleting them would discard the user's unrelated download.
sweep_parts "$HOME/.local/share/deckops"
sweep_parts "$HOME/Games/Heroic/deckops_plutonium"

if [ "$part_hits" -eq 0 ]; then
    skip "No partial downloads found."
else
    success "Removed $part_hits partial download(s)"
fi

echo ""

# ── Decky plugin ──────────────────────────────────────────────────────────────
info "Removing DeckOps Decky plugin..."

DECKY_PLUGIN_DIR="$HOME/homebrew/plugins/DeckOps"

if [ -d "$DECKY_PLUGIN_DIR" ] || [ -L "$DECKY_PLUGIN_DIR" ]; then
    # sudo -n: never stop for a password prompt (a Deck has no password by
    # default). Validate every ancestor before a root rm can follow a link.
    if ! plain_path "$HOME/homebrew" || ! plain_path "$HOME/homebrew/plugins" \
            || ! plain_path "$DECKY_PLUGIN_DIR"; then
        warn "Refusing to remove the Decky plugin through a redirected path: $DECKY_PLUGIN_DIR"
        FAILED=1
    else
    sudo -n systemctl stop plugin_loader 2>/dev/null
    rm -rf "$DECKY_PLUGIN_DIR" 2>/dev/null || sudo -n rm -rf "$DECKY_PLUGIN_DIR" 2>/dev/null
    if [ -d "$DECKY_PLUGIN_DIR" ]; then
        warn "Could not remove the Decky plugin (needs root). Remove it with:"
        warn "  sudo rm -rf \"$DECKY_PLUGIN_DIR\""
        FAILED=1
    else
        success "Decky plugin removed."
    fi
    sudo -n systemctl start plugin_loader 2>/dev/null
    fi
else
    skip "Decky plugin not installed."
fi

echo ""

SHORTCUTS=(
    "$HOME/.local/share/applications/${XDG_ID}.desktop"
    "$HOME/Desktop/${INSTALL_DIR_NAME}.desktop"
)
# Never infer ownership of the sibling's desktop entries from a missing or
# incomplete install directory.

for s in "${SHORTCUTS[@]}"; do
    rm_path "$s" "$s"
done

command -v update-desktop-database &>/dev/null && \
    update-desktop-database "$HOME/.local/share/applications" 2>/dev/null && \
    success "Desktop database refreshed" || true
echo ""

# Last on purpose: if any step above fails, DeckOps and its config are
# still on disk and the uninstaller can simply be run again.
info "Stopping any leftover DeckOps audio..."
# Stop only the music process started by a legacy DeckOps install.
# A plain "mpv" match also killed the user's own players.
pkill -f "mpv.*$INSTALL_DIR/assets/music" 2>/dev/null && success "mpv stopped" || skip "No audio process found"
# Offline Mode's local bot servers run as systemd user units from ~/.local/share/deckops
systemctl --user stop 'deckops-lan-*' 2>/dev/null && success "Offline servers stopped" || skip "No offline server running"
echo ""

# ── Shared Wine DLLs ──────────────────────────────────────────────────────────
# ge_proton.ensure_all_prefix_deps gives every game prefix but the first a
# pfx/drive_c/windows/system32 and syswow64 that are links into
# ~/.local/share/deckops/shared_dlls (ge_proton._clone_with_symlinks). Removing
# that folder below would leave those games with no Windows system folder, so
# each such link becomes a real copy first. Prefixes themselves are never
# removed. If any copy fails, shared_dlls is kept.
KEEP_SHARED_DLLS=""
SHARED_DLL_DIR="$HOME/.local/share/deckops/shared_dlls"
if [ -z "$KEEP_OTHER" ] && [ -d "$SHARED_DLL_DIR" ]; then
    info "Giving game prefixes their own copy of the shared Wine DLLs..."
    python3 - "$SHARED_DLL_DIR" "${COMPAT_DIRS[@]}" <<'PYEOF'
# Mirrors ge_proton._links_to_shared / _clone_with_symlinks (src/ is gone by now)
import glob, os, shutil, sys

shared = os.path.realpath(sys.argv[1])
roots = list(sys.argv[2:])
# COMPAT_DIRS is only built when a Steam root was found and only globs the
# deck user's cards, so the usual locations are scanned too (seen dedupes).
_home = os.path.expanduser("~")
for extra in ([os.path.join(_home, p, "steamapps", "compatdata") for p in (
                  ".local/share/Steam", ".steam/steam", ".steam/root",
                  ".var/app/com.valvesoftware.Steam/.local/share/Steam",
                  ".var/app/com.valvesoftware.Steam/data/Steam",
                  "snap/steam/common/.local/share/Steam")]
              + glob.glob("/run/media/*/*/steamapps/compatdata")
              + glob.glob("/run/media/*/*/SteamLibrary/steamapps/compatdata")
              + [os.path.join(_home, "Games", "Heroic", "Prefixes")]):
    if os.path.isdir(extra) and extra not in roots:
        roots.append(extra)
failed = done = 0
seen = set()

def inside_shared(path):
    real = os.path.realpath(path)
    return real == shared or real.startswith(shared + os.sep)

def materialize(link):
    """Replace the link with a real copy of the folder it points at. Links
    inside it (Proton's links into its own files) stay links; one that points
    back into shared_dlls is copied, as that folder is about to go."""
    tmp = link + ".deckops-copy"
    if os.path.lexists(tmp):
        shutil.rmtree(tmp)
    shutil.copytree(os.path.realpath(link), tmp, symlinks=True)
    for top, dirs, files in os.walk(tmp):
        for n in dirs + files:
            p = os.path.join(top, n)
            if os.path.islink(p) and inside_shared(p):
                target = os.path.realpath(p)
                os.remove(p)
                if os.path.isdir(target):
                    shutil.copytree(target, p, symlinks=True)
                else:
                    shutil.copy2(target, p)
    target = os.readlink(link)
    os.remove(link)
    try:
        os.rename(tmp, link)
    except OSError:
        os.symlink(target, link)      # put the link back rather than lose the folder
        raise

for root in roots:
    try:
        names = sorted(os.listdir(root))
    except OSError:
        continue
    for name in names:
        windows = os.path.join(root, name, "pfx", "drive_c", "windows")
        for d in ("system32", "syswow64"):
            link = os.path.join(windows, d)
            if not os.path.islink(link) or not inside_shared(link):
                continue
            key = os.path.realpath(windows)
            if (key, d) in seen:
                continue
            seen.add((key, d))
            try:
                materialize(link)
                done += 1
                print(f"  {name}: {d} is now a real folder")
            except (OSError, shutil.Error) as ex:
                failed += 1
                tmp = link + ".deckops-copy"
                shutil.rmtree(tmp, ignore_errors=True)
                print(f"  {name}: could not copy {d} ({ex})")

print(f"  {done} shared DLL link(s) replaced")
sys.exit(2 if failed else 0)
PYEOF
    if [ $? -ne 0 ]; then
        KEEP_SHARED_DLLS=1
        FAILED=1
        warn "Some game prefixes still use $SHARED_DLL_DIR; it was kept so those games keep working."
    else
        success "Game prefixes no longer depend on DeckOps' shared DLLs."
    fi
    echo ""
fi

# ── Offline scripts in own-copy game folders ──────────────────────────────────
# plutonium._write_offline_wrapper writes e.g. t6plut_lan_mp.sh next to the
# game files, also in folders outside any Steam library (own copies), which the
# Steam library sweep above never sees. deckops.json records each one as
# lan_wrapper_path. Only files DeckOps wrote go: a bash script with its header.
if [ -z "$KEEP_OTHER" ] && [ -f "$INSTALL_DIR/deckops.json" ]; then
    info "Removing DeckOps offline scripts from game folders..."
    python3 - "$INSTALL_DIR/deckops.json" <<'PYEOF'
import json, os, sys

# Online wrappers (plutonium._write_oled_own_wrapper) carry no header; they are
# DeckOps' when named like one of its wrapper exes and starting Plutonium.
WRAPPER_NAMES = {f"{g}plut{m}{s}.exe" for g in ("t4", "t5", "t6", "iw5")
                 for m in ("sp", "mp", "zm", "ds") for s in ("", "_lan")}

def ours(path, offline_only):
    try:
        with open(path, "rb") as f:
            head = f.read(65536)
    except OSError:
        return False
    if not head.startswith(b"#!/bin/bash"):
        return False
    if b"\n# DeckOps offline " in head:
        return True
    return (not offline_only and os.path.basename(path).lower() in WRAPPER_NAMES
            and b"plutonium://play/" in head)

try:
    with open(sys.argv[1], encoding="utf-8") as f:
        setup = json.load(f).get("setup_games") or {}
except (OSError, ValueError, AttributeError) as ex:
    print(f"  deckops.json unreadable ({ex}); offline scripts left in place")
    sys.exit(2)
removed = failed = 0
for key, entry in (setup.items() if isinstance(setup, dict) else ()):
    if not isinstance(entry, dict):
        continue
    for field, offline_only in (("lan_wrapper_path", True), ("wrapper_path", False)):
        path = entry.get(field)
        if not isinstance(path, str) or not path or not os.path.isfile(path) or not ours(path, offline_only):
            continue
        try:
            os.remove(path)
            removed += 1
            print(f"  Removed {path}")
        except OSError as ex:
            failed += 1
            print(f"  Could not remove {path}: {ex}")
if not removed:
    print("  No DeckOps offline scripts found.")
sys.exit(2 if failed else 0)
PYEOF
    [ $? -eq 0 ] || { warn "Some DeckOps scripts in game folders were left in place."; FAILED=1; }
    echo ""
fi

# A partial cleanup may leave Steam or a game pointing into this install.
# Keep both the uninstaller and its applied-edit ledger for a safe retry.
if [ "$FAILED" -ne 0 ]; then
    warn "Cleanup is incomplete. DeckOps and its settings were kept for a retry; fix the errors above, then uninstall again."
    exit 2
fi
info "Removing DeckOps install directory and config..."

DECKOPS_DIRS=()
[ "$XDG_ID" != "deckops" ] && DECKOPS_DIRS+=("$HOME/.local/share/$XDG_ID")
if [ -n "$KEEP_OTHER" ]; then
    # Shared with the other branch: Plutonium prefix, Offline Mode, save backups
    skip "$HOME/.local/share/deckops -- kept, $OTHER_TITLE still uses it"
    skip "$OTHER_DIR and $HOME/.config/$OTHER_XDG_ID -- kept ($OTHER_TITLE is installed)"
else
    # A missing sibling executable does not authorize deleting its config or
    # data. Only this branch's paths and explicitly shared DeckOps data go.
    DECKOPS_DIRS+=("$HOME/.local/share/deckops")
fi

# Remove the install and then this branch's config last: the executable and
# applied-edit ledger remain available if cleaning shared data fails.
DECKOPS_DIRS+=("$INSTALL_DIR" "$HOME/.config/$XDG_ID")

for d in "${DECKOPS_DIRS[@]}"; do
    # save_backup.py writes here; keep it so a reinstall can restore saves.
    # shared_dlls stays when a game prefix could not get its own copy.
    keep=()
    [ -d "$d/save_backup" ] && keep+=(save_backup)
    [ -n "$KEEP_SHARED_DLLS" ] && [ "$d" = "$HOME/.local/share/deckops" ] \
        && [ -d "$d/shared_dlls" ] && keep+=(shared_dlls)
    if [ "${#keep[@]}" -gt 0 ]; then
        find_args=()
        for k in "${keep[@]}"; do find_args+=(! -name "$k"); done
        if find "$d" -mindepth 1 -maxdepth 1 "${find_args[@]}" -exec rm -rf {} +; then
            success "Removed $d (kept ${keep[*]})"
        else
            warn "Failed to clean $d"
            FAILED=1
            break
        fi
    elif [ -d "$d" ]; then
        if rm -rf "$d"; then
            success "Removed $d"
        else
            warn "Failed to remove $d"
            FAILED=1
            break
        fi
    else
        skip "$d -- not found"
    fi
done
echo ""
if [ "$FAILED" -ne 0 ]; then
    warn "Could not remove every DeckOps directory. Remaining files were kept for a retry."
    exit 2
fi

if [ "$FAILED" -ne 0 ]; then
    echo -e "${YELLOW}${BOLD}  DeckOps uninstalled with warnings -- see above.${CLEAR}"
    echo "  Fix what the warnings mention, or run the uninstaller again."
else
    echo -e "${GREEN}${BOLD}  DeckOps fully uninstalled.${CLEAR}"
fi
echo ""
# Only claims what is true: with a failed step, "All ... removed" was printed
# right under the warnings about what was not removed.
echo "  Unrelated Plutonium data and backed-up saves were kept."
if [ "$FAILED" -eq 0 ]; then
    if [ "$COD4_NEEDS_VERIFY" = "1" ]; then
        echo "  Your Steam games are untouched, except Call of Duty 4 needs a file check (see below)."
    else
        echo "  Your Steam games are untouched."
    fi
    echo "  All LCD HGL state and shortcuts removed."
    if [ -n "$IW4X_DLC_KEPT" ]; then
        echo "  All IW3SP-MOD and IW4x client files removed (IW4x DLC maps kept, as you chose)."
    else
        echo "  All IW3SP-MOD and IW4x client files removed."
    fi
    echo "  All DeckOps controller templates and profiles removed."
elif [ -n "$IW4X_DLC_KEPT" ]; then
    echo "  IW4x DLC maps were kept, as you chose."
fi
echo ""

COD4_VERIFY_TEXT=""
if [ "$COD4_NEEDS_VERIFY" = "1" ]; then
    warn "Call of Duty 4 needs a file check to restore its original exe/DLL:"
    warn "  Steam > Call of Duty 4 > Properties > Installed Files > Verify integrity"
    echo ""
    COD4_VERIFY_TEXT="\n\nCall of Duty 4: in Steam, open Properties > Installed Files > Verify integrity of game files to restore its original files."
fi

info "Uninstall complete."
echo ""

DONE_TEXT="DeckOps uninstalled."
[ "$FAILED" -eq 0 ] || DONE_TEXT="DeckOps uninstalled with warnings. Some items could not be removed; see the terminal output."

# Show summary dialog in background while countdown runs in terminal
zenity --info \
    --title="$APP_TITLE Uninstaller" \
    --text="${DONE_TEXT}\n\nYour Steam games, unrelated Plutonium data and backed-up saves were kept.\nDeckOps-managed game files, shortcuts and controller profiles were cleaned where identifiable.${COD4_VERIFY_TEXT}\n\nPlease restart Steam for changes to take effect." \
    --timeout=12 \
    2>/dev/null &

for i in 10 9 8 7 6 5 4 3 2 1; do
    printf "\r  Closing in %d seconds... " "$i"
    sleep 1
done
echo ""
