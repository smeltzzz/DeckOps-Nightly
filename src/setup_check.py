"""
setup_check.py — read-only "Check My Setup" report for the games DeckOps set up.

For every set-up game: is its folder there, are DeckOps's mod files there, and
(Steam copies) does Steam still map it to an installed compatibility tool --
the GE-Proton DeckOps set up -- and still have the launch option DeckOps set,
with every DeckOps file it calls on disk, and is its Proton prefix intact.
check_shortcuts does the same for DeckOps's non-Steam shortcuts. Nothing is
written; Steam may be running. Repairs go through the normal per-game Update
flow or Repair Shortcuts (ui_manage), never through this module.
"""

import os
import re

from log import get_logger

_log = get_logger(__name__)

# A file DeckOps leaves in the game folder for each client
CLIENT_MARKERS = {
    "cod4r": "deckops_cod4r.json",
    "cod4x": "deckops_cod4x.json",
    "iw3sp": "deckops_iw3sp.json",
    "iw4x": "iw4x-launcher.exe",
    "iw-pad": "iw-pad.exe",
    "plutonium": "deckops_plutonium.json",
    "t6sp_mod": "deckops_t6sp_mod.json",
}

_COD4_KEYS = ("cod4mp", "cod4sp")


def _appid(key: str, client: str) -> str:
    from detect_games import GAMES
    if client == "plutonium":
        from plutonium import GAME_META
        if key in GAME_META:
            return str(GAME_META[key][0])
    return str(GAMES.get(key, {}).get("appid", ""))


def _name(key: str) -> str:
    from detect_games import GAMES
    return GAMES.get(key, {}).get("name", key)


def _launch_options(steam_root: str, appid: str) -> list:
    """LaunchOptions of appid for every Steam user that has the game (unescaped)."""
    from wrapper import _localconfigs, _app_block, _flat_values
    values = []
    for _, _, content in _localconfigs(steam_root):
        block = _app_block(content, appid)
        if not block:
            continue
        try:
            found = _flat_values(content, block, "LaunchOptions")
        except ValueError:
            continue
        values.append(content[found[0][1]:found[0][2]].replace('\\"', '"') if found else "")
    return values


def _compat_tool(steam_root: str, appid: str):
    """Name of the compat tool config.vdf maps appid to; "" if none, None if unreadable."""
    from wrapper import _vdf_child_block, _flat_values
    path = os.path.join(steam_root, "config", "config.vdf")
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            content = f.read()
        block = (-1, len(content))
        for key in ("InstallConfigStore", "Software", "Valve", "Steam", "CompatToolMapping", appid):
            block = _vdf_child_block(content, block, key)
            if not block:
                return ""
        found = _flat_values(content, block, "name")
        return content[found[0][1]:found[0][2]] if found else ""
    except (OSError, ValueError):
        return None


def _tool_dirs(steam_root: str) -> list:
    """Where a compat tool may be: this root's, and the resolved one's (a
    Steam that moved, or is the Flatpak build, keeps its tools elsewhere)."""
    from steam_common import default_steam_root
    return [os.path.join(steam_root, "compatibilitytools.d"),
            os.path.join(default_steam_root(), "compatibilitytools.d")]


def _deckops_paths(option: str) -> list:
    """Absolute paths in a launch option that belong to DeckOps."""
    from identity import INSTALL_DIR
    roots = (INSTALL_DIR.rstrip("/") + "/", os.path.expanduser("~/.local/share/deckops/"))
    return [p for root in roots for p in re.findall(re.escape(root) + r'[^\s"\']+', option)]


def _pinned_ge() -> str | None:
    """The GE-Proton DeckOps set up last, or None."""
    try:
        import config as cfg
        return cfg.get_ge_proton_version()
    except Exception:
        return None


def _ge_installed(steam_root: str, tool: str) -> bool:
    return any(os.path.isdir(os.path.join(d, tool)) for d in _tool_dirs(steam_root))


def _ge_problem(steam_root: str, tool, pinned) -> str | None:
    """Problem with a Steam compat tool mapping that should be DeckOps's
    GE-Proton. Another tool (Valve Proton) is the player's choice: no problem."""
    if tool == "":
        return "is not set to run with GE-Proton."
    if tool and tool.startswith("GE-Proton"):
        if not _ge_installed(steam_root, tool):
            return f"is set to {tool}, which is not installed."
        if pinned and tool != pinned and _ge_installed(steam_root, pinned):
            return f"runs with {tool}, but DeckOps set up {pinned}."
    return None


