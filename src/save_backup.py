"""
save_backup.py — DeckOps save file backup and restore

Backs up player save data (configs, stats, custom classes, demos)
before uninstall and restores them after reinstall.

Backup location: ~/.local/share/deckops/save_backup/<group>/
This directory is outside the DeckOps install tree and survives uninstall.

Two public functions:

    backup_saves(steam_root, on_progress)
        Scan deckops.json for installed games, copy save dirs to backup.
        Called by the uninstaller before deletion.

    restore_saves(steam_root, installed_games, on_progress)
        If backups exist, copy them back to the correct locations.
        Called at the end of the install flow after game setup completes.
"""

import json
import os
import re
import shutil
import tempfile
from datetime import datetime

from identity import CONFIG_PATH
from log import get_logger
from steam_common import atomic_write

_log = get_logger(__name__)


# ── Paths ─────────────────────────────────────────────────────────────────────

BACKUP_ROOT = os.path.expanduser("~/.local/share/deckops/save_backup")
HEROIC_PREFIX = os.path.expanduser("~/Games/Heroic/Prefixes/default")


def STEAM_ROOT_DEFAULT() -> str:        # noqa: N802 - kept as the public name
    """Steam root when the caller has none, resolved at call time.

    This was a module constant fixed to ~/.local/share/Steam, so a Flatpak or
    moved install backed up and restored nothing.
    """
    from steam_common import default_steam_root
    return default_steam_root()


# ── Save location map ────────────────────────────────────────────────────────
#
# Each group maps to one backup. Sibling keys (cod4mp/cod4sp) that share
# the same save directory are grouped together — only backed up once.
#
# Format: {
#   "group_name": {
#       "keys":        [list of game keys that share this save location],
#       "type":        "install_dir" | "plutonium_prefix",
#       "subdir":      relative path inside install_dir or prefix,
#       "appids":      [appids to search for prefix path] (prefix type only),
#       "plut_store":  Plutonium storage subdir (prefix type only),
#   }
# }

