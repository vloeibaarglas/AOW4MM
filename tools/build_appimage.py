"""Build the Linux AppImage. Run on Linux with PySide6 + PyInstaller installed.

PyInstaller onedir (not onefile: faster startup, no temp extraction, and
the prune step operates on real files), then prune, then appimagetool
with zstd squashfs (current appimagetool builds ship an mksquashfs that
supports zstd only; --comp xz is dead there). The prune list mirrors build_portable.py (Windows),
adapted for Linux payload names: QtNetwork is never imported (Steam sync
is urllib), Qt translations are dead weight (the app ships its own
locales), and the tls/networkinformation/generic/sqldrivers plugin
categories plus unused image formats are dropped. Kept on purpose:
libqxcb and libqwayland (X11 and Wayland sessions; Qt picks per
session), libQt6WaylandClient, qsvgicon/qsvg (ui/*.svg icons), qjpeg
and qwebp (mod thumbnails; png is built into QtGui),
qxdgdesktopportal (file dialogs / steam:// handling where present),
and qoffscreen, which the --smoke-test below runs under; dropping it
would break the build's own verification gate.

Prune round 2 (from the first real build's payload): the GTK3 platform
theme drags in the whole GTK stack (libgtk-3/libgdk/cairo/pango/atk/
epoxy/gio/gobject/harfbuzz and friends, ~16.8 MiB raw) for native GTK
look-and-feel the app does not need; dropping platformthemes/qgtk3
plus those exclusive libraries leaves Fusion styling and the xdg
desktop portal for dialogs. The eglfs/vnc/minimalegl platform plugins
(embedded/remote-display targets; qvnc even links the pruned
Qt6Network), the egldeviceintegrations category, the Qt6EglFs*
libraries and libgbm, Wayland decoration clients, and the non-xdg
Wayland shell/graphics integrations go too. Kept Wayland pieces:
xdg-shell and the wayland-egl graphics integration. ICU stays:
libQt6Core has DT_NEEDED entries for libicui18n/libicuuc/libicudata,
so it cannot be pruned without relinking Qt; libicudata alone is
~30.6 MiB raw and is the single largest payload item.

glibc floor: the PySide6 6.12 Linux wheel is manylinux_2_34 x86_64
(cp310-abi3), so the AppImage needs glibc >= 2.34 and Python >= 3.10
on the build machine regardless of where it is built; building in an
old-glibc container (Ubuntu 22.04/24.04) keeps the floor there.
Measured size: the first real build (2026-12-29, before prune round 2)
was 50.3 MiB, not the 25-35 MiB originally estimated; ICU plus the
PySide6 binding libraries dominate and do not compress like the
Windows payload. Prune round 2 removes ~18.6 MiB raw (~5-7 MiB at
the observed zstd ratio), so expect roughly 43-46 MiB; the build
prints the actual breakdown.
"""
import argparse
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dist"
WORK = ROOT / "build"
NAME = "AOW4MM"
APPIMAGE_NAME = "AOW4MM-x86_64.AppImage"

EXCLUDE_MODULES = ("PySide6.QtNetwork",
                   "tkinter", "test", "idlelib", "pydoc", "lib2to3",
                   "ensurepip", "venv")

