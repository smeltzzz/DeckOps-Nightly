"""
depot_downgrade.py - Unified 32-bit depot downgrade helper

Activision pushed a 64-bit update for MW3 that breaks community
client compatibility (Plutonium). This module detects 64-bit installs, assists the user
through either an automated QR-code login flow (via DepotDownloader)
or a manual Steam console paste flow, and merges the 32-bit depot
files over the game directory.

Only applies to Steam-sourced installs. Own-source installs are
unaffected since users provide their own files.
"""

import json
import os
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import threading
import time
import zipfile

from log import get_logger, redact_also
from net import download, github_asset
from steam_common import write_json

_log = get_logger(__name__)

# --- Game configurations

# Each game config defines the depots needed for a 32-bit downgrade.

GAME_CONFIGS = {
    "iw5": {
        "name": "Modern Warfare 3",
        "app_id": 42680,
        "depots": (
            {"depot": 42681, "manifest": "5651167211650965131"},
            {"depot": 42682, "manifest": "2661317971072643596", "app": 42690},
            {"depot": 42683, "manifest": "1595601894688570808", "app": 42690},
            {"depot": 42691, "manifest": "4104640605720756125", "app": 42690},
            # Dedicated Server only; app 42750 also lists 42682/42683, so a
            # DS-only install fetches its whole set under the DS license.
            {"depot": 42751, "manifest": "9089183337461621316", "app": 42750},
        ),
        "depot_ids": (42681, 42682, 42683, 42691, 42751),
        "depot_cmds": (
            "download_depot 42680 42681 5651167211650965131",
            "download_depot 42690 42682 2661317971072643596",
            "download_depot 42690 42683 1595601894688570808",
            "download_depot 42690 42691 4104640605720756125",
            "download_depot 42750 42751 9089183337461621316",
        ),
        "ds_app_id": 42750,
        "ds_depot_ids": (42682, 42751, 42683),
        "detection_exe": "iw5sp.exe",
        "marker_file": os.path.join("main", "iw_00.iwd"),
        "marker_threshold": 380 * 1024 * 1024,
        "sp_depot_id": 42681,
        "dlc": {
            "1": {
                "name": "Collection 1",
                "app": 42690, "depot": 42695,
                "manifest": "9005316271397236436",
                "marker": os.path.join("zone", "dlc", "mp_overwatch.ff"),
                "marker_size": 77324309,
            },
            "2": {
                "name": "Collection 2",
                "app": 42690, "depot": 42696,
                "manifest": "2478272765185873756",
                "marker": os.path.join("zone", "dlc", "mp_cement.ff"),
                "marker_size": 94543893,
            },
            "3": {
                "name": "Collection 3 (Chaos Pack)",
                "app": 42690, "depot": 42697,
                "manifest": "5810618727794750362",
                "marker": os.path.join("zone", "dlc", "mp_crosswalk_ss.ff"),
                "marker_size": 74227733,
            },
            "4": {
                "name": "Collection 4 (Final Assault)",
                "app": 42690, "depot": 42698,
                "manifest": "5997898371746217629",
                "marker": os.path.join("zone", "dlc", "mp_shipbreaker.ff"),
                "marker_size": 80756757,
            },
        },
    },
}


# --- DepotDownloader paths

DEPOTDOWNLOADER_DIR = os.path.expanduser(
    "~/.local/share/deckops/depotdownloader"
)
DEPOTDOWNLOADER_BIN = os.path.join(DEPOTDOWNLOADER_DIR, "DepotDownloader")

REQUIRED_FREE_SPACE_GB = 15


# --- Detection

def is_pe_64bit(exe_path: str) -> bool | None:
    """
    Read the PE header of a Windows exe to determine bitness.
    Returns True (64-bit), False (32-bit), or None (not a valid PE).
    """
    try:
        with open(exe_path, "rb") as f:
            if f.read(2) != b"MZ":
                return None
            f.seek(0x3C)
            pe_offset = struct.unpack("<I", f.read(4))[0]
            f.seek(pe_offset)
            if f.read(4) != b"PE\0\0":
                return None
            machine = struct.unpack("<H", f.read(2))[0]
            if machine == 0x8664:
                return True
            if machine == 0x014C:
                return False
            return None
    except (OSError, struct.error) as ex:
        _log.warning("PE header check failed for %s: %s", exe_path, ex)
        return None


# --- Downgrade receipt
#
# After a merge, deckops_depot.json in the game folder records every file the
# old depots put there and its size. That is the single source of truth for
# "already downgraded" for all games: it survives a DeckOps config reset, and
# a Steam update/verify shows up as missing or resized files.
# Only data files are compared: mod clients and the DeckOps wrapper overwrite
# exes/dlls (iw5mp.exe, iw5mp_server.exe, ...), which must not count as an upgrade.

RECEIPT_NAME = "deckops_depot.json"
_UNCHECKED_EXTS = (".exe", ".dll", ".asi", ".ini", ".cfg", ".txt", ".json", ".log")

# MW3 depot files live in a downgrade/ subfolder so the 64-bit
# Steam install stays intact and Steam Verify never re-corrupts it.
_IW5_SUBDIR = "downgrade"


def plut_game_dir(game_key: str, install_dir: str, source: str = "steam") -> str:
    """Game dir Plutonium should load. Steam MW3 plays from downgrade/."""
    if game_key in ("iw5mp", "iw5mp_ds") and source != "own" and install_dir:
        return os.path.join(install_dir, _IW5_SUBDIR)
    return install_dir


def _merge_dir(game_id: str, install_dir: str) -> str:
    if game_id == "iw5":
        return os.path.join(install_dir, _IW5_SUBDIR)
    return install_dir


def _receipt_path(game_id: str, install_dir: str) -> str:
    return os.path.join(_merge_dir(game_id, install_dir), RECEIPT_NAME)


def _write_receipt(game_id: str, install_dir: str, merged: dict, incomplete: bool = False):
    from datetime import datetime
    path = _receipt_path(game_id, install_dir)
    data = {}
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        pass
    # Valid JSON that isn't a receipt (a list, null, files as a list) is replaced too
    if (not isinstance(data, dict) or data.get("game_id") != game_id
            or not isinstance(data.get("files"), dict)):
        data = {"game_id": game_id, "files": {}}
    data["files"].update(merged)
    data["incomplete"] = incomplete
    data["manifests"] = {str(d["depot"]): d["manifest"] for d in GAME_CONFIGS[game_id]["depots"]}
    data["updated_at"] = datetime.now().isoformat()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_json(path, data, indent=1)
        _log.info("Wrote downgrade receipt for %s (%d files)", game_id, len(data["files"]))
    except OSError as ex:
        _log.warning("Could not write downgrade receipt %s: %s", path, ex)