SAVE_GROUPS = {
    "cod4": {
        "keys": ["cod4mp", "cod4sp"],
        "type": "install_dir",
        "subdir": "players",
    },
    "mw2": {
        "keys": ["iw4mp", "iw4sp"],
        "type": "install_dir",
        "subdir": "players",
    },
    "mw3sp": {
        "keys": ["iw5sp"],
        "type": "install_dir",
        "subdir": "players2",
    },
    "t6sp": {
        # T6SP-Mod keeps the profile (user_sp.cgp, hardware.chp) and saves in
        # the stock BO2 install's players/, not in a Plutonium prefix
        "keys": ["t6sp"],
        "type": "install_dir",
        "subdir": "players",
    },
    "t4": {
        "keys": ["t4sp", "t4mp"],
        "type": "plutonium_prefix",
        "appids": ["10090"],
        "plut_store": "t4",
    },
    "t5": {
        "keys": ["t5sp", "t5mp"],
        "type": "plutonium_prefix",
        "appids": ["42700", "42710"],
        "plut_store": "t5",
    },
    "t6": {
        "keys": ["t6mp", "t6zm"],
        "type": "plutonium_prefix",
        "appids": ["202990", "212910"],
        "plut_store": "t6",
    },
    "iw5": {
        # The Dedicated Server keeps its stats in the same storage/iw5 (appid 42750)
        "keys": ["iw5mp", "iw5mp_ds"],
        "type": "plutonium_prefix",
        "appids": ["42690", "42750"],
        "plut_store": "iw5",
    },
}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _load_config() -> dict | None:
    """Load deckops.json; None if it is missing, unreadable or not an object.
    (It used to be {}, which a backup reported as "no games, nothing to back
    up" -- and the uninstaller then offered to delete Plutonium player data.)"""
    try:
        with open(CONFIG_PATH, "r") as f:
            data = json.load(f)
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _find_all_compatdata_dirs(steam_root: str) -> list:
    """Return all compatdata directories across all Steam library folders.

    Deduplicated by real path, in discovery order: the Steam root is often a
    symlink (~/.steam/steam -> ~/.local/share/Steam), and libraryfolders.vdf
    lists the same library under its real path. Counting it twice shifted the
    "<appid>@n" library indexes between backup and restore."""
    dirs, seen = [], set()

    def _add(cd):
        if not os.path.isdir(cd):
            return
        real = os.path.realpath(cd)
        if real not in seen:
            seen.add(real)
            dirs.append(cd)

    _add(os.path.join(steam_root, "steamapps", "compatdata"))

    lf_vdf = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
    if os.path.isfile(lf_vdf):
        try:
            with open(lf_vdf, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            for match in re.finditer(r'"path"\s+"([^"]+)"', content):
                _add(os.path.join(match.group(1), "steamapps", "compatdata"))
        except (OSError, ValueError):
            pass

    # SD card brute-force: /run/media/<user>/<label>, whatever the user is called
    import glob
    for pattern in ["/run/media/*/*/steamapps/compatdata",
                    "/run/media/*/*/SteamLibrary/steamapps/compatdata"]:
        for d in glob.glob(pattern):
            _add(d)

    return dirs


# Only these parts of Plutonium storage/<game>/ are user data. Everything
# else (zone/, map .iwd files, video/, ...) is Plutonium's and comes back
# on reinstall.
_PLUT_USER_PARTS = ("players", "mods", "usermaps")


def _plut_storage(prefix: str, plut_store: str) -> str:
    return os.path.join(prefix, "pfx", "drive_c", "users", "steamuser",
                        "AppData", "Local", "Plutonium", "storage", plut_store)


def _own_prefix(steam_root: str, key: str, game: dict) -> str | None:
    """Own-copy prefix, the same one shortcut.enrich_own_games uses."""
    try:
        from shortcut import own_plut_prefix
        return own_plut_prefix(key, game)
    except (ImportError, KeyError):
        return None


def _find_plutonium_storages(steam_root: str, group: dict, setup_games: dict) -> dict:
    """Every Plutonium storage dir for a group, as {tag: path}. Tags are the
    Steam appid, "heroic", or "own_<key>". SP and MP can live in different
    prefixes (BO1/BO2 Steam appids, own copies), so all of them are saved."""
    found, seen = {}, set()

    def _add(tag, path):
        real = os.path.realpath(path)
        if os.path.isdir(path) and real not in seen:
            # The same appid can have a prefix in two libraries (Steam recreates one on
            # the SD card by launching the vanilla game): both are saved, "<appid>@1" for
            # the later ones, instead of the last overwriting the main prefix's stats
            unique, n = tag, 0
            while unique in found:
                n += 1
                unique = f"{tag}@{n}"
            seen.add(real); found[unique] = path

    for compat_root in _find_all_compatdata_dirs(steam_root):
        for appid in group["appids"]:
            _add(appid, _plut_storage(os.path.join(compat_root, appid), group["plut_store"]))
    _add("heroic", _plut_storage(HEROIC_PREFIX, group["plut_store"]))

    own_keys = [k for k in group["keys"] if setup_games.get(k, {}).get("source") == "own"]
    if own_keys:
        own = _detected_games()[1]
        for k in own_keys:
            prefix = _own_prefix(steam_root, k, own[k]) if k in own else None
            if prefix:
                _add(f"own_{k}", _plut_storage(prefix, group["plut_store"]))
            # WaW MP had its own prefix before it moved into the shared one
            if k == "t4mp" and k in own:
                old = _legacy_waw_mp_prefix(steam_root, own[k])
                if old:
                    _add("own_old_t4mp", _plut_storage(old, group["plut_store"]))
    return found


def _legacy_waw_mp_prefix(steam_root: str, game: dict) -> str | None:
    try:
        from shortcut import OWN_SHORTCUTS
        from steam_common import calc_shortcut_appid, compat_root
    except ImportError:
        return None
    appid = calc_shortcut_appid(f'"{game["exe_path"]}"', OWN_SHORTCUTS["t4mp"]["name"])
    return os.path.join(compat_root(), str(appid))


def _plut_restore_dst(steam_root: str, group: dict, tag: str) -> str | None:
    """Where a tagged Plutonium backup goes back to."""
    if tag == "heroic":
        return _plut_storage(HEROIC_PREFIX, group["plut_store"])
    if tag.startswith("own_"):
        # own_old_t4mp restores into the shared WaW prefix like own_t4mp
        k = tag[4:].removeprefix("old_")
        own = _detected_games()[1]
        prefix = _own_prefix(steam_root, k, own[k]) if k in own else None
        return _plut_storage(prefix, group["plut_store"]) if prefix else None
    # Steam appid ("<appid>" or "<appid>@n" for the n-th library that had one): prefer an
    # existing prefix on any library, else internal (DeckOps always creates Steam prefixes
    # on internal storage)
    appid, _, n = tag.partition("@")
    existing, seen = [], set()
    for compat_root in _find_all_compatdata_dirs(steam_root):
        path = _plut_storage(os.path.join(compat_root, appid), group["plut_store"])
        real = os.path.realpath(path)
        if os.path.isdir(path) and real not in seen:
            seen.add(real)
            existing.append(path)
    index = int(n) if n.isdigit() else 0
    if index and index >= len(existing):
        # That library's prefix is gone (SD card out, library removed). Falling
        # back to existing[0] overwrote the main prefix's stats with another
        # library's, so this backup is skipped instead.
        _log.warning("save restore: no prefix for %s in library #%d (%d found), skipped",
                     tag, index, len(existing))
        return None
    if existing:
        return existing[index]
    return _plut_storage(os.path.join(steam_root, "steamapps", "compatdata", appid),
                         group["plut_store"])


def _is_plut_tag(entry: str) -> bool:
    """True for a backup folder name made by _find_plutonium_storages."""
    return (entry == "heroic" or entry.startswith("own_")
            or re.fullmatch(r"\d+(@\d+)?", entry) is not None)


_DETECTED = None

def _detected_games() -> tuple:
    """(steam, own) game dicts from detect_games, scanned once per run.
    deckops.json does not store install dirs, so backup/restore outside the
    install flow (uninstaller, Restore button) has to find the games itself."""
    global _DETECTED
    if _DETECTED is None:
        steam, own = {}, {}
        try:
            from detect_games import (find_steam_root, parse_library_folders,
                                      find_installed_games, find_own_installed_saved)
            sr = find_steam_root() or STEAM_ROOT_DEFAULT()
            steam = find_installed_games(parse_library_folders(sr), sr)
            # Includes the Choose Folder picks: an own copy outside the default
            # folders was otherwise never backed up or restored
            own = find_own_installed_saved()
        except Exception:
            # Not remembered: a failed scan (Steam files mid-write, say) must not
            # make every later backup/restore in this session see "no games"
            _log.warning("save backup: game detection failed", exc_info=True)
            return (steam, own)
        _DETECTED = (steam, own)
    return _DETECTED


def _forget_detected_games():
    """A new backup/restore starts from a fresh scan: the app stays open across an
    uninstall, a reinstall into another library, a moved game folder."""
    global _DETECTED
    _DETECTED = None


def _find_install_dir(keys: list, setup_games: dict, installed_games: dict = None) -> str | None:
    """Find the install directory for any of the given keys."""
    # First try installed_games (passed during install flow)
    if installed_games:
        for key in keys:
            if key in installed_games:
                d = installed_games[key].get("install_dir")
                if d and os.path.isdir(d):
                    return d

    # Otherwise detect, using the source each key was set up from
    steam, own = _detected_games()
    for key in keys:
        src = own if setup_games.get(key, {}).get("source") == "own" else steam
        d = src.get(key, {}).get("install_dir")
        if d and os.path.isdir(d):
            return d

    return None


def _missing_own_keys(keys: list, setup_games: dict, installed_games: dict = None) -> list:
    """Keys set up from an own copy whose game folder wasn't found (drive not
    inserted, folder moved). Their saves can't be located, so the group's
    backup is incomplete -- never "nothing to back up"."""
    own = None
    missing = []
    for k in keys:
        entry = setup_games.get(k)
        if not isinstance(entry, dict) or entry.get("source") != "own":
            continue
        d = (installed_games or {}).get(k, {}).get("install_dir")
        if d and os.path.isdir(d):
            continue
        if own is None:
            own = _detected_games()[1]
        if k not in own:
            missing.append(k)
    return missing


def _report_missing_own(group: str, missing: list, prog):
    _log.warning("save backup: %s — own copy not found for %s", group, missing)
    prog(f"  ⚠ {group}: your own copy of the game ({', '.join(missing)}) was not found, so its "
         "saves were not backed up. Insert the drive or use Choose Folder to point DeckOps "
         "at your game folder.")


def _copytree_safe(src: str, dst: str, group: str, prog):
    """Copy a directory tree, creating dst if needed."""
    if not os.path.isdir(src):
        return False
    try:
        os.makedirs(dst, exist_ok=True)
        shutil.copytree(src, dst, dirs_exist_ok=True)
        return True
    except (OSError, shutil.Error) as ex:
        _log.warning("save backup copy failed for %s: %s", group, ex)
        prog(f"  ⚠ {group}: copy failed: {ex}")
        return False


# Room left free on the drive after a backup
_SPACE_MARGIN = 200 << 20


def _skip_top(src: str, names: tuple):
    """copytree ignore= that drops `names` directly inside src only."""
    top = os.path.realpath(src)
    return lambda d, entries: [e for e in entries if e in names] if os.path.realpath(d) == top else []


def _tree_size(path: str, skip: tuple = ()) -> int:
    total = 0
    top = os.path.realpath(path)
    for dirpath, dirnames, filenames in os.walk(path):
        if skip and os.path.realpath(dirpath) == top:
            dirnames[:] = [d for d in dirnames if d not in skip]
        for f in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
    return total


def _copy_part(src: str, dst: str, group: str, prog, skip: tuple = ()) -> bool:
    if not skip:
        return _copytree_safe(src, dst, group, prog)
    try:
        shutil.copytree(src, dst, dirs_exist_ok=True, ignore=_skip_top(src, skip))
        return True
    except (OSError, shutil.Error) as ex:
        _log.warning("save backup copy failed for %s: %s", group, ex)
        prog(f"  ⚠ {group}: copy failed: {ex}")
        return False


def _has_room(need: int, group: str, prog) -> bool:
    try:
        free = shutil.disk_usage(BACKUP_ROOT).free
    except OSError:
        return True
    # The finished copy and its previous generation coexist during the swap.
    if need * 2 + _SPACE_MARGIN <= free:
        return True
    _log.warning("save backup: %s needs %d bytes, %d free", group, need, free)
    prog(f"  ⚠ {group}: not enough free space (about {(need * 2) >> 20} MB needed "
         f"with the previous backup kept, {free >> 20} MB free), skipped; "
         "the previous backup is kept")
    return False


def _has_restore_room(src: str, dst: str, group: str, prog) -> bool:
    """Check space for the safety copy plus the restored files before writing."""
    need = _tree_size(src) + (_tree_size(dst) if os.path.isdir(dst) else 0)
    probe = dst
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    try:
        free = shutil.disk_usage(probe or os.path.dirname(os.path.abspath(dst))).free
    except OSError:
        return True
    if need + _SPACE_MARGIN <= free:
        return True
    _log.warning("save restore: %s needs %d bytes, %d free", group, need, free)
    prog(f"  ⚠ {group}: not enough free space to restore safely "
         f"({need >> 20} MB needed, {free >> 20} MB free); current saves were kept")
    return False


def _staging(group: str) -> str:
    # Dot-prefixed, so it's never mistaken for a group folder
    p = os.path.join(BACKUP_ROOT, f".{group}.new")
    shutil.rmtree(p, ignore_errors=True)      # left over from an interrupted run
    return p


def _commit(staging: str, dst: str, group: str) -> bool:
    """Swap a finished backup in. The old one is only deleted after the new
    one is in place (it used to be deleted before the copy even started)."""
    old = os.path.join(BACKUP_ROOT, f".{group}.old")
    try:
        if os.path.isdir(old):
            if not os.path.exists(dst):
                # A crash between the two renames below left the last complete
                # backup only in .old. Recover it before starting another swap.
                os.replace(old, dst)
            else:
                shutil.rmtree(old, ignore_errors=True)
        if os.path.isdir(dst):
            os.replace(dst, old)
        try:
            os.replace(staging, dst)
        except OSError:
            if os.path.isdir(old) and not os.path.exists(dst):
                os.replace(old, dst)
            raise
    except OSError as ex:
        _log.warning("save backup: could not replace %s: %s", dst, ex)
        shutil.rmtree(staging, ignore_errors=True)
        return False
    shutil.rmtree(old, ignore_errors=True)
    return True


def _finish_group(staging: str, dst: str, group: str, ok: list, prog) -> bool:
    """Only a complete copy is a backup, even if this is the first run.
    Never replace an earlier complete backup with a partially copied group."""
    if ok and all(ok):
        if _commit(staging, dst, group):
            return True
        prog(f"  ⚠ {group}: could not save backup; the previous backup is kept if present")
        return False
    shutil.rmtree(staging, ignore_errors=True)
    prog(f"  ⚠ {group}: backup incomplete; the previous backup is kept if present")
    return False


def _write_meta(groups: dict):
    """Merge into backup_info.json. Groups backed up by an earlier run (a
    game no longer installed) stay listed while their folder exists; the
    list used to be overwritten, which made those backups unrestorable."""
    meta_path = os.path.join(BACKUP_ROOT, "backup_info.json")
    try:
        with open(meta_path) as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}
    if not isinstance(old, dict):       # valid JSON, wrong shape
        old = {}
    now = datetime.now().isoformat()
    # Hand-edited or half-written lists must not crash the backup after its copies are done
    times = old.get("group_times")
    times = dict(times) if isinstance(times, dict) else {}
    old_groups = old.get("groups")
    names = [g for g in (old_groups if isinstance(old_groups, list) else []) if isinstance(g, str)
             and g in SAVE_GROUPS and os.path.isdir(os.path.join(BACKUP_ROOT, g))]
    for g in groups:
        times[g] = now
        if g not in names:
            names.append(g)
    meta = {"backed_up_at": now, "groups": names,
            "group_times": {g: times[g] for g in names if g in times}}
    atomic_write(meta_path, json.dumps(meta, indent=2).encode("utf-8"))


