"""Small translation catalog foundation.

Strings live in assets/locales/<locale>.json. Missing keys fall back to the
English catalog, so an incomplete translation never blanks the UI.
"""

import json
import os

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LOCALES_DIR = os.path.join(_PROJECT_ROOT, "assets", "locales")
_locale = None
_catalog = None
_fallback = None


def _load(name: str) -> dict:
    if not name or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in name):
        return {}
    path = os.path.join(_LOCALES_DIR, f"{name}.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _ensure_loaded():
    global _locale, _catalog, _fallback
    if _catalog is not None:
        return
    _fallback = _load("en")
    requested = os.environ.get("DECKOPS_LOCALE", "en").strip() or "en"
    _locale = requested
    if requested == "en":
        _catalog = _fallback
    else:
        translated = _load(requested)
        _catalog = {**_fallback, **translated}


def set_locale(locale: str):
    """Reset the lazy catalog (mainly for tests/startup)."""
    global _locale, _catalog
    os.environ["DECKOPS_LOCALE"] = locale or "en"
    _locale = None
    _catalog = None


def get_locale() -> str:
    _ensure_loaded()
    return _locale or "en"


def ntr(singular_key: str, plural_key: str, n: int, **values) -> str:
    """Plural-aware lookup using two catalog keys and ``{p0}``-style values."""
    values.setdefault("n", n)
    return tr(singular_key if n == 1 else plural_key, **values)


def tr(key: str, **values) -> str:
    _ensure_loaded()
    text = _catalog.get(key)
    if text is None:
        text = _fallback.get(key, key)
    if values:
        try:
            return str(text).format(**values)
        except (KeyError, ValueError, IndexError):
            return str(text)
    return str(text)
