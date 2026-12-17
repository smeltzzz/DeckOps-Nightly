"""Shared, Qt-independent DeckOps palette.

The Linux app and the PyQt5 offline launcher both import this module so the
shipped launcher has the same visual identity as the main window.
"""

# Warm charcoal foundations; faction colors are accents, never body surfaces.
# The high-contrast palette is selected before Qt imports the UI modules, from
# DECKOPS_HIGH_CONTRAST (set by main.py when the saved preference is on).
import os as _os
_HIGH_CONTRAST = _os.environ.get("DECKOPS_HIGH_CONTRAST") == "1"

C_BG = "#000000" if _HIGH_CONTRAST else "#1B1A19"
C_CARD = "#101010" if _HIGH_CONTRAST else "#252523"
C_SURFACE = "#1C1C1C" if _HIGH_CONTRAST else "#2C2B28"
# Dividers and control borders: 3:1+ against surfaces for WCAG 1.4.11.
C_LINE = "#C8C8C8" if _HIGH_CONTRAST else "#78756A"
C_TEXT = "#FFFFFF"
C_DIM = "#E8E8E8" if _HIGH_CONTRAST else "#C4C0B8"
C_IW = "#45E060" if _HIGH_CONTRAST else "#01AD10"       # Modern Warfare
C_TREY = "#FFA033" if _HIGH_CONTRAST else "#F96800"     # Black Ops / Nightly
C_DARK_BTN = "#2B2B2B" if _HIGH_CONTRAST else "#3B3934"
C_RED_BTN = "#B43C3C" if _HIGH_CONTRAST else "#963535"  # distinct from faction orange
C_BLUE_BTN = C_DARK_BTN  # Compatibility alias; no blue in the palette.
C_FOCUS = "#FFFFFF"
