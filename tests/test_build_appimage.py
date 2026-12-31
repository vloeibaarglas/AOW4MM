"""Pure-function tests for build_appimage.py (no PySide6 needed)."""
import os
from pathlib import Path
import tempfile
import unittest

from tests import linux_only
from tools import build_appimage as build


class PruneTest(unittest.TestCase):
    def assertDropped(self, destination):
        self.assertIsNotNone(build.prune_reason(destination), destination)

    def assertKept(self, destination):
        self.assertIsNone(build.prune_reason(destination), destination)

    def test_drops_qtnetwork(self):
        self.assertDropped("PySide6/Qt/lib/libQt6Network.so.6")
        self.assertDropped("PySide6/QtNetwork.abi3.so")

    def test_drops_translations(self):
        self.assertDropped("PySide6/Qt/translations/qtbase_de.qm")
        self.assertDropped("PySide6/translations/qt_de.qm")

    def test_drops_plugin_categories(self):
        for category in ("tls", "networkinformation", "generic",
                         "sqldrivers", "egldeviceintegrations",
                         "wayland-decoration-client"):
            self.assertDropped(
                f"PySide6/Qt/plugins/{category}/libqplugin.so")

    def test_drops_unused_image_formats(self):
        for name in ("qgif", "qicns", "qico", "qtga", "qtiff", "qwbmp"):
            self.assertDropped(
                f"PySide6/Qt/plugins/imageformats/lib{name}.so")

    def test_drops_unused_platforms(self):
        for name in ("qminimal", "qeglfs", "qminimalegl", "qvnc",
                     "qlinuxfb"):
            self.assertDropped(
                f"PySide6/Qt/plugins/platforms/lib{name}.so")

    def test_drops_gtk_theme_and_stack(self):
        self.assertDropped(
            "PySide6/Qt/plugins/platformthemes/libqgtk3.so")
        for name in ("libgtk-3.so.0", "libgdk-3.so.0",
                     "libgdk_pixbuf-2.0.so.0", "libcairo.so.2",
                     "libcairo-gobject.so.2", "libpango-1.0.so.0",
                     "libpangocairo-1.0.so.0", "libpangoft2-1.0.so.0",
                     "libatk-1.0.so.0", "libatk-bridge-2.0.so.0",
                     "libatspi.so.0", "libepoxy.so.0", "libgio-2.0.so.0",
                     "libgobject-2.0.so.0", "libharfbuzz.so.0",
                     "libpixman-1.so.0", "libthai.so.0", "libdatrie.so.1",
                     "libfribidi.so.0", "libgraphite2.so.3"):
            self.assertDropped(name)
            self.assertDropped(f"PySide6/Qt/lib/{name}")

    def test_drops_eglfs_support(self):
        self.assertDropped(
            "PySide6/Qt/plugins/egldeviceintegrations/"
            "libqeglfs-kms-integration.so")
        self.assertDropped("PySide6/Qt/lib/libQt6EglFSDeviceIntegration.so.6")
        self.assertDropped("PySide6/Qt/lib/libQt6EglFsKmsGbmSupport.so.6")
        self.assertDropped("libQt6EglFsKmsSupport.so.6")
        self.assertDropped("libgbm.so.1")

    def test_drops_wayland_extras_keeps_xdg_and_egl(self):
        self.assertDropped(
            "PySide6/Qt/plugins/wayland-decoration-client/libadwaita.so")
        self.assertDropped(
            "PySide6/Qt/plugins/wayland-decoration-client/libbradient.so")
        for name in ("fullscreen-shell-v1", "ivi-shell", "qt-shell",
                     "wl-shell-plugin"):
            self.assertDropped(
                f"PySide6/Qt/plugins/wayland-shell-integration/lib{name}.so")
        for name in ("dmabuf-server", "drm-egl-server",
                     "shm-emulation-server", "vulkan-server"):
            self.assertDropped(
                "PySide6/Qt/plugins/wayland-graphics-integration-client/"
                f"lib{name}.so")
        self.assertKept(
            "PySide6/Qt/plugins/wayland-shell-integration/libxdg-shell.so")
        self.assertKept(
            "PySide6/Qt/plugins/wayland-graphics-integration-client/"
            "libqt-plugin-wayland-egl.so")

    def test_keeps_icu_and_glib(self):
        # libQt6Core links ICU and glib directly; they are not prunable.
        for name in ("libicudata.so.73", "libicui18n.so.73",
                     "libicuuc.so.73", "libglib-2.0.so.0",
                     "libgthread-2.0.so.0"):
            self.assertKept(f"PySide6/Qt/lib/{name}")
            self.assertKept(name)

    def test_keeps_both_platform_plugins(self):
        self.assertKept("PySide6/Qt/plugins/platforms/libqxcb.so")
        self.assertKept("PySide6/Qt/plugins/platforms/libqwayland.so")
        self.assertKept("PySide6/Qt/lib/libQt6WaylandClient.so.6")

    def test_keeps_offscreen_for_smoke_test(self):
        self.assertKept("PySide6/Qt/plugins/platforms/libqoffscreen.so")

    def test_keeps_icons_thumbnails_portal(self):
        self.assertKept("PySide6/Qt/plugins/iconengines/libqsvgicon.so")
        self.assertKept("PySide6/Qt/plugins/imageformats/libqsvg.so")
        self.assertKept("PySide6/Qt/plugins/imageformats/libqjpeg.so")
        self.assertKept("PySide6/Qt/plugins/imageformats/libqwebp.so")
        self.assertKept(
            "PySide6/Qt/plugins/platformthemes/libqxdgdesktopportal.so")

    def test_keeps_core_qt_and_python(self):
        self.assertKept("PySide6/Qt/lib/libQt6Core.so.6")
        self.assertKept("PySide6/Qt/lib/libQt6Gui.so.6")
        self.assertKept("PySide6/Qt/lib/libQt6Widgets.so.6")
        self.assertKept("PySide6/Qt/lib/libQt6Svg.so.6")
        self.assertKept("libpython3.12.so.1.0")
        self.assertKept("ui/crest.svg")
        self.assertKept("locales/en.json")