def _keep_pre_restore(path: str) -> bool:
    """Keep the current saves before overwriting them, without losing an older
    safety copy if the new copy fails (e.g. the disk fills during a restore)."""
    stage = None
    retain_stage = False
    keep = path.rstrip(os.sep) + ".pre-restore"
    older = keep + ".1"
    try:
        if not os.path.isdir(path):
            return True
        with os.scandir(path) as entries:
            if next(entries, None) is None:
                return True
        stage = tempfile.mkdtemp(prefix=".deckops-restore-", dir=os.path.dirname(keep))
        new = os.path.join(stage, "saves")
        shutil.copytree(path, new)
        # Only rotate earlier copies after a full copy of the live saves exists.
        saved_older = os.path.join(stage, "older")
        if os.path.isdir(older):
            os.replace(older, saved_older)
        try:
            if os.path.isdir(keep):
                os.replace(keep, older)
            os.replace(new, keep)
        except OSError:
            try:
                if not os.path.exists(keep) and os.path.isdir(older):
                    os.replace(older, keep)
                if os.path.isdir(saved_older) and not os.path.exists(older):
                    os.replace(saved_older, older)
            except OSError:
                # Preserve the full staged copy and previous generation if
                # even rollback fails; their location is in the log for recovery.
                retain_stage = True
                _log.error("save restore: safety copies retained at %s", stage)
                raise
            raise
        return True
    except OSError as ex:
        _log.warning("save restore: could not keep %s: %s", path, ex)
        return False
    finally:
        if stage is not None and not retain_stage:
            shutil.rmtree(stage, ignore_errors=True)


