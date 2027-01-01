"""
iw4x.py - DeckOps installer for IW4x (Modern Warfare 2)

Downloads iw4x.dll, release.zip, and the IW4x launcher from GitHub.
release.zip contents are relocated to the launcher-compatible layout:
  iw4x/           → main/iw4x/x86/
  zone/patch/      → zone/iw4x/x86/patch/
  zone/zonebuilder/→ zone/iw4x/x86/zonebuilder/

The launcher (iw4x-launcher.exe) handles self-updating on each launch.
Steam games get a "Play IW4x" launch menu entry that runs the launcher.

Optionally downloads free DLC content from cdn.iw4x.io, including:
  - MW2 DLC map packs (main/iw4x/x86/*.iwd)
  - CoD4 ported maps → zone/iw4x/x86/dlc/*.ff
  - Black Ops maps   → zone/iw4x/x86/dlc/*.ff
  - MW3 maps         → zone/iw4x/x86/dlc/*.ff
  - CoD Online maps  → zone/iw4x/x86/dlc/*.ff

Progress is reported via a callback:
    on_progress(percent: int, status: str)
"""

import glob
import os
import json
import shutil
import stat
import tempfile
import urllib.parse
import zipfile
import threading

from net import (download as _download, github_asset, safe_manifest_path,
                 commit_staged_files)

from log import get_logger

_log = get_logger(__name__)


# iw4x.dll comes from the client repo, everything else from rawfiles.
# release.zip contains iw4x.exe, all iwd files, zone patches,
# and other assets. No separate downloads needed.
DLL_URL = "https://github.com/iw4x/iw4x-client/releases/latest/download/iw4x.dll"
ZIP_URL = "https://github.com/iw4x/iw4x-rawfiles/releases/latest/download/release.zip"

# CDN manifest for free DLC content (maps from CoD4, BO1, MW3, CoD Online, MW2 DLC)
# Approximate; the UI labels quote it as "~3 GB" and preflight budgets for it.
DLC_SIZE_GB      = 3
DLC_MANIFEST_URL = "https://cdn.iw4x.io/update.json"
DLC_CDN_BASE     = "https://cdn.iw4x.io/"

