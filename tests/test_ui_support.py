"""Non-Qt tests for Linux UI integration helpers."""
import os
from pathlib import Path
import tempfile
import unittest

from tests import linux_only
from aow4mm import ui_support


class FontTests(unittest.TestCase):
    def test_windows_stacks_unchanged(self):
        self.assertEqual(ui_support.font_families("sans", "win32"), ["Segoe UI"])
        self.assertEqual(ui_support.font_families("serif", "win32"), ["Georgia"])
        self.assertEqual(ui_support.font_stack("sans", "win32"), "'Segoe UI'")
        self.assertEqual(ui_support.font_stack("serif", "win32"), "Georgia")

    def test_linux_fallbacks(self):
        self.assertEqual(ui_support.font_families("sans", "linux"),
                         ["Segoe UI", "Noto Sans", "DejaVu Sans", "sans-serif"])
        self.assertEqual(ui_support.font_families("serif", "linux"),
                         ["Georgia", "Noto Serif", "DejaVu Serif", "serif"])
        self.assertIn("'Noto Sans'", ui_support.font_stack("sans", "linux"))
        self.assertIn("'Noto Serif'", ui_support.font_stack("serif", "linux"))


class UrlTests(unittest.TestCase):
    def test_stylesheet_url_ordinary_path_unchanged(self):
        self.assertEqual(ui_support.stylesheet_url("/opt/app/ui/down.svg"),
                         "/opt/app/ui/down.svg")

    def test_stylesheet_url_escapes_breakout_characters(self):
        url = ui_support.stylesheet_url('/home/a"b(c)/ui\\down.svg')
        self.assertNotIn('"', url)
        self.assertNotIn("(", url)
        self.assertNotIn(")", url)
        self.assertNotIn("\\", url)
        self.assertIn("%22", url)

    def test_workshop_urls_steam_first_https_fallback(self):
        steam, https = ui_support.workshop_urls("3374954236")
        self.assertEqual(steam, "steam://url/CommunityFilePage/3374954236")
        self.assertEqual(
            https,
            "https://steamcommunity.com/sharedfiles/filedetails/?id=3374954236")


class DataDirTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "app"
        self.home = Path(temp.name) / "home"
        self.root.mkdir()
        self.home.mkdir()

    def test_source_and_windows_keep_sibling_data(self):
        self.assertEqual(ui_support.data_dir(self.root, False, "linux"),
                         self.root / "data")
        self.assertEqual(ui_support.data_dir(self.root, True, "win32"),
                         self.root / "data")

    @linux_only
    def test_frozen_linux_uses_xdg(self):
        env = {"XDG_DATA_HOME": "/xdg/data"}
        self.assertEqual(
            ui_support.data_dir(self.root, True, "linux", env, self.home),
            Path("/xdg/data/aow4mm"))

    def test_frozen_linux_default_and_relative_xdg_ignored(self):
        for env in ({}, {"XDG_DATA_HOME": "relative/path"}):
            self.assertEqual(
                ui_support.data_dir(self.root, True, "linux", env, self.home),
                self.home / ".local/share/aow4mm")

    def test_migration_copies_sibling_once_without_overwriting(self):
        legacy = self.root / "data"
        legacy.mkdir()
        (legacy / "settings.json").write_text('{"dark": true}')
        env = {"XDG_DATA_HOME": str(self.home / "xdg")}
        target = ui_support.prepare_data_dir(
            self.root, True, "linux", env, self.home)
        self.assertEqual((target / "settings.json").read_text(), '{"dark": true}')
        # Second run must not clobber newer XDG state with the stale copy.
        (target / "settings.json").write_text('{"dark": false}')
        ui_support.prepare_data_dir(self.root, True, "linux", env, self.home)
        self.assertEqual((target / "settings.json").read_text(), '{"dark": false}')
        self.assertTrue((legacy / "settings.json").is_file())


if __name__ == "__main__":
    unittest.main()
