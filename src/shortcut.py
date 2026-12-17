"""
shortcut.py — DeckOps non-Steam shortcut creator

Creates non-Steam game shortcuts in Steam for CoD4 Multiplayer (CoD4x only),
World at War Multiplayer (LCD only). These shortcuts point to the
original game exes in the Steam library and use the original compatdata
prefixes. CoD4R MP and WaW MP on OLED / Other run from the game's own Steam
tile instead (see mp_on_main_tile).

Shortcuts include:
  - Proper artwork (icon, grid, wide, hero, logo) from SteamGridDB
  - Correct compatdata prefix via launch options
  - Controller template assignment based on gyro mode
  - GE-Proton compat tool assignment
  - Steam Input enabled (AllowDesktopConfig)

Called at the end of InstallScreen._run() after client installation completes.
Must be called while Steam is closed.
"""

import os
import re
import shutil
import struct
import threading
import time

from identity import INSTALL_DIR, VENV_PYTHON, asset_url
from log import get_logger
from net import download

_log = get_logger(__name__)


# ── Paths ─────────────────────────────────────────────────────────────────────

from steam_common import (
    PROJECT_ROOT, default_steam_root,
    userdata_dir as _userdata_dir,
    compat_root as _compat_root,
    atomic_write as _atomic_write,
    backup_file as _backup_file,
    keep_original as _keep_original,
    calc_shortcut_appid as _calc_shortcut_appid,
    find_all_steam_uids as _find_all_steam_uids,
    get_deck_serial as _get_deck_serial,
    patch_configset as _patch_configset,
    shortcut_title_key as _shortcut_title_key,
)

ASSETS_DIR     = os.path.join(PROJECT_ROOT, "assets", "controllers")




# ── Shortcut definitions ──────────────────────────────────────────────────────

SHORTCUTS = {
    "cod4mp": {
        "name":            "Call of Duty 4: Modern Warfare - Multiplayer",
        "exe_name":        "iw3mp.exe",
        "game_appid":      "7940",
        "template_type":   "other",
        "icon_url":        "https://cdn2.steamgriddb.com/icon/59b109c700b500daa9ef3a6769bc8c6f.png",
        "grid_url":        "https://cdn2.steamgriddb.com/grid/ef334e3d937c406e95623fa641627a63.jpg",
        "wide_url":        "https://cdn2.steamgriddb.com/grid/b66c2356afe332554516c4ddc4708452.png",
        "hero_url":        "https://cdn2.steamgriddb.com/hero_thumb/95bc8e097e09212ec0160a7bc0b46fd6.jpg",
        "logo_url":        "https://cdn2.steamgriddb.com/logo_thumb/0440169a43de927753429dd69ca8c735.png",
        "icon_ext":        "png",
        "grid_ext":        "jpg",
        "wide_ext":        "png",
        "hero_ext":        "jpg",
        "logo_ext":        "png",
    },
    "t4mp": {
        "name":            "Call of Duty: World at War - Multiplayer",
        "exe_name":        "CoDWaWmp.exe",
        "game_appid":      "10090",
        "template_type":   "standard",
        "icon_url":        "https://cdn2.steamgriddb.com/icon/854d6fae5ee42911677c739ee1734486.png",
        "grid_url":        "https://cdn2.steamgriddb.com/grid/bb933c55afc6987ae406e48ff58786d6.png",
        "wide_url":        "https://cdn2.steamgriddb.com/thumb/a6a0076c7e1907a4555b17cc2a6ebc85.jpg",
        "hero_url":        "https://cdn2.steamgriddb.com/hero_thumb/e369853df766fa44e1ed0ff613f563bd.jpg",
        "logo_url":        "https://cdn2.steamgriddb.com/logo_thumb/0a32bfcf5c87aa42d2a0367c1f6bb17c.png",
        "icon_ext":        "png",
        "grid_ext":        "png",
        "wide_ext":        "jpg",
        "hero_ext":        "jpg",
        "logo_ext":        "png",
    },
}


# ── Own game shortcut definitions ─────────────────────────────────────────────
#
# Used when the user selects "My Own" on the source screen. DeckOps creates
# non-Steam shortcuts for games installed outside of Steam (CD, GOG, etc.)
# with canonical names so the appid is deterministic and controllable.
#
# Artwork credits (SteamGridDB): see README.md

