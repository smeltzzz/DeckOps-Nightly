"""
t6sp_mod.py - DeckOps installer for T6SP-MOD (Call of Duty: Black Ops II Singleplayer)

Rattpak's T6SP-MOD — a dedicated singleplayer client for Black Ops II.
https://github.com/Rattpak/T6SP-Mod-Release

Downloads the mod exe and companion DLL from Rattpak's latest GitHub release
and drops them into the BO2 install directory.

The stock t6sp.exe is left untouched; T6SP-Mod.exe and t6sp-mod.dll go next to it.
Steam games get a launch option that swaps t6sp.exe for T6SP-Mod.exe (same idea
as IW3SP), so file verification and game updates can't undo the mod. Own games
get the same launch option on their t6sp.exe shortcut (shortcut.migrate_own_t6sp
moves older shortcuts that pointed at T6SP-Mod.exe).
Older installs replaced t6sp.exe and kept the original as t6sp.exe.bak; that
backup is moved back on install.

Progress is reported via a callback:
    on_progress(percent: int, status: str)
"""

import glob
import os
import shutil
import tempfile

from net import download as _download, github_asset, commit_staged_files
from steam_common import write_json

# Rattpak's releases; the pinned URLs are only used if the GitHub API lookup fails
_REPO = "Rattpak/T6SP-Mod-Release"
_PIN = "https://github.com/Rattpak/T6SP-Mod-Release/releases/download/v1.0.0-Beta/"
_PIN_EXE_DIGEST = "sha256:9224396f424e6c010f0e91f9893d453eb99c7265735fc785f9b5f166fa4394e7"
_PIN_DLL_DIGEST = "sha256:965d010e8fdfbb454fb830d4e3ee108218223cbb101585f2c8ae407e63e956b5"

MOD_EXE = "T6SP-Mod.exe"
APPID = 202970
LAUNCH_OPTS = "bash -c 'exec \"${@/t6sp.exe/T6SP-Mod.exe}\"' -- %command%"
LAUNCH_OPTION_NOT_SET = "launch option not set — launch the game once from Steam, then run Set Up again"

METADATA_FILE = "deckops_t6sp_mod.json"


# ── helpers ───────────────────────────────────────────────────────────────────

# ── public API ────────────────────────────────────────────────────────────────

def install_t6sp_mod(game: dict, steam_root: str,
                     proton_path: str, compatdata_path: str,
                     on_progress=None, source: str = "steam"):
    """
    Install T6SP-MOD for Call of Duty: Black Ops II singleplayer.

    Downloads the mod exe and DLL, backs up the original t6sp.exe,
    and drops the mod files into the game directory.

    game            — entry from detect_games
    steam_root      — path to Steam root (kept for API consistency)
    proton_path     — path to the proton executable (kept for API consistency)
    compatdata_path — path to the BO2 compatdata prefix (kept for API consistency)
    on_progress     — optional callback(percent: int, status: str)
    source          — "steam" or "own"
    """
    install_dir = game["install_dir"]

    prog = on_progress or (lambda *a: None)

    prog(2, "Installing Rattpak's T6SP-MOD (Beta)...")

    exe_url, exe_dg = github_asset(_REPO, "T6SP-Mod.exe", fallback=_PIN + "T6SP-Mod.exe")
    dll_url, dll_dg = github_asset(_REPO, "t6sp-mod.dll", fallback=_PIN + "t6sp-mod.dll")
    # Two lookups: if only one fell back (e.g. a GitHub rate limit between
    # them), the exe and dll would come from different releases. Use the
    # pinned pair for both instead. The pinned fallback has no published
    # digest, so authenticity cannot be verified if GitHub's API is down.
    if exe_url.startswith(_PIN) or dll_url.startswith(_PIN):
        # One pinned lookup means the other must use the same release pair.
        exe_url, exe_dg = _PIN + "T6SP-Mod.exe", _PIN_EXE_DIGEST
        dll_url, dll_dg = _PIN + "t6sp-mod.dll", _PIN_DLL_DIGEST
    if not exe_dg or not dll_dg:
        raise RuntimeError("Could not verify the T6SP-MOD release files (no published "
                           "digest). Nothing was changed; try again shortly.")

    # Do not replace either playable file until both downloads succeed. A
    # failed second download or commit restores the previous exe/DLL pair.
    # Left behind by an earlier run that was killed mid-download
    for old in glob.glob(os.path.join(glob.escape(install_dir), ".deckops_t6sp_*")):
        shutil.rmtree(old, ignore_errors=True)
    with tempfile.TemporaryDirectory(prefix=".deckops_t6sp_", dir=install_dir) as staged:
        prog(5, "Downloading T6SP-MOD exe...")
        _download(
            exe_url,
            os.path.join(staged, MOD_EXE),
            lambda p, m: prog(5 + int(p * 0.35), m),
            "Downloading T6SP-MOD exe...",
            digest=exe_dg,
        )

        prog(45, "Downloading T6SP-MOD DLL...")
        _download(
            dll_url,
            os.path.join(staged, "t6sp-mod.dll"),
            lambda p, m: prog(45 + int(p * 0.30), m),
            "Downloading T6SP-MOD DLL...",
            digest=dll_dg,
        )
        commit_staged_files(install_dir, staged, [MOD_EXE, "t6sp-mod.dll"])

    # Older installs replaced t6sp.exe: put the original back
    t6sp_bak = os.path.join(install_dir, "t6sp.exe.bak")
    if os.path.exists(t6sp_bak):
        prog(80, "Restoring original t6sp.exe...")
        shutil.move(t6sp_bak, os.path.join(install_dir, "t6sp.exe"))

    if source != "own":
        prog(85, "Setting launch options...")
        written = None
        try:
            from wrapper import set_launch_options
            written = set_launch_options(steam_root, APPID, LAUNCH_OPTS)
        except Exception as ex:
            prog(85, f"⚠ Could not set launch options: {ex}")
        # 0 accounts written: the option is what swaps in T6SP-Mod.exe, so
        # without it Steam runs plain t6sp.exe. Fail the game instead of
        # reporting it set up.
        if written == 0:
            raise RuntimeError(LAUNCH_OPTION_NOT_SET)

    # Write metadata
    prog(95, "Saving metadata...")
    meta_path = os.path.join(install_dir, METADATA_FILE)
    write_json(meta_path, {"client": "t6sp_mod", "source": source})

    prog(100, "T6SP-MOD (Beta) installation complete!")
