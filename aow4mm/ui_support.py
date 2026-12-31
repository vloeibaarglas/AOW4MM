"""Platform-specific UI helpers kept free of Qt for unit testing.

Windows behavior is preserved exactly: the font stacks collapse to the
original single families, the data directory stays beside the executable,
and stylesheet URLs for ordinary paths are unchanged. Linux gets font
fallbacks, an XDG data directory for frozen (AppImage) runs, and escaped
stylesheet URLs.
"""
import os
from pathlib import Path
import shutil
import sys
from urllib.parse import quote


def is_linux(platform=None):
    return (platform or sys.platform).startswith("linux")


# Font stacks: first entry is the Windows family, so Windows rendering is
# unchanged; Linux falls through to widely installed metric-compatible-ish
# families instead of Qt's arbitrary substitution.
_SANS = ("Segoe UI", "Noto Sans", "DejaVu Sans", "sans-serif")
_SERIF = ("Georgia", "Noto Serif", "DejaVu Serif", "serif")


def font_families(kind, platform=None):
    """Ordered family list for QFont.setFamilies."""
    stack = _SERIF if kind == "serif" else _SANS
    if is_linux(platform):
        return list(stack)
    return [stack[0]]


def font_stack(kind, platform=None):
    """CSS font-family value for stylesheets."""
    families = font_families(kind, platform)
    return ",".join(f"'{name}'" if " " in name else name for name in families)


def stylesheet_url(path):
    """Content for a stylesheet url("...") that survives odd install paths.

    Ordinary paths pass through unchanged; characters that would break out
    of the quoted url() (quote, parentheses, backslash, whitespace/control)
    are percent-encoded.
    """
    text = Path(path).as_posix()
    return "".join(
        {"\"": "%22", "(": "%28", ")": "%29", "\\": "%5C"}.get(char)
        or (quote(char) if char.isspace() or ord(char) < 32 else char)
        for char in text)


def workshop_urls(key):
    """Steam client URL first, https fallback for a missing steam:// handler."""
    item = quote(str(key), safe="")
    return (f"steam://url/CommunityFilePage/{item}",
            f"https://steamcommunity.com/sharedfiles/filedetails/?id={item}")


def data_dir(root, frozen, platform=None, environ=None, home=None):
    """Where mutable app data lives.

    Source runs and the Windows portable build keep data/ beside the app.
    A frozen Linux build (AppImage mount is read-only) uses
    $XDG_DATA_HOME/aow4mm, defaulting to ~/.local/share/aow4mm. A relative
    XDG_DATA_HOME is ignored, per the XDG basedir specification.
    """
    root = Path(root)
    if not (frozen and is_linux(platform)):
        return root / "data"
    environ = os.environ if environ is None else environ
    xdg = environ.get("XDG_DATA_HOME", "")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else \
        (Path(home) if home else Path.home()) / ".local" / "share"
    return base / "aow4mm"


def prepare_data_dir(root, frozen, platform=None, environ=None, home=None):
    """Resolve the data directory, migrating a sibling data/ once.

    Migration is copy-only and only into a missing/empty target, so an
    existing XDG data directory is never overwritten and the original
    sibling data/ (e.g. from a previous portable run) stays intact.
    """
    target = data_dir(root, frozen, platform, environ, home)
    legacy = Path(root) / "data"
    if target != legacy and legacy.is_dir() and \
            (not target.exists() or not any(target.iterdir())):
        target.mkdir(parents=True, exist_ok=True)
        shutil.copytree(legacy, target, dirs_exist_ok=True)
    target.mkdir(parents=True, exist_ok=True)
    return target
