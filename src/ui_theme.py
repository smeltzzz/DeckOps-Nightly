"""Shared, Qt-independent DeckOps palette.

The Linux app and the PyQt5 offline launcher both import this module so the
shipped launcher has the same visual identity as the main window.
"""

# Warm charcoal foundations; faction colors are accents, never body surfaces.
C_BG = "#1B1A19"
C_CARD = "#252523"
C_SURFACE = "#2C2B28"
# Dividers and control borders: ≥3:1 against C_BG/C_CARD/C_SURFACE so input,
# checkbox and slider boundaries meet WCAG 1.4.11 non-text contrast (the old
# #59574F measured 1.96-2.4:1). Still a muted warm gray, just legible.
C_LINE = "#78756A"
C_TEXT = "#FFFFFF"
C_DIM = "#C4C0B8"
C_IW = "#01AD10"       # Modern Warfare
C_TREY = "#F96800"     # Black Ops / Nightly
C_DARK_BTN = "#3B3934"
C_RED_BTN = "#963535"  # Destructive actions remain distinct from faction orange.
C_BLUE_BTN = C_DARK_BTN  # Compatibility alias; no blue in the palette.
C_FOCUS = "#FFFFFF"
