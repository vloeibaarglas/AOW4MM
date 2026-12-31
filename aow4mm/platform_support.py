"""Platform-specific installation discovery.

On Linux, Age of Wonders 4 has no native build: Steam runs the Windows
build through Proton. The game and Workshop content live in a Steam
library, while the Paradox data directory (launcher-v2.sqlite,
content_load.json, local mods) lives inside the Proton prefix under
steamapps/compatdata/1669000/pfx. This module finds those locations and
the Proton build Steam assigned to the game. It also builds the Linux
launch-backend commands and scans /proc for the running game; the
session state machine that consumes both lives in manager.py.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shlex
import sys

TITLE = "Age of Wonders 4"
APP_ID = "1669000"

# Steam's own Proton builds use internal names in CompatToolMapping that do
# not always match their directory names.
PROTON_ALIASES = {
    "proton_experimental": ("Proton - Experimental",),
    "proton_hotfix": ("Proton Hotfix",),
}


@dataclass(frozen=True)
class Install:
    documents: Path          # Paradox data dir (host path; inside prefix on Linux)
    game: Path               # .../common/Age of Wonders 4 (host path)
    workshop: Path           # .../workshop/content/1669000 (host path)
    prefix: Path | None      # compatdata/1669000/pfx (Linux only)
    compatdata: Path | None  # compatdata/1669000 (Linux only)
    steam_root: Path | None  # Steam root owning the game library
    proton: Path | None      # assigned Proton build directory (Linux only)
    library: Path | None = None  # <library>/steamapps holding the game


def config_text(path):
    try:
        return path.read_text("utf-8-sig", errors="replace")
    except OSError:
        return ""


def steam_libraries(roots):
    # Steam's current VDF uses a "path" field. Old libraries use numeric keys.
    libraries = []
    for root in dict.fromkeys(roots):
        libraries.append(root / "steamapps")
        for source in ("steamapps/libraryfolders.vdf", "config/libraryfolders.vdf"):
            for value in re.findall(r'^\s*"(?:path|\d+)"\s*"([^"]+)"',
                                    config_text(root / source), re.M | re.I):
                base = Path(value.replace("\\\\", "\\"))
                if base.is_absolute():
                    libraries.append(base / "steamapps")
    return list(dict.fromkeys(libraries))


def steam_root_candidates(home=None):
    """Linux Steam roots in preference order, before existence checks."""
    home = Path(home) if home is not None else Path.home()
    return [
        home / ".local/share/Steam",
        home / ".steam/steam",
        home / ".steam/root",
        # Flatpak: sources disagree on the exact path; probe both.
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
        home / ".var/app/com.valvesoftware.Steam/data/Steam",
        home / "snap/steam/common/.local/share/Steam",
    ]


def _canonical(path):
    try:
        return Path(path).resolve()
    except OSError:
        return Path(path)


def _dedupe(paths):
    seen = {}
    for path in paths:
        seen.setdefault(_canonical(path), _canonical(path))
    return list(seen.values())


def _expand(value):
    return Path(os.path.expandvars(str(value))).expanduser()


def prefix_documents(prefix):
    return (Path(prefix) / "drive_c/users/steamuser/Documents"
            / "Paradox Interactive" / TITLE)


def _documents_look_valid(documents):
    return documents.is_dir() and any(
        (documents / name).exists()
        for name in ("launcher-v2.sqlite", "mods", "Mods", "Config",
                     "game_data.json", "content_load.json"))


def _vdf_block(text, key):
    """Return the brace block following a quoted VDF key, or None."""
    match = re.search(r'"%s"\s*\{' % re.escape(key), text, re.I)
    if not match:
        return None
    depth, quoted, escaped = 0, False, False
    for index in range(match.end() - 1, len(text)):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\" and quoted:
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char == "{":
            depth += 1
        elif not quoted and char == "}":
            depth -= 1
            if depth == 0:
                return text[match.end():index]
    return None


def compat_tool_name(steam_roots, app_id=APP_ID):
    """Proton internal name Steam assigned to app_id, global fallback."""
    for root in steam_roots:
        block = _vdf_block(config_text(Path(root) / "config/config.vdf"),
                           "CompatToolMapping")
        if block is None:
            continue
        for key in (app_id, "0", "default"):
            entry = _vdf_block(block, key)
            if entry is None:
                continue
            match = re.search(r'"name"\s*"([^"]+)"', entry, re.I)
            if match and match[1].strip():
                return match[1].strip()
    return None


def _normalize(name):
    return re.sub(r"[^a-z0-9]+", "", name.casefold())


def _proton_candidates(steam_roots, libraries, extra_dirs):
    candidates = []
    for root in steam_roots:
        tools = Path(root) / "compatibilitytools.d"
        if tools.is_dir():
            candidates.extend(sorted(p for p in tools.iterdir() if p.is_dir()))
    for extra in extra_dirs or (Path("/usr/share/steam/compatibilitytools.d"),):
        extra = Path(extra)
        if extra.is_dir():
            candidates.extend(sorted(p for p in extra.iterdir() if p.is_dir()))
    for library in libraries:
        common = Path(library) / "common"
        if common.is_dir():
            candidates.extend(sorted(
                p for p in common.glob("Proton*") if p.is_dir()))
    return [p for p in _dedupe(candidates) if (p / "proton").is_file()]


def _internal_names(proton_dir):
    block = _vdf_block(config_text(Path(proton_dir) / "compatibilitytool.vdf"),
                       "compat_tools")
    if block is None:
        return ()
    return tuple(re.findall(r'"([^"]+)"\s*\{', block))


def resolve_proton(name, steam_roots, libraries, extra_dirs=None):
    """Resolve a CompatToolMapping name to a Proton build directory."""
    if not name:
        return None
    aliases = list(PROTON_ALIASES.get(name.casefold(), ()))
    numbered = re.fullmatch(r"proton_(\d+)", name.casefold())
    if numbered:
        aliases += [f"Proton {numbered[1]}.0", f"Proton {numbered[1]}"]
    wanted = {_normalize(name)} | {_normalize(alias) for alias in aliases}
    for candidate in _proton_candidates(steam_roots, libraries, extra_dirs):
        if _normalize(candidate.name) in wanted:
            return candidate
        if any(_normalize(internal) in wanted
               for internal in _internal_names(candidate)):
            return candidate
    return None


def _override_proton(value):
    path = _expand(value)
    return path.parent if path.name == "proton" else path


def _override_prefix(value):
    path = _expand(value)
    if path.name == "pfx":
        return path, path.parent
    if (path / "pfx").is_dir() or path.name == APP_ID:
        return path / "pfx", path
    return path, path.parent


def discover_install(roots=None, home=None, validate_documents=None,
                     proton_override=None, prefix_override=None,
                     extra_proton_dirs=None):
    """Find the AoW4 install on Linux Steam/Proton.

    roots defaults to the known Linux Steam locations that exist.
    validate_documents, when given, decides whether a prefix Documents
    directory is the real Paradox data dir; otherwise marker files are
    checked. proton_override and prefix_override are manual settings and
    win over discovery.
    """
    if roots is None:
        candidates = steam_root_candidates(home)
        roots = [p for p in candidates if p.is_dir()] or candidates[:1]
    roots = _dedupe([Path(root) for root in roots])

    libraries = []  # (steam_root, steamapps dir), canonical, deduped
    seen = set()
    for root in roots:
        for library in steam_libraries([root]):
            canonical = _canonical(library)
            if canonical not in seen:
                seen.add(canonical)
                libraries.append((root, canonical))

    games = []  # (steam_root, library, game dir), manifest matches first
    for root, library in libraries:
        manifest = config_text(library / f"appmanifest_{APP_ID}.acf")
        match = re.search(r'"installdir"\s*"([^"]+)"', manifest, re.I)
        if match and Path(match[1]).name == match[1] and match[1] not in (".", ".."):
            games.append((root, library, library / "common" / match[1]))
    games.extend((root, library, library / "common" / TITLE)
                 for root, library in libraries)
    steam_root, library, game = next(
        (entry for entry in games if (entry[2] / "AOW4.exe").is_file()),
        games[0])

    # Prefer the game's own library but support separately located downloads.
    ordered = [library] + [lib for _, lib in libraries if lib != library]
    workshops = [lib / "workshop/content" / APP_ID for lib in ordered]
    present = [p for p in workshops if p.is_dir()]
    workshop = next((p for p in present if any(p.glob("*/*.acp"))),
                    (present or workshops)[0])

    if prefix_override:
        prefix, compatdata = _override_prefix(prefix_override)
    else:
        # Prefixes normally live in the game's library, but can lag behind
        # in a previous library after a move; probe the game library first.
        found = [lib / "compatdata" / APP_ID for lib in ordered
                 if (lib / "compatdata" / APP_ID / "pfx").is_dir()]
        valid = validate_documents or _documents_look_valid
        compatdata = next(
            (p for p in found if valid(prefix_documents(p / "pfx"))),
            found[0] if found else library / "compatdata" / APP_ID)
        prefix = compatdata / "pfx"
    documents = prefix_documents(prefix)

    if proton_override:
        proton = _override_proton(proton_override)
    else:
        ordered_roots = [steam_root] + [r for r in roots if r != steam_root]
        proton = resolve_proton(
            compat_tool_name(ordered_roots), ordered_roots,
            [lib for _, lib in libraries], extra_proton_dirs)

    return Install(documents=documents, game=game, workshop=workshop,
                   prefix=prefix, compatdata=compatdata,
                   steam_root=steam_root, proton=proton, library=library)


# --- Launch backends and process detection (C6) ---

BACKENDS = ("proton", "umu", "applaunch")

# Gamescope renders the game at output / divisor and scales the result up,
# so its filters work with any game. The divisors are AMD's FSR 1 presets.
RENDER_SCALES = {"native": 1.0, "ultra": 1.3, "quality": 1.5,
                 "balanced": 1.7, "performance": 2.0}
FILTERS = ("fsr", "nis", "linear", "nearest")
SHARPENING_FILTERS = ("fsr", "nis")
WINDOW_MODES = {"fullscreen": ["-f"], "borderless": ["-b"], "windowed": []}
# Proton variables that swap a game's own upscaler libraries for newer ones.
# They cannot add an upscaler to a game that has none.
UPSCALERS = {"off": {}, "dlss": {"PROTON_DLSS_UPGRADE": "1"},
             "fsr4": {"PROTON_FSR4_UPGRADE": "1"}}
MAX_PIXELS = 16384

LAUNCH_DEFAULTS = dict(
    gamescope=False, gamescope_width=0, gamescope_height=0,  # 0: not chosen
    gamescope_scale="quality", gamescope_filter="fsr", gamescope_sharpness=2,
    gamescope_fps=0, gamescope_window="fullscreen", gamescope_args="",
    upscaler="off")


def _in_range(value, high):
    return type(value) is int and 0 <= value <= high


def split_gamescope_args(text):
    """Split extra Gamescope arguments; ValueError if they cannot be used."""
    args = shlex.split(text)
    if "--" in args:  # would end Gamescope's options before ours
        raise ValueError("--")
    return args


def _valid_args(value):
    try:
        return isinstance(value, str) and split_gamescope_args(value) is not None
    except ValueError:
        return False


LAUNCH_CHECKS = {
    "gamescope": lambda v: isinstance(v, bool),
    "gamescope_width": lambda v: _in_range(v, MAX_PIXELS),
    "gamescope_height": lambda v: _in_range(v, MAX_PIXELS),
    "gamescope_scale": lambda v: isinstance(v, str) and v in RENDER_SCALES,
    "gamescope_filter": lambda v: isinstance(v, str) and v in FILTERS,
    "gamescope_sharpness": lambda v: _in_range(v, 20),
    "gamescope_fps": lambda v: _in_range(v, 999),
    "gamescope_window": lambda v: isinstance(v, str) and v in WINDOW_MODES,
    "gamescope_args": _valid_args,
    "upscaler": lambda v: isinstance(v, str) and v in UPSCALERS,
}


def render_size(width, height, scale):
    """Game resolution for an output size, rounded down to even pixels."""
    divisor = RENDER_SCALES[scale]
    if divisor == 1:
        return width, height
    return tuple(max(2, int(side / divisor) // 2 * 2) for side in (width, height))


def gamescope_command(options, which):
    """Gamescope argv prefix, ending in "--", for validated options."""
    executable = which("gamescope")
    if not executable:
        raise LaunchUnavailable("launch.gamescope_missing")
    argv = [executable]
    width, height = options["gamescope_width"], options["gamescope_height"]
    if width and height:
        inner = render_size(width, height, options["gamescope_scale"])
        for flag, value in zip(("-W", "-H", "-w", "-h"), (width, height, *inner)):
            argv += [flag, str(value)]
    argv += ["-F", options["gamescope_filter"]]
    if options["gamescope_filter"] in SHARPENING_FILTERS:
        argv += ["--sharpness", str(options["gamescope_sharpness"])]
    if options["gamescope_fps"]:
        argv += ["-r", str(options["gamescope_fps"])]
    argv += WINDOW_MODES[options["gamescope_window"]]
    return [*argv, *split_gamescope_args(options["gamescope_args"]), "--"]


def is_gamescope(argv):
    """True for Gamescope and its reaper, which repeat the game's command."""
    return bool(argv) and os.path.basename(argv[0]) in ("gamescope", "gamescopereaper")


