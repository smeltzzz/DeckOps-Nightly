# DeckOps Nightly — full-pass sweep, 2026-12-15

Scope: functionality, UX, UI, security, performance, accessibility, and test
hygiene, across `src/`, the shell entry points, and the test suite. Method
follows `AGENTS.md`: every fix below was reproduced or traced to a concrete
failing path first; changes are scoped to the cause. No real
install/uninstall, Steam VDF edit, save restore, or game download was run
against user data.

## Environment and limits

- Sandbox: Debian, Python 3.11.2, no Qt system libraries. The suite ran
  offscreen against PyQt6 with small versioned stub libraries for the missing
  `libxkbcommon`/`libdbus` symbols (the earlier stub attempts failed; the
  working recipe generates stubs from `nm -D` symbols plus the exact version
  scripts Qt requires). Results are therefore import/logic-level evidence,
  not on-device GUI evidence.
- No Steam Deck, no Steam, no games: hardware paths (Proton launches, shader
  caches, controller navigation feel) could not be exercised end to end.
- Web research (2025–2026) informed the audit: WCAG 2.2 focus-visible and
  non-text contrast guidance, OWASP Top 10:2025 integrity/supply-chain items,
  the June 2025 CPython `tarfile` CVE cluster (filters don't stop
  decompression bombs; add member/size caps), Qt accessibility practice
  (every interactive widget needs an accessible name), and TOCTOU-safe
  subprocess/lock patterns. DeckOps already follows most of these; the gaps
  found are listed below.

## Defects fixed

1. **Tests could write the real `deckops.json`.**
   `tests/test_sweep6_install_ui.py` intermittently (~1 in 3 full-file runs,
   never alone per test or per class) wrote the real repo-root `deckops.json`.
   The mechanism was not proven — the likely path is a background thread
   outliving its test's config patches and reaching the real `config` module
   — but the exposure is structural: `src/identity.py` derives every path
   from `~` at import, and the checkout *is* the install tree during
   development, so a stray write silently resets a player's saved setup.
   Fix: `tests/conftest.py` now redirects `HOME` to a throwaway directory for
   the whole session (before any test module imports `identity`), so no code
   path under test can reach the real config, logs, or ledger. Guarded by
   `TestHomeGuard`.

2. **`steam_appinfo` crashed on deeply nested KV instead of skipping.**
   `parse_kv` recursed without a depth bound; a corrupt/hostile appinfo block
   nested until `RecursionError`, which `_edit_launch`'s "unreadable" tuple
   didn't include — the installer crashed instead of skipping the menu edit.
   Fix: nesting past 64 levels raises `ValueError`, and `RecursionError` is
   classified as unreadable in `_edit_launch`. The unpacker's own
   byte-for-byte round-trip refusal was already in place. Guarded by
   `TestAppInfoDepth` (normal nesting still round-trips).

3. **fovwatch could write memory of a game it didn't launch.**
   `find_game_pid` fell back to *any* same-named process. If the player had a
   copy of the game already running before launching through DeckOps,
   fovwatch attached to that copy and "helpfully" rewrote its FOV/FPS dvars.
   Fix: a non-descendant is now accepted only when it started *after*
   fovwatch itself (start-time ordering from `/proc/<pid>/stat` field 22) —
   that still covers Proton reparenting the real game away from fovwatch's
   subtree, while a pre-existing copy is ignored. The watch loop also
   re-checks periodically and switches to the real descendant if it appears.
   Guarded by `TestFindGamePid` (this path previously had no direct tests).

4. **Settings player-name field had no accessible name.**
   The Configure screen's name `QLineEdit` relied on placeholder text only;
   its setup-screen twin already had `setAccessibleName("Player name")`. An
   offscreen audit that walks all 8 screens flagging unnamed interactive
   widgets found exactly this one. Fixed, and the audit now reports no issues
   on any screen. Guarded by `TestConfigureAccessibleName`.