# BLAKE3 fingerprints of the DLC files, recorded from the CDN manifest when
# they were pinned here. The manifest's own blake3 values are same-server
# assertions; these embedded pins are what downloads are checked against, so
# a replaced file (or a manifest quietly rewritten to match one) is refused
# instead of installed. When upstream publishes different DLC, refresh this
# table deliberately -- every listed file must be present, new ones included.
_DLC_BLAKE3 = {
    "codo/zone/dlc/mp_bloc_sh.ff": "fd4a47331d5c5e1546f082eb88cde63caa38f95109dce849e5bcf3cd29bd3ef4",
    "codo/zone/dlc/mp_bloc_sh_load.ff": "7d031f312ea7e192c417224c5d38e2f84d4d8b6d5e4fc0c6917a0c1cede76c33",
    "codo/zone/dlc/mp_bog_sh.ff": "5cf1a136a32267ff313d07075dc2718317bf1535cbda88a3d17b091f8bb56607",
    "codo/zone/dlc/mp_bog_sh_load.ff": "37dd44b9c7271a7a68245e83839fbc861affc1b1bff5e0431d79544d7c4de7e8",
    "codo/zone/dlc/mp_cargoship_sh.ff": "703570a26d9678f2a2fe0b2ae8f1b00b5eb87aee52c1a5633a4d1ab80f4f9901",
    "codo/zone/dlc/mp_cargoship_sh_load.ff": "a277f072840a8e911788ee759a980e3d018f233a0ff21780ba4011f728a6082b",
    "codo/zone/dlc/mp_crash_tropical.ff": "7a9d7ec5989a284866781a684f96ae32a1568bcdacedf50ed626228a86a4444d",
    "codo/zone/dlc/mp_crash_tropical_load.ff": "f15c856860e3be40aa3592278c3bf443e651614f0f6c25b8a54b6cd837bb3f05",
    "codo/zone/dlc/mp_estate_tropical.ff": "e67328fd4947ef49fd23b118cee350152ff67a84a59876f9784063b6157cb08e",
    "codo/zone/dlc/mp_estate_tropical_load.ff": "0ec77b7a127334b389b1f66f94657cb47b85f2351e3a7565d40689cd668ecc8d",
    "codo/zone/dlc/mp_fav_tropical.ff": "a9ea511e33cbdeaba25f8cffb73f74b923057a462b20d4d29a5720ed0442b76a",
    "codo/zone/dlc/mp_fav_tropical_load.ff": "2750b569e90be4205c21e83661219d0c842c2e22d906527e994565a16d2c8d35",
    "codo/zone/dlc/mp_nuked_shaders.ff": "1571174b961413a544f2ef259fa3bed51d95b56074370fa898b2ffa8daac25e6",
    "codo/zone/dlc/mp_rust_long.ff": "8ce4d255966a1a051f1d0e788bca2f6130ab94360938baa38f569b0f472dc00f",
    "codo/zone/dlc/mp_rust_long_load.ff": "bdb192682787754fd1aa1b57c86d2960afcc9540ad53b358fe820c2a63d43476",
    "codo/zone/dlc/mp_shipment.ff": "3c8561cefef0351f6675e84b1df96b66d24b09065634b699f50441fd8a232c69",
    "codo/zone/dlc/mp_shipment_load.ff": "e64de39ebde85f4e18feadf3a1c5263d23da78cbabed32327896d6a0ed297e9e",
    "codo/zone/dlc/mp_shipment_long.ff": "ec307401acbe3c4fffad5260610320230b6481c53de6a383fa33ced455acb9b4",
    "codo/zone/dlc/mp_shipment_long_load.ff": "c8a388ed4329128c8e7f10c713fc6f8dc2a2faf5b1058f38757be1dbe8092a9f",
    "codo/zone/dlc/mp_storm_spring.ff": "6d30943a3abdec4d78503e708dd06a76ff7cafff0197d90dbe51d76d231860f9",
    "codo/zone/dlc/mp_storm_spring_load.ff": "1dfc3761a35dd97b8a4c210f6555ec7ac14e06c2adf21487d55a23e9f0fd8566",
    "iw3/zone/dlc/mp_backlot.ff": "982b823e6d469622b53c126c6f1a8ff725b2cbd4d60808eb0a5728b663bca166",
    "iw3/zone/dlc/mp_backlot_load.ff": "c4b0a368f13d59d979c1e67b3b30c9394c7f6933c41873a9cb88a5ed3ad888dc",
    "iw3/zone/dlc/mp_bloc.ff": "cc4f6cf9fcb5cf6a7bf9d654faf9e4ba0b10f09a1230ca57a2120382ec2b634f",
    "iw3/zone/dlc/mp_bloc_load.ff": "fe470f071a73671fefafc4214183f5669831b5bbe330e3f6df622ddf064b70ec",
    "iw3/zone/dlc/mp_broadcast.ff": "5a8b903fa0ea43525f36c2f1ad899c11bd6fbf00672890d5e9997446bbeb7f24",
    "iw3/zone/dlc/mp_broadcast_load.ff": "1645eec18d09c1838c2eb600ca025c177012148553fcdca7a911b6bd74ab37d4",
    "iw3/zone/dlc/mp_carentan.ff": "bb6509901ef28dbb72ef1bf211b8f00f54b6ec66996d09c927b130c2e0d987fe",
    "iw3/zone/dlc/mp_carentan_load.ff": "207cd0eff467943338634124427b76320fb9c713874284e7e0dba4c682be9911",
    "iw3/zone/dlc/mp_cargoship_load.ff": "6c2681814e24abb2c28e0f367d14dc28035e820b170ff11cebc8b555a7e5ac31",
    "iw3/zone/dlc/mp_citystreets.ff": "eede64bfbc5e5aa7e0fa470b5e79dc4faa77f1608fde2c6314433bc8d8558b49",
    "iw3/zone/dlc/mp_citystreets_load.ff": "96f9357b76efe2f3a160c35272ee77e9fc84d3674fbae121e36246ed671cf57c",
    "iw3/zone/dlc/mp_convoy.ff": "3dac45eb29b362987a130dbc2516d98ac3d8c97b102082ee86fa4dae8ac5bfe9",
    "iw3/zone/dlc/mp_convoy_load.ff": "4d0061477a89b7bd3dba387ac4651f965870475a4327a25bbd7b21be61c81845",
    "iw3/zone/dlc/mp_countdown.ff": "4d9d489f226c1b3e4b37103f80a10d5849fc13b800e7dd62a6c80e7a38302e3e",
    "iw3/zone/dlc/mp_countdown_load.ff": "b1bbfe8ca96e0b6b51309784a04eb6c7720ab06d913140621fe50f886825936d",
    "iw3/zone/dlc/mp_crash_snow.ff": "172bade3d8f84f71f6de735ea59a6b5732b9575af54b89ad9236dc0d40e8548a",
    "iw3/zone/dlc/mp_crash_snow_load.ff": "0fe02d4e88cfac5ff2bd419447c02e672b29ed2eb0980aae9dd1fcb7cfb4343a",
    "iw3/zone/dlc/mp_cross_fire.ff": "8033ddc9644240b90c69ba6c23b3342686e3b0bc38093fa679adf04bf961600e",
    "iw3/zone/dlc/mp_cross_fire_load.ff": "65fff8bcdfa067b6840585789eff966022e77c4972845cf051f9b9439ddb4fa1",
    "iw3/zone/dlc/mp_farm.ff": "248af30c9b8b3fd44e1acaab17431e46eb721ae54b0b951df4fd59375114b42c",
    "iw3/zone/dlc/mp_farm_load.ff": "074a6b5fcf5e38fa20e2beb1880c76e61754aa75c832366bdc0c19575c7cb146",
    "iw3/zone/dlc/mp_killhouse.ff": "e03c55b7bf78286af59801a4cd9130f778101ad849a5103ef66ad259518917bb",
    "iw3/zone/dlc/mp_killhouse_load.ff": "6cf104c0e6c9cf0764d1d5a94029321724a329b6f75efe0783b963d6cfc79889",
    "iw3/zone/dlc/mp_pipeline.ff": "48fb443aa70879b9974cabfe421207c19b7ca4ffb255178ba677d12b73862f3b",
    "iw3/zone/dlc/mp_pipeline_load.ff": "ecd9a5ce9faee504df5991793e7d7c6cf00f4ed52a1a33e3590914ec2e2a9708",
    "iw3/zone/dlc/mp_showdown.ff": "638ee6b0ca16fa47a9ca1d6d4560f2954f420db124a64e7da9797d724ee001a5",
    "iw3/zone/dlc/mp_showdown_load.ff": "7dde786f6235c83da48fc4097b9cac3f57e7f957e7309cdfb028077bc0b30f73",
    "iw4x/iw_dlc10_00.iwd": "c6b5937edaa0f15b340c9e72cef424599f0b7207640cd82fb662ae6d489d8800",
    "iw4x/iw_dlc3_00.iwd": "171cf86ee497bdfb44e3cda1446b6ec546b5b623ba9e01504b39e7acca610a18",
    "iw4x/iw_dlc4_00.iwd": "0b3c58f5f407fd004aebefeef8cb8334ae11db1aed4c54b75470cfe409091312",
    "iw4x/iw_dlc4_01.iwd": "ec3e6c3249702740362899445f6d6669374dbdaba43b0b8ccd8fd969001fbb9c",
    "iw4x/iw_dlc5_00.iwd": "c201bec2d13fa20d886d62d881a504dab3af424a24e3b116f641b90fe792d0dc",
    "iw4x/iw_dlc5_01.iwd": "d3b9a336581a2c2c5d4fd859c4017bd2f3ed3d49ea95b5f849a3aac4edf08408",
    "iw4x/iw_dlc6_00.iwd": "7b6f2a917c162af294a630094ff3201ee10f0679834d0d3083655768922d624e",
    "iw4x/iw_dlc7_00.iwd": "32803e1ba4d07f1e3a92f9c6bdeeab00aba1e9f979314f1a7e1c2aa6c9121607",
    "iw4x/iw_dlc8_00.iwd": "d41170865bed93a5516c30dbf3f64db3f42235490097d27b666fb8b0bac2236f",
    "iw4x/iw_dlc9_00.iwd": "df4ad85ac9f70b15c010a1da0710f676c8086d365311e505eeb41cb886eae596",
    "iw5/zone/dlc/mp_alpha.ff": "91b211c8dab17f042a2a473b450337774917024c5dc16c9f504de52a12703af8",
    "iw5/zone/dlc/mp_alpha_load.ff": "0bcb0bfd8adc3a73c01d0562d673625f19210b38286ef933e81d2614d3501305",
    "iw5/zone/dlc/mp_bravo.ff": "d52224ed8398688006d92f90a695c500ddcddc68e51130295b765b0b7a826f87",
    "iw5/zone/dlc/mp_bravo_load.ff": "68f540d3fafd8402dd51c13b577c90acf74b00c105506e3ec40a07f0d2df3e2b",
    "iw5/zone/dlc/mp_dome.ff": "63981e349cb50d3ad4a4c75be26c4e2be4be02c6d136ac4cf88a9f35b0d269be",
    "iw5/zone/dlc/mp_dome_load.ff": "29dbdc97aa2d34f433232f7dc988aa8594ffd527915afd80e1293c4105420c45",
    "iw5/zone/dlc/mp_hardhat.ff": "811ffc71231586c819c4e6936084e59af5a6109fed0c097a084fc9f862029c2a",
    "iw5/zone/dlc/mp_hardhat_load.ff": "341cf042e25d0bf8e55acc96ae027e79454fceeae981ab94a49ba4c2058ff1e5",
    "iw5/zone/dlc/mp_paris.ff": "04fb5455f6ca42d87a7877a73260250885d9d42bb7ca8b2ac3417f732083f662",
    "iw5/zone/dlc/mp_paris_load.ff": "c00793b1dd130e54a484b760d25cc6832224109abbfa7de4971d0b7c1ddbb5e2",
    "iw5/zone/dlc/mp_plaza2.ff": "d493a75889f44a4a1c0e58dbca54d15bf16053ebab40cf2edb2bd22797be87d5",
    "iw5/zone/dlc/mp_plaza2_load.ff": "1231b2995d718f768a1a56bd7883c9b4e1e91d955bfe6aa54d2f330f562eba0a",
    "iw5/zone/dlc/mp_seatown.ff": "98f5b648921c64e6920b9fb05eb7bf3a5c0d23623042d459a4c15bd79cc34bde",
    "iw5/zone/dlc/mp_seatown_load.ff": "62ce6d3dabc068d85658f5f31b0285c19f1e2a2b60be0c01ebc4272a36b1733a",
    "iw5/zone/dlc/mp_underground.ff": "bed8444b6236f921b10e32e9ce46ec437161cf3593a91f3d58aaa492b56bdc1a",
    "iw5/zone/dlc/mp_underground_load.ff": "9f2a749f9e74eaa9039d7b18b95b54788aa96d4d8ee150fa120501056fce9db8",
    "iw5/zone/dlc/mp_village.ff": "7ebbb3599178482a8073c269edf5780c1cae1f6ddce06bc9c7d97fb14d9021b3",
    "iw5/zone/dlc/mp_village_load.ff": "ce9adcd9ed077b70ef484908a412ffe2a969219cdc71b098bdadc5cf6a34c8cb",
    "t5/zone/dlc/mp_firingrange.ff": "9dbd8b880dd305a29ace5c68087bb403732085f2fee15600492acf8a2e12a24f",
    "t5/zone/dlc/mp_firingrange_load.ff": "67ca7e6267bd9254c11d70196473ad232baeb26457bc0a988c3d544921eb07f1",
    "t5/zone/dlc/mp_nuked.ff": "9c2477bb56cbde417db80fb609aa15efca1bb1e0a268d6f7f92902021cbc7344",
    "t5/zone/dlc/mp_nuked_load.ff": "cfea83b2d0b8887d2c31cde1aa96dea3c8568c441bd053f0b5f4b81aa29f65ff",
}