def clear_receipt(game_id: str, install_dir: str):
    try:
        os.remove(_receipt_path(game_id, install_dir))
    except FileNotFoundError:
        pass
    except OSError as ex:
        _log.warning("Could not remove downgrade receipt: %s", ex)


def _receipt_status(game_id: str, install_dir: str):
    """True = receipt matches the files on disk, False = files changed since
    (Steam update/verify), None = no usable receipt (install predates receipts)."""
    target = _merge_dir(game_id, install_dir)
    try:
        with open(_receipt_path(game_id, install_dir)) as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as ex:
        _log.warning("Unreadable downgrade receipt in %s: %s", target, ex)
        return None
    if (not isinstance(data, dict) or data.get("game_id") != game_id
            or not isinstance(data.get("files"), dict) or not data["files"]):
        return None
    if data.get("incomplete"):
        return False
    files = {rf: sz for rf, sz in data["files"].items() if not rf.lower().endswith(_UNCHECKED_EXTS)}
    if not files:
        files = data["files"]
    for rf, size in files.items():
        p = os.path.join(target, rf)
        try:
            if os.path.getsize(p) != size:
                _log.info("%s receipt mismatch: %s size changed", game_id, rf)
                return False
        except OSError:
            _log.info("%s receipt mismatch: %s missing", game_id, rf)
            return False
    return True


def is_downgrade_needed(game_id: str, install_dir: str) -> bool:
    """
    Check whether a game install needs older depot files. The receipt written
    by merge_depots decides for every game; installs from before receipts
    fall back to the old per-game checks.
    """
    if game_id not in GAME_CONFIGS:
        return False
    status = _receipt_status(game_id, install_dir)
    if status is not None:
        _log.debug("%s receipt check -> %s", GAME_CONFIGS[game_id]["name"],
                   "downgraded" if status else "files changed, downgrade needed")
        return not status
    return _legacy_downgrade_needed(game_id, install_dir)


def _legacy_downgrade_needed(game_id: str, install_dir: str) -> bool:
    """Pre-receipt detection: marker size (MW3), PE header (MW2)."""
    cfg = GAME_CONFIGS.get(game_id)
    if not cfg:
        return False

    # MW3: depot files live in downgrade/ subfolder. If the folder
    # doesn't exist yet, the downgrade hasn't been done.
    if game_id == "iw5":
        dg_dir = _merge_dir("iw5", install_dir)
        if not os.path.isdir(dg_dir):
            _log.debug("MW3 downgrade/ folder missing -> needed")
            return True
        marker = os.path.join(dg_dir, cfg["marker_file"])
        if os.path.isfile(marker):
            try:
                size = os.path.getsize(marker)
                is_64 = size > cfg["marker_threshold"]
                _log.debug("MW3 downgrade/ marker size: %d -> %s",
                           size, "64-bit" if is_64 else "32-bit")
                return is_64
            except OSError as ex:
                _log.warning("Failed to stat marker %s: %s", marker, ex)
        return True

    # Marker file check (other games with markers)
    if cfg.get("marker_file") and cfg.get("marker_threshold"):
        marker = os.path.join(install_dir, cfg["marker_file"])
        if os.path.isfile(marker):
            try:
                size = os.path.getsize(marker)
                is_64 = size > cfg["marker_threshold"]
                _log.debug("%s marker size: %d -> %s",
                           cfg["name"], size, "64-bit" if is_64 else "32-bit")
                return is_64
            except OSError as ex:
                _log.warning("Failed to stat marker %s: %s", marker, ex)

    # PE header check on detection exe (try alt if primary missing)
    for exe_key in ("detection_exe", "detection_exe_alt"):
        exe_name = cfg.get(exe_key)
        if not exe_name:
            continue
        exe = os.path.join(install_dir, exe_name)
        if os.path.isfile(exe):
            result = is_pe_64bit(exe)
            _log.debug("%s PE check on %s: %s",
                       cfg["name"], exe_name,
                       {True: "64-bit", False: "32-bit", None: "unknown"}.get(result))
            return result is True

    return False


def detect_dlc_status(game_id: str, install_dir: str) -> dict:
    """
    Check DLC marker files for a game. Returns dict keyed by DLC key:
      "ok"      - marker present and correct size
      "missing" - not installed
      "wrong"   - installed but wrong size (needs downgrade)

    Only works for games with marker-based DLC detection (MW3).
    For games without markers, returns empty dict.
    """
    cfg = GAME_CONFIGS.get(game_id)
    if not cfg:
        return {}
    status = {}
    for key, dlc in cfg.get("dlc", {}).items():
        marker = dlc.get("marker")
        if not marker:
            continue
        target = _merge_dir(game_id, install_dir)
        marker_path = os.path.join(target, marker)
        if not os.path.isfile(marker_path):
            status[key] = "missing"
        else:
            try:
                actual = os.path.getsize(marker_path)
                expected = dlc.get("marker_size")
                if expected and actual == expected:
                    status[key] = "ok"
                else:
                    status[key] = "wrong"
            except OSError:
                status[key] = "missing"
    return status