class SpecTest(unittest.TestCase):
    def test_spec_is_onedir_and_pruned(self):
        spec = build.spec_text()
        self.assertIn("exclude_binaries=True", spec)
        self.assertIn("COLLECT(", spec)
        self.assertIn("strip=True", spec)
        self.assertIn("upx=False", spec)
        self.assertIn("PySide6.QtSvg", spec)
        for module in build.EXCLUDE_MODULES:
            self.assertIn(module, spec)
        for category in build.DROP_PLUGIN_CATEGORIES:
            self.assertIn(category, spec)
        for prefix in build.DROP_LIBRARY_PREFIXES:
            self.assertIn(prefix, spec)
        self.assertIn("qgtk3", spec)
        self.assertIn("libqxcb", spec)
        self.assertIn("libqwayland", spec)


class AppDirTest(unittest.TestCase):
    def test_desktop_and_apprun_text(self):
        desktop = build.desktop_entry_text()
        self.assertIn("Exec=AOW4MM", desktop)
        self.assertIn("Icon=aow4mm", desktop)
        self.assertIn('usr/bin/AOW4MM', build.apprun_text())

    def test_assemble_appdir(self):
        with tempfile.TemporaryDirectory() as scratch:
            base = Path(scratch)
            onedir = base / "onedir"
            (onedir / "_internal").mkdir(parents=True)
            (onedir / "AOW4MM").write_text("exe", encoding="utf-8")
            (onedir / "_internal" / "libQt6Core.so.6").write_text(
                "lib", encoding="utf-8")
            icon = base / "icon.png"
            icon.write_bytes(b"\x89PNG")
            appdir = build.assemble_appdir(onedir, base / "AOW4MM.AppDir",
                                           icon)
            self.assertTrue((appdir / "usr/bin/AOW4MM").is_file())
            self.assertTrue(
                (appdir / "usr/bin/_internal/libQt6Core.so.6").is_file())
            self.assertTrue((appdir / "aow4mm.desktop").is_file())
            self.assertTrue((appdir / "aow4mm.png").is_file())
            self.assertTrue((appdir / "usr/share/icons/hicolor/256x256"
                             "/apps/aow4mm.png").is_file())
            self.assertTrue(os.access(appdir / "AppRun", os.X_OK))

    def test_appimagetool_command_uses_zstd(self):
        command = build.appimagetool_command("AOW4MM.AppDir",
                                             "AOW4MM-x86_64.AppImage")
        self.assertEqual(command, ["appimagetool", "--comp", "zstd",
                                   "AOW4MM.AppDir",
                                   "AOW4MM-x86_64.AppImage"])

    @linux_only
    def test_assemble_appdir_world_readable(self):
        import stat
        with tempfile.TemporaryDirectory() as scratch:
            base = Path(scratch)
            onedir = base / "onedir"
            (onedir / "_internal").mkdir(parents=True)
            exe = onedir / "AOW4MM"
            exe.write_text("exe", encoding="utf-8")
            exe.chmod(0o700)
            lib = onedir / "_internal" / "libQt6Core.so.6"
            lib.write_text("lib", encoding="utf-8")
            lib.chmod(0o600)
            (onedir / "_internal").chmod(0o700)
            icon = base / "icon.png"
            icon.write_bytes(b"\x89PNG")
            appdir = build.assemble_appdir(onedir, base / "AOW4MM.AppDir",
                                           icon)
            for path in appdir.rglob("*"):
                if path.is_symlink():
                    continue
                mode = path.stat().st_mode
                self.assertTrue(mode & stat.S_IROTH, path)
                if path.is_dir():
                    self.assertTrue(mode & stat.S_IXOTH, path)
            self.assertTrue(os.access(appdir / "AppRun", os.X_OK))
            self.assertTrue(
                (appdir / "usr/bin/AOW4MM").stat().st_mode & stat.S_IXOTH)
            # a+rX: non-executable files gain read, not execute.
            self.assertFalse(
                (appdir / "usr/bin/_internal/libQt6Core.so.6")
                .stat().st_mode & stat.S_IXOTH)

    @linux_only
    def test_smoke_env_is_offscreen_and_isolated(self):
        env = build.smoke_env("/tmp/scratch")
        self.assertEqual(env["QT_QPA_PLATFORM"], "offscreen")
        self.assertTrue(env["XDG_DATA_HOME"].startswith("/tmp/scratch"))
        self.assertEqual(env["APPIMAGE_EXTRACT_AND_RUN"], "1")

    def test_summarize_sizes_groups(self):
        groups = dict(build.summarize_sizes([
            ("PySide6/Qt/plugins/platforms/libqxcb.so", 10),
            ("PySide6/Qt/lib/libQt6Core.so.6", 100),
            ("libpython3.12.so.1.0", 50),
            ("ui/crest.svg", 1),
        ]))
        self.assertEqual(groups["Qt plugins"], 10)
        self.assertEqual(groups["Qt/PySide6"], 100)
        self.assertEqual(groups["Python and other shared libraries"], 50)
        self.assertEqual(groups["Bytecode and data"], 1)


if __name__ == "__main__":
    unittest.main()