def uses_steam_prefix(key: str, client: str, source: str) -> bool:
    """True if this game runs in its Steam appid's prefix. LCD Plutonium
    runs in Heroic's prefix instead; own copies use their shortcut's."""
    if source != "steam":
        return False
    if client == "plutonium":
        try:
            import config as cfg
            if cfg.is_lcd():
                return False
        except Exception:
            pass
    return True


def prefix_path(steam_root: str, key: str, client: str, game: dict) -> str | None:
    """The prefix (compatdata root) Update and the client installers use."""
    appid = _appid(key, client)
    if not appid:
        return None
    from wrapper import find_compatdata
    return find_compatdata(steam_root, appid, game_install_dir=(game or {}).get("install_dir"))


PREFIX_MISSING = "Its Proton prefix is missing."

# Wine-Wayland bypasses Steam Input, so controller and gyro stop working under
# GE-Proton (GloriousEggroll/proton-ge-custom#691). DeckOps never sets it.
WAYLAND_RE = re.compile(r"(?<![\w])PROTON_ENABLE_WAYLAND=(?!0\b)\S")
WAYLAND_WARNING = ("Its Steam launch option sets PROTON_ENABLE_WAYLAND, which stops Steam Input "
                   "(controller and gyro) working under GE-Proton. Remove it from the launch option.")


def prefix_problems(compat: str | None) -> list:
    """What is wrong with a prefix: missing, a symlinked system32/syswow64
    whose shared DLL folder is gone, or links into a removed GE-Proton."""
    if not compat or not os.path.isdir(os.path.join(compat, "pfx", "drive_c")):
        return [PREFIX_MISSING]
    win = os.path.join(compat, "pfx", "drive_c", "windows")
    for d in ("system32", "syswow64"):
        p = os.path.join(win, d)
        if os.path.islink(p) and not os.path.isdir(p):
            return ["Its Proton prefix uses a shared DLL folder that is missing."]
        if not os.path.isdir(p):
            return ["Its Proton prefix is incomplete."]
    k32 = os.path.join(win, "system32", "kernel32.dll")
    if os.path.islink(k32) and not os.path.exists(k32):
        return ["Its Proton prefix links to a GE-Proton version that was removed."]
    return []


def _folder_missing_text(source: str) -> str:
    if source == "own":
        return ("Game folder not found. Insert the drive or use Choose Folder to point "
                "DeckOps at your game folder.")
    return ("Game folder not found. Install the game again in Steam, "
            "or insert the SD card it is on.")


