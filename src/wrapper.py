import os
import json
import re
import subprocess
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from identity import LEDGER_PATH
from log import get_logger
from steam_common import (backup_file as _backup_file, newest_proton_dir, write_json as _write_json,
                          atomic_write as _atomic_write, keep_original as _keep_original)

_log = get_logger(__name__)

# Setup's legacy client installers request their Steam changes before the last
# fallible step (e.g. metadata or DLC). Keep those requests off disk until setup
# has a successful result for the appid. Other callers retain their normal API.
_setup_app = ContextVar("setup_app", default=None)
_settings_commit = ContextVar("settings_commit", default=None)


@contextmanager
def defer_setup_app_settings(steam_root, appid):
    """Defer this app's launch-option edit until setup reaches its commit point.

    A failed install leaves Steam settings untouched. If the final write cannot
    be applied, the context raises so setup cannot report a false success.
    """
    pending = {"root": os.path.realpath(steam_root), "appid": str(appid)}
    token = _setup_app.set(pending)
    try:
        with steam_app_settings_commit():
            yield pending
            options = pending.get("launch_options")
            if options is not None:
                flush_token = _setup_app.set(None)
                try:
                    if not set_launch_options(steam_root, appid, options,
                                              replace=pending.get("replace", False)):
                        raise OSError(f"LaunchOptions not committed for appid {appid}")
                finally:
                    _setup_app.reset(flush_token)
    finally:
        _setup_app.reset(token)


def _pending_app(steam_root, appid):
    pending = _setup_app.get()
    if (pending is not None and str(appid) == pending["appid"]
            and os.path.realpath(steam_root) == pending["root"]):
        return pending
    return None


@contextmanager
def steam_app_settings_commit():
    """Commit a setup operation's VDF changes together, with Steam closed.

    Remember only files this commit actually replaces. If a later write fails,
    restore the original bytes without overwriting any intervening edits, and
    do not publish the corresponding uninstall ledger entries.
    """
    changes, records = {}, []
    token = _settings_commit.set((changes, records))
    try:
        yield
    except BaseException:
        for path, (original, written) in reversed(list(changes.items())):
            try:
                if path.read_bytes() == written:
                    _atomic_write(path, original)
                else:
                    _log.error("Steam settings changed during setup; not rolling back %s", path)
            except OSError:
                _log.error("Could not roll back Steam settings in %s", path, exc_info=True)
        raise
    finally:
        _settings_commit.reset(token)
    for record, args in records:
        record(*args)

# ── VDF edit ledger ──────────────────────────────────────────────────────────
# Records every VDF edit DeckOps makes so the uninstaller can reverse them
# precisely instead of regex-sweeping entire files.


def _quarantine_ledger():
    """Move an unusable ledger aside so the next write doesn't destroy it
    (it holds the records the uninstaller needs to reverse earlier edits)."""
    try:
        import time
        os.replace(LEDGER_PATH, f"{LEDGER_PATH}.corrupt-{int(time.time())}")
    except OSError:
        _log.debug("VDF ledger quarantine failed", exc_info=True)


def _read_ledger() -> dict:
    """Read the VDF edit ledger, returning empty dict if missing/corrupt.
    A corrupt ledger (bad JSON, or JSON that isn't an object) is renamed to
    <ledger>.corrupt-<time> instead of being overwritten by the next write."""
    if not os.path.exists(LEDGER_PATH):
        return {}
    try:
        with open(LEDGER_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError):
        _log.warning("VDF ledger is corrupt; keeping a copy and starting fresh", exc_info=True)
        _quarantine_ledger()
        return {}
    except OSError:
        _log.debug("VDF ledger read failed, starting fresh", exc_info=True)
        return {}
    if not isinstance(data, dict):
        _log.warning("VDF ledger is not a JSON object; keeping a copy and starting fresh")
        _quarantine_ledger()
        return {}
    return data


def _ledger_block(parent: dict, key: str) -> dict:
    """parent[key] as a dict, replacing a hand-edited non-dict value."""
    block = parent.get(key)
    if not isinstance(block, dict):
        block = parent[key] = {}
    return block


def _write_ledger(data: dict):
    """Write the VDF edit ledger. Failures are logged but non-fatal."""
    try:
        os.makedirs(os.path.dirname(LEDGER_PATH), exist_ok=True)
        _write_json(LEDGER_PATH, data)
    except OSError:
        _log.debug("VDF ledger write failed", exc_info=True)


def _record_localconfig(uid: str, appid: str, key: str, value: str):
    """Record a localconfig.vdf edit in the ledger."""
    commit = _settings_commit.get()
    if commit is not None:
        commit[1].append((_record_localconfig, (uid, appid, key, value)))
        return
    ledger = _read_ledger()
    lc = _ledger_block(ledger, "localconfig")
    uid_block = _ledger_block(lc, uid)
    app_block = _ledger_block(uid_block, appid)
    app_block[key] = value
    _write_ledger(ledger)


def _record_config_vdf(appid: str, key: str, value: str):
    """Record a config.vdf edit in the ledger."""
    commit = _settings_commit.get()
    if commit is not None:
        commit[1].append((_record_config_vdf, (appid, key, value)))
        return
    ledger = _read_ledger()
    cv = _ledger_block(ledger, "config_vdf")
    section = _ledger_block(cv, key)
    section[appid] = value
    _write_ledger(ledger)


def _remove_config_vdf(appid: str, key: str):
    """Remove a config.vdf entry from the ledger (for clear operations)."""
    ledger = _read_ledger()
    cv = _ledger_block(ledger, "config_vdf")
    section = _ledger_block(cv, key)
    section.pop(appid, None)
    if not section:
        cv.pop(key, None)
    _write_ledger(ledger)