def detect_installed_dlc(game_id: str, steam_root: str) -> list[str]:
    """
    Parse the game's appmanifest to find which DLC packs are installed.
    Steam tracks installed DLC depots under InstalledDepots with a
    "dlcappid" field. Returns list of DLC keys from GAME_CONFIGS that
    are present on disk.
    """
    cfg = GAME_CONFIGS.get(game_id)
    if not cfg:
        return []

    dlc_map = cfg.get("dlc", {})
    if not dlc_map:
        return []

    # Build reverse lookup: dlc app_id -> dlc key
    # Some games use the DLC depot ID as the dlcappid in the manifest
    appid_to_key = {}
    for key, dlc in dlc_map.items():
        dlc_app = dlc.get("app")
        dlc_depot = dlc.get("depot")
        if dlc_app:
            appid_to_key[str(dlc_app)] = key
        if dlc_depot:
            appid_to_key[str(dlc_depot)] = key

    # Find the appmanifest for the MP app (DLC is tracked there)
    from detect_games import _all_library_dirs
    found_keys = set()

    for steamapps_dir in _all_library_dirs(steam_root):
        # DLC depots may be under the base app or the MP app manifest
        for check_app in {cfg["app_id"]}:
            acf = os.path.join(steamapps_dir, f"appmanifest_{check_app}.acf")
            if not os.path.isfile(acf):
                continue
            try:
                with open(acf, "r", errors="replace") as f:
                    content = f.read()
                for m in re.finditer(r'"dlcappid"\s+"(\d+)"', content):
                    dlc_appid = m.group(1)
                    if dlc_appid in appid_to_key:
                        found_keys.add(appid_to_key[dlc_appid])
            except OSError as ex:
                _log.warning("Failed to read %s: %s", acf, ex)

    # Also check the MP app manifest if different from base
    mp_apps = {d.get("app") for d in cfg["depots"] if d.get("app")}
    for mp_app in mp_apps:
        if mp_app == cfg["app_id"]:
            continue
        for steamapps_dir in _all_library_dirs(steam_root):
            acf = os.path.join(steamapps_dir, f"appmanifest_{mp_app}.acf")
            if not os.path.isfile(acf):
                continue
            try:
                with open(acf, "r", errors="replace") as f:
                    content = f.read()
                for m in re.finditer(r'"dlcappid"\s+"(\d+)"', content):
                    dlc_appid = m.group(1)
                    if dlc_appid in appid_to_key:
                        found_keys.add(appid_to_key[dlc_appid])
            except OSError as ex:
                _log.warning("Failed to read %s: %s", acf, ex)

    result = sorted(found_keys)
    if result:
        _log.info("%s installed DLC: %s", cfg["name"],
                  ", ".join(dlc_map[k]["name"] for k in result))
    return result


# --- Disk space

def check_free_space_gb(path: str) -> float:
    try:
        st = os.statvfs(path)
        return (st.f_bavail * st.f_frsize) / (1024 ** 3)
    except OSError:
        return 0.0


def has_enough_space(path: str, need_gb: float = None) -> bool:
    return check_free_space_gb(path) >= (REQUIRED_FREE_SPACE_GB if need_gb is None else need_gb)


# A fixed 15 GB can be too little for games whose old depots are most of the
# game: the download ran out of space hours in. Steam's appmanifest lists the size of every installed
# depot (InstalledDepots); the old manifests of the same depot ids are about
# the same size, so their sum is the room the download needs.
SPACE_MARGIN_GB = 2


def installed_depot_sizes(steam_root: str, app_ids) -> dict:
    """{depot_id: size in bytes} from the InstalledDepots of these apps'
    appmanifests in every Steam library."""
    from detect_games import _all_library_dirs
    sizes = {}
    for steamapps_dir in _all_library_dirs(steam_root):
        for app in dict.fromkeys(str(a) for a in app_ids):
            acf = os.path.join(steamapps_dir, f"appmanifest_{app}.acf")
            try:
                with open(acf, "r", errors="replace") as f:
                    content = f.read()
            except OSError:
                continue
            m = re.search(r'"InstalledDepots"\s*\{', content)
            if not m:
                continue
            # The block's own closing brace (depot blocks inside are flat)
            depth, end = 1, m.end()
            while end < len(content) and depth:
                depth += {"{": 1, "}": -1}.get(content[end], 0)
                end += 1
            for dm in re.finditer(r'"(\d+)"\s*\{([^{}]*)\}', content[m.end():end]):
                sm = re.search(r'"size"\s*"(\d+)"', dm.group(2))
                if sm:
                    depot = int(dm.group(1))
                    sizes[depot] = max(sizes.get(depot, 0), int(sm.group(1)))
    return sizes


def required_space_gb(steam_root: str, depots, default_app: int = None) -> float:
    """Free space (GB) a downgrade of these depots needs: the size Steam
    reports for them, plus a margin, never less than REQUIRED_FREE_SPACE_GB."""
    apps = {d.get("app") or default_app for d in depots} - {None}
    try:
        sizes = installed_depot_sizes(steam_root, apps) if steam_root else {}
    except Exception as ex:
        _log.warning("depot size lookup failed: %s", ex)
        sizes = {}
    total = sum(sizes.get(int(d["depot"]), 0) for d in depots) / (1024 ** 3)
    need = max(float(REQUIRED_FREE_SPACE_GB), total + SPACE_MARGIN_GB) if total else float(REQUIRED_FREE_SPACE_GB)
    return round(need, 1)


def estimate_space_gb(game_id: str, steam_root: str) -> float:
    """required_space_gb for a typical downgrade of game_id (all its depots
    except MW3 SP/DS-only, plus its installed DLC) -- for the pre-install check."""
    cfg = GAME_CONFIGS.get(game_id)
    if not cfg:
        return float(REQUIRED_FREE_SPACE_GB)
    skip = {cfg.get("sp_depot_id"), 42751} if game_id == "iw5" else set()
    depots = [d for d in cfg["depots"] if d["depot"] not in skip]
    try:
        for key in detect_installed_dlc(game_id, steam_root):
            depots.append(cfg["dlc"][key])
    except Exception:
        # The space estimate then leaves the installed DLC out.
        _log.debug("could not detect installed DLC for %s", game_id, exc_info=True)
    return required_space_gb(steam_root, depots, cfg["app_id"])


# --- Depot staging

def find_depot_staging(steam_root: str, app_id: int) -> str | None:
    """
    Locate the depot staging directory after a download_depot command.
    Steam places downloaded depots under its internal steamapps/content/.
    """
    candidates = [
        os.path.join(steam_root, "ubuntu12_32", "steamapps", "content",
                     f"app_{app_id}"),
        os.path.join(steam_root, "steamapps", "content",
                     f"app_{app_id}"),
    ]
    for c in candidates:
        if os.path.isdir(c):
            _log.debug("Found depot staging at %s", c)
            return c
    return None


def find_depot_stagings(steam_root: str, app_ids) -> list:
    """
    Every staging directory for the given apps. Steam saves
    `download_depot <app> <depot> ...` under content/app_<app>, and a job
    requests depots under several apps (MW3: 42680 SP, 42690 MP + DLC,
    42750 DS). Looking only in the base app's
    folder left the MP, server and DLC depots unmerged.
    """
    found = []
    for app_id in dict.fromkeys(app_ids):      # keep order, drop duplicates
        for c in (os.path.join(steam_root, "ubuntu12_32", "steamapps", "content", f"app_{app_id}"),
                  os.path.join(steam_root, "steamapps", "content", f"app_{app_id}")):
            if os.path.isdir(c) and c not in found:
                _log.debug("Found depot staging at %s", c)
                found.append(c)
    return found


