"""Interface language (#65), without Qt.

The source code is in English: every text shown to the user goes through `tr` (or `ntr` for
text that depends on a number), and the English text itself is the key. Each other language is
a dictionary `piedf/locales/<code>.json`, English text → translated text, separate from the
logic: adding a language means adding a file. A text missing from a dictionary stays in English.

    {"_language": "Italiano",
     "Save": "Salva",
     "Saved in {name}": "Salvato in {name}",
     "{n} page": ["{n} pagina", "{n} pagine"]}

Placeholders (`{name}`) are filled by `tr(text, name=...)`; with no arguments the text is
returned as it is (braces included). Plural entries are a list indexed by `plural_index`.

Which language: `PIEDF_LANG` in the environment (the checks set it), then `ui/language` in
`settings.ini` ("auto" or missing = the system language, English if there is no dictionary for
it). The GUI resolves it once, at the first `tr`, and writes it to `PIEDF_LANG`, so the worker
processes ("spawn": render, print, seal…) inherit it without reading settings or Qt. A change
in the menu applies from the next start.
"""
import json
import locale
import os
import sys
from pathlib import Path

ENV = "PIEDF_LANG"
DEFAULT = "en"
LOCALES = Path(__file__).parent / "locales"
SETTING = "ui/language"
AUTO = "auto"

_strings: dict | None = None
_language: str | None = None


def available() -> dict[str, str]:
    """Language code → its own name, English first, then the dictionaries in `locales/`."""
    result = {DEFAULT: "English"}
    for path in sorted(LOCALES.glob("*.json")):
        try:
            name = json.loads(path.read_text(encoding="utf-8")).get("_language", path.stem)
        except (OSError, ValueError):
            continue
        result[path.stem] = name
    return result


def system_language() -> str:
    """Two-letter code of the system language ("it", "en"…), "" if unknown."""
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            buf = ctypes.create_unicode_buffer(85)  # display language, not the regional format
            if kernel32.LCIDToLocaleName(kernel32.GetUserDefaultUILanguage(), buf, len(buf), 0):
                return buf.value.split("-")[0].lower()
        except (AttributeError, OSError):
            pass
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var, "")
        if value and value not in ("C", "POSIX") and not value.startswith("C."):
            return value.split("_")[0].split(".")[0].lower()
    try:
        code = locale.getlocale()[0] or ""
    except ValueError:
        code = ""
    return code.split("_")[0].lower()


def saved_choice() -> str:
    """The choice in `settings.ini` ("auto" if none). Reads the file without Qt."""
    try:
        from piedf import paths
        import configparser
        ini = paths.data_dir() / "settings.ini"
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(ini, encoding="utf-8")
        section, key = SETTING.split("/")
        return parser.get(section, key, fallback=AUTO).strip() or AUTO
    except Exception:  # unreadable settings: the system language
        return AUTO


def resolve(choice: str | None = None, use_env: bool = True) -> str:
    """The language to use: the environment, then the choice, then the system; never missing."""
    langs = available()
    env = os.environ.get(ENV, "").strip().lower() if use_env else ""
    if env in langs:
        return env
    if choice is None:
        choice = saved_choice()
    if choice in langs:
        return choice
    system = system_language()
    return system if system in langs else DEFAULT


def set_language(code: str) -> None:
    """Use `code` from now on in this process and in the processes it starts."""
    global _strings, _language
    _language = code if code in available() else DEFAULT
    _strings = {}
    if _language != DEFAULT:
        try:
            _strings = json.loads((LOCALES / f"{_language}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _strings = {}
    os.environ[ENV] = _language


def language() -> str:
    if _language is None:
        set_language(resolve())
    return _language


def plural_index(n: int, lang: str | None = None) -> int:
    """Index of the plural form: 0 for one, 1 for the others (English, Italian and most
    European languages; a language with other rules adds its own here)."""
    return 0 if abs(n) == 1 else 1


def tr(text: str, **values) -> str:
    """`text` (English) in the interface language, with the `{placeholders}` filled."""
    if _strings is None:
        language()
    out = _strings.get(text, text)
    if not isinstance(out, str):
        out = text
    return out.format(**values) if values else out


def ntr(one: str, other: str, n: int, **values) -> str:
    """Text that depends on `n`: `one` for 1, `other` for the rest; `{n}` is filled too."""
    if _strings is None:
        language()
    forms = _strings.get(one)
    if isinstance(forms, list) and forms:
        out = forms[min(plural_index(n, _language), len(forms) - 1)]
    else:
        out = one if plural_index(n, DEFAULT) == 0 else other
    return out.format(n=n, **values)


def N_(text: str) -> str:
    """Marks a text to translate later with `tr(variable)` (constants defined at import)."""
    return text
