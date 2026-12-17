import os
import re
import glob

# Paths where Steam is commonly installed on Linux
STEAM_PATHS = [
    os.path.expanduser("~/.local/share/Steam"),
    os.path.expanduser("~/.steam/steam"),
    os.path.expanduser("~/.steam/root"),
    os.path.expanduser("~/.steam/debian-installation"),
    # Steam from Flatpak. Nothing else looks here, so a Flatpak-only install
    # was invisible: no games detected, no Steam root at all.
    os.path.expanduser("~/.var/app/com.valvesoftware.Steam/data/Steam"),
    os.path.expanduser("~/.var/app/com.valvesoftware.Steam/.local/share/Steam"),
    # Steam from Snap (Ubuntu and derivatives)
    os.path.expanduser("~/snap/steam/common/.local/share/Steam"),
]

# Known SD card mount point patterns: /run/media/<user>/<label>. The user is "deck" on
# a Steam Deck but anything on Bazzite, CachyOS and other desktops, so it is a wildcard.
SD_CARD_PATTERNS = [
    "/run/media/*/*/SteamLibrary",
    "/run/media/*/*",
    "/run/media/mmcblk0p1/SteamLibrary",
    "/run/media/mmcblk0p1",
]

# Maps game key to metadata for each supported title.
#
# Most games use a mod client (cod4x, iw4x, plutonium) and have a protocol
# URL that the wrapper script launches. Games with protocol "steam" are
# vanilla Steam titles with no mod client. They're tracked here so DeckOps
# can detect them, apply display configs, assign controller profiles, and
# show them on the right cards in the UI. They don't get a wrapper script
# or any exe replacement.

GAMES = {
    "t4sp":  {
        "name": "Call of Duty: World at War",
        "order": 2,
        "appid": "10090",
        "exe": "CoDWaW.exe",
        "protocol": "plutonium://play/t4sp",
    },
    "t4mp":  {
        "name": "Call of Duty: World at War - Multiplayer",
        "order": 2,
        "appid": "10090",
        "exe": "CoDWaWmp.exe",
        "protocol": "plutonium://play/t4mp",
    },
    "t5sp":  {
        "name": "Call of Duty: Black Ops",
        "order": 4,
        "appid": "42700",
        "exe": "BlackOps.exe",
        "protocol": "plutonium://play/t5sp",
    },
    "t5mp":  {
        "name": "Call of Duty: Black Ops - Multiplayer",
        "order": 4,
        "appid": "42710",
        "exe": "BlackOpsMP.exe",
        "protocol": "plutonium://play/t5mp",
    },
    "t6mp":  {
        "name": "Call of Duty: Black Ops II - Multiplayer",
        "order": 6,
        "appid": "202990",
        "exe": "t6mp.exe",
        "protocol": "plutonium://play/t6mp",
    },
    "t6zm":  {
        "name": "Call of Duty: Black Ops II - Zombies",
        "order": 6,
        "appid": "212910",
        "exe": "t6zm.exe",
        "protocol": "plutonium://play/t6zm",
    },
    "t6sp":  {
        "name": "Call of Duty: Black Ops II - Singleplayer",
        "order": 6,
        "appid": "202970",
        "exe": "t6sp.exe",
        "protocol": "t6sp_mod",
    },
    "iw5mp": {
        "name": "Call of Duty: Modern Warfare 3 (2011) - Multiplayer",
        "order": 5,
        "appid": "42690",
        "exe": "iw5mp.exe",
        "protocol": "plutonium://play/iw5mp",
    },
    "iw5sp": {
        "name": "Call of Duty: Modern Warfare 3 (2011) - Singleplayer",
        "order": 5,
        "appid": "42680",
        "exe": "iw5sp.exe",
        "protocol": "steam",
    },
    "iw5mp_ds": {
        "name": "Call of Duty: Modern Warfare 3 - Dedicated Server",
        "order": 5,
        "appid": "42750",
        "exe": "iw5mp_server.exe",
        "protocol": "plutonium://play/iw5mp",
    },
    "iw4mp": {
        "name": "Call of Duty: Modern Warfare 2 (2009) - Multiplayer",
        "order": 3,
        "appid": "10190",
        "exe": "iw4mp.exe",
        "protocol": "iw4x",
    },
    "iw4sp": {
        "name": "Call of Duty: Modern Warfare 2 (2009) - Singleplayer",
        "order": 3,
        "appid": "10180",
        "exe": "iw4sp.exe",
        "protocol": "steam",
    },
    "cod4mp": {
        "name": "Call of Duty 4: Modern Warfare (2007) - Multiplayer",
        "order": 1,
        "appid": "7940",
        "exe": "iw3mp.exe",
        "protocol": "cod4r",
    },
    "cod4sp": {
        "name": "Call of Duty 4: Modern Warfare (2007) - Singleplayer",
        "order": 1,
        "appid": "7940",
        "exe": "iw3sp.exe",
        "protocol": "iw3sp",
    },
}