MW2_MP_APPID = "10190"

# Manifest path prefixes that contain .ff files, all remapped to zone/iw4x/x86/dlc/.
_FF_PREFIXES = (
    "iw3/zone/dlc/",
    "t5/zone/dlc/",
    "iw5/zone/dlc/",
    "codo/zone/dlc/",
)


# ── helpers ───────────────────────────────────────────────────────────────────

# _download imported from net.py; call sites pass timeout=120 for large files.


def _blake3_available() -> bool:
    try:
        import blake3  # noqa: F401
    except ImportError:
        return False
    return True


def _file_blake3(path: str) -> str:
    import blake3
    h = blake3.blake3()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _dlc_pins(manifest_files) -> dict:
    """{path: blake3 pin} for a CDN manifest. Raises when the manifest lists
    a file with no embedded fingerprint, or one whose published hash no
    longer matches the fingerprint recorded in _DLC_BLAKE3."""
    pins = {}
    for entry in manifest_files:
        path = entry["path"]
        pin = _DLC_BLAKE3.get(path)
        if pin is None or (entry.get("blake3") or "").lower() != pin:
            raise RuntimeError(
                f"The IW4x DLC list changed ({os.path.basename(path)} is new or "
                "different). Nothing was downloaded; DeckOps needs an update "
                "before it can verify these files.")
        pins[path] = pin
    return pins


