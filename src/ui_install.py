"""
ui_install.py — Install pipeline screens for DeckOps

Screens: SetupScreen (Select Games, which also runs the first-run game scan
inline), InstallScreen.
Extracted from ui_qt.py — all hardcoded stack indices replaced with named lookups.
"""
from i18n import tr, ntr

import html, os, threading, time

from qt import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QScrollArea, QLayout,
    QLabel, QCheckBox, QProgressBar,
    QPlainTextEdit, QFileDialog, QMessageBox,
)
from qt import Qt, QTimer, QStorageInfo, QUrl

from detect_games import find_steam_root, find_all_games
import config as cfg
import inhibit
from net import DownloadError, NetworkOperation, network_operation

from ui_constants import (
    C_BG, C_CARD, C_SURFACE, C_LINE, C_TEXT, C_IW, C_TREY, C_DIM, C_DARK_BTN, C_ACCENT, C_FOCUS,
    font, _btn, _button_style, _lbl, _header_bar, _log_to_file, _log_html, _copy_log_to_clipboard, _Sigs,
    ALL_GAMES, KEY_CLIENT, KEY_MODE_LABEL,
    _active_keys, _active_client,
    _show_preflight,
    go_to, get_screen,
    FONT_BODY, FONT_ACTION, BTN_MIN_H, LABELS,
    _no_focus_scroll, _scroll_area, _chain_focus, _focus_first, _announce, _announce_progress,
    _plain_marks, _a11y_id,
)
# _BaseInstallScreen has its own _mark(key, status) for result rows
from ui_constants import _mark as _mark_html

_SELECTABLE = Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard


def _reduce_motion():
    getter = getattr(cfg, "get_reduce_motion", None)
    try:
        return bool(getter()) if getter else False
    except Exception:
        return False


def _plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