def get_exe_size(exe_path):
    if os.path.exists(exe_path):
        return os.path.getsize(exe_path)
    return None


def find_steam_root():
    for path in STEAM_PATHS:
        if os.path.isdir(os.path.join(path, "steamapps")):
            return path
    return None


def _read_text(path):
    """File contents, or "" when it is missing or unreadable (a libraryfolders.vdf
    that can't be read must not abort game detection)."""
    try:
        with open(path, "r", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _all_library_dirs(steam_root):
    """
    Returns a deduplicated list of all steamapps directories to search.
    Covers:
      - The main Steam install
      - Every path listed in libraryfolders.vdf
      - SD card mount points via glob (handles any card name/label)
    """
    seen = set()
    dirs = []

    def add(path):
        path = os.path.normpath(path)
        if path not in seen:
            seen.add(path)
            dirs.append(path)

    # 1. Main Steam steamapps
    if steam_root:
        add(os.path.join(steam_root, "steamapps"))

    # 2. libraryfolders.vdf entries
    if steam_root:
        vdf_path = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
        content = _read_text(vdf_path)
        if content:
            for path in re.findall(r'"path"\s+"([^"]+)"', content):
                if not _safe_library_root(path):
                    continue
                add(os.path.join(path, "steamapps"))
                # Some SD card libraries use a SteamLibrary subfolder
                add(os.path.join(path, "SteamLibrary", "steamapps"))

    # 3. Brute-force SD card mount points — catches any card regardless of label
    for pattern in SD_CARD_PATTERNS:
        for match in glob.glob(pattern):
            if os.path.isdir(match):
                add(os.path.join(match, "steamapps"))
                add(os.path.join(match, "SteamLibrary", "steamapps"))

    return dirs


def _safe_library_root(path: str) -> bool:
    """Steam metadata must not steer detection through traversal or symlinks."""
    if not isinstance(path, str) or not path or not os.path.isabs(path):
        return False
    if any(c in path for c in ("\x00", "\n", "\r")) or ".." in path.split(os.sep):
        return False
    try:
        return os.path.realpath(path) == os.path.normpath(path)
    except OSError:
        return False


def _safe_install_name(name: str) -> bool:
    if not isinstance(name, str) or not name or name in (".", ".."):
        return False
    return not any(c in name for c in ("/", "\\", ":", "\x00", "\n", "\r"))


def parse_library_folders(steam_root):
    """
    Returns all library root dirs (not steamapps subdirs).
    Kept for backwards compatibility -- callers pass this to find_installed_games.
    """
    dirs = []
    if not steam_root:
        # With no root this used to read "steamapps/libraryfolders.vdf" from whatever
        # directory the process happened to be in
        return dirs
    dirs.append(steam_root)
    vdf_path = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
    content = _read_text(vdf_path)
    if content:
        for path in re.findall(r'"path"\s+"([^"]+)"', content):
            if _safe_library_root(path) and path not in dirs:
                dirs.append(path)
    return dirs


# appmanifest StateFlags bits (Steam's EAppState)
_STATE_FULLY_INSTALLED = 4
_STATE_UNINSTALLING = 2048


def _is_installed_state(state_flags) -> bool:
    """True if an appmanifest StateFlags value means the game is installed.

    StateFlags is a bitfield, so test the fully-installed bit instead of
    comparing to "4": an installed game with an update pending, paused or
    running has other bits set too (6, 1030, 1542, ...)."""
    try:
        flags = int(state_flags)
    except (TypeError, ValueError):
        return False
    return bool(flags & _STATE_FULLY_INSTALLED) and not flags & _STATE_UNINSTALLING


def find_installed_games(library_folders, steam_root=None):
    """
    Scans all Steam library folders and returns a dict of installed DeckOps-supported games.
    Keys are game keys (e.g. 'iw4mp'), values are game info dicts.
    """
    if steam_root is None and library_folders:
        steam_root = library_folders[0]

    all_steamapps_dirs = _all_library_dirs(steam_root)
    installed = {}

    for key, meta in GAMES.items():
        appid = meta["appid"]
        exe   = meta["exe"]

        for steamapps_dir in all_steamapps_dirs:
            acf = os.path.join(steamapps_dir, f"appmanifest_{appid}.acf")
            if not os.path.exists(acf):
                continue

            # Parse install dir name and state flags from acf
            install_name = None
            state_flags  = None
            try:
                with open(acf, "r", errors="replace") as f:
                    for line in f:
                        m = re.search(r'"installdir"\s+"([^"]+)"', line)
                        if m:
                            install_name = m.group(1)
                        m = re.search(r'"StateFlags"\s+"(\d+)"', line)
                        if m:
                            state_flags = m.group(1)
                        if install_name and state_flags:
                            break
            except OSError:
                # Unreadable or vanished manifest: look in the next library instead
                # of failing detection of every game
                continue

            if not _safe_install_name(install_name):
                continue

            # StateFlags is a bitfield. Bit 4 = fully installed; other bits ride
            # along with it (2 = update required, 512 = update paused,
            # 1024 = update started, ...), so "6" or "1030" is still an
            # installed game. Comparing to exactly "4" hid every game with a
            # pending or paused update. Skip stale/partial manifests (no bit 4)
            # and games being uninstalled (2048).
            if not _is_installed_state(state_flags):
                continue

            common_dir = os.path.realpath(os.path.join(steamapps_dir, "common"))
            install_dir = os.path.join(steamapps_dir, "common", install_name)
            try:
                resolved = os.path.realpath(install_dir)
                if resolved == common_dir or not resolved.startswith(common_dir + os.sep):
                    continue
            except OSError:
                continue
            exe_path    = os.path.join(install_dir, exe)

            if not os.path.exists(exe_path) and meta.get("exe_alt"):
                exe_path = os.path.join(install_dir, meta["exe_alt"])

            if os.path.exists(install_dir) and os.path.exists(exe_path):
                installed[key] = {
                    **meta,
                    "install_dir": install_dir,
                    "exe_path":    exe_path,
                    "exe_size":    get_exe_size(exe_path),
                }
                break

    return installed


# ── "My Own" game detection ───────────────────────────────────────────────────
# Scans common game install locations on Steam Deck for known Call of Duty
# game folders. Used when the user selects "Steam or Other" on the source
# screen, meaning they installed their games via CD, GOG, Microsoft Store, etc.
#
# Detection uses two passes:
#   1. Exact match  -- folder name matches a known Steam install name exactly
#                      (case-insensitive)
#   2. Keyword match -- folder name contains known short codes or title words
#                       checked with word boundaries so short codes like "t4"
#                       don't match unrelated folder names like "startup4"
#
# After a folder name match, a sentinel file check confirms the game identity
# and locates the actual game root (which may be a subfolder of the matched
# directory). This handles cases where users have game data nested inside
# an extra folder, or where a parent folder name matches but game files are
# one or more levels deeper.

# Exact folder name -> list of game keys.
# Based on Steam's canonical install directory names.
FOLDER_TO_KEYS = {
    "call of duty 4":                  ["cod4mp", "cod4sp"],
    "call of duty world at war":        ["t4sp",   "t4mp"],
    "call of duty modern warfare 2":    ["iw4sp",  "iw4mp"],
    "call of duty modern warfare 3":    ["iw5sp",  "iw5mp"],
    "call of duty black ops":           ["t5sp",   "t5mp"],
    "call of duty black ops ii":        ["t6sp",   "t6mp",  "t6zm"],
}

# Keyword rules checked in order when exact match fails.
# Each entry is (compiled_regex, keys_list).
# Order matters - more specific rules go first (e.g. "black ops ii" before "black ops").
#
# Word boundaries use lookaround instead of \b so underscores are treated as
# separators.  \b considers _ a word character, so "pluto_t4_full_game" would
# never match \bt4\b.  The lookarounds below match at the start/end of any
# alphanumeric token regardless of surrounding punctuation or underscores.
_WB = r'(?<![a-zA-Z0-9])'   # word-boundary start (not preceded by alnum)
_WE = r'(?![a-zA-Z0-9])'    # word-boundary end   (not followed by alnum)

_KEYWORD_RULES = [
    # BO2 - check before BO1 so "black ops ii" doesn't fall through to BO1
    (re.compile(rf'{_WB}(black\s*ops\s*(ii|2)|bo2|t6){_WE}', re.IGNORECASE), ["t6sp", "t6mp", "t6zm"]),
    # BO1
    (re.compile(rf'{_WB}(black\s*ops|bo1|t5){_WE}', re.IGNORECASE),          ["t5sp", "t5mp"]),
    # MW3 - check before MW2 so "modern warfare 3" doesn't fall through to MW2
    (re.compile(rf'{_WB}(modern\s*warfare\s*(3|iii)|mw3|iw5){_WE}', re.IGNORECASE), ["iw5sp", "iw5mp"]),
    # MW2
    (re.compile(rf'{_WB}(modern\s*warfare\s*(2|ii)|mw2|iw4){_WE}', re.IGNORECASE), ["iw4sp", "iw4mp"]),
    # CoD4 / MW1 - "modern warfare" alone (no number) maps to MW1/CoD4
    (re.compile(rf'{_WB}(modern\s*warfare|duty\s*4|duty4|cod4|mw1|iw3){_WE}', re.IGNORECASE), ["cod4mp", "cod4sp"]),
    # WaW
    (re.compile(rf'{_WB}(world\s*at\s*war|waw|t4){_WE}', re.IGNORECASE),     ["t4sp",  "t4mp"]),
]

# Default scan locations -- case-sensitive on Linux.
OWN_SCAN_PATHS = [
    os.path.expanduser("~/Games"),
    os.path.expanduser("~/games"),
    # /run/media/<user>/<label> (SteamOS user is deck; Bazzite/CachyOS use the
    # login name), plus /run/media/<label> as older SteamOS mounted mmcblk0p1
    "/run/media/*/*/Games",
    "/run/media/*/*/games",
    "/run/media/*/Games",
    "/run/media/*/games",
]

# Maximum directory depth to walk. CoD games are typically 1-3 levels deep
# inside whatever folder the user put them in.
_MAX_SCAN_DEPTH = 5

# Maximum depth to search within a matched folder for sentinel files.
# Handles cases where game data is nested inside subfolders.
_SENTINEL_SCAN_DEPTH = 3


# ── Sentinel file map ─────────────────────────────────────────────────────────
# Each sentinel group maps to a multiplayer map fastfile that only exists in
# that specific CoD title. Using MP maps (not SP missions) ensures the game
# install actually has the multiplayer data needed by mod clients (Plutonium,
# iw4x, CoD4x). These never get modified by mod
# clients or launchers, making them reliable for identifying game installs
# even when exes are missing, renamed, or replaced.
#
# All sentinels are base-game launch maps — no DLC or pre-order content.
# Confirmed against own-game installs on physical Deck.
#
# BO1 is special: Steam uses capitalized zone subdirs (English/, Common/)
# but copies from other sources may use any casing. We do a case-insensitive
# search for the sentinel filename under zone/ subdirs.

GAME_SENTINELS = {
    "cod4":   "zone/english/mp_crash.ff",       # Crash
    "waw":    "zone/english/mp_asylum.ff",       # Asylum
    "mw2":    "zone/english/mp_rust.ff",         # Rust
    "mw3":    "zone/english/mp_dome.ff",         # Dome
    "bo1":    "mp_nuked.ff",                     # Nuketown — case-insensitive search under zone/*/
    "bo2":    "zone/all/mp_hijacked.ff",         # Hijacked
}

# Maps each game key to its sentinel group. Multiple keys share a group
# because they're the same game (e.g. t4sp and t4mp are both WaW).
KEY_TO_SENTINEL = {
    "cod4mp": "cod4", "cod4sp": "cod4",
    "t4sp":   "waw",  "t4mp":   "waw",
    "iw4sp":  "mw2",  "iw4mp":  "mw2",
    "iw5sp":  "mw3",  "iw5mp":  "mw3",  "iw5mp_ds": "mw3",
    "t5sp":   "bo1",  "t5mp":   "bo1",
    "t6sp":   "bo2",  "t6mp":   "bo2",  "t6zm": "bo2",
}

# Installers sometimes replace a mode's stock exe with a separate client exe
# or wrapper. Those alternatives still prove the specific mode is launchable.
# An MP map sentinel alone only proves the title, not SP/ZM availability.
_OWN_MODE_ALTERNATES = {
    "cod4sp": ("iw3sp_mod.exe",), "cod4mp": ("cod4r.exe", "cod4x.exe"),
    "iw4sp": ("iw-pad.exe",), "iw4mp": ("iw4x-launcher.exe",),
    "iw5sp": ("iw-pad.exe",), "iw5mp": ("iw5plutmp.exe",),
    "t4sp": ("t4plutsp.exe",), "t4mp": ("t4plutmp.exe",),
    "t5sp": ("t5plutsp.exe",), "t5mp": ("t5plutmp.exe",),
    "t6sp": ("T6SP-Mod.exe",), "t6mp": ("t6plutmp.exe",),
    "t6zm": ("t6plutzm.exe",),
}


def _check_sentinel(candidate_dir, sentinel_group):
    """
    Check if a sentinel file exists relative to candidate_dir.

    For most games this is a direct os.path.exists check on the known
    relative path (e.g. zone/english/mp_crash.ff).

    For BO1 the sentinel is just a filename (mp_nuked.ff) that needs a
    case-insensitive search under zone/ subdirectories, because Steam
    uses capitalized dir names (English/, Common/) but other sources
    may use any casing.

    Returns True if the sentinel is found, False otherwise.
    """
    sentinel = GAME_SENTINELS.get(sentinel_group)
    if not sentinel:
        return False

    if sentinel_group == "bo1":
        # Case-insensitive search: look for mp_nuked.ff in any subdir of zone/
        zone_dir = os.path.join(candidate_dir, "zone")
        if not os.path.isdir(zone_dir):
            return False
        # A folder that can't be listed (permissions, removed mid-scan) is not
        # this game; it must not abort the whole own-copy scan.
        try:
            for subdir in os.listdir(zone_dir):
                subdir_path = os.path.join(zone_dir, subdir)
                if not os.path.isdir(subdir_path):
                    continue
                for fname in os.listdir(subdir_path):
                    if fname.lower() == sentinel.lower():
                        return True
        except OSError:
            return False
        return False

    # Standard check: direct relative path
    return os.path.exists(os.path.join(candidate_dir, sentinel))


def _find_game_root(candidate_dir, sentinel_group):
    """
    Starting from candidate_dir (a folder that matched by name), search
    for the sentinel file to confirm the game identity and locate the
    actual game root directory.

    1. Check candidate_dir itself
    2. Walk up to _SENTINEL_SCAN_DEPTH levels deep looking for the sentinel

    Returns the confirmed game root path, or None if the sentinel was not
    found (indicating an incomplete, wrong, or empty install).
    """
    # Check the candidate dir directly first — most common case
    if _check_sentinel(candidate_dir, sentinel_group):
        return candidate_dir

    # Search subdirectories up to _SENTINEL_SCAN_DEPTH levels deep
    skip = {"__pycache__", ".git", ".svn"}
    for dirpath, dirnames, _filenames in os.walk(candidate_dir):
        rel = os.path.relpath(dirpath, candidate_dir)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth >= _SENTINEL_SCAN_DEPTH:
            dirnames.clear()
            continue
        # Skip hidden dirs and known junk
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in skip]

        # Don't re-check candidate_dir (already checked above)
        if dirpath == candidate_dir:
            continue

        if _check_sentinel(dirpath, sentinel_group):
            return dirpath

    return None