def _remap_dlc_path(manifest_path: str, install_dir: str) -> str:
    """
    Remap a CDN manifest path to the correct local destination.

    .ff files from any game-prefixed subdirectory (iw3/, t5/, iw5/, codo/)
    are all placed into zone/iw4x/x86/dlc/ to match the correct IW4x layout.
    .iwd files under iw4x/ go to main/iw4x/x86/ (launcher layout).
    """
    safe_manifest_path(install_dir, manifest_path)
    for prefix in _FF_PREFIXES:
        if manifest_path.startswith(prefix):
            filename = manifest_path[len(prefix):]
            return safe_manifest_path(install_dir, "zone/iw4x/x86/dlc/" + filename)
    # iw4x/*.iwd → main/iw4x/x86/ to match launcher layout
    if manifest_path.startswith("iw4x/"):
        return safe_manifest_path(install_dir, "main/iw4x/x86/" + manifest_path[5:])
    return safe_manifest_path(install_dir, manifest_path)


_DLC_FF_FILENAMES = {
    # CoD4 (iw3)
    "mp_convoy_load.ff", "mp_backlot_load.ff", "mp_broadcast_load.ff",
    "mp_pipeline_load.ff", "mp_killhouse.ff", "mp_broadcast.ff",
    "mp_countdown.ff", "mp_showdown_load.ff", "mp_carentan.ff",
    "mp_citystreets_load.ff", "mp_convoy.ff", "mp_farm_load.ff",
    "mp_cargoship_load.ff", "mp_cargoship.ff", "mp_backlot.ff",
    "mp_carentan_load.ff", "mp_crash_snow.ff", "mp_cross_fire_load.ff",
    "mp_countdown_load.ff", "mp_bloc.ff", "mp_killhouse_load.ff",
    "mp_farm.ff", "mp_citystreets.ff", "mp_bloc_load.ff",
    "mp_cross_fire.ff", "mp_showdown.ff", "mp_crash_snow_load.ff",
    "mp_pipeline.ff",
    # Black Ops (t5)
    "mp_firingrange.ff", "mp_nuked_load.ff", "mp_firingrange_load.ff",
    "mp_nuked.ff",
    # MW3 (iw5)
    "mp_village.ff", "mp_bravo.ff", "mp_paris.ff", "mp_underground_load.ff",
    "mp_hardhat_load.ff", "mp_underground.ff", "mp_plaza2_load.ff",
    "mp_bravo_load.ff", "mp_paris_load.ff", "mp_hardhat.ff",
    "mp_plaza2.ff", "mp_seatown.ff", "mp_alpha_load.ff", "mp_dome.ff",
    "mp_dome_load.ff", "mp_seatown_load.ff", "mp_village_load.ff",
    "mp_alpha.ff",
    # CoD Online (codo)
    "mp_storm_spring_load.ff", "mp_fav_tropical.ff", "mp_estate_tropical.ff",
    "mp_fav_tropical_load.ff", "mp_cargoship_sh_load.ff", "mp_bloc_sh_load.ff",
    "mp_crash_tropical_load.ff", "mp_crash_tropical.ff", "mp_cargoship_sh.ff",
    "mp_estate_tropical_load.ff", "mp_shipment_load.ff", "mp_rust_long_load.ff",
    "mp_shipment_long_load.ff", "mp_rust_long.ff", "mp_storm_spring.ff",
    "mp_shipment.ff", "mp_shipment_long.ff", "mp_bog_sh_load.ff",
    "mp_bog_sh.ff", "mp_nuked_shaders.ff", "mp_bloc_sh.ff",
}


def _remove_dlc_ff(install_dir: str):
    """Remove DLC .ff files from zone/iw4x/x86/dlc/ (and legacy zone/dlc/)."""
    for dlc_dir in (
        os.path.join(install_dir, "zone", "iw4x", "x86", "dlc"),
        os.path.join(install_dir, "zone", "dlc"),
    ):
        if not os.path.isdir(dlc_dir):
            continue
        for fname in _DLC_FF_FILENAMES:
            p = os.path.join(dlc_dir, fname)
            if os.path.exists(p):
                os.remove(p)
        # Clean up empty parent directories
        d = dlc_dir
        while d != install_dir and os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
            d = os.path.dirname(d)


