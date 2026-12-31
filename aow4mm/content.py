"""Compare what mods change with the game's own content. Read-only.

A mod stores a complete copy of each game entry it edits, so its version can
be compared with the current game or with another mod, property by property.
Properties only have numbers in the files, but most values refer to other
content by name.
"""
from collections import Counter
from functools import lru_cache
from pathlib import Path
import struct

from aow4mm.library import ENTRY_ID, fields, pack_entries, package, suffix_paths, u32

UNREADABLE = (IndexError, KeyError, ValueError, struct.error)


def texts(data):
    """Length-prefixed readable strings, without internal IDs."""
    found = []
    pos = 0
    while pos + 7 <= len(data):
        size = u32(data, pos)
        raw = data[pos+4:pos+4+size] if 3 <= size <= 4096 else b""
        if raw and len(raw) == size and min(raw) >= 32:
            try:
                text = raw.decode("utf-8").strip()
            except UnicodeDecodeError:
                pos += 1
                continue
            if any(c.isalpha() for c in text) and not ENTRY_ID.match(text) and not text.upper().endswith(".RPK"):
                found.append(text)
            pos += 4 + size
        else:
            pos += 1
    return found


def properties(data):
    """Raw value of each property, keyed by (class code, property number)."""
    layers = sorted((pos, code) for code, pos in fields(data, 4).items() if code > 255)
    result = {}
    for i, (pos, code) in enumerate(layers):
        end = layers[i+1][0] if i + 1 < len(layers) else len(data)
        # Empty properties share the position of the next one. The stable sort
        # keeps file order, so only the last of them owns the data.
        table = sorted(fields(data, pos).items(), key=lambda item: item[1])
        for (number, start), stop in zip(table, [start for _, start in table[1:]] + [end]):
            result[code, number] = data[start:stop]
    return result


def _number(raw):
    if len(raw) == 1:
        return raw[0]
    whole = struct.unpack("<i", raw)[0]
    real = struct.unpack("<f", raw)[0]
    return round(real, 4) if abs(whole) > 1_000_000 and 1e-4 < abs(real) < 1e7 else whole


def compare(old, new):
    """What new has and lacks compared with old; None if unreadable."""
    try:
        before, after = properties(old), properties(new)
    except UNREADABLE:
        return None
    result = dict(added=[], removed=[], numbers=[], other=0)
    added, removed = Counter(), Counter()
    for key in sorted(before.keys() | after.keys()):
        a, b = before.get(key), after.get(key)
        if a == b:
            continue
        had, has = Counter(texts(a or b"")), Counter(texts(b or b""))
        if had != has:
            added += has - had
            removed += had - has
        elif a and b and len(a) == len(b) and len(a) in (1, 4):
            result["numbers"].append((key[1], _number(a), _number(b)))
        else:
            result["other"] += 1
    # A value moved between properties is not a difference worth listing.
    result["added"], result["removed"] = list(added - removed), list(removed - added)
    return result


class Content:
    """Entries of the game and of installed mods, read when first needed."""

    def __init__(self, library):
        self.library = library
        self.game_file = lru_cache(16)(self._game_file)
        self.edits = lru_cache(16)(self._edits)

    def _game_file(self, file):
        entries = {}
        for path in self.library.packs.get(file, ()):
            try:
                entries.update(pack_entries(path.read_bytes()))
            except (OSError, ValueError):
                continue
        return entries

    def game(self, file, uid):
        entry = self.game_file(file).get(uid)
        return entry[1] if entry else None

    def _edits(self, key):
        found = {}
        for path in self._files(key, ".acp"):
            try:
                package(path.read_bytes(), found)
            except OSError:
                continue
        return found

    def _files(self, key, suffix):
        folder = self.library.mods.get(key, {}).get("path")
        return suffix_paths(Path(folder), suffix, recursive=suffix == ".rpk") if folder else []

    def added(self, key):
        """Names of the mod's own content by pack, and unreadable packs."""
        packs, unreadable = {}, []
        for path in self._files(key, ".rpk"):
            try:
                names = [name for name, _ in pack_entries(path.read_bytes()).values()]
            except (OSError, ValueError):
                unreadable.append(path.name)
                continue
            if names:
                packs.setdefault(path.stem, []).extend(names)
        return packs, unreadable