def _record_configset(configset_filename: str, key: str, template_name: str):
    """Record a configset VDF edit in the ledger."""
    ledger = _read_ledger()
    cs = _ledger_block(ledger, "configsets")
    file_block = _ledger_block(cs, configset_filename)
    file_block[key] = template_name
    _write_ledger(ledger)



def _find_block_end(text, start):
    """
    Brace-depth parser that skips braces inside quoted strings.

    WARNING: Must skip braces inside quoted strings - VDF values like
    bash substitutions (e.g. ${@/iw3sp.exe/iw3sp_mod.exe}) contain
    { and } characters that must NOT be counted as block delimiters.
    Failure to do this will corrupt localconfig.vdf.
    """
    depth = 0
    for i, c, in_quote in _vdf_scan(text, start):
        if not in_quote:
            if c == '{':
                depth += 1
            elif c == '}':
                depth -= 1
                if depth == 0:
                    return i
    return -1


def _vdf_scan(text, start=0):
    """Yield (index, char, inside_quotes) for the structural characters of a
    text VDF. Inside quotes a backslash escapes the next character, so
    "C:\\\\" ends at its last quote (the old check, "quote not preceded by a
    backslash", read that as an escaped quote and lost track from there)."""
    i, n, in_quote = start, len(text), False
    while i < n:
        c = text[i]
        if in_quote:
            if c == '\\':
                i += 2
                continue
            if c == '"':
                in_quote = False
            else:
                yield i, c, True
        elif c == '"':
            in_quote = True
        else:
            yield i, c, False
        i += 1


def _vdf_balanced(text) -> bool:
    """Every { outside quotes has its }, and no quote is left open (an
    unterminated quote swallows the rest of the file)."""
    depth, in_quote, i, n = 0, False, 0, len(text)
    while i < n:
        c = text[i]
        if in_quote:
            if c == '\\':
                i += 2
                continue
            if c == '"':
                in_quote = False
        elif c == '"':
            in_quote = True
        elif c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0 and not in_quote


def _write_and_validate_vdf(path: str, data: str, encoding: str = "utf-8",
                            errors: str | None = None) -> bool:
    """
    Check new VDF text, then write it in one step.

    The text is checked BEFORE the disk is touched: if its braces or quotes
    don't balance, the file is left as it is and False is returned (it used
    to be written first and the .bak copied back afterwards). The write
    itself is atomic (steam_common.atomic_write), so a crash or full disk
    can't leave a cut-off file. The first edit keeps <file>.deckops-original;
    every edit refreshes <file>.bak. Returns True if the new text is on disk.

    encoding / errors -- how the text is turned back into bytes. Text read
    with errors="surrogateescape" (localconfig.vdf) is written back the same
    way, so bytes that aren't valid UTF-8 survive unchanged.
    """
    commit = _settings_commit.get()
    if not _vdf_balanced(data):
        if commit is not None:
            raise ValueError(f"Unbalanced Steam VDF: {path}")
        _log.error("VDF edit for %s rejected: braces or quotes don't balance; file left unchanged", path)
        return False
    try:
        payload = data.encode(encoding, errors or "strict")
        if commit is not None:
            changes = commit[0]
            tracked = Path(path)
            original = changes[tracked][0] if tracked in changes else tracked.read_bytes()
        _keep_original(path)
        _backup_file(path)
        _atomic_write(path, payload)
        if commit is not None:
            changes[tracked] = (original, payload)
    except OSError as ex:
        if commit is not None:
            raise
        # Outside setup, independent Steam accounts are best-effort.
        _log.error("VDF write for %s failed: %s", path, ex)
        return False
    return True


# ── localconfig.vdf helpers ──────────────────────────────────────────────────

_INTERSTITIAL_RE = re.compile(
    r'"Deck_ConfiguratorInterstitialApps_AppLauncherInteractionIssues"\s*"[^"]*"\s*"apps"\s*\{',
    re.IGNORECASE
)


_launch_batch = ContextVar("launch_batch", default=None)


@contextmanager
def launch_option_batch(steam_root):
    """Coalesce launch-option edits into one write per localconfig.vdf.

    Without this, updating several games read, backed up and fsynced the same
    multi-MB localconfig.vdf once per appid. On an error pending edits are not
    written. A failed final write raises so callers cannot report success.
    """
    real_root = os.path.realpath(steam_root)
    current = _launch_batch.get()
    if current is not None and current["root"] == real_root:
        yield
        return
    batch = {"root": real_root, "entries": None}
    token = _launch_batch.set(batch)
    try:
        yield
    except BaseException:
        _launch_batch.reset(token)
        raise
    _launch_batch.reset(token)
    for path, state in (batch["entries"] or {}).items():
        if state["content"] == state["original"]:
            continue
        if not _write_and_validate_vdf(path, state["content"], errors="surrogateescape"):
            raise OSError(f"Could not write launch options to {path}")
        for record in state["records"]:
            _record_localconfig(*record)


def _batch_entries(steam_root):
    """Return cached batch entries for this root, loading them once."""
    batch = _launch_batch.get()
    if batch is None or os.path.realpath(steam_root) != batch["root"]:
        return None
    if batch["entries"] is None:
        entries = {}
        for uid, path, content in _localconfigs(steam_root):
            entries[path] = {"uid": uid, "original": content,
                             "content": content, "records": []}
        batch["entries"] = entries
    return batch["entries"]


def _localconfigs(steam_root):
    """Yield (uid, vdf_path, content) for every user's localconfig.vdf."""
    batch = _launch_batch.get()
    if (batch is not None and batch["entries"] is not None
            and os.path.realpath(steam_root) == batch["root"]):
        for path, state in batch["entries"].items():
            yield state["uid"], path, state["content"]
        return
    userdata = os.path.join(steam_root, "userdata")
    if not os.path.exists(userdata):
        return
    for uid in os.listdir(userdata):
        vdf_path = os.path.join(userdata, uid, "config", "localconfig.vdf")
        if not os.path.exists(vdf_path):
            continue
        # surrogateescape: bytes that aren't UTF-8 are carried through an edit
        # unchanged (errors="replace" turned them into U+FFFD on write)
        try:
            with open(vdf_path, "r", encoding="utf-8", errors="surrogateescape") as f:
                content = f.read()
        except OSError as ex:
            # One unreadable user's file must not stop launch-option edits
            # for every other user on the device.
            _log.warning("Could not read localconfig.vdf for user %s (%s): %s", uid, vdf_path, ex)
            continue
        yield uid, vdf_path, content


