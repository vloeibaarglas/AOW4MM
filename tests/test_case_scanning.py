"""Case-sensitive filesystem scanning: uppercase extensions, Mods, collisions."""
import os
from pathlib import Path
import tempfile
import unittest

from tests import linux_only
from aow4mm import library
from aow4mm import locations


class CaseScanning(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.doc = base / "Age of Wonders 4"
        self.doc.mkdir(parents=True)
        self.game = base / "game"
        (self.game / "Content").mkdir(parents=True)
        self.ws = base / "workshop/content/1669000"
        self.ws.mkdir(parents=True)

    def local_mod(self, mods_name, folder, acp="Mod.acp"):
        path = self.doc / mods_name / folder
        path.mkdir(parents=True)
        (path / acp).write_bytes(b"TEST.RPK\0")
        return path

    def scan(self):
        return library.Library(self.doc, self.game, self.ws)

    def test_uppercase_extensions_and_thumbnail(self):
        folder = self.local_mod("Mods", "Upper", "Package.ACP")
        (folder / "Thumbnail.PNG").write_bytes(b"png")
        workshop = self.ws / "123"
        workshop.mkdir()
        (workshop / "Addon.Acp").write_bytes(b"TEST.RPK\0")
        pack = self.game / "Content/Packs/TEST.RPK"
        pack.parent.mkdir()
        pack.write_bytes(b"pack")
        os.utime(pack, (2500, 2500))
        lib = self.scan()
        self.assertIn("local:upper", lib.mods)
        self.assertFalse(lib.mods["local:upper"]["missing"])
        self.assertEqual(lib.thumbs["local:upper"], folder / "Thumbnail.PNG")
        self.assertIn("123", lib.mods)
        self.assertEqual(lib.rpk_times, {"TEST.RPK": 2500})

    def test_no_local_mods_folder_is_normal(self):
        def missing():
            return [str(w) for w in self.scan().warnings if "Missing directory" in str(w)]
        self.assertEqual(missing(), [])
        self.doc.rmdir()
        self.assertEqual(missing(), [f"Missing directory: {self.doc}"])

    def test_clone_creates_the_mods_folder(self):
        source = self.ws / "123"
        source.mkdir()
        (source / "Example.acp").write_bytes(b"TEST.RPK\0")
        library.clone_local(source, locations.mods_dir(self.doc))
        self.assertTrue((self.doc / "mods/Example/Example.acp").is_file())

    def test_mods_capital_dir_accepted(self):
        self.local_mod("Mods", "Only")
        self.assertEqual(locations.local_mods_dirs(self.doc), [self.doc / "Mods"])
        self.assertEqual(locations.mods_dir(self.doc), self.doc / "Mods")
        self.assertTrue(locations.valid_documents(self.doc))
        self.assertIn("local:only", self.scan().mods)

    @linux_only
    def test_both_mods_dirs_scanned_with_warning(self):
        self.local_mod("mods", "Lower")
        self.local_mod("Mods", "Capital")
        lib = self.scan()
        self.assertIn("local:lower", lib.mods)
        self.assertIn("local:capital", lib.mods)
        self.assertEqual(locations.mods_dir(self.doc), self.doc / "mods")
        self.assertTrue(any("Both mods and Mods" in str(w) for w in lib.warnings))

    @linux_only
    def test_local_case_collision_warns_and_keeps_first(self):
        kept = self.local_mod("mods", "Foo")
        skipped = self.local_mod("mods", "foo")
        if kept.samefile(skipped):
            self.skipTest("case-insensitive filesystem")
        lib = self.scan()
        self.assertEqual(lib.mods["local:foo"]["path"], str(kept))
        warnings = [str(w) for w in lib.warnings if "differ only by letter case" in str(w)]
        self.assertEqual(len(warnings), 1)
        self.assertIn(str(kept), warnings[0])
        self.assertIn(str(skipped), warnings[0])

    def test_workshop_validation_uppercase_acp(self):
        folder = self.ws / "456"
        folder.mkdir()
        (folder / "Addon.ACP").write_bytes(b"TEST.RPK\0")
        self.assertTrue(locations.has_acp(folder))
        self.assertTrue(locations.workshop_has_acp(self.ws))
        self.assertTrue(locations.valid_workshop(self.ws))

    def test_clone_local_uppercase_acp(self):
        source = self.ws / "789"
        source.mkdir()
        (source / "Package.ACP").write_bytes(b"TEST.RPK\0")
        target = library.clone_local(source, self.doc / "Mods")
        self.assertEqual(target, self.doc / "Mods/Package")
        self.assertTrue((target / "Package.ACP").is_file())

    def test_suffix_paths_missing_folder(self):
        self.assertEqual(locations.suffix_paths(self.doc / "nope", ".acp"), [])
        self.assertEqual(locations.suffix_paths(self.doc / "nope", ".rpk", recursive=True), [])


if __name__ == "__main__":
    unittest.main()