5. **Redirect-following downloads were not pinned to https-only.**
   `run_remote_script` in `launcher.sh` downloads a script with `curl -fsSL`
   and then executes it with bash; without `--proto`/`--proto-redir`, a
   redirect to plain http would downgrade that fetch. The same gap existed on
   the per-file update download and the installer's music download — while
   neighbouring curl sites in the same scripts already pin
   `--proto '=https'`. All three now pin https-only, matching house style.
   Guarded by `TestCurlHttpsOnly`.

6. **`_copy_log_to_clipboard` could claim a copy that never happened.**
   With no running QApplication and no `wl-copy`/`xclip` helper accepting the
   text, the status line still announced success. (The common path — Qt
   clipboard set first — was already honest; `depot_downgrade.copy_to_clipboard`
   itself correctly returns a bool and kills hung helpers.) Fix: track the
   helper result and report failure when neither path took the text. Guarded
   by `TestCopyLogClipboard`.

## Verified clean (no change needed)

- **Command execution:** no `shell=True`, `os.system`, `eval`, or `pickle` in
  production code; subprocess sites use argument lists. Player-name sinks
  (`bash_name_arg`, config writers) escape/strip correctly; name is cleaned on
  save and on read.
- **Extraction:** GNU tar probe (`--no-same-owner --no-same-permissions`)
  rejected `../`, absolute, and symlink-escape members; the Python paths
  validate members before writing and refuse non-round-tripping appinfo.
  A hand-crafted zip whose header lies about uncompressed size raised
  `BadZipFile` (CRC) with 0 bytes written in the probe.
- **Threads:** every `threading.Thread` site inventoried; all daemonized,
  and the known hazards (spawn-failure slot release, lambda→signal hops) are
  handled.
- **Destructive dialogs:** reset/uninstall confirmations default to No.
  Yes-defaults remain only on reversible, additive actions (apply update,
  re-add shortcut, add DLC) — reviewed, accepted.
- **Logging:** redaction covers homes/uids/serials/`-username`; old-log
  scrubbing is atomic. ~277 broad `except Exception` sites were inventoried;
  the risky classes (silent data loss, false success) were fixed in earlier
  sweeps and re-checked.
- **Shell:** ShellCheck's `A && B || C` warnings in `deckops_uninstall.sh` /
  `lan_server.sh` are benign — the handlers are bare `printf`s that cannot
  realistically return nonzero. Unquoted `$DECKOPS_MENU_ARGS` /
  `$CLIENT_ARGS` are intentional word-splitting of args the scripts assemble
  themselves. `main.py`'s pre-Qt error dialog already falls back
  zenity → kdialog → notify-send on failure.

## Known limitations / carry-forwards

- **No extracted-size caps.** No extraction path caps total extracted bytes
  or member count (zip-bomb class). Existing mitigations: 15 GB free-space
  preflight, GitHub sha256 asset digests, blob-SHA verification of update
  files, member-name validation. Per-client size caps are worth adding as
  design work, but wrong caps would break legitimate installs, so this sweep
  did not guess at them.
- **Border contrast.** `C_LINE` borders measure 1.96–2.12:1 against their
  surfaces, below the 3:1 non-text guideline. They are dividers; fields and
  buttons are delineated by fill, label, and focus ring (3 px, strong), so
  no user task depends on the border alone. Flagged for future theme work.
  The stable-branch accent badge sits at 4.49:1 — at the 4.5:1 small-text
  threshold within rounding.
- **Supply chain (carried from prior sweeps):** updates rely on GitHub/HTTPS
  plus commit pinning; there is still no independent signature/TUF trust
  root, no dependency lockfile/SBOM, and PyQt installs are unpinned.
- **No on-device validation** was possible in the sandbox (see above);
  controller feel, Proton launches, and Steam Deck rendering remain
  unverified by this sweep.

## Verification

- Full suite (offscreen stub env): **1077 passed, 1 skipped, 311 subtests**
  (baseline 1060 passed; +17 new tests in `tests/test_sweep13_full_pass.py`).
- `ruff check .` clean; `bash -n` clean on all `.sh`; `git diff --check`
  clean; no `deckops.json` created at the repo root during the run.
- Live UI audit (offscreen, all 8 screens): no unnamed interactive widgets,
  no sub-40 px labeled buttons.