OWN_SHORTCUTS = {
    "cod4sp": {
        "name":           "Call of Duty 4: Modern Warfare - Singleplayer",
        "template_type":  "standard",
        "icon_url":       "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/7940/b40c43b0b14b7e124553e0220581a1b9ef8e38bf.jpg",
        "grid_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/7940/library_600x900_2x.jpg",
        "wide_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/7940/header.jpg",
        "hero_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/7940/library_hero_2x.jpg",
        "logo_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/7940/logo_2x.png",
        "icon_ext": "jpg", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
    "cod4mp": {
        "name":           "Call of Duty 4: Modern Warfare - Multiplayer",
        "template_type":  "other",
        "icon_url":       "https://cdn2.steamgriddb.com/icon/59b109c700b500daa9ef3a6769bc8c6f.png",
        "grid_url":       "https://cdn2.steamgriddb.com/grid/ef334e3d937c406e95623fa641627a63.jpg",
        "wide_url":       "https://cdn2.steamgriddb.com/grid/b66c2356afe332554516c4ddc4708452.png",
        "hero_url":       "https://cdn2.steamgriddb.com/hero_thumb/95bc8e097e09212ec0160a7bc0b46fd6.jpg",
        "logo_url":       "https://cdn2.steamgriddb.com/logo_thumb/0440169a43de927753429dd69ca8c735.png",
        "icon_ext": "png", "grid_ext": "jpg", "wide_ext": "png", "hero_ext": "jpg", "logo_ext": "png",
    },
    "iw4sp": {
        "name":           "Call of Duty: Modern Warfare 2 (2009) - Singleplayer",
        "template_type":  "standard",
        "icon_url":       "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/10180/ad502494f1658220f9166c7e17ac90422bf6a479.jpg",
        "grid_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/10180/library_600x900_2x.jpg",
        "wide_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/10180/header.jpg",
        "hero_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/10180/library_hero_2x.jpg",
        "logo_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/10180/logo_2x.png",
        "icon_ext": "jpg", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
    "iw4mp": {
        "name":           "Call of Duty: Modern Warfare 2 (2009) - Multiplayer",
        "template_type":  "standard",
        "icon_url":       "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/10190/7dd7c2d5bce2413131762d7cbee3f059614ed69d.jpg",
        "grid_url":       "https://cdn2.steamgriddb.com/thumb/4f4ecc161b18f07dcf2c8296fad55709.jpg",
        "wide_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/10190/header.jpg",
        "hero_url":       "https://cdn2.steamgriddb.com/hero_thumb/1fc214004c9481e4c8073e85323bfd4b.png",
        "logo_url":       "https://cdn2.steamgriddb.com/logo_thumb/d79aac075930c83c2f1e369a511148fe.png",
        "icon_ext": "jpg", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "png", "logo_ext": "png",
    },
    "iw5sp": {
        "name":           "Call of Duty: Modern Warfare 3 (2011) - Singleplayer",
        "template_type":  "standard",
        "icon_url":       "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/42680/c3330a875925437d8216949b6571f6e941ba0679.jpg",
        "grid_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/42680/library_600x900_2x.jpg",
        "wide_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/42680/header.jpg",
        "hero_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/42680/library_hero_2x.jpg",
        "logo_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/42680/logo_2x.png",
        "icon_ext": "jpg", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
    "iw5mp": {
        "name":           "Call of Duty: Modern Warfare 3 (2011) - Multiplayer",
        "template_type":  "standard",
        "icon_url":       "https://cdn2.steamgriddb.com/icon_thumb/67b48cc32ab9f04633bd50656a4a26fc.png",
        "grid_url":       "https://cdn2.steamgriddb.com/thumb/54726e7600c9c297610f6ed9d7d19ca7.jpg",
        "wide_url":       "https://cdn2.steamgriddb.com/thumb/ce65f40e3a20ad19fe352c52ce3bcf51.jpg",
        "hero_url":       "https://cdn2.steamgriddb.com/hero_thumb/51770b1e6f66ba5d45e58a76e6a73dc2.jpg",
        "logo_url":       "https://cdn2.steamgriddb.com/logo_thumb/4a64d913220fca4c33c140c6952688a8.png",
        "icon_ext": "png", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
    "t4sp": {
        "name":           "Call of Duty: World at War",
        "template_type":  "standard",
        "icon_url":       "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/10090/2bfb85222af4a01842baa5c3a16a080eb27ac6c3.jpg",
        "grid_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/10090/library_600x900_2x.jpg",
        "wide_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/10090/header.jpg",
        "hero_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/10090/library_hero_2x.jpg",
        "logo_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/10090/logo_2x.png",
        "icon_ext": "jpg", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
    "t4mp": {
        "name":           "Call of Duty: World at War - Multiplayer",
        "template_type":  "standard",
        "icon_url":       "https://cdn2.steamgriddb.com/icon/854d6fae5ee42911677c739ee1734486.png",
        "grid_url":       "https://cdn2.steamgriddb.com/grid/bb933c55afc6987ae406e48ff58786d6.png",
        "wide_url":       "https://cdn2.steamgriddb.com/thumb/a6a0076c7e1907a4555b17cc2a6ebc85.jpg",
        "hero_url":       "https://cdn2.steamgriddb.com/hero_thumb/e369853df766fa44e1ed0ff613f563bd.jpg",
        "logo_url":       "https://cdn2.steamgriddb.com/logo_thumb/0a32bfcf5c87aa42d2a0367c1f6bb17c.png",
        "icon_ext": "png", "grid_ext": "png", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
    "t5sp": {
        "name":           "Call of Duty: Black Ops",
        "template_type":  "standard",
        "icon_url":       "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/42700/ea744d59efded3feaeebcafed224be9eadde90ac.jpg",
        "grid_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/42700/library_600x900_2x.jpg",
        "wide_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/42700/header.jpg",
        "hero_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/42700/library_hero.jpg",
        "logo_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/42700/logo_2x.png",
        "icon_ext": "jpg", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
    "t5mp": {
        "name":           "Call of Duty: Black Ops - Multiplayer",
        "template_type":  "standard",
        "icon_url":       "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/42710/d595fb4b01201cade09e1232f2c41c0866840628.jpg",
        "grid_url":       "https://cdn2.steamgriddb.com/thumb/978f9d25644371a4c4b8df8c994cd880.png",
        "wide_url":       "https://cdn2.steamgriddb.com/thumb/a6330e9317a50ccf2d79c295dd18046f.png",
        "hero_url":       "https://cdn2.steamgriddb.com/hero_thumb/dc82d632c9fcecb0778afbc7924494a6.png",
        "logo_url":       "https://cdn2.steamgriddb.com/logo_thumb/dfb84a11f431c62436cfb760e30a34fe.png",
        "icon_ext": "jpg", "grid_ext": "png", "wide_ext": "png", "hero_ext": "png", "logo_ext": "png",
    },
    "t6sp": {
        "name":           "Call of Duty: Black Ops II - Singleplayer",
        "template_type":  "standard",
        "icon_url":       "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/202970/0a23d78ade8c8d7b4cfa15bf71c9dd535b2998ca.jpg",
        "grid_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/202970/library_600x900_2x.jpg",
        "wide_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/202970/header.jpg",
        "hero_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/202970/library_hero.jpg",
        "logo_url":       "https://shared.steamstatic.com/store_item_assets/steam/apps/202970/logo_2x.png",
        "icon_ext": "jpg", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
    "t6zm": {
        "name":           "Call of Duty: Black Ops II - Zombies",
        "template_type":  "standard",
        "icon_url":       "https://cdn2.steamgriddb.com/icon_thumb/743c11a9f3cb65cda4994bbdfb66c398.png",
        "grid_url":       "https://cdn2.steamgriddb.com/thumb/3d9ffc992e48d2aeb4b06f05471f619d.jpg",
        "wide_url":       "https://cdn2.steamgriddb.com/thumb/b87c4d009662bc436961d8f753a8de78.jpg",
        "hero_url":       "https://cdn2.steamgriddb.com/hero_thumb/e5e63da79fcd2bebbd7cb8bf1c1d0274.jpg",
        "logo_url":       "https://cdn2.steamgriddb.com/logo_thumb/79514e888b8f2acacc68738d0cbb803e.png",
        "icon_ext": "png", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
    "t6mp": {
        "name":           "Call of Duty: Black Ops II - Multiplayer",
        "template_type":  "standard",
        "icon_url":       "https://cdn2.steamgriddb.com/icon_thumb/715eb56d3f3b71792e230102d1da496d.png",
        "grid_url":       "https://cdn2.steamgriddb.com/thumb/7d3695ac5fbf55fb65ea261dd3a8577c.jpg",
        "wide_url":       "https://cdn2.steamgriddb.com/thumb/d841ee63e07b28f94920b81d2e4c21c9.jpg",
        "hero_url":       "https://cdn2.steamgriddb.com/hero_thumb/731c83db8d2ff01bdc000083fd3c3740.png",
        "logo_url":       "https://cdn2.steamgriddb.com/logo_thumb/6271faadeedd7626d661856b7a004e27.png",
        "icon_ext": "png", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "png", "logo_ext": "png",
    },
}


# ── Steam game artwork ────────────────────────────────────────────────────────
#
# Custom artwork applied to Steam-owned MP and ZM titles that share a store
# page with their SP counterpart. Without this, all modes show the same
# generic header in the library.
#
# SP titles (7940, 10180, 42680, 42700, 202970) are left alone — Steam's
# default artwork is fine for those.

STEAM_ARTWORK = {
    "10190": {  # MW2 MP
        "icon_url":  "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/10190/7dd7c2d5bce2413131762d7cbee3f059614ed69d.jpg",
        "grid_url":  "https://cdn2.steamgriddb.com/thumb/4f4ecc161b18f07dcf2c8296fad55709.jpg",
        "wide_url":  "https://shared.steamstatic.com/store_item_assets/steam/apps/10190/header.jpg",
        "hero_url":  "https://cdn2.steamgriddb.com/hero_thumb/1fc214004c9481e4c8073e85323bfd4b.png",
        "logo_url":  "https://cdn2.steamgriddb.com/logo_thumb/d79aac075930c83c2f1e369a511148fe.png",
        "icon_ext": "jpg", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "png", "logo_ext": "png",
    },
    "42690": {  # MW3 MP
        "icon_url":  "https://cdn2.steamgriddb.com/icon_thumb/67b48cc32ab9f04633bd50656a4a26fc.png",
        "grid_url":  "https://cdn2.steamgriddb.com/thumb/54726e7600c9c297610f6ed9d7d19ca7.jpg",
        "wide_url":  "https://cdn2.steamgriddb.com/thumb/ce65f40e3a20ad19fe352c52ce3bcf51.jpg",
        "hero_url":  "https://cdn2.steamgriddb.com/hero_thumb/51770b1e6f66ba5d45e58a76e6a73dc2.jpg",
        "logo_url":  "https://cdn2.steamgriddb.com/logo_thumb/4a64d913220fca4c33c140c6952688a8.png",
        "icon_ext": "png", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
    "42750": {  # MW3 Dedicated Server (same art as MW3 MP)
        "icon_url":  "https://cdn2.steamgriddb.com/icon_thumb/67b48cc32ab9f04633bd50656a4a26fc.png",
        "grid_url":  "https://cdn2.steamgriddb.com/thumb/54726e7600c9c297610f6ed9d7d19ca7.jpg",
        "wide_url":  "https://cdn2.steamgriddb.com/thumb/ce65f40e3a20ad19fe352c52ce3bcf51.jpg",
        "hero_url":  "https://cdn2.steamgriddb.com/hero_thumb/51770b1e6f66ba5d45e58a76e6a73dc2.jpg",
        "logo_url":  "https://cdn2.steamgriddb.com/logo_thumb/4a64d913220fca4c33c140c6952688a8.png",
        "icon_ext": "png", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
    "42710": {  # BO1 MP
        "icon_url":  "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/42710/d595fb4b01201cade09e1232f2c41c0866840628.jpg",
        "grid_url":  "https://cdn2.steamgriddb.com/thumb/978f9d25644371a4c4b8df8c994cd880.png",
        "wide_url":  "https://cdn2.steamgriddb.com/thumb/a6330e9317a50ccf2d79c295dd18046f.png",
        "hero_url":  "https://cdn2.steamgriddb.com/hero_thumb/dc82d632c9fcecb0778afbc7924494a6.png",
        "logo_url":  "https://cdn2.steamgriddb.com/logo_thumb/dfb84a11f431c62436cfb760e30a34fe.png",
        "icon_ext": "jpg", "grid_ext": "png", "wide_ext": "png", "hero_ext": "png", "logo_ext": "png",
    },
    "202990": {  # BO2 MP
        "icon_url":  "https://cdn2.steamgriddb.com/icon_thumb/715eb56d3f3b71792e230102d1da496d.png",
        "grid_url":  "https://cdn2.steamgriddb.com/thumb/7d3695ac5fbf55fb65ea261dd3a8577c.jpg",
        "wide_url":  "https://cdn2.steamgriddb.com/thumb/d841ee63e07b28f94920b81d2e4c21c9.jpg",
        "hero_url":  "https://cdn2.steamgriddb.com/hero_thumb/731c83db8d2ff01bdc000083fd3c3740.png",
        "logo_url":  "https://cdn2.steamgriddb.com/logo_thumb/6271faadeedd7626d661856b7a004e27.png",
        "icon_ext": "png", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "png", "logo_ext": "png",
    },
    "212910": {  # BO2 ZM
        "icon_url":  "https://cdn2.steamgriddb.com/icon_thumb/743c11a9f3cb65cda4994bbdfb66c398.png",
        "grid_url":  "https://cdn2.steamgriddb.com/thumb/3d9ffc992e48d2aeb4b06f05471f619d.jpg",
        "wide_url":  "https://cdn2.steamgriddb.com/thumb/b87c4d009662bc436961d8f753a8de78.jpg",
        "hero_url":  "https://cdn2.steamgriddb.com/hero_thumb/e5e63da79fcd2bebbd7cb8bf1c1d0274.jpg",
        "logo_url":  "https://cdn2.steamgriddb.com/logo_thumb/79514e888b8f2acacc68738d0cbb803e.png",
        "icon_ext": "png", "grid_ext": "jpg", "wide_ext": "jpg", "hero_ext": "jpg", "logo_ext": "png",
    },
}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _to_signed32(n):
    """Convert unsigned int32 appid to signed int32 for vdf binary format."""
    return n if n <= 2147483647 else n - 2**32


def _download(url: str, dest: str) -> bool:
    """Download a file from URL to dest path. Returns True on success."""
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        download(url, dest, timeout=30)
        return True
    except Exception:
        _log.debug("artwork download failed", exc_info=True)
        return False


# ── Binary VDF helpers ────────────────────────────────────────────────────────

def _vdf_string(key: str, val: str) -> bytes:
    """Encode a string field for binary VDF."""
    return b'\x01' + key.encode('utf-8') + b'\x00' + val.encode('utf-8') + b'\x00'


def _vdf_int32(key: str, val: int) -> bytes:
    """Encode an int32 field for binary VDF."""
    return b'\x02' + key.encode('utf-8') + b'\x00' + struct.pack('<i', val)


def _make_shortcut_entry(idx: int, fields: dict) -> bytes:
    """Build a single shortcut entry in binary VDF format."""
    data = b'\x00' + str(idx).encode('utf-8') + b'\x00'
    
    for key, value in fields.items():
        if key == "tags":
            # Tags is a sub-dict
            data += b'\x00' + b'tags' + b'\x00'
            for tk, tv in value.items():
                data += _vdf_string(tk, tv)
            data += b'\x08'
        elif isinstance(value, str):
            data += _vdf_string(key, value)
        elif isinstance(value, int):
            data += _vdf_int32(key, value)
    
    data += b'\x08'
    return data


def _read_existing_shortcuts(path: str) -> list:
    """Return list of existing shortcut names from shortcuts.vdf."""
    if not os.path.exists(path):
        return []
    
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except Exception:
        _log.debug("operation failed", exc_info=True)
        return []
    
    # Extract AppName values
    existing = []
    for match in re.finditer(rb'\x01(?i:appname)\x00([^\x00]+)\x00', data):
        existing.append(match.group(1).decode('utf-8', errors='replace'))
    
    return existing


class ShortcutsReadError(OSError):
    """shortcuts.vdf exists but couldn't be read or isn't in the expected
    format. Callers must skip that user rather than write: writing would
    replace the file with only DeckOps' entries and wipe the user's own
    non-Steam shortcuts."""


def _read_shortcuts_raw(path: str) -> bytes:
    """Read the raw shortcuts.vdf content, stripping header/footer.

    Returns b'' only when there are genuinely no entries (no file, an empty
    file, or an empty shortcuts map). Raises ShortcutsReadError when the
    file can't be read or doesn't look like a shortcuts.vdf -- this used to
    return b'' too, and the next write then dropped every existing entry."""
    if not os.path.exists(path):
        return b''

    try:
        with open(path, 'rb') as f:
            data = f.read()
    except OSError as ex:
        raise ShortcutsReadError(f"could not read {path}: {ex}") from ex

    if not data:
        return b''

    # Header b'\x00shortcuts\x00' (Steam writes lowercase; accept any case so
    # a file from another tool isn't given a second header) and footer
    # b'\x08\x08'. A missing footer means a truncated or foreign file:
    # trimming it anyway could cut the last entry's own terminator.
    header = b'\x00shortcuts\x00'
    if data[:len(header)].lower() != header or not data.endswith(b'\x08\x08') \
            or len(data) < len(header) + 2:
        raise ShortcutsReadError(f"{path} is not a valid shortcuts.vdf (truncated or unknown format)")

    return data[len(header):-2]


def _read_shortcuts_or_skip(path: str, uid, prog):
    """_read_shortcuts_raw for the per-user write loops: None (after telling
    the user) when this user's shortcuts.vdf must not be rewritten."""
    try:
        return _read_shortcuts_raw(path)
    except ShortcutsReadError as ex:
        _log.warning("shortcuts.vdf skipped for uid %s: %s", uid, ex)
        prog(f"  ⚠ Skipped Steam user {uid}: shortcuts.vdf couldn't be read safely, "
             f"left untouched ({ex})")
        return None


def _entries_parse(body: bytes, uid, prog) -> bool:
    """False (after telling the user) when a non-empty body passed the
    header/footer check but its entries don't parse. Stripping the old entry
    is impossible then, so appending would leave a duplicate shortcut."""
    if not body or _split_entries(body):
        return True
    _log.warning("shortcuts.vdf skipped for uid %s: entries not parsed", uid)
    prog(f"  ⚠ Skipped Steam user {uid}: shortcuts.vdf entries couldn't be read safely, "
         f"left untouched")
    return False


def _entry_end(body: bytes, pos: int) -> int:
    """
    Index just past the shortcut entry that starts at pos
    (0x00 <index> 0x00 <fields> 0x08), walking the typed binary KV fields:
    0x00 map, 0x01 string, 0x02 int32, 0x03 float32, 0x07 uint64, 0x08 end.
    Raises ValueError if the data doesn't parse.
    """
    if body[pos] != 0x00:
        raise ValueError(f"no entry at offset {pos}")
    i = body.index(b'\x00', pos + 1) + 1        # past the index key
    depth = 1
    while depth:
        t = body[i]
        if t == 0x08:
            depth -= 1
            i += 1
            continue
        i = body.index(b'\x00', i + 1) + 1      # past the field name
        if t == 0x00:
            depth += 1
        elif t == 0x01:
            i = body.index(b'\x00', i) + 1
        elif t in (0x02, 0x03):
            i += 4
        elif t == 0x07:
            i += 8
        else:
            raise ValueError(f"unknown field type 0x{t:02x} at offset {i}")
        if i > len(body):
            raise ValueError("entry runs past the end of shortcuts.vdf")
    return i


def _split_entries(body: bytes) -> list:
    """
    Split a header-stripped shortcuts body into raw entries by walking the
    binary structure. Splitting on every \\x00<digits>\\x00 also cut inside
    entries -- an all-digit string value (a shortcut named "2048",
    LaunchOptions "1") matched -- and _reindex then rewrote bytes in the
    middle of a user's shortcut. Returns [] (and logs) if the body doesn't
    parse, so callers leave the file alone instead of guessing.
    """
    entries, pos = [], 0
    try:
        while pos < len(body):
            end = _entry_end(body, pos)
            entries.append(body[pos:end])
            pos = end
    except (ValueError, IndexError) as ex:
        _log.warning("shortcuts.vdf entries not parsed, left as they are: %s", ex)
        return []
    return entries


def _reindex(entries: list) -> bytes:
    """Join entries with contiguous indices starting at 0 so Steam sees them all."""
    return b''.join(re.sub(rb'^\x00\d+\x00', f'\x00{i}\x00'.encode(), e)
                    for i, e in enumerate(entries))


def _shortcut_entry(appid: int, name: str, exe: str, start_dir: str, icon: str,
                    launch_options: str, last_play: int = 0) -> dict:
    """Field dict for _make_shortcut_entry. Exe/StartDir are passed already quoted."""
    return {
        "appid":               _to_signed32(appid),
        "AppName":             name,
        "Exe":                 exe,
        "StartDir":            start_dir,
        "icon":                icon,
        "ShortcutPath":        "",
        "LaunchOptions":       launch_options,
        "IsHidden":            0,
        "AllowDesktopConfig":  1,
        "AllowOverlay":        1,
        "OpenVR":              0,
        "Devkit":              0,
        "DevkitGameID":        "",
        "DevkitOverrideAppID": 0,
        "LastPlayTime":        last_play,
        "FlatpakAppID":        "",
        "tags":                {"0": "DeckOps"},
    }


def _get_next_index(raw_data: bytes) -> int:
    """
    Find the next available shortcut index from raw shortcut entry data.

    Shortcut entries start with the byte sequence: 0x00 <index_str> 0x00
    immediately followed by 0x02 (the appid int field marker). This two-byte
    lookahead distinguishes real entry headers from the many other 0x00...0x00
    numeric sequences present in binary VDF data (string lengths, field values, etc.).
    """
    if not raw_data:
        return 0

    # Preferred: walk the entries' real structure and read each one's own index.
    # The byte scan below only knows entries whose first field is the appid, so a
    # shortcuts.vdf written by another tool (different field order) gave too small a
    # number and a new entry then reused an existing index.
    entries = _split_entries(raw_data)
    if entries:
        found = [int(m.group(1)) for m in
                 (re.match(rb'\x00(\d+)\x00', e) for e in entries) if m]
        if found:
            return max(found) + 1

    indices = []
    i = 0
    while i < len(raw_data) - 2:
        if raw_data[i] == 0x00:
            end = raw_data.find(b'\x00', i + 1)
            if end != -1 and end > i + 1:
                # Only treat as an entry index if immediately followed by
                # 0x02 (int32 field type byte for the 'appid' field header)
                if end + 1 < len(raw_data) and raw_data[end + 1] == 0x02:
                    try:
                        idx_str = raw_data[i + 1:end].decode('utf-8')
                        if idx_str.isdigit():
                            indices.append(int(idx_str))
                    except (UnicodeDecodeError, ValueError):
                        _log.debug("shortcut index parse failed", exc_info=True)
                i = end + 1
            else:
                i += 1
        else:
            i += 1

    return max(indices, default=-1) + 1


def _write_shortcuts_vdf(path: str, existing_raw: bytes, new_entries: list):
    """Write shortcuts.vdf with existing entries preserved and new ones appended."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _keep_original(path)
    _backup_file(path)
    
    data = b'\x00shortcuts\x00'
    
    if existing_raw:
        data += existing_raw
    
    for entry_bytes in new_entries:
        data += entry_bytes
    
    data += b'\x08\x08'
    
    # All at once: a cut-off shortcuts.vdf loses every non-Steam shortcut
    _atomic_write(path, data)


# ── Artwork download ──────────────────────────────────────────────────────────

def _download_artwork(grid_dir: str, appid: int, shortcut_def: dict, prog,
                      force: bool = False, clean_stale: bool = False):
    """Download all artwork for a shortcut to the grid directory (concurrent).

    force       — if True, re-download even if the file already exists on disk.
    clean_stale — if True, delete all existing {appid}* files in grid_dir
                  before downloading. Handles extension changes between
                  versions (e.g. old .jpg → new .png) that would otherwise
                  leave orphans Steam might pick up instead of the new files.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    appid_str = str(appid)
    os.makedirs(grid_dir, exist_ok=True)

    artwork_map = [
        ("icon_url",  f"{appid_str}_icon.{shortcut_def['icon_ext']}",  "icon"),
        ("grid_url",  f"{appid_str}p.{shortcut_def['grid_ext']}",      "grid"),
        ("wide_url",  f"{appid_str}.{shortcut_def['wide_ext']}",       "wide"),
        ("hero_url",  f"{appid_str}_hero.{shortcut_def['hero_ext']}",  "hero"),
        ("logo_url",  f"{appid_str}_logo.{shortcut_def['logo_ext']}",  "logo"),
    ]

    if clean_stale:
        # Exactly this appid's artwork names ({id}.ext, {id}p.ext, {id}_hero.ext, ...).
        # A "{id}*" prefix match also took other apps' art whose id starts with these
        # digits (10090 matched 100900p.jpg) when the appid is a short Steam one.
        # The files about to be downloaded are NOT removed first: net.download swaps
        # a finished file in, so a failed download (offline, CDN error) leaves the
        # working artwork in place instead of blank tiles. Only other names (an old
        # extension) are orphans.
        wanted = {filename for url_key, filename, _ in artwork_map if shortcut_def.get(url_key)}
        own_art = re.compile(rf"{re.escape(appid_str)}(?:p|_hero|_logo|_icon)?\.[A-Za-z0-9]+")
        try:
            for name in os.listdir(grid_dir):
                if own_art.fullmatch(name) and name not in wanted:
                    try:
                        os.remove(os.path.join(grid_dir, name))
                    except OSError:
                        _log.debug("file removal failed", exc_info=True)
        except Exception:
            _log.debug("file removal failed", exc_info=True)

    # Collect items that actually need downloading
    to_download = []
    for url_key, filename, label in artwork_map:
        url = shortcut_def.get(url_key)
        if not url:
            continue
        dest = os.path.join(grid_dir, filename)
        if not force and os.path.exists(dest):
            prog(f"    ✓ {label} (cached)")
            continue
        to_download.append((url, dest, label))

    if not to_download:
        return

    # Download up to 5 images concurrently
    results_lock = threading.Lock()

    def _dl(url, dest, label):
        ok = _download(url, dest)
        with results_lock:
            if ok:
                prog(f"    ✓ {label}")
            else:
                prog(f"    ⚠ {label} failed")

    with ThreadPoolExecutor(max_workers=min(5, len(to_download))) as ex:
        futs = [ex.submit(_dl, url, dest, label) for url, dest, label in to_download]
        for fut in as_completed(futs):
            # Exceptions are logged inside _dl, but catch anything unexpected
            try:
                fut.result()
            except Exception:
                _log.debug("artwork download task failed", exc_info=True)


# ── Controller template assignment ────────────────────────────────────────────

def _get_template_filename(template_type: str, gyro_mode: str) -> str:
    """The only bundled layout is for Steam Deck controls, regardless of mode."""
    from controller_profiles import TEMPLATE
    return TEMPLATE


def _assign_controller_config(uid: str, appid: int, shortcut_def: dict,
                               gyro_mode: str, prog, title: str = None):
    """
    Assign controller template for a non-Steam shortcut. A failure (full or
    read-only Controller Configs directory, say) is reported and skipped: it
    must not abort the shortcut loop before shortcuts.vdf is written.
    """
    try:
        _assign_controller_config_impl(uid, appid, shortcut_def, gyro_mode, prog, title)
    except Exception as ex:
        _log.warning("controller config for shortcut %s not assigned", appid, exc_info=True)
        prog(f"    ⚠ Controller layout not assigned: {ex}")


def _assign_controller_config_impl(uid: str, appid: int, shortcut_def: dict,
                                   gyro_mode: str, prog, title: str = None):
    """
    Assign controller template for a non-Steam shortcut.

    Writes the device's primary configset (configset_controller_neptune.vdf
    on Deck, verified on hardware as the file Game Mode resolves templates
    from; triton on Steam Machine, steamos_handheld on Legion Go 2) and,
    on a Deck, the serial configset. Game Mode reads the serial file first
    and keeps the user's own picks there; another device on the same
    account never rewrites it, while it can sync its own neptune file over
    ours through Steam Cloud. This mirrors controller_profiles.py for
    regular Steam games.
    """
    from controller_profiles import _is_steam_deck
    if not _is_steam_deck():
        return  # A Neptune layout cannot be used by another controller type.
    if (title or shortcut_def.get("name")) == "Call of Duty 4: Modern Warfare - Multiplayer":
        import config as _cfg_ctrl
        if _cfg_ctrl.get_setup_games().get("cod4mp", {}).get("client") == "cod4x":
            return  # Existing CoD4x needs KB+M; do not force the gamepad layout.
    template_filename = _get_template_filename(shortcut_def.get("template_type", "standard"), gyro_mode)
    
    src_template = os.path.join(ASSETS_DIR, template_filename)
    if not os.path.exists(src_template):
        prog(f"    ⚠ Template not found: {template_filename}")
        return
    
    appid_str = str(appid)
    
    # Path: Steam Controller Configs/<uid>/config/<appid>/
    steam_cfg_root = os.path.join(
        default_steam_root(), "steamapps", "common",
        "Steam Controller Configs", uid, "config"
    )
    # Only the Neptune (Steam Deck) layout is bundled, so only its files are written
    from controller_profiles import CANONICAL as canonical_vdf, CONFIGSET as configset_name, install_layout

    cfg_dir = os.path.join(steam_cfg_root, appid_str)
    os.makedirs(cfg_dir, exist_ok=True)
    install_layout(src_template, os.path.join(cfg_dir, canonical_vdf))
    
    # Patch the primary configset
    configset_path = os.path.join(steam_cfg_root, configset_name)
    _patch_configset(configset_path, appid_str, template_filename)
    # Game Mode resolves shortcuts by their title key, not the appid
    if title:
        _patch_configset(configset_path, _shortcut_title_key(title), template_filename)
    
    # Serial configset survives a Cloud sync from another device
    serial = _get_deck_serial()
    if serial:
        configset_serial = os.path.join(steam_cfg_root, f"configset_{serial}.vdf")
        _patch_configset(configset_serial, appid_str, template_filename)
        if title:
            _patch_configset(configset_serial, _shortcut_title_key(title), template_filename)
    
    prog(f"    ✓ Controller: {template_filename}")

def _clear_compat_tool(appid_str: str):
    """
    Remove any CompatToolMapping entry for the given appid from config.vdf.

    Used for shortcuts that must NOT have a Steam compat tool — e.g. HGL
    shortcuts where Steam's compat tool sandboxes flatpak away from the host.

    Delegates to wrapper.clear_compat_tool() so the write goes through
    _write_and_validate_vdf() with brace-balance checking and auto-restore.

    Returns False when the entry may still be there (config.vdf did not parse
    or could not be written), True otherwise.
    """
    from wrapper import clear_compat_tool
    return clear_compat_tool([appid_str]) is not False


# ── Shortcut appid lookup ────────────────────────────────────────────────────

def get_shortcut_appid(name: str) -> int | None:
    """
    Look up the actual appid of a non-Steam shortcut by its display name.

    Reads shortcuts.vdf for all Steam user accounts and returns the unsigned
    appid if a matching entry is found. Returns None if the shortcut doesn't
    exist yet.

    This is more reliable than recalculating the CRC because the appid in
    shortcuts.vdf is the one Steam actually uses for the prefix, artwork,
    and controller config — even if the exe path has changed since creation.
    """
    # Match the whole AppName field, never a bare substring: several DeckOps
    # titles are prefixes of others ("Call of Duty: Black Ops" vs "... Black
    # Ops II - Multiplayer", "Call of Duty: World at War" vs "... - Multiplayer"),
    # and a name can also appear inside Exe/StartDir/LaunchOptions. The old
    # data.find() lookup took the first such hit and could return another
    # shortcut's appid, or give up on the user whose file held the real entry.
    # Key case varies between Steam versions (AppName / appname); the title must match exactly
    name_field = re.compile(rb'\x01(?i:appname)\x00' + re.escape(name.encode("utf-8")) + rb'\x00')
    appid_field = re.compile(rb'\x02(?i:appid)\x00(.{4})', re.DOTALL)

    for uid in _find_all_steam_uids():
        shortcuts_path = os.path.join(_userdata_dir(), uid, "config", "shortcuts.vdf")
        try:
            body = _read_shortcuts_raw(shortcuts_path)
        except ShortcutsReadError:
            _log.debug("shortcuts.vdf unreadable for uid %s", uid, exc_info=True)
            continue

        for entry in _split_entries(body):
            if not name_field.search(entry):
                continue
            # The appid is in the same entry (usually its first field)
            m = appid_field.search(entry)
            if m:
                return struct.unpack("<I", m.group(1))[0]

    return None


def _entry_appids(raw_body: bytes, name: str) -> list:
    """Unsigned appids stored in the entries of a header-stripped body whose AppName
    is exactly `name` (same matching as get_shortcut_appid, for one user's file)."""
    name_field = re.compile(rb'\x01(?i:appname)\x00' + re.escape(name.encode("utf-8")) + rb'\x00')
    appid_field = re.compile(rb'\x02(?i:appid)\x00(.{4})', re.DOTALL)
    out = []
    for entry in _split_entries(raw_body):
        if name_field.search(entry):
            m = appid_field.search(entry)
            if m:
                out.append(struct.unpack("<I", m.group(1))[0])
    return out


# ── Entry-stripping helper (rewrite-on-collision support) ────────────────────
#
# When a shortcut with a matching AppName already exists, we strip the stale
# entry from the raw VDF body and re-index the remaining entries so the new
# write can append a fresh entry with correct Exe / LaunchOptions / StartDir.
#
# Prior behavior (before this was added): name collisions caused a no-op and
# left whatever LaunchOptions the stale entry had. That meant reinstalls
# could not correct a broken LaunchOptions field. For LCD Own installs in
# particular this broke every reinstall after Steam touched shortcuts.vdf.
#
# Entry splitting goes through _split_entries (structural walk of the binary
# VDF), shared with remove_shortcut and cleanup_orphan_shortcuts.

def _strip_entries_by_name(raw_body: bytes, names_to_strip: set) -> tuple:
    """
    Remove entries from raw_body whose AppName matches any name in
    names_to_strip. raw_body is the shortcut body with header/footer
    already stripped (as returned by _read_shortcuts_raw).

    Returns (new_body, stripped_names) where stripped_names is a set of
    names that were actually found and removed. Re-indexes remaining
    entries to contiguous numeric indices starting at 0.

    If no matching entries are found, returns (raw_body, set()) unchanged.
    """
    if not raw_body or not names_to_strip:
        return raw_body, set()

    entries = _split_entries(raw_body)
    if not entries:
        return raw_body, set()

    kept = []
    stripped = set()
    for entry in entries:
        # Check if this entry's AppName matches anything we want to strip.
        # Match the full "\x01AppName\x00NAME\x00" sequence so partial
        # substring matches do not trigger a false strip. Key case varies
        # between Steam versions (AppName / appname / Appname), so the key
        # matches case-insensitively, same as get_shortcut_appid; the title
        # must match exactly.
        matched_name = None
        for name in names_to_strip:
            name_field = re.compile(rb'\x01(?i:appname)\x00' + re.escape(name.encode("utf-8")) + rb'\x00')
            if name_field.search(entry):
                matched_name = name
                break
        if matched_name is not None:
            stripped.add(matched_name)
            continue
        kept.append(entry)

    if not stripped:
        return raw_body, set()

    return _reindex(kept), stripped


# ── Generic shortcut API ─────────────────────────────────────────────────────
#
# add_shortcut / remove_shortcut are the single-shortcut building blocks.
# Higher-level functions like create_shortcuts and create_own_shortcuts batch
# multiple shortcuts per VDF write. These generic functions write one shortcut
# at a time, which is appropriate for callers that create shortcuts one by one
# (e.g. heroic.py's per-game HGL shortcut creation).

def add_shortcut(
    name: str,
    exe_path: str,
    start_dir: str,
    launch_options: str,
    artwork_def: dict,
    template_type: str,
    gyro_mode: str,
    on_progress=None,
    compat_tool: str = None,
    clear_compat_tool: bool = False,
    force_artwork: bool = False,
    appid_exe_path: str = None,
) -> int:
    """
    Create a single non-Steam shortcut across all Steam UIDs.

    Returns the unsigned shortcut appid.

    name             — display name (AppName in shortcuts.vdf)
    exe_path         — quoted exe path for the shortcut entry
    start_dir        — quoted StartDir for the shortcut entry
    launch_options   — LaunchOptions string
    artwork_def      — dict with icon_url, grid_url, wide_url, hero_url,
                        logo_url and corresponding *_ext keys
    template_type    — "standard" or "other" for controller config
    gyro_mode        — "on" or "off"
    on_progress      — optional callback(msg: str)
    compat_tool      — GE-Proton version to set, or None to skip
    clear_compat_tool— if True, remove any existing compat tool entry
                        (needed for HGL shortcuts where Steam's compat tool
                        sandboxes flatpak away from the host)
    force_artwork    — re-download even if cached
    appid_exe_path   — if provided, use this instead of exe_path for the
                        appid CRC calculation (for stable appids when the
                        actual exe differs from the original shortcut exe)
    """
    prog = on_progress or (lambda *a: None)

    appid_key = appid_exe_path if appid_exe_path else exe_path
    shortcut_appid = _calc_shortcut_appid(appid_key, name)

    uids = _find_all_steam_uids()
    if not uids:
        prog("  No Steam user accounts found — shortcut skipped.")
        return shortcut_appid

    for uid in uids:
        shortcuts_path = os.path.join(_userdata_dir(), uid, "config", "shortcuts.vdf")
        grid_dir = os.path.join(_userdata_dir(), uid, "config", "grid")

        existing_raw = _read_shortcuts_or_skip(shortcuts_path, uid, prog)
        if existing_raw is None or not _entries_parse(existing_raw, uid, prog):
            continue
        existing_names = _read_existing_shortcuts(shortcuts_path)

        # If a shortcut with this name already exists, strip its entry from
        # the raw body so we can write a fresh one with current Exe /
        # StartDir / LaunchOptions. Prior behavior was a no-op on name
        # match, which left stale LaunchOptions in place across reinstalls.
        replaced = False
        if name in existing_names:
            existing_raw, stripped = _strip_entries_by_name(
                existing_raw, {name}
            )
            if stripped:
                replaced = True

        next_idx = _get_next_index(existing_raw)

        icon_path = os.path.join(
            grid_dir,
            f"{shortcut_appid}_icon.{artwork_def.get('icon_ext', 'png')}",
        )

        entry = _shortcut_entry(shortcut_appid, name, exe_path, start_dir, icon_path, launch_options)

        entry_bytes = _make_shortcut_entry(next_idx, entry)
        try:
            _write_shortcuts_vdf(shortcuts_path, existing_raw, [entry_bytes])
            if replaced:
                prog(f"    ✓ Shortcut replaced: {name}")
            else:
                prog(f"    ✓ Shortcut created: {name}")
        except Exception as e:
            prog(f"    ⚠ Failed to write shortcut: {e}")

        # Artwork
        _download_artwork(grid_dir, shortcut_appid, artwork_def, prog,
                          force=force_artwork, clean_stale=force_artwork)

        # Controller config
        _assign_controller_config(uid, shortcut_appid,
                                  {"template_type": template_type},
                                  gyro_mode, prog, name)

    # Compat tool handling (config.vdf is global, outside UID loop)
    if clear_compat_tool:
        try:
            if _clear_compat_tool(str(shortcut_appid)) is False:
                prog("    ⚠ Could not clear compat tool: Steam's config.vdf was not changed")
            else:
                prog("    Cleared compat tool for shortcut")
        except Exception as ex:
            prog(f"    ⚠ Could not clear compat tool: {ex}")
    elif compat_tool:
        try:
            from wrapper import set_compat_tool as _set_compat
            if _set_compat([str(shortcut_appid)], compat_tool) is False:
                prog("    ⚠ Could not set compat tool: Steam's config.vdf was not changed")
            else:
                prog(f"    ✓ GE-Proton {compat_tool} set")
        except Exception as ex:
            prog(f"    ⚠ Could not set compat tool: {ex}")

    prog(f"  Shortcut appid: {shortcut_appid}")
    return shortcut_appid


def remove_shortcut(name: str, exe_path: str, artwork_def: dict = None,
                    on_progress=None):
    """
    Remove a non-Steam shortcut by name from shortcuts.vdf for all UIDs.
    Also removes associated artwork from the grid directory.

    name        — AppName to match in shortcuts.vdf
    exe_path    — quoted exe path used for appid CRC (needed for artwork
                   file cleanup — artwork filenames are keyed on appid)
    artwork_def — dict with *_ext keys for artwork file removal;
                   if None, artwork files are left in place
    on_progress — optional callback(msg: str)

    Returns False when the shortcut may still be in Steam for some account (its
    shortcuts.vdf could not be read or written), True when none has it any more.
    """
    prog = on_progress or (lambda *a: None)

    shortcut_appid = _calc_shortcut_appid(exe_path, name)
    ok = True

    uids = _find_all_steam_uids()
    if not uids:
        return ok

    for uid in uids:
        shortcuts_path = os.path.join(_userdata_dir(), uid, "config", "shortcuts.vdf")
        grid_dir = os.path.join(_userdata_dir(), uid, "config", "grid")

        body = _read_shortcuts_or_skip(shortcuts_path, uid, prog)
        if body is None:
            ok = False
            continue                # unreadable: this user is left entirely alone
        if not _entries_parse(body, uid, prog):
            ok = False
            continue  # The entry may still exist; do not remove its artwork.
        if body:
            new_body, stripped = _strip_entries_by_name(body, {name})
            if stripped:
                try:
                    _write_shortcuts_vdf(shortcuts_path, new_body, [])
                    prog(f"  Removed shortcut '{name}' for uid {uid}")
                except OSError as ex:
                    ok = False
                    prog(f"  Could not write shortcuts.vdf: {ex}")
                    continue  # Keep artwork for a shortcut that may still launch.

        # Remove artwork. Even when the shortcut itself is already gone (the player
        # deleted it in Steam, or shortcuts.vdf is empty): its files would stay for good.
        if artwork_def:
            artwork_suffixes = [
                f"_icon.{artwork_def.get('icon_ext', 'png')}",
                f"p.{artwork_def.get('grid_ext', 'jpg')}",
                f".{artwork_def.get('wide_ext', 'jpg')}",
                f"_hero.{artwork_def.get('hero_ext', 'jpg')}",
                f"_logo.{artwork_def.get('logo_ext', 'png')}",
            ]
            for suffix in artwork_suffixes:
                art_path = os.path.join(grid_dir, f"{shortcut_appid}{suffix}")
                if os.path.exists(art_path):
                    try:
                        os.remove(art_path)
                    except OSError:
                        _log.debug("file removal failed", exc_info=True)
    return ok


# ── Orphan shortcut cleanup ──────────────────────────────────────────────────
#
# When DeckOps changes the exe_path in a shortcut pattern, the CRC-based
# appid changes. The old shortcut entry, artwork, and shader cache become
# orphaned. This cleanup removes known orphan patterns automatically.
#
# To add a new orphan pattern: append (old_exe_path, title) to the list.
# The exe_path must include quotes if the original shortcut entry did.

# Known orphan patterns: old "flatpak" exe_path (before we switched to
# "/usr/bin/flatpak"). These are the 7 LCD Plutonium game titles.
_ORPHAN_PATTERNS = [
    ('"flatpak"', "Call of Duty: World at War"),
    ('"flatpak"', "Call of Duty: World at War - Multiplayer"),
    ('"flatpak"', "Call of Duty: Black Ops"),
    ('"flatpak"', "Call of Duty: Black Ops - Multiplayer"),
    ('"flatpak"', "Call of Duty: Black Ops II - Multiplayer"),
    ('"flatpak"', "Call of Duty: Black Ops II - Zombies"),
    ('"flatpak"', "Call of Duty: Modern Warfare 3 (2011) - Multiplayer"),
]


def cleanup_orphan_shortcuts(on_progress=None):
    """
    Remove orphaned DeckOps shortcuts left by older builds that used a
    different exe_path pattern. Also cleans associated artwork and shader
    caches. Safe to call multiple times -- no-ops if no orphans exist.

    Called automatically at the top of create_own_shortcuts() before new
    entries are written.
    """
    prog = on_progress or (lambda *a: None)

    # Build set of orphan appids from known stale (exe_path, name) pairs
    orphan_appids = set()
    orphan_names = {}  # appid -> name, for logging
    for exe_path, name in _ORPHAN_PATTERNS:
        appid = _calc_shortcut_appid(exe_path, name)
        orphan_appids.add(appid)
        orphan_names[appid] = name

    if not orphan_appids:
        return

    uids = _find_all_steam_uids()
    if not uids:
        return

    total_removed = 0

    for uid in uids:
        shortcuts_path = os.path.join(_userdata_dir(), uid, "config", "shortcuts.vdf")
        grid_dir = os.path.join(_userdata_dir(), uid, "config", "grid")

        body = _read_shortcuts_or_skip(shortcuts_path, uid, prog)
        if body is None:
            continue                # unreadable: this user is left entirely alone
        entries = _split_entries(body) if body else []

        # Filter out orphans by checking their stored appid against our set
        keep = []
        removed_here = 0
        for entry in entries:
            appid_match = re.search(rb'\x02appid\x00(.{4})', entry)
            if appid_match:
                stored_appid = struct.unpack('<I', appid_match.group(1))[0]
                if stored_appid in orphan_appids:
                    label = orphan_names.get(stored_appid, str(stored_appid))
                    prog(f"  Removed orphan shortcut: {label} (uid {uid})")
                    removed_here += 1
                    continue
            keep.append(entry)

        if removed_here > 0:
            try:
                _write_shortcuts_vdf(shortcuts_path, _reindex(keep), [])
            except OSError as ex:
                prog(f"  Could not write shortcuts.vdf: {ex}")
            total_removed += removed_here

        # Remove artwork for orphan appids
        if os.path.isdir(grid_dir):
            for appid in orphan_appids:
                appid_str = str(appid)
                try:
                    for f in os.listdir(grid_dir):
                        if f.startswith(appid_str):
                            os.remove(os.path.join(grid_dir, f))
                except OSError:
                    _log.debug("file removal failed", exc_info=True)

    # Remove shader caches for orphan appids
    shadercache_dir = os.path.join(default_steam_root(), "steamapps", "shadercache")
    if os.path.isdir(shadercache_dir):
        for appid in orphan_appids:
            cache_dir = os.path.join(shadercache_dir, str(appid))
            if os.path.isdir(cache_dir):
                try:
                    shutil.rmtree(cache_dir)
                    prog(f"  Removed shader cache for orphan appid {appid}")
                except OSError:
                    _log.debug("directory removal failed", exc_info=True)

    if total_removed > 0:
        prog(f"Cleaned {total_removed} orphan shortcut(s)")
    else:
        prog("No orphan shortcuts found")


# ── MP on the main Steam tile ────────────────────────────────────────────────
#
# CoD4 MP (CoD4R) and WaW MP (OLED / Other) no longer get their own non-Steam
# shortcut. The game's Steam tile carries both modes in its launch menu:
#   CoD4 (7940):  Play starts IW3SP-MOD; the main menu's Multiplayer button
#                 starts CoD4R (it replaces iw3mp.exe in place). Going back to
#                 SP from MP means quitting and pressing Play again.
#   WaW (10090):  "Campaign & Zombies" and "Multiplayer" entries added by
#                 plutonium._setup_steam_menu (labels: STEAM_MENU_LABELS).
# Both use the same prefix the shortcut used, so nothing moves. CoD4x keeps its
# shortcut (it needs the KB+M controller layout), and so does WaW on LCD
# (Heroic flatpak launch).

# File that must exist in the game folder before the old shortcut is removed,
# so the shortcut is never dropped while the tile can't launch MP yet.
_MAIN_TILE_PROOF = {
    "cod4mp": "deckops_cod4r.json",
    "t4mp":   "t4plutmp.exe",
}


def mp_on_main_tile(key: str) -> bool:
    """True if this Steam game's MP launches from the game's own Steam tile
    (no separate non-Steam shortcut)."""
    try:
        import config as cfg
        if key == "cod4mp":
            return cfg.get_setup_games().get("cod4mp", {}).get("client") == "cod4r"
        if key == "t4mp":
            return not cfg.is_lcd()
    except Exception:
        _log.debug("mp_on_main_tile(%s) failed", key, exc_info=True)
    return False


def _is_lcd_safe() -> bool:
    """config.is_lcd(), False when the config can't be read."""
    try:
        import config as cfg
        return cfg.is_lcd()
    except Exception:
        _log.debug("is_lcd() failed", exc_info=True)
        return False


def remove_merged_mp_shortcuts(steam_root: str = None, on_progress=None) -> list:
    """Remove the old CoD4 MP / WaW MP shortcuts (Steam-sourced games only)
    once their main tile can launch MP. Also clears each shortcut's compat
    tool entry. Safe to call repeatedly. Steam must be closed. Returns the
    names removed."""
    import config as cfg

    prog = on_progress or (lambda *a: None)
    sr = steam_root or default_steam_root()
    setup = cfg.get_setup_games()
    todo = [k for k in ("cod4mp", "t4mp")
            if setup.get(k, {}).get("source", "steam") == "steam"
            and k in setup and mp_on_main_tile(k)]
    if not todo:
        return []

    from detect_games import parse_library_folders, find_installed_games
    games = find_installed_games(parse_library_folders(sr), sr)

    removed = []
    for key in todo:
        sdef = SHORTCUTS[key]
        game = games.get(key) or {}
        install_dir = game.get("install_dir") or game.get("path")
        if not install_dir:
            continue
        if not os.path.exists(os.path.join(install_dir, _MAIN_TILE_PROOF[key])):
            prog(f"  {sdef['name']}: main tile not ready, shortcut kept")
            continue
        appid = get_shortcut_appid(sdef["name"])
        if appid is None:
            continue
        if not remove_shortcut(sdef["name"], os.path.join(install_dir, sdef["exe_name"]),
                               sdef, on_progress=on_progress):
            # Still in Steam for some account: clearing its compat tool now would leave
            # a tile that cannot start. The next run tries again.
            prog(f"  ⚠ {sdef['name']}: shortcut could not be removed, kept as it is")
            continue
        _clear_compat_tool(str(appid))
        removed.append(sdef["name"])
        prog(f"  ✓ {sdef['name']} now launches from its main Steam tile")
    return removed


# ── Public API ────────────────────────────────────────────────────────────────

def create_shortcuts(installed_games: dict, selected_keys: list,
                     gyro_mode: str, on_progress=None, steam_root: str = None):
    """
    Create non-Steam shortcuts for CoD4 MP and WaW MP if they were selected
    and installed. Creates shortcuts for ALL Steam user accounts.

    steam_root -- path to Steam root, used to dynamically resolve the game's
                  compatdata prefix (internal or SD card). Falls back to
                  the configured/detected Steam root if not provided.

    Returns the set of game keys whose shortcut is in shortcuts.vdf for at
    least one Steam user and whose write failed for none. Empty when nothing
    could be written (no user, every user skipped, every write failed, or
    nothing to create).
    """
    prog = on_progress or (lambda *a: None)

    # CoD4 MP (CoD4R) and WaW MP (OLED / Other) run from the game's own Steam
    # tile now. Drop their old shortcuts instead of writing them again.
    try:
        remove_merged_mp_shortcuts(steam_root, on_progress)
    except Exception as ex:
        _log.warning("merged MP shortcut cleanup failed: %s", ex)

    to_create = []
    for key, shortcut_def in SHORTCUTS.items():
        if key not in selected_keys:
            continue
        if key not in installed_games:
            continue
        if mp_on_main_tile(key):
            continue
        if key == "t4mp" and not _is_lcd_safe():
            # Only LCD keeps a WaW MP shortcut (Heroic launch). If
            # mp_on_main_tile could not read the config, writing one here
            # would bring back the shortcut the main tile replaced.
            continue
        game = installed_games[key]
        install_dir = game.get("install_dir") or game.get("path")
        if not install_dir:
            continue
        to_create.append((key, shortcut_def, install_dir))
    
    if not to_create:
        prog("No shortcuts to create.")
        return set()
    
    uids = _find_all_steam_uids()
    if not uids:
        prog("⚠ No Steam user accounts found — shortcuts skipped.")
        return set()

    written, failed, skipped_users = set(), set(), 0
    for uid in uids:
        prog(f"Creating shortcuts for user {uid}...")
        
        shortcuts_path = os.path.join(_userdata_dir(), uid, "config", "shortcuts.vdf")
        grid_dir = os.path.join(_userdata_dir(), uid, "config", "grid")
        
        existing_raw = _read_shortcuts_or_skip(shortcuts_path, uid, prog)
        if existing_raw is None or not _entries_parse(existing_raw, uid, prog):
            skipped_users += 1
            continue

        # Strip any existing entries whose AppName matches a shortcut we're
        # about to write. Without this, reinstalls leave stale Exe /
        # LaunchOptions / StartDir fields in place.
        names_to_write = {sd["name"] for _, sd, _ in to_create}
        existing_raw, stripped = _strip_entries_by_name(
            existing_raw, names_to_write
        )
        if stripped:
            prog(f"  Replacing {len(stripped)} stale shortcut(s)...")

        existing_names = [
            n for n in _read_existing_shortcuts(shortcuts_path)
            if n not in stripped
        ]
        next_idx = _get_next_index(existing_raw)
        
        new_entries = []
        new_keys = set()
        
        for key, shortcut_def, install_dir in to_create:
            name = shortcut_def["name"]
            exe_path = os.path.join(install_dir, shortcut_def["exe_name"])
            game_appid = shortcut_def["game_appid"]

            # ── Resolve the game's actual compatdata prefix ───────────────
            # Dynamically find the prefix so it works whether the game is
            # on the internal NVME or an SD card. The shortcut reuses the
            # game's prefix (no separate prefix needed).
            from wrapper import find_compatdata
            _sr = steam_root or default_steam_root()
            game_data = installed_games.get(key, {})
            compatdata_path = find_compatdata(
                _sr, game_appid,
                game_install_dir=game_data.get("install_dir"),
            )
            if not compatdata_path:
                # Prefix doesn't exist yet - fall back to same library as game
                steamapps = os.path.dirname(os.path.dirname(install_dir))
                compatdata_path = os.path.join(steamapps, "compatdata", game_appid)

            # For t4mp (WaW Multiplayer), plutonium.py has replaced CoDWaWmp.exe
            # with a bash wrapper -- Proton cannot run it as a Windows binary.
            # Only LCD gets here (OLED / Other play WaW MP from the main tile,
            # see mp_on_main_tile): a Heroic flatpak shortcut for online play.
            # exe_path (CoDWaWmp.exe) is still used for appid calculation so any
            # existing shortcut entry in Steam is not invalidated.
            if key == "t4mp":
                # Non-Steam shortcut for online play via cache_cleanup.py.
                # t4mp shares appid 10090 with t4sp so it can't use
                # set_launch_options on the Steam library entry — it
                # gets its own non-Steam shortcut instead.
                # cache_cleanup.py cleans the Fossilize shader cache and
                # then execs the Heroic flatpak launch.
                _cleanup_script = os.path.join(
                    os.path.dirname(os.path.abspath(__file__)), "cache_cleanup.py"
                )
                _venv_python = VENV_PYTHON
                actual_exe     = _venv_python
                start_dir      = os.path.dirname(_cleanup_script)
                launch_options = f'"{_cleanup_script}" t4mp steam'
            else:
                # cod4mp here is CoD4x (CoD4R runs from the main tile, see
                # mp_on_main_tile), so no pre-launch update hooks in.
                actual_exe     = exe_path
                start_dir      = install_dir
                launch_options = f'STEAM_COMPAT_DATA_PATH="{compatdata_path}" %command%'

            shortcut_appid = _calc_shortcut_appid(exe_path, name)

            prog(f"  → {name}")
            prog(f"    appid: {shortcut_appid}")

            if name in existing_names:
                prog("    ✓ Shortcut exists")
            else:
                icon_path = os.path.join(grid_dir, f"{shortcut_appid}_icon.{shortcut_def['icon_ext']}")

                entry = _shortcut_entry(shortcut_appid, name, f'"{actual_exe}"', f'"{start_dir}"',
                                        icon_path, launch_options, last_play=int(time.time()))

                entry_bytes = _make_shortcut_entry(next_idx, entry)
                new_entries.append(entry_bytes)
                new_keys.add(key)
                next_idx += 1
                prog("    ✓ Shortcut created")

            # Set GE-Proton as the compat tool for this shortcut's appid,
            # the same way it is set for regular Steam games in ge_proton.py.
            # We use the shortcut_appid (not game_appid) because config.vdf
            # CompatToolMapping is keyed on the appid Steam actually launches.
            #
            # Exception: t4mp on LCD uses a Heroic flatpak shortcut — setting
            # a compat tool would sandbox flatpak inside SLR and break it.
            try:
                import config as cfg
                if key == "t4mp" and cfg.is_lcd():
                    if _clear_compat_tool(str(shortcut_appid)) is False:
                        prog("    ⚠ Could not clear compat tool: Steam's config.vdf was not changed")
                    else:
                        prog("    ✓ Cleared compat tool (LCD HGL shortcut)")
                else:
                    from wrapper import set_compat_tool
                    ge_version = cfg.get_ge_proton_version()
                    if ge_version:
                        if set_compat_tool([str(shortcut_appid)], ge_version) is False:
                            prog("    ⚠ Could not set compat tool: Steam's config.vdf was not changed")
                        else:
                            prog(f"    ✓ GE-Proton {ge_version} set")
                    else:
                        prog("    ⚠ GE-Proton version unknown — compat tool not set")
            except Exception as ex:
                prog(f"    ⚠ Could not set compat tool for shortcut: {ex}")

            _download_artwork(grid_dir, shortcut_appid, shortcut_def, prog,
                              force=True, clean_stale=True)
            _assign_controller_config(uid, shortcut_appid, shortcut_def, gyro_mode, prog, name)
        
        user_keys = {key for key, _, _ in to_create}
        if new_entries:
            try:
                _write_shortcuts_vdf(shortcuts_path, existing_raw, new_entries)
                prog("  ✓ shortcuts.vdf saved")
                written |= user_keys
            except Exception as e:
                prog(f"  ⚠ Failed to write shortcuts.vdf: {e}")
                failed |= new_keys
                written |= user_keys - new_keys
        else:
            prog("  ✓ No new shortcuts needed")
            written |= user_keys

    ok = written - failed
    if skipped_users or failed or ok != {key for key, _, _ in to_create}:
        prog("⚠ Non-Steam shortcuts not created for every Steam user; see above.")
    else:
        prog("✓ Non-Steam shortcuts created.")
    return ok


def apply_steam_artwork(selected_keys: list, on_progress=None):
    """
    Download and apply custom artwork for Steam-owned MP/ZM games.

    Uses the Steam appid directly as the grid filename prefix, so files
    like 10190p.jpg, 10190_hero.png end up in the grid folder and Steam
    picks them up on next launch.

    selected_keys — list of game keys the user selected (e.g. ["iw4mp", "t6zm"])
    on_progress   — optional callback(msg: str)
    """

    prog = on_progress or (lambda *a: None)

    # Map game keys to Steam appids that have custom artwork
    KEY_TO_STEAM_APPID = {
        "iw4mp":     "10190",
        "iw5mp":     "42690",
        "iw5mp_ds":  "42750",
        "t5mp":      "42710",
        "t6mp":      "202990",
        "t6zm":      "212910",
    }

    to_apply = []
    for key in selected_keys:
        steam_appid = KEY_TO_STEAM_APPID.get(key)
        if not steam_appid:
            continue
        art_def = STEAM_ARTWORK.get(steam_appid)
        if not art_def:
            continue
        to_apply.append((key, steam_appid, art_def))

    if not to_apply:
        return

    uids = _find_all_steam_uids()
    if not uids:
        prog("⚠ No Steam user accounts found — artwork skipped.")
        return

    for uid in uids:
        grid_dir = os.path.join(_userdata_dir(), uid, "config", "grid")
        try:
            os.makedirs(grid_dir, exist_ok=True)
        except OSError as ex:
            # One account's folder must not stop the artwork for the others
            _log.warning("artwork skipped for uid %s: %s", uid, ex)
            prog(f"  ⚠ Artwork skipped for Steam user {uid}: {ex}")
            continue

        for key, steam_appid, art_def in to_apply:
            prog(f"  Downloading artwork for {key} (appid {steam_appid})...")
            _download_artwork(grid_dir, int(steam_appid), art_def, prog,
                              force=True, clean_stale=True)

    prog(f"✓ Steam artwork applied for {len(to_apply)} game(s).")


# Mod clients whose exe replaces the game's in own shortcuts; the appid CRC hashes this exe.
_OWN_MOD_EXES = {"iw4mp": "iw4x.exe", "cod4sp": "iw3sp_mod.exe"}


def own_shortcut_exe(key: str, game: dict) -> str:
    mod, d = _OWN_MOD_EXES.get(key), game.get("install_dir")
    return os.path.join(d, mod) if mod and d else game.get("exe_path", "")


def own_shortcut_appid(key: str, game: dict) -> int:
    """The shortcut appid of an own-copy game, as enrich_own_games computes
    it (quoted shortcut exe + canonical name). Its prefix is
    compatdata/<this appid>, not the Steam appid's.

    Hashes own_shortcut_exe -- the mod client exe the shortcut runs
    (iw4x.exe, iw3sp_mod.exe), else the
    game exe -- like enrich_own_games and controller_profiles. It used to
    hash exe_path, so e.g. updating an own IW3SP-MOD from My Games put it
    into a different, empty prefix."""
    return _calc_shortcut_appid(f'"{own_shortcut_exe(key, game)}"', OWN_SHORTCUTS[key]["name"])


def own_plut_prefix(key: str, game: dict) -> str:
    """Prefix for an own-copy Plutonium game. WaW is one game, so t4mp uses
    the t4sp prefix, same as Steam WaW sharing 10090: one Plutonium copy,
    one storage/t4 (stats, mods) for SP, ZM and MP. The MP shortcut keeps
    its own appid and points here through STEAM_COMPAT_DATA_PATH."""
    if key == "t4mp":
        from detect_games import GAMES
        key = "t4sp"
        exe = os.path.join(game["install_dir"], GAMES["t4sp"]["exe"])
    else:
        exe = game["exe_path"]
    appid = _calc_shortcut_appid(f'"{exe}"', OWN_SHORTCUTS[key]["name"])
    return os.path.join(_compat_root(), str(appid))


def _migrate_waw_mp_prefix(old_compat: str, new_compat: str, prog):
    """Copy WaW MP stats and mods from the old separate MP prefix into the
    shared WaW prefix. Copy only, newer file wins; the old prefix is left
    untouched so nothing can be lost."""
    rel = os.path.join("pfx", "drive_c", "users", "steamuser", "AppData",
                       "Local", "Plutonium", "storage", "t4")
    copied = 0
    for part in ("players", "mods"):
        src_root = os.path.join(old_compat, rel, part)
        for dirpath, _, files in os.walk(src_root):
            for f in files:
                src = os.path.join(dirpath, f)
                dst = os.path.join(new_compat, rel, part, os.path.relpath(src, src_root))
                try:
                    if os.path.exists(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
                        continue
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src, dst)
                    copied += 1
                except OSError as ex:
                    _log.warning("WaW MP migrate: %s: %s", src, ex)
                    prog(f"  ⚠ Could not copy {src}: {ex}")
    if copied:
        prog(f"  WaW MP now shares the WaW prefix: copied {copied} stats/mod file(s).")
        prog(f"  Old MP prefix kept at {old_compat}; delete it to free space.")


def enrich_own_games(own_games: dict, selected_keys: list,
                     on_progress=None):
    """
    Compute shortcut appids, compatdata paths, resolved exe paths, and
    launch options for own games — WITHOUT writing any VDF entries,
    artwork, controller configs, or compat tool mappings.

    Must run early in the install flow so prefix creation can use the
    computed compatdata_path. The actual shortcut writing is deferred to
    write_own_shortcuts(), which should run AFTER all mod client installs
    so every target exe exists on disk.

    own_games     — dict {key: game_dict} from detect_games / OwnScanScreen
    selected_keys — list of game keys the user selected
    on_progress   — optional callback(msg: str)

    Returns own_games dict enriched with:
      shortcut_appid, compatdata_path, source, current_name,
      _own_actual_exe, _own_launch_options
    """
    prog = on_progress or (lambda *a: None)

    _PLUT_KEYS = {"t4sp", "t4mp", "t5sp", "t5mp", "t6zm", "t6mp",
                  "iw5mp"}

    for key in selected_keys:
        if key not in OWN_SHORTCUTS:
            continue
        if key not in own_games:
            continue
        game = own_games[key]
        install_dir = game.get("install_dir")
        if not install_dir:
            continue

        shortcut_def = OWN_SHORTCUTS[key]
        name         = shortcut_def["name"]
        exe_path     = game["exe_path"]

        # Calculate appid from quoted exe + canonical name.
        quoted_exe     = f'"{exe_path}"'
        shortcut_appid = _calc_shortcut_appid(quoted_exe, name)

        # Own games get a CRC-based prefix keyed on the shortcut appid,
        # except WaW MP which shares the WaW SP prefix (see own_plut_prefix).
        compatdata_path = os.path.join(_compat_root(), str(shortcut_appid))
        if key == "t4mp":
            import config as _cfg
            compatdata_path = own_plut_prefix(key, game)
            if not _cfg.is_lcd():
                _migrate_waw_mp_prefix(
                    os.path.join(_compat_root(), str(shortcut_appid)), compatdata_path, prog)

        # Enrich the game dict so downstream code has the appid and paths
        game["shortcut_appid"]  = shortcut_appid
        game["compatdata_path"] = compatdata_path
        game["source"]          = "own"
        game["current_name"]    = name

        # ── Resolve the actual exe and launch options per client type ──
        actual_exe = own_shortcut_exe(key, game)
        if key in _PLUT_KEYS:
            import config as _cfg
            if _cfg.is_lcd():
                # LCD Plutonium: shortcut handled separately by heroic.py.
                # Still enrich the dict — install_plutonium needs the paths.
                game["_own_actual_exe"]      = None
                game["_own_launch_options"]  = None
                prog(f"  → {name}  (LCD path — shortcut handled separately)")
                continue

            plut_dir = os.path.join(
                compatdata_path,
                "pfx", "drive_c", "users", "steamuser",
                "AppData", "Local", "Plutonium",
            )
            actual_exe = os.path.join(plut_dir, "bin", "plutonium-launcher-win32.exe")
            from steam_common import prelaunch_prefix
            launch_options = (
                f'STEAM_COMPAT_DATA_PATH="{compatdata_path}" '
                f'{prelaunch_prefix(key)}%command% "plutonium://play/{key}"'
            )

        elif key == "iw4mp":
            # Run the launcher first so own installs self-update like Steam
            # copies; --arch x86 skips its x86/x64 picker.
            launch_options = "bash -c 'exec \"${@/iw4x.exe/iw4x-launcher.exe}\" --arch x86' -- %command%"

        elif key in ("iw4sp", "iw5sp"):
            # Same exe keeps the appid stable; IW-Pad's launcher picks the AlterWare client.
            from sp_mod import build_sp_launch_option
            launch_options = build_sp_launch_option(key)

        elif key == "t6sp":
            # Same swap as the Steam copy: stock t6sp.exe keeps the appid stable
            from t6sp_mod import LAUNCH_OPTS
            launch_options = LAUNCH_OPTS

        else:
            launch_options = ""

        # Recalculate appid from actual_exe (mod client exe may differ
        # from the original game exe used above).
        #
        # Skip for Plutonium keys — their actual_exe path is built from
        # compatdata_path which embeds the initial appid. Recalculating
        # produces a *different* appid (different exe path → different CRC),
        # causing the shortcut to point at a prefix that was never created.
        # The initial appid is correct for Plutonium because the prefix,
        # launch options, and exe path all reference it consistently.
        if key not in _PLUT_KEYS:
            quoted_actual = f'"{actual_exe}"'
            final_appid   = _calc_shortcut_appid(quoted_actual, name)
            if final_appid != shortcut_appid:
                shortcut_appid  = final_appid
                compatdata_path = os.path.join(_compat_root(), str(shortcut_appid))
                game["shortcut_appid"]  = shortcut_appid
                game["compatdata_path"] = compatdata_path

        # Store resolved values for write_own_shortcuts() to use later
        game["_own_actual_exe"]     = actual_exe
        game["_own_launch_options"] = launch_options

        prog(f"  → {name}  appid: {shortcut_appid}")

    return own_games


def write_own_shortcuts(own_games: dict, selected_keys: list,
                        gyro_mode: str, on_progress=None):
    """
    Write non-Steam shortcut VDF entries, download artwork, assign
    controller configs, and set GE-Proton compat tool for own games.

    Must run AFTER all mod client installs so every target exe exists
    on disk. Reads enrichment data (shortcut_appid, _own_actual_exe,
    _own_launch_options) previously set by enrich_own_games().

    own_games     — dict {key: game_dict} enriched by enrich_own_games()
    selected_keys — list of game keys the user selected
    gyro_mode     — "on" or "off"
    on_progress   — optional callback(msg: str)

    Returns the set of game keys whose shortcut was written for at least one
    Steam user and whose write failed for none. Empty when nothing could be
    written (no user, every user skipped, every write failed, or nothing to
    write -- LCD Plutonium keys are left to heroic.py and never included).
    """
    prog = on_progress or (lambda *a: None)

    # Clean up orphaned shortcuts from older DeckOps builds before
    # writing new entries. Safe to call every time -- no-ops if clean.
    cleanup_orphan_shortcuts(on_progress=on_progress)

    _PLUT_KEYS = {"t4sp", "t4mp", "t5sp", "t5mp", "t6zm", "t6mp",
                  "iw5mp"}

    to_create = {}
    for key in selected_keys:
        if key not in OWN_SHORTCUTS:
            continue
        if key not in own_games:
            continue
        game = own_games[key]
        if not game.get("install_dir"):
            continue
        # Skip LCD Plutonium keys — handled separately by heroic.py
        if game.get("_own_actual_exe") is None and key in _PLUT_KEYS:
            continue
        to_create[key] = (OWN_SHORTCUTS[key], game)

    if not to_create:
        prog("No non-Steam game shortcuts to write.")
        return set()

    if "t6sp" in to_create:
        _drop_old_t6sp_appid(to_create["t6sp"][1], prog)

    uids = _find_all_steam_uids()
    if not uids:
        prog("⚠ No Steam user accounts found — own shortcuts skipped.")
        return set()

    written, failed, skipped_users = set(), set(), 0
    for uid in uids:
        prog(f"Writing own game shortcuts for user {uid}...")

        shortcuts_path = os.path.join(_userdata_dir(), uid, "config", "shortcuts.vdf")
        grid_dir = os.path.join(_userdata_dir(), uid, "config", "grid")

        existing_raw = _read_shortcuts_or_skip(shortcuts_path, uid, prog)
        if existing_raw is None or not _entries_parse(existing_raw, uid, prog):
            skipped_users += 1
            continue

        # Strip any existing entries whose AppName matches a shortcut we're
        # about to write so reinstalls replace stale entries cleanly.
        names_to_write = {d["name"] for d, _ in to_create.values()}
        existing_raw, stripped = _strip_entries_by_name(
            existing_raw, names_to_write
        )
        if stripped:
            prog(f"  Replacing {len(stripped)} stale shortcut(s)...")

        existing_names = [
            n for n in _read_existing_shortcuts(shortcuts_path)
            if n not in stripped
        ]

        next_idx = _get_next_index(existing_raw)

        new_entries = []

        for key, (shortcut_def, game) in to_create.items():
            name          = shortcut_def["name"]
            install_dir   = game["install_dir"]
            actual_exe    = game["_own_actual_exe"]
            launch_options = game["_own_launch_options"]
            shortcut_appid = game["shortcut_appid"]

            icon_path = os.path.join(
                grid_dir, f"{shortcut_appid}_icon.{shortcut_def['icon_ext']}"
            )

            if not os.path.exists(actual_exe):
                prog(f"  → {name}")
                prog(f"    ⚠ {os.path.basename(actual_exe)} not found — shortcut will be created anyway")
            else:
                prog(f"  → {name}")
            prog(f"    appid: {shortcut_appid}")

            if name in existing_names:
                prog("    ⚠ Unexpected name collision after strip")

            entry = _shortcut_entry(shortcut_appid, name, f'"{actual_exe}"', f'"{install_dir}"', icon_path, launch_options)

            entry_bytes = _make_shortcut_entry(next_idx, entry)
            new_entries.append(entry_bytes)
            next_idx += 1
            prog("    ✓ Shortcut created")

            # Download artwork
            _download_artwork(grid_dir, shortcut_appid, shortcut_def, prog,
                              force=True, clean_stale=True)

            # Assign controller config
            _assign_controller_config(uid, shortcut_appid, shortcut_def, gyro_mode, prog, name)

            # Set GE-Proton compat tool
            try:
                import config as _cfg
                from wrapper import set_compat_tool
                ge_version = _cfg.get_ge_proton_version()
                if ge_version:
                    if set_compat_tool([str(shortcut_appid)], ge_version) is False:
                        prog("    ⚠ Could not set GE-Proton: Steam's config.vdf was not changed")
                    else:
                        prog(f"    ✓ GE-Proton {ge_version} set")
            except Exception as ex:
                prog(f"    ⚠ Could not set GE-Proton: {ex}")

        if new_entries:
            try:
                _write_shortcuts_vdf(shortcuts_path, existing_raw, new_entries)
                prog("  ✓ shortcuts.vdf saved")
                written |= set(to_create)
            except Exception as e:
                prog(f"  ⚠ Failed to write shortcuts.vdf: {e}")
                failed |= set(to_create)
        else:
            prog("  ✓ No new shortcuts needed")
            written |= set(to_create)

    ok = written - failed
    if skipped_users or failed or ok != set(to_create):
        prog("⚠ Own game shortcuts not written for every Steam user; see above.")
    else:
        prog("✓ Own game shortcuts written.")
    return ok


def create_own_shortcuts(own_games: dict, selected_keys: list,
                        gyro_mode: str, on_progress=None, steam_root: str = None):
    """
    Legacy wrapper — enriches own game dicts AND writes shortcuts in one
    call. Kept for backward compatibility. New code should call
    enrich_own_games() early and write_own_shortcuts() after installs.

    Returns own_games dict enriched with shortcut_appid, compatdata_path,
    and source fields.
    """
    own_games = enrich_own_games(own_games, selected_keys,
                                 on_progress=on_progress)
    write_own_shortcuts(own_games, selected_keys, gyro_mode,
                        on_progress=on_progress)
    return own_games


# ── DeckOps Plutonium Offline Launcher shortcut ──────────────────────────────
# The launcher is a Windows exe (DeckOps_Offline.exe) built with PyInstaller
# that runs inside GE-Proton as a non-Steam shortcut. It shows installed
# Plutonium games and lets users pick a mode to launch. The bootstrapper
# runs as a direct Windows-to-Windows subprocess inside the same Wine/Proton
# session, so all games (including T4/T5) work in Game Mode.
#
# Both OLED and LCD Decks get this shortcut — it's the unified Plutonium
# offline entry point.

LAUNCHER_TITLE = "DeckOps: Plutonium Offline"

# Path to the wrapper shell script relative to the DeckOps install directory.
# launcher_offline.sh manages its own Proton prefix, runs DeckOps_Offline.exe,
# reads the intent file, and exec's the per-game LAN wrapper.
_LAUNCHER_SH_REL = os.path.join("assets", "LAN", "launcher_offline.sh")

# Path to the Windows exe — kept for appid migration (old shortcut pointed
# at the exe directly; new shortcut points at the shell script).
_LAUNCHER_EXE_REL = os.path.join("assets", "LAN", "DeckOps_Offline.exe")
# Publish the Steam entry point last. It expects the matching EXE and LAN runner.
_LAUNCHER_BUNDLE = ("DeckOps_Offline.exe", "lan_server.sh", "launcher_offline.sh")

# Custom DeckOps Plutonium launcher artwork. Hosted in the repo so updates
# ship with the source. _download_artwork below always re-downloads on
# install so URL/asset changes propagate to existing setups.
LAUNCHER_ART = {
    "icon_url":  asset_url("assets/images/icon.png"),
    "grid_url":  asset_url("assets/images/heroes/deckops_grid.png"),
    "wide_url":  asset_url("assets/images/heroes/deckops_launcher_banner.png"),
    "hero_url":  asset_url("assets/images/heroes/deckops_hero.png"),
    "logo_url":  asset_url("assets/images/heroes/deckops.png"),
    "icon_ext": "png", "grid_ext": "png", "wide_ext": "png", "hero_ext": "png", "logo_ext": "png",
}

# Old exe paths used by previous launcher versions. Needed so migration can
# calculate old appids and strip stale artwork / compat tool entries.
_OLD_LAUNCHER_EXE = VENV_PYTHON
_OLD_LAUNCHER_EXE_DIRECT = os.path.join(INSTALL_DIR, _LAUNCHER_EXE_REL)


def launcher_run_url() -> str:
    """Steam URL that starts the Offline launcher shortcut (same appid as create_launcher_shortcut)."""
    appid = _calc_shortcut_appid(f'"{os.path.join(INSTALL_DIR, _LAUNCHER_SH_REL)}"', LAUNCHER_TITLE)
    return f"steam://rungameid/{(appid << 32) | 0x02000000}"


def get_launcher_plut_dir() -> str:
    """
    Return the Plutonium directory inside the launcher's Wine prefix.

    launcher_offline.sh uses a fixed prefix at ~/.local/share/deckops/
    launcher_prefix/ (not the Steam shortcut compatdata). Inside Wine,
    LOCALAPPDATA resolves to this prefix's AppData/Local, so Plutonium
    lives here.
    """
    return os.path.join(
        os.path.expanduser("~/.local/share/deckops/launcher_prefix"),
        "pfx", "drive_c", "users", "steamuser",
        "AppData", "Local", "Plutonium",
    )


def _launcher_launch_opts(shortcut_appid: int) -> str:
    """
    Return launch options for the offline launcher shortcut.

    The shell script handles PROTON_NO_FSYNC/ESYNC internally,
    so no env vars needed in Steam launch options.
    """
    return ""


def _launcher_file_usable(path):
    return (not os.path.islink(path) and os.path.isfile(path) and os.path.getsize(path) > 0
            and (not path.endswith(".sh") or os.name != "posix" or os.access(path, os.X_OK)))


def _launcher_blob_ids(ref):
    import json
    import urllib.request
    from identity import GITHUB_USER, GITHUB_REPO

    api = f"https://api.github.com/repos/{GITHUB_USER}/{GITHUB_REPO}/contents/assets/LAN?ref={ref}"
    request = urllib.request.Request(api, headers={"User-Agent": "DeckOps"})
    with urllib.request.urlopen(request, timeout=15) as r:
        entries = json.load(r)
    if not isinstance(entries, list):
        raise ValueError("invalid launcher file listing")
    want = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("name") not in _LAUNCHER_BUNDLE:
            continue
        name, sha = entry["name"], entry.get("sha")
        if name in want or entry.get("type") != "file" or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError(f"invalid launcher file entry: {name}")
        want[name] = sha
    missing = [name for name in _LAUNCHER_BUNDLE if name not in want]
    if missing:
        raise ValueError(f"incomplete launcher bundle on GitHub: {', '.join(missing)}")
    return want


def repair_launcher_files(prog=lambda m: None):
    """Verify the complete Offline Launcher bundle against the installed DeckOps commit.

    Steam is closed by the caller. Serialize with DeckOps updates, stage and verify
    replacements before publishing, and roll back if a per-file replace fails.
    Return False only when verification was unavailable and the local bundle still
    looks usable; never claim an incomplete local bundle was repaired.
    """
    import tempfile
    from identity import GITHUB_USER, GITHUB_REPO
    from steam_common import git_blob_sha
    from update_manifest import update_lock

    assets = os.path.join(INSTALL_DIR, "assets")
    folder = os.path.join(assets, "LAN")
    paths = {name: os.path.join(folder, name) for name in _LAUNCHER_BUNDLE}
    with update_lock(INSTALL_DIR):
        if os.path.lexists(os.path.join(INSTALL_DIR, ".update", "transaction.json")):
            raise RuntimeError("Open DeckOps again to recover the interrupted update before repairing the launcher")
        if os.path.islink(assets) or os.path.islink(folder):
            raise OSError("Cannot repair launcher files in a symlinked asset directory")
        try:
            with open(os.path.join(INSTALL_DIR, "VERSION")) as f:
                ref = f.read().strip()
            # A moving branch could replace the launcher with files that do not
            # match the installed Python code, even if each download verifies.
            if not re.fullmatch(r"[0-9a-f]{40}", ref):
                raise ValueError("VERSION does not contain an installed commit SHA")
            want = _launcher_blob_ids(ref)
        except (OSError, ValueError) as ex:
            prog(f"  ⚠ Could not check the launcher files: {ex}")
            missing = [name for name, path in paths.items() if not _launcher_file_usable(path)]
            if missing:
                raise OSError(f"Cannot repair incomplete launcher bundle: {', '.join(missing)}") from ex
            return False

        matches = {}
        for name, path in paths.items():
            if os.path.lexists(path) and not (os.path.islink(path) or os.path.isfile(path)):
                raise OSError(f"Launcher path is not a file: {path}")
            matches[name] = (not os.path.islink(path) and os.path.isfile(path)
                             and git_blob_sha(path) == want[name])
        changes = [name for name, path in paths.items() if not matches[name] or not _launcher_file_usable(path)]
        if not changes:
            return True

        os.makedirs(folder, exist_ok=True)
        stage = tempfile.mkdtemp(prefix=".launcher-repair-", dir=folder)
        committed = []
        backups = {}
        restore_failed = False
        try:
            for name in changes:
                path, new = paths[name], os.path.join(stage, name)
                if matches[name]:
                    shutil.copy2(path, new)  # Correct the script mode without another download.
                else:
                    prog(f"  Downloading {name}...")
                    url = f"https://raw.githubusercontent.com/{GITHUB_USER}/{GITHUB_REPO}/{ref}/assets/LAN/{name}"
                    download(url, new, headers={"User-Agent": "DeckOps"}, digest=f"gitblob:{want[name]}")
                if name.endswith(".sh"):
                    os.chmod(new, 0o755)
                if not _launcher_file_usable(new) or git_blob_sha(new) != want[name]:
                    raise OSError(f"{name} does not match the launcher bundle on GitHub")
                if os.path.lexists(path):
                    backups[name] = new + ".old"
                    shutil.copy2(path, backups[name], follow_symlinks=False)

            for name in changes:
                os.replace(os.path.join(stage, name), paths[name])
                committed.append(name)
        except BaseException:
            for name in reversed(committed):
                try:
                    if name in backups:
                        os.replace(backups[name], paths[name])
                    else:
                        os.unlink(paths[name])
                except OSError:
                    restore_failed = True
                    _log.error("Could not restore %s; launcher repair backups kept in %s",
                               paths[name], stage, exc_info=True)
            raise
        finally:
            if not restore_failed:
                shutil.rmtree(stage, ignore_errors=True)
        prog("  ✓ Offline launcher bundle verified and repaired")
    return True


def create_launcher_shortcut(on_progress=None):
    """
    Create a non-Steam shortcut for the DeckOps Plutonium Offline Launcher.

    The shortcut runs launcher_offline.sh, which manages its own Proton
    prefix, launches DeckOps_Offline.exe for the game picker UI, reads the
    intent file when the exe exits, and exec's the per-game LAN wrapper
    in the correct per-game Proton prefix.

    No compat tool is set — the shell script invokes Proton directly.
    Called once after Plutonium games are set up — both OLED and LCD.

    Returns True when the shortcut is in Steam for at least one account afterwards,
    False when nothing could be created (files missing, no account, write failed).
    """
    prog = on_progress or (lambda *a: None)

    launcher_sh = os.path.join(INSTALL_DIR, _LAUNCHER_SH_REL)
    launcher_exe = os.path.join(INSTALL_DIR, _LAUNCHER_EXE_REL)

    if not os.path.exists(launcher_sh):
        prog(f"  Launcher script not found: {launcher_sh}")
        return False

    if not os.path.exists(launcher_exe):
        prog(f"  Launcher exe not found: {launcher_exe}")
        return False

    exe_path  = f'"{launcher_sh}"'
    start_dir = f'"{os.path.dirname(launcher_sh)}"'

    shortcut_appid = _calc_shortcut_appid(exe_path, LAUNCHER_TITLE)

    uids = _find_all_steam_uids()
    if not uids:
        prog("  No Steam user accounts found - launcher shortcut skipped.")
        return False

    in_steam = False
    for uid in uids:
        shortcuts_path = os.path.join(_userdata_dir(), uid, "config", "shortcuts.vdf")
        grid_dir = os.path.join(_userdata_dir(), uid, "config", "grid")

        existing_raw = _read_shortcuts_or_skip(shortcuts_path, uid, prog)
        if existing_raw is None or not _entries_parse(existing_raw, uid, prog):
            continue
        existing_names = _read_existing_shortcuts(shortcuts_path)

        # ── Migration ────────────────────────────────────────────────────
        # Remove stale launcher shortcuts from prior versions so users
        # don't end up with duplicates.
        _stale_names = set()
        _stale_appids = set()

        # 1) Very old name: "DeckOps: Plutonium Launcher"
        _OLD_LAUNCHER_TITLE = "DeckOps: Plutonium Launcher"
        if _OLD_LAUNCHER_TITLE in existing_names:
            _stale_names.add(_OLD_LAUNCHER_TITLE)

        # 2) Old python3-based exe path
        _old_py_exe = f'"{_OLD_LAUNCHER_EXE}"'
        _old_py_appid = _calc_shortcut_appid(_old_py_exe, LAUNCHER_TITLE)
        if _old_py_appid != shortcut_appid:
            _stale_appids.add(_old_py_appid)

        # 3) Old exe-direct path (DeckOps_Offline.exe without wrapper script)
        _old_exe_direct = f'"{_OLD_LAUNCHER_EXE_DIRECT}"'
        _old_exe_appid = _calc_shortcut_appid(_old_exe_direct, LAUNCHER_TITLE)
        if _old_exe_appid != shortcut_appid:
            _stale_appids.add(_old_exe_appid)

        # If the current title exists but under an old appid, strip it
        # so the new entry (with the shell script path) can be written fresh.
        # Only when an entry's own appid really differs: _stale_appids always
        # holds the old formulas' appids, so keying on it recreated a correct
        # shortcut on every install/repair and reset the user's edits to it.
        if LAUNCHER_TITLE in existing_names and any(
                a != shortcut_appid for a in _entry_appids(existing_raw, LAUNCHER_TITLE)):
            _stale_names.add(LAUNCHER_TITLE)

        _stripped = []
        if _stale_names:
            existing_raw, _stripped = _strip_entries_by_name(
                existing_raw, _stale_names
            )
            if _stripped:
                for _sn in _stripped:
                    prog(f"  Removed stale launcher shortcut: {_sn}")
            existing_names = [n for n in existing_names if n not in _stale_names]

            # Clean up artwork and compat tool entries for old appids
            for _old_appid in _stale_appids:
                try:
                    import glob as _glob
                    for _f in _glob.glob(os.path.join(grid_dir, f"{_old_appid}*")):
                        try:
                            os.remove(_f)
                        except OSError:
                            _log.debug("file removal failed", exc_info=True)
                    prog(f"  Cleaned old launcher artwork (appid {_old_appid})")
                except Exception:
                    _log.debug("file removal failed", exc_info=True)

                try:
                    _clear_compat_tool(str(_old_appid))
                    prog(f"  Cleared old compat tool entry (appid {_old_appid})")
                except Exception:
                    _log.debug("operation failed", exc_info=True)

        next_idx = _get_next_index(existing_raw)

        icon_path = os.path.join(
            grid_dir, f"{shortcut_appid}_icon.{LAUNCHER_ART['icon_ext']}"
        )

        if LAUNCHER_TITLE in existing_names:
            prog("  Launcher shortcut already exists")
            in_steam = True
            if _stripped:
                # Only an old-title entry went (the current one is right): without
                # writing, it was "removed" in the message and stayed in Steam
                try:
                    _write_shortcuts_vdf(shortcuts_path, existing_raw, [])
                except Exception as e:
                    prog(f"  Failed to remove the stale launcher shortcut: {e}")
        else:
            entry = _shortcut_entry(shortcut_appid, LAUNCHER_TITLE, exe_path, start_dir, icon_path, _launcher_launch_opts(shortcut_appid))

            entry_bytes = _make_shortcut_entry(next_idx, entry)
            try:
                _write_shortcuts_vdf(shortcuts_path, existing_raw, [entry_bytes])
                prog(f"  Launcher shortcut created: {LAUNCHER_TITLE}")
                in_steam = True
            except Exception as e:
                prog(f"  Failed to write launcher shortcut: {e}")

        # Always re-download launcher artwork (URLs may change between versions).
        _download_artwork(grid_dir, shortcut_appid, LAUNCHER_ART, prog,
                          force=True, clean_stale=True)

        # Assign the user's chosen controller template so games launched
        # from the launcher inherit the correct gamepad layout. The launcher
        # runs as a non-Steam shortcut and Steam applies its controller
        # config to all child processes — so the template here is what the
        # actual game will use. "standard" is correct for most Plutonium
        # games (the majority are Treyarch titles using standard layout).
        try:
            import config as _cfg
            _gyro = _cfg.get_gyro_mode() or "on"
        except Exception:
            _gyro = "on"
        _assign_controller_config(uid, shortcut_appid,
                                  {"template_type": "standard"},
                                  _gyro, prog, LAUNCHER_TITLE)

        # No compat tool needed — launcher_offline.sh invokes Proton directly.
        # Clear any stale compat tool entry from previous exe-based shortcut
        # that may have been set for the new appid by a partial migration.
        try:
            from wrapper import clear_compat_tool
            clear_compat_tool([str(shortcut_appid)])
        except Exception:
            _log.debug("operation failed", exc_info=True)

    prog(f"  Launcher shortcut appid: {shortcut_appid}")
    return in_steam


def remove_launcher_shortcut(on_progress=None):
    """Offline Mode removed: take the offline launcher shortcut and its artwork out.
    False when it may still be in Steam for some account."""
    exe_path = f'"{os.path.join(INSTALL_DIR, _LAUNCHER_SH_REL)}"'
    return remove_shortcut(LAUNCHER_TITLE, exe_path, LAUNCHER_ART, on_progress=on_progress)


# --- Repair: re-add any DeckOps shortcut missing from shortcuts.vdf
# Steam must already be closed; it rewrites shortcuts.vdf on exit.

def _old_t6sp_appid(game: dict) -> int:
    # Own BO2 SP shortcuts used to target T6SP-Mod.exe directly
    return _calc_shortcut_appid(f'"{os.path.join(game["install_dir"], "T6SP-Mod.exe")}"',
                                OWN_SHORTCUTS["t6sp"]["name"])


def _drop_old_t6sp_appid(game: dict, prog):
    """Before the BO2 SP shortcut is rewritten: if it is still on the old
    T6SP-Mod.exe appid, remove that appid's artwork and compat tool entry.
    The old prefix stays (it may hold saves)."""
    import glob
    old = _old_t6sp_appid(game)
    if get_shortcut_appid(OWN_SHORTCUTS["t6sp"]["name"]) != old:
        return
    for uid in _find_all_steam_uids():
        for f in glob.glob(os.path.join(_userdata_dir(), uid, "config", "grid", f"{old}*")):
            try:
                os.remove(f)
            except OSError:
                _log.debug("file removal failed", exc_info=True)
    try:
        _clear_compat_tool(str(old))
    except Exception:
        _log.debug("compat tool clear failed", exc_info=True)
    prog(f"  Old BO2 Singleplayer shortcut (appid {old}) cleaned up; its prefix is kept at "
         f"{os.path.join(_compat_root(), str(old))}")


def migrate_own_t6sp(game: dict, on_progress=None) -> bool:
    """Move an own BO2 SP shortcut that still targets T6SP-Mod.exe to t6sp.exe +
    the swap launch option (write_own_shortcuts cleans up the old appid).
    Steam must be closed. True only when the moved shortcut was written."""
    import config as cfg
    if get_shortcut_appid(OWN_SHORTCUTS["t6sp"]["name"]) != _old_t6sp_appid(game):
        return False
    (on_progress or (lambda *a: None))("Moving the BO2 Singleplayer shortcut to t6sp.exe...")
    own = enrich_own_games({"t6sp": game}, ["t6sp"], on_progress)
    return "t6sp" in write_own_shortcuts(own, ["t6sp"], cfg.get_gyro_mode() or "on", on_progress)


def expected_shortcuts(setup: dict) -> tuple[dict, bool]:
    """The non-Steam shortcuts DeckOps should have for this setup:
    ({key: (kind, name)}, offline launcher expected). kind is "steam"
    (CoD4x MP, LCD WaW MP), "own" (own copies) or "heroic" (LCD own Plutonium)."""
    import config as cfg
    from plutonium_lcd import HEROIC_PLUT_GAMES
    lcd = cfg.is_lcd()
    expected = {}
    for key, entry in (setup or {}).items():
        if not isinstance(entry, dict):
            continue
        src = entry.get("source", "steam")
        if src == "steam" and key in SHORTCUTS and not mp_on_main_tile(key):
            expected[key] = ("steam", SHORTCUTS[key]["name"])
        elif src == "own" and lcd and key in HEROIC_PLUT_GAMES:
            expected[key] = ("heroic", HEROIC_PLUT_GAMES[key]["title"])
        elif src == "own" and key in OWN_SHORTCUTS:
            expected[key] = ("own", OWN_SHORTCUTS[key]["name"])
    # The offline launcher exists only with Offline Mode added
    has_launcher = bool(cfg.get_offline_mode()) and any(
        isinstance(e, dict) and e.get("client") == "plutonium" for e in (setup or {}).values())
    return expected, has_launcher


def shortcut_wants_ge(key: str, kind: str) -> bool:
    """True if DeckOps maps this shortcut to GE-Proton. Heroic shortcuts and
    LCD WaW MP (a flatpak launch) must have no compat tool."""
    if kind == "own":
        return True
    if kind == "steam":
        import config as cfg
        return not (key == "t4mp" and cfg.is_lcd())
    return False


def present_shortcut_names() -> set | None:
    """Shortcut names every Steam user has, or None if there is no user."""
    present = None
    for uid in _find_all_steam_uids():
        names = set(_read_existing_shortcuts(
            os.path.join(_userdata_dir(), uid, "config", "shortcuts.vdf")))
        present = names if present is None else present & names
    return present


def _remap_shortcut_ge(steam_root: str, expected: dict, present: set, prog) -> list:
    """Point present GE-Proton shortcuts that have no compat tool, a missing
    GE-Proton or another GE-Proton than DeckOps's at DeckOps's GE-Proton.
    A non-GE tool the player picked is left alone. Returns the names fixed."""
    import config as cfg
    from setup_check import _compat_tool, _ge_installed
    pinned = cfg.get_ge_proton_version()
    if not pinned or not _ge_installed(steam_root, pinned):
        return []
    fixed = []
    for key, (kind, name) in expected.items():
        if name not in present or not shortcut_wants_ge(key, kind):
            continue
        appid = get_shortcut_appid(name)
        if appid is None:
            continue
        tool = _compat_tool(steam_root, str(appid))
        if tool is None or tool == pinned or (tool and not tool.startswith("GE-Proton")):
            continue
        try:
            from wrapper import set_compat_tool
            if set_compat_tool([str(appid)], pinned) is not False:
                prog(f"  ✓ {name}: GE-Proton set to {pinned}")
                fixed.append(f"{name} GE-Proton")
        except Exception as ex:
            prog(f"  ⚠ {name}: could not set GE-Proton: {ex}")
    return fixed


def repair_shortcuts(steam_root: str = None, on_progress=None) -> list:
    """Repair shortcuts with all launch-option writes batched per user file."""
    from wrapper import launch_option_batch
    sr = steam_root or default_steam_root()
    with launch_option_batch(sr):
        return _repair_shortcuts(sr, on_progress)


def _repair_shortcuts(steam_root: str = None, on_progress=None) -> list:
    """Re-add shortcuts for set-up games that are missing for any Steam
    user, point present ones back at DeckOps's GE-Proton, and move an old
    own BO2 SP shortcut to t6sp.exe. Returns the names that were re-added,
    remapped or moved -- a name is listed only when its writer reported it
    written (a shortcut that could not be written is left out)."""
    import config as cfg
    from detect_games import parse_library_folders, find_installed_games, find_own_installed_saved

    prog = on_progress or (lambda *a: None)

    sr = steam_root or default_steam_root()
    setup = cfg.get_setup_games()

    # key -> (kind, name). kind picks the writer below.
    expected, has_plut = expected_shortcuts(setup)

    uids = _find_all_steam_uids()
    if not uids:
        prog("⚠ No Steam user accounts found.")
        return []

    readded = []
    # Old CoD4 MP / WaW MP shortcuts go once their main tile launches MP. One
    # unreadable config.vdf must not abort the whole repair: every other step below
    # is guarded the same way.
    try:
        remove_merged_mp_shortcuts(sr, on_progress)
    except Exception as ex:
        _log.warning("merged MP shortcut cleanup failed: %s", ex)
        prog(f"  ⚠ Old MP shortcuts not cleaned up: {ex}")
    # Plutonium launch menus: current labels, plus the MP / ZM entries that
    # MW3 / BO1 / BO2 keep on their SP tile
    try:
        from plutonium import refresh_steam_menus
        refresh_steam_menus(sr, prog)
    except Exception as ex:
        _log.warning("launch menus not refreshed: %s", ex)
    # MW2 Multiplayer tile: IW4x only (the campaign's Multiplayer button starts it)
    try:
        from iw4x import refresh_steam_menu
        refresh_steam_menu(sr, prog)
    except Exception as ex:
        _log.warning("MW2 multiplayer menu not refreshed: %s", ex)
    # MW2 / MW3 SP: IW-Pad's launch option, if something else replaced it
    try:
        from sp_mod import repair_sp_launch_options
        readded += [f"{k} IW-Pad launch option" for k in repair_sp_launch_options(sr, prog)]
    except Exception as ex:
        _log.warning("SP launch options not checked: %s", ex)
    if setup.get("t6sp", {}).get("source") == "own":
        g = find_own_installed_saved().get("t6sp")
        if g and migrate_own_t6sp(g, on_progress):
            readded.append(OWN_SHORTCUTS["t6sp"]["name"])

    present = present_shortcut_names() or set()
    readded += _remap_shortcut_ge(sr, expected, present, prog)

    missing = {k: v for k, v in expected.items() if v[1] not in present}
    launcher_missing = has_plut and LAUNCHER_TITLE not in present
    total = len(expected) + (1 if has_plut else 0)

    if not missing and not launcher_missing:
        prog(f"All DeckOps shortcuts present ({total}).")
        return readded

    gyro = cfg.get_gyro_mode() or "on"
    by_kind = lambda kind: [k for k, (kd, _) in missing.items() if kd == kind]

    steam_keys = by_kind("steam")
    if steam_keys:
        steam_games = find_installed_games(parse_library_folders(sr), sr)
        found = [k for k in steam_keys if k in steam_games]
        for k in set(steam_keys) - set(found):
            prog(f"  ⚠ {missing[k][1]}: game not found in Steam, skipped")
        if found:
            done = create_shortcuts(steam_games, found, gyro, on_progress, steam_root=sr) or set()
            readded += [missing[k][1] for k in found if k in done]

    own_keys = by_kind("own")
    if own_keys:
        # Choose Folder picks included, same as the scan that set the game up
        own_games = find_own_installed_saved()
        found = [k for k in own_keys if k in own_games]
        for k in set(own_keys) - set(found):
            prog(f"  ⚠ {missing[k][1]}: game folder not found, skipped")
        if found:
            own_games = enrich_own_games(own_games, found, on_progress)
            done = write_own_shortcuts(own_games, found, gyro, on_progress) or set()
            readded += [missing[k][1] for k in found if k in done]

    heroic_keys = by_kind("heroic")
    if heroic_keys:
        from plutonium_lcd import _create_heroic_steam_shortcut
        for k in heroic_keys:
            # Returns nothing today; a False result means it was not written
            if _create_heroic_steam_shortcut(k, on_progress=on_progress, source="own") is not False:
                readded.append(missing[k][1])

    if launcher_missing:
        if create_launcher_shortcut(on_progress=on_progress):
            readded.append(LAUNCHER_TITLE)

    return readded


# ── CLI for testing ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    
    from detect_games import find_steam_root, parse_library_folders, find_installed_games
    
    print("Finding installed games...")
    steam_root = find_steam_root()
    if not steam_root:
        print("Steam not found.")
        sys.exit(1)
    
    libs = parse_library_folders(steam_root)
    installed = find_installed_games(libs)
    
    print(f"Found {len(installed)} games")
    for key in SHORTCUTS:
        if key in installed:
            print(f"  ✓ {key}: {installed[key].get('install_dir', installed[key].get('path'))}")
        else:
            print(f"  ✗ {key}: not installed")
    
    print("\nCreating shortcuts (test mode)...")
    create_shortcuts(
        installed_games=installed,
        selected_keys=list(SHORTCUTS.keys()),
        gyro_mode="on",
        on_progress=lambda msg: print(msg)
    )
