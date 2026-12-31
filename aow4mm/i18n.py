"""Keyed application text shared by the desktop and non-Qt modules."""
import json
from pathlib import Path
from string import Formatter


ENGLISH = json.loads((Path(__file__).resolve().parent.parent / "locales/en.json").read_text("utf-8-sig"))
LEGACY = "data/translation"
_strings = ENGLISH


def placeholders(template):
    """Allow only simple named fields, with no attribute access or format specs."""
    fields = set()
    for _, name, spec, conversion in Formatter().parse(template):
        if name is not None:
            if not name.isidentifier() or spec or conversion:
                raise ValueError(template)
            fields.add(name)
    return fields


def read_translation(path):
    """Keep valid overrides only. An empty result is not a selectable language."""
    try:
        overrides = json.loads(path.read_text("utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(overrides, dict):
        return {}
    valid = {}
    for key, value in overrides.items():
        if key not in ENGLISH or not isinstance(value, str) or not value.strip():
            continue
        try:
            if placeholders(value) == placeholders(ENGLISH[key]):
                valid[key] = value
        except ValueError:
            continue
    return valid


def languages(root, data=None):
    """Discover loose catalogs beside app.py or the portable executable."""
    catalogs = {"en": ENGLISH}
    for path in sorted((root / "locales").glob("*.json")):
        code = path.stem.casefold()
        if code == "en" or not path.is_file():
            continue
        overrides = read_translation(path)
        if overrides:
            if overrides.get("language.name") in (None, ENGLISH["language.name"]):
                overrides["language.name"] = path.stem
            catalogs[code] = overrides
    # Preserve the original single-file override until a language is explicitly chosen.
    legacy = read_translation((data or root / "data") / "translation.json")
    if legacy:
        if legacy.get("language.name") in (None, ENGLISH["language.name"]):
            legacy["language.name"] = ENGLISH["language.custom"]
        catalogs[LEGACY] = legacy
    return catalogs


def select_language(catalogs, code=None):
    if code is None:
        code = LEGACY
    if not isinstance(code, str) or code not in catalogs:
        code = "en"
    global _strings
    _strings = ENGLISH | catalogs[code]
    return code


def load_translation(path):
    """Apply a single optional translation directly."""
    global _strings
    _strings = ENGLISH | read_translation(path)


def tr(key, **values):
    return _strings[key].format_map(values)


class Message:
    """Keep scan and session messages translatable until they are displayed."""
    def __init__(self, key, **values):
        self.key = key
        self.values = values

    def __str__(self):
        return tr(self.key, **self.values)