# --- Steam console helpers

def open_steam_console():
    from wrapper import launch_steam
    launch_steam("steam://open/console")


def open_steam_install(appid: int):
    from wrapper import launch_steam
    launch_steam(f"steam://install/{appid}")


def copy_to_clipboard(text: str) -> bool:
    """Copy text with wl-copy or xclip. True if a helper took it, False if none did."""
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
        proc = None
        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            proc.communicate(input=text.encode("utf-8"), timeout=5)
            if proc.returncode == 0:
                _log.debug("Copied to clipboard via %s", cmd[0])
                return True
        except (OSError, subprocess.TimeoutExpired):
            # A helper that didn't finish must not be left running
            if proc is not None and proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            continue
    _log.warning("Could not copy to clipboard (no wl-copy or xclip)")
    return False


# --- DepotDownloader management


def _safe_extractall_zip(zf: zipfile.ZipFile, dest: str):
    """extractall that can't write outside dest.

    The zip comes from a GitHub release, checked against GitHub's sha256 asset
    digest when the API returns one. Same rule as ge_proton._safe_extractall: no absolute or ../../
    member names, no links pointing outside dest.
    """
    root = os.path.realpath(dest)

    def inside(path: str) -> bool:
        real = os.path.realpath(path)
        return real == root or real.startswith(root + os.sep)

    for info in zf.infolist():
        target = os.path.join(dest, info.filename)
        parts = info.filename.replace("\\", "/").split("/")
        if os.path.isabs(info.filename) or ".." in parts or not inside(target):
            raise RuntimeError(f"unsafe path in DepotDownloader archive: {info.filename!r}")
        # A Unix symlink's target is the payload; the type is in the mode bits
        if stat.S_ISLNK(info.external_attr >> 16):
            link = zf.read(info).decode("utf-8", "replace")
            if os.path.isabs(link) or not inside(os.path.join(os.path.dirname(target), link)):
                raise RuntimeError(
                    f"unsafe link in DepotDownloader archive: {info.filename!r} -> {link!r}")
    zf.extractall(dest)


