"""
Interface text in two languages, switchable without a restart.

A language switch doesn't rebuild the page. Instead an element is created
through bind(), which remembers which text key (and which property) it shows;
switching the language re-sets every bound element and calls each on_change
listener, for text that is assembled at render time from t().

NiceGUI builds the page again for every browser tab, while this module is
imported once, so elements of closed tabs are dropped (they are marked
deleted) rather than updated.

Strings live in locales/<language>.json, one flat key → text map per
language. A key missing from a language falls back to English.
"""
from __future__ import annotations

import json
import locale
from pathlib import Path
from typing import Callable

LOCALES = Path(__file__).with_name("locales")
LANGUAGES = {"en": "English", "ru": "Русский"}
DEFAULT = "en"

_strings = {lang: json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8")) for lang in LANGUAGES}
_language = DEFAULT
_bound: list[tuple[object, str, str, dict]] = []
_listeners: list[tuple[Callable[[], None], object]] = []


def system_language() -> str:
    code = (locale.getlocale()[0] or "").lower()
    return "ru" if code.startswith(("ru", "russian")) else DEFAULT


def load(state_path: Path) -> str:
    """The saved choice, or the system's language the first time."""
    global _language
    saved = json.loads(state_path.read_text(encoding="utf-8")).get("language") if state_path.is_file() else None
    _language = saved if saved in LANGUAGES else system_language()
    return _language


def current() -> str:
    return _language


def t(key: str, **values) -> str:
    text = _strings[_language].get(key, _strings[DEFAULT].get(key, key))
    return text.format(**values) if values else text


def _apply(element, key: str, prop: str, values: dict) -> None:
    text = t(key, **values)
    if prop == "text":
        element.set_text(text)
    else:
        element.props[prop] = text
        element.update()


def _alive(element) -> bool:
    return not getattr(element, "is_deleted", False)


def bind(element, key: str, prop: str = "text", **values):
    """Shows t(key) on the element now and after every language switch.
    `prop` is "text" for labels and buttons, or a Quasar prop like "label"."""
    _bound[:] = [entry for entry in _bound if _alive(entry[0])]
    _bound.append((element, key, prop, values))
    _apply(element, key, prop, values)
    return element


def on_change(listener: Callable[[], None], owner=None) -> None:
    """Calls the listener after every switch, until `owner` (an element of
    the tab that registered it) is deleted."""
    _listeners[:] = [entry for entry in _listeners if _alive(entry[1])]
    _listeners.append((listener, owner))


def set_language(language: str, state_path: Path) -> None:
    global _language
    if language not in LANGUAGES:
        raise ValueError(f"unknown language {language!r}")
    _language = language
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    state_path.write_bytes(json.dumps({**state, "language": language}, ensure_ascii=False).encode("utf-8"))
    _bound[:] = [entry for entry in _bound if _alive(entry[0])]
    _listeners[:] = [entry for entry in _listeners if _alive(entry[1])]
    for element, key, prop, values in _bound:
        _apply(element, key, prop, values)
    for listener, _owner in _listeners:
        listener()