# Plugin categories the hooks collect but the app does not use.
DROP_PLUGIN_CATEGORIES = frozenset({
    "tls",                 # QtNetwork dropped
    "networkinformation",
    "generic",             # touch plugin; desktop app
    "sqldrivers",          # app uses stdlib sqlite3
    "egldeviceintegrations",   # eglfs platform dropped (round 2)
    "wayland-decoration-client",  # client-side decorations; compositor's job
})
# Thumbnails accept png/jpg/jpeg/webp only (library.py).
DROP_IMAGE_FORMATS = frozenset({
    "qgif", "qicns", "qico", "qtga", "qtiff", "qwbmp",
})
# Platform plugins other than the kept set below are only reachable by
# manually setting QT_QPA_PLATFORM, which no user should need.
DROP_PLATFORMS = frozenset({
    "qminimal", "qdirect2d", "qlinuxfb", "qvkkhrdisplay",
    "qeglfs", "qminimalegl",   # embedded/KMS targets, not desktop sessions
    "qvnc",                    # remote display; links pruned Qt6Network
})
# Plugin stems dropped within categories that also hold kept plugins.
DROP_PLUGIN_STEMS = {
    # GTK theme drags in the whole GTK stack; portal stays for dialogs.
    "platformthemes": frozenset({"qgtk3"}),
    # Only the standard xdg-shell protocol is used on real compositors.
    "wayland-shell-integration": frozenset({
        "fullscreen-shell-v1", "ivi-shell", "qt-shell", "wl-shell-plugin",
    }),
    # Only the client EGL integration; the *-server variants are for
    # compositors embedding Qt, not for a desktop client.
    "wayland-graphics-integration-client": frozenset({
        "dmabuf-server", "drm-egl-server", "shm-emulation-server",
        "vulkan-server",
    }),
}
# Libraries collected only as dependencies of dropped plugins. Filtering
# a.binaries in the spec removes the plugin but not its exclusive
# dependency closure, so the closure is named explicitly. Verified
# against the first real build: every library below is needed only by
# qgtk3/eglfs chains, never by kept Qt/Python payload. ICU is NOT here:
# libQt6Core links libicui18n/libicuuc/libicudata directly.
DROP_LIBRARY_PREFIXES = (
    "libgtk-3.", "libgdk-3.", "libgdk_pixbuf-2.0.",
    "libcairo.", "libcairo-gobject.",
    "libpango-1.0.", "libpangocairo-1.0.", "libpangoft2-1.0.",
    "libatk-1.0.", "libatk-bridge-2.0.", "libatspi.",
    "libepoxy.", "libgio-2.0.", "libgobject-2.0.", "libharfbuzz.",
    "libpixman-1.", "libthai.", "libdatrie.", "libfribidi.",
    "libgraphite2.",
    "libqt6eglfs", "libgbm.",   # eglfs/KMS support libraries
)
# Never dropped, even if a broader rule would match.
KEEP_BASENAME_PREFIXES = (
    "libqxcb", "libqwayland", "libqt6waylandclient",
    "libqoffscreen",       # --smoke-test runs offscreen
    "libqsvgicon", "libqsvg", "libqjpeg", "libqwebp",
    "libqxdgdesktopportal",
)


def _basename(path):
    return path.rsplit("/", 1)[-1]


def _stem(name):
    """libqjpeg.so -> qjpeg; libQt6Network.so.6 -> qt6network."""
    if name.startswith("lib"):
        name = name[3:]
    return name.split(".")[0]


def prune_reason(destination):
    """Why a bundled entry is dropped, or None to keep it. Pure.

    Matches on normalized destination path and basename stems, so it
    works across PySide6 wheel layouts (PySide6/Qt/lib/...,
    PySide6/Qt/plugins/..., flat PySide6/...).
    """
    path = str(destination).replace("\\", "/").lower()
    base = _basename(path)
    if base.startswith(KEEP_BASENAME_PREFIXES):
        return None
    if "/translations/" in path or base.endswith(".qm"):
        return "Qt translations (app ships its own locales)"
    stem = _stem(base)
    if stem in ("qt6network", "qtnetwork"):
        return "QtNetwork (never imported; Steam sync is urllib)"
    if base.startswith(DROP_LIBRARY_PREFIXES):
        return "exclusive dependency of a dropped plugin (GTK/eglfs)"
    parts = path.split("/")
    if "plugins" in parts:
        index = parts.index("plugins")
        category = parts[index + 1] if index + 1 < len(parts) else ""
        if category in DROP_PLUGIN_CATEGORIES:
            return "unused Qt plugin category: " + category
        if category == "imageformats" and stem in DROP_IMAGE_FORMATS:
            return "unused image format plugin"
        if category == "platforms" and stem in DROP_PLATFORMS:
            return "unused platform plugin"
        if stem in DROP_PLUGIN_STEMS.get(category, ()):
            return "unused plugin in category: " + category
    return None


