# DeckOps Evaluation — 2026-12-15

Comprehensive evaluation of the DeckOps Nightly app: functionality, user experience,
interface design, security, performance, accessibility, and reliability.

- **Branch:** `arena/bc1776ca-deckops-nightly` (from `f4cfd5c`)
- **Evaluated tree:** `f4cfd5c` + polish commit `0bae506`
- **Method:** source audit of all 48 modules, full test-suite run, offscreen UI
  render of all 8 screens at the Steam Deck's 1280×800, scripted controller
  (D-pad/A/B) navigation walks, WCAG contrast measurement, live widget-introspection
  audit, plus current web research (WCAG 2.2, OWASP Desktop 2025, Qt accessibility
  guidance, Steam Deck compat docs, update-signing practice).
- **Environment note:** no root and no display in this sandbox, so Qt system
  libraries were unavailable; verification used Qt stub libraries with
  `QT_QPA_PLATFORM=offscreen`. All logic, layout, and input-path tests run fully;
  nothing was validated on physical Steam Deck hardware (see Open items).

---

## Executive summary

DeckOps is in strong shape. It is a **controller-first, dark-themed installer/manager**
for CoD mod clients on Steam Deck–class devices, and the evaluation found a
**well-engineered core**: atomic staged updates with rollback, digest-verified
downloads, commit-pinned installs with a blob-sha verifier, redacted logging,
crash capture, a dense but disciplined ~1,062-test suite, and a UI whose widget
coverage (accessible names, ≥40 px targets, focus rings, screen readers' labels)
is ahead of most desktop software.

**Nothing blocking was found.** The pass produced five polish fixes (committed as
`0bae506`) — most notably a WCAG contrast failure on every input border and a
missing window/taskbar icon identity — and a short list of prioritized open items,
chief among them **signed update metadata (TUF-style)** and **on-device validation**.

| Area | Verdict |
|---|---|
| Functionality | Solid. All screens, flows, and controller paths verified working; scan-failure and error states are handled with retry, not dead ends. |
| User experience | Above average. Clear step checklist, plain-language results, danger-zone double-confirm, sensible defaults, honest status copy. |
| Interface design | Cohesive and legible; 1280×800 screenshots show clean hierarchy. Two defects fixed this pass (border contrast, window icon). |
| Accessibility | Good for a game-adjacent tool: named widgets, big targets, visible focus, screen-reader names on 49 widgets. Two unnamed bars fixed; screen-reader *event* emission still unverified. |
| Security | Strong baseline (digest-verified downloads, atomic rollback, HTTPS-pinned scripts, redaction). Main gap: updates are integrity-checked but **not signed**; no SBOM/lockfile. |
| Performance | Excellent. 0.241 s cold start (offscreen), non-blocking UI, all network I/O on worker threads. |
| Reliability | Strong: staged commit/rollback, update locks, journal recovery, resume-safe downloads, crash hook + faulthandler. |
| Documentation | Good; 3 pieces of user-visible drift found and fixed this pass. |

---

## What is already strong

**Safety architecture.** `update_manifest.py` stages updates beside the install,
commits with `_replace_file`, and rolls back from a durable journal on failure
(`recover_update`). `net.py` verifies `algo:hex` digests, resumes through validator
metadata, and stages downloads as `.part`. Installs are pinned to a commit SHA with
a blob-sha verifier. `upgrade_desktop_entries` rewrites only exact old Exec lines,
atomically, and leaves player-edited icons alone.

**Input model.** D-pad moves focus, A activates, B goes back — implemented once in
`ui_constants._ControllerNav` and installed app-wide. Scripted walks across all 8
screens found **no stuck or lost focus**, no crashes on A/B/Return, and correct
edge-case semantics (back blocked while install/update runs; Music button in the
status bar is an intentional focus stop that wraps back into the screen).

**Widget-level polish.** Every interactive widget has an accessible name
(49 audited), every button ≥ 40 px tall (deck-appropriate; WCAG 2.2 minimum is
24 px), every screen exposes a `focus_target`, and the theme provides a 3 px white
focus ring at ~15:1 contrast against cards.

**Honest UX copy.** Danger zone requires two separate confirmations with explicit
consequences; scan failures offer "Scan Again" instead of a dead end; update
results say what to do per game; the footer reports device/source/player context.

**Performance.** Measured cold start 0.241 s total (Qt import 0.032 s, shell build
0.142 s); startup update check, scans, downloads and installs all run on
`threading.Thread` workers — no network or disk work on the GUI thread.

---

## Findings and fixes applied this pass (commit `0bae506`)

### 1. Interface: input borders failed WCAG non-text contrast — fixed
`C_LINE #59574F` (used at 19 sites: input borders, checkbox/slider outlines,
panel edges, dividers, progress-bar frames) measured **2.12:1 / 2.40:1 / 1.96:1**
against the app's three surfaces — below the 3:1 floor of WCAG 2.2 SC 1.4.11 for
UI component boundaries. Changed to **`#78756A` → 3.77 / 3.33 / 3.07:1**, keeping
the muted warm-gray character. Re-rendered Settings and Select Games at 1280×800:
boundaries now read clearly without becoming harsh. (`test_setup_ui.py:136`
references the constant, so it followed automatically.)

### 2. Functionality/identity: window had no icon and no desktop-file identity — fixed
No `setWindowIcon`, `setDesktopFileName`, or `setApplicationName` existed anywhere
in `src/`, so the running window resolved in the taskbar/alt-tab as the venv's
`python` with a generic icon; only the installed `.desktop`'s `Icon=` field carried
branding. `ui_qt.run()` now sets all three (name = basename of
`identity.DESKTOP_FILE` without `.desktop`, matching the installed entry so Wayland
compositors pair window ↔ launcher), guarded so a missing asset degrades to a log
warning rather than a startup failure. Verified: `applicationName=deckops-nightly`,
`desktopFileName=deckops-nightly`, window icon resolves to the 256×256 asset.

### 3. Accessibility: two progress bars were unnamed — fixed
The Bootstrap "Opening DeckOps…" bar (`ui_qt.py`) and the Setup game-scan bar
(`ui_install.py`) had no `accessibleName`, so a screen reader would announce them
as bare "progress bar". Named "Opening progress" and "Game scan progress". The
other three bars already carried names ("Installation progress", "Setup progress",
"Game update progress").

### 4. Documentation drift — fixed
README referenced the retired **My Games** screen twice (it is now **Game Library**)
and a button as **Re-apply Layout** that actually reads **Re-apply Controller
Layout**. The repo's own tests already assert the old name is gone from the UI —
the README had been missed.

### 5. Bootstrap `.desktop` curl not HTTPS-pinned — fixed (repo side)
The published launcher file's first-run `curl -fsSL …` lacked the
`--proto=https --proto-redir=https` pins that `launcher.sh`/`install.sh` already
carry (defense-in-depth against odd proxy/redirect behavior). Added, and
`TestCurlHttpsOnly` now covers `DeckOps-Nightly.desktop` so it cannot regress.

> **Pending (sandbox network limit):** release asset `v1` could not be re-uploaded
> from this environment (`uploads.github.com` is not reachable here). The repo file
> is committed; to complete the AGENTS.md sync run:
> ```
> gh release upload v1 DeckOps-Nightly.desktop -R smeltzzz/DeckOps-Nightly --clobber
> gh release edit v1 -R smeltzzz/DeckOps-Nightly --notes-file <notes-with-https-bullet>
> ```
> (prepared notes at `/tmp/release-notes-v1.md` on the eval machine, or add the
> bullet "HTTPS pinned. The first-run download now refuses anything but HTTPS,
> including redirects." to the existing What's-new list).

---

## Open items (prioritized, not addressed this pass)

**P1 — Signed update metadata (security, carry-forward).** Downloads are
digest-verified and atomically committed, but the manifest and payload are
authenticated only by TLS + GitHub. OWASP Desktop 2025 (A08) flags exactly this:
*"auto-update mechanism with no signature check."* Industry practice is TUF-style
signed metadata (root/targets/snapshot/timestamp defeating rollback, freeze, and
mix-and-match attacks; see The Update Framework and Sigstore). PyPI itself ships no
TUF (PEP 458 remains unimplemented; PEP 740 attestations shipped 2024-07), so the
PyQt6 dependency is also unpinned — **add a lockfile/SBOM and pin versions**.

**P2 — On-device Steam Deck validation (carry-forward).** All UI verification here
was offscreen at 1280×800. Untested on hardware: real gamepad events, fonts at
device DPI, touch, sleep/inhibit behavior during long installs, and Steam's own
dialogs. Steam Deck compat rules (text ≥ 9 px tall at 30 cm; controller-navigable
launchers) are met by inspection (11–12 pt ≈ 15 px, D-pad nav verified) but should
be confirmed on a Deck.

**P3 — Extract/download size caps (carry-forward).** `extract_verified_archive`
verifies per-entry sizes against the manifest but no absolute cap on archive or
extracted totals; a hostile or corrupted large manifest could still exhaust disk.
Add global byte caps consistent with expected archive sizes.

**P4 — Accessibility depth.** Widget names are complete, but Qt accessibility
*event emission* (`QAccessible::updateAccessibility`) for dynamic content (status
line, progress, scan results) is unverified — NVDA/Orca users may not hear live
updates. Also: `C_ACCENT` on the Stable channel (`#01AD10`-class green, 4.49:1 on
white) is marginal for small text; and the bundled fonts lack ←→⏳⚠✓✗ glyphs
(verified: display paths never use them — the `MARK_*` plain-word convention works
— but any future reintroduction would tofu).

**P5 — Music archive has no checksum.** `background.mp3` downloads over pinned
HTTPS with `.part` staging and stall limits, but unlike the app payloads it has no
expected digest. Low risk (non-executable), trivial to add.

**P6 — X11 window matching.** The icon fix covers visual identity; exact
WM_CLASS ↔ `.desktop` pairing on X11 (e.g., KDE taskmanager grouping) would need
`StartupWMClass` added to the generated entry — minor, verify on-device (P2).

**P7 — Test environment.** 16 tests skip here purely for environment reasons
(14 need PyQt5, 1 Windows-only, 1 PyQt5-in-sweep8). CI on Linux + one Windows job
would run them; this is process, not app, and was de-prioritized per evaluation
scope.

---

## Verification evidence

| Check | Result |
|---|---|
| `ruff check .` (E9,F,B; 120 cols) | All checks passed |
| Full suite (`pytest -q`) | **1062 passed, 16 skipped (env-only), 306 subtests, ~44 s** |
| `bash -n` on all shipped shell scripts | OK (`shellcheck` unavailable in sandbox) |
| `git diff --check` | Clean |
| Controller walks (D-pad/A/B/Return, all 8 screens) | No stuck focus, no crashes, correct back-button semantics |
| Widget introspection | 0 unnamed interactive widgets, 0 sub-40 px buttons, all screens have `focus_target` |
| Contrast table (WCAG) | Text 14–17:1; focus ring 15:1; borders now ≥3.07:1 (was 1.96) |
| Glyph coverage of bundled fonts vs UI strings | All display strings safe (fonts lack ←→⏳⚠✓✗ but UI never renders them) |
| Screenshots at 1280×800 (8 screens, offscreen) | Layout, hierarchy, focus rings, and status chrome render correctly |
| Startup timing (offscreen) | 0.241 s total (Qt 0.032 s, shell 0.142 s) |
| Network calls audited | All on worker threads; startup check has 8 s timeout |
| Identity/launcher pairing | `applicationName`/`desktopFileName` = `deckops-nightly`; window icon = bundled 256×256 asset |

**Limitations of this pass:** no physical Steam Deck, no screen-reader
(NVDA/Orca) run, no live network/install end-to-end, no memory-leak soak, and
`shellcheck` unavailable (bash parse-level checks only). The PyQt5 fallback and
Windows-specific paths were reviewed statically; their 15 tests skip in this
environment.

---

## Sources consulted

- W3C WCAG 2.2 Recommendation (2023-10-05) — SC 1.4.11 (3:1 non-text), 2.4.11/2.4.13
  focus, 2.5.8 target size; EN 301 549 applies WCAG to desktop software.
- OWASP Desktop Application Top 10 (2025) — DA7 comms, DA8 crypto/code-signing,
  DA10 logging; OWASP Top 10 2025 A03 supply chain, A08 integrity ("auto-update
  mechanism with no signature check").
- Qt accessibility guidance (doc.qt.io QAccessible; keepassxc#13767 verified with
  NVDA) — explicit `accessibleName`, name icon-only controls, emit
  `QAccessible::updateAccessibility` for dynamic content.
- Steamworks Steam Deck compatibility docs — ≥9 px text at 30 cm (recommend 12 px),
  controller-navigable launchers; DeckOps meets both by inspection.
- The Update Framework (TUF spec 1.0.36), Sigstore, SLSA/in-toto — recommended
  shape for signed DeckOps updates; OpenSSF on software provenance; PyPI has no TUF
  (PEP 458 unimplemented; PEP 740 attestations live since 2024-07).
- bugnet.io "Game UI Too Small on Steam Deck" (2026-06-17) — 1280×800 reference
  scaling for legibility review (method used for screenshot pass).
