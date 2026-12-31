#!/bin/sh
# Start AOW4MM on Linux from a source checkout.
#
# Interpreter resolution, first match wins:
#   1. System python3 with a distro PySide6 matching the requirements pin
#      (e.g. Arch/CachyOS: pacman -S pyside6). Nothing is installed.
#   2. uv: an isolated project venv synced from pyproject.toml.
#   3. A private .venv created with python3 -m venv; pip installs the
#      pinned PySide6 inside that venv only.
#
# pip is never run against the system Python (PEP 668 externally-managed
# environments block that on Arch/Debian/Fedora, correctly), and this
# script never suggests --break-system-packages.
set -u

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P) || {
    echo "start-aow4mm: cannot locate the application directory." >&2
    exit 1
}
cd "$SCRIPT_DIR" || {
    echo "start-aow4mm: cannot enter $SCRIPT_DIR." >&2
    exit 1
}

REQUIREMENTS="$SCRIPT_DIR/requirements.txt"
APP="$SCRIPT_DIR/app.py"

note() { printf '%s\n' "start-aow4mm: $*" >&2; }

# --- 1. System python3 with matching distro PySide6 ---------------------
# Probe: QtWidgets imports, the QtSvg icon engine renders the app icon,
# and the installed PySide6 version matches the requirements.txt pin
# (version logic shared with the Windows launcher via venv_check.py).
# Distro packages may register the distribution as "PySide6" rather than
# "PySide6-Essentials", so both names are accepted.
if command -v python3 >/dev/null 2>&1; then
    python3 - "$SCRIPT_DIR" <<'PYEOF'
import os
import sys
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root / "tools"))
import venv_check

try:
    pin = venv_check.parse_pin((root / "requirements.txt").read_text(encoding="utf-8-sig"))
except OSError as exc:
    print(f"start-aow4mm: cannot read requirements.txt: {exc}", file=sys.stderr)
    sys.exit(2)

installed = venv_check.installed_version("PySide6-Essentials")
if installed is None:
    installed = venv_check.installed_version("PySide6")
if installed is None or (pin is not None and not venv_check.versions_match(installed, pin)):
    sys.exit(1)

try:
    import PySide6.QtWidgets  # noqa: F401
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QGuiApplication, QIcon
    _app = QGuiApplication([])
    icon = QIcon(str(root / "ui" / "crest.svg"))
    # availableSizes() is always empty for SVG icons in Qt6; a rendered
    # pixmap is the real functional check of the SVG icon engine.
    if icon.isNull() or icon.pixmap(16, 16).isNull():
        sys.exit(1)
except Exception:
    sys.exit(1)
PYEOF
    probe_status=$?
    if [ "$probe_status" -eq 0 ]; then
        # AOW4MM_VENV_REEXEC stops app.py re-execing into a stale .venv;
        # the system interpreter was just verified.
        AOW4MM_VENV_REEXEC=1 exec python3 "$APP" "$@"
    elif [ "$probe_status" -eq 2 ]; then
        exit 1
    fi
    note "system python3 has no matching PySide6; trying the next option."
fi

# --- 2. uv-managed project venv -----------------------------------------
if command -v uv >/dev/null 2>&1; then
    note "syncing the uv project venv (PySide6 pin from pyproject.toml)..."
    if uv sync --project "$SCRIPT_DIR"; then
        # uv sync already installed/updated the pinned PySide6, so run
        # without re-syncing. The guard stops app.py re-execing into a
        # stdlib .venv left over from option 3.
        AOW4MM_VENV_REEXEC=1 exec uv run --no-sync --project "$SCRIPT_DIR" python "$APP" "$@"
    fi
    note "uv sync failed; falling back to a private .venv."
fi

# --- 3. Stdlib venv fallback --------------------------------------------
if ! command -v python3 >/dev/null 2>&1; then
    note "python3 was not found, and uv is not available either."
    note "Install Python 3.10+ with your distro PySide6 package (Arch/CachyOS: pacman -S python pyside6), or install uv, then try again."
    exit 1
fi

VENV_PYTHON="$SCRIPT_DIR/.venv/bin/python"
if [ ! -x "$VENV_PYTHON" ]; then
    note "creating the private .venv..."
    if ! python3 -m venv "$SCRIPT_DIR/.venv"; then
        note "could not create .venv. On Debian/Ubuntu you may need the python3-venv package."
        exit 1
    fi
fi

"$VENV_PYTHON" "$SCRIPT_DIR/tools/venv_check.py" "$REQUIREMENTS"
check_status=$?
if [ "$check_status" -eq 2 ]; then
    exit 1
fi
if [ "$check_status" -ne 0 ]; then
    note "installing the pinned PySide6 into .venv..."
    if ! "$VENV_PYTHON" -m pip --version >/dev/null 2>&1; then
        "$VENV_PYTHON" -m ensurepip --upgrade || {
            note "pip is missing inside .venv and ensurepip failed; delete the .venv folder and try again."
            exit 1
        }
    fi
    # pip runs inside the private venv only, never against system Python.
    if ! "$VENV_PYTHON" -m pip install --only-binary=:all: -r "$REQUIREMENTS"; then
        note "installing PySide6 into .venv failed; see the pip output above."
        exit 1
    fi
    if ! "$VENV_PYTHON" "$SCRIPT_DIR/tools/venv_check.py" "$REQUIREMENTS"; then
        note "PySide6 still does not match the pin after install; delete the .venv folder and try again."
        exit 1
    fi
fi

exec "$VENV_PYTHON" "$APP" "$@"