# ── SetupScreen ───────────────────────────────────────────────────────────────
class SetupScreen(QWidget):
    """
    Unified game selection. Shows Steam and non-Steam games in one list.

    On first run it also runs the game scan itself, with an inline scanning
    state (busy bar, scan errors, Scan Again), so device setup leads straight
    here instead of through a separate results screen. SetupFlowScreen sets
    _scan_pending before opening it; ManagementScreen._add_games fills the
    lists itself and sets _from_manage.
    """
    _INTRO = "Choose games and modes. DeckOps creates their Proton prefixes."

    def __init__(self, stack):
        super().__init__(); self.stack=stack; self.screen_name = "SetupScreen"
        self.steam_installed={}; self.own_installed={}; self.steam_root=""
        self._from_manage = False  # set by ManagementScreen._add_games on entry
        self._scan_pending = False  # set by SetupFlowScreen._finish: scan on show
        self._scanning = False; self._scan_error = False; self._merged = {}
        self._checks={}
        self._choices = {}  # key -> explicit choice, including choices across Back and folder scans
        self._extra_choices = {}
        self._extra_paths = []
        self._folder_found = {}
        self._iw4x_dlc_cb = None; self._iw4x_dlc_present = False
        self._lan_cb = None
        self._focus_list = []   # list widgets in visual order, for the D-pad chain

        lay = QVBoxLayout(self); lay.setContentsMargins(0,0,0,0); lay.setSpacing(0)

        lay.addWidget(_header_bar("Select Games")[0])

        # ── Content area ───────────────────────────────────────────────
        content = QWidget()
        clay = QVBoxLayout(content); clay.setContentsMargins(16,10,16,12); clay.setSpacing(6)
        # Intro and the select buttons share one row so the list keeps its height at 800x500
        selrow = QHBoxLayout(); selrow.setSpacing(8)
        intro_col = QVBoxLayout(); intro_col.setSpacing(2)
        self.intro = _lbl(tr(self._INTRO), FONT_BODY, C_DIM, align=Qt.AlignmentFlag.AlignLeft)
        intro_col.addWidget(self.intro)
        # Only while the list can actually scroll (a static hint was wrong when it couldn't)
        self.scroll_hint = _lbl(tr("Scroll for more games"), FONT_BODY, C_DIM,
                                align=Qt.AlignmentFlag.AlignLeft, wrap=False)
        self.scroll_hint.setVisible(False)
        intro_col.addWidget(self.scroll_hint)
        selrow.addLayout(intro_col, 1)
        self._select_btns = []
        for _txt, _on in (("Select All", True), ("Select None", False)):
            _b = _btn(tr(_txt), C_DARK_BTN, size=FONT_ACTION, h=BTN_MIN_H)
            _b.setMinimumWidth(max(120, _b.sizeHint().width()))
            _b.clicked.connect(lambda _c, v=_on: self._set_all(v))
            selrow.addWidget(_b)
            self._select_btns.append(_b)
        self.sel_all, self.sel_none = self._select_btns
        clay.addLayout(selrow)

        # Inline scan state (first run): status, busy bar, Scan Again
        self.scan_box = QWidget()
        sb = QVBoxLayout(self.scan_box); sb.setContentsMargins(0, 4, 0, 4); sb.setSpacing(8)
        self.scan_status = _lbl("", 13, C_DIM, align=Qt.AlignmentFlag.AlignLeft)
        sb.addWidget(self.scan_status)
        self.scan_bar = QProgressBar()
        if _reduce_motion():
            self.scan_bar.setRange(0, 100); self.scan_bar.setValue(50)
        else:
            self.scan_bar.setRange(0, 0)
        self.scan_bar.setTextVisible(False); self.scan_bar.setFixedHeight(12)
        self.scan_bar.setAccessibleName(tr("Game scan progress"))
        sb.addWidget(self.scan_bar)
        self.rescan_btn = _btn(tr("Scan Again"), C_DARK_BTN, size=FONT_ACTION, h=BTN_MIN_H)
        self.rescan_btn.clicked.connect(self._start_scan)
        rr = QHBoxLayout(); rr.addWidget(self.rescan_btn); rr.addStretch(); sb.addLayout(rr)
        sb.addStretch(1)        # keeps the scan state at the top while the list is hidden
        self.scan_box.setVisible(False)
        clay.addWidget(self.scan_box)

        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        _no_focus_scroll(scroll)
        scroll.verticalScrollBar().rangeChanged.connect(
            lambda _lo, hi: self.scroll_hint.setVisible(hi > 0 and not scroll.isHidden()))
        # One fluid column: the mode labels never compete with fixed-width badges.
        # Extras live in the same scroll area, leaving navigation visible at 800x500.
        self._lw = QWidget(); self._list = QVBoxLayout(self._lw)
        self._list.setContentsMargins(0,0,4,0); self._list.setSpacing(6)
        # QScrollArea otherwise forces this widget down to the viewport height,
        # compressing every game row below its minimum height under the app QSS.
        self._list.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self._list.addWidget(_lbl(tr("INFINITY WARD / SLEDGEHAMMER · TREYARCH"), FONT_BODY, C_DIM,
                                  bold=True, align=Qt.AlignmentFlag.AlignLeft))
        self._extras = QWidget(); ex = QVBoxLayout(self._extras)
        ex.setContentsMargins(0,4,0,0); ex.setSpacing(6)
        ex.addWidget(_lbl(tr("OPTIONAL EXTRAS"), FONT_BODY, C_DIM, bold=True,
                          align=Qt.AlignmentFlag.AlignLeft))
        self._tiles = QVBoxLayout(); self._tiles.setSpacing(6); ex.addLayout(self._tiles)
        self._list.addWidget(self._extras)
        self._list.addStretch()
        scroll.setWidget(self._lw); self.scroll = scroll
        clay.addWidget(scroll, stretch=1)

        self.warning = _lbl("", FONT_BODY, C_TREY, align=Qt.AlignmentFlag.AlignLeft)
        self.warning.setVisible(False); clay.addWidget(self.warning)
        brow = QHBoxLayout(); brow.setSpacing(6)
        back = _btn(LABELS["back"], C_DARK_BTN, size=FONT_ACTION, h=BTN_MIN_H)
        self.back = back
        back.clicked.connect(self._go_back)
        self._folder_btn = _btn(tr("Choose Folder"), C_DARK_BTN, size=FONT_ACTION, h=BTN_MIN_H)
        self._folder_btn.clicked.connect(self._pick_folder)
        self.inst_btn = _btn(tr("Review and install"), C_IW, size=FONT_ACTION, h=BTN_MIN_H)
        self.inst_btn.clicked.connect(self._go_install)
        brow.addWidget(back); brow.addWidget(self._folder_btn)
        brow.addWidget(self.inst_btn, stretch=1); clay.addLayout(brow)
        lay.addWidget(content, stretch=1)
        self._chain()

    def reset_state(self):
        """Forget everything chosen or found this session (after Reset Config): the folder
        scans and ticks of the old setup must not reappear in the next one."""
        self.steam_installed = {}; self.own_installed = {}
        self._choices = {}; self._extra_choices = {}
        self._extra_paths = []; self._folder_found = {}

    def showEvent(self, e):
        super().showEvent(e)
        if e.spontaneous():     # window restored: keep the user's ticks
            return
        self.warning.setVisible(False)
        if self._scan_pending:
            self._scan_pending = False
            self._start_scan()
            return
        if not self._scanning:
            self._build()
        import preflight
        preflight.start_online_probe()      # cached before Install, so the check can't stall the UI

    # ── Controller protocol (see ui_constants) ─────────────────────────
    def focus_target(self):
        for w in (self.inst_btn, self.rescan_btn, self._folder_btn, self.back):
            if w.isVisible() and w.isEnabled():
                return w
        return None

    def back_action(self):
        self._go_back()

    def escape_allowed(self):
        return not self._scanning

    def _chain(self):
        """D-pad / Tab order: selection buttons, the list top to bottom, then the footer."""
        _chain_focus([self.rescan_btn, self.sel_all, self.sel_none, *self._focus_list,
                      self.back, self._folder_btn, self.inst_btn])

    def _go_back(self):
        if self._from_manage:
            target = "ManagementScreen"
        else:
            target = "SetupFlowScreen" if cfg.is_first_run() else "ManagementScreen"
        go_to(self.stack, target)

    # ── First-run game scan (inline) ───────────────────────────────────
    def _set_list_visible(self, on):
        self.scroll.setVisible(on)
        for b in self._select_btns:
            b.setVisible(on)
        if not on:
            self.scroll_hint.setVisible(False)
        else:
            self.scroll_hint.setVisible(self.scroll.verticalScrollBar().maximum() > 0)

    def _start_scan(self):
        if self._scanning:
            return
        self._scanning = True
        self._scan_error = False
        # A failed rescan must not hand the previous scan's games on. Games added
        # with Choose Folder are kept: this scan doesn't know their folders.
        self.steam_installed = {}
        self.own_installed = dict(self._folder_found or {})
        self._merged = {}
        self.intro.setText(self._INTRO)
        self.intro.setStyleSheet(f"color:{C_DIM};background:transparent;")
        self.scan_status.setText(tr("Scanning for Steam and games..."))
        self.scan_status.setStyleSheet(f"color:{C_DIM};background:transparent;")
        self.scan_bar.setVisible(True); self.rescan_btn.setVisible(False)
        self.scan_box.setVisible(True)
        self._set_list_visible(False)
        self.inst_btn.setEnabled(False); self._folder_btn.setEnabled(False)
        self._game_scan_sigs = _Sigs()
        self._game_scan_sigs.done.connect(self._on_scanned)
        try:
            threading.Thread(target=self._do_scan, daemon=True).start()
        except Exception as ex:
            _log_to_file(f"[SetupScreen] scan could not start: {ex}")
            self._scan_error = True
            self._game_scan_sigs.done.emit(bool(self.steam_root))

    def _do_scan(self):
        root, merged = "", {}
        self._scan_error = False
        try:
            root = find_steam_root() or ""
            if root: merged = find_all_games(root)
        except Exception as ex:
            self._scan_error = True
            _log_to_file(f"[SetupScreen] scan failed: {ex}")
        self.steam_root, self._merged = root, merged
        self._game_scan_sigs.done.emit(bool(root))

    @staticmethod
    def _found_text(installed):
        games = len({gd["base"] for gd in ALL_GAMES
                     if any(k in installed for k in _active_keys(gd))})
        active = {k for gd in ALL_GAMES for k in _active_keys(gd)}
        modes = [k for k in installed if k in active]
        if "iw5mp" in modes and "iw5mp_ds" in modes:
            modes.remove("iw5mp_ds")        # one row: the server is covered by MP
        game_text = ntr("scan.games.one", "scan.games.other", games)
        mode_text = ntr("scan.modes.one", "scan.modes.other", len(modes))
        return tr("scan.found_summary", p0=game_text, p1=mode_text)

    def _scan_problem(self, text, folder):
        self.intro.setText(tr(self._INTRO))
        self.intro.setStyleSheet(f"color:{C_DIM};background:transparent;")
        self.scan_status.setText(text)
        self.scan_status.setStyleSheet(f"color:{C_TREY};background:transparent;")
        self.scan_box.setVisible(True); self.scan_bar.setVisible(False)
        self.rescan_btn.setVisible(True)
        self._folder_btn.setEnabled(folder)
        self.inst_btn.setEnabled(bool(self.steam_installed or self.own_installed))

    def _on_scanned(self, steam_found):
        self._scanning = False
        self.scan_bar.setVisible(False)
        self._set_list_visible(True)
        self._folder_btn.setEnabled(True); self.inst_btn.setEnabled(True)
        if self._scan_error:
            self._scan_problem(
                tr("Game scan couldn't finish. Try again, or choose a game folder manually.")
                if self.steam_root else
                tr("Game scan couldn't finish. Try again after opening Steam once."),
                folder=bool(self.steam_root))
        elif not steam_found:
            self._scan_problem(tr("Steam not found. Install Steam and open it once, then scan again."),
                               folder=False)
        else:
            merged = self._merged or {}
            steam = {k: v for k, v in merged.items() if v.get("source") != "own"}
            own = {k: v for k, v in merged.items() if v.get("source") == "own"}
            if cfg.is_lcd():
                lcd_allowed = set()
                for g in ALL_GAMES:
                    lcd_allowed.update(g.get("lcd_keys", g["keys"]))
                steam = {k: v for k, v in steam.items() if k in lcd_allowed}
                own = {k: v for k, v in own.items() if k in lcd_allowed}
            # Keep the games the user added with Choose Folder (Scan Again used to drop them)
            folder_found = {k: v for k, v in (self._folder_found or {}).items() if k not in steam}
            self.steam_installed = steam
            self.own_installed = {**own, **folder_found}
            installed = {**self.steam_installed, **self.own_installed}
            if not installed:
                self._scan_problem(tr("No supported games found. If your games are in a custom "
                                      "folder, use Choose Folder."), folder=True)
            else:
                self.scan_box.setVisible(False)
                self.intro.setText(tr("{p0} {p1}", p0=self._found_text(installed),
                                      p1=tr(self._INTRO)))
                self.intro.setStyleSheet(f"color:{C_TEXT};background:transparent;")
        self._build()
        _focus_first([self.inst_btn, self.rescan_btn, self._folder_btn, self.back])

    def _set_all(self, on):
        """Only touches rows the user could tick anyway."""
        for cb, _gd, _src in self._checks.values():
            if cb.isEnabled():
                cb.setChecked(on)

    def _add_row(self, gd, widget):
        self._list.insertWidget(self._list.indexOf(self._extras), widget)

    @staticmethod
    def _mode_name(key):
        return {"MP": "Multiplayer", "SP": "Singleplayer", "S/Z": "Solo / Zombies",
                "ZM": "Zombies", "DS": "Dedicated Server"}.get(KEY_MODE_LABEL.get(key), key)

    def _build(self):
        while self._list.indexOf(self._extras) > 1:
            item = self._list.takeAt(1)
            if item.widget(): item.widget().deleteLater()
        self._checks.clear()
        self._iw4x_dlc_cb = None; self._iw4x_dlc_present = False
        self._lan_cb = None
        self._focus_list = []

        all_installed = {**self.steam_installed, **self.own_installed}

        for gd in ALL_GAMES:
            keys = _active_keys(gd)
            if not keys: continue
            ik = [k for k in keys if k in all_installed]
            if "iw5mp" in ik and "iw5mp_ds" in ik:
                ik = [k for k in ik if k != "iw5mp_ds"]
                keys = [k for k in keys if k != "iw5mp_ds"]
            if not ik:
                _iw5_keys = {"iw5mp", "iw5mp_ds"}
                if _iw5_keys.intersection(keys) and not _iw5_keys.intersection(all_installed):
                    self._add_mw3_free_row(gd)
                    continue
            # Games that aren't found still show, greyed out, so users know DeckOps supports them

            color = C_IW if gd["dev"] == "iw" else C_TREY

            cw = QWidget(); cw.setObjectName("gameRow")
            cw.setStyleSheet(f"#gameRow{{background:{C_CARD};border-radius:6px;}}")
            outer = QVBoxLayout(cw); outer.setContentsMargins(10, 6, 10, 6); outer.setSpacing(3)
            row_has_own = any(k in self.own_installed and k not in self.steam_installed for k in ik)
            row_has_steam = any(k in self.steam_installed for k in ik)
            source_text = ("Steam + Non-Steam" if row_has_own and row_has_steam else
                           "Non-Steam" if row_has_own else "Steam" if row_has_steam else "Not found")
            title = _lbl(gd["base"], 12, color if ik else C_DIM, bold=True,
                         align=Qt.AlignmentFlag.AlignLeft)
            title.setAccessibleName(gd["base"])
            outer.addWidget(title)
            outer.addWidget(_lbl(tr("{p0} · {p1}", p0=source_text, p1=_active_client(gd)), FONT_BODY, C_DIM,
                                 align=Qt.AlignmentFlag.AlignLeft))
            modes = QHBoxLayout(); modes.setSpacing(12)
            for key in keys:
                is_steam = key in self.steam_installed
                is_own = key in self.own_installed
                installed = is_steam or is_own
                source = "own" if is_own and not is_steam else "steam"
                mode = self._mode_name(key)
                # Already configured games stay listed so the library makes sense,
                # but they can no longer be ticked here: running setup twice would
                # overwrite a working install. Game Options -> Reinstall Game is the
                # deliberate way to set one up again.
                configured = installed and cfg.is_game_setup_for_source(key, source)
                cb = QCheckBox(f"{mode} · set up" if configured else mode)
                mode_source = "Steam" if is_steam else "Non-Steam" if is_own else "Not found"
                if configured:
                    cb.setAccessibleName(tr("{p0} · {p1} · Already set up", p0=gd['base'], p1=mode))
                    cb.setToolTip(tr("Already set up. Use Game Options > Reinstall Game "
                                  "to set this mode up again."))
                else:
                    cb.setAccessibleName(tr("{p0} · {p1} · {p2}", p0=gd['base'], p1=mode, p2=mode_source))
                    cb.setToolTip(cb.accessibleName())
                cb.setFont(font(FONT_ACTION))
                if configured:
                    # The theme does not tint disabled controls, so say it in colour too.
                    cb.setStyleSheet(f"QCheckBox{{color:{C_DIM};}}")
                cb.setChecked(installed and not configured and self._choices.get(key, True))
                cb.setEnabled(installed and not configured)
                if installed and not configured:
                    cb.toggled.connect(lambda checked, k=key: self._choices.__setitem__(k, checked))
                modes.addWidget(cb)
                self._focus_list.append(cb)
                self._checks[key] = (cb, gd, source)
            modes.addStretch()
            outer.addLayout(modes)
            self._add_row(gd, cw)

        # Controllers can't hover, and disabled rows can't take focus, so the
        # tooltip on a set-up mode is never seen: say it on screen once.
        if any(not cb.isEnabled() and cb.text().endswith("· set up") for cb, _g, _s in self._checks.values()):
            note = _lbl(tr("Modes marked \u201cset up\u201d are done. To set one up again, use "
                        "Game Options > Reinstall Game in the library."), FONT_BODY, C_DIM,
                        align=Qt.AlignmentFlag.AlignLeft)
            note.setObjectName("setUpNote")
            self._add_row(None, note)

        self._build_extras(all_installed)
        self._chain()

    def _build_extras(self, all_installed):
        """Optional add-ons, one tile each. Always shown so users know they exist: a tile greys out
        while its game is unticked or missing (with what to do); Select All never ticks them."""
        while self._tiles.count():
            w = self._tiles.takeAt(0).widget()
            if w: w.deleteLater()
        active = {k for g in ALL_GAMES for k in _active_keys(g)}
        shown = active & set(all_installed)

        def tile(title, note, checked=None, game=None, needs="", missing=""):
            """missing: why it can't be installed yet; the tile shows greyed and returns None."""
            w = QWidget(); w.setObjectName("tile"); w.setStyleSheet(f"#tile{{background:{C_CARD};border-radius:8px;}}")
            v = QVBoxLayout(w); v.setContentsMargins(12, 10, 12, 10); v.setSpacing(2)
            cb = None
            if checked is None and not missing:
                v.addWidget(_lbl(tr("{p0}: Already Installed", p0=title), 12, C_DIM, bold=True, align=Qt.AlignmentFlag.AlignLeft))
            else:
                cb = QCheckBox(title); cb.setFont(font(FONT_ACTION, True))
                self._focus_list.append(cb)
                cb.setChecked(self._extra_choices.get(title, bool(checked)) and not missing)
                if not missing:
                    cb.toggled.connect(lambda on, name=title: self._extra_choices.__setitem__(name, on))
                cb.setStyleSheet(f"QCheckBox{{color:{C_TEXT};background:transparent;}} "
                                 f"QCheckBox:disabled{{color:{C_DIM};}}")
                v.addWidget(cb)
            n = _lbl(tr("{p0} \u00b7 {p1}", p0=note, p1=missing) if missing else note,
                     FONT_BODY, C_DIM, align=Qt.AlignmentFlag.AlignLeft); v.addWidget(n)
            if missing:
                cb.setEnabled(False); self._tiles.addWidget(w)
                return None
            gcb = self._checks.get(game, (None,))[0]
            if cb and gcb:
                def sync(on): cb.setEnabled(on); n.setText(note if on else f"{note} \u00b7 {needs}")
                sync(gcb.isChecked()); gcb.toggled.connect(sync)
            self._tiles.addWidget(w)
            return cb

        # Offline Mode: one setting for every Plutonium game, so never greyed out
        from plutonium import GAME_META
        lan_note = ("Offline launcher, an Offline entry in each game's Steam launch menu, and "
                    "bot matches in WaW, BO1, BO2 and MW3 multiplayer.")
        if shown & set(GAME_META):
            self._lan_cb = tile("Plutonium Offline", lan_note, cfg.get_offline_mode())
        elif active & set(GAME_META):
            tile("Plutonium Offline", lan_note, missing="needs WaW, Black Ops, Black Ops II or MW3")
        if "iw4mp" not in shown and "iw4mp" in active:
            tile("IW4x DLC maps", "Free MW2 DLC maps, ~3 GB", missing="needs MW2 Multiplayer")
        elif "iw4mp" in shown:
            from iw4x import is_iw4x_dlc_installed
            idir = all_installed["iw4mp"].get("install_dir", "")
            self._iw4x_dlc_present = bool(idir) and is_iw4x_dlc_installed(idir)
            # An MW2 MP that is already set up can't be ticked here, so "tick it" was a dead end
            mw2 = self._checks.get("iw4mp", (None,))[0]
            needs = ("MW2 Multiplayer is already set up: to add the maps, set it up again via "
                     "Game Options > Reinstall Game" if mw2 is not None and not mw2.isEnabled()
                     else "tick MW2 Multiplayer")
            cb = (tile("IW4x DLC maps", "Free MW2 DLC maps") if self._iw4x_dlc_present else
                  tile("IW4x DLC maps", "Free MW2 DLC maps, ~3 GB, recommended", True, "iw4mp", needs))
            if cb: self._iw4x_dlc_cb = cb
        self._extras.setVisible(self._tiles.count() > 0)

    def _add_mw3_free_row(self, gd):
        cw = QWidget(); row = QHBoxLayout(cw)
        row.setContentsMargins(10, 6, 10, 6)
        row.addWidget(_lbl(tr("{p0} · Not found", p0=gd['base']), 11, C_DIM,
                           align=Qt.AlignmentFlag.AlignLeft), 1)
        btn = _btn(tr("Get Free MW3 Server"), C_DARK_BTN, size=FONT_ACTION, h=BTN_MIN_H)
        btn.clicked.connect(self._add_mw3_ds)
        row.addWidget(btn)
        self._focus_list.append(btn)
        self._add_row(gd, cw)

    def _add_mw3_ds(self):
        from depot_downgrade import open_steam_install
        open_steam_install(42750)
        QMessageBox.information(
            self, tr("MW3 Multiplayer"),
            tr("DeckOps is adding the free MW3 Dedicated Server to your Steam account. "
            "It includes the full multiplayer files.\n\n"
            "Let Steam finish the download, then close and reopen DeckOps. "
            "MW3 will show up as a detected game.")
        )

    @staticmethod
    def _removable_mounts():
        # SD cards / USB drives; username-agnostic so it works on Bazzite/CachyOS too
        out = set()
        for v in QStorageInfo.mountedVolumes():
            root = v.rootPath()
            if (v.isValid() and v.isReady() and not v.isReadOnly()
                    and root.startswith(("/run/media/", "/media/", "/mnt/"))):
                out.add(root)
        return sorted(out)

    def _pick_folder(self):
        home = os.path.expanduser("~")
        mounts = self._removable_mounts()
        dlg = QFileDialog(self, "Select your games folder", mounts[0] if len(mounts) == 1 else home)
        dlg.setFileMode(QFileDialog.FileMode.Directory)
        # Qt's own dialog honors custom sidebar entries; the KDE/portal one ignores them
        dlg.setOptions(QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontResolveSymlinks | QFileDialog.Option.DontUseNativeDialog)
        dlg.setSidebarUrls([QUrl.fromLocalFile(home)] + [QUrl.fromLocalFile(m) for m in mounts])
        screen = self.screen() or QApplication.primaryScreen()
        geometry = screen.availableGeometry() if screen else None
        if geometry is not None:
            width = max(320, min(1000, geometry.width() - 32))
            height = max(240, min(600, geometry.height() - 32))
            dlg.setMaximumSize(geometry.size())
        else:
            width, height = 800, 500
        dlg.resize(width, height)
        if not dlg.exec():
            return
        folder = dlg.selectedFiles()[0] if dlg.selectedFiles() else ""
        if not folder:
            return
        # Picking a folder again rescans it (it used to do nothing, silently)
        if folder not in self._extra_paths:
            self._extra_paths.append(folder)
        self._folder_btn.setEnabled(False); self.inst_btn.setEnabled(False)
        self.warning.setText(tr("Scanning {p0}...", p0=folder))
        self.warning.setStyleSheet(f"color:{C_DIM};background:transparent;")
        self.warning.setVisible(True)
        self._scan_sigs = _Sigs()
        self._scan_sigs.done.connect(self._on_folder_scanned)
        try:
            threading.Thread(target=self._do_folder_scan, daemon=True).start()
        except Exception as ex:
            _log_to_file(f"[SetupScreen] folder scan could not start: {ex}")
            self._scanned_own = None
            self._scan_sigs.done.emit(False)

    def _do_folder_scan(self):
        from detect_games import find_own_installed
        try:
            # Folders picked in earlier sessions too: their games must not vanish
            try:
                saved = cfg.get_extra_scan_paths()
            except Exception:
                saved = []
            found = find_own_installed(extra_paths=list(dict.fromkeys(saved + self._extra_paths)))
        except Exception as ex:
            _log_to_file(f"[SetupScreen] folder scan failed: {ex}")
            self._scanned_own = None        # keep what was found before
            self._scan_sigs.done.emit(False)
            return
        self._scanned_own = {k: v for k, v in found.items() if k not in self.steam_installed}
        self._scan_sigs.done.emit(True)

    def _remember_folders(self, own):
        """Save each picked folder that holds a found game: the Library's scan
        (find_all_games) only knows the default locations otherwise, and lost
        the games set up from here after setup."""
        for folder in self._extra_paths:
            root = os.path.normcase(os.path.realpath(folder)).rstrip(os.sep) + os.sep
            if any(os.path.normcase(os.path.realpath(g.get("install_dir") or "")).startswith(root)
                   for g in (own or {}).values() if isinstance(g, dict)):
                try:
                    cfg.add_extra_scan_path(folder)
                except Exception as ex:
                    _log_to_file(f"[SetupScreen] could not save scan folder {folder}: {ex}")

    def _on_folder_scanned(self, ok):
        if not ok or self._scanned_own is None:
            self._folder_btn.setEnabled(True); self.inst_btn.setEnabled(True)
            self.warning.setText(tr("Couldn't scan that folder. Your list is unchanged; try again."))
            self.warning.setStyleSheet(f"color:{C_TREY};background:transparent;")
            self.warning.setVisible(True)
            return
        own = self._scanned_own
        self._remember_folders(own)
        if cfg.is_lcd():
            lcd_allowed = set()
            for g in ALL_GAMES: lcd_allowed.update(g.get("lcd_keys", g["keys"]))
            own = {k: v for k, v in own.items() if k in lcd_allowed}
        added = len(set(own) - set(self.own_installed))
        self.own_installed = own
        self._folder_found = own  # rescans all saved folders; don't keep removed games
        self._folder_btn.setEnabled(True); self.inst_btn.setEnabled(True)
        if added:
            self.scan_box.setVisible(False)     # a scan problem shown above is resolved
        self._build()
        self.warning.setText(
            ntr("scan.new_games.one", "scan.new_games.other", added) if added
            else tr("scan.no_new_games"))
        self.warning.setStyleSheet(f"color:{C_IW if added else C_TREY};background:transparent;")
        self.warning.setVisible(True)

    def _preflight_ok(self, steam_selected, own_selected):
        """Disk space and power. Fast enough to run inline; never blocks the install."""
        import preflight
        rows = [(k, KEY_CLIENT.get(k, ""), g.get("install_dir", ""))
                for k, _gd, g in steam_selected]
        rows += [(k, KEY_CLIENT.get(k, ""), g.get("install_dir", ""))
                 for k, g in own_selected.items()]
        try:
            checks = preflight.check(
                rows,
                iw4x_dlc=bool(self._iw4x_dlc_cb and self._iw4x_dlc_cb.isEnabled() and self._iw4x_dlc_cb.isChecked()),
                downgrade_keys=[k for k, _gd, _g in steam_selected])  # own copies are already 32-bit
        except Exception as ex:
            _log_to_file(f"[SetupScreen] preflight failed: {ex}")
            QMessageBox.warning(self, tr("Preflight unavailable"),
                                tr("Could not check disk space and power. No games were changed. "
                                "Please retry before installing."))
            return False
        return _show_preflight(self, checks)

    def _review_install(self, steam_selected, own_selected):
        rows = [(key, gd, "Steam") for key, gd, _ in steam_selected]
        rows += [(key, gd, "Non-Steam") for key in own_selected for gd in ALL_GAMES
                 if key in _active_keys(gd)]
        msg = QMessageBox(self)
        msg.setWindowTitle(tr("Review installation"))
        msg.setTextFormat(Qt.TextFormat.RichText)
        games = "<br>".join(
            f"• {html.escape(gd['base'])} · {html.escape(self._mode_name(key))} "
            f"({source})" for key, gd, source in rows)
        extras = []
        if self._iw4x_dlc_cb and self._iw4x_dlc_cb.isEnabled() and self._iw4x_dlc_cb.isChecked():
            extras.append(tr("IW4x DLC maps (~3 GB)"))
        if self._lan_cb:
            extras.append("Plutonium Offline: " + ("on" if self._lan_cb.isChecked() else "off"))
        # The safety notes used to sit on a separate results screen before this one
        notes = ["On a handheld, plug it in. DeckOps keeps the device awake during the install.",
                 "Use a stable internet connection.",
                 "Keep the device somewhere it can cool down, not on a blanket."]
        if any(key in ("iw4sp", "iw5sp") for key, _gd, _g in steam_selected):
            notes.insert(0, "Do not play Special Ops in MW2 or MW3: the campaign clients do "
                            "not fix known remote-code-execution vulnerabilities there.")
        if any(key in ("iw5mp", "iw5mp_ds") for key, _gd, _g in steam_selected):
            notes.insert(0, "MW3 multiplayer needs older game files: the download can take a long "
                            "time and needs about the game's full size free on the drive.")
        msg.setText("<b>Set up these games and modes?</b><br><br>" + games +
                    ("<br><br><b>Options:</b> " + html.escape(", ".join(extras)) if extras else "") +
                    "<br><br><b>Before you continue:</b><br>" +
                    "<br>".join(f"• {html.escape(n)}" for n in notes) +
                    "<br><br>Downloads and game-file changes may take time. "
                    "You can return to selection without losing your choices.")
        start = msg.addButton(tr("Start Installation"), QMessageBox.ButtonRole.AcceptRole)
        back = msg.addButton(LABELS["back_to_selection"], QMessageBox.ButtonRole.RejectRole)
        getattr(msg, "setDefaultButton", lambda *_: None)(back)
        getattr(back, "setFocus", lambda *_: None)(Qt.FocusReason.OtherFocusReason)
        msg.exec()
        return msg.clickedButton() is start

    def _go_install(self):
        steam_selected = []
        own_selected = {}
        for key, (cb, gd, source) in self._checks.items():
            if not cb.isChecked(): continue
            # Belt and braces: a configured game must never reach the installer
            # from this screen, even if a stale tick survived a rebuild.
            if cfg.is_game_setup_for_source(key, source):
                continue
            if source == "own" and key in self.own_installed:
                own_selected[key] = self.own_installed[key]
            elif key in self.steam_installed:
                steam_selected.append((key, gd, self.steam_installed[key]))

        if not steam_selected and not own_selected:
            self.warning.setText(tr("Select at least one game to continue."))
            self.warning.setStyleSheet(f"color:{C_TREY};background:transparent;")
            self.warning.setVisible(True); return

        busy = inhibit.busy()
        if busy:
            self.warning.setText(tr("Wait for this to finish first: {p0}.", p0=str(busy).rstrip('.')))
            self.warning.setStyleSheet(f"color:{C_TREY};background:transparent;")
            self.warning.setVisible(True)
            return

        if not self._preflight_ok(steam_selected, own_selected):
            return
        if not self._review_install(steam_selected, own_selected):
            return

        s = get_screen(self.stack, "InstallScreen")
        s.steam_selected = steam_selected
        s.own_selected = own_selected
        s.steam_root = self.steam_root
        s._return_to_management = self._from_manage
        s._selection_entry = True
        all_tuples = list(steam_selected)
        for _k, _g in own_selected.items():
            for _gd in ALL_GAMES:
                if _k in _active_keys(_gd):
                    all_tuples.append((_k, _gd, _g)); break
        sel = {k for k, _, _ in all_tuples}
        if "iw4mp" not in sel:
            s.install_iw4x_dlc = ""
        elif self._iw4x_dlc_present:
            s.install_iw4x_dlc = "keep"
        else:
            s.install_iw4x_dlc = "install" if self._iw4x_dlc_cb and self._iw4x_dlc_cb.isChecked() else ""
        s.cod4_client = "cod4r"
        s.offline_mode = self._lan_cb.isChecked() if self._lan_cb else None
        go_to(self.stack, "InstallScreen")

class _SteamStillRunning(RuntimeError):
    """Steam could not be closed, so the install stops before Steam's files."""


class _DowngradeSkipped(Exception):
    """Skip MW3 was pressed while DepotDownloader waited for the QR scan. Raised from
    its callbacks, so run_depot_download_qr stops (and kills DepotDownloader)."""


# _plut_bootstrap's reason when the user pressed "Skip Plutonium games"
_PLUT_SKIPPED = "Plutonium games skipped by user"
_DG_SKIPPED = "skipped by user"