def spec_text():
    """PyInstaller onedir spec with the prune list applied. Pure.

    A spec is required because the PyInstaller CLI can exclude Python
    modules but not hook-collected binaries/datas. The prune logic is
    embedded so the spec is self-contained; prune_reason() above is
    the tested reference and test_build_appimage.py checks agreement
    on representative paths by construction of the shared constants.
    """
    plugin_stems = {key: sorted(value)
                    for key, value in DROP_PLUGIN_STEMS.items()}
    return f'''# Generated by build_appimage.py; do not edit.
DROP_PLUGIN_CATEGORIES = {sorted(DROP_PLUGIN_CATEGORIES)!r}
DROP_IMAGE_FORMATS = {sorted(DROP_IMAGE_FORMATS)!r}
DROP_PLATFORMS = {sorted(DROP_PLATFORMS)!r}
DROP_PLUGIN_STEMS = {plugin_stems!r}
DROP_LIBRARY_PREFIXES = {DROP_LIBRARY_PREFIXES!r}
KEEP_BASENAME_PREFIXES = {KEEP_BASENAME_PREFIXES!r}

def _pruned(destination):
    path = str(destination).replace(chr(92), "/").lower()
    base = path.rsplit("/", 1)[-1]
    if base.startswith(KEEP_BASENAME_PREFIXES):
        return False
    if "/translations/" in path or base.endswith(".qm"):
        return True
    stem = base[3:] if base.startswith("lib") else base
    stem = stem.split(".")[0]
    if stem in ("qt6network", "qtnetwork"):
        return True
    if base.startswith(DROP_LIBRARY_PREFIXES):
        return True
    parts = path.split("/")
    if "plugins" in parts:
        index = parts.index("plugins")
        category = parts[index + 1] if index + 1 < len(parts) else ""
        if category in DROP_PLUGIN_CATEGORIES:
            return True
        if category == "imageformats" and stem in DROP_IMAGE_FORMATS:
            return True
        if category == "platforms" and stem in DROP_PLATFORMS:
            return True
        if stem in DROP_PLUGIN_STEMS.get(category, ()):
            return True
    return False

a = Analysis(
    [{str(ROOT / "app.py")!r}],
    pathex=[{str(ROOT)!r}],
    binaries=[],
    datas=[({str(ROOT / "ui")!r}, "ui"),
           ({str(ROOT / "locales/en.json")!r}, "locales")],
    hiddenimports=["PySide6.QtSvg"],
    excludes={list(EXCLUDE_MODULES)!r},
    noarchive=False,
)
a.binaries = [entry for entry in a.binaries if not _pruned(entry[0])]
a.datas = [entry for entry in a.datas if not _pruned(entry[0])]
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name={NAME!r},
    debug=False,
    strip=True,
    upx=False,
    console=False,
)
coll = COLLECT(
    exe, a.binaries, a.datas,
    strip=True,
    upx=False,
    name={NAME!r},
)
'''


def desktop_entry_text():
    """AppImage desktop entry. Pure."""
    return """[Desktop Entry]
Type=Application
Name=Age of Wonders 4 Mod Manager
Comment=Manage Age of Wonders 4 mods and playlists
Exec=AOW4MM
Icon=aow4mm
Categories=Game;Utility;
Terminal=false
"""


def apprun_text():
    """AppRun launcher script. Pure."""
    return """#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/bin/AOW4MM" "$@"
"""


def make_world_readable(root):
    """chmod -R a+rX equivalent: read for all, execute for dirs and
    already-executable files. PyInstaller output can carry restrictive
    modes from the build environment; appimagetool and end users must
    be able to read/traverse the whole AppDir regardless."""
    root = Path(root)
    for path in [root, *root.rglob("*")]:
        if path.is_symlink():
            continue
        mode = path.stat().st_mode
        mode |= stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH
        if path.is_dir() or mode & (stat.S_IXUSR | stat.S_IXGRP
                                    | stat.S_IXOTH):
            mode |= stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        path.chmod(mode)


def assemble_appdir(onedir, appdir, icon_png):
    """Assemble an AppDir from a PyInstaller onedir output. Returns appdir."""
    onedir, appdir, icon_png = Path(onedir), Path(appdir), Path(icon_png)
    if appdir.exists():
        shutil.rmtree(appdir)
    bindir = appdir / "usr" / "bin"
    shutil.copytree(onedir, bindir)
    icon_dest = (appdir / "usr" / "share" / "icons" / "hicolor"
                 / "256x256" / "apps" / "aow4mm.png")
    icon_dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(icon_png, icon_dest)
    shutil.copyfile(icon_png, appdir / "aow4mm.png")
    (appdir / "aow4mm.desktop").write_text(desktop_entry_text(),
                                           encoding="utf-8")
    apprun = appdir / "AppRun"
    apprun.write_text(apprun_text(), encoding="utf-8")
    apprun.chmod(apprun.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP
                 | stat.S_IXOTH)
    notices = appdir / "usr" / "share" / "doc" / "aow4mm" / "notices"
    if (ROOT / "notices").is_dir():
        shutil.copytree(ROOT / "notices", notices)
    make_world_readable(appdir)
    return appdir