def ensure_depotdownloader(on_progress=None) -> str:
    def prog(msg):
        _log.info(msg)
        if on_progress:
            on_progress(msg)

    if os.path.isfile(DEPOTDOWNLOADER_BIN) and os.access(
        DEPOTDOWNLOADER_BIN, os.X_OK
    ):
        prog("DepotDownloader already present.")
        return DEPOTDOWNLOADER_BIN

    os.makedirs(DEPOTDOWNLOADER_DIR, exist_ok=True)
    zip_path = os.path.join(DEPOTDOWNLOADER_DIR, "dd.zip")

    prog("Fetching DepotDownloader release info...")
    try:
        from detect_hw import is_arm
        _dd_arch = "linux-arm64" if is_arm() else "linux-x64"
        # GitHub computes a sha256 digest for every release asset uploaded since
        # June 2025; download() verifies it whenever the API returns one.
        dl_url, digest = github_asset("SteamRE/DepotDownloader", f"{_dd_arch}.zip")
    except Exception as ex:
        raise RuntimeError(f"Failed to get DepotDownloader release: {ex}") from ex
    if not digest:
        raise RuntimeError("Could not verify the DepotDownloader release (GitHub published "
                           "no digest). Nothing was changed; try again shortly.")

    prog("Downloading DepotDownloader...")
    download(dl_url, zip_path, label="DepotDownloader", digest=digest)

    prog("Extracting DepotDownloader...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        _safe_extractall_zip(zf, DEPOTDOWNLOADER_DIR)
    try:
        os.remove(zip_path)             # the extracted copy is all that is used
    except OSError:
        pass

    # Check before chmod: a release that moves the binary into a subfolder used
    # to fail with a bare FileNotFoundError from chmod, so the message below
    # (which says where it looked) could never be shown.
    if not os.path.isfile(DEPOTDOWNLOADER_BIN):
        raise RuntimeError(
            f"DepotDownloader binary not found after extraction at "
            f"{DEPOTDOWNLOADER_BIN}"
        )
    os.chmod(DEPOTDOWNLOADER_BIN, 0o755)

    prog("DepotDownloader ready.")
    return DEPOTDOWNLOADER_BIN


def _depot_env() -> dict:
    """Keep .NET's saved Steam login inside this DeckOps download, not in
    another app's shared IsolatedStorage directory."""
    home = os.path.join(DEPOTDOWNLOADER_DIR, ".home")
    data = os.path.join(home, ".local", "share")
    config = os.path.join(home, ".config")
    os.makedirs(data, exist_ok=True)
    os.makedirs(config, exist_ok=True)
    for path in (home, data, config):
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return {**os.environ, "HOME": home, "XDG_DATA_HOME": data,
            "XDG_CONFIG_HOME": config}


def _remove_saved_logins(since: float | None) -> int:
    """Count only logins in DepotDownloader's private home before removing it.
    `since` is kept for callers but must never authorize deleting a different
    app's account.config on the basis of its modification time."""
    home = os.path.join(DEPOTDOWNLOADER_DIR, ".home")
    count = 0
    for root in (os.path.join(home, ".local", "share", "IsolatedStorage"),
                 os.path.join(home, ".config", ".isolated-storage")):
        for _, _, files in os.walk(root):
            count += files.count("account.config")
    return count


def cleanup_depotdownloader(since: float | None = None) -> int:
    """Remove the downloader and its private login storage, never shared .NET data."""
    count = _remove_saved_logins(since)
    if os.path.isdir(DEPOTDOWNLOADER_DIR):
        try:
            shutil.rmtree(DEPOTDOWNLOADER_DIR)
            _log.info("Removed DepotDownloader at %s", DEPOTDOWNLOADER_DIR)
        except OSError as ex:
            _log.warning("Could not remove DepotDownloader and saved login: %s", ex)
            return -1
    return count


# --- QR-based depot download

_USERNAME_RE = re.compile(
    r"Success!.*-username\s+(\S+)\s+-remember-password"
)
_QR_CHARS = frozenset("█▀▄▐▌░▒▓ ")
_DD_ERROR_KEYWORDS = (
    "401", "access denied", "aborting",
    "result: 0", "no manifest request code",
    "unable to download", "not completely downloaded",
    "not available", "could not get depot key",
)


# DepotDownloader had no timeout at all: a stalled connection hung the install
# forever (the only way out was killing DeckOps). A depot can legitimately take
# hours, so this is a stall limit, not a total one: no new output AND no file
# in the download folder written to for this long. (DD sizes files up front and
# fills them in, so their modified time is the progress signal, not the size.)
DD_STALL_TIMEOUT = 15 * 60
DD_STALL_CHECK = 30

# QR logins are only retried this many times. The loop used to be bounded by
# `max_retries > 0`, and its single caller never passed the argument, so the
# "Max QR login retries reached" branch was dead: any failure the keyword list
# below did not recognise spun forever, one new QR code per pass.
MAX_QR_RETRIES = 4


def _newest_mtime(path: str) -> float:
    newest = 0.0
    for dirpath, _, files in os.walk(path):
        for f in files:
            try:
                newest = max(newest, os.path.getmtime(os.path.join(dirpath, f)))
            except OSError:
                pass
    return newest


def _watch_stall(proc, staging_dir: str, last_output: list, stalled: list,
                 stop: threading.Event, timeout: float = None, check: float = None):
    """Kill proc once it has been silent and idle for the stall timeout."""
    timeout = DD_STALL_TIMEOUT if timeout is None else timeout
    check = DD_STALL_CHECK if check is None else check
    seen = _newest_mtime(staging_dir)
    last_activity = time.monotonic()
    while not stop.wait(check):
        newest = _newest_mtime(staging_dir)
        if newest > seen:
            seen = newest
            last_activity = time.monotonic()
        if time.monotonic() - max(last_activity, last_output[0]) > timeout:
            stalled[0] = True
            _log.warning("DepotDownloader stalled for %ds, stopping it", int(timeout))
            from proc import terminate_tree
            terminate_tree(proc)
            return


def _is_qr_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    block_count = sum(1 for c in stripped if c in _QR_CHARS)
    return block_count > len(stripped) * 0.5


def qr_text_to_pixmap(qr_text: str, scale: int = 6):
    try:
        from qt import QImage, QPixmap, qRgb

        lines = qr_text.split("\n")
        if not lines:
            return None

        qr_lines = [l for l in lines if "█" in l]
        if not qr_lines:
            return None

        min_col = min(line.find("█") for line in qr_lines)
        max_col = max(
            max(i for i, c in enumerate(line) if c == "█")
            for line in qr_lines
        ) + 1

        height = len(qr_lines)
        char_width = max_col - min_col
        width = (char_width + 1) // 2

        quiet = 4
        img_w = (width + quiet * 2) * scale
        img_h = (height + quiet * 2) * scale

        white = qRgb(255, 255, 255)
        black = qRgb(0, 0, 0)

        img = QImage(img_w, img_h, QImage.Format.Format_RGB32)
        img.fill(white)

        for row_idx, line in enumerate(qr_lines):
            for mod_idx in range(width):
                src_col = min_col + mod_idx * 2
                if src_col < len(line) and line[src_col] == "█":
                    px = (mod_idx + quiet) * scale
                    py = (row_idx + quiet) * scale
                    for dy in range(scale):
                        for dx in range(scale):
                            img.setPixel(px + dx, py + dy, black)

        return QPixmap.fromImage(img)

    except Exception as ex:
        _log.warning("Failed to convert QR text to pixmap: %s", ex)
        return None


class DownloadCancelled(Exception):
    """Raised by run_depot_download_qr when its cancel() callback returns True."""


def _watch_cancel(proc, cancel, stop_watch: threading.Event, interval: float = 0.25):
    # DepotDownloader can sit silent for minutes while it waits for a QR scan,
    # so a cancel checked only between output lines could take that long.
    while not stop_watch.wait(interval):
        if proc.poll() is not None:
            return
        try:
            cancelled = cancel()
        except Exception:
            _log.debug("cancel check failed", exc_info=True)
            continue
        if cancelled:
            from proc import terminate_tree
            terminate_tree(proc)
            return


def _reset_depot_home():
    """Drop any saved Steam login left by a previous crash before a new QR run."""
    home = os.path.join(DEPOTDOWNLOADER_DIR, ".home")
    if os.path.isdir(home):
        try:
            shutil.rmtree(home)
        except OSError as ex:
            _log.warning("Could not clear previous DepotDownloader login store: %s", ex)


def run_depot_download_qr(
    staging_dir: str,
    depot_info: dict,
    on_qr,
    on_auth_success,
    on_progress,
    on_log,
    app_id: int | None = None,
    username: str | None = None,
    max_retries: int | None = MAX_QR_RETRIES,
    cancel=None,
) -> str | None:
    """
    Run DepotDownloader for a single depot with QR code authentication.

    app_id overrides the depot_info's own "app" key if provided; falls
    back to depot_info["app"] then the caller must ensure one is set.

    max_retries caps the QR re-logins (0 = no retry, None = no cap), so an
    error DepotDownloader words differently than _DD_ERROR_KEYWORDS expects
    cannot leave the user in an endless "QR code expired" loop whose only
    exit is killing DeckOps.

    Returns None on failure. On success it returns the username to reuse for
    the next depot, or "" when DepotDownloader did not print one (the caller
    then logs the next depot in by QR again).

    cancel, if given, is polled about four times a second; once it returns
    True, DepotDownloader is killed and DownloadCancelled is raised (never
    swallowed into a None "failure"), so the caller can report a skip.
    """
    def _cancelled() -> bool:
        if cancel is None:
            return False
        try:
            return bool(cancel())
        except Exception:
            return False

    _reset_depot_home()
    os.makedirs(staging_dir, exist_ok=True)

    effective_app = depot_info.get("app") or app_id
    if not effective_app:
        on_log("No app_id for depot download")
        return None

    attempt = 0
    while True:
        attempt += 1
        if _cancelled():
            raise DownloadCancelled()

        cmd = [
            DEPOTDOWNLOADER_BIN,
            "-app", str(effective_app),
            "-depot", str(depot_info["depot"]),
            "-manifest", depot_info["manifest"],
            "-dir", staging_dir,
            "-remember-password",
            "-max-downloads", "25",
        ]

        if username:
            cmd.extend(["-username", username])
        else:
            cmd.append("-qr")

        if attempt > 1:
            on_log(f"Retrying QR login (attempt {attempt})...")
        else:
            on_log(f"Running: DepotDownloader -depot {depot_info['depot']} ...")
        _log.info("DepotDownloader command: %s", " ".join(cmd))

        captured_username = None
        auth_succeeded = False
        downloaded = False
        qr_expired = False
        error_lines = []
        last_output = [time.monotonic()]
        stalled = [False]
        stop_watch = threading.Event()

        proc = None
        try:
            from proc import popen as _managed_popen
            proc = _managed_popen(
                cmd,
                # Never DeckOps' own stdin: a password or Steam Guard prompt would wait
                # on whatever terminal started it. With nothing to read it fails fast.
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                # Not strict: one invalid UTF-8 byte in its output (a game or
                # account name) raised mid-read and failed the whole download
                encoding="utf-8", errors="replace",
                bufsize=1,
                cwd=DEPOTDOWNLOADER_DIR,
                env=_depot_env(),
            )
            threading.Thread(target=_watch_stall, daemon=True,
                             args=(proc, staging_dir, last_output, stalled, stop_watch)).start()
            if cancel is not None:
                threading.Thread(target=_watch_cancel, daemon=True,
                                 args=(proc, cancel, stop_watch)).start()

            qr_lines = []
            reading_qr = False

            for line in proc.stdout:
                last_output[0] = time.monotonic()
                line = line.rstrip("\n\r")

                if "QR code has changed" in line or (
                    "Use the Steam Mobile App" in line
                ):
                    _log.debug("DD: Steam sign-in challenge received")
                    reading_qr = True
                    qr_lines = []
                    continue

                if reading_qr:
                    if _is_qr_line(line):
                        # The QR is a live Steam sign-in credential. It is shown to
                        # the player and must never reach the persistent support log.
                        qr_lines.append(line)
                        continue
                    elif qr_lines:
                        qr_text = "\n".join(qr_lines)
                        on_qr(qr_text)
                        qr_lines = []
                        reading_qr = False

                m = _USERNAME_RE.search(line)
                if m:
                    captured_username = m.group(1)
                    redact_also(captured_username)
                    _log.debug("DD: Steam sign-in succeeded as %s", captured_username)
                    auth_succeeded = True
                    on_auth_success(captured_username)
                    on_log("QR authentication successful.")
                    continue

                _log.debug("DD: %s", line)
                if "Got depot key" in line:
                    downloaded = True
                    on_progress(f"Downloading depot {depot_info['depot']}...")
                    on_log(line)
                elif "%" in line and ("download" in line.lower() or
                                      "/" in line):
                    downloaded = True
                    on_progress(line.strip())
                else:
                    low = line.lower()
                    if "total downloaded" in low or "download complete" in low:
                        downloaded = True
                    if "qr" in low and ("expired" in low or "timed out" in low):
                        qr_expired = True
                    stripped = line.strip()
                    if stripped and not _is_qr_line(line):
                        error_lines.append(stripped)
                        on_log(line)

            proc.wait()
            stop_watch.set()

            if _cancelled():
                raise DownloadCancelled()

            if stalled[0]:
                on_log(f"DepotDownloader stopped responding (no progress for "
                       f"{DD_STALL_TIMEOUT // 60} minutes) and was stopped. "
                       "Check your connection and try again.")
                return None

            if proc.returncode == 0 and (auth_succeeded or username):
                on_log(f"Depot {depot_info['depot']} download complete.")
                return captured_username or username

            if username:
                on_log(f"DepotDownloader exited with code {proc.returncode}")
                for el in error_lines[-10:]:
                    on_log(f"  {el}")
                return None

            real_error = any(
                any(kw in el.lower() for kw in _DD_ERROR_KEYWORDS)
                for el in error_lines
            )

            # A clean exit that downloaded the depot is a success even when
            # DepotDownloader never printed its "Success! ... -username X
            # -remember-password" hint (versions word it differently, or skip it
            # when nothing new is remembered). Treating that as an expired QR
            # code re-ran the whole download up to MAX_QR_RETRIES times and then
            # reported failure. "" (not None) tells the caller it succeeded but
            # there is no username to reuse, so its next depot logs in by QR.
            if (proc.returncode == 0 and downloaded and not real_error
                    and not qr_expired):
                on_log(f"Depot {depot_info['depot']} download complete.")
                return captured_username or ""

            if real_error or (auth_succeeded and proc.returncode != 0):
                on_log(f"DepotDownloader failed (exit code {proc.returncode}).")
                for el in error_lines[-10:]:
                    on_log(f"  {el}")
                if auth_succeeded:
                    on_log(
                        "Authentication succeeded but the download was "
                        "denied. Your Steam account may not own this game."
                    )
                return None

            if downloaded and not qr_expired:
                # It got past login and started downloading, then failed: a new
                # QR code would not help, and the partial files stay for a retry.
                on_log(f"DepotDownloader stopped during the download (exit code {proc.returncode}).")
                for el in error_lines[-10:]:
                    on_log(f"  {el}")
                return None

            # `0` means "do not retry" and None means "no cap": the old
            # `max_retries > 0` test turned both into an endless loop.
            if max_retries is not None and attempt >= max_retries:
                on_log("Max QR login retries reached.")
                return None

            on_log("QR code expired. Generating a new one...")

        except DownloadCancelled:
            raise
        except Exception as ex:
            if _cancelled():
                # A callback raised because the user cancelled (or the read broke
                # when the watcher killed DepotDownloader): a skip, not a failure.
                raise DownloadCancelled() from ex
            on_log(f"DepotDownloader error: {ex}")
            _log.exception("DepotDownloader failed")
            return None
        finally:
            stop_watch.set()
            # Never leave DepotDownloader running: an exception while reading
            # its output used to keep the download alive in the background,
            # holding the staging directory the caller then failed on.
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=30)
                except (OSError, subprocess.TimeoutExpired):
                    _log.warning("could not stop DepotDownloader (pid %s)", proc.pid)
            stdout = getattr(proc, "stdout", None) if proc is not None else None
            close_stdout = getattr(stdout, "close", None)
            if callable(close_stdout):
                try:
                    close_stdout()
                except (OSError, ValueError):
                    _log.debug("could not close DepotDownloader output stream", exc_info=True)


