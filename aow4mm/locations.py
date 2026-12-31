"""Find AoW4 folders independently of the manager's installation."""
import json
import os
from pathlib import Path
import re
import sys
from aow4mm.i18n import tr
from aow4mm import platform_support


class FolderError(ValueError):
    """A location needs user attention before the game can be managed."""


TITLE = "Age of Wonders 4"
APP_ID = "1669000"
KEYS = ("documents", "game", "workshop")
# Extra manual settings stored in folders.json but not shown as folder
# fields; on Linux they override Proton/prefix discovery.
EXTRA_KEYS = ("prefix", "proton")
IS_LINUX = sys.platform.startswith("linux")
LABEL_KEYS = ("folders.documents", "folders.game", "steam.workshop")


def registry(hive, key, value):
    if os.name != "nt":
        return None
    import winreg
    try:
        with winreg.OpenKey(getattr(winreg, hive), key) as handle:
            result = winreg.QueryValueEx(handle, value)[0]
            return Path(os.path.expandvars(result)) if result else None
    except OSError:
        return None


def document_roots():
    # The Windows Documents folder can be redirected, including to OneDrive.
    if os.name == "nt":
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            yield Path(buf.value)
    personal = registry("HKEY_CURRENT_USER",
                        r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
                        "Personal")
    if personal:
        yield personal
    yield Path.home() / "Documents"
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if os.environ.get(name):
            yield Path(os.environ[name]) / "Documents"
    yield Path.home() / "OneDrive/Documents"