# LCD Plutonium own games get their shortcut from heroic, not write_own_shortcuts
_OWN_HEROIC_KEYS = {"t4sp", "t4mp", "t5sp", "t5mp", "t6zm", "t6mp", "iw5mp"}


def _own_shortcut_keys(own_games, keys):
    """The keys write_own_shortcuts() is expected to write (same filter it uses)."""
    from shortcut import OWN_SHORTCUTS
    need = set()
    for k in keys:
        g = (own_games or {}).get(k)
        if k not in OWN_SHORTCUTS or not isinstance(g, dict) or not g.get("install_dir"):
            continue
        if g.get("_own_actual_exe") is None and k in _OWN_HEROIC_KEYS:
            continue
        need.add(k)
    return need


def _steam_shortcut_keys(installed, keys):
    """The keys create_shortcuts() is expected to write (same filter it uses)."""
    from shortcut import SHORTCUTS, mp_on_main_tile
    need = set()
    for k in keys:
        g = (installed or {}).get(k)
        if k not in SHORTCUTS or not isinstance(g, dict):
            continue
        if not (g.get("install_dir") or g.get("path")) or mp_on_main_tile(k):
            continue
        if k == "t4mp":
            try:
                if not cfg.is_lcd():
                    continue
            except Exception:
                continue
        need.add(k)
    return need