def _child_environment(env=None):
    """Copy the environment, undoing PyInstaller's library path if frozen.

    System binaries such as Gamescope must not load the bundled libraries.
    """
    child = dict(os.environ if env is None else env)
    if getattr(sys, "frozen", False):
        original = child.pop("LD_LIBRARY_PATH_ORIG", None)
        child.pop("LD_LIBRARY_PATH", None)
        if original is not None:
            child["LD_LIBRARY_PATH"] = original
    return child


class LaunchUnavailable(ValueError):
    """A launch backend cannot be used; key is an i18n message key."""

    def __init__(self, key, **params):
        self.key = key
        self.params = params
        super().__init__(key)


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    starttime: int


def _same_path(left, right):
    if not left or not right:
        return False
    return os.path.normpath(str(left)) == os.path.normpath(str(right))


def _proc_entries(proc_root):
    proc_root = Path(proc_root)
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name.isdecimal():
            yield int(entry.name), entry


def _read_cmdline(entry):
    try:
        raw = (entry / "cmdline").read_bytes()
    except OSError:
        return []
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def _read_environ(entry):
    try:
        raw = (entry / "environ").read_bytes()
    except OSError:
        return {}
    env = {}
    for part in raw.split(b"\0"):
        if b"=" in part:
            key, value = part.split(b"=", 1)
            env[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
    return env


def _read_starttime(entry):
    try:
        stat = (entry / "stat").read_text("utf-8", "replace")
    except OSError:
        return 0
    # comm may contain spaces/parens; fields after the last ')' start at
    # field 3 (state), so starttime (field 22) is index 19 of the rest.
    rest = stat.rsplit(")", 1)[-1].split()
    try:
        return int(rest[19])
    except (IndexError, ValueError):
        return 0


def _proc_uid(entry):
    try:
        return entry.stat().st_uid
    except OSError:
        return None


def _components(argv):
    parts = []
    for token in argv:
        parts.extend(re.split(r"[/\\]+", token))
    return [part.casefold() for part in parts if part]


def _matches_install(env, install):
    if install is None:
        return True
    compatdata = getattr(install, "compatdata", None)
    prefix = getattr(install, "prefix", None)
    if compatdata is None and prefix is None:
        return True
    return (_same_path(env.get("STEAM_COMPAT_DATA_PATH"), compatdata)
            or _same_path(env.get("WINEPREFIX"), prefix)
            or env.get("SteamAppId") == APP_ID
            or env.get("SteamGameId") == APP_ID)


def scan_processes(install=None, proc_root="/proc", uid=None):
    """Return {'game': {...}, 'launcher': {...}} ProcessIdentity sets.

    Game identity requires AOW4.exe as a cmdline path component, a
    matching uid, and (when an install is known) an environ pointing at
    that install's compatdata/prefix, so Steam-launched instances count
    while other prefixes/users and decoys (editors, shells, wineserver,
    the Paradox launcher) do not.
    """
    if uid is None and hasattr(os, "getuid"):
        uid = os.getuid()
    found = {"game": set(), "launcher": set()}
    for pid, entry in _proc_entries(proc_root):
        if uid is not None and _proc_uid(entry) not in (None, uid):
            continue
        argv = _read_cmdline(entry)
        if is_gamescope(argv):
            continue
        components = _components(argv)
        if "aow4.exe" in components:
            kind = "game"
        elif "paradox launcher.exe" in components:
            kind = "launcher"
        else:
            continue
        if not _matches_install(_read_environ(entry), install):
            continue
        found[kind].add(ProcessIdentity(pid, _read_starttime(entry)))
    return found


def game_processes(install=None, proc_root="/proc", uid=None):
    return scan_processes(install, proc_root, uid)["game"]


def steam_running(proc_root="/proc", uid=None):
    if uid is None and hasattr(os, "getuid"):
        uid = os.getuid()
    for pid, entry in _proc_entries(proc_root):
        if uid is not None and _proc_uid(entry) not in (None, uid):
            continue
        argv = _read_cmdline(entry)
        if not argv:
            continue
        name = re.split(r"[/\\]+", argv[0])[-1].casefold()
        if name in ("steam", "steam.sh"):
            return True
    return False


def launch_command(install, backend="proton", continue_game=False,
                   env=None, which=None, options=None):
    """Build (argv, cwd, env) for a Linux launch backend.

    env is None when the child inherits the manager's environment
    unchanged (applaunch). Raises LaunchUnavailable with an i18n key
    when the backend cannot run; never guesses a Proton build.

    options holds the Gamescope and upscaler settings. They do not reach
    the game through applaunch: the running Steam client starts it.
    """
    import shutil
    which = which or shutil.which
    game = Path(install.game)
    exe = game / "AOW4.exe"
    args = ["--continuelastsave"] if continue_game else []
    if backend == "applaunch":
        # Steam-native route: goes through the Paradox launcher.
        steam = which("steam")
        if not steam:
            raise LaunchUnavailable("launch.steam_missing")
        return [steam, "-applaunch", APP_ID, *args], game, None
    if backend not in BACKENDS:
        raise LaunchUnavailable("launch.backend_unknown", backend=backend)
    proton = getattr(install, "proton", None)
    if not proton or not (Path(proton) / "proton").is_file():
        raise LaunchUnavailable("launch.proton_missing")
    options = LAUNCH_DEFAULTS | (options or {})
    wrapper = gamescope_command(options, which) if options["gamescope"] else []
    child_env = _child_environment(env)
    child_env.update(UPSCALERS[options["upscaler"]])
    child_env["SteamAppId"] = APP_ID
    child_env["SteamGameId"] = APP_ID
    if backend == "umu":
        umu = which("umu-run")
        if not umu:
            raise LaunchUnavailable("launch.umu_missing")
        if not install.prefix:
            raise LaunchUnavailable("launch.prefix_missing")
        child_env["WINEPREFIX"] = str(install.prefix)
        child_env["GAMEID"] = f"umu-{APP_ID}"
        child_env["STORE"] = "steam"
        child_env["PROTONPATH"] = str(proton)
        return [*wrapper, umu, str(exe), *args], game, child_env
    # Direct Proton with the build Steam assigned to the game.
    if not install.compatdata or not install.steam_root:
        raise LaunchUnavailable("launch.prefix_missing")
    child_env["STEAM_COMPAT_DATA_PATH"] = str(install.compatdata)
    child_env["STEAM_COMPAT_CLIENT_INSTALL_PATH"] = str(install.steam_root)
    return [*wrapper, str(Path(proton) / "proton"), "run", str(exe), *args], game, child_env
