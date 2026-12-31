"""Check that the private .venv matches the pinned PySide6 version.

Used by the launchers (Start AOW4MM.cmd, and start-aow4mm.sh later):
exit 0 means the venv is ready, exit 1 means (re)install requirements,
exit 2 means the requirements file itself could not be read. This module
never installs anything; the launcher owns pip.
"""
import re
import sys
from importlib import metadata
from pathlib import Path

PACKAGE = "PySide6-Essentials"
_UNSET = object()


def _normalize_name(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_pin(text, package=PACKAGE):
    """Return the exact ``==`` pin for *package* in requirements *text*.

    Returns None when the package is absent or not pinned with ``==``.
    """
    wanted = _normalize_name(package)
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].split(";", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        match = re.match(r"([A-Za-z0-9._-]+)\s*(?:\[[^\]]*\])?\s*(.*)$", line)
        if not match or _normalize_name(match.group(1)) != wanted:
            continue
        pin = re.match(r"==\s*([^\s,]+)", match.group(2))
        return pin.group(1) if pin else None
    return None


def _version_key(version):
    """Comparable key for the version shapes PySide6 ships (PEP 440-lite)."""
    text = version.strip().lower().lstrip("v").split("+", 1)[0]
    epoch, _, rest = text.partition("!")
    if not rest:
        epoch, rest = "0", epoch
    parts = []
    for chunk in re.split(r"[._-]", rest):
        for token in re.findall(r"\d+|[a-z]+", chunk):
            parts.append((0, int(token), "") if token.isdigit() else (1, 0, token))
    while parts and parts[-1] == (0, 0, ""):
        parts.pop()
    return (int(epoch) if epoch.isdigit() else 0, tuple(parts))


def versions_match(installed, pinned):
    if installed is None or pinned is None:
        return False
    return _version_key(installed) == _version_key(pinned)


def installed_version(package=PACKAGE):
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


def qt_widgets_importable():
    try:
        import PySide6.QtWidgets  # noqa: F401
    except Exception:
        return False
    return True


def check(requirements, package=PACKAGE, installed=_UNSET, importable=_UNSET):
    """Return (ready, message) for the venv this interpreter belongs to."""
    try:
        text = Path(requirements).read_text(encoding="utf-8-sig")
    except OSError as exc:
        return None, f"Could not read {requirements}: {exc}"
    pin = parse_pin(text, package)
    if installed is _UNSET:
        installed = installed_version(package)
    if installed is None:
        return False, f"{package} is not installed in .venv."
    if pin is not None and not versions_match(installed, pin):
        return False, f"{package} {installed} is installed, but {pin} is required."
    if importable is _UNSET:
        importable = qt_widgets_importable()
    if not importable:
        return False, f"{package} {installed} is installed but QtWidgets cannot be imported."
    return True, f"{package} {installed} is ready."


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    requirements = argv[0] if argv else Path(__file__).resolve().parent.parent / "requirements.txt"
    ready, message = check(requirements)
    print(message)
    if ready is None:
        return 2
    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main())