# --- Merge helpers

def _is_dd_artifact(rel_path: str) -> bool:
    parts = rel_path.replace("\\", "/").split("/")
    if parts[0] == ".DepotDownloader":
        return True
    if rel_path.endswith(".manifest"):
        return True
    return False


def _cleanup_dd_artifacts(install_dir: str):
    dd_dir = os.path.join(install_dir, ".DepotDownloader")
    if os.path.isdir(dd_dir):
        try:
            shutil.rmtree(dd_dir, ignore_errors=True)
        except Exception:
            _log.debug("could not remove %s", dd_dir, exc_info=True)
    try:
        for fname in os.listdir(install_dir):
            if fname.endswith(".manifest"):
                os.remove(os.path.join(install_dir, fname))
    except Exception:
        _log.debug("could not remove leftover .manifest files in %s", install_dir, exc_info=True)


def _tree_files(src: str) -> list:
    """Relative paths of the depot files in src, without DepotDownloader's own."""
    rel_files = []
    for dirpath, _dirnames, filenames in os.walk(src):
        rel = os.path.relpath(dirpath, src)
        for fname in filenames:
            rf = fname if rel == "." else os.path.join(rel, fname)
            if not _is_dd_artifact(rf):
                rel_files.append(rf)
    return rel_files


def _tree_sizes(src: str) -> dict:
    """{relative path: size} for the depot files in src."""
    sizes = {}
    for rf in _tree_files(src):
        try:
            sizes[rf.replace(os.sep, "/")] = os.path.getsize(os.path.join(src, rf))
        except OSError:
            pass
    return sizes


