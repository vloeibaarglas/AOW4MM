"""Host <-> Wine path translation checks against a fake Proton prefix."""
import os
from pathlib import Path
import tempfile
import unittest

from tests import linux_only
from aow4mm import winepaths
from aow4mm.winepaths import DriveMap, basename, from_wine, parse_dosdevices, to_wine


@linux_only
class WinePaths(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # Host layout: Steam library outside the prefix, prefix inside it.
        self.library = self.root / "SteamLibrary" / "steamapps"
        self.workshop = self.library / "workshop/content/1669000"
        (self.workshop / "3374954236").mkdir(parents=True)
        self.prefix = self.library / "compatdata/1669000/pfx"
        self.documents = (self.prefix / "drive_c/users/steamuser/Documents"
                          / "Paradox Interactive/Age of Wonders 4")
        (self.documents / "mods" / "LocalMod").mkdir(parents=True)
        self.custom = self.root / "CustomDrive"
        self.custom.mkdir()
        dosdevices = self.prefix / "dosdevices"
        dosdevices.mkdir(parents=True)
        os.symlink("../drive_c", dosdevices / "c:")
        os.symlink("/", dosdevices / "z:")
        os.symlink(str(self.custom), dosdevices / "d:")
        # Transient Proton game drive: must never be emitted.
        os.symlink(str(self.library), dosdevices / "s:")
        # Noise that parsing must ignore.
        os.symlink("../drive_c", dosdevices / "c::")
        (dosdevices / "e:").touch()
        (dosdevices / "not-a-drive").touch()

    def test_parse_dosdevices(self):
        drives = parse_dosdevices(self.prefix)
        self.assertEqual(drives["C"], self.prefix / "drive_c")
        self.assertEqual(drives["Z"], Path("/"))
        self.assertEqual(drives["d"], self.custom)
        self.assertIn("S", drives)
        self.assertNotIn("E", drives)
        self.assertEqual(len(drives.drives), 4)
        # The dosdevices directory itself is also accepted.
        self.assertEqual(parse_dosdevices(self.prefix / "dosdevices"), drives)
        # Missing prefix yields an empty map, not an exception.
        self.assertEqual(parse_dosdevices(self.root / "nope").drives, {})

    def test_to_wine_local_mod_prefers_c(self):
        local = self.documents / "mods" / "LocalMod"
        self.assertEqual(
            to_wine(local, self.prefix),
            "C:\\users\\steamuser\\Documents\\Paradox Interactive"
            "\\Age of Wonders 4\\mods\\LocalMod")

    def test_to_wine_workshop_uses_z_never_s(self):
        # The workshop path is under s: (steamapps) with a longer target
        # than z:, but s: must never be serialized.
        mod = self.workshop / "3374954236"
        result = to_wine(mod, self.prefix)
        self.assertTrue(result.startswith("Z:\\"), result)
        self.assertEqual(result, "Z:" + str(mod).replace("/", "\\"))

    def test_to_wine_custom_drive_longest_match(self):
        target = self.custom / "some" / "folder"
        self.assertEqual(to_wine(target, self.prefix), "D:\\some\\folder")
        self.assertEqual(to_wine(self.custom, self.prefix), "D:\\")
        self.assertEqual(to_wine(self.prefix / "drive_c", self.prefix), "C:\\")
        self.assertEqual(to_wine("/", self.prefix), "Z:\\")

    def test_to_wine_accepts_drive_map(self):
        drives = parse_dosdevices(self.prefix)
        self.assertEqual(to_wine(self.custom / "x", drives), "D:\\x")

    def test_to_wine_rejects_relative_and_outside(self):
        with self.assertRaises(ValueError):
            to_wine("relative/path", self.prefix)
        # Without a catch-all drive, outside paths are an error.
        only_c = DriveMap({"C": self.prefix / "drive_c"})
        with self.assertRaises(ValueError):
            to_wine(self.workshop / "3374954236", only_c)
        with self.assertRaises(ValueError):
            to_wine(self.root / "elsewhere", self.root / "no-prefix")

    def test_from_wine_basic_and_forward_slashes(self):
        local = self.documents / "mods" / "LocalMod"
        self.assertEqual(
            from_wine(
                "C:\\users\\steamuser\\Documents\\Paradox Interactive"
                "\\Age of Wonders 4\\mods\\LocalMod", self.prefix),
            local)
        self.assertEqual(
            from_wine("c:/users/steamuser/Documents/Paradox Interactive"
                      "/Age of Wonders 4/mods/LocalMod", self.prefix),
            local)
        self.assertEqual(from_wine("D:\\", self.prefix), self.custom)
        self.assertEqual(from_wine("z:/", self.prefix), Path("/"))

    def test_from_wine_case_insensitive_components(self):
        # On disk it is "mods"; the launcher may write "Mods" or "MODS".
        result = from_wine(
            "C:\\USERS\\STEAMUSER\\documents\\paradox interactive"
            "\\AGE OF WONDERS 4\\Mods\\localmod", self.prefix)
        self.assertEqual(result, self.documents / "mods" / "LocalMod")

    def test_from_wine_preserves_nonexistent_tail(self):
        result = from_wine(
            "C:\\users\\steamuser\\Documents\\Paradox Interactive"
            "\\Age of Wonders 4\\MODS\\NotYetCreated\\Sub", self.prefix)
        # Existing components resolve case-insensitively; the tail is
        # preserved exactly as written.
        self.assertEqual(
            result,
            self.documents / "mods" / "NotYetCreated" / "Sub")

    def test_from_wine_s_drive_translates_when_present(self):
        self.assertEqual(
            from_wine("S:\\workshop\\content\\1669000\\3374954236",
                      self.prefix),
            self.workshop / "3374954236")

    def test_from_wine_rejects_malformed(self):
        bad = [
            "",                       # empty
            "C:foo",                  # drive-relative
            "C:",                     # drive-relative, bare
            "\\\\server\\share\\mod",  # UNC
            "//server/share/mod",     # UNC, forward slashes
            "/home/user/mod",         # plain POSIX path
            "relative\\path",         # no drive
            "C:\\users\\..\\secret",  # parent traversal
            "Q:\\nowhere",            # unknown drive
        ]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    from_wine(value, self.prefix)

    def test_round_trips(self):
        paths = [
            self.documents / "mods" / "LocalMod",
            self.documents,
            self.workshop / "3374954236",
            self.custom / "deep" / "nested",
            self.prefix / "drive_c",
            Path("/"),
        ]
        for path in paths:
            with self.subTest(path=str(path)):
                self.assertEqual(
                    from_wine(to_wine(path, self.prefix), self.prefix), path)

    def test_basename(self):
        self.assertEqual(basename("C:\\a\\mods\\Foo"), "Foo")
        self.assertEqual(basename("C:/a/mods/Foo"), "Foo")
        self.assertEqual(basename("C:\\a\\mods\\Foo\\"), "Foo")
        self.assertEqual(basename("/home/user/Foo"), "Foo")
        self.assertEqual(basename(""), "")

    def test_to_host_alias(self):
        self.assertIs(winepaths.to_host, winepaths.from_wine)


if __name__ == "__main__":
    unittest.main()