def check_game(key: str, entry: dict, game: dict | None, steam_root: str,
               setup_games: dict) -> dict:
    """One game's result: {"key", "name", "problems": [str], "fixable": bool}."""
    client = entry.get("client", "")
    source = entry.get("source", "steam")
    result = {"key": key, "name": _name(key), "problems": [], "fixable": False}
    problems = result["problems"]

    install_dir = (game or {}).get("install_dir", "")
    found_source = (game or {}).get("source")
    # The scan falls back to the other copy when the one DeckOps set up is
    # gone (own copy's drive out, Steam copy uninstalled). Checking that
    # other copy reported problems -- and offered fixes -- for a game folder
    # DeckOps never set up.
    wrong_copy = (source in ("steam", "own") and found_source in ("steam", "own")
                  and found_source != source)
    if wrong_copy or not install_dir or not os.path.isdir(install_dir):
        problems.append(_folder_missing_text(source))
        return result      # nothing else can be checked or fixed from here

    fixable = False
    marker = CLIENT_MARKERS.get(client)
    if marker and not os.path.exists(os.path.join(install_dir, marker)):
        problems.append(f"DeckOps's {client} files are missing from the game folder.")
        fixable = True

    if source == "steam":
        appid = _appid(key, client)
        if appid:
            tool = _compat_tool(steam_root, appid)
            if tool == "":
                problems.append("Steam is not set to run it with GE-Proton.")
                fixable = True
            elif tool and tool.startswith("GE-Proton") and not _ge_installed(steam_root, tool):
                problems.append(f"{tool} is selected in Steam but is not installed.")
                fixable = True
            elif tool and tool.startswith("GE-Proton"):
                pinned = _pinned_ge()
                if pinned and tool != pinned and _ge_installed(steam_root, pinned):
                    problems.append(f"Steam runs it with {tool}, but DeckOps set up {pinned}.")
                    fixable = True

            if uses_steam_prefix(key, client, source):
                issues = prefix_problems(prefix_path(steam_root, key, client, game))
                if issues:
                    problems.extend(issues)
                    fixable = True

            markers = ()
            if key in _COD4_KEYS:
                from iw3sp import cod4_launch_option
                expected_option = cod4_launch_option(setup_games)
                markers = tuple(marker for marker in ("prelaunch.sh", "iw3sp_mod.exe")
                                if marker in expected_option)
            elif client == "plutonium":
                import config as cfg
                markers = ("cache_cleanup.py",) if cfg.is_lcd() else ("prelaunch.sh",)
            elif client == "t6sp_mod":
                markers = ("T6SP-Mod.exe",)
            elif client == "iw-pad":
                markers = ("prelaunch.sh", "iw-pad.exe")
            elif client == "iw4x":
                markers = ("prelaunch.sh", "iw4x-launcher.exe")
            if markers:
                options = _launch_options(steam_root, appid)
                if not options or any(not o.strip() for o in options):
                    problems.append("Its Steam launch option is missing.")
                    fixable = True
                for o in options:
                    if not o.strip():
                        continue
                    if WAYLAND_RE.search(o) and WAYLAND_WARNING not in problems:
                        problems.append(WAYLAND_WARNING)
                    if any(marker not in o for marker in markers):
                        problems.append("Its Steam launch option does not run the DeckOps client.")
                        fixable = True
                    gone = [p for p in _deckops_paths(o) if not os.path.exists(p)]
                    if gone:
                        problems.append("Its Steam launch option uses a file that no longer exists: "
                                        + ", ".join(sorted(set(gone))))
                        fixable = True
                        break
    # Fix runs the game's Update, which has no client to reinstall for vanilla
    # ("steam") or legacy CoD4x modes (ui_manage._update_candidates skips them):
    # a Fix button there only answered "No configured modes found".
    if client in ("steam", "cod4x"):
        fixable = False
    result["fixable"] = fixable
    return result


SHORTCUTS_KEY = "shortcuts"


def check_shortcuts(steam_root: str, setup_games: dict) -> dict | None:
    """One result for DeckOps's non-Steam shortcuts (CoD4x MP, LCD WaW MP,
    own copies, the Offline launcher): missing for a Steam user, or a
    GE-Proton shortcut with no, a missing or another GE-Proton.
    {"key": SHORTCUTS_KEY, ..., "fix": "shortcuts"}; None if DeckOps made none.
    Fix is Repair Shortcuts."""
    import shortcut
    expected, has_launcher = shortcut.expected_shortcuts(setup_games)
    if not expected and not has_launcher:
        return None
    result = {"key": SHORTCUTS_KEY, "name": "DeckOps shortcuts", "problems": [],
              "fixable": False, "fix": "shortcuts"}
    problems = result["problems"]
    present = shortcut.present_shortcut_names()
    if present is None:
        problems.append("No Steam user was found, so the shortcuts could not be checked.")
        return result

    names = [(key, kind, name) for key, (kind, name) in expected.items()]
    if has_launcher:
        names.append((None, "launcher", shortcut.LAUNCHER_TITLE))
    pinned = _pinned_ge()
    for key, kind, name in names:
        if name not in present:
            problems.append(f"{name} is missing from Steam.")
            continue
        if key is None or not shortcut.shortcut_wants_ge(key, kind):
            continue
        appid = shortcut.get_shortcut_appid(name)
        issue = _ge_problem(steam_root, _compat_tool(steam_root, str(appid)), pinned) \
            if appid is not None else None
        if issue:
            problems.append(f"{name} {issue}")
    result["fixable"] = bool(problems)
    return result


def check_setup(steam_root: str, installed: dict, setup_games: dict) -> list:
    """Results for every game in setup_games, in setup order."""
    results = []
    for key, entry in (setup_games or {}).items():
        if not isinstance(entry, dict):
            continue
        try:
            results.append(check_game(key, entry, (installed or {}).get(key), steam_root, setup_games))
        except Exception as ex:
            _log.warning("setup check failed for %s", key, exc_info=True)
            results.append({"key": key, "name": _name(key),
                            "problems": [f"Could not be checked: {ex}"], "fixable": False})
    return results