# ── Structural text-VDF reading ──────────────────────────────────────────────
# localconfig.vdf edits go through a small tokenizer instead of regex
# searches. WARNING: values like bash substitutions
# (e.g. ${@/iw3sp.exe/iw3sp_mod.exe}) contain { and } that must NOT be
# counted as block delimiters, and values can contain escaped quotes (\").
# Anything that doesn't parse raises ValueError and the edit is skipped
# rather than guessed at.

def _vdf_skip_ws(text, i, end):
    while i < end:
        if text[i].isspace():
            i += 1
        elif text.startswith("//", i):
            nl = text.find("\n", i, end)
            i = end if nl == -1 else nl + 1
        else:
            break
    return i


def _vdf_quoted_end(text, i, end):
    """text[i] is an opening quote: index just past its closing quote."""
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


def _vdf_brace_end(text, i, end):
    """text[i] is '{': index of its matching '}' (quote-aware)."""
    depth = 0
    while i < end:
        c = text[i]
        if c == '"':
            i = _vdf_quoted_end(text, i, end)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError("unbalanced braces in VDF")


def _vdf_children(text, start, end):
    """
    Direct children of the block body text[start:end]. Yields
    (key, key_start, value_start, value_end, is_block): for a string value
    value_start/value_end span the text between its quotes; for a block
    they are the offsets of its '{' and '}'.
    """
    i = start
    while True:
        i = _vdf_skip_ws(text, i, end)
        if i >= end:
            return
        if text[i] != '"':
            raise ValueError(f"unexpected {text[i]!r} in VDF at offset {i}")
        k_end = _vdf_quoted_end(text, i, end)
        key = text[i + 1:k_end - 1]
        j = _vdf_skip_ws(text, k_end, end)
        if j < end and text[j] == "{":
            close = _vdf_brace_end(text, j, end)
            yield key, i, j, close, True
            i = close + 1
        elif j < end and text[j] == '"':
            v_end = _vdf_quoted_end(text, j, end)
            yield key, i, j + 1, v_end - 1, False
            i = v_end
        else:
            raise ValueError(f"VDF key {key!r} has no value")


def _vdf_child_block(text, block, key):
    """(open, close) of the direct child block named key (case-insensitive)."""
    open_, close = block
    for k, _, vs, ve, is_block in _vdf_children(text, open_ + 1, close):
        if is_block and k.lower() == key.lower():
            return vs, ve
    return None


# Where Steam keeps per-game settings (LaunchOptions, UseSteamControllerConfig).
# DeckOps also writes "<appid>" { } blocks elsewhere in localconfig.vdf (the
# Deck configurator "apps" block, see set_default_launch_option), so the
# appid must only ever be looked up inside this path.
_STEAM_APPS_PATH = ("UserLocalConfigStore", "Software", "Valve", "Steam", "apps")


def _app_block(content, appid):
    """
    Return (open, close) brace offsets of the "<appid>" { block under
    UserLocalConfigStore/Software/Valve/Steam/apps, or None.

    This used to take the first "<appid>" { anywhere in the file, which could
    be a same-named block in another section (Steam then ignores the edit).
    """
    try:
        block = (-1, len(content))      # virtual root around the whole file
        for key in _STEAM_APPS_PATH + (str(appid),):
            block = _vdf_child_block(content, block, key)
            if not block:
                return None
        return block
    except ValueError as ex:
        _log.warning("localconfig.vdf not parsed, edit skipped: %s", ex)
        return None


def _flat_values(content, block, key):
    """
    [(key_start, value_start, value_end)] for every direct "key" "value"
    child of block -- anywhere among the app's own keys, before or after its
    sub-blocks. Keys of the same name inside sub-blocks (cloud) are never
    included. (The old _split_flat only looked before the first sub-block,
    so a LaunchOptions Steam had written after "cloud" { } was missed and a
    duplicate added.) Raises ValueError if the block doesn't parse.
    """
    open_, close = block
    return [(ks, vs, ve) for k, ks, vs, ve, is_block
            in _vdf_children(content, open_ + 1, close)
            if not is_block and k.lower() == key.lower()]


def _set_flat_value(content, found, value):
    """Set the first of found (from _flat_values) to value and remove the
    rest -- duplicates left by older DeckOps versions."""
    for ks, vs, ve in reversed(found[1:]):
        line_start = content.rfind("\n", 0, ks) + 1
        line_end = content.find("\n", ve)
        line_end = len(content) if line_end == -1 else line_end
        if not content[line_start:ks].strip() and not content[ve + 1:line_end].strip():
            content = content[:line_start] + content[line_end + 1:]   # whole line
        else:
            content = content[:ks] + content[ve + 1:]
    _, vs, ve = found[0]
    return content[:vs] + value + content[ve:]


def _insert_flat(content, block, key, value):
    """Add "key" "value" as the last direct child of block, indented like
    its siblings."""
    open_, close = block
    kids = list(_vdf_children(content, open_ + 1, close))
    if kids:
        ks = kids[0][1]
        indent = content[content.rfind("\n", 0, ks) + 1:ks]
    else:
        brace_line = content[content.rfind("\n", 0, open_) + 1:open_]
        indent = brace_line[:len(brace_line) - len(brace_line.lstrip())] + "\t"
    if indent.strip():
        indent = "\t"
    line = f'{indent}"{key}"\t\t"{value}"\n'
    line_start = content.rfind("\n", 0, close) + 1
    if not content[line_start:close].strip():      # '}' on its own line
        return content[:line_start] + line + content[line_start:]
    return content[:close] + "\n" + line + content[close:]


