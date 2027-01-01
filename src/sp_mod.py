"""
sp_mod.py - IW-Pad for MW2/MW3 SP (controller support + aim assist)

Steam (x64): the unified iw-pad.zip binaries in the game root + a launch option.

Own (32-bit): the same IW-Pad binaries + the AlterWare SP client. 32-bit Steam
depot SP exes lack per-account CEG and silently exit on the DRM check.
AlterWare's clients host the original game code in their own process:

  MW2: iw4x-sp.exe + data/iw4sp.exe (the only iw4sp.exe build it accepts)
  MW3: iw5-mod.exe + iw5mp_server.exe + raw/scripts/sp/_cp.gsc

IW-Pad (iw-pad.exe, iw-pad.dll and iw-pad32.dll) adds controller support and aim assist.
Its launcher prefers iw4x-sp.exe / iw5-mod.exe when present and passes
-singleplayer itself, so the shortcut only swaps in iw-pad.exe.
"""

import glob
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile

from log import get_logger
from net import download, github_asset, commit_staged_files

_log = get_logger(__name__)

_CDN_BASE = "https://cdn.alterware.ovh"
_IW_PAD_REPO = "GalvarinoDev/IW-Pad"
_IW_PAD_ASSET = "iw-pad.zip"
_IW_PAD_FILES = ("iw-pad.exe", "iw-pad.dll", "iw-pad32.dll")

LAUNCH_OPTION_NOT_SET = "launch option not set — launch the game once from Steam, then run Set Up again"


def cdn_digests() -> dict:
    """{cdn_path: "sha1:<hex>"} from the CDN's files.json. Empty on failure."""
    try:
        import urllib.request
        from net import BROWSER_UA
        req = urllib.request.Request(f"{_CDN_BASE}/files.json", headers=BROWSER_UA)
        with urllib.request.urlopen(req, timeout=30) as r:
            return {f["name"]: f"sha1:{f['hash']}" for f in json.loads(r.read()) if f.get("hash")}
    except Exception as ex:
        _log.warning("AlterWare files.json lookup failed: %s", ex)
        return {}


# SHA-1 fingerprints of the AlterWare SP clients, embedded in DeckOps. The
# CDN's files.json digests are same-server assertions; downloads are checked
# against these pins, so a replaced client (or a files.json rewritten to
# match one) is refused. Refresh deliberately when upstream ships new builds.
_CDN_PINNED_SHA1 = {
    "iw4/iw4x-sp.exe": "1059505a6474144e9c3048e8c9dbc584268843d6",
    "iw4/data/iw4sp.exe": "1cf28e6ba9c8b32de8598909e7b1e1ab5dedc106",
    "iw5/iw5mp_server.exe": "79ff1f09058ea5b55bbcddcd67f31b7ab7517c6c",
    "iw5/iw5-mod.exe": "fe9329045467f3b4746690951d24a675a0714f65",
    "iw5/raw/scripts/sp/_cp.gsc": "040726e3e2f7af6567befc2aa04d9651c380cbb0",
}


def _check_cdn_pins(cdn_files, digests) -> list:
    """[(cdn_path, local_path, "sha1:<pin>")] with every CDN digest checked
    against the fingerprint embedded above. Raises on mismatch or a file
    with no pin, so nothing downloads when upstream's list has moved."""
    checked = []
    for cdn_path, local_path in cdn_files:
        pin = _CDN_PINNED_SHA1.get(cdn_path)
        got = digests.get(cdn_path)
        if pin is None or got != f"sha1:{pin}":
            raise RuntimeError(
                f"AlterWare's {os.path.basename(cdn_path)} changed since this "
                "DeckOps version was made. Nothing was changed; DeckOps needs "
                "an update before it can verify that file.")
        checked.append((cdn_path, local_path, f"sha1:{pin}"))
    return checked


_SP_MOD_CONFIG = {
    "iw4sp": {
        "cdn_files": [
            ("iw4/iw4x-sp.exe", "iw4x-sp.exe"),
            ("iw4/data/iw4sp.exe", "data/iw4sp.exe"),
        ],
        "original_exe": "iw4sp.exe",
        "appid": 10180,
    },
    "iw5sp": {
        "cdn_files": [
            ("iw5/iw5-mod.exe", "iw5-mod.exe"),
            ("iw5/iw5mp_server.exe", "iw5mp_server.exe"),
            ("iw5/raw/scripts/sp/_cp.gsc", "raw/scripts/sp/_cp.gsc"),
        ],
        "original_exe": "iw5sp.exe",
        "appid": 42680,
    },
}