# Each file is staged next to its destination under this suffix before the
# swap, so an interrupted merge leaves old-or-new files and a few of these,
# never a file that is simply missing.
_PENDING_SUFFIX = ".deckops-new"


def _merge_tree(src: str, dst: str, prog):
    """Move the staged depot files over the install, one atomic swap per file.

    This used to delete every destination file in one pass and move the new
    ones in a second. Between the two passes the game directory was
    incomplete, so a crash, a power cut or a full disk there left a game
    missing files and no receipt describing it -- and the legacy marker check
    then read the staged 32-bit downgrade folder as "already downgraded", so
    nothing offered to repair it and the user had to delete downgrade/ by
    hand. Staging next to the destination and renaming means every file is
    always either its old or its new version.
    """
    rel_files = _tree_files(src)
    total = len(rel_files)
    if total == 0:
        return {}

    # Leftovers from an interrupted merge; they are only ever our own files.
    for rf in rel_files:
        try:
            os.remove(os.path.join(dst, rf) + _PENDING_SUFFIX)
        except OSError:
            pass

    staged = []
    try:
        for i, rf in enumerate(rel_files, 1):
            src_file = os.path.join(src, rf)
            dst_file = os.path.join(dst, rf)
            pending = dst_file + _PENDING_SUFFIX
            os.makedirs(os.path.dirname(dst_file), exist_ok=True)
            try:
                shutil.move(src_file, pending)
            except BaseException:
                # A cross-drive move cut off by a full disk leaves a partial copy
                if os.path.isfile(src_file) and os.path.lexists(pending):
                    try:
                        os.remove(pending)
                    except OSError:
                        pass
                raise
            staged.append((pending, dst_file, src_file))
            if i % 25 == 0 or i == total:
                prog(f"Preparing files... {i}/{total}")
    except BaseException:
        # Nothing has replaced a game file yet. Hand the files already moved
        # out of the staging folder back to it: they used to stay behind as
        # .deckops-new files (gigabytes of them) nothing ever cleaned up, and
        # the retry then had to download the depots all over again.
        for pending, _dst_file, src_file in reversed(staged):
            try:
                shutil.move(pending, src_file)
            except OSError:
                _log.warning("could not return %s to the staging folder", pending)
        raise
    # Back up originals before the first replacement. Hard links on the game
    # filesystem cost no extra space; copying is the fallback for exFAT. On a
    # failed commit put both the old game files and the new depot staging back.
    backup_dir = tempfile.mkdtemp(prefix=".deckops_merge_", dir=dst)
    committed = []
    backed_up = {}
    keep_backups = False
    try:
        for i, (pending, dst_file, src_file) in enumerate(staged, 1):
            if os.path.lexists(dst_file):
                if not os.path.isfile(dst_file) or os.path.islink(dst_file):
                    raise ValueError(f"not a regular game file: {dst_file}")
                backup = os.path.join(backup_dir, str(i))
                try:
                    os.link(dst_file, backup)
                except OSError:
                    shutil.copy2(dst_file, backup)
                backed_up[dst_file] = backup
        for i, (pending, dst_file, src_file) in enumerate(staged, 1):
            os.replace(pending, dst_file)
            committed.append((dst_file, src_file))
            if i % 25 == 0 or i == total:
                prog(f"Moving files into place... {i}/{total}")
    except BaseException:
        restore_failed = False
        for dst_file, src_file in reversed(committed):
            try:
                shutil.move(dst_file, src_file)
            except OSError:
                restore_failed = True
            try:
                if dst_file in backed_up:
                    os.replace(backed_up[dst_file], dst_file)
            except OSError:
                restore_failed = True
        for pending, _dst_file, src_file in staged[len(committed):]:
            if os.path.lexists(pending):
                try:
                    shutil.move(pending, src_file)
                except OSError:
                    restore_failed = True
        if restore_failed:
            keep_backups = True
            _log.error("depot rollback incomplete; originals kept at %s", backup_dir)
        raise
    finally:
        if not keep_backups:
            shutil.rmtree(backup_dir, ignore_errors=True)

    merged = {}
    for rf in rel_files:
        try:
            merged[rf.replace(os.sep, "/")] = os.path.getsize(os.path.join(dst, rf))
        except OSError:
            pass
    return merged


def _depot_subdirs(staging_dir: str, order) -> list:
    """(depot_id, path) for every depot_<id> folder in staging_dir: the
    configured depots in their merge order first, then any others (DLC
    depots aren't in depot_ids and used to be deleted unmerged)."""
    try:
        found = {int(n[6:]): os.path.join(staging_dir, n) for n in os.listdir(staging_dir)
                 if n.startswith("depot_") and n[6:].isdigit()
                 and os.path.isdir(os.path.join(staging_dir, n))}
    except OSError:
        return []
    ids = [d for d in order if d in found] + sorted(d for d in found if d not in order)
    return [(d, found[d]) for d in ids]