# ── Public API ────────────────────────────────────────────────────────────────

def backup_saves(steam_root: str = None, on_progress=None,
                 installed_games: dict = None, failures: list = None) -> dict:
    """Back up save data for all installed games.

    steam_root       — Steam root path (defaults to the resolved Steam root)
    on_progress      — callback(message: str)
    installed_games  — optional dict of key -> game info (from install flow)
    failures         — optional list; groups with save data that could not be
                       fully backed up (or "backup list" if metadata fails) are
                       appended, so callers never report a partial backup as complete.

    Returns a dict of {group_name: backup_path} for groups that were backed up.
    """
    failed = failures if failures is not None else []
    _forget_detected_games()
    if steam_root is None:
        steam_root = STEAM_ROOT_DEFAULT()
    if on_progress is None:
        on_progress = lambda msg: None

    config = _load_config()
    if config is None and not installed_games:
        # Which games are set up is only known from deckops.json. Not knowing
        # is a failed backup, never "nothing to back up".
        on_progress(f"  ⚠ Could not read DeckOps's settings ({CONFIG_PATH}), "
                    "so it cannot tell which games to back up.")
        failed.append("settings")
        return {}
    setup_games = (config or {}).get("setup_games") or {}
    if not isinstance(setup_games, dict):
        setup_games = {}

    if not setup_games and not installed_games:
        on_progress("No installed games found — nothing to back up.")
        return {}

    backed_up = {}
    on_progress("Backing up save data...")
    try:
        os.makedirs(BACKUP_ROOT, exist_ok=True)     # also lets _has_room measure the drive
    except OSError as ex:
        on_progress(f"  ⚠ cannot create {BACKUP_ROOT}: {ex}")
        failed.append("*")
        return {}

    for group_name, group in SAVE_GROUPS.items():
        keys = group["keys"]

        # With an explicit selection (for example updating one game), only
        # back up groups that belong to that selection. Without one, use every
        # configured game. The old OR meant updating one game copied them all.
        if installed_games is not None:
            has_key = any(k in installed_games for k in keys)
        else:
            has_key = any(k in setup_games for k in keys)
        if not has_key:
            continue

        src = None

        if group["type"] == "plutonium_prefix":
            dst = os.path.join(BACKUP_ROOT, group_name)
            missing = _missing_own_keys(keys, setup_games, installed_games)
            if missing:
                # The own copy's prefix can't be located without its game
                # folder. A backup without it would replace a complete earlier
                # one, so the group is reported as not backed up instead.
                _report_missing_own(group_name, missing, on_progress)
                failed.append(group_name)
                continue
            storages = _find_plutonium_storages(steam_root, group, setup_games)
            parts = {(tag, p): os.path.join(path, p) for tag, path in storages.items()
                     for p in _PLUT_USER_PARTS if os.path.isdir(os.path.join(path, p))}
            if not parts:
                _log.debug("save backup: %s — no players/, mods/ or usermaps/ found", group_name)
                continue
            need = sum(_tree_size(s) for s in parts.values())
            if not _has_room(need, group_name, on_progress):
                failed.append(group_name)
                continue
            stage = _staging(group_name)
            ok = [_copy_part(s, os.path.join(stage, tag, p), group_name, on_progress)
                  for (tag, p), s in parts.items()]
            if _finish_group(stage, dst, group_name, ok, on_progress):
                backed_up[group_name] = dst
                on_progress(f"  ✓ {group_name}: backed up players/, mods/ and usermaps/ "
                            f"from {len(storages)} prefix(es)")
                _log.info("save backup: %s -> %s (%s)", group_name, dst, sorted(storages))
            else:
                failed.append(group_name)
            continue

        if group["type"] == "install_dir":
            install_dir = _find_install_dir(keys, setup_games, installed_games)
            if install_dir:
                src = os.path.join(install_dir, group["subdir"])
            else:
                missing = _missing_own_keys(keys, setup_games, installed_games)
                if missing:
                    _report_missing_own(group_name, missing, on_progress)
                    failed.append(group_name)
                    continue

        if not src or not os.path.isdir(src):
            _log.debug("save backup: %s — source not found", group_name)
            continue

        # Check if there's actually anything to back up
        try:
            with os.scandir(src) as entries:
                has_files = any(True for _ in entries)
        except OSError:
            failed.append(group_name)
            continue
        if not has_files:
            continue

        dst = os.path.join(BACKUP_ROOT, group_name)
        if not _has_room(_tree_size(src), group_name, on_progress):
            failed.append(group_name)
            continue
        stage = _staging(group_name)
        ok = [_copytree_safe(src, stage, group_name, on_progress)]
        if _finish_group(stage, dst, group_name, ok, on_progress):
            backed_up[group_name] = dst
            on_progress(f"  ✓ {group_name}: backed up")
            _log.info("save backup: %s -> %s", src, dst)
        else:
            failed.append(group_name)

    # Write metadata
    if backed_up:
        try:
            _write_meta(backed_up)
        except OSError as ex:
            _log.warning("save backup: could not write backup_info.json: %s", ex)
            on_progress(f"  ⚠ could not record the backup list: {ex}")
            failed.append("backup list")
    if failed:
        on_progress(f"Save backup incomplete — {len(backed_up)} group(s) saved; "
                    f"not backed up: {', '.join(dict.fromkeys(failed))}.")
    elif backed_up:
        on_progress(f"Save backup complete — {len(backed_up)} group(s) saved.")
    else:
        on_progress("No save data found to back up.")

    return backed_up