def steam_roots():
    if IS_LINUX:
        yield from platform_support.steam_root_candidates()
        return
    for hive, key, name in (
        ("HKEY_CURRENT_USER", r"Software\Valve\Steam", "SteamPath"),
        ("HKEY_LOCAL_MACHINE", r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        ("HKEY_LOCAL_MACHINE", r"SOFTWARE\Valve\Steam", "InstallPath"),
    ):
        root = registry(hive, key, name)
        if root:
            yield root
    yield Path(os.getenv("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam"
    yield Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "Steam"


def suffix_paths(folder, suffix, recursive=False):
    """Entries in folder whose suffix matches case-insensitively.

    Glob patterns are case-sensitive on Linux, so "*.acp" would miss
    "Mod.ACP" there while matching it on Windows. Iterating and comparing
    casefolded suffixes behaves the same on both. Results are deduplicated
    and sorted for a deterministic scan order.
    """
    suffix = suffix.casefold()
    try:
        entries = folder.rglob("*") if recursive else folder.iterdir()
        found = {path for path in entries if path.suffix.casefold() == suffix}
    except OSError:
        return []
    return sorted(found, key=lambda path: (str(path).casefold(), str(path)))


def has_acp(folder):
    return bool(suffix_paths(folder, ".acp"))


def workshop_has_acp(path):
    try:
        return any(folder.is_dir() and folder.name.isdecimal() and has_acp(folder)
                   for folder in path.iterdir())
    except OSError:
        return False


def local_mods_dirs(doc):
    """Existing local mods directories: "mods" and/or "Mods".

    Windows treats the two names as one directory; a case-sensitive
    filesystem can hold both. Return each distinct directory that exists,
    "mods" first, so callers scan deterministically.
    """
    dirs = []
    for name in ("mods", "Mods"):
        candidate = doc / name
        if candidate.is_dir() and not any(candidate.samefile(other) for other in dirs):
            dirs.append(candidate)
    return dirs


def mods_dir(doc):
    """Preferred local mods directory, for writing new local mods."""
    dirs = local_mods_dirs(doc)
    return dirs[0] if dirs else doc / "mods"


def config_text(path):
    return platform_support.config_text(path)


def steam_libraries(roots):
    return platform_support.steam_libraries(roots)


def valid_documents(path):
    if not path.is_dir() or (path / "AOW4.exe").exists():
        return False
    # A stray content_load.json alone is not a reliable identifier.
    if (path / TITLE / "launcher-v2.sqlite").is_file():
        return False
    named = path.name.casefold() == TITLE.casefold()
    return ((named and any((path / name).exists() for name in
                           ("launcher-v2.sqlite", "mods", "Mods", "Config",
                            "game_data.json", "content_load.json")))
            or (bool(local_mods_dirs(path)) and any((path / marker).is_file()
                for marker in ("launcher-v2.sqlite", "content_load.json"))))


def valid_game(path):
    return (path / "AOW4.exe").is_file()


def valid_workshop(path):
    if not path.is_dir():
        return False
    if path.name == APP_ID:
        return True
    if path.name.isdecimal():
        return False
    return workshop_has_acp(path)


def _discover_windows():
    docs = [base / "Paradox Interactive" / TITLE for base in dict.fromkeys(document_roots())]
    doc = next((p for p in docs if valid_documents(p)), docs[0])
    libraries = steam_libraries(steam_roots())
    games = []
    for apps in libraries:
        manifest = config_text(apps / f"appmanifest_{APP_ID}.acf")
        match = re.search(r'"installdir"\s*"([^"]+)"', manifest, re.I)
        if match and Path(match[1]).name == match[1] and match[1] not in (".", ".."):
            games.append(apps / "common" / match[1])
    games.extend(apps / "common" / TITLE for apps in libraries)
    game = next((p for p in games if valid_game(p)), games[0])
    # Prefer the game's own library but support separately located downloads.
    workshops = [p / "workshop/content" / APP_ID for p in dict.fromkeys([game.parent.parent, *libraries])]
    present = [p for p in workshops if p.is_dir()]
    workshop = next((p for p in present if workshop_has_acp(p)), (present or workshops)[0])
    return doc, game, workshop


def discover_install(manual=None):
    """Full install record; on Windows prefix/compatdata/proton are None."""
    manual = manual or {}
    if IS_LINUX:
        return platform_support.discover_install(
            roots=list(steam_roots()), validate_documents=valid_documents,
            proton_override=manual.get("proton"),
            prefix_override=manual.get("prefix"))
    doc, game, workshop = _discover_windows()
    library = game.parent.parent if game.parent.name.casefold() == "common" else None
    return platform_support.Install(
        documents=doc, game=game, workshop=workshop, prefix=None,
        compatdata=None, steam_root=None, proton=None, library=library)


def discover():
    if IS_LINUX:
        install = discover_install()
        return install.documents, install.game, install.workshop
    return _discover_windows()


def overrides(data):
    source = data / "folders.json"
    if not source.is_file():
        return {}
    try:
        paths = json.loads(source.read_text("utf-8-sig"))
        if not isinstance(paths, dict) or not all(isinstance(v, str) for v in paths.values()):
            raise ValueError()
    except ValueError as exc:
        raise FolderError(tr("folders.settings_error")) from exc
    return {name: paths[name] for name in KEYS + EXTRA_KEYS if paths.get(name)}


def resolve(automatic, manual):
    def expanded(key, fallback):
        if key not in manual:
            return fallback
        path = Path(os.path.expandvars(manual[key]))
        # POSIX manual paths may use ~; Windows paths are left untouched.
        return path.expanduser() if os.name != "nt" else path
    doc, game, workshop = (expanded(key, fallback)
                           for key, fallback in zip(KEYS, automatic))
    if "game" in manual and "workshop" not in manual and game.parent.name.casefold() == "common":
        sibling = game.parent.parent / "workshop/content" / APP_ID
        if sibling.is_dir() and (not workshop.is_dir() or workshop_has_acp(sibling)):
            workshop = sibling
    return doc, game, workshop


def problems(paths, manual):
    doc, game, workshop = paths
    errors = []
    if not doc.is_absolute() or not valid_documents(doc):
        errors.append(tr("folders.invalid_documents"))
    if not game.is_absolute() or not valid_game(game):
        errors.append(tr("folders.invalid_game"))
    if "workshop" in manual and (not workshop.is_absolute() or not valid_workshop(workshop)):
        errors.append(tr("folders.invalid_workshop"))
    return errors


def derive_prefix(documents):
    """Prefix owning a Documents dir inside .../pfx/drive_c/..., or None."""
    parts = Path(documents).parts
    for index in range(len(parts) - 1):
        if parts[index] == "pfx" and parts[index + 1] == "drive_c":
            return Path(*parts[:index + 1])
    return None


def configured_install(data):
    """Configured paths plus the install record (prefix for translation).

    A manual documents override that points away from the discovered
    prefix documents drops the discovered prefix (it no longer describes
    the documents folder); the prefix is then derived from the documents
    path itself, unless a manual prefix override was given.
    """
    manual = overrides(data)
    install = discover_install(manual)
    paths = resolve((install.documents, install.game, install.workshop), manual)
    issues = problems(paths, manual)
    if issues:
        raise FolderError("\n".join(issues))
    if "prefix" not in manual and paths[0] != install.documents:
        prefix = derive_prefix(paths[0])
        install = platform_support.Install(
            documents=paths[0], game=paths[1], workshop=paths[2],
            prefix=prefix,
            compatdata=prefix.parent if prefix else None,
            steam_root=install.steam_root, proton=install.proton,
            library=install.library)
    return paths, install


def configured(data):
    return configured_install(data)[0]