def render_icon(dest):
    """Render ui/crest.svg to a 256x256 PNG via Qt (build machine only)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QIcon
    app = QApplication.instance() or QApplication([])
    pixmap = QIcon(str(ROOT / "ui" / "crest.svg")).pixmap(256, 256)
    if pixmap.isNull() or not pixmap.save(str(dest), "PNG"):
        raise RuntimeError("Could not render the application icon.")
    return Path(dest)


def appimagetool_command(appdir, output, tool="appimagetool"):
    """appimagetool argv with zstd squashfs compression. Pure.

    Current appimagetool builds bundle an mksquashfs supporting zstd
    only, so --comp xz fails there; zstd is also the tool default.
    """
    return [tool, "--comp", "zstd", str(appdir), str(output)]


def smoke_env(scratch):
    """Environment for the offscreen smoke test. Pure."""
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("PYTHON", "VIRTUAL_ENV", "QT_"))}
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["XDG_DATA_HOME"] = str(Path(scratch) / "xdg-data")
    # No FUSE on some build machines/CI: extract-and-run still exercises
    # the packaged payload.
    env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    return env


def smoke(appimage):
    """Run the packaged AppImage's --smoke-test offscreen, isolated data."""
    with tempfile.TemporaryDirectory(prefix="aow4mm-appimage-smoke-") as scratch:
        subprocess.run([str(appimage), "--smoke-test"], cwd=scratch,
                       env=smoke_env(scratch), check=True, timeout=180)


def summarize_sizes(entries):
    """Group (destination, size) pairs into a printable breakdown. Pure."""
    groups = {}
    for destination, size in entries:
        path = str(destination).replace("\\", "/").lower()
        if "/plugins/" in path:
            group = "Qt plugins"
        elif "/translations/" in path:
            group = "Qt translations"
        elif "pyside6/" in path or "shiboken6/" in path or "qt6" in path:
            group = "Qt/PySide6"
        elif ".so" in path:
            group = "Python and other shared libraries"
        else:
            group = "Bytecode and data"
        groups[group] = groups.get(group, 0) + size
    return sorted(groups.items(), key=lambda item: -item[1])


def print_size_breakdown(onedir, appimage):
    entries = [(str(p.relative_to(onedir)), p.stat().st_size)
               for p in Path(onedir).rglob("*") if p.is_file()]
    total = sum(size for _name, size in entries)
    print(f"onedir payload: {total / 1048576:.1f} MiB uncompressed")
    for group, size in summarize_sizes(entries):
        print(f"  {group}: {size / 1048576:.1f} MiB")
    print(f"{Path(appimage).name}: "
          f"{Path(appimage).stat().st_size / 1048576:.1f} MiB (zstd squashfs)")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--print-spec", action="store_true",
                        help="print the generated PyInstaller spec and exit")
    parser.add_argument("--skip-smoke", action="store_true",
                        help="skip the offscreen --smoke-test run")
    args = parser.parse_args(argv)
    if args.print_spec:
        print(spec_text())
        return 0
    if not sys.platform.startswith("linux"):
        print("build_appimage.py is Linux-only; use build_portable.py "
              "on Windows.", file=sys.stderr)
        return 2
    missing = []
    try:
        import PySide6  # noqa: F401
    except ImportError:
        missing.append("PySide6 (pip install -r requirements-build.txt "
                       "inside a venv)")
    if shutil.which("pyinstaller") is None:
        missing.append("pyinstaller (requirements-build.txt)")
    tool = shutil.which("appimagetool")
    if tool is None:
        missing.append("appimagetool (https://appimage.github.io/appimagetool/)")
    if missing:
        print("Missing build tools:", "; ".join(missing), file=sys.stderr)
        return 2
    print("Note: PySide6 6.12 wheel floor is manylinux_2_34 "
          "(glibc >= 2.34); build in an old-glibc container to keep "
          "the AppImage floor there.")
    WORK.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    spec = WORK / "aow4mm-appimage.spec"
    spec.write_text(spec_text(), encoding="utf-8")
    subprocess.run(["pyinstaller", "--noconfirm", "--clean",
                    "--distpath", str(OUT), "--workpath", str(WORK / "work"),
                    str(spec)], check=True, cwd=ROOT)
    onedir = OUT / NAME
    icon = render_icon(WORK / "aow4mm.png")
    appdir = assemble_appdir(onedir, WORK / "AOW4MM.AppDir", icon)
    appimage = OUT / APPIMAGE_NAME
    env = dict(os.environ, ARCH="x86_64")
    subprocess.run(appimagetool_command(appdir, appimage, tool),
                   check=True, cwd=ROOT, env=env)
    appimage.chmod(appimage.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP
                   | stat.S_IXOTH)
    if not args.skip_smoke:
        smoke(appimage)
        print("Smoke test passed (offscreen).")
    print_size_breakdown(onedir, appimage)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
