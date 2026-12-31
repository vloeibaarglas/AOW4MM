"""Pure host <-> Wine path translation for a Proton prefix.

This module is deliberately unintegrated (port commit C2): it knows how to
read a prefix ``dosdevices`` directory and translate paths in both
directions, but nothing in the application calls it yet.  Wiring it into
``content_load.json`` and ``launcher-v2.sqlite`` handling is a later commit.

Design decisions:

- Stdlib only, no Qt, no subprocess.  In particular we never shell out to
  ``winepath``: it may not be installed and it does not know about
  Proton's transient drives.
- ``to_wine`` emits backslash-separated, uppercase-drive paths
  (``C:\\users\\steamuser\\...``, ``Z:\\home\\...``), matching the form the
  Paradox launcher writes on Windows.
- ``to_wine`` never emits ``S:``.  Proton's ``s:`` game drive is transient
  (created at launch, removed on exit) and serializing it would persist a
  path that stops resolving; it also double-mounts Workshop mods in
  Paradox engines.  Incoming ``S:`` paths still translate generically
  through ``from_wine`` when the mapping exists.
- ``to_wine`` prefers ``C:`` for paths inside the prefix, otherwise the
  longest matching drive target wins (so a custom drive mapping a Steam
  library beats the catch-all ``Z:`` -> ``/``).
- Invalid input raises ``ValueError`` in both directions rather than
  returning ``None`` or guessing: relative host paths, host paths outside
  every drive, drive-relative Wine paths (``C:foo``), UNC paths
  (``\\\\server\\share``), plain POSIX paths passed to ``from_wine``,
  unknown drive letters, and ``..`` components in Wine paths.
- ``from_wine`` resolves each component case-insensitively against the
  real filesystem where it exists (``Mods`` vs ``mods``), and preserves
  the non-existent tail verbatim.  If several entries differ only by
  case, an exact-case match wins; otherwise the first in sorted order is
  used, deterministically.
- Host paths are normalized with ``os.path.abspath`` (lexical), not
  resolved through symlinks, so round-trips preserve the caller's
  spelling of the prefix path.  Callers should pass canonical paths.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Union

__all__ = ["DriveMap", "parse_dosdevices", "to_wine", "from_wine",
           "to_host", "basename"]

# Drives that exist only transiently and must never be serialized.
_NEVER_EMIT = frozenset({"S"})

PrefixLike = Union[str, os.PathLike, "DriveMap"]


@dataclass(frozen=True)
class DriveMap:
    """Drive letter (uppercase, no colon) -> host directory it maps to."""

    drives: Mapping[str, Path] = field(default_factory=dict)

    def __contains__(self, letter: str) -> bool:
        return letter.upper() in self.drives

    def __getitem__(self, letter: str) -> Path:
        return self.drives[letter.upper()]

    def get(self, letter: str, default=None):
        return self.drives.get(letter.upper(), default)


def parse_dosdevices(prefix: Union[str, os.PathLike]) -> DriveMap:
    """Read ``<prefix>/dosdevices`` symlinks into a :class:`DriveMap`.

    ``prefix`` may also be the ``dosdevices`` directory itself.  Only
    single-letter entries (``c:``, ``z:``, custom drives) that are
    symlinks are considered; device entries (``c::``), plain files, and
    anything else are ignored.  A missing ``dosdevices`` directory yields
    an empty map rather than raising, so callers can treat "no prefix"
    and "empty prefix" uniformly; translation then fails with
    ``ValueError`` because no drive matches.
    """
    root = Path(prefix)
    dosdevices = root if root.name == "dosdevices" else root / "dosdevices"
    drives: dict[str, Path] = {}
    try:
        entries = sorted(os.listdir(dosdevices))
    except OSError:
        return DriveMap(drives)
    for entry in entries:
        if len(entry) != 2 or entry[1] != ":" or not entry[0].isalpha():
            continue
        link = dosdevices / entry
        if not link.is_symlink():
            continue
        target = os.readlink(link)
        if not os.path.isabs(target):
            target = os.path.join(str(dosdevices), target)
        drives[entry[0].upper()] = Path(os.path.abspath(target))
    return DriveMap(drives)


def _as_map(prefix: PrefixLike) -> DriveMap:
    if isinstance(prefix, DriveMap):
        return prefix
    return parse_dosdevices(prefix)


def _relative_parts(path: Path, target: Path):
    """Parts of ``path`` relative to ``target``, or None if not under it."""
    try:
        rel = path.relative_to(target)
    except ValueError:
        return None
    return rel.parts


def to_wine(host_path: Union[str, os.PathLike], prefix: PrefixLike) -> str:
    """Translate an absolute host path to a Wine drive path.

    ``prefix`` is the Proton prefix directory (or a pre-parsed
    :class:`DriveMap`).  Raises ``ValueError`` for relative paths and for
    paths outside every mapped drive (possible only when no catch-all
    drive such as ``Z:`` -> ``/`` exists).
    """
    raw = os.fspath(host_path)
    if not os.path.isabs(raw):
        raise ValueError(f"host path must be absolute: {raw!r}")
    host = Path(os.path.abspath(raw))
    drives = _as_map(prefix).drives

    # In-prefix paths always serialize as C:, even if a custom drive maps
    # a subdirectory of drive_c more specifically.
    if "C" in drives:
        parts = _relative_parts(host, drives["C"])
        if parts is not None:
            return "C:\\" + "\\".join(parts) if parts else "C:\\"

    best_letter = None
    best_parts = None
    for letter in sorted(drives):
        if letter in _NEVER_EMIT:
            continue
        parts = _relative_parts(host, drives[letter])
        if parts is None:
            continue
        # Longest target wins; sorted() iteration makes ties deterministic.
        if best_letter is None or len(str(drives[letter])) > len(
                str(drives[best_letter])):
            best_letter, best_parts = letter, parts
    if best_letter is None:
        raise ValueError(f"host path is outside every mapped drive: {raw!r}")
    if not best_parts:
        return f"{best_letter}:\\"
    return f"{best_letter}:\\" + "\\".join(best_parts)


def _split_wine(wine_path: str):
    """Validate a Wine drive path, returning (letter, components)."""
    if not isinstance(wine_path, str) or not wine_path:
        raise ValueError(f"not a Wine drive path: {wine_path!r}")
    if wine_path.startswith(("\\\\", "//")):
        raise ValueError(f"UNC paths are not supported: {wine_path!r}")
    if len(wine_path) < 3 or wine_path[1] != ":" or not wine_path[0].isalpha():
        raise ValueError(f"not a Wine drive path: {wine_path!r}")
    if wine_path[2] not in "\\/":
        raise ValueError(
            f"drive-relative paths are not supported: {wine_path!r}")
    components = []
    for part in wine_path[2:].replace("/", "\\").split("\\"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError(
                f"'..' components are not supported: {wine_path!r}")
        components.append(part)
    return wine_path[0].upper(), components


def from_wine(wine_path: str, prefix: PrefixLike) -> Path:
    """Translate a Wine drive path back to a host path.

    Accepts both slash styles and any drive-letter case.  Components are
    matched case-insensitively against the filesystem where they exist;
    the first non-existent component and everything after it are appended
    verbatim.  Raises ``ValueError`` for malformed paths and unknown
    drive letters (including a transient ``s:`` that no longer exists).
    """
    letter, components = _split_wine(wine_path)
    drives = _as_map(prefix).drives
    if letter not in drives:
        raise ValueError(f"unknown drive letter {letter!r}: {wine_path!r}")
    current = drives[letter]
    for index, component in enumerate(components):
        exact = current / component
        if exact.exists() or exact.is_symlink():
            current = exact
            continue
        match = None
        try:
            names = sorted(os.listdir(current))
        except OSError:
            names = []
        for name in names:
            if name.casefold() == component.casefold():
                match = name
                break
        if match is None:
            # Non-existent tail: preserve it exactly as written.
            return current.joinpath(*components[index:])
        current = current / match
    return current


# Report terminology alias; from_wine is the primary name.
to_host = from_wine


def basename(wine_path: str) -> str:
    """Final component of a Wine or host path, splitting on both slashes.

    ``Path("C:\\\\...\\\\mods\\\\Foo").name`` on Linux returns the whole
    string because POSIX paths do not split on backslashes; local-mod
    identity keys must not be derived that way.
    """
    trimmed = wine_path.rstrip("\\/")
    if not trimmed:
        return ""
    return trimmed.replace("/", "\\").rsplit("\\", 1)[-1]