def _walk_limited(root, max_depth):
    """Walk a directory tree up to max_depth levels deep."""
    skip = {".steam", ".local", ".cache", ".config", "__pycache__", "DeckOps-T7X"}
    for dirpath, dirnames, filenames in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth >= max_depth:
            dirnames.clear()
            continue
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in skip]
        yield dirpath, dirnames, filenames


def _match_folder(name):
    """
    Try to match a folder name to a set of game keys.
    Returns a list of keys or an empty list if no match.

    Pass 1 - exact match (case-insensitive).
    Pass 2 - keyword regex rules in priority order.
    """
    name_lower = name.lower()

    # Pass 1 - exact
    if name_lower in FOLDER_TO_KEYS:
        return FOLDER_TO_KEYS[name_lower]

    # Pass 2 - keyword
    for pattern, keys in _KEYWORD_RULES:
        if pattern.search(name):
            return keys

    return []


def find_own_installed(extra_paths=None, on_progress=None):
    """
    Scan the filesystem for known Call of Duty game folders outside of Steam.

    Searches ~/Games, ~/games, SD card game folders, plus any user-provided
    extra paths (e.g. from a folder picker in the UI).

    Detection is two-phase:
      1. Folder name matching (exact then keyword) finds candidate directories
      2. Sentinel file check confirms the game and locates the actual game root
         (which may be the matched folder or a subfolder up to 3 levels deep)

    If a folder name matches but the sentinel is not found, the game is skipped
    (incomplete or wrong install). If the sentinel is in a subfolder, that
    subfolder becomes install_dir so mod installers write to the correct place.

    Returns the same dict structure as find_installed_games() with an added
    "source": "own" field so the rest of the install flow works unchanged.

    extra_paths -- optional list of additional directories to scan
    on_progress -- optional callback(msg: str)
    """
    prog = on_progress or (lambda *a: None)

    # Build scan list: defaults + globs + extras
    scan_dirs = []
    seen = set()
    for pattern in OWN_SCAN_PATHS:
        for path in glob.glob(pattern):
            path = os.path.normpath(path)
            # realpath: SteamOS also links /run/media/<label> to /run/media/deck/<label>
            real = os.path.realpath(path)
            if real not in seen and os.path.isdir(path):
                seen.add(real)
                scan_dirs.append(path)
    if extra_paths:
        for path in extra_paths:
            path = os.path.normpath(path)
            real = os.path.realpath(path)
            if real not in seen and os.path.isdir(path):
                seen.add(real)
                scan_dirs.append(path)

    if not scan_dirs:
        prog("No game folders found to scan.")
        return {}

    found = {}

    for scan_dir in scan_dirs:
        prog(f"Scanning {scan_dir}...")
        for dirpath, dirnames, _filenames in _walk_limited(scan_dir, _MAX_SCAN_DEPTH):
            folder_name = os.path.basename(dirpath)
            matched_keys = _match_folder(folder_name)

            if not matched_keys:
                continue

            # Determine the sentinel group from the first matched key.
            # All keys from the same folder match share a sentinel group.
            sentinel_group = KEY_TO_SENTINEL.get(matched_keys[0])
            if not sentinel_group:
                # No sentinel defined — fall back to old behavior (trust folder name)
                dirnames.clear()
                for key in matched_keys:
                    if key in found:
                        continue
                    meta = GAMES.get(key)
                    if not meta:
                        continue
                    exe_path = os.path.join(dirpath, meta["exe"])
                    found[key] = {
                        **meta,
                        "install_dir": dirpath,
                        "exe_path":    exe_path,
                        "exe_size":    get_exe_size(exe_path),
                        "source":      "own",
                    }
                    prog(f"  found {key}: {meta['name']} at {dirpath}")
                continue

            # Run sentinel check to confirm and locate actual game root
            game_root = _find_game_root(dirpath, sentinel_group)

            if game_root is None:
                # Sentinel not found — incomplete or wrong install.
                # Don't stop descending: the real game might be deeper
                # under a differently-named subfolder.
                prog(f"  {folder_name}: folder matched but game files not found, skipping")
                continue

            # Sentinel confirmed — stop descending into this branch
            dirnames.clear()

            if game_root != dirpath:
                prog(f"  {folder_name}: game root found in subfolder {os.path.relpath(game_root, dirpath)}")

            for key in matched_keys:
                if key in found:
                    continue
                meta = GAMES.get(key)
                if not meta:
                    continue

                exe_path = os.path.join(game_root, meta["exe"])
                if not any(os.path.isfile(os.path.join(game_root, name))
                           for name in (meta["exe"], *_OWN_MODE_ALTERNATES.get(key, ()))):
                    prog(f"  {folder_name}: {key} executable not found, skipping that mode")
                    continue
                found[key] = {
                    **meta,
                    "install_dir": game_root,
                    "exe_path":    exe_path,
                    "exe_size":    get_exe_size(exe_path),
                    "source":      "own",
                }
                prog(f"  found {key}: {meta['name']} at {game_root}")

    if not found:
        prog("No supported games found.")
    else:
        prog(f"Found {len(found)} game(s).")

    return found


