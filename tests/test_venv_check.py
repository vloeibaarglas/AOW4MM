import tempfile
import unittest
from pathlib import Path

import app
from tools import venv_check


class PinParsingTests(unittest.TestCase):
    def test_exact_pin(self):
        self.assertEqual(venv_check.parse_pin("PySide6-Essentials==6.12.1\n"), "6.12.1")

    def test_name_and_spacing_variants(self):
        text = "# comment\npyside6_essentials [extra] == 6.12.1 ; python_version >= '3.10'\n"
        self.assertEqual(venv_check.parse_pin(text), "6.12.1")

    def test_unpinned_or_absent(self):
        self.assertIsNone(venv_check.parse_pin("PySide6-Essentials>=6.10\n"))
        self.assertIsNone(venv_check.parse_pin("requests==2.32.0\n"))
        self.assertIsNone(venv_check.parse_pin(""))

    def test_other_package_pin(self):
        text = "PySide6-Essentials==6.12.1\nrequests==2.32.0\n"
        self.assertEqual(venv_check.parse_pin(text, "requests"), "2.32.0")


class VersionCompareTests(unittest.TestCase):
    def test_equal_versions(self):
        self.assertTrue(venv_check.versions_match("6.12.1", "6.12.1"))
        self.assertTrue(venv_check.versions_match("6.12", "6.12.0"))
        self.assertTrue(venv_check.versions_match("v6.12.1+local", "6.12.1"))

    def test_mismatched_versions(self):
        self.assertFalse(venv_check.versions_match("6.11.0", "6.12.1"))
        self.assertFalse(venv_check.versions_match("6.12.1rc1", "6.12.1"))
        self.assertFalse(venv_check.versions_match(None, "6.12.1"))
        self.assertFalse(venv_check.versions_match("6.12.1", None))


class CheckTests(unittest.TestCase):
    def requirements(self, text="PySide6-Essentials==6.12.1\n"):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        path = Path(scratch.name) / "requirements.txt"
        path.write_text(text, encoding="utf-8")
        return path

    def test_ready_when_pin_matches_and_importable(self):
        ready, message = venv_check.check(self.requirements(), installed="6.12.1", importable=True)
        self.assertTrue(ready)
        self.assertIn("6.12.1", message)

    def test_stale_venv_needs_install(self):
        ready, message = venv_check.check(self.requirements(), installed="6.11.0", importable=True)
        self.assertFalse(ready)
        self.assertIn("6.11.0", message)
        self.assertIn("6.12.1", message)

    def test_missing_package_needs_install(self):
        ready, _ = venv_check.check(self.requirements(), installed=None, importable=True)
        self.assertFalse(ready)

    def test_broken_import_needs_install(self):
        ready, message = venv_check.check(self.requirements(), installed="6.12.1", importable=False)
        self.assertFalse(ready)
        self.assertIn("cannot be imported", message)

    def test_unreadable_requirements(self):
        ready, _ = venv_check.check(Path("/nonexistent/requirements.txt"), installed="6.12.1", importable=True)
        self.assertIsNone(ready)

    def test_main_exit_codes(self):
        path = self.requirements()
        original = venv_check.installed_version, venv_check.qt_widgets_importable
        self.addCleanup(setattr, venv_check, "installed_version", original[0])
        self.addCleanup(setattr, venv_check, "qt_widgets_importable", original[1])
        venv_check.qt_widgets_importable = lambda: True
        venv_check.installed_version = lambda package=venv_check.PACKAGE: "6.12.1"
        self.assertEqual(venv_check.main([str(path)]), 0)
        venv_check.installed_version = lambda package=venv_check.PACKAGE: "6.11.0"
        self.assertEqual(venv_check.main([str(path)]), 1)
        self.assertEqual(venv_check.main(["/nonexistent/requirements.txt"]), 2)


class VenvPythonTests(unittest.TestCase):
    def test_windows_scripts_pythonw(self):
        root = Path("C:/AOW4MM")
        self.assertEqual(
            app.venv_python(root, executable="C:/Python/pythonw.exe", os_name="nt"),
            root / ".venv" / "Scripts" / "pythonw.exe")

    def test_windows_scripts_python(self):
        root = Path("C:/AOW4MM")
        self.assertEqual(
            app.venv_python(root, executable="C:/Python/python.exe", os_name="nt"),
            root / ".venv" / "Scripts" / "python.exe")

    def test_posix_bin_python(self):
        root = Path("/home/user/aow4mm")
        self.assertEqual(
            app.venv_python(root, executable="/usr/bin/python3.12", os_name="posix"),
            root / ".venv" / "bin" / "python")


if __name__ == "__main__":
    unittest.main()