def is_iw4x_dlc_installed(install_dir: str) -> bool:
    """Returns True if DLC content appears to be present."""
    markers = [
        os.path.join(install_dir, "main", "iw4x", "x86", "iw_dlc3_00.iwd"),       # MW2 DLC iwd
        os.path.join(install_dir, "zone", "iw4x", "x86", "dlc", "mp_backlot.ff"),  # CoD4 ff
        os.path.join(install_dir, "zone", "iw4x", "x86", "dlc", "mp_nuked.ff"),    # BO1 ff
    ]
    if all(os.path.exists(m) for m in markers):
        return True
    # Check legacy paths for installs that haven't been migrated yet
    legacy = [
        os.path.join(install_dir, "iw4x", "iw_dlc3_00.iwd"),
        os.path.join(install_dir, "zone", "dlc", "mp_backlot.ff"),
        os.path.join(install_dir, "zone", "dlc", "mp_nuked.ff"),
    ]
    return all(os.path.exists(m) for m in legacy)


# ── DLC migration ────────────────────────────────────────────────────────────

def _migrate_dlc_ff(install_dir: str):
    """Move .ff files from legacy zone/dlc/ to zone/iw4x/x86/dlc/."""
    old_dir = os.path.join(install_dir, "zone", "dlc")
    if not os.path.isdir(old_dir):
        return
    new_dir = os.path.join(install_dir, "zone", "iw4x", "x86", "dlc")
    moved = 0
    for fname in _DLC_FF_FILENAMES:
        old = os.path.join(old_dir, fname)
        if os.path.isfile(old):
            os.makedirs(new_dir, exist_ok=True)
            shutil.move(old, os.path.join(new_dir, fname))
            moved += 1
    if moved:
        _log.info("Migrated %d DLC .ff files from zone/dlc/ to zone/iw4x/x86/dlc/", moved)
    # Clean up empty legacy directory
    d = old_dir
    while d != install_dir and os.path.isdir(d) and not os.listdir(d):
        os.rmdir(d)
        d = os.path.dirname(d)


def _migrate_old_layout(install_dir: str):
    """Migrate from old DeckOps layout to launcher-compatible layout."""
    # Restore iw4mp.exe from backup if the old exe-swap is present
    iw4mp_bak = os.path.join(install_dir, "iw4mp.exe.bak")
    if os.path.exists(iw4mp_bak):
        iw4mp = os.path.join(install_dir, "iw4mp.exe")
        os.replace(iw4mp_bak, iw4mp)  # atomic: no gap with no iw4mp.exe
        _log.info("Restored iw4mp.exe from backup")

    _moves = [
        ("iw4x", os.path.join("main", "iw4x", "x86")),
        (os.path.join("zone", "patch"), os.path.join("zone", "iw4x", "x86", "patch")),
        (os.path.join("zone", "zonebuilder"), os.path.join("zone", "iw4x", "x86", "zonebuilder")),
    ]
    for old_rel, new_rel in _moves:
        old_abs = os.path.join(install_dir, old_rel)
        new_abs = os.path.join(install_dir, new_rel)
        if not os.path.isdir(old_abs):
            continue
        os.makedirs(os.path.dirname(new_abs), exist_ok=True)
        if os.path.isdir(new_abs):
            for item in os.listdir(old_abs):
                target = os.path.join(new_abs, item)
                # A freshly installed client takes precedence over legacy
                # files; keep any conflicting old file rather than replacing it.
                if not os.path.exists(target):
                    shutil.move(os.path.join(old_abs, item), target)
            if not os.listdir(old_abs):
                os.rmdir(old_abs)
        else:
            shutil.move(old_abs, new_abs)
        _log.info("Migrated %s → %s", old_rel, new_rel)


def _relocate_extracted(install_dir: str):
    """Move release.zip dirs from flat layout to launcher-compatible layout."""
    _moves = [
        ("iw4x", os.path.join("main", "iw4x", "x86")),
        (os.path.join("zone", "patch"), os.path.join("zone", "iw4x", "x86", "patch")),
        (os.path.join("zone", "zonebuilder"), os.path.join("zone", "iw4x", "x86", "zonebuilder")),
    ]
    for old_rel, new_rel in _moves:
        old_abs = os.path.join(install_dir, old_rel)
        new_abs = os.path.join(install_dir, new_rel)
        if not os.path.isdir(old_abs):
            continue
        os.makedirs(os.path.dirname(new_abs), exist_ok=True)
        if os.path.isdir(new_abs):
            for item in os.listdir(old_abs):
                src = os.path.join(old_abs, item)
                dst = os.path.join(new_abs, item)
                if os.path.exists(dst):
                    if os.path.isdir(dst):
                        shutil.rmtree(dst)
                    else:
                        os.remove(dst)
                shutil.move(src, dst)
            shutil.rmtree(old_abs)
        else:
            shutil.move(old_abs, new_abs)