def restore_saves(steam_root: str = None, installed_games: dict = None,
                  on_progress=None) -> dict:
    """Restore save data from backups into the correct game locations.

    steam_root       — Steam root path
    installed_games  — dict of key -> game info (install_dir, etc.)
    on_progress      — callback(message: str)

    Returns a dict of {group_name: dest_path} for groups that were restored.
    """
    _forget_detected_games()
    if steam_root is None:
        steam_root = STEAM_ROOT_DEFAULT()
    if on_progress is None:
        on_progress = lambda msg: None

    if not os.path.isdir(BACKUP_ROOT):
        return {}

    # Check metadata
    meta_path = os.path.join(BACKUP_ROOT, "backup_info.json")
    if not os.path.isfile(meta_path):
        return {}

    try:
        with open(meta_path, "r") as f:
            meta = json.load(f)
    except (json.JSONDecodeError, IOError):
        return {}
    if not isinstance(meta, dict):
        return {}

    groups_to_restore = meta.get("groups", [])
    if not groups_to_restore or not isinstance(groups_to_restore, list):
        return {}

    config = _load_config() or {}
    setup_games = config.get("setup_games") or {}
    if not isinstance(setup_games, dict):
        setup_games = {}

    restored = {}
    on_progress("Checking for save data backups...")

    for group_name in groups_to_restore:
        if not isinstance(group_name, str) or group_name not in SAVE_GROUPS:
            continue

        group = SAVE_GROUPS[group_name]
        keys = group["keys"]
        backup_dir = os.path.join(BACKUP_ROOT, group_name)
        old_backup = os.path.join(BACKUP_ROOT, f".{group_name}.old")
        if not os.path.isdir(backup_dir) and os.path.isdir(old_backup):
            # An interrupted backup swap moved the last complete copy to .old.
            # Restore it before deciding this group has no saved data.
            try:
                os.replace(old_backup, backup_dir)
            except OSError as ex:
                on_progress(f"  ⚠ {group_name}: could not recover the previous backup: {ex}")
                continue

        if not os.path.isdir(backup_dir):
            continue

        # Check if backup has content
        try:
            with os.scandir(backup_dir) as entries:
                has_files = any(True for _ in entries)
        except OSError:
            continue
        if not has_files:
            continue

        dst = None

        if group["type"] == "plutonium_prefix":
            # Backups made before per-prefix tags hold storage/<game>/ flat
            entries = os.listdir(backup_dir)
            is_tagged = all(_is_plut_tag(e) for e in entries)
            if is_tagged:
                # Sorted so own_old_t4mp restores before own_t4mp and the
                # current shared-prefix data wins
                sources = {tag: os.path.join(backup_dir, tag) for tag in sorted(entries)}
            else:
                sources = {group["appids"][0]: backup_dir}
            dsts = []
            kept, unsafe = set(), set()
            for tag, src_root in sources.items():
                tdst = _plut_restore_dst(steam_root, group, tag)
                if not tdst:
                    if "@" in tag:
                        on_progress(f"  ⚠ {group_name}: the Steam library these saves ({tag}) came "
                                    "from was not found (SD card not inserted?), skipped")
                    else:
                        on_progress(f"  ⚠ {group_name}: {tag} game not found, skipped")
                    continue
                for p in _PLUT_USER_PARTS:
                    src = os.path.join(src_root, p)
                    if not os.path.isdir(src):
                        continue
                    target_part = os.path.join(tdst, p)
                    if not _has_restore_room(src, target_part, group_name, on_progress):
                        continue
                    # Each part can contain player-created data. Keep mods and
                    # usermaps too, once per destination even with shared sources.
                    if (tdst, p) not in kept:
                        kept.add((tdst, p))
                        if not _keep_pre_restore(os.path.join(tdst, p)):
                            unsafe.add(tdst)
                            on_progress(f"  ⚠ {group_name}: could not keep your current {p} in {tdst} "
                                        "(disk full?), so they were not replaced")
                    if tdst in unsafe:
                        continue
                    if _copytree_safe(src, os.path.join(tdst, p), group_name, on_progress):
                        dsts.append(tdst)
            if dsts:
                restored[group_name] = dsts[0]
                on_progress(f"  ✓ {group_name}: saves restored")
                _log.info("save restore: %s -> %s", group_name, sorted(set(dsts)))
            continue

        if group["type"] == "install_dir":
            install_dir = _find_install_dir(keys, setup_games, installed_games)
            if install_dir:
                dst = os.path.join(install_dir, group["subdir"])

        if not dst:
            _log.debug("save restore: %s — dest not found, skipping", group_name)
            continue

        if not _has_restore_room(backup_dir, dst, group_name, on_progress):
            continue
        if not _keep_pre_restore(dst):
            on_progress(f"  ⚠ {group_name}: could not keep your current saves in {dst} "
                        "(disk full?), so they were not replaced")
            continue

        if _copytree_safe(backup_dir, dst, group_name, on_progress):
            restored[group_name] = dst
            on_progress(f"  ✓ {group_name}: saves restored")
            _log.info("save restore: %s -> %s", backup_dir, dst)

    if restored:
        on_progress(f"Save restore complete — {len(restored)} group(s) restored.")
    else:
        on_progress("No matching save backups found.")

    return restored