def merge_depots(game_id: str, staging_dir, install_dir: str,
                 on_progress=None):
    """
    Merge 32-bit depot files into the game directory.

    MW3 (iw5) merges into a downgrade/ subfolder so the 64-bit Steam
    install stays intact. All other games merge directly into install_dir.

    staging_dir is one folder or a list of them (the manual path has one
    content/app_<id> folder per app the depots were requested under).
    Handles both manual path (depot_XXXXX subdirs) and QR path
    (files directly in staging_dir).
    """
    cfg = GAME_CONFIGS.get(game_id)
    if not cfg:
        raise ValueError(f"Unknown game_id: {game_id}")

    def prog(msg):
        _log.info(msg)
        if on_progress:
            on_progress(msg)

    staging_dirs = [staging_dir] if isinstance(staging_dir, str) else list(staging_dir)

    target = _merge_dir(game_id, install_dir)
    os.makedirs(target, exist_ok=True)

    # Record the files the merge is about to place BEFORE the install is
    # touched. If the merge is interrupted, _receipt_status no longer matches
    # the disk and the next run offers to repair; without this the receipt
    # was only written on success, so an interrupted merge left no receipt at
    # all and the legacy marker check called the half-merged install done.
    expected = {}
    for sdir in staging_dirs:
        subdirs = _depot_subdirs(sdir, cfg["depot_ids"])
        for path in ([path for _id, path in subdirs] if subdirs else [sdir]):
            expected.update(_tree_sizes(path))
    if expected:
        _write_receipt(game_id, install_dir, expected, incomplete=True)

    merged = {}
    for sdir in staging_dirs:
        subdirs = _depot_subdirs(sdir, cfg["depot_ids"])
        if subdirs:
            for depot_id, depot_path in subdirs:
                prog(f"Merging depot {depot_id} into {cfg['name']} install...")
                merged.update(_merge_tree(depot_path, target, prog))
                prog(f"Depot {depot_id} merged.")
        else:
            prog(f"Merging 32-bit files into {cfg['name']} install...")
            merged.update(_merge_tree(sdir, target, prog))
            prog("Merge complete.")

    if not merged:
        # Staging held nothing but DepotDownloader's own files (a run that
        # "succeeded" without fetching anything). This used to report success
        # and delete the staging folders, so the game was never downgraded.
        prog(f"WARNING: no depot files were found to merge into {cfg['name']}. "
             f"Nothing was changed; run the download again.")
        return False

    _write_receipt(game_id, install_dir, merged)

    _cleanup_dd_artifacts(target)

    prog("Cleaning up depot staging files...")
    for sdir in staging_dirs:
        try:
            shutil.rmtree(sdir, ignore_errors=True)
        except Exception as ex:
            prog(f"Could not remove staging dir {sdir}: {ex}")
    prog("Staging files removed.")

    # Post-merge sanity: MW3 skips this since the game root stays 64-bit
    # by design. Other games check their marker files.
    if game_id != "iw5" and cfg.get("marker_file") and _legacy_downgrade_needed(game_id, install_dir):
        clear_receipt(game_id, install_dir)
        prog(
            f"WARNING: {cfg['name']} still appears to be 64-bit after merge. "
            f"Try verifying game files in Steam, then run DeckOps again."
        )
        return False

    return True


def trim_iw5_duplicates(install_dir: str, on_progress=None) -> int:
    """
    Delete files from the MW3 game root that also exist in downgrade/.
    Saves disk by removing duplicate 64-bit copies that Plutonium no
    longer reads. Steam Verify restores them if the user wants vanilla
    SP back. Returns the number of files removed.

    Root .exe files are always kept: the Plutonium Steam wrapper replaces
    iw5mp.exe / iw5mp_server.exe in the root, and trim runs before the
    Plutonium install. Deleting them leaves nothing to wrap.
    """
    dg_dir = _merge_dir("iw5", install_dir)
    if not os.path.isdir(dg_dir):
        return 0

    def prog(msg):
        _log.info(msg)
        if on_progress:
            on_progress(msg)

    removed = 0
    for dirpath, _, filenames in os.walk(dg_dir):
        rel = os.path.relpath(dirpath, dg_dir)
        for fname in filenames:
            if fname == RECEIPT_NAME or fname.lower().endswith(".exe"):
                continue
            rf = fname if rel == "." else os.path.join(rel, fname)
            root_file = os.path.join(install_dir, rf)
            if os.path.isfile(root_file):
                try:
                    os.remove(root_file)
                    removed += 1
                except OSError:
                    pass
        if removed and removed % 25 == 0:
            prog(f"Trimming duplicate files... {removed} removed")

    # Clean empty dirs left behind in the game root
    for dirpath, dirnames, filenames in os.walk(install_dir, topdown=False):
        if dirpath == install_dir:
            continue
        # Nothing inside downgrade/ itself: the check above only spared that folder, so
        # empty folders the game or Plutonium expects in it (players/, admin/) went too
        if dirpath == dg_dir or dirpath.startswith(dg_dir + os.sep):
            continue
        if os.path.basename(dirpath) == _IW5_SUBDIR:
            continue
        if not filenames and not dirnames:
            try:
                os.rmdir(dirpath)
            except OSError:
                pass

    prog(f"Trimmed {removed} duplicate files from MW3 install")
    return removed


# Files the removed AlterWare SP mod (sp_mod.py) placed in the MW3 root
_IW5_SP_MOD_FILES = ("iw5-mod.exe", os.path.join("raw", "scripts", "sp", "_cp.gsc"))


def migrate_legacy_iw5(install_dir: str) -> bool:
    """
    Clean up an MW3 install downgraded in place by older DeckOps versions.
    Removes the stale root receipt and SP mod leftovers. Returns True if
    the root iw5sp.exe is still the CEG-less 32-bit depot exe, which only
    a Steam Verify of appid 42680 can fix.
    """
    receipt = os.path.join(install_dir, RECEIPT_NAME)
    try:
        with open(receipt) as f:
            old = json.load(f)
        if isinstance(old, dict) and old.get("game_id") == "iw5":
            os.remove(receipt)
            _log.info("Removed legacy MW3 root receipt %s", receipt)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as ex:
        _log.warning("Could not read legacy MW3 receipt %s: %s", receipt, ex)

    for rf in _IW5_SP_MOD_FILES:
        p = os.path.join(install_dir, rf)
        if os.path.isfile(p):
            try:
                os.remove(p)
                _log.info("Removed MW3 SP mod leftover %s", p)
            except OSError as ex:
                _log.warning("Could not remove %s: %s", p, ex)

    return iw5sp_needs_verify(install_dir)


def iw5sp_needs_verify(install_dir: str) -> bool:
    """True if the root iw5sp.exe is the CEG-less 32-bit depot exe left by
    an old in-place downgrade. Read-only; a Steam Verify of 42680 fixes it."""
    exe = os.path.join(install_dir, GAME_CONFIGS["iw5"]["detection_exe"])
    return os.path.isfile(exe) and is_pe_64bit(exe) is False