def install_sp_mod(game_key: str, install_dir: str, on_progress=None,
                   source: str = "own", steam_root: str = ""):
    """Install IW-Pad into install_dir (plus AlterWare for own). Raises on failure."""
    cfg = _SP_MOD_CONFIG[game_key]
    own = source == "own"
    files = cfg["cdn_files"] if own else []

    def prog(pct, msg):
        _log.info(msg)
        if on_progress:
            on_progress(pct, msg)

    digests = cdn_digests() if files else {}
    if any(not digests.get(cdn_path) for cdn_path, _ in files):
        raise RuntimeError(
            "Could not verify the AlterWare game files (the digest list is "
            "missing or incomplete). Nothing was changed; try again when the "
            "connection is stable.")
    cdn_files = _check_cdn_pins(files, digests)
    _fetch_iw_pad(game_key, install_dir, prog, release=_resolve_iw_pad(), cdn_files=cdn_files)

    if not own:
        from wrapper import set_launch_options, clear_launch_options
        clear_launch_options(steam_root, cfg["appid"])
        # 0 accounts written: the option is what swaps in iw-pad.exe, so
        # the install has not worked
        if not set_launch_options(steam_root, cfg["appid"], build_sp_launch_option(game_key)):
            raise RuntimeError(LAUNCH_OPTION_NOT_SET)
    prog(100, "IW-Pad installed.")


def _resolve_iw_pad(timeout=30):
    """Resolve the unified GitHub asset. Never fall back to an unverified URL."""
    try:
        url, digest = github_asset(_IW_PAD_REPO, _IW_PAD_ASSET, timeout=timeout)
    except Exception as ex:
        raise RuntimeError(f"Could not look up the latest IW-Pad release ({_IW_PAD_ASSET}): {ex}") from ex
    # github_asset matches suffixes, so also check the actual download filename.
    if not isinstance(url, str) or not url.endswith(f"/{_IW_PAD_ASSET}"):
        raise RuntimeError(f"Latest IW-Pad release did not provide {_IW_PAD_ASSET}")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
        raise RuntimeError(f"Could not verify {_IW_PAD_ASSET}: GitHub did not provide a valid SHA-256 digest")
    return url, digest.lower()


def _stage_zip(archive: str, staged: str):
    """Validate the archive and stage just the three MW2/MW3 binaries."""
    from net import safe_manifest_path
    with zipfile.ZipFile(archive) as zf:
        entries = {}
        for info in zf.infolist():
            mode = stat.S_IFMT(info.external_attr >> 16)
            if mode == stat.S_IFLNK:
                raise ValueError(f"symlink in IW-Pad archive: {info.filename!r}")
            safe_manifest_path(staged, info.filename.removesuffix("/") if info.is_dir() else info.filename)
            # classic/ contains menus for CoD1, United Offensive and CoD2, not MW2/MW3.
            if info.filename not in _IW_PAD_FILES:
                continue
            if info.filename in entries or mode not in (0, stat.S_IFREG) or not info.file_size:
                raise RuntimeError(f"{_IW_PAD_ASSET} contains an invalid {info.filename} entry")
            entries[info.filename] = info
        missing = [name for name in _IW_PAD_FILES if name not in entries]
        if missing:
            raise RuntimeError(f"{_IW_PAD_ASSET} is missing required files: {', '.join(missing)}")
        for name, info in entries.items():
            with zf.open(info) as source, open(os.path.join(staged, name), "wb") as output:
                shutil.copyfileobj(source, output)


def _fetch_iw_pad(game_key, install_dir, prog, *, release, cdn_files=(), tries=3, timeout=60):
    url, digest = release
    # Stage the complete set before replacing anything. An own-copy install must
    # not replace AlterWare's binaries if the IW-Pad archive cannot be installed.
    prefixes = (".deckops_iwpad_", ".deckops_alterware_") if cdn_files else (".deckops_iwpad_",)
    for prefix in prefixes:
        for old in glob.glob(os.path.join(glob.escape(install_dir), f"{prefix}*")):
            shutil.rmtree(old, ignore_errors=True)
    steps = len(cdn_files) + 1

    def progress(i, pct, msg):
        prog(int((i + pct / 100) * 100 / steps), msg)

    with tempfile.TemporaryDirectory(prefix=".deckops_iwpad_", dir=install_dir, ignore_cleanup_errors=True) as staging:
        staged = os.path.join(staging, "files")
        os.makedirs(staged)
        for i, (cdn_path, local_path, cdn_digest) in enumerate(cdn_files):
            dst = os.path.join(staged, local_path)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            download(f"{_CDN_BASE}/{cdn_path}", dst, lambda p, m, i=i: progress(i, p, m),
                     os.path.basename(local_path), digest=cdn_digest)
        zip_dest = os.path.join(staging, _IW_PAD_ASSET)
        download(url, zip_dest, lambda p, m: progress(len(cdn_files), p, m), "IW-Pad",
                 timeout=timeout, digest=digest, tries=tries)
        _stage_zip(zip_dest, staged)
        commit_staged_files(install_dir, staged, [local for _, local, _ in cdn_files] + list(_IW_PAD_FILES))
    for _, local_path, _ in cdn_files:
        _log.info("CDN: placed %s", local_path)
    from config import set_iw_pad
    set_iw_pad(game_key, {"tag": url.split("/")[-2], "digest": digest})