def _value_pattern(key):
    """Match "key" "value" with groups (prefix, value, closing quote)."""
    return re.compile(r'("' + key + r'"\s*")((?:[^"\\]|\\.)*)(")', re.IGNORECASE)


def _dlo_entry(appid, hash_key, index):
    return (
        f'\t\t\t\t"{appid}"\n'
        f'\t\t\t\t{{\n'
        f'\t\t\t\t\t"DefaultLaunchOption"\n'
        f'\t\t\t\t\t{{\n'
        f'\t\t\t\t\t\t"{hash_key}"\t\t"{index}"\n'
        f'\t\t\t\t\t}}\n'
        f'\t\t\t\t}}\n'
    )


def _configured_steam_root():
    """Use the setup root, or discover Steam for callers without an explicit root."""
    try:
        import config as _cfg
        root = _cfg.load().get("steam_root")
        if root:
            return os.path.expanduser(root)
    except (OSError, ValueError, TypeError, AttributeError):
        _log.debug("Steam root not read from config", exc_info=True)
    from detect_games import find_steam_root
    return find_steam_root()


def _steam_root(steam_root=None):
    # _configured_steam_root() reads the saved root and then searches for an
    # installation (Flatpak included). The STEAM_CONFIG expression is only the
    # last resort for a machine with no config and no Steam found at all.
    return os.path.expanduser(steam_root) if steam_root else (
        _configured_steam_root() or os.path.dirname(os.path.dirname(STEAM_CONFIG)))


def get_proton_path(steam_root=None):
    """
    Find the best available Proton binary for running Windows executables.

    Search the selected Steam root's compatibilitytools.d, then its vanilla
    Proton installs. Never select GE-Proton from another Steam installation.

    The config pin ensures DeckOps uses the exact GE-Proton version it
    installed, even if newer (potentially unstable) versions are present
    on disk from ProtonUp-Qt or other tools.

    Uses numeric version sorting so GE-Proton9-28 > GE-Proton9-5,
    and Proton 10 > Proton 9.
    """
    steam_root = _steam_root(steam_root)
    ge_dir = os.path.join(steam_root, "compatibilitytools.d")

    # Try config-pinned version first
    try:
        import config as _cfg
        pinned = _cfg.get_ge_proton_version()
    except Exception:
        pinned = None

    if pinned:
        candidate = os.path.join(ge_dir, pinned, "proton")
        if os.path.isfile(candidate):
            return candidate

    # Pinned version not found — fall back to newest GE-Proton on this root
    name = newest_proton_dir(ge_dir, "GE-Proton")
    if name:
        return os.path.join(ge_dir, name, "proton")

    # Fall back to vanilla Proton
    common = os.path.join(steam_root, "steamapps", "common")
    name = newest_proton_dir(common, "Proton")
    return os.path.join(common, name, "proton") if name else None


def find_compatdata(steam_root, appid, game_install_dir=None):
    """
    Find the Wine prefix folder for a given Steam appid.

    Searches all Steam library folders (internal + SD card) so the correct
    prefix is found regardless of where the game is installed.

    When game_install_dir is provided, the prefix from the same library
    folder as the game install is preferred. This fixes the bug where
    both internal and SD card have compatdata for the same appid —
    without this hint, the internal drive's prefix is always returned
    first because _all_library_dirs lists it first.

    Returns the path or None if not found.
    """
    from detect_games import _all_library_dirs

    all_dirs = _all_library_dirs(steam_root)

    # If we know where the game is installed, prefer the prefix from
    # the same library folder. This ensures SD card games use the
    # SD card prefix, not the internal drive's.
    if game_install_dir:
        game_norm = os.path.normpath(game_install_dir)
        for steamapps_dir in all_dirs:
            sa_norm = os.path.normpath(steamapps_dir)
            # Check if the game's install_dir lives under this steamapps/
            # e.g. /run/media/deck/SD1/steamapps/common/Call of Duty 4
            #       starts with /run/media/deck/SD1/steamapps
            if game_norm.startswith(sa_norm + os.sep) or game_norm.startswith(sa_norm + "/"):
                candidate = os.path.join(steamapps_dir, "compatdata", str(appid))
                if os.path.isdir(candidate):
                    return candidate
                # Game is here but no compatdata yet — break and fall
                # through to the general scan (prefix may not exist yet)
                break

    for steamapps_dir in all_dirs:
        candidate = os.path.join(steamapps_dir, "compatdata", str(appid))
        if os.path.isdir(candidate):
            return candidate

    # Fallback to the default location (may not exist yet)
    default = os.path.join(steam_root, "steamapps", "compatdata", str(appid))
    if os.path.exists(default):
        return default
    return None