def _stage_archive(archive: str, staged_files: str, relocate: bool = False):
    """Extract regular archive files to staging, validating names before writing."""
    with zipfile.ZipFile(archive) as zf:
        entries = []
        for info in zf.infolist():
            name = info.filename.rstrip("/") if info.is_dir() else info.filename
            safe_manifest_path(staged_files, name)
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise ValueError(f"symlink in IW4x archive: {info.filename!r}")
            if not info.is_dir():
                rel = name
                if relocate:
                    for old, new in (("iw4x/", "main/iw4x/x86/"),
                                     ("zone/patch/", "zone/iw4x/x86/patch/"),
                                     ("zone/zonebuilder/", "zone/iw4x/x86/zonebuilder/")):
                        if name.startswith(old):
                            rel = new + name[len(old):]
                            break
                safe_manifest_path(staged_files, rel)
                entries.append((info, rel))
        for info, rel in entries:
            dest = safe_manifest_path(staged_files, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with zf.open(info) as source, open(dest, "wb") as output:
                shutil.copyfileobj(source, output)


def _old_client_files(install_dir: str, remove_dlc: bool):
    """Files the former installer removed under main/iw4x/x86."""
    root = safe_manifest_path(install_dir, "main/iw4x/x86")
    if not os.path.isdir(root):
        return []
    old = []
    for directory, dirs, files in os.walk(root):
        for name in dirs + files:
            path = os.path.join(directory, name)
            if os.path.islink(path):
                raise ValueError(f"symlink in existing IW4x files: {path}")
        for name in files:
            path = os.path.join(directory, name)
            if remove_dlc or directory != root or not name.endswith(".iwd"):
                old.append(os.path.relpath(path, install_dir).replace(os.sep, "/"))
    return old


# Steam copy launch menu entry. Launcher ships x86 and x64 (mm) clients
# since v1.1.8-b.20; without --arch it may show a terminal picker nobody
# can answer in Game Mode.
IW4X_MENU = [
    {"executable": "iw4x-launcher.exe", "arguments": "--arch x86", "description": "Play IW4x"},
]

# The stock MW2 MP entry is hidden from the picker (flagged macOS-only, nothing is
# deleted): the campaign's Multiplayer button starts this tile, and with only the
# IW4x entry left it goes straight into IW4x.
IW4X_STOCK_ENTRY = {"executable": "iw4mp.exe", "hide": True}


def refresh_steam_menu(steam_root: str, log=lambda m: None) -> bool:
    """Put the IW4x launch menu on the Steam MW2 MP tile (10190) and hide the stock
    entry, for a copy set up earlier with the old menu. Only when iw4x-launcher.exe
    is in the game folder. Steam must be closed. Returns True if the menu was applied."""
    import config as cfg
    entry = cfg.get_setup_games().get("iw4mp", {})
    if entry.get("client") != "iw4x" or entry.get("source", "steam") != "steam":
        return False
    from detect_games import parse_library_folders, find_installed_games
    game = find_installed_games(parse_library_folders(steam_root), steam_root).get("iw4mp") or {}
    install_dir = game.get("install_dir", "")
    if not install_dir or not os.path.isfile(os.path.join(install_dir, "iw4x-launcher.exe")):
        return False
    from steam_appinfo import add_launch_entries
    ok = add_launch_entries(steam_root, int(MW2_MP_APPID), IW4X_MENU + [IW4X_STOCK_ENTRY])
    log("  ✓ MW2 Multiplayer: IW4x only" if ok else
        "  ⚠ MW2 Multiplayer menu not applied yet, will retry next time Steam is closed")
    return ok


# ── DLC install ──────────────────────────────────────────────────────────────

def _sweep_staging(install_dir: str):
    """Staging folders (.deckops_iw4x_*, manifest ones included) that a run killed
    mid-download left in the game folder: they hold release.zip, the dll and the
    extracted tree, hundreds of MB on a small SD card, and nothing else ever removes
    them. The other clients sweep theirs the same way."""
    for old in glob.glob(os.path.join(glob.escape(install_dir), ".deckops_iw4x_*")):
        shutil.rmtree(old, ignore_errors=True)


def install_iw4x_dlc(install_dir: str, on_progress=None):
    """
    Download and install free DLC content from cdn.iw4x.io.

    Fetches the manifest (update.json), then downloads every file listed
    in it to the correct relative path under install_dir. All .ff files
    are remapped into zone/iw4x/x86/dlc/ regardless of their manifest prefix.
    Files are downloaded with up to 4 concurrent workers.

    on_progress — optional callback(percent: int, status: str)
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    prog = on_progress or (lambda *a: None)
    _sweep_staging(install_dir)

    # ── Fetch manifest ────────────────────────────────────────────────────
    prog(0, "Fetching DLC manifest...")
    # Fetch into a temporary folder: a failed or unsafe manifest must not
    # overwrite an existing update.json in the player's game directory.
    with tempfile.TemporaryDirectory(prefix=".deckops_iw4x_manifest_", dir=install_dir) as temp:
        manifest_path = os.path.join(temp, "update.json")
        _download(DLC_MANIFEST_URL, manifest_path, None, "DLC manifest", timeout=120)
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)

    files = manifest.get("files", [])
    # Reject the entire manifest before legacy migrations or directory writes.
    dirs_needed = {os.path.dirname(_remap_dlc_path(entry["path"], install_dir))
                   for entry in files}
    _migrate_dlc_ff(install_dir)
    _migrate_old_layout(install_dir)
    if not files:
        prog(100, "No DLC files found in manifest.")
        return

    # Refuse before any directory is created or file downloaded when the
    # manifest no longer matches the fingerprints embedded in DeckOps.
    pins = _dlc_pins(files)
    have_blake3 = _blake3_available()
    if not have_blake3:
        _log.warning("blake3 package missing; DLC files will be checked by size only")

    # ── Create destination directories ────────────────────────────────────
    prog(2, "Creating DLC directories...")
    for d in dirs_needed:
        os.makedirs(d, exist_ok=True)

    # ── Download all files concurrently ───────────────────────────────────
    total_files = len(files)
    dl_done     = [0]
    dl_errors   = []
    dl_lock     = threading.Lock()

    def _dl_one(entry):
        rel_path = entry["path"]
        dest     = _remap_dlc_path(rel_path, install_dir)
        name     = entry.get("asset_name", os.path.basename(rel_path))
        url      = DLC_CDN_BASE + urllib.parse.quote(rel_path, safe="/")

        # Embedded fingerprints (see _DLC_BLAKE3) are the check; the size
        # comparison stays as a fallback for installs whose blake3 package
        # is missing (older venvs that predate requirements-blake3.txt).
        expected_size = entry.get("size", 0)
        if os.path.exists(dest):
            try:
                if have_blake3 and _file_blake3(dest) == pins[rel_path]:
                    with dl_lock:
                        dl_done[0] += 1
                        prog(2 + int(dl_done[0] / total_files * 96),
                             f"Skipped {name} (already exists)")
                    return
                if not have_blake3 and expected_size \
                        and os.path.getsize(dest) == expected_size:
                    with dl_lock:
                        dl_done[0] += 1
                        prog(2 + int(dl_done[0] / total_files * 96),
                             f"Skipped {name} (already exists)")
                    return
            except OSError:
                _log.debug("existing DLC check failed", exc_info=True)

        _download(url, dest, None, name, timeout=120,
                  digest=f"blake3:{pins[rel_path]}" if have_blake3 else None)
        if expected_size:
            try:
                actual_size = os.path.getsize(dest)
            except OSError as ex:
                raise IOError(f"Downloaded DLC file is missing: {name}") from ex
            if actual_size != expected_size:
                try:
                    os.remove(dest)
                except OSError:
                    pass
                raise IOError(
                    f"Downloaded DLC file has the wrong size: {name} "
                    f"({actual_size} instead of {expected_size} bytes)")
        with dl_lock:
            dl_done[0] += 1
            prog(2 + int(dl_done[0] / total_files * 96),
                 f"Downloaded {name} ({dl_done[0]}/{total_files})")

    prog(3, f"Downloading {total_files} DLC files (~3 GB)...")

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(_dl_one, entry): entry for entry in files}
        for fut in as_completed(futs):
            try:
                fut.result()
            except Exception as e:
                name = futs[fut].get("asset_name", "unknown")
                dl_errors.append(f"{name}: {e}")

    if dl_errors:
        raise RuntimeError("DLC download failed:\n" + "\n".join(dl_errors))

    prog(100, "DLC installation complete!")


# ── public API ────────────────────────────────────────────────────────────────

def install_iw4x(game: dict, steam_root: str,
                 proton_path: str, compatdata_path: str,
                 on_progress=None, source: str = "steam",
                 install_dlc: bool = False,
                 remove_dlc: bool = False):
    """
    Install or reinstall IW4x for Modern Warfare 2.

    Downloads iw4x.dll, release.zip, and the IW4x launcher concurrently.
    release.zip contents are relocated to the launcher-compatible layout.
    For Steam games, adds a "Play IW4x" launch menu entry (iw4x-launcher.exe --arch x86).
    """
    install_dir = game["install_dir"]

    from concurrent.futures import ThreadPoolExecutor, as_completed

    base_end = 50 if install_dlc else 100

    def prog(pct, msg):
        if on_progress:
            scaled = int(pct / 100 * base_end)
            on_progress(scaled, msg)

    # Order matters: resolve and download everything (into a staging folder)
    # and check it BEFORE touching the existing install. The old client files
    # used to be deleted first, so a GitHub rate limit (60 requests/hour
    # unauthenticated), an outage or a failed download left MW2 with IW4x
    # half removed.

    # ── Resolve URLs + sha256 digests ────────────────────────────────────
    # The launcher zip name is versioned, so its lookup has no fallback URL.
    # The launcher updates itself on every launch, so an existing one is kept
    # when the lookup fails; only a first install needs it.
    prog(2, "Checking latest launcher version...")
    _sweep_staging(install_dir)
    existing_launcher = os.path.isfile(os.path.join(install_dir, "iw4x-launcher.exe"))
    try:
        launcher_url, launcher_dg = github_asset("iw4x/launcher", "x86_64-windows.zip")
    except Exception as ex:
        if not existing_launcher:
            raise RuntimeError(f"Could not look up the IW4x launcher download: {ex}") from ex
        _log.warning("IW4x launcher lookup failed, keeping the installed launcher: %s", ex)
        prog(3, "Launcher lookup failed -- keeping the installed launcher (it self-updates)")
        launcher_url = launcher_dg = None
    dll_url, dll_dg = github_asset("iw4x/iw4x-client", "iw4x.dll", fallback=DLL_URL)
    zip_url, zip_dg = github_asset("iw4x/iw4x-rawfiles", "release.zip", fallback=ZIP_URL)
    for label, digest in (("IW4x client", dll_dg), ("IW4x files", zip_dg),
                          ("IW4x launcher", launcher_dg if launcher_url else "not needed")):
        if digest is None:
            raise RuntimeError(
                f"Could not verify {label} (GitHub published no digest). "
                "Nothing was changed; try again shortly.")

    with tempfile.TemporaryDirectory(prefix=".deckops_iw4x_", dir=install_dir) as staging:
        # ── Download iw4x.dll, release.zip, and launcher concurrently ────
        prog(5, "Downloading iw4x files...")

        staged_dll = os.path.join(staging, "iw4x.dll")
        staged_zip = os.path.join(staging, "release.zip")
        launcher_zip = os.path.join(staging, "launcher.zip")
        dl_tasks = [
            (dll_url, staged_dll, "iw4x.dll", dll_dg),
            (zip_url, staged_zip, "release.zip", zip_dg),
        ]
        if launcher_url:
            dl_tasks.append((launcher_url, launcher_zip, "iw4x-launcher", launcher_dg))
        dl_errors = []
        dl_done   = [0]
        dl_lock   = threading.Lock()

        def _dl(url, dest, label, digest):
            _download(url, dest, None, f"Downloading {label}...", timeout=120, digest=digest)
            with dl_lock:
                dl_done[0] += 1
                prog(5 + int(dl_done[0] / len(dl_tasks) * 40), f"Downloaded {label}")

        with ThreadPoolExecutor(max_workers=3) as ex:
            futs = {ex.submit(_dl, *t): t[2] for t in dl_tasks}
            for fut in as_completed(futs):
                try:
                    fut.result()
                except Exception as e:
                    dl_errors.append(f"{futs[fut]}: {e}")

        if dl_errors:
            raise RuntimeError("Download failed (existing IW4x left untouched):\n"
                               + "\n".join(dl_errors))

        # Corrupt archives are caught here too, while nothing is changed yet
        for z in [staged_zip] + ([launcher_zip] if launcher_url else []):
            try:
                with zipfile.ZipFile(z) as zf:
                    bad = zf.testzip()
            except zipfile.BadZipFile as e:
                raise RuntimeError(f"{os.path.basename(z)} is not a valid zip "
                                   f"(existing IW4x left untouched): {e}") from e
            if bad:
                raise RuntimeError(f"{os.path.basename(z)} is corrupt at {bad} "
                                   f"(existing IW4x left untouched)")

        # Extract to a separate tree. No playable file is touched until all
        # archives have passed validation and extraction.
        staged_files = os.path.join(staging, "files")
        os.makedirs(staged_files)
        prog(50, "Extracting release.zip...")
        _stage_archive(staged_zip, staged_files, relocate=True)
        shutil.copy2(staged_dll, os.path.join(staged_files, "iw4x.dll"))
        if launcher_url:
            prog(70, "Extracting iw4x-launcher...")
            _stage_archive(launcher_zip, staged_files)

        staged_paths = []
        for directory, _, names in os.walk(staged_files):
            for name in names:
                staged_paths.append(os.path.relpath(os.path.join(directory, name), staged_files)
                                    .replace(os.sep, "/"))
        remove = _old_client_files(install_dir, remove_dlc)
        # Old DLC files are intentionally removed only when the caller asked
        # for it; include them in the same rollback as the base update.
        if remove_dlc:
            for dlc_dir in ("zone/iw4x/x86/dlc", "zone/dlc"):
                for name in _DLC_FF_FILENAMES:
                    rel = dlc_dir + "/" + name
                    if os.path.isfile(safe_manifest_path(install_dir, rel)):
                        remove.append(rel)
            legacy = safe_manifest_path(install_dir, "iw4x")
            if os.path.isdir(legacy):
                for name in os.listdir(legacy):
                    if name.endswith(".iwd"):
                        rel = "iw4x/" + name
                        if os.path.isfile(safe_manifest_path(install_dir, rel)):
                            remove.append(rel)
        prog(75, "Installing IW4x files...")
        commit_staged_files(install_dir, staged_files, staged_paths, remove)

    # Legacy layout migrations are deferred until after the base commit. A
    # failed download or replacement must not move an existing installation.
    try:
        if not remove_dlc:
            _migrate_dlc_ff(install_dir)
        _migrate_old_layout(install_dir)
    except OSError as ex:
        # Legacy migration is best-effort; the newly committed client remains
        # playable even when an old-layout file cannot be moved.
        _log.warning("IW4x legacy layout migration incomplete: %s", ex)
        prog(77, f"Could not migrate all legacy files: {ex}")

    # ── Launch menu (Steam only) ─────────────────────────────────────────
    # "Play IW4x" runs the launcher directly, which updates and then starts the
    # x86 client; the stock entry is hidden (IW4X_STOCK_ENTRY). If Steam drops
    # the menu, the launch option's prelaunch.sh turns plain Play into IW4x.
    if source != "own":
        prog(80, "Adding IW4x to the Steam launch menu...")
        try:
            from wrapper import clear_launch_options, set_launch_options
            from steam_appinfo import add_launch_entries
            from steam_common import prelaunch_prefix
            clear_launch_options(steam_root, MW2_MP_APPID)
            if not set_launch_options(steam_root, MW2_MP_APPID,
                                      'DECKOPS_MENU="iw4mp.exe=iw4x-launcher.exe" DECKOPS_MENU_ARGS="--arch x86" '
                                      f'{prelaunch_prefix("menu")}%command%'):
                # 0 accounts written. The launch menu below still adds Play IW4x,
                # but plain Play no longer falls back to it.
                prog(80, "  ⚠ launch option not set — launch the game once from Steam, "
                         "then run Set Up again")
            if add_launch_entries(steam_root, MW2_MP_APPID, IW4X_MENU + [IW4X_STOCK_ENTRY]):
                prog(80, "  ✓ Launch menu: Play IW4x")
            else:
                prog(80, "  ⚠ Launch menu not added yet, will retry next time Steam is closed")
        except Exception as ex:
            prog(80, f"Could not add launch menu: {ex}")

    prog(100, "IW4x base installation complete!")

    # ── Optional DLC download ─────────────────────────────────────────────
    if install_dlc:
        def dlc_prog(pct, msg):
            if on_progress:
                on_progress(50 + int(pct / 100 * 50), msg)
        install_iw4x_dlc(install_dir, on_progress=dlc_prog)