def update_iw_pad(game_key: str, install_dir: str, log=_log.info):
    """Pre-launch: fetch IW-Pad only if the latest release differs from the saved one."""
    from config import get_iw_pad
    try:
        release = _resolve_iw_pad(timeout=5)
    except RuntimeError as ex:
        log(f"IW-Pad {game_key}: update skipped: {ex}")
        return
    url, digest = release
    tag = url.split("/")[-2]
    saved = get_iw_pad(game_key)
    if saved == {"tag": tag, "digest": digest}:
        log(f"IW-Pad {game_key}: {tag} is current")
        return
    log(f"IW-Pad {game_key}: {saved.get('tag', 'unknown')} -> {tag}")
    # Launch path: one short attempt, since the game start waits on this.
    _fetch_iw_pad(game_key, install_dir, lambda p, m: None, release=release, tries=1, timeout=10)


# DXVK frame limit (setting dxvk_frame_cap, on by default): MW2 (2009) and MW3 (2011)
# render through Direct3D 9, so DXVK's limiter caps them whatever the game's own
# settings do. The 64-bit SP builds have no com_maxfps (fovwatch.py never found its
# record), so there is no in-game cap to use instead.
_DXVK_CAP = 'DXVK_CONFIG="d3d9.maxFrameRate=90" '
_CAP_GAMES = ("iw4sp", "iw5sp")


def _frame_cap(game_key: str) -> str:
    if game_key not in _CAP_GAMES:
        return ""
    from config import get_dxvk_frame_cap
    return _DXVK_CAP if get_dxvk_frame_cap() else ""


def build_sp_launch_option(game_key: str) -> str:
    """Launch option (Steam app or own shortcut) that swaps the original SP exe for iw-pad.exe,
    with the DXVK frame cap in front when the setting is on."""
    exe = _SP_MOD_CONFIG[game_key]["original_exe"]
    from steam_common import prelaunch_prefix
    return (f"{_frame_cap(game_key)}{prelaunch_prefix(game_key)}"
            f"bash -c 'exec \"${{@/{exe}/iw-pad.exe}}\"' -- %command%")


def _launch_option_ok(game_key: str, value: str) -> bool:
    """True if a tile's current launch option is what DeckOps puts there: the iw-pad.exe
    swap, and the DXVK frame cap exactly when the setting asks for it."""
    if "iw-pad.exe" not in value:
        return False
    return ("d3d9.maxFrameRate" in value) == bool(_frame_cap(game_key))


def repair_sp_launch_options(steam_root: str, log=lambda m: None) -> list:
    """Steam MW2 / MW3 SP set up with IW-Pad: put IW-Pad's launch option back
    when the tile's current one doesn't run iw-pad.exe (empty, or left over
    from something else such as an old AlterWare client), or has the DXVK
    frame cap when the setting is off (or lacks it when it is on). An option
    that matches is never touched. Steam must be closed. Returns the game
    keys fixed."""
    from config import get_setup_games
    from wrapper import snapshot_launch_options, clear_launch_options, set_launch_options
    setup = get_setup_games()
    fixed = []
    for key, cfg in _SP_MOD_CONFIG.items():
        entry = setup.get(key, {})
        if entry.get("client") != "iw-pad" or entry.get("source", "steam") != "steam":
            continue
        appid = cfg["appid"]
        current = snapshot_launch_options(steam_root, [appid]).get(str(appid), {})
        if current and all(_launch_option_ok(key, v) for v in current.values()):
            continue
        log(f"  {key}: launch option is not DeckOps' IW-Pad one, setting it again")
        clear_launch_options(steam_root, appid)
        if set_launch_options(steam_root, appid, build_sp_launch_option(key)):
            fixed.append(key)
        else:
            log(f"  ⚠ {key}: {LAUNCH_OPTION_NOT_SET}")
    return fixed


if __name__ == "__main__":
    assert build_sp_launch_option("iw4sp").endswith(" iw4sp bash -c 'exec \"${@/iw4sp.exe/iw-pad.exe}\"' -- %command%")
    assert build_sp_launch_option("iw5sp").endswith(" iw5sp bash -c 'exec \"${@/iw5sp.exe/iw-pad.exe}\"' -- %command%")
    print("ok")