def set_launch_options(steam_root, appid, options, *, replace=False):
    """
    Set or append launch options for a Steam game in localconfig.vdf.

    Finds all Steam user accounts under steam_root/userdata and updates
    the LaunchOptions entry for the given appid in each one. Always writes
    to the flat app block — NOT inside any cloud sub-block. Steam's UI reads
    LaunchOptions from the flat block; writing to the cloud sub-block causes
    the option to be invisible in Steam properties even if correctly written.

    steam_root  — path to the Steam root directory
    appid       — int or str Steam appid
    options     — launch option string to set, e.g. "iw4x.exe %command%"
    replace     — replace instead of appending, without a separate clear write

    Returns how many Steam accounts have the option in place afterwards. 0 means
    nothing was written (no account has an entry for the game yet, an unreadable
    file, a failed write): callers must not report the option as set then.
    """
    pending = _pending_app(steam_root, appid)
    if pending is not None:
        pending["launch_options"] = options
        pending["replace"] = replace
        return 1  # staged; the context raises if the final write fails
    appid = str(appid)
    # Escape double quotes so the value is valid inside a VDF quoted string
    vdf_options = options.replace('"', '\\"')
    in_place = 0
    batch = _batch_entries(steam_root)
    sources = ([(s["uid"], p, s["content"]) for p, s in batch.items()]
               if batch is not None else _localconfigs(steam_root))

    for uid, vdf_path, content in sources:
        block = _app_block(content, appid)
        if not block:
            continue

        # Always write LaunchOptions as a direct key of the app block.
        # Steam reads LaunchOptions from here — the cloud sub-block value
        # is NOT shown in Steam properties and should never be written to.
        try:
            found = _flat_values(content, block, "LaunchOptions")
            if found:
                existing = content[found[0][1]:found[0][2]]
                new_options = vdf_options if replace else (
                    existing if vdf_options in existing else (existing.strip() + " " + vdf_options).strip())
                if new_options == existing and len(found) == 1:
                    in_place += 1
                    continue
                content = _set_flat_value(content, found, new_options)
            else:
                content = _insert_flat(content, block, "LaunchOptions", vdf_options)
        except ValueError as ex:
            _log.warning("LaunchOptions not set for %s (uid %s): %s", appid, uid, ex)
            continue

        if batch is not None:
            if content != batch[vdf_path]["content"]:
                batch[vdf_path]["content"] = content
                batch[vdf_path]["records"].append(
                    (uid, appid, "LaunchOptions", vdf_options))
            in_place += 1
        elif _write_and_validate_vdf(vdf_path, content, errors="surrogateescape"):
            _record_localconfig(uid, appid, "LaunchOptions", vdf_options)
            in_place += 1

    if not in_place:
        _log.warning("LaunchOptions not set for %s: no Steam account has an entry for it "
                     "(launch the game once from Steam) or the write failed", appid)
    return in_place


def clear_launch_options(steam_root, appid):
    """
    Remove any LaunchOptions for a Steam game in localconfig.vdf.

    Cleans up stale launch options left over from older DeckOps versions
    that used launch commands instead of the exe rename strategy.
    Must be called while Steam is closed.
    """
    appid = str(appid)
    batch = _batch_entries(steam_root)
    sources = ([(s["uid"], p, s["content"]) for p, s in batch.items()]
               if batch is not None else _localconfigs(steam_root))

    for uid, vdf_path, content in sources:
        block = _app_block(content, appid)
        if not block:
            continue

        # Only the app's own LaunchOptions (any position), never sub-blocks.
        # Duplicates from older versions are merged into one empty key.
        try:
            found = _flat_values(content, block, "LaunchOptions")
        except ValueError as ex:
            _log.warning("LaunchOptions not cleared for %s (uid %s): %s", appid, uid, ex)
            continue
        if not found or (len(found) == 1 and not content[found[0][1]:found[0][2]].strip()):
            continue

        content = _set_flat_value(content, found, "")
        if batch is not None:
            if content != batch[vdf_path]["content"]:
                batch[vdf_path]["content"] = content
                batch[vdf_path]["records"].append((uid, appid, "LaunchOptions", ""))
        elif _write_and_validate_vdf(vdf_path, content, errors="surrogateescape"):
            _record_localconfig(uid, appid, "LaunchOptions", "")


def snapshot_launch_options(steam_root, appids):
    """
    {appid: {uid: raw value}} of the non-empty LaunchOptions each user has
    now, for restore_launch_options. Values are kept exactly as written in
    localconfig.vdf (already escaped). Unreadable entries are left out.
    """
    snap = {}
    for uid, _, content in _localconfigs(steam_root):
        for appid in appids:
            appid = str(appid)
            block = _app_block(content, appid)
            if not block:
                continue
            try:
                found = _flat_values(content, block, "LaunchOptions")
            except ValueError:
                continue
            if found:
                value = content[found[0][1]:found[0][2]]
                if value.strip():
                    snap.setdefault(appid, {})[uid] = value
    return snap


def restore_launch_options(steam_root, snapshot, appid):
    """
    Put back the LaunchOptions snapshot_launch_options saw for appid, but only
    for users whose entry is empty now: whatever was written since (a later
    successful install) wins. Returns the uids restored. Steam must be closed.
    """
    appid = str(appid)
    saved = (snapshot or {}).get(appid) or {}
    restored = []
    batch = _batch_entries(steam_root)
    sources = ([(s["uid"], p, s["content"]) for p, s in batch.items()]
               if batch is not None else _localconfigs(steam_root))
    for uid, vdf_path, content in sources:
        value = saved.get(uid)
        if not value:
            continue
        block = _app_block(content, appid)
        if not block:
            continue
        try:
            found = _flat_values(content, block, "LaunchOptions")
            if found and any(content[vs:ve].strip() for _, vs, ve in found):
                continue
            content = (_set_flat_value(content, found, value) if found
                       else _insert_flat(content, block, "LaunchOptions", value))
        except ValueError as ex:
            _log.warning("LaunchOptions not restored for %s (uid %s): %s", appid, uid, ex)
            continue
        if batch is not None:
            batch[vdf_path]["content"] = content
            batch[vdf_path]["records"].append((uid, appid, "LaunchOptions", value))
            restored.append(uid)
        elif _write_and_validate_vdf(vdf_path, content, errors="surrogateescape"):
            _record_localconfig(uid, appid, "LaunchOptions", value)
            restored.append(uid)
    return restored


def _reapply_launch_menus():
    # Steam refreshes appinfo.vdf from Valve's servers now and then, which
    # drops our launch menu entries. Put them back whenever Steam is closed.
    try:
        import config as _cfg
        c = _cfg.load()
        if c.get("launch_menus"):
            from steam_appinfo import reapply_all
            # _steam_root() resolves the saved root, then a detected install
            # (Flatpak included), so the menus are re-added to the appinfo.vdf
            # of the Steam that is actually installed.
            reapply_all(_steam_root())
    except Exception:
        _log.debug("launch menu reapply failed", exc_info=True)