def _saved_extra_paths():
    """Choose Folder picks saved in deckops.json; [] if they can't be read.
    config is imported here, not at the top: this module has no app imports."""
    try:
        import config
        return config.get_extra_scan_paths()
    except Exception:
        return []


def find_own_installed_saved(on_progress=None):
    """find_own_installed() over the default folders plus the Choose Folder
    picks saved in deckops.json. Use this anywhere outside the scan screen
    (backup/restore, Repair Shortcuts, controller profiles) so an own copy
    the player pointed DeckOps at is found the same way find_all_games finds it."""
    return find_own_installed(extra_paths=_saved_extra_paths() or None, on_progress=on_progress)


def find_all_games(steam_root=None, preferred_sources=None, extra_paths=None):
    """Detect both sources, preferring Steam unless a configured game uses an own copy.

    ``preferred_sources`` maps keys to their configured source (or setup-game
    entries). This keeps updates and Offline Mode pointed at the installed copy
    that was actually set up when both copies are present.

    ``extra_paths`` are more folders to scan for own copies; None means the
    folders the player picked with Choose Folder (saved in deckops.json).
    """
    if steam_root is None:
        steam_root = find_steam_root()
    libs = parse_library_folders(steam_root)
    steam = find_installed_games(libs, steam_root)
    if extra_paths is None:
        extra_paths = _saved_extra_paths()
    own = find_own_installed(extra_paths=extra_paths or None)
    merged = {}
    for k, v in own.items():
        merged[k] = v
    for k, v in steam.items():
        merged[k] = {**v, "source": "steam"}
    for k, source in (preferred_sources or {}).items():
        if isinstance(source, dict):
            source = source.get("source", "steam")
        if source == "own" and k in own:
            merged[k] = own[k]
    return merged


if __name__ == "__main__":
    steam_root = find_steam_root()
    if not steam_root:
        print("Steam not found.")
    else:
        print(f"Steam found at: {steam_root}")
        libraries = parse_library_folders(steam_root)
        print("Libraries found:")
        for lib in libraries:
            print(f"  {lib}")
        installed = find_installed_games(libraries)
        print(f"\nInstalled games ({len(installed)}):")
        for key, game in installed.items():
            print(f"  [{key}] {game['name']}")
            print(f"        {game['install_dir']}")

    print("\nOwn games scan:")
    own = find_own_installed(on_progress=print)
    for key, game in own.items():
        print(f"  [{key}] {game['name']}")
        print(f"        {game['install_dir']}")