# --- _BaseInstallScreen ---
class _BaseInstallScreen(QWidget):
    _DONE_MSG = "Installation complete!"

    def __init__(self, stack, screen_name):
        super().__init__(); self.stack = stack; self.screen_name = screen_name
        self.steam_root = ""
        self._plut_event = threading.Event()
        self._iw5_dg_event = threading.Event()
        self._iw5_method = ""
        self._dg_game_title = ""
        self._iw5_trim_event = threading.Event()
        self._iw5_trim_accept = False
        self._iw5_needs_verify = False
        self._manual_dl_event = threading.Event()
        self._manual_dl_ok = False
        self._retry_dl_event = threading.Event()
        self._retry_dl_choice = ""
        self._return_to_management = False
        self._from_manage = False
        self._selection_entry = False
        self._from_setup_selection = False
        self.offline_mode = None
        self._results = []
        self._plan = []; self._bands = {}
        self._phase_i = -1; self._phase_id = None
        self._last_pct = 0; self._t0 = 0.0
        self._running = False           # worker running: Escape/B does nothing
        self._last_complete = False
        self._visited = set()           # plan phases actually entered this run
        self._last_log = ""             # newest log line, shown under the current step
        self._details_open = False      # raw log shown
        self._plut_skip = False         # "Skip Plutonium games" pressed on the login wait
        self._dg_skip = False           # "Skip MW3" pressed on the depot / QR wait
        self._dg_skipped_ids = set()
        self._dg_token = 0              # invalidates a pending re-arm of the depot button
        self._dg_copied = False
        self._dg_cmd_text = ""

        lay = QVBoxLayout(self); lay.setContentsMargins(0,0,0,0); lay.setSpacing(0)

        lay.addWidget(_header_bar("Installation")[0])

        content = QWidget()
        clay = QVBoxLayout(content); clay.setContentsMargins(20,10,20,12); clay.setSpacing(6)
        self.cur = _lbl(tr("Preparing..."), 16, C_TEXT); clay.addWidget(self.cur)
        self.bar = QProgressBar(); self.bar.setMaximum(100); self.bar.setTextVisible(False)
        self.bar.setAccessibleName(tr("Installation progress"))
        self.bar.setAccessibleDescription(tr("Progress through game installation"))
        self.bar.setFixedHeight(22)
        bw = QHBoxLayout(); bw.addWidget(self.bar)
        clay.addLayout(bw)
        # Live progress text while a long step pulses: the headline keeps the step's
        # name, and the messages that used to be overwritten by the pulse land here
        self.detail = _lbl("", FONT_BODY, C_DIM)
        self.detail.setVisible(False); clay.addWidget(self.detail)
        self.stat = _lbl("", 12, C_IW); clay.addWidget(self.stat)

        # Step checklist (done / now / next), built from the install plan: the
        # main element while the install runs. The raw log is behind Show details.
        self.steps = QLabel("")
        self.steps.setTextFormat(Qt.TextFormat.RichText)
        self.steps.setFont(font(13))
        self.steps.setWordWrap(True)
        self.steps.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.steps.setStyleSheet(
            f"color:{C_TEXT};background:{C_SURFACE};border:1px solid {C_LINE};"
            "border-radius:8px;padding:10px 14px;")
        self.steps_scroll = _scroll_area(self.steps)
        self.steps_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        clay.addWidget(self.steps_scroll, 1)

        self.iw5_qr_box = QWidget()
        self.iw5_qr_box.setVisible(False)
        qb = QVBoxLayout(self.iw5_qr_box)
        qb.setContentsMargins(0, 0, 0, 0)
        qb.setSpacing(4)
        self.iw5_qr_lbl = QLabel("")
        self.iw5_qr_lbl.setStyleSheet(
            "font-family: monospace; font-size: 8px; line-height: 8px;"
            f"color:{C_BG};background:{C_TEXT};padding:8px;"
            f"border:2px solid {C_LINE};border-radius:8px;"
        )
        self.iw5_qr_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # The QR art (image or block characters) means nothing to a screen reader
        _a11y_id(self.iw5_qr_lbl, "install.mw3_qr")
        self.iw5_qr_lbl.setAccessibleName(tr("Steam sign-in QR code"))
        self.iw5_qr_lbl.setAccessibleDescription(
            tr("Scan with the Steam mobile app: Steam Guard, Approve a sign-in."))
        qr_row = QHBoxLayout()
        qr_row.addStretch(); qr_row.addWidget(self.iw5_qr_lbl); qr_row.addStretch()
        qb.addLayout(qr_row)
        self.iw5_qr_info = _lbl(
            tr("Open the Steam app on your phone, tap the shield icon (Steam Guard),\n"
            "then tap \"Approve a sign-in\". Point your camera at the QR code above."),
            FONT_BODY, C_DIM, align=Qt.AlignmentFlag.AlignCenter,
        )
        qb.addWidget(self.iw5_qr_info)
        self.qr_skip_btn = _btn(tr("Skip MW3"), C_DARK_BTN, size=FONT_ACTION, h=BTN_MIN_H)
        _a11y_id(self.qr_skip_btn, "install.mw3_qr_skip")
        self.qr_skip_btn.setAccessibleName(tr("Skip MW3 and continue with the other games"))
        self.qr_skip_btn.clicked.connect(self._skip_mw3_qr)
        qs = QHBoxLayout(); qs.addStretch(); qs.addWidget(self.qr_skip_btn); qs.addStretch()
        qb.addLayout(qs)
        clay.addWidget(self.iw5_qr_box)

        self.log = QPlainTextEdit(); self.log.setReadOnly(True); self.log.setFont(font(FONT_BODY))
        self.log.setMaximumBlockCount(2000)
        self.log.setAccessibleName(tr("Installation log"))
        self.log.setStyleSheet(f"QPlainTextEdit{{color:{C_DIM};background:transparent;"
                               "border:2px solid transparent;border-radius:6px;padding:8px;}"
                               f"QPlainTextEdit:focus{{border:2px solid {C_FOCUS};}}")
        self.log.setVisible(False)
        clay.addWidget(self.log, stretch=1)

        self.plut_warn = _lbl(
            tr("Wait for Plutonium to finish downloading. Log in, close its window, "
            "then confirm below. Do not continue while it is still open."),
            FONT_ACTION, C_TREY, align=Qt.AlignmentFlag.AlignCenter,
        )
        self.plut_warn.setStyleSheet(
            f"color:{C_TREY};background:{C_SURFACE};border:1px solid {C_TREY};"
            "border-radius:8px;padding:10px 16px;"
        )
        self.plut_warn.setVisible(False)
        clay.addWidget(self.plut_warn)

        self.plut_btn = _btn(tr("I've closed Plutonium"), C_TREY, size=13, h=52)
        self.plut_btn.setVisible(False)
        self.plut_btn.clicked.connect(self._confirm_plut)
        self.plut_skip_btn = _btn(tr("Skip Plutonium games"), C_DARK_BTN, size=FONT_ACTION, h=52)
        self.plut_skip_btn.setVisible(False)
        self.plut_skip_btn.clicked.connect(self._skip_plut)
        pw = QHBoxLayout(); pw.setSpacing(8); pw.addStretch()
        pw.addWidget(self.plut_btn); pw.addWidget(self.plut_skip_btn); pw.addStretch()
        clay.addLayout(pw)

        # Manual depot wait: instructions, then the command (selectable), then actions
        self.manual_step = _lbl("", FONT_ACTION, C_TREY, align=Qt.AlignmentFlag.AlignCenter)
        self.manual_step.setTextInteractionFlags(_SELECTABLE)
        self.manual_step.setVisible(False)
        clay.addWidget(self.manual_step)
        self.dg_cmd = QLabel("")
        self.dg_cmd.setWordWrap(True)
        self.dg_cmd.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.dg_cmd.setTextInteractionFlags(_SELECTABLE)
        self.dg_cmd.setAccessibleName(tr("Steam Console command"))
        self.dg_cmd.setStyleSheet(
            f"font-family: monospace; font-size:{FONT_ACTION}pt; color:{C_TEXT};"
            f"background:{C_SURFACE};border:1px solid {C_LINE};border-radius:8px;padding:8px 12px;")
        self.dg_cmd.setVisible(False)
        clay.addWidget(self.dg_cmd)
        self.dg_copy_btn = _btn(tr("Copy command"), C_DARK_BTN, size=FONT_ACTION, h=52)
        self.dg_copy_btn.setVisible(False)
        self.dg_copy_btn.clicked.connect(self._copy_dg_cmd)
        self.iw5_dg_btn = _btn(tr("Download complete, continue"), C_IW, size=13, h=52)
        self.iw5_dg_btn.setVisible(False)
        self.iw5_dg_btn.clicked.connect(self._confirm_iw5_dg)
        self.dg_skip_btn = _btn(tr("Skip MW3"), C_DARK_BTN, size=FONT_ACTION, h=52)
        self.dg_skip_btn.setAccessibleName(tr("Skip MW3 and continue with the other games"))
        self.dg_skip_btn.setVisible(False)
        self.dg_skip_btn.clicked.connect(self._skip_mw3_manual)
        dw = QHBoxLayout(); dw.setSpacing(8); dw.addStretch()
        dw.addWidget(self.dg_copy_btn); dw.addWidget(self.iw5_dg_btn); dw.addWidget(self.dg_skip_btn)
        dw.addStretch()
        clay.addLayout(dw)

        # Results: full height once the run ends (they used to be capped at 132px)
        self.summary = _lbl("", 12, C_TEXT, align=Qt.AlignmentFlag.AlignLeft)
        self.summary.setTextFormat(Qt.TextFormat.RichText)
        self.summary.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.summary.setStyleSheet(
            f"color:{C_TEXT};background:{C_SURFACE};border:1px solid {C_LINE};"
            "border-radius:8px;padding:8px 12px;")
        self.summary_scroll = _scroll_area(self.summary)
        self.summary_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.summary_scroll.setVisible(False)
        clay.addWidget(self.summary_scroll, 1)

        self._log_status = _lbl("", FONT_BODY, C_DIM, wrap=False)
        self.details_btn = _btn(tr("Show details"), C_DARK_BTN, size=FONT_ACTION, h=BTN_MIN_H)
        self.details_btn.setMinimumWidth(150)
        self.details_btn.clicked.connect(self._toggle_details)
        log_btn = _btn(tr("Copy Log"), C_DARK_BTN, size=FONT_ACTION, h=BTN_MIN_H); log_btn.setMinimumWidth(130)
        log_btn.clicked.connect(lambda: _copy_log_to_clipboard(self._log_status))
        self.copy_log_btn = log_btn
        self.stop_btn = _btn(tr("Stop Install"), C_DARK_BTN, size=FONT_ACTION, h=BTN_MIN_H)
        self.stop_btn.setAccessibleName(tr("Stop installation"))
        self.stop_btn.setToolTip(tr("Stop the current download or installer now; completed work is kept."))
        self.stop_btn.clicked.connect(self._cancel_install)
        self.stop_btn.setVisible(False)
        lr = QHBoxLayout(); lr.setSpacing(8); lr.addStretch()
        lr.addWidget(self.details_btn); lr.addWidget(log_btn)
        lr.addWidget(self.stop_btn); lr.addWidget(self._log_status); lr.addStretch()
        clay.addLayout(lr)

        self.retry_btn = _btn(tr("Retry Failed"), C_IW, size=13, h=52)
        self.retry_btn.setVisible(False)
        self.retry_btn.clicked.connect(self._retry_failed)

        self.cont_btn = _btn(LABELS["continue"], C_IW, size=13, h=52)
        self.cont_btn.setVisible(False)
        self.cont_btn.clicked.connect(lambda: go_to(self.stack, "SetupCompleteScreen"))
        self._btn_row = QHBoxLayout(); self._btn_row.setSpacing(8)
        self._btn_row.addWidget(self.cont_btn, 1); self._btn_row.addWidget(self.retry_btn)
        clay.addLayout(self._btn_row)
        lay.addWidget(content, stretch=1)
        _chain_focus([self.qr_skip_btn, self.plut_btn, self.plut_skip_btn, self.dg_copy_btn,
                      self.iw5_dg_btn, self.dg_skip_btn, self.details_btn, self.copy_log_btn,
                      self.stop_btn, self.cont_btn, self.retry_btn])

        self._s = _Sigs()
        self._s.progress.connect(self._on_progress)
        self._s.log.connect(self._append_log)
        self._s.done.connect(self._on_done)
        self._s.plut_wait.connect(self._show_plut_wait)
        self._s.plut_go.connect(self._hide_plut_wait)
        self._s.iw5_dg_wait.connect(self._show_iw5_dg_wait)
        self._s.iw5_dg_go.connect(self._hide_iw5_dg_wait)
        self._s.iw5_qr_show.connect(self._show_iw5_qr)
        self._s.iw5_qr_hide.connect(self._hide_iw5_qr)
        self._s.iw5_dg_choose.connect(self._ask_iw5_dg_method)
        self._s.iw5_trim_ask.connect(self._ask_iw5_trim)
        self._s.pulse_start.connect(self._start_pulse)
        self._s.pulse_stop.connect(self._stop_pulse)
        self._s.manual_dl.connect(self._show_manual_dl_dialog)
        self._s.retry_dl.connect(self._show_retry_dl_dialog)

        self._tick = QTimer()
        self._tick.timeout.connect(self._update_stat)

        self._pulse_timer = QTimer()
        self._pulse_timer.timeout.connect(self._do_pulse)
        self._pulse_msg   = ""
        self._pulse_count = 0

    # ── Controller protocol (see ui_constants) ─────────────────────────
    def escape_allowed(self):
        return not self._running

    def back_action(self):
        if self._running:
            return
        if self._from_setup_selection and not self._last_complete:
            go_to(self.stack, "SetupScreen")
        elif self._from_manage:
            go_to(self.stack, "ManagementScreen")
        # First-run success: Continue leads on to the Field Guide; B does not

    def focus_target(self):
        for w in (self.plut_btn, self.iw5_dg_btn, self.dg_copy_btn, self.qr_skip_btn,
                  self.retry_btn, self.cont_btn, self.details_btn):
            if w.isVisible() and w.isEnabled():
                return w
        return None

    def _set_primary(self, primary, secondary):
        """Green and wide for the main action, dark for the other (UX-S8)."""
        primary.setStyleSheet(_button_style(C_IW))
        secondary.setStyleSheet(_button_style(C_DARK_BTN))
        self._btn_row.setStretchFactor(primary, 1)
        self._btn_row.setStretchFactor(secondary, 0)

    def _toggle_details(self):
        self._details_open = not self._details_open
        self.log.setVisible(self._details_open)
        text = "Hide details" if self._details_open else "Show details"
        self.details_btn.setText(text)
        self.details_btn.setAccessibleName(text)
        if self._details_open:
            sb = self.log.verticalScrollBar(); sb.setValue(sb.maximum())

    def _render_steps(self):
        plan = list(self._plan)
        if not plan:
            self.steps.setText("")
            return
        cur_i = self._phase_i

        def row(tag, tag_color, text, text_color, bold=False):
            t = f"<b>{html.escape(text)}</b>" if bold else html.escape(text)
            return (f'<tr><td style="padding:3px 14px 3px 0"><b style="color:{tag_color}">{tag}</b></td>'
                    f'<td style="padding:3px 0;color:{text_color}">{t}</td></tr>')

        rows = []
        for i, (pid, label, _w) in enumerate(plan):
            if i < cur_i:
                if pid in self._visited:
                    rows.append(row("DONE", C_IW, label, C_DIM))
                else:
                    rows.append(row("SKIPPED", C_DIM, label, C_DIM))
            elif i == cur_i:
                rows.append(row("NOW", C_ACCENT, label, C_TEXT, bold=True))
                if self._last_log:
                    rows.append(tr(f'<tr><td></td><td style="padding:0 0 4px 0;color:{C_DIM}">'
                                f'{html.escape(self._last_log[:160])}</td></tr>'))
            else:
                rows.append(row("NEXT", C_DIM, label, C_DIM))
        self.steps.setText(tr(f'<table cellspacing="0">{"".join(rows)}</table>'))

    def _on_progress(self, p, m):
        p = int(p)
        pulsing = self._pulse_timer.isActive()
        if pulsing and p > self._last_pct:
            # A real percentage arrived: the bar shows it instead of the busy state
            self.bar.setRange(0, 100)
        # Clamp. Phases are ordered, but a stray low value from an installer
        # that reports its own 0-100 must not rewind the bar.
        self._last_pct = min(max(p, self._last_pct), 100)
        self.bar.setValue(self._last_pct)
        bucket = self._last_pct // 25
        if bucket and bucket != getattr(self, "_a11y_bucket", 0):
            self._a11y_bucket = bucket
            _announce_progress(self.bar, self._last_pct)
        if m:
            m = _plain_marks(m)
            if pulsing:
                # The pulse owns the headline; it used to overwrite these messages
                self.detail.setText(m); self.detail.setVisible(True)
            else:
                self.cur.setText(m)
        if self._plan and self._phase_i >= 0:
            self._update_stat()
        if self._running:
            self._render_steps()

    def _update_stat(self):
        if not self._plan: return
        el = int(time.time() - self._t0)
        i = min(max(self._phase_i, 0), len(self._plan) - 1)
        self.stat.setText(
            tr("Step {p0} of {p1}  ·  {p2}  ·  {p3}:{p4} elapsed", p0=i + 1, p1=len(self._plan), p2=self._plan[i][1], p3=el // 60, p4=format(el % 60, '02d')))

    # Install phases. The pipeline varies with the selection, so the bar's
    # bands are built from the phases that will actually run. Weights are
    # relative cost estimates, not measured times, and are safe to retune.
    # A phase that ends up not running needs no handling: the next _phase()
    # emits its own band start, which is already past the skipped one.
    def _plan_set(self, entries):
        self._plan = [e for e in entries if e[2] > 0]
        total = sum(e[2] for e in self._plan) or 1
        self._bands = {}; acc = 0
        for pid, label, w in self._plan:
            lo = 2 + int(acc / total * 96); acc += w
            self._bands[pid] = (lo, 2 + int(acc / total * 96), label)
        self._phase_i = -1; self._phase_id = None
        self._visited = set()

    def _phase(self, pid):
        """Enter a phase and move the bar to the start of its band."""
        if pid not in self._bands: return
        self._phase_id = pid
        self._visited.add(pid)
        self._phase_i = [p for p, _, _ in self._plan].index(pid)
        lo, _hi, label = self._bands[pid]
        self._s.progress.emit(lo, f"{label}...")

    def _ppct(self, sub, i=0, n=1):
        """Map an installer's 0-100 into the current band, split n ways."""
        if self._phase_id is None: return 0
        lo, hi, _ = self._bands[self._phase_id]
        span = (hi - lo) / max(n, 1)
        return int(lo + span * i + span * min(max(sub, 0), 100) / 100.0)

    def _pmsg(self, msg):
        self._s.progress.emit(self._last_pct, msg)

    def _start_pulse(self, base_msg):
        self._pulse_msg   = _plain_marks(base_msg)
        self._pulse_count = 0
        self.detail.setText(""); self.detail.setVisible(False)
        # Busy bar until (unless) the step reports a real percentage.
        # Reduced motion uses a static half bar and no dot animation.
        if _reduce_motion():
            self.bar.setRange(0, 100); self.bar.setValue(50)
            self._pulse_timer.stop()
        else:
            self.bar.setRange(0, 0)
            self._pulse_timer.start(500)
        self._do_pulse()

    def _do_pulse(self):
        dots = "" if _reduce_motion() else "." * (self._pulse_count % 4)
        self.cur.setText(tr(f"{self._pulse_msg}{dots}"))
        self._pulse_count += 1

    def _stop_pulse(self):
        self._pulse_timer.stop()
        self.bar.setRange(0, 100)
        self.bar.setValue(self._last_pct)
        self.detail.setVisible(False)

    # ── Plutonium login wait ───────────────────────────────────────────
    def _show_plut_wait(self):
        self.plut_warn.setVisible(True)
        for b in (self.plut_btn, self.plut_skip_btn):
            b.setEnabled(True); b.setVisible(True)
        _focus_first([self.plut_btn])

    def _hide_plut_wait(self):
        self.plut_warn.setVisible(False)
        self.plut_btn.setVisible(False)
        self.plut_skip_btn.setVisible(False)

    def _confirm_plut(self):
        # Disabled at once: a second tap must not reach a later wait
        self.plut_btn.setEnabled(False); self.plut_skip_btn.setEnabled(False)
        self._plut_event.set()

    def _skip_plut(self):
        self._plut_skip = True
        self.plut_btn.setEnabled(False); self.plut_skip_btn.setEnabled(False)
        self._plut_event.set()

    # ── Manual (Steam Console) depot wait ──────────────────────────────
    _DG_ARM_MS = 800    # the next depot's Continue ignores taps this long (double tap)

    def _show_iw5_dg_wait(self, cmd, step_label):
        # The worker is waiting for the Continue button this shows: a failure here
        # must still end up showing it (with the command in view), never hang.
        copied = False
        try:
            app = QApplication.instance()
            if app is not None:
                app.clipboard().setText(cmd)
                copied = True
            else:
                from depot_downgrade import copy_to_clipboard
                copied = copy_to_clipboard(cmd) is not False
        except Exception as ex:
            copied = False
            _log_to_file(f"[InstallScreen] could not copy the Steam console command: {ex}")
        self._dg_copied = copied
        self._dg_cmd_text = cmd
        self.manual_step.setText(
            f"{step_label}: command copied. Paste it into the Steam Console, wait for the "
            "download to finish, then continue." if copied else
            f"{step_label}: copying didn't work. Select the command below or use Copy command, "
            "paste it into the Steam Console, wait for the download to finish, then continue.")
        self.manual_step.setVisible(True)
        self.dg_cmd.setText(cmd); self.dg_cmd.setVisible(True)
        self.dg_copy_btn.setVisible(True); self.dg_copy_btn.setEnabled(True)
        self.dg_skip_btn.setVisible(True); self.dg_skip_btn.setEnabled(not self._dg_skip)
        label = f"{step_label} downloaded, continue"
        self.iw5_dg_btn.setText(label); self.iw5_dg_btn.setAccessibleName(label)
        # Shown disabled: a double tap on the previous depot's Continue must not
        # confirm this one. Armed after a short delay; the token drops stale timers.
        self.iw5_dg_btn.setEnabled(False)
        self.iw5_dg_btn.setVisible(True)
        self._dg_token += 1
        token = self._dg_token
        QTimer.singleShot(self._DG_ARM_MS, lambda: self._arm_iw5_dg(token))
        _focus_first([self.dg_copy_btn])

    def _arm_iw5_dg(self, token):
        if token != self._dg_token or self.iw5_dg_btn.isHidden() or self._dg_skip:
            return
        self.iw5_dg_btn.setEnabled(True)
        if self._dg_copied:
            self.iw5_dg_btn.setFocus(Qt.FocusReason.TabFocusReason)

    def _hide_iw5_dg_wait(self):
        for w in (self.iw5_dg_btn, self.manual_step, self.dg_cmd, self.dg_copy_btn, self.dg_skip_btn):
            w.setVisible(False)

    def _confirm_iw5_dg(self):
        if not self.iw5_dg_btn.isEnabled():
            return
        # Disable before releasing the worker, so a second tap can't confirm the next depot
        self.iw5_dg_btn.setEnabled(False)
        self._dg_token += 1
        self._iw5_dg_event.set()

    def _copy_dg_cmd(self):
        cmd = self._dg_cmd_text
        ok = False
        app = QApplication.instance()
        if app is not None and cmd:
            app.clipboard().setText(cmd)
            ok = True
        elif cmd:
            try:
                from depot_downgrade import copy_to_clipboard
                ok = copy_to_clipboard(cmd) is not False
            except Exception as ex:
                _log_to_file(f"[InstallScreen] could not copy the Steam console command: {ex}")
        self.manual_step.setText(
            "Command copied. Paste it into the Steam Console, wait for the download to finish, "
            "then continue." if ok else
            "Copying didn't work. Select the command below and copy it into the Steam Console.")

    def _skip_mw3_manual(self):
        self._dg_skip = True
        self._dg_token += 1
        self.dg_skip_btn.setEnabled(False); self.iw5_dg_btn.setEnabled(False)
        self._iw5_dg_event.set()

    def _skip_mw3_qr(self):
        # The worker is inside DepotDownloader; its cancel watcher kills it within ~0.25 s
        self._dg_skip = True
        self.qr_skip_btn.setEnabled(False)
        self._hide_iw5_qr()
        self.cur.setText(tr("Skipping MW3: stopping the download..."))
        self._append_log("Skipping MW3: stopping DepotDownloader...")

    def _show_iw5_qr(self, qr_text):
        if self._dg_skip:
            return              # a refreshed code after Skip MW3
        try:
            from depot_downgrade import qr_text_to_pixmap
            pm = qr_text_to_pixmap(qr_text, scale=8)
        except Exception as ex:             # fall back to the text QR
            _log_to_file(f"[InstallScreen] QR image failed: {ex}")
            pm = None
        if pm:
            pm = pm.scaled(200, 200, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)
            self.iw5_qr_lbl.setPixmap(pm)
            self.iw5_qr_lbl.setFixedSize(pm.size())
        else:
            self.iw5_qr_lbl.setText(qr_text)
        was_shown = self.iw5_qr_box.isVisible()
        self.iw5_qr_box.setVisible(True)
        self.qr_skip_btn.setEnabled(True)
        self.log.setMaximumHeight(0)
        if not was_shown:
            _focus_first([self.qr_skip_btn])

    def _hide_iw5_qr(self):
        self.iw5_qr_box.setVisible(False)
        self.log.setMaximumHeight(16777215)

    # The ask/show slots below run on the UI thread while a worker blocks on an event
    # they set. Each sets it in `finally` with a safe default (cancel / keep / skip),
    # so a slot that raises can't leave the install hanging forever.

    def _ask_iw5_dg_method(self):
        self._iw5_method = ""
        try:
            _games = self._dg_game_title or "selected games"
            msg = QMessageBox(self)
            msg.setWindowTitle(tr("Depot Downgrade"))
            msg.setText(
                tr("These games need older depot files so the community clients work:\n\n  {p0}\n\nThis downloads several GB per game (free space was checked). One QR scan covers all the games above.\n\nHow do you want to sign in for the download?", p0=_games)
            )
            qr_btn = msg.addButton(tr("QR Code Scan (recommended)"), QMessageBox.ButtonRole.AcceptRole)
            manual_btn = msg.addButton(tr("Steam Console (manual)"), QMessageBox.ButtonRole.AcceptRole)
            cancel_btn = msg.addButton(tr("Cancel"), QMessageBox.ButtonRole.RejectRole)
            getattr(msg, "setDefaultButton", lambda *_: None)(cancel_btn)
            getattr(cancel_btn, "setFocus", lambda *_: None)(Qt.FocusReason.OtherFocusReason)
            msg.exec()
            clicked = msg.clickedButton()
            if clicked == qr_btn:
                self._iw5_method = "qr"
            elif clicked == manual_btn:
                self._iw5_method = "manual"
        except Exception as ex:
            self._iw5_method = ""
            _log_to_file(f"[InstallScreen] depot method dialog failed: {ex}")
        finally:
            self._iw5_dg_event.set()

    def _ask_iw5_trim(self):
        self._iw5_trim_accept = False
        try:
            msg = QMessageBox(self)
            msg.setWindowTitle(tr("MW3 Install"))
            msg.setText(
                tr("Trim your MW3 install?\n\n"
                "This removes duplicate 64-bit files that the 32-bit downgrade already "
                "replaces, saving about 5-6 GB.\n\n"
                "Only choose this if you won't play the MW3 campaign through Steam. "
                "(Steam's Verify Integrity restores the files.)")
            )
            trim_btn = msg.addButton(tr("Trim Install"), QMessageBox.ButtonRole.AcceptRole)
            keep_btn = msg.addButton(tr("Keep Both"), QMessageBox.ButtonRole.RejectRole)
            getattr(msg, "setDefaultButton", lambda *_: None)(keep_btn)
            msg.exec()
            self._iw5_trim_accept = msg.clickedButton() == trim_btn
        except Exception as ex:
            self._iw5_trim_accept = False
            _log_to_file(f"[InstallScreen] trim dialog failed: {ex}")
        finally:
            self._iw5_trim_event.set()

    def _ask_iw5_verify(self):
        try:
            msg = QMessageBox(self)
            msg.setWindowTitle(tr("MW3 Single Player"))
            msg.setText(
                tr("The MW3 campaign needs a quick file check.\n\n"
                "An older DeckOps version replaced its exe with a 32-bit copy that won't "
                "launch through Steam. Steam's Verify Integrity restores the original.\n\n"
                "Multiplayer is not affected.")
            )
            verify_btn = msg.addButton(tr("Verify MW3 Now"), QMessageBox.ButtonRole.AcceptRole)
            later_btn = msg.addButton(tr("Later"), QMessageBox.ButtonRole.RejectRole)
            getattr(msg, "setDefaultButton", lambda *_: None)(later_btn)
            getattr(later_btn, "setFocus", lambda *_: None)(Qt.FocusReason.OtherFocusReason)
            msg.exec()
            verify = msg.clickedButton() == verify_btn
        except Exception as ex:
            _log_to_file(f"[InstallScreen] MW3 verify dialog failed: {ex}")
            self._note(tr("The MW3 verification prompt could not open. Verify MW3's files in Steam "
                       "before playing the campaign."))
            self._render_summary()
            return
        if verify:
            try:
                from wrapper import launch_steam
                launch_steam("steam://validate/42680")
            except Exception as ex:
                _log_to_file(f"[InstallScreen] could not open Steam verification: {ex}")
                self._note(tr("Steam verification could not open. Verify MW3's files in Steam "
                           "before playing the campaign."))
                self._render_summary()

    def _maybe_trim_iw5(self, game_id, install_dir):
        # MP-only MW3: offer to drop the root files duplicated in downgrade/
        if game_id != "iw5" or any(k == "iw5sp" for k, _, _ in self.selected):
            return
        self._iw5_trim_event.clear()
        self._s.iw5_trim_ask.emit()
        self._iw5_trim_event.wait()
        if self._iw5_trim_accept:
            from depot_downgrade import trim_iw5_duplicates
            self._s.log.emit("Trimming duplicate 64-bit files...")
            freed = trim_iw5_duplicates(install_dir, on_progress=lambda m: self._s.log.emit(f"  {m}"))
            self._s.log.emit(f"✓  Trimmed {freed} duplicate files")

    def _run_batch_depot_downgrade(self, dg_jobs):
        """
        Run depot downgrade for multiple games in one session.
        Each job is (game_id, game_name, install_dir, depots, cmds).
        One QR scan / one manual session covers all games.
        Called from the worker thread.
        Returns {game_id: reason} for every game whose downgrade didn't
        finish (cancelled, download failed, merge failed); empty when all
        did. The caller fails those games instead of installing a client
        on the old files.
        """
        from depot_downgrade import (
            ensure_depotdownloader, run_depot_download_qr, DownloadCancelled,
            find_depot_stagings, merge_depots, open_steam_console,
            GAME_CONFIGS, required_space_gb, check_free_space_gb,
        )

        game_names = ", ".join(j[1] for j in dg_jobs)
        self._iw5_dg_event.clear()
        self._iw5_method = ""
        self._dg_skip = False
        self._dg_skipped_ids = set()
        self._dg_game_title = game_names
        self._s.iw5_dg_choose.emit()
        self._iw5_dg_event.wait()

        if not self._iw5_method:
            self._s.log.emit("✗  Depot downgrade cancelled.")
            return {j[0]: "downgrade cancelled" for j in dg_jobs}

        captured_user = None
        failed_ids = {}
        done_ids = set()
        total_depots = sum(len(d) for _, _, _, d, _ in dg_jobs)
        depot_num = 0

        def _merge(game_id, game_name, staging, install_dir):
            self._s.progress.emit(self._ppct(90), f"Merging {game_name} files...")
            self._s.pulse_start.emit(f"Merging {game_name} files")
            merged = False
            try:
                # False = merge_depots' own sanity check found the game
                # still 64-bit (it logs the warning itself)
                merged = merge_depots(
                    game_id, staging, install_dir,
                    on_progress=lambda m: self._s.log.emit(f"  {m}"),
                )
                if not merged:
                    failed_ids[game_id] = "game files still not downgraded after the merge"
            except Exception as ex:
                self._s.log.emit(f"✗  {game_name} merge failed: {ex}")
                failed_ids[game_id] = f"merge failed: {ex}"
            finally:
                self._s.pulse_stop.emit()
            if merged:
                self._s.log.emit(f"✓  {game_name} depot files updated")
                done_ids.add(game_id)
                try:
                    self._maybe_trim_iw5(game_id, install_dir)
                except Exception as ex:
                    self._s.log.emit(f"  MW3 trim skipped: {ex}")

        if self._iw5_method == "qr":
            # DepotDownloader may save a login from here on; the caller removes
            # it (files changed since this time) whether or not this succeeds
            import time as _time
            self._dg_qr_started = _time.time()
            self._s.log.emit(
                f"Downloading depot files for: {game_names}.\n"
                "  Scan the QR code with your Steam mobile app.\n"
                "  The code will refresh if it expires.\n"
                "  Your login credentials will be deleted after the download."
            )
            self._s.progress.emit(self._ppct(2), "Setting up DepotDownloader...")

            # Skip MW3 on the QR screen: run_depot_download_qr polls cancel=, kills
            # DepotDownloader at once (it can sit silent for minutes waiting for a
            # scan) and raises DownloadCancelled. The callbacks also raise, so the
            # loop between depots stops too.
            def _skip_check():
                if self._dg_skip:
                    raise _DowngradeSkipped()
                token = getattr(self, "_net_token", None)
                if token is not None and token.is_cancelled():
                    raise DownloadCancelled()

            def _on_qr(qr):
                _skip_check(); self._s.iw5_qr_show.emit(qr)

            def _on_qr_log(m):
                _skip_check(); self._s.log.emit(f"  {m}")

            def _on_qr_progress(m, _p):
                _skip_check(); self._s.progress.emit(self._ppct(_p), m)

            try:
                ensure_depotdownloader(
                    on_progress=lambda m: self._s.log.emit(f"  {m}"))

                failed = False
                for game_id, game_name, install_dir, depots, _ in dg_jobs:
                    if failed:
                        # An earlier depot failed; the QR login isn't retried
                        failed_ids[game_id] = "not downloaded (an earlier depot download failed)"
                        continue
                    gcfg = GAME_CONFIGS[game_id]
                    staging = os.path.join(
                        os.path.dirname(install_dir),
                        f".deckops_{game_id}_staging",
                    )
                    for depot in depots:
                        _skip_check()
                        depot_id = depot["depot"]
                        depot_num += 1
                        _dp = int(5 + 80 * (depot_num - 1) / max(total_depots, 1))
                        self._s.progress.emit(
                            self._ppct(_dp), f"Downloading depot {depot_num} of {total_depots}...")
                        result = run_depot_download_qr(
                            staging_dir=staging,
                            depot_info=depot,
                            app_id=gcfg["app_id"],
                            on_qr=_on_qr,
                            on_auth_success=lambda u: self._s.iw5_qr_hide.emit(),
                            on_progress=lambda m, _p=_dp: _on_qr_progress(m, _p),
                            on_log=_on_qr_log,
                            username=captured_user,
                            cancel=lambda: (self._dg_skip or
                                            bool(getattr(self, "_net_token", None)
                                                 and self._net_token.is_cancelled())),
                        )
                        if result is None:
                            self._s.log.emit(f"✗  Depot {depot_id} download failed.")
                            failed = True
                            break
                        captured_user = result

                    self._s.iw5_qr_hide.emit()

                    if failed:
                        # depot_id, not depot: the loop variable is only
                        # meaningful inside the loop that broke out of.
                        failed_ids[game_id] = f"depot {depot_id} download failed"
                        # Kept on purpose: a retry resumes from it instead of starting the
                        # download over. Say where it is, since it can be many GB.
                        self._s.log.emit(f"  Partial download kept in {staging} so a retry can resume it.")
                        continue
                    if not os.path.isdir(staging):
                        self._s.log.emit(f"✗  No depot files were downloaded for {game_name}.")
                        failed_ids[game_id] = "no depot files were downloaded"
                        continue
                    _merge(game_id, game_name, staging, install_dir)

            except (_DowngradeSkipped, DownloadCancelled):
                # Same state as a failed download: the partial download stays for a retry,
                # nothing was merged, and the caller skips the client for these games
                self._s.iw5_qr_hide.emit()
                self._s.log.emit("✗  MW3 download skipped by user.")
                for j in dg_jobs:
                    if j[0] not in done_ids:
                        failed_ids[j[0]] = _DG_SKIPPED
                        self._dg_skipped_ids.add(j[0])
            except Exception as ex:
                self._s.log.emit(f"✗  QR downgrade failed: {ex}")
                for j in dg_jobs:
                    if j[0] not in done_ids:
                        failed_ids.setdefault(j[0], f"QR downgrade failed: {ex}")

        elif self._iw5_method == "manual":
            self._s.log.emit(
                f"Downloading depot files for: {game_names}.\n"
                "  DeckOps will open the Steam console. Paste each command\n"
                "  when prompted and wait for \"Depot download complete\"\n"
                "  before clicking continue."
            )
            self._s.progress.emit(self._ppct(2), "Depot download...")
            open_steam_console()

            # Steam saves console downloads under its own steamapps/content,
            # usually the internal drive. The game's drive was checked before;
            # when Steam's is a different one, it needs the room too.
            steam_need = 0.0
            for game_id, game_name, install_dir, depots, cmds in dg_jobs:
                if self._dg_skip:
                    failed_ids[game_id] = _DG_SKIPPED
                    self._dg_skipped_ids.add(game_id)
                    continue
                gcfg = GAME_CONFIGS[game_id]
                try:
                    other_drive = os.stat(self.steam_root).st_dev != os.stat(install_dir).st_dev
                except OSError:
                    other_drive = False
                if other_drive:
                    need = required_space_gb(self.steam_root, depots, gcfg["app_id"])
                    free = check_free_space_gb(self.steam_root)
                    if free < steam_need + need:
                        self._s.log.emit(
                            f"✗  {game_name}: the Steam console downloads to {self.steam_root}, "
                            f"which needs about {steam_need + need:.0f} GB free ({free:.0f} GB free).")
                        failed_ids[game_id] = (f"not enough free space on Steam's drive for the console "
                                               f"download (about {steam_need + need:.0f} GB needed)")
                        continue
                    steam_need += need
                for cmd in cmds:
                    depot_num += 1
                    step = f"Depot {depot_num} of {total_depots}"
                    self._s.log.emit(
                        f"\n  Step {depot_num}: Paste this into the Steam console:\n"
                        f"  {cmd}\n"
                        f"  (copied to clipboard)"
                    )
                    self._iw5_dg_event.clear()
                    self._s.iw5_dg_wait.emit(cmd, step)
                    self._iw5_dg_event.wait()
                    self._s.iw5_dg_go.emit()
                    if self._dg_skip:
                        break
                if self._dg_skip:
                    # Nothing is merged: the same state as a cancelled downgrade
                    self._s.log.emit(f"✗  {game_name} download skipped by user.")
                    failed_ids[game_id] = _DG_SKIPPED
                    self._dg_skipped_ids.add(game_id)
                    continue

                # Steam saves each depot under the app it was requested from
                # (MP, DS and DLC depots aren't under the base app)
                staging = find_depot_stagings(
                    self.steam_root, [d.get("app", gcfg["app_id"]) for d in depots])
                if not staging:
                    self._s.log.emit(
                        f"✗  Could not find staging directory for {game_name}.")
                    failed_ids[game_id] = "downloaded depot files not found"
                    continue
                _merge(game_id, game_name, staging, install_dir)

        return failed_ids

    def _seed_results(self):
        """One record per selected key; phases overwrite status as they run."""
        self._results = [{"key": k, "name": gd["base"], "status": "pending", "reason": ""}
                         for k, gd, _g in self.selected]
        self._notes = []

    def _note(self, text):
        """A step that is not one game's own but still failed (display configs, controller
        layout, the Offline launcher shortcut): logged and listed in the summary, which
        used to read "all ready" while it was missing."""
        self._s.log.emit(f"⚠  {text}")
        if not hasattr(self, "_notes"):
            self._notes = []
        self._notes.append(text)

    def _mark(self, key, status, reason=""):
        for r in self._results:
            if r["key"] == key:
                r["status"] = status; r["reason"] = reason; return

    def _fail_ok(self, keys, reason):
        """A later step (shortcuts, compat tool) failed for games that earlier
        phases marked ok: they can't be launched as set up, so don't report
        them ready. Skipped/failed rows keep their own reason."""
        for k in keys:
            for r in self._results:
                if r["key"] == k and r["status"] == "ok":
                    r["status"] = "failed"; r["reason"] = reason
                    # The phase that succeeded already wrote the game into the config.
                    # Left there, it reads "set up": Set Up greys it out and it can't be
                    # picked again, while the summary says it failed (on a first run
                    # nothing is selectable then, so setup never completes).
                    try:
                        source = "own" if k in (self.own_selected or {}) else "steam"
                        if cfg.is_game_setup_for_source(k, source):
                            cfg.unmark_game_setup(k)
                    except Exception as ex:
                        _log_to_file(f"could not unmark {k} after a failed step: {ex}")

    def _retryable(self):
        return [r for r in self._results if r["status"] in ("failed", "pending", "skipped")]

    @staticmethod
    def _what_to_do(r):
        """One plain line telling the player what to do about a result row."""
        status = r.get("status")
        why = (r.get("reason") or "").lower()
        if status == "ok":
            return ""
        if status not in ("failed", "skipped"):
            return "Setup stopped before this game. Use Retry."
        if "space" in why:
            return "Free up space on that drive, then use Retry."
        if "plutonium" in why:
            if status == "skipped":
                return "Use Retry when you are ready to log in to Plutonium."
            return ("Use Retry, log in to Plutonium, let it finish downloading, and close its "
                    "window before you confirm.")
        if "mw3" in why or "downgrade" in why or "depot" in why:
            if status == "skipped":
                return "Use Retry when you have time for the MW3 download."
            return "Use Retry and finish the MW3 download (QR scan or Steam Console)."
        if "steam" in why and "running" in why:
            return "Close Steam (Steam menu > Exit), then use Retry."
        if status == "skipped":
            return "Use Retry to set it up now, or later from Game Library > Add Games."
        return "Use Retry. If it fails again, use Copy Log and ask for help on the Discord."

    def _render_summary(self):
        counts = {status: sum(r.get("status") == status for r in self._results)
                  for status in ("ok", "failed", "skipped", "pending")}
        rows = [f'<b>{counts["ok"]} ready · {counts["failed"]} failed · '
                f'{counts["skipped"]} skipped · {counts["pending"]} not attempted</b>']
        for r in self._results:
            status = r.get("status")
            if status == "ok":
                mark, col, state = _mark_html("ok"), C_IW, "ready"
            elif status == "failed":
                mark, col, state = _mark_html("fail"), C_TREY, "failed"
            elif status == "skipped":
                mark, col, state = f'<b style="color:{C_DIM}">SKIPPED</b>', C_DIM, "skipped"
            else:
                mark, col, state = f'<b style="color:{C_DIM}">NOT RUN</b>', C_DIM, "not attempted"
            label = html.escape(f"{r.get('name', r['key'])} · {SetupScreen._mode_name(r['key'])}")
            txt = f'{mark}&nbsp;&nbsp;<span style="color:{col}">{label} — {state}</span>'
            if r.get("reason"):
                txt += f'<span style="color:{C_DIM}"> · {html.escape(_plain_marks(r["reason"])[:160])}</span>'
            todo = self._what_to_do(r)
            if todo:
                txt += (f'<br><span style="color:{C_TEXT}">&nbsp;&nbsp;&nbsp;&nbsp;'
                        f'What to do: {html.escape(todo)}</span>')
            rows.append(txt)
        for note in getattr(self, "_notes", ()):
            rows.append(tr(f'{_mark_html("warn")}&nbsp;&nbsp;'
                        f'<span style="color:{C_TREY}">{html.escape(_plain_marks(note)[:160])}</span>'))
        self.summary.setText("<br>".join(rows))
        self.summary.setVisible(True)
        self.summary_scroll.setVisible(True)

    def _retry_failed(self):
        keys = {r["key"] for r in self._retryable()}
        if not keys: return
        self.steam_selected = [(k, gd, g) for k, gd, g in (self.steam_selected or [])
                               if k in keys]
        self.own_selected = {k: g for k, g in self.own_selected.items() if k in keys}
        self.force_downgrade_ids = set(getattr(self, "_last_force_downgrade_ids", ()))
        # Entry flags were consumed by the first run; preserve them for a retry.
        self._return_to_management = self._from_manage
        self._selection_entry = self._from_setup_selection
        self.offline_mode = self._last_offline_mode
        self._reset_and_run()

    def _append_log(self, text):
        _log_to_file(text)
        sb = self.log.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        self.log.appendHtml(_log_html(text))
        if at_bottom: sb.setValue(sb.maximum())
        # The newest line also shows under the current step while the log is collapsed
        line = next((ln.strip() for ln in reversed(str(text).splitlines()) if ln.strip()), "")
        if line:
            self._last_log = _plain_marks(line)
            if self._running:
                self._render_steps()

    def _show_retry_dl_dialog(self, label, error_msg):
        self._retry_dl_choice = "skip"
        try:
            msg = QMessageBox(self)
            msg.setWindowTitle(tr("{p0} — Download Failed", p0=label))
            msg.setTextFormat(Qt.TextFormat.RichText)
            msg.setText(
                tr("<b>{p0}</b> download failed after multiple attempts.<br><br>"
                   "{p1}<br><br>Retry now, download the file yourself, or skip this game. "
                   "A skipped game will appear in the final results and can be retried.",
                   p0=html.escape(label), p1=html.escape(error_msg))
            )
            retry_btn = msg.addButton(tr("Retry"), QMessageBox.ButtonRole.AcceptRole)
            manual_btn = msg.addButton(tr("Download Manually"), QMessageBox.ButtonRole.ActionRole)
            skip_btn = msg.addButton(tr("Skip"), QMessageBox.ButtonRole.RejectRole)
            getattr(msg, "setDefaultButton", lambda *_: None)(skip_btn)
            getattr(skip_btn, "setFocus", lambda *_: None)(Qt.FocusReason.OtherFocusReason)
            msg.exec()
            clicked = msg.clickedButton()
            if clicked == retry_btn:
                self._retry_dl_choice = "retry"
            elif clicked == manual_btn:
                self._retry_dl_choice = "manual"
        except Exception as ex:
            self._retry_dl_choice = "skip"
            _log_to_file(f"[InstallScreen] retry dialog failed: {ex}")
        finally:
            self._retry_dl_event.set()

    def _show_manual_dl_dialog(self, url, dest_folder, filename, label):
        """
        Show a dialog telling the user to manually download a file.
        Runs on the main thread (called via signal from worker).
        """
        # The worker waits on _manual_dl_event: whatever happens here, it is set
        # (in `finally`), with "not placed" as the result unless the file was confirmed.
        self._manual_dl_ok = False
        try:
            try:
                os.makedirs(dest_folder, exist_ok=True)
            except OSError as ex:
                _log_to_file(f"[InstallScreen] could not create {dest_folder}: {ex}")
            dest_path = os.path.join(dest_folder, filename)

            msg = QMessageBox(self)
            msg.setWindowTitle(tr("{p0} — Download Failed", p0=label))
            msg.setTextFormat(Qt.TextFormat.RichText)
            msg.setText(
                tr("<b>{p0}</b> could not be downloaded automatically.<br><br>"
                   "Download it manually here:<br>"
                   "<a href=\"{p1}\">{p1}</a><br><br>"
                   "Then place <b>{p2}</b> in:<br>"
                   "<code>{p3}</code><br><br>"
                   "Click <b>Open Folder</b> to open the destination, then "
                   "<b>I've Placed It</b> when the file is in place.",
                   p0=html.escape(label), p1=html.escape(url, quote=True),
                   p2=html.escape(filename), p3=html.escape(dest_folder))
            )
            open_btn = msg.addButton(tr("Open Folder"), QMessageBox.ButtonRole.ActionRole)
            done_btn = msg.addButton(tr("I've Placed It"), QMessageBox.ButtonRole.AcceptRole)
            skip_btn = msg.addButton(tr("Skip"), QMessageBox.ButtonRole.RejectRole)
            getattr(msg, "setDefaultButton", lambda *_: None)(skip_btn)
            getattr(open_btn, "setFocus", lambda *_: None)(Qt.FocusReason.OtherFocusReason)

            while True:
                msg.exec()
                clicked = msg.clickedButton()
                if clicked == open_btn:
                    # Detached, and a missing xdg-open is not a reason to abandon the dialog
                    from ui_constants import _detached_open
                    try:
                        _detached_open(["xdg-open", dest_folder])
                    except OSError as ex:
                        _log_to_file(f"[InstallScreen] xdg-open failed: {ex}")
                    continue
                elif clicked == done_btn:
                    if os.path.exists(dest_path) and os.path.getsize(dest_path) > 0:
                        self._manual_dl_ok = True
                        return
                    QMessageBox.warning(
                        self, tr("File Not Found"),
                        tr("{p0} was not found in:\n{p1}\n\nMake sure the file is downloaded and placed in the correct folder.", p0=filename, p1=dest_folder),
                    )
                    continue
                else:
                    return
        except Exception as ex:
            self._manual_dl_ok = False
            _log_to_file(f"[InstallScreen] manual download dialog failed: {ex}")
        finally:
            self._manual_dl_event.set()

    def _finish_run(self, has_own):
        """Finalize only a fully successful selection; a skip is not completion."""
        complete = bool(self._results) and all(r["status"] == "ok" for r in self._results)
        if complete and cfg.is_first_run():
            cfg.complete_first_run(self.steam_root)
        if has_own and complete:
            self._DONE_MSG = (
                "Installation complete!\n\n"
                "If you enjoy these mods, please consider starring "
                "the original creators' GitHub repositories!")
        self._s.progress.emit(100, "All done!" if complete else
                              "Installation stopped." if getattr(self, "_cancelled", False)
                              else "Finished with incomplete games.")
        self._s.done.emit(complete)

    def _on_done(self, ok):
        self._running = False
        self.stop_btn.setVisible(False)
        self.stop_btn.setEnabled(False)
        self._stop_pulse()
        self._tick.stop()
        # The results take the checklist's place, at full height
        self.steps_scroll.setVisible(False)
        self._hide_plut_wait(); self._hide_iw5_dg_wait()
        # A QR download that raised never hid its code, which also collapses the log
        self._hide_iw5_qr()
        inhibit.stop()
        el = int(time.time() - self._t0)
        self.stat.setText(tr("Finished in {p0}:{p1}", p0=el // 60, p1=format(el % 60, '02d')))
        self.offline_mode = None
        incomplete = self._retryable()
        complete = ok and bool(self._results) and not incomplete
        self._last_complete = complete
        if self._results:
            self._render_summary()
        else:
            self.summary_scroll.setVisible(False)
        if complete:
            self.cur.setText(self._DONE_MSG)
            setup = get_screen(self.stack, "SetupScreen")
            if setup is not None:
                setup._choices.clear()
                setup._extra_choices.clear()
        else:
            failed = sum(r["status"] == "failed" for r in self._results)
            skipped = sum(r["status"] == "skipped" for r in self._results)
            pending = sum(r["status"] == "pending" for r in self._results)
            if getattr(self, "_cancelled", False):
                remaining = len(incomplete)
                if remaining:
                    message = (tr("Installation stopped. Completed work was kept; "
                                  "{p0} item(s) still need attention. Retry or review the log.",
                                  p0=remaining))
                else:
                    message = tr("Installation stopped. Completed work was kept.")
            elif incomplete:
                message = (f"Setup incomplete: {failed} failed, {skipped} skipped, "
                           f"{pending} not attempted. Review results and log.")
            elif self._results:
                message = "Finalization stopped before completion. Check the log and try again."
            else:
                message = "Setup stopped before game setup. Check the log and try again."
            self.cur.setText(message)
            self.cur.setStyleSheet(f"color:{C_TREY};background:transparent;")
            self.retry_btn.setText(tr("Retry Incomplete ({p0})", p0=len(incomplete)))
            self.retry_btn.setAccessibleName(self.retry_btn.text())
            self.retry_btn.setVisible(bool(incomplete))
            if self._from_setup_selection:
                try:
                    self.cont_btn.clicked.disconnect()
                except (TypeError, RuntimeError):   # nothing was connected
                    pass
                self.cont_btn.setText(LABELS["back_to_selection"])
                self.cont_btn.setAccessibleName(LABELS["back_to_selection"])
                self.cont_btn.clicked.connect(lambda: go_to(self.stack, "SetupScreen"))
            if incomplete:
                # Retry is the way forward after a failure; going back is secondary
                self._set_primary(self.retry_btn, self.cont_btn)
        self.cont_btn.setVisible(True)
        _focus_first([self.retry_btn, self.cont_btn])
        self.cur.setAccessibleName(self.cur.text())
        _announce(self.cur)
        _announce_progress(self.bar, 100 if complete else self._last_pct)
        # Deferred to the end so Steam isn't killed mid-verify by the install
        if self._iw5_needs_verify:
            self._iw5_needs_verify = False
            self._ask_iw5_verify()

    def _go_management(self):
        go_to(self.stack, "ManagementScreen")

    def showEvent(self, e):
        super().showEvent(e)
        # Spontaneous = the window system re-showing the window (restore from
        # minimised, workspace switch), not a screen change: that used to
        # clear the log and start a second install over the running one
        if e.spontaneous():
            return
        self._reset_and_run()

    def _reset_and_run(self):
        if getattr(self, "_running", False):
            return
        self._running = True
        self._cancelled = False
        self._net_token = NetworkOperation(stall_seconds=90)
        self.stop_btn.setVisible(True)
        self.stop_btn.setEnabled(True)
        self._last_complete = False
        self._plut_skip = False; self._dg_skip = False; self._dg_skipped_ids = set()
        self._dg_token += 1
        self._visited = set(); self._last_log = ""
        self.bar.setRange(0, 100)
        self.bar.setValue(0); self.log.clear()
        self.log.setMaximumHeight(16777215)
        self.log.setVisible(self._details_open)
        self.steps.setText(""); self.steps_scroll.setVisible(True)
        self.detail.setVisible(False)
        self.cur.setText(tr("Preparing...")); self.cur.setStyleSheet(f"color:{C_TEXT};background:transparent;")
        self.stat.setText("")
        self._hide_plut_wait()
        self._hide_iw5_dg_wait()
        self.iw5_qr_box.setVisible(False)
        self.summary_scroll.setVisible(False); self.retry_btn.setVisible(False)
        self._set_primary(self.cont_btn, self.retry_btn)
        self._results = []
        self._plan = []; self._bands = {}
        self._phase_i = -1; self._phase_id = None
        self._last_pct = 0; self._t0 = time.time()
        self._last_offline_mode = self.offline_mode
        self._tick.start(1000)
        inhibit.start("DeckOps is installing")
        self.cont_btn.setVisible(False)
        self._plut_event.clear()
        self._iw5_dg_event.clear()
        self._iw5_method = ""
        self._dg_game_title = ""
        self._iw5_needs_verify = False
        self._manual_dl_event.clear()
        self._manual_dl_ok = False
        self._retry_dl_event.clear()
        self._retry_dl_choice = ""
        self._DONE_MSG = _BaseInstallScreen._DONE_MSG
        self._stop_pulse()
        try:
            self.cont_btn.clicked.disconnect()
        except Exception:
            pass
        self._from_manage = self._return_to_management
        self._from_setup_selection = self._selection_entry
        self._selection_entry = False
        if self._return_to_management:
            self.cont_btn.setText(LABELS["back_to_library"])
            self.cont_btn.clicked.connect(self._go_management)
            self._return_to_management = False
        else:
            self.cont_btn.setText(LABELS["continue"])
            self.cont_btn.clicked.connect(lambda: go_to(self.stack, "SetupCompleteScreen"))
        self.cont_btn.setAccessibleName(self.cont_btn.text())
        _log_to_file(f"── {self.screen_name} started ──")
        QTimer.singleShot(400, self._start_run_thread)

    def _start_run_thread(self):
        try:
            threading.Thread(target=self._run, daemon=True).start()
        except Exception as ex:
            _log_to_file(f"[{self.screen_name}] worker could not start: {ex}")
            self._fail_ok([r["key"] for r in self._results], "setup stopped before it finished; see the log")
            self._s.log.emit(f"✗  Could not start setup: {ex}")
            self._s.progress.emit(100, "Setup could not start.")
            self._s.done.emit(False)

    def _cancel_install(self):
        self._cancelled = True
        token = getattr(self, "_net_token", None)
        if token is not None:
            token.cancel()
        self.stop_btn.setEnabled(False)
        self.cur.setText(tr("Stopping installation..."))
        self._append_log("Install stop requested; active downloads and installers are being stopped safely.")

    def _run(self):
        from wrapper import launch_option_batch
        try:
            token = getattr(self, "_net_token", None) or NetworkOperation(stall_seconds=90)
            with network_operation(token), launch_option_batch(self.steam_root):
                self._run_with_errors()
        except Exception as ex:
            _log_to_file(f"[{self.screen_name}] launch-option write failed: {ex}")
            self._s.log.emit(f"Could not save Steam launch options: {ex}")
            self._s.progress.emit(100, "Setup could not finish.")
            self._s.done.emit(False)

    def _run_with_errors(self):
        import traceback as _tb
        try:
            # Before the installs: the Plutonium setup reads it
            if self.offline_mode is not None:
                cfg.set_offline_mode(self.offline_mode)
            _log_to_file(f"Offline Mode: {'on' if cfg.get_offline_mode() else 'off'}")
            from wrapper import steam_app_settings_commit
            with steam_app_settings_commit():
                self._run_inner()
        except _SteamStillRunning:
            # Games the earlier phases (CoD4) already marked ok never got their
            # Steam-side setup; leaving them "ready" with no Retry button would
            # be a dead end, since Select Games greys out set-up games.
            self._fail_ok([r["key"] for r in self._results],
                          "setup stopped before Steam settings were applied (Steam still running)")
            self._s.log.emit("Close Steam yourself (Steam menu > Exit), then run Set Up again. "
                             "Game files already downloaded are kept; Steam's settings were not changed.")
            self._s.progress.emit(100, "Install stopped: Steam is still running.")
            self._s.done.emit(False)
        except Exception:
            err = _tb.format_exc()
            _log_to_file(f"[FATAL] {self.screen_name}._run crashed:\n{err}")
            self._fail_ok([r["key"] for r in self._results],
                          "setup stopped before it finished; see the log")
            try:
                self._s.log.emit(f"✗ Install failed with error:\n{err}")
                self._s.progress.emit(100, "Install failed — see log.")
                self._s.done.emit(False)
            except Exception:
                pass

    def _run_inner(self):
        from wrapper import get_proton_path, find_compatdata, kill_steam, set_compat_tool
        from cod4r import install_cod4r
        from iw4x import install_iw4x
        from iw3sp import install_iw3sp
        from t6sp_mod import install_t6sp_mod
        from ge_proton import install_ge_proton, resolve_ge_version

        # --- Source awareness setup
        own_selected = self.own_selected
        has_own = bool(own_selected)

        steam_sel = list(self.steam_selected or [])
        own_as_tuples = []
        for k, g in own_selected.items():
            for gd in ALL_GAMES:
                if k in _active_keys(gd):
                    own_as_tuples.append((k, gd, g)); break
        self.selected = steam_sel + own_as_tuples

        if has_own:
            from shortcut import enrich_own_games, write_own_shortcuts

        selected_keys = [key for key, _, _ in self.selected]
        logged_bases  = set()
        has_plut      = any(KEY_CLIENT.get(k) == "plutonium" for k in selected_keys)
        has_cod4      = any(KEY_CLIENT.get(k) in ("cod4r", "iw3sp") for k in selected_keys)
        has_t6sp_mod  = any(KEY_CLIENT.get(k) == "t6sp_mod" for k in selected_keys)
        _sp_keys = [k for k in ("iw4sp", "iw5sp") if k in selected_keys]

        _steam_killed = False

        # --- Progress plan, built from the phases this selection will run
        def _nk(*clients):
            return len([k for k in selected_keys if KEY_CLIENT.get(k) in clients])
        _DG_CANDIDATES = {"iw5mp", "iw5mp_ds", "iw5sp"}
        _may_downgrade = any(k in _DG_CANDIDATES and k not in own_selected
                             for k in selected_keys)
        self._plan_set([
            ("ge",        "Installing GE-Proton",         4),
            ("own",       "Preparing non-Steam games",    2 if has_own else 0),
            ("prefix",    "Creating Proton prefixes",     8),
            ("cod4",      "Setting up CoD4",              6 * _nk("cod4r", "iw3sp")),
            ("depot",     "Downgrading game files",       24 if _may_downgrade else 0),
            ("plutboot",  "Setting up Plutonium",         10 if has_plut else 0),
            ("plut",      "Installing Plutonium games",   7 * _nk("plutonium")),
            ("t6sp",      "Installing T6SP-MOD",          4 if has_t6sp_mod else 0),
            ("iw4x",      "Installing IW4x",              12 * _nk("iw4x")),
            ("spmod",     "Installing IW-Pad",            4 * len(_sp_keys)),
            ("finalize",  "Finishing up",                 8),
        ])

        def _kill_steam_once():
            nonlocal _steam_killed
            if not _steam_killed:
                self._pmsg("Closing Steam...")
                self._s.log.emit("Closing Steam...")
                try:
                    kill_steam(on_progress=lambda msg: self._s.log.emit(f"  {msg}"))
                    self._s.log.emit("  ✓ Steam closed.")
                except Exception as ex:
                    # Steam rewrites its config files when it exits: launch
                    # options, compat tools and shortcuts written now would be
                    # lost or mixed. Update Games already stops here; so does install.
                    self._s.log.emit(f"✗  Could not close Steam: {ex}")
                    raise _SteamStillRunning() from ex
                _steam_killed = True

        # --- GE-Proton download (Steam still running)
        ge_version = None
        ge_fresh = False
        self._phase("ge")
        try:
            self._s.pulse_start.emit("Installing GE-Proton")
            self._s.log.emit("Installing GE-Proton...")
            ge_version = install_ge_proton(
                on_progress=lambda pct, msg: self._s.progress.emit(self._ppct(pct), msg),
                steam_root=self.steam_root,
            )
            self._s.pulse_stop.emit()
            self._s.log.emit(f"✓  {ge_version} downloaded")
            cfg.set_ge_proton_version(ge_version)
            ge_fresh = True
        except Exception as ex:
            self._s.pulse_stop.emit()
            self._s.log.emit(f"  GE-Proton setup skipped: {ex}")
        # A failed download must not leave games without a compat tool:
        # fall back to a GE-Proton that is already installed.
        if not ge_version:
            ge_version = resolve_ge_version(steam_root=self.steam_root)
            if ge_version:
                self._s.log.emit(f"  Using the installed {ge_version}")
            else:
                self._s.log.emit("✗  No GE-Proton is installed; games may not launch until it is installed. "
                                 "Steam's compatibility settings were left unchanged.")

        proton = get_proton_path(self.steam_root)

        self._seed_results()

        # --- Enrich own game dicts (shortcut_appid, compatdata_path)
        # enrich_own_games computes CRC-based appids, prefix paths, and
        # resolved exe/launch options WITHOUT writing any VDF entries.
        # Must run before ensure_all_prefix_deps. Actual shortcut writing
        # is deferred to write_own_shortcuts() after all mod clients are
        # installed so every target exe exists on disk.
        if has_own:
            self._phase("own")
            self._s.log.emit("Enriching own game data...")
            own_games_dict = dict(own_selected)
            own_games_dict = enrich_own_games(
                own_games=own_games_dict,
                selected_keys=list(own_selected.keys()),
                on_progress=lambda msg: self._s.log.emit(msg),
            )
            _log_to_file("[BREADCRUMB] enrich_own_games returned")
            self.selected = [
                (k, gd, own_games_dict.get(k, g)) for k, gd, g in self.selected
            ]
            own_games = {k: g for k, gd, g in self.selected if g and k in own_selected}
            _log_to_file("[BREADCRUMB] own_games rebuilt, starting prefix init")

        # --- Create prefixes + install deps from GE-Proton default_pfx
        # Every selected game gets its prefix preloaded. Own games use their
        # CRC-based prefix (set by enrich_own_games). Steam games use their
        # Steam appid prefix. ensure_all_prefix_deps handles deduplication
        # and skips prefixes that are already initialized.
        self._phase("prefix")
        self._s.log.emit("Creating Proton prefixes and installing dependencies...")
        self._s.pulse_start.emit("Installing prefix dependencies")
        from ge_proton import ensure_all_prefix_deps
        from detect_games import GAMES as _GAMES_MAP
        dep_targets = []
        for key, gd, game in self.selected:
            if not game:
                continue
            if key in own_selected:
                compat = game.get("compatdata_path", "")
            else:
                appid = _GAMES_MAP[key]["appid"] if key in _GAMES_MAP else gd["appid"]
                compat = find_compatdata(self.steam_root, appid,
                                         game_install_dir=game.get("install_dir"))
                if not compat and game.get("install_dir"):
                    steamapps = os.path.dirname(os.path.dirname(game["install_dir"]))
                    compat = os.path.join(steamapps, "compatdata", str(appid))
            if compat:
                dep_targets.append((key, compat))
        if dep_targets:
            _log_to_file(f"[BREADCRUMB] calling ensure_all_prefix_deps with {len(dep_targets)} targets: {[k for k,_ in dep_targets]}")
            done = ensure_all_prefix_deps(
                ge_version, dep_targets,
                on_progress=lambda msg: self._s.log.emit(msg),
                proton_path=proton,
                steam_root=self.steam_root,
            )
            # One prefix per appid: CoD4 MP + SP (or WaW SP + MP) are two targets but one
            # prefix, and ensure_all_prefix_deps counts prefixes
            n_prefixes = len({os.path.normpath(c) for _, c in dep_targets})
            if done < n_prefixes:
                self._s.log.emit(f"⚠  Prefix dependencies: only {done}/{n_prefixes} ready; "
                                 f"games on the other prefixes may not start until Set Up is run again")
            else:
                self._s.log.emit(f"✓  Prefix dependencies: {done}/{n_prefixes} ready")
        self._s.pulse_stop.emit()
        _log_to_file("[BREADCRUMB] prefix deps done")

        # --- CoD4 (IW3SP + CoD4R) -- Steam still running
        # Runs before the Plutonium bootstrapper and before Steam is closed.
        _log_to_file("[BREADCRUMB] starting cod4 install phase")
        if has_cod4:
            cod4_selected = [(k, gd, g) for k, gd, g in self.selected if KEY_CLIENT.get(k) in ("cod4r", "iw3sp")]
            self._phase("cod4")
            _n_c4 = len(cod4_selected)
            for _i_c4, (key, gd, game) in enumerate(cod4_selected):
                base_name = gd["base"]
                self._s.progress.emit(self._ppct(0, _i_c4, _n_c4), f"Setting up {base_name}...")
                def op_cod4(pct, msg, _i=_i_c4):
                    self._s.progress.emit(self._ppct(pct, _i, _n_c4), msg)
                try:
                    source = "own" if key in own_selected else "steam"
                    # Reinstalls migrate legacy CoD4x MP to CoD4R.
                    # Only CoD4R is available for new installs or updates.
                    c = KEY_CLIENT.get(key, gd["client"])
                    if source == "own":
                        compat = game.get("compatdata_path", "")
                        cod4_appid = game.get("shortcut_appid", 7940)
                    else:
                        compat = find_compatdata(self.steam_root, gd["appid"],
                                                  game_install_dir=game.get("install_dir"))
                        cod4_appid = gd["appid"]

                    # One dispatch for the first attempt and every recovery
                    # path, so a retry marks the game the same way the first
                    # attempt would.
                    def _attempt():
                        if c == "cod4r":
                            install_cod4r(game, self.steam_root, proton, compat, op_cod4,
                                          appid=cod4_appid, source=source)
                        elif c == "iw3sp":
                            install_iw3sp(game, self.steam_root, proton, compat, op_cod4, source=source)

                    def _succeeded(note=""):
                        cfg.mark_game_setup(key, c, source=source)
                        self._mark(key, "ok")
                        if base_name not in logged_bases:
                            self._s.log.emit(f"✓  {base_name} done{note}")
                            logged_bases.add(base_name)

                    _attempt()
                    _succeeded()
                except DownloadError as dl_ex:
                    _dl_resolved = False
                    while not _dl_resolved:
                        self._retry_dl_event.clear()
                        self._retry_dl_choice = ""
                        self._s.retry_dl.emit(dl_ex.label, str(dl_ex))
                        self._retry_dl_event.wait()
                        if self._retry_dl_choice not in ("retry", "manual"):
                            self._s.log.emit(f"  ✗  {base_name} skipped by user.")
                            self._mark(key, "skipped", "skipped by user")
                            _dl_resolved = True
                            continue
                        if self._retry_dl_choice == "manual":
                            self._s.log.emit(f"⚠  {dl_ex.label} — opening manual download dialog")
                            self._manual_dl_event.clear()
                            self._manual_dl_ok = False
                            self._s.manual_dl.emit(
                                dl_ex.url, os.path.dirname(dl_ex.dest),
                                os.path.basename(dl_ex.dest), dl_ex.label,
                            )
                            self._manual_dl_event.wait()
                            if not self._manual_dl_ok:
                                self._s.log.emit(f"  ✗  {base_name} skipped by user.")
                                self._mark(key, "skipped", "skipped by user")
                                _dl_resolved = True
                                continue
                            self._s.log.emit(f"  ✓  {dl_ex.label} placed manually")
                        try:
                            _attempt()
                            _succeeded(" (recovered)")
                            _dl_resolved = True
                        except DownloadError as dl_ex2:
                            dl_ex = dl_ex2
                        except Exception as ex2:
                            self._s.log.emit(f"✗  {base_name} ({key}) failed: {ex2}")
                            self._mark(key, "failed", str(ex2))
                            _dl_resolved = True
                except Exception as ex:
                    self._s.log.emit(f"✗  {base_name} ({key}) failed: {ex}")
                    self._mark(key, "failed", str(ex))

        # --- Depot downgrades (Steam still running)
        # Detect ALL games that need downgrading, show ONE dialog,
        # run ONE QR scan for everything.
        from depot_downgrade import (
            GAME_CONFIGS as _DG_CONFIGS,
            is_downgrade_needed as _dg_needed,
            detect_dlc_status as _dg_dlc_status,
            check_free_space_gb as _dg_free,
            required_space_gb as _dg_need,
            cleanup_depotdownloader,
            migrate_legacy_iw5 as _dg_migrate_iw5,
        )

        _DG_KEY_MAP = {
            "iw5": ("iw5mp", "iw5mp_ds", "iw5sp"),
        }
        # Each job: (game_id, game_name, install_dir, depots_list, cmds_list)
        _dg_jobs = []
        # Keys whose client needs the downgraded files, per game_id, and the
        # keys whose downgrade didn't happen -> reason. Those are marked failed
        # and their client is skipped: Plutonium on the newer files
        # used to be installed anyway and reported as done.
        _dg_job_keys = {}
        _dg_failed = {}

        def _dg_fail(keys, reason):
            for k in keys:
                _dg_failed[k] = reason

        # Free space: sized from the depots each game will download (a fixed
        # 15 GB was far too little for the older games), added up per drive so two
        # games on one drive both have to fit.
        _dg_reserved = {}

        def _dg_room(game_id, path, depots, keys):
            need = _dg_need(self.steam_root, depots, _DG_CONFIGS[game_id]["app_id"])
            try:
                dev = os.stat(path).st_dev
            except OSError:
                dev = path
            total = _dg_reserved.get(dev, 0.0) + need
            free = _dg_free(path)
            if free < total:
                name = _DG_CONFIGS[game_id]["name"]
                self._s.log.emit(f"✗  {name} downgrade needs about {total:.0f} GB free on that drive "
                                 f"({free:.0f} GB free).")
                _dg_fail(keys, f"not enough free space for the downgrade "
                               f"(about {total:.0f} GB needed, {free:.0f} GB free)")
                return False
            _dg_reserved[dev] = total
            return True

        for _dg_id, _dg_keys in _DG_KEY_MAP.items():
            _matched = [
                (k, gd, g) for k, gd, g in self.selected
                if k in _dg_keys
                and k not in own_selected
                and g.get("install_dir")
            ]
            if not _matched:
                continue
            _gcfg = _DG_CONFIGS[_dg_id]
            _dir = _matched[0][2]["install_dir"]
            _sel = {k for k, _, _ in _matched}

            _forced = _dg_id in self.force_downgrade_ids

            if _dg_id == "iw5":
                # Old in-place downgrades left a 32-bit SP exe in the root
                if _dg_migrate_iw5(_dir):
                    self._iw5_needs_verify = True
                    self._s.log.emit("⚠  MW3 SP still has an old 32-bit exe. Verify MW3 in Steam after install.")
                if cfg.get_setup_games().get("iw5sp", {}).get("client") == "sp_mod":
                    cfg.mark_game_setup("iw5sp", "steam", source="steam")

                # MW3 depot files go into a downgrade/ subfolder so the
                # 64-bit Steam install stays intact. SP never needs
                # downgrade (vanilla 64-bit exe works as-is).
                _has_mp = _sel & {"iw5mp", "iw5mp_ds"}
                if not _has_mp:
                    self._s.log.emit("  MW3 SP does not need downgrade, skipped.")
                    continue

                _is_ds = _sel == {"iw5mp_ds"}
                _needs_base = _forced or _dg_needed("iw5", _dir)
                _dlc_st = _dg_dlc_status("iw5", _dir)
                _dlc_bad = sorted(k for k, v in _dlc_st.items() if v == "wrong")

                if _dlc_bad:
                    _dlc_names = ", ".join(_gcfg["dlc"][k]["name"] for k in _dlc_bad)
                    self._s.log.emit(f"  MW3 DLC needs 32-bit update: {_dlc_names}")

                if not (_needs_base or _dlc_bad):
                    self._s.log.emit("  MW3 is already 32-bit, downgrade skipped.")
                    continue

                self._s.log.emit("Checking MW3... downgrade needed.")

                # MP: base + MP client + language. DS: base + server +
                # language, all requested under the DS app (42750) so a
                # DS-only owner never leans on the MP license.
                if _is_ds:
                    _ds_app = _gcfg["ds_app_id"]
                    _depots = [dict(d, app=_ds_app) for d in _gcfg["depots"]
                               if d["depot"] in _gcfg["ds_depot_ids"]]
                    _dlc_bad = []  # DLC depots only exist under the MP app
                else:
                    _skip = {_gcfg.get("sp_depot_id", 42681), 42751}
                    _depots = [d for d in _gcfg["depots"] if d["depot"] not in _skip]
                _cmds = [f"download_depot {d.get('app', _gcfg['app_id'])} {d['depot']} {d['manifest']}"
                         for d in _depots]

                for dk in _dlc_bad:
                    dlc = _gcfg["dlc"][dk]
                    _depots.append({"depot": dlc["depot"], "manifest": dlc["manifest"], "app": dlc["app"]})
                    _cmds.append(tr(f"download_depot {dlc['app']} {dlc['depot']} {dlc['manifest']}"))

                if not _dg_room("iw5", _dir, _depots, _has_mp):
                    continue
                _dg_jobs.append(("iw5", _gcfg["name"], _dir, _depots, _cmds))
                _dg_job_keys["iw5"] = set(_has_mp)

        # Consumed by this run; remembered so Retry can ask for the same forced downgrade
        # (a retry would otherwise take the receipt path and say "already 32-bit")
        self._last_force_downgrade_ids = set(self.force_downgrade_ids)
        self.force_downgrade_ids = set()

        # Clean up whenever the QR method ran -- also after a failure or an
        # error, when it used to be skipped (it only ran if a depot succeeded)
        self._dg_qr_started = None
        self._dg_skipped_ids = set()
        _dg_skipped_keys = set()
        if _dg_jobs:
            self._phase("depot")
            _dg_res = None
            try:
                _dg_res = self._run_batch_depot_downgrade(_dg_jobs)
            except Exception as ex:
                self._s.log.emit(f"✗  Depot downgrade failed: {ex}")
            finally:
                if self._dg_qr_started is not None:
                    self._s.log.emit("  Removing DepotDownloader and its saved Steam login...")
                    n = cleanup_depotdownloader(since=self._dg_qr_started)
                    if n < 0:
                        self._s.log.emit("✗  Could not remove DepotDownloader's private login data. Check ~/.local/share/deckops/depotdownloader.")
                    elif n:
                        self._s.log.emit("  ✓  DepotDownloader and its private Steam login removed.")
                    else:
                        self._s.log.emit("  ✓  DepotDownloader removed (no private Steam login found).")
            if _dg_res is None:
                _dg_res = {j[0]: "depot downgrade failed" for j in _dg_jobs}
            for _gid, _why in _dg_res.items():
                if _gid in self._dg_skipped_ids:
                    # Skip MW3: reported as skipped, never as ready (or as an error)
                    _dg_skipped_keys.update(_dg_job_keys.get(_gid, ()))
                    _dg_fail(_dg_job_keys.get(_gid, ()), "MW3 download skipped by user")
                else:
                    _dg_fail(_dg_job_keys.get(_gid, ()), f"depot downgrade: {_why}")

        # Their client is skipped below; Retry Failed offers them again
        for _k, _why in _dg_failed.items():
            self._mark(_k, "skipped" if _k in _dg_skipped_keys else "failed", _why)
        if _dg_failed:
            self._s.log.emit("✗  Skipping the client install for "
                             + ", ".join(sorted(_dg_failed))
                             + " -- the game files were not downgraded")

        # --- Plutonium bootstrapper (Steam still running)
        # Downloads Plutonium and launches it so the user can log in. LCD
        # routes through HGL (shared default prefix); OLED uses the
        # dedicated DeckOps prefix via Proton directly.
        # Games whose downgrade failed are skipped below, so the login only matters
        # when some Plutonium game is still going to be installed.
        plut_ok = has_plut and any(KEY_CLIENT.get(k) == "plutonium" and k not in _dg_failed
                                   for k in selected_keys)
        if plut_ok:
            from plutonium import (launch_bootstrapper, is_plutonium_ready,
                                   install_plutonium)
            from plutonium import GAME_META as _PLUT_META
            is_lcd = cfg.is_lcd()
            self._phase("plutboot")

            if is_lcd:
                from plutonium_lcd import (launch_bootstrapper_lcd,
                                    is_plutonium_ready_lcd)
                plut_ready = is_plutonium_ready_lcd()
            else:
                plut_ready = is_plutonium_ready()

            # A Plutonium login/download problem only fails the Plutonium games:
            # it used to end the whole batch (done + return), so Steam was never
            # closed and every other game -- CoD4 launch option, IW4x,
            # shortcuts, controller profiles -- was left half set up.
            def _plut_bootstrap():
                """Log in to / update Plutonium. None when ready, else the reason."""
                def _launch():
                    if is_lcd:
                        launch_bootstrapper_lcd(
                            on_progress=lambda p, m: self._s.progress.emit(self._ppct(p), m))
                    else:
                        launch_bootstrapper(
                            proton,
                            on_progress=lambda p, m: self._s.progress.emit(self._ppct(p), m),
                            steam_root=self.steam_root)

                if not plut_ready:
                    if is_lcd:
                        self._s.progress.emit(self._ppct(0), "Setting up Plutonium through HGL...")
                        self._s.log.emit(
                            "Setting up Plutonium through HGL...\n"
                            "  1. HGL will download and launch Plutonium (this may take a few minutes)\n"
                            "  2. Log in with your Plutonium account\n"
                            "  3. Close the Plutonium window\n"
                            "  4. Click the button below to continue"
                        )
                    else:
                        self._s.progress.emit(self._ppct(0), "Launching Plutonium — please log in...")
                        self._s.log.emit(
                            "Plutonium is launching now.\n"
                            "  1. Wait for it to finish downloading\n"
                            "  2. Log in with your Plutonium account\n"
                            "  3. Close the Plutonium window\n"
                            "  4. Click the button below to continue"
                        )
                    try:
                        _launch()
                    except DownloadError as dl_ex:
                        _dl_resolved = False
                        while not _dl_resolved:
                            self._retry_dl_event.clear()
                            self._retry_dl_choice = ""
                            self._s.retry_dl.emit(dl_ex.label, str(dl_ex))
                            self._retry_dl_event.wait()
                            if self._retry_dl_choice == "retry":
                                try:
                                    _launch()
                                    _dl_resolved = True
                                except DownloadError as dl_ex2:
                                    dl_ex = dl_ex2
                            elif self._retry_dl_choice == "manual":
                                self._manual_dl_event.clear()
                                self._manual_dl_ok = False
                                self._s.manual_dl.emit(
                                    dl_ex.url, os.path.dirname(dl_ex.dest),
                                    os.path.basename(dl_ex.dest), dl_ex.label,
                                )
                                self._manual_dl_event.wait()
                                if not self._manual_dl_ok:
                                    self._s.log.emit("  ✗  Skipped by user.")
                                    return "Plutonium download skipped"
                                self._s.log.emit(f"  ✓  {dl_ex.label} placed manually")
                                # Placing the file is not starting Plutonium: without
                                # this the screen waited for a login window that never
                                # opened, and the games were marked failed. The retry
                                # branch above does the same.
                                try:
                                    _launch()
                                    _dl_resolved = True
                                except DownloadError as dl_ex2:
                                    dl_ex = dl_ex2
                            else:
                                self._s.log.emit("  ✗  Skipped by user.")
                                return "Plutonium download skipped"
                    except Exception as ex:
                        self._s.log.emit(f"✗  Plutonium launch failed: {ex}")
                        return f"Plutonium launch failed: {ex}"

                    if is_lcd:
                        self._s.log.emit(
                            "⏳  HGL is launching Plutonium. This may take a minute on first run\n"
                            "   while HGL sets up the Wine prefix."
                        )
                        self._s.pulse_start.emit("Waiting for Plutonium login")

                    self._s.plut_wait.emit()
                    self._plut_event.wait()
                    self._s.plut_go.emit()

                    if is_lcd:
                        self._s.pulse_stop.emit()

                    if self._plut_skip:
                        self._s.log.emit("  Plutonium games skipped by user. Close the Plutonium "
                                         "window if it is still open.")
                        return _PLUT_SKIPPED

                    ready_check = is_plutonium_ready_lcd() if is_lcd else is_plutonium_ready()
                    if not ready_check:
                        self._s.log.emit(
                            "✗  Plutonium does not appear to be fully set up.\n"
                            "   Make sure you logged in and let it finish downloading."
                        )
                        return "Plutonium login or download not finished"

                    self._s.log.emit("✓  Plutonium ready.")
                else:
                    self._s.progress.emit(self._ppct(0), "Launching Plutonium to check for updates...")
                    self._s.log.emit(
                        "Plutonium is launching now.\n"
                        "  1. Wait for it to finish updating\n"
                        "  2. Log in if prompted\n"
                        "  3. Close the Plutonium window\n"
                        "  4. Click the button below to continue"
                    )
                    launched = True
                    try:
                        _launch()
                    except Exception as ex:
                        launched = False
                        self._s.log.emit(f"  Plutonium update check skipped: {ex}")

                    # Nothing opened when the launch failed: waiting for a Plutonium
                    # window to be closed would hold the install until a click on a
                    # button that has nothing to confirm
                    if launched:
                        if is_lcd:
                            self._s.pulse_start.emit("Waiting for Plutonium update")

                        self._s.plut_wait.emit()
                        self._plut_event.wait()
                        self._s.plut_go.emit()

                        if is_lcd:
                            self._s.pulse_stop.emit()

                        if self._plut_skip:
                            self._s.log.emit("  Plutonium games skipped by user. Close the "
                                             "Plutonium window if it is still open.")
                            return _PLUT_SKIPPED

                    self._s.log.emit("✓  Plutonium ready.")
                return None

            try:
                _plut_reason = _plut_bootstrap()
            except Exception as ex:   # incl. errors raised while retrying a download
                _plut_reason = f"Plutonium setup failed: {ex}"
            if _plut_reason:
                plut_ok = False
                _plut_skipped = _plut_reason == _PLUT_SKIPPED
                if _plut_skipped:
                    self._s.log.emit("⚠  Skipping the Plutonium games, continuing with the rest")
                else:
                    self._s.log.emit(f"✗  {_plut_reason} -- skipping the Plutonium games, "
                                     "continuing with the rest")
                for _k, _gd, _g in self.selected:
                    # Games whose downgrade already failed keep that reason
                    if KEY_CLIENT.get(_k) == "plutonium" and _k not in _dg_failed:
                        self._mark(_k, "skipped" if _plut_skipped else "failed", _plut_reason)

        # --- Kill Steam
        _kill_steam_once()

        # --- Clean slate: clear launch options and ALL compat tools
        # Previous installs (LCD->OLED switch, older DeckOps versions) can
        # leave stale launch options and compat tool entries that conflict
        # with the current install. Wipe them first, then re-apply what's
        # needed below. Launch options are only cleared for the Steam games
        # in this run: a per-game Set Up must not wipe the options of games
        # it doesn't reinstall (IW-Pad, IW3SP).
        run_appids = set()
        try:
            from wrapper import clear_launch_options, clear_compat_tool, launch_option_batch
            from detect_games import GAMES
            run_appids = {GAMES[k]["appid"] for k, _, _ in steam_sel if k in GAMES}
            with launch_option_batch(self.steam_root):
                for appid in run_appids:
                    clear_launch_options(self.steam_root, appid)
            # Only clear mappings that are re-applied below (GE-Proton found
            # and Steam games selected); otherwise earlier setups would lose them.
            compat_cleared = True
            if ge_version and steam_sel:
                compat_cleared = clear_compat_tool(run_appids, steam_root=self.steam_root) is not False
            if compat_cleared:
                self._s.log.emit("✓  Cleared launch options" +
                                 (" and compat tools" if ge_version and steam_sel else ""))
            else:
                self._s.log.emit("⚠  Cleared launch options; old compat tools could not be cleared "
                                 "(Steam's config.vdf was not changed)")
            # The CoD4 phase ran before Steam closed, so its launch option
            # (IW3SP swap, CoD4R pre-launch update) has to be set now.
            if "7940" in run_appids:
                from iw3sp import apply_cod4_launch_option, cod4_launch_option
                if apply_cod4_launch_option(self.steam_root):
                    self._s.log.emit("✓  CoD4 launch option set")
                elif cod4_launch_option(cfg.get_setup_games()):
                    self._s.log.emit("⚠  CoD4 launch option not set — launch the game once "
                                     "from Steam, then run Set Up again")
        except Exception as ex:
            self._s.log.emit(f"  Launch option / compat tool cleanup skipped: {ex}")

        # --- Set GE-Proton compat for Steam appids in this run only
        # Must run AFTER kill_steam -- Steam overwrites config.vdf on exit.
        # Only write for Steam appids if the user actually has Steam games
        # selected; otherwise this may trigger Steam to re-download games.
        # The clients below (Plutonium, T6SP-MOD, IW4x, IW-Pad) mark their games ok
        # after this point, so a failure here is applied again once they have run.
        compat_failed_keys = []
        if ge_version and steam_sel:
            steam_keys_run = [k for k, _, _ in steam_sel]
            try:
                if set_compat_tool(run_appids, ge_version, steam_root=self.steam_root) is False:
                    # config.vdf couldn't be parsed/written: no Proton mapping,
                    # so these games would launch as bare Windows exes.
                    self._s.log.emit("✗  GE-Proton could not be set for Steam game appids "
                                     "(Steam's config.vdf was not changed)")
                    compat_failed_keys = steam_keys_run
                else:
                    self._s.log.emit(f"✓  {ge_version} set for Steam game appids")
            except Exception as ex:
                self._s.log.emit(f"  CompatToolMapping for Steam appids skipped: {ex}")
                compat_failed_keys = steam_keys_run
            self._fail_ok(compat_failed_keys, "GE-Proton compat tool not set")
        elif steam_sel and not ge_version:
            # Neither a download nor an installed GE-Proton: no compat tool can be set,
            # so these games can't start as set up. Reporting them ready (the old
            # behaviour) ended with "Installation complete!" and games that won't run.
            compat_failed_keys = [k for k, _, _ in steam_sel]
            self._fail_ok(compat_failed_keys, "no GE-Proton installed")

        # Old GE-Protons DeckOps installed that nothing uses any more
        # (keeps this one and the one before it). Steam is closed here.
        if ge_fresh:
            try:
                from ge_proton import cleanup_old_ge_versions
                cleanup_old_ge_versions(ge_version, self.steam_root,
                                        on_progress=self._s.log.emit)
            except Exception as ex:
                self._s.log.emit(f"  Old GE-Proton cleanup skipped: {ex}")

        # --- Plutonium games (skipped if the Plutonium login failed)
        if plut_ok:
            try:
                if cfg.get_offline_mode():
                    from shortcut import create_launcher_shortcut
                    if create_launcher_shortcut(
                        on_progress=lambda m: self._s.log.emit(m)
                    ) is False:
                        self._note(tr("The Offline launcher shortcut was not created in Steam"))
            except Exception as ex:
                self._s.log.emit(f"  Launcher shortcut failed: {ex}")
                self._note(tr("The Offline launcher shortcut failed: {p0}", p0=ex))

            # LCD: prepare Heroic's shared prefix
            if cfg.is_lcd():
                try:
                    from ge_proton import ensure_prefix_deps as _epd
                    from plutonium_lcd import HEROIC_DEFAULT_WINE_PREFIX
                    if os.path.isdir(HEROIC_DEFAULT_WINE_PREFIX):
                        _epd(
                            ge_version, HEROIC_DEFAULT_WINE_PREFIX,
                            on_progress=lambda msg: self._s.log.emit(msg),
                            proton_path=proton,
                            steam_root=self.steam_root,
                        )
                        self._s.log.emit("✓  HGL shared prefix ready")
                except Exception as ex:
                    self._s.log.emit(f"  HGL prefix deps skipped: {ex}")

            plut_selected = [(k, gd, g) for k, gd, g in self.selected
                             if KEY_CLIENT.get(k) == "plutonium" and k not in _dg_failed]
            installed_for_plut = {k: g for k, gd, g in self.selected if g}
            total_plut = len(plut_selected)
            self._phase("plut")
            for idx, (key, gd, game) in enumerate(plut_selected):
                base_name = gd["base"]
                if base_name not in logged_bases:
                    self._s.progress.emit(self._ppct(0, idx, total_plut), f"Setting up {base_name}...")
                def op_plut(pct, msg, _i=idx):
                    self._s.progress.emit(self._ppct(pct, _i, total_plut), msg)
                try:
                    source = "own" if key in own_selected else "steam"
                    if source == "own":
                        compat = game.get("compatdata_path", "")
                    else:
                        _plut_appid = _PLUT_META[key][0] if key in _PLUT_META else gd["appid"]
                        compat = find_compatdata(self.steam_root, _plut_appid,
                                                  game_install_dir=game.get("install_dir"))
                    install_plutonium(game, key, self.steam_root, proton, compat,
                                     on_progress=op_plut,
                                     installed_games=installed_for_plut,
                                     source=source)
                    self._mark(key, "ok")
                    if base_name not in logged_bases:
                        self._s.log.emit(f"✓  {base_name} done")
                        logged_bases.add(base_name)
                except Exception as ex:
                    self._s.log.emit(f"✗  {base_name} ({key}) failed: {ex}")
                    self._mark(key, "failed", str(ex))

        # --- T6SP-MOD (BO2 Singleplayer)
        _log_to_file("[BREADCRUMB] starting t6sp_mod install phase")
        if has_t6sp_mod:
            self._phase("t6sp")
            for key, gd, game in [(k, gd, g) for k, gd, g in self.selected if KEY_CLIENT.get(k) == "t6sp_mod"]:
                base_name = gd["base"]
                self._s.progress.emit(self._ppct(0), "Installing Rattpak's T6SP-MOD (Beta)...")
                def op_t6sp(pct, msg): self._s.progress.emit(self._ppct(pct), msg)
                try:
                    source = "own" if key in own_selected else "steam"
                    if source == "own":
                        compat = game.get("compatdata_path", "")
                    else:
                        compat = find_compatdata(self.steam_root, gd["appid"],
                                                  game_install_dir=game.get("install_dir"))
                    install_t6sp_mod(game, self.steam_root, proton, compat, op_t6sp, source=source)
                    cfg.mark_game_setup(key, "t6sp_mod", source=source)
                    self._mark(key, "ok")
                    self._s.log.emit(f"✓  {base_name} (T6SP-MOD) done")
                    logged_bases.add(base_name)
                except Exception as ex:
                    self._s.log.emit(f"✗  {base_name} ({key}) failed: {ex}")
                    self._mark(key, "failed", str(ex))

        # --- IW4x
        _log_to_file("[BREADCRUMB] starting iw4x install phase")
        has_iw4x = any(KEY_CLIENT.get(k) == "iw4x" for k in selected_keys)
        if has_iw4x:
            _iw4x_sel = [(k, gd, g) for k, gd, g in self.selected if KEY_CLIENT.get(k) == "iw4x"]
            self._phase("iw4x")
            _n_i4 = len(_iw4x_sel)
            for _i_i4, (key, gd, game) in enumerate(_iw4x_sel):
                base_name = gd["base"]
                self._s.progress.emit(self._ppct(0, _i_i4, _n_i4), f"Setting up {base_name}...")
                def op_iw4x(pct, msg, _i=_i_i4):
                    self._s.progress.emit(self._ppct(pct, _i, _n_i4), msg)
                    # Warnings (launch option not set) must outlive the progress line
                    if isinstance(msg, str) and msg.lstrip().startswith("⚠"):
                        self._s.log.emit(msg)
                try:
                    source = "own" if key in own_selected else "steam"
                    if source == "own":
                        compat = game.get("compatdata_path", "")
                    else:
                        compat = find_compatdata(self.steam_root, gd["appid"],
                                                  game_install_dir=game.get("install_dir"))
                    _dlc_action = getattr(self, 'install_iw4x_dlc', '')
                    install_iw4x(game, self.steam_root, proton, compat, op_iw4x, source=source,
                                 install_dlc=(_dlc_action == "install"),
                                 remove_dlc=(_dlc_action == "remove"))
                    cfg.mark_game_setup(key, "iw4x", source=source)
                    self._mark(key, "ok")
                    self._s.log.emit(f"✓  {base_name} done")
                    logged_bases.add(base_name)
                except Exception as ex:
                    self._s.log.emit(f"✗  {base_name} ({key}) failed: {ex}")
                    self._mark(key, "failed", str(ex))

        # --- MW2/MW3 SP: IW-Pad. Steam (x64) gets IW-Pad + launch option; own (32-bit)
        # also gets the AlterWare SP client (MW2/MW3 only). On failure the game stays vanilla.
        if _sp_keys:
            from sp_mod import install_sp_mod
            self._phase("spmod")
            _sp_games = {k: g for k, _gd, g in self.selected if k in _sp_keys}
            for _i_sp, _sp_key in enumerate(_sp_keys):
                _g = _sp_games.get(_sp_key) or {}
                source = "own" if _sp_key in own_selected else "steam"
                def op_sp(pct, msg, _i=_i_sp):
                    self._s.progress.emit(self._ppct(pct, _i, len(_sp_keys)), msg)
                try:
                    install_sp_mod(_sp_key, _g["install_dir"], op_sp,
                                   source=source, steam_root=self.steam_root)
                    cfg.mark_game_setup(_sp_key, "iw-pad", source=source)
                    self._mark(_sp_key, "ok")
                    self._s.log.emit(f"✓  IW-Pad installed ({_sp_key}, {source})")
                except Exception as ex:
                    _g["_own_launch_options"] = ""
                    self._s.log.emit(f"✗  IW-Pad install failed ({_sp_key}): {ex}")
                    self._mark(_sp_key, "failed", f"IW-Pad: {ex}")

        # --- Clean up Plutonium dirs leaked into non-Plutonium prefixes
        if has_plut and not cfg.is_lcd():
            try:
                from plutonium import cleanup_plut_from_non_plut_prefixes
                n = cleanup_plut_from_non_plut_prefixes(
                    self.steam_root,
                    on_progress=lambda msg: self._s.log.emit(msg),
                )
                if n:
                    self._s.log.emit(f"✓  Cleaned Plutonium from {n} non-Plutonium prefix(es)")
            except Exception as ex:
                self._s.log.emit(f"  Plutonium cleanup skipped: {ex}")

        # --- Mark vanilla games
        for key, gd, _game in self.selected:
            c = KEY_CLIENT.get(key, "")
            source = "own" if key in own_selected else "steam"
            if c == "steam":
                # The game stays vanilla, but an earlier phase (IW-Pad) may have
                # failed it: keep that visible so the summary and Retry see it, and
                # don't record it as set up -- it would be greyed out in Set Up while
                # the summary says it failed.
                phase_failed = any(r["key"] == key and r["status"] == "failed" for r in self._results)
                if not phase_failed and not cfg.is_game_setup_for_source(key, source):
                    cfg.mark_game_setup(key, "steam", source=source)
                    self._s.log.emit(f"✓  {gd['base']} ({key}) ready")
                if not phase_failed:
                    self._mark(key, "ok")

        # --- Game display configs
        self._phase("finalize")
        self._s.progress.emit(self._ppct(0), "Applying game configs...")
        try:
            from game_config import apply_game_configs
            applied, skipped, failed = apply_game_configs(
                selected_keys=selected_keys,
                installed_games={k: g for k, gd, g in self.selected if g},
                steam_root=self.steam_root,
                deck_model=cfg.get_deck_model() or "oled",
                on_progress=lambda msg: self._s.log.emit(msg),
            )
            if failed:
                self._note(tr("{p0} game display config file(s) could not be written", p0=failed))
            if applied > 0:
                self._s.log.emit(f"✓  Game display configs: {applied} written"
                                 + (f", {skipped} skipped" if skipped else "")
                                 + (f", {failed} failed" if failed else ""))
            elif skipped > 0:
                self._s.log.emit(f"⚠  Game display configs: none applied ({skipped} skipped)")
            else:
                self._s.log.emit("⚠  Game display configs: no eligible configs found")
        except Exception as ex:
            self._s.log.emit(f"  Game configs skipped: {ex}")

        # --- One bundled Steam Deck layout (other controller types are untouched)
        self._s.progress.emit(self._ppct(30), "Installing Steam Deck controller layout...")
        try:
            from controller_profiles import install_controller_templates, assign_controller_profiles
            install_controller_templates(on_progress=self._s.log.emit)
            if assign_controller_profiles(on_progress=self._s.log.emit) == 0:
                self._note(tr("The Steam Deck controller layout could not be written for any game"))
        except Exception as ex:
            self._s.log.emit(f"  Controller layout skipped: {ex}")
            self._note(tr("The Steam Deck controller layout was skipped: {p0}", p0=ex))

        try:
            from wrapper import set_steam_input_enabled
            set_steam_input_enabled(self.steam_root)
            self._s.log.emit("✓  Steam Input enabled for all games")
        except Exception as ex:
            self._s.log.emit(f"  Steam Input setup skipped: {ex}")

        # --- Write own game shortcuts (VDF, artwork, controllers, compat)
        # All mod client exes now exist on disk. write_own_shortcuts reads
        # the enrichment data set by enrich_own_games() earlier and writes
        # the actual VDF entries, downloads artwork, assigns controller
        # configs, and sets GE-Proton compat tool per shortcut.
        # Plutonium games whose login failed weren't installed: no shortcuts for them
        def _installable(k):
            c = KEY_CLIENT.get(k)
            if c == "plutonium" and not plut_ok:
                return False
            # A mod client that failed or was skipped never put its exe in place;
            # a shortcut to it would launch nothing. (Vanilla "steam" games keep
            # theirs: a failed IW-Pad leaves the game launchable as-is.)
            if c != "steam" and any(r["key"] == k and r["status"] in ("failed", "skipped")
                                    for r in self._results):
                return False
            return True

        if has_own:
            gyro_mode = cfg.get_gyro_mode() or "on"
            self._s.progress.emit(self._ppct(60), "Writing own game shortcuts...")
            own_sc_keys = [k for k in own_selected.keys() if _installable(k)]
            own_needed = _own_shortcut_keys(own_games, own_sc_keys)
            try:
                own_written = write_own_shortcuts(
                    own_games=own_games,
                    selected_keys=own_sc_keys,
                    gyro_mode=gyro_mode,
                    on_progress=lambda msg: self._s.log.emit(msg),
                )
                if isinstance(own_written, (set, frozenset)):
                    self._fail_ok(sorted(own_needed - own_written), "Steam shortcut not created")
            except Exception as ex:
                self._s.log.emit(f"✗  Own shortcuts failed: {ex}")
                self._fail_ok(sorted(own_needed), "Steam shortcut not created")

        # --- Non-Steam shortcuts for Steam games
        steam_keys = [k for k, _, _ in steam_sel]
        # CoD4 MP and WaW MP shortcuts are written every run, so a game set up
        # by an earlier run that stopped before this step still gets one.
        # (Not CoD4R MP, or WaW MP off LCD: those run from the main Steam tile,
        # and create_shortcuts removes their old shortcuts instead.)
        _setup = cfg.get_setup_games()
        sc_extra = [k for k in ("cod4mp", "t4mp") if k not in steam_keys
                    and _setup.get(k, {}).get("source") == "steam"]
        if steam_sel or sc_extra:
            # Only the games that get a non-Steam shortcut can fail on it: IW4x,
            # Plutonium main-tile games, CoD4R MP and WaW MP off LCD have none.
            steam_needed = set()
            steam_sc_keys = [k for k in steam_keys if _installable(k)] + sc_extra
            try:
                from shortcut import create_shortcuts
                self._s.log.emit("Creating non-Steam shortcuts...")
                steam_installed = {k: g for k, gd, g in steam_sel if g}
                if sc_extra:
                    from detect_games import parse_library_folders, find_installed_games
                    found = find_installed_games(parse_library_folders(self.steam_root), self.steam_root)
                    steam_installed.update({k: found[k] for k in sc_extra if k in found})
                steam_needed = _steam_shortcut_keys(steam_installed, steam_sc_keys)
                gyro_mode = cfg.get_gyro_mode() or "on"
                steam_written = create_shortcuts(
                    installed_games=steam_installed,
                    selected_keys=steam_sc_keys,
                    gyro_mode=gyro_mode,
                    on_progress=lambda msg: self._s.log.emit(msg),
                    steam_root=self.steam_root,
                )
                if isinstance(steam_written, (set, frozenset)):
                    self._fail_ok(sorted(steam_needed - steam_written), "Steam shortcut not created")
            except Exception as ex:
                self._s.log.emit(f"✗  Steam shortcuts failed: {ex}")
                if not steam_needed:
                    steam_needed = _steam_shortcut_keys(
                        {k: g for k, gd, g in steam_sel if g}, steam_sc_keys)
                self._fail_ok(sorted(steam_needed), "Steam shortcut not created")

            # Set default launch option so Steam Deck skips the mode picker
            has_cod4_steam = any(KEY_CLIENT.get(k) in ("cod4r", "iw3sp")
                                for k in steam_keys)
            has_waw_steam = any(k in ("t4sp", "t4mp") for k in steam_keys)
            defaults = {}
            if has_cod4_steam:
                # CoD4 -> Singleplayer. With CoD4R, MP is the main menu's
                # Multiplayer button on this same tile.
                defaults["7940"] = ("7a722f97", "1")
            # WaW keeps Steam's picker for its Plutonium entries
            if defaults:
                try:
                    from wrapper import set_default_launch_option
                    set_default_launch_option(self.steam_root, defaults)
                    self._s.log.emit("✓  Default launch options set (SP mode)")
                except Exception as ex:
                    self._s.log.emit(f"  Launch options skipped: {ex}")
            if has_waw_steam:
                try:
                    from wrapper import clear_default_launch_option
                    clear_default_launch_option(self.steam_root, ["10090"])
                except Exception as ex:
                    self._s.log.emit(f"  WaW launch picker reset skipped: {ex}")

        # --- Steam artwork
        if steam_sel:
            self._s.progress.emit(self._ppct(85), "Applying Steam artwork...")
            try:
                from shortcut import apply_steam_artwork
                self._s.log.emit("Applying custom artwork for multiplayer games...")
                apply_steam_artwork(
                    selected_keys=steam_keys,
                    on_progress=lambda msg: self._s.log.emit(msg)
                )
            except Exception as ex:
                self._s.log.emit(f"  Steam artwork skipped: {ex}")

        # --- Done
        # Games whose client finished after the compat tool step failed are still
        # missing their Proton mapping, whatever their own phase reported.
        self._fail_ok(compat_failed_keys, "GE-Proton compat tool not set")
        _log_to_file("[BREADCRUMB] all phases complete, finishing up")
        self._finish_run(has_own)



# --- InstallScreen ---
class InstallScreen(_BaseInstallScreen):
    def __init__(self, stack):
        super().__init__(stack, "InstallScreen")
        self.selected = []
        self.own_selected = {}
        self.steam_selected = None
        self.force_downgrade_ids = set()