def kill_steam(on_progress=None):
    """
    Gracefully close the Steam desktop client without triggering the
    SteamOS session manager (which would switch back to Game Mode).

    Sends SIGTERM to ubuntu12_32/steam and waits for Steam to shut
    itself down cleanly. Never force-kills (SIGKILL) because that can
    corrupt localconfig.vdf and trigger the SteamOS first-run wizard.

    on_progress — optional callback(str) for status messages while
                  waiting for Steam to exit.

    Raises TimeoutError after 120 seconds if Steam refuses to close.
    """
    import time

    # The Steam client itself, not its helpers: a bare "ubuntu12_32/steam" substring
    # also matches steam-launch-wrapper and steam-runtime-* (the wrappers around a
    # running game), so closing Steam would SIGTERM those and the wait below could
    # never see "no Steam process" while a game was open.
    steam_pattern = r"ubuntu12_32/steam( |$)"

    # Check if Steam is even running
    r = subprocess.run(
        ["pgrep", "-f", steam_pattern],
        capture_output=True
    )
    if r.returncode != 0:
        _reapply_launch_menus()
        return  # Steam is not running

    # SIGTERM to the main Steam process triggers graceful shutdown + config write
    subprocess.run(["pkill", "-TERM", "-f", steam_pattern], capture_output=True)

    if on_progress:
        on_progress("Waiting for Steam to safely close itself...")

    # Wait for Steam to exit on its own — never force-kill
    deadline = time.time() + 120
    elapsed = 0
    while time.time() < deadline:
        r = subprocess.run(
            ["pgrep", "-f", steam_pattern],
            capture_output=True
        )
        if r.returncode != 0:
            # Steam process is gone. Wait for config writes to flush to disk.
            # Steam writes config.vdf and localconfig.vdf during shutdown and
            # the kernel may still be buffering those writes after the process
            # exits. sync forces all pending I/O to complete before we touch
            # any VDF files.
            time.sleep(3)
            subprocess.run(["sync"], capture_output=True)
            _reapply_launch_menus()
            return
        time.sleep(1)
        elapsed += 1
        if on_progress and elapsed % 10 == 0:
            on_progress("Still waiting for Steam to close safely...")

    raise TimeoutError(
        "Steam did not close within 120 seconds. "
        "Please close Steam manually and try again."
    )


def launch_steam(uri=None):
    """
    Open a steam:// URI (or just Steam itself) fully detached from DeckOps.

    Uses xdg-open for URI dispatch and gtk-launch as a fallback for plain
    launch.  start_new_session=True ensures the Steam process is not a
    child of DeckOps, so it survives if DeckOps exits.

    uri — a steam:// protocol URI, e.g. "steam://open/console".
          If None, just opens Steam via its .desktop file.
    """
    try:
        if uri:
            cmd = ["xdg-open", uri]
        else:
            cmd = ["gtk-launch", "steam.desktop"]
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _log.info("Launched Steam%s (detached)", f" with {uri}" if uri else "")
    except FileNotFoundError:
        _log.warning("Could not find %s", cmd[0])
    except Exception as ex:
        _log.warning("Failed to launch Steam: %s", ex)


def set_steam_input_enabled(steam_root, appids=None):
    """
    Enable Steam Input for the given appids by setting
    UseSteamControllerConfig to "1" in each user's localconfig.vdf.

    Must be called while Steam is closed.

    steam_root — path to the Steam root directory
    appids     — list of int or str appids; defaults to all DeckOps-managed games
    """
    # All regular Steam appids DeckOps manages
    # (non-Steam shortcuts are handled separately via AllowDesktopConfig in shortcuts.vdf)
    DEFAULT_APPIDS = [
        "7940",    # CoD4
        "10090",   # WaW
        "10180",   # MW2 SP
        "10190",   # MW2 MP
        "42680",   # MW3 SP
        "42690",   # MW3 MP
        "42750",   # MW3 Dedicated Server
        "42700",   # BO1
        "42710",   # BO1 MP
        "202970",  # BO2 SP
        "202990",  # BO2 MP
        "212910",  # BO2 ZM
    ]

    if appids is None:
        appids = DEFAULT_APPIDS

    appids = [str(a) for a in appids]

    for uid, vdf_path, content in _localconfigs(steam_root):
        modified_appids = []
        for appid in appids:
            block = _app_block(content, appid)
            if not block:
                continue

            # Only the app's own key (any position), never inside sub-blocks
            try:
                found = _flat_values(content, block, "UseSteamControllerConfig")
                if found:
                    if len(found) == 1 and content[found[0][1]:found[0][2]] == "1":
                        continue  # already enabled
                    content = _set_flat_value(content, found, "1")
                else:
                    content = _insert_flat(content, block, "UseSteamControllerConfig", "1")
            except ValueError as ex:
                _log.warning("Steam Input not enabled for %s (uid %s): %s", appid, uid, ex)
                continue
            modified_appids.append(appid)

        if modified_appids and _write_and_validate_vdf(vdf_path, content, errors="surrogateescape"):
            for appid in modified_appids:
                _record_localconfig(uid, appid, "UseSteamControllerConfig", "1")


STEAM_CONFIG = os.path.expanduser("~/.local/share/Steam/config/config.vdf")