def describe_backup(backed_up: dict, failures: list) -> str:
    """One line for the player about a backup_saves() run."""
    if failures:
        if "*" in failures:
            return f"⚠  Could not create the backup folder ({BACKUP_ROOT}). Nothing was backed up."
        if "settings" in failures:
            return ("⚠  Could not read DeckOps's settings (deckops.json), so it could not tell which "
                    "games to back up. Nothing was backed up.")
        return (f"⚠  Backup incomplete for: {', '.join(failures)}. "
                "Earlier complete backups were kept where available. Check your free space and the log.")
    if backed_up:
        return f"✓  Saves backed up for {len(backed_up)} game group(s) to {BACKUP_ROOT}."
    return "No save data found to back up."


def has_backups() -> bool:
    """Return True if any save backups exist."""
    meta_path = os.path.join(BACKUP_ROOT, "backup_info.json")
    return os.path.isfile(meta_path)


def _read_meta() -> dict | None:
    try:
        with open(os.path.join(BACKUP_ROOT, "backup_info.json")) as f:
            meta = json.load(f)
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def restore_offer_pending() -> bool:
    """True if there is a backup the player has not answered yet (restored or skipped).
    The Setup Complete screen offered "Restore saves" whenever any backup existed, so
    it came back after every install and after the player had already chosen."""
    meta = _read_meta()
    return bool(meta) and meta.get("restore_offer_handled") != meta.get("backed_up_at")