def set_compat_tool(appids, version, steam_root=None):
    """
    Write CompatToolMapping entries in Steam's config.vdf for each appid.
    Single source of truth — called from both ge_proton.py and shortcut.py
    so the entries are written twice at different points in the install flow,
    making it harder for Steam to override them.

    Logic (in order, no overlap):
      1. If the appid block already exists → replace it in place
      2. Else if CompatToolMapping block exists → insert into it
      3. Else → create the entire CompatToolMapping block from scratch

    appids  — list of int or str appids, e.g. ["10190", "42690"]
    version — GE-Proton version string, e.g. "GE-Proton10-32"
    steam_root — optional override of the configured/detected Steam root
    """
    config_path = os.path.join(_steam_root(steam_root), "config", "config.vdf")
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Steam config not found: {config_path}")

    # surrogateescape both ways, like localconfig.vdf: bytes that aren't UTF-8 survive
    with open(config_path, "r", encoding="utf-8", errors="surrogateescape") as f:
        data = f.read()

    def _entry(appid_str):
        return (
            f'\t\t\t\t"{appid_str}"\n'
            f'\t\t\t\t{{\n'
            f'\t\t\t\t\t"name"\t\t"{version}"\n'
            f'\t\t\t\t\t"config"\t\t""\n'
            f'\t\t\t\t\t"Priority"\t\t"250"\n'
            f'\t\t\t\t}}\n'
        )

    try:
        steam = _config_block(data, _CONFIG_STEAM_PATH)
        if steam is None:
            _log.warning("config.vdf has no InstallConfigStore/Software/Valve/Steam block; "
                         "compat tool for %s not set", list(appids))
            return False

        if _vdf_child_block(data, steam, "CompatToolMapping") is None:
            # Create the entire CompatToolMapping block and all entries at once
            block = '\t\t\t"CompatToolMapping"\n\t\t\t{\n'
            for appid in appids:
                block += _entry(str(appid))
            block += '\t\t\t}\n'
            data = _insert_after_open_brace(data, steam[0], block)
        else:
            # CompatToolMapping exists -- replace or insert each appid entry, always
            # inside that block (the same quoted number can sit in other sections).
            for appid in appids:
                appid_str = str(appid)
                steam = _config_block(data, _CONFIG_STEAM_PATH)
                mapping = _vdf_child_block(data, steam, "CompatToolMapping")
                existing = next((c for c in _vdf_children(data, mapping[0] + 1, mapping[1])
                                 if c[4] and c[0] == appid_str), None)
                if existing:
                    _, key_start, _, close, _ = existing
                    data = data[:key_start] + _entry(appid_str).lstrip("\t").rstrip("\n") + data[close + 1:]
                else:
                    data = _insert_after_open_brace(data, mapping[0], _entry(appid_str))
    except ValueError as ex:
        _log.warning("config.vdf not parsed, compat tool not set: %s", ex)
        return False

    if not _write_and_validate_vdf(config_path, data, errors="surrogateescape"):
        return False
    for appid in appids:
        _record_config_vdf(str(appid), "CompatToolMapping", version)
    return True


# Steam's config.vdf nests the per-app compat tool choices here.
_CONFIG_STEAM_PATH = ("InstallConfigStore", "Software", "Valve", "Steam")


def _config_block(data, path):
    """(open, close) of the block at path in config.vdf, or None."""
    block = (-1, len(data))             # virtual root around the whole file
    for key in path:
        block = _vdf_child_block(data, block, key)
        if not block:
            return None
    return block


def _insert_after_open_brace(data, open_brace, text):
    """Insert text on the line after the '{' at open_brace."""
    pos = open_brace + 1
    if data[pos:pos + 1] == "\n":
        pos += 1
    else:
        text = "\n" + text
    return data[:pos] + text + data[pos:]


def clear_compat_tool(appids, steam_root=None):
    """
    Remove CompatToolMapping entries for the given appids from Steam's
    config.vdf. Inverse of set_compat_tool — used for games where Steam
    must NOT wrap the launch in a compat tool, e.g. LCD Plutonium games
    whose launch options invoke `flatpak run` to hand off to Heroic.

    Steam wraps any launch with a CompatToolMapping entry inside Steam
    Linux Runtime (sniper). From inside that container the host's flatpak
    binary is invisible, so the flatpak invocation fails and the launch
    flash-closes. Heroic owns the Proton invocation downstream, so the
    Steam-side compat tool is not just unnecessary — it actively breaks
    the launch.

    Silently no-ops if config.vdf doesn't exist or the entry isn't there.
    Must be called while Steam is closed so the change persists.

    appids — list of int or str appids
    steam_root — optional override of the configured/detected Steam root

    Returns False when an entry may still be there (config.vdf did not parse, or
    the change could not be written), True otherwise, including when there was
    nothing to clear.
    """
    config_path = os.path.join(_steam_root(steam_root), "config", "config.vdf")
    if not os.path.exists(config_path):
        return True

    with open(config_path, "r", encoding="utf-8", errors="surrogateescape") as f:
        data = f.read()

    modified = False
    try:
        for appid in appids:
            appid_str = str(appid)
            # Only inside CompatToolMapping: the same quoted number can be a block
            # key in other sections, and those must never be touched.
            steam = _config_block(data, _CONFIG_STEAM_PATH)
            mapping = _vdf_child_block(data, steam, "CompatToolMapping") if steam else None
            if not mapping:
                break
            hit = next((c for c in _vdf_children(data, mapping[0] + 1, mapping[1])
                        if c[4] and c[0] == appid_str), None)
            if not hit:
                continue
            _, start, _, close, _ = hit
            while start > 0 and data[start - 1] in "\t ":
                start -= 1                      # the entry's own indentation
            end = close + 1
            if data[end:end + 1] == "\n":
                end += 1                        # and its line break, so the file stays clean
            data = data[:start] + data[end:]
            modified = True
    except ValueError as ex:
        _log.warning("config.vdf not parsed, compat tool not cleared: %s", ex)
        return False

    if modified:
        if not _write_and_validate_vdf(config_path, data, errors="surrogateescape"):
            return False
        for appid in appids:
            _remove_config_vdf(str(appid), "CompatToolMapping")
    return True


def set_default_launch_option(steam_root, appids_config):
    """
    Set the default launch option for games with multiple launch modes so
    Steam Deck skips the 'which mode?' dialog.

    On SteamOS the picker is controlled by the Deck configurator system, not
    the standard localconfig.vdf apps block. This function targets the correct
    Deck-specific location:

      - Writes DefaultLaunchOption into the "apps" block that sits directly
        after "Deck_ConfiguratorInterstitialApps_AppLauncherInteractionIssues"
      - Sets "Deck_ConfiguratorInterstitialsCheckbox_AppLauncherInteractionIssues"
        to "1" so the Deck configurator treats the choice as confirmed and
        stops showing the picker

    appids_config — dict mapping appid to (hash_key, index)
        e.g. {"7940": ("7a722f97", "1"), "10090": ("9aa5e05f", "0")}

    Must be called while Steam is closed.
    """
    for uid, vdf_path, content in _localconfigs(steam_root):
        modified = False

        # ── Step 1: set the checkbox to "1" so the Deck configurator treats
        # the launch choice as confirmed and stops showing the picker ──────────
        checkbox_pattern = _value_pattern("Deck_ConfiguratorInterstitialsCheckbox_AppLauncherInteractionIssues")
        if checkbox_pattern.search(content):
            content  = checkbox_pattern.sub(r'\g<1>1\g<3>', content)
            modified = True

        # ── Step 2: write DefaultLaunchOption into the Deck configurator's
        # own "apps" block — this is what the picker actually reads on SteamOS.
        # The block sits immediately after the InterstitialApps key. ──────────
        interstitial_match = _INTERSTITIAL_RE.search(content)

        if interstitial_match:
            apps_open  = interstitial_match.end() - 1
            apps_close = _find_block_end(content, apps_open)
            if apps_close != -1:
                apps_block = content[apps_open + 1:apps_close]

                for appid, (hash_key, index) in appids_config.items():
                    entry = _dlo_entry(appid, hash_key, index)
                    appid_pattern = re.compile(
                        r'"' + re.escape(appid) + r'"\s*\{',
                        re.IGNORECASE
                    )
                    appid_match = appid_pattern.search(apps_block)
                    if appid_match:
                        appid_open  = appid_match.end() - 1
                        appid_close = _find_block_end(apps_block, appid_open)
                        if appid_close != -1:
                            apps_block = (
                                apps_block[:appid_match.start()] +
                                entry.strip() +
                                apps_block[appid_close + 1:]
                            )
                    else:
                        apps_block = apps_block.rstrip() + '\n' + entry

                content = (
                    content[:apps_open + 1] +
                    apps_block +
                    content[apps_close:]
                )
                modified = True
        else:
            # Deck configurator block doesn't exist yet — build it from scratch
            # and insert before "LaunchOptionTipsShown" if present
            deck_block  = '\t\t\t"Deck_ConfiguratorInterstitialsVersionSeen_AppLauncherInteractionIssues"\t\t"1"\n'
            deck_block += '\t\t\t"Deck_ConfiguratorInterstitialsCheckbox_AppLauncherInteractionIssues"\t\t"1"\n'
            deck_block += '\t\t\t"Deck_ConfiguratorInterstitialApps_AppLauncherInteractionIssues"\t\t"[' + ','.join(appids_config.keys()) + ']"\n'
            deck_block += '\t\t\t"apps"\n\t\t\t{\n'
            for appid, (hash_key, index) in appids_config.items():
                deck_block += _dlo_entry(appid, hash_key, index)
            deck_block += '\t\t\t}\n'

            tips_pattern = re.compile(r'"LaunchOptionTipsShown"', re.IGNORECASE)
            tips_match   = tips_pattern.search(content)
            if tips_match:
                content  = content[:tips_match.start()] + deck_block + content[tips_match.start():]
                modified = True
            else:
                # LaunchOptionTipsShown absent (fresh account) — try to insert
                # before the closing brace of the Steam user block instead.
                # Find the system block that contains localconfig keys — it sits
                # inside "Software" -> "Valve" -> "Steam" in the file hierarchy.
                steam_block_pattern = re.compile(r'"Steam"\s*\{', re.IGNORECASE)
                steam_match = steam_block_pattern.search(content)
                if steam_match:
                    steam_open  = steam_match.end() - 1
                    steam_close = _find_block_end(content, steam_open)
                    if steam_close != -1:
                        # Insert deck_block just before the Steam block closes
                        content = (
                            content[:steam_close] +
                            deck_block +
                            content[steam_close:]
                        )
                        modified = True

        if modified and _write_and_validate_vdf(vdf_path, content, errors="surrogateescape"):
            for appid, (hash_key, index) in appids_config.items():
                _record_localconfig(
                    uid, appid, "DefaultLaunchOption",
                    json.dumps({"hash_key": hash_key, "index": index})
                )


def clear_default_launch_option(steam_root, appids):
    """
    Remove DeckOps' DefaultLaunchOption for these appids from the Deck
    configurator "apps" block (see set_default_launch_option), so Steam
    shows the launch menu again. Must be called while Steam is closed.
    """
    for uid, vdf_path, content in _localconfigs(steam_root):
        m = _INTERSTITIAL_RE.search(content)
        if not m:
            continue
        apps_open = m.end() - 1
        apps_close = _find_block_end(content, apps_open)
        if apps_close == -1:
            continue
        block = content[apps_open + 1:apps_close]
        changed = False
        for appid in appids:
            am = re.search(r'\s*"' + re.escape(str(appid)) + r'"\s*\{', block)
            if not am:
                continue
            end = _find_block_end(block, am.end() - 1)
            if end == -1:
                continue
            block = block[:am.start()] + block[end + 1:]
            changed = True
        if changed:
            _write_and_validate_vdf(vdf_path, content[:apps_open + 1] + block + content[apps_close:],
                                    errors="surrogateescape")