def mark_restore_offer_handled():
    """Remember that the current backup was restored or skipped. A newer backup
    (a different backed_up_at) is offered again."""
    meta = _read_meta()
    if not meta:
        return
    meta["restore_offer_handled"] = meta.get("backed_up_at")
    meta_path = os.path.join(BACKUP_ROOT, "backup_info.json")
    try:
        atomic_write(meta_path, json.dumps(meta, indent=2).encode("utf-8"))
    except OSError as ex:
        _log.warning("save backup: could not record the restore answer: %s", ex)


def clear_backups(on_progress=None):
    """Remove all save backups."""
    if on_progress is None:
        on_progress = lambda msg: None
    if os.path.isdir(BACKUP_ROOT):
        shutil.rmtree(BACKUP_ROOT, ignore_errors=True)
        on_progress("Save backups cleared.")
        _log.info("save backups cleared")


# ── CLI for manual use / uninstaller ──────────────────────────────────────────

if __name__ == "__main__":
    import sys
    action = sys.argv[1] if len(sys.argv) > 1 else "backup"
    steam = sys.argv[2] if len(sys.argv) > 2 else STEAM_ROOT_DEFAULT()

    def _print(msg):
        print(msg)

    if action == "backup":
        failures = []
        result = backup_saves(steam_root=steam, on_progress=_print, failures=failures)
        if result:
            print(f"\nBacked up {len(result)} group(s) to {BACKUP_ROOT}")
        else:
            print("\nNo saves to back up.")
        if failures:
            # The uninstaller must not claim success or delete player data
            print(f"\nNOT backed up: {', '.join(dict.fromkeys(failures))}")
            sys.exit(2)
    elif action == "restore":
        result = restore_saves(steam_root=steam, on_progress=_print)
        if result:
            print(f"\nRestored {len(result)} group(s)")
    elif action == "clear":
        clear_backups(on_progress=_print)
    else:
        print(f"Usage: {sys.argv[0]} [backup|restore|clear] [steam_root]")
