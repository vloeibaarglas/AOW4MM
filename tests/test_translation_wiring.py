"""C5: path translation wiring against a fake Proton prefix."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from tests import linux_only
from aow4mm import locations
from aow4mm.manager import GameSession, Manager
from aow4mm import playsets

SCHEMA = """
CREATE TABLE mods(id TEXT PRIMARY KEY, steamId TEXT, dirPath TEXT, displayName TEXT,
    name TEXT, source TEXT NOT NULL, status TEXT NOT NULL, timeUpdated INTEGER,
    createdDate INTEGER, isNew INTEGER);
CREATE TABLE playsets(id TEXT PRIMARY KEY, name TEXT, isActive INTEGER, loadOrder TEXT,
    createdOn INTEGER NOT NULL, updatedOn INTEGER, isRemoved INTEGER DEFAULT 0, pdxId INTEGER);
CREATE TABLE playsets_mods(playsetId TEXT, modId TEXT, enabled INTEGER, position INTEGER);
INSERT INTO playsets(id,name,isActive,createdOn) VALUES ('a','Main',1,777);
"""


class FakePrefix(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.root = root
        self.prefix = root / "compatdata/1669000/pfx"
        self.doc = (self.prefix / "drive_c/users/steamuser/Documents"
                    / "Paradox Interactive/Age of Wonders 4")
        self.local = self.doc / "mods/My Local"
        self.game = root / "steamapps/common/Age of Wonders 4"
        self.workshop = root / "steamapps/workshop/content/1669000"
        self.steam_mod = self.workshop / "123"
        for folder in (self.local, self.steam_mod, self.game, root / "data"):
            folder.mkdir(parents=True)
        (self.game / "AOW4.exe").write_bytes(b"MZ")
        (self.doc / "content_load.json").write_text(json.dumps(
            {"enabledMods": [], "disabledDLC": [], "enabledUGC": []}))
        devices = self.prefix / "dosdevices"
        devices.mkdir()
        if os.name != "nt":  # Windows cannot name a link "c:"
            (devices / "c:").symlink_to("../drive_c")
            (devices / "z:").symlink_to("/")
        self.data = root / "data"

    def session(self, prefix="default"):
        return GameSession(self.doc, self.game, self.data,
                           self.prefix if prefix == "default" else prefix,
                           self.workshop)

    def launch(self, session, paths):
        with patch("aow4mm.manager.game_running", return_value=False), \
                patch("aow4mm.manager.subprocess.Popen") as popen:
            popen.return_value.poll.return_value = None
            session.launch([str(p) for p in paths])
        return json.loads((self.doc / "content_load.json").read_text())


class ContentLoadTests(FakePrefix):
    @linux_only
    def test_write_wine_paths_and_round_trip(self):
        session = self.session()
        config = self.launch(session, [self.local, self.steam_mod])
        written = [entry["path"] for entry in config["enabledMods"]]
        self.assertEqual(written[0],
                         r"C:\users\steamuser\Documents\Paradox Interactive"
                         r"\Age of Wonders 4\mods\My Local")
        self.assertTrue(written[1].startswith("Z:\\"), written)
        self.assertTrue(written[1].endswith(r"\workshop\content\1669000\123"))
        self.assertFalse(session.translation_fallback)
        # Reading back yields the host paths, canonically equal.
        self.assertEqual(session.existing_enabled_paths(),
                         [self.local, self.steam_mod])
        self.assertTrue(session.enabled_paths_match([self.local, self.steam_mod]))

    @linux_only
    def test_s_alias_and_case_slash_variants_compare_equal(self):
        session = self.session()
        (self.doc / "content_load.json").write_text(json.dumps({"enabledMods": [
            {"path": r"S:\workshop\content\1669000\123"},
            {"path": "c:/USERS/steamuser/documents/paradox interactive/"
                     "age of wonders 4/MODS/my local"},
        ]}))
        self.assertEqual(session.existing_enabled_paths(),
                         [self.steam_mod, self.local])
        self.assertTrue(session.enabled_paths_match([self.steam_mod, self.local]))

    def test_windows_identity_without_prefix(self):
        with patch.object(locations, "IS_LINUX", False):
            session = self.session(prefix=None)
            config = self.launch(session, [self.local, self.steam_mod])
        written = [entry["path"] for entry in config["enabledMods"]]
        self.assertEqual(written, [str(self.local), str(self.steam_mod)])
        self.assertFalse(session.translation_fallback)

    @linux_only
    def test_linux_no_prefix_falls_back_with_warning(self):
        with patch.object(locations, "IS_LINUX", True):
            session = self.session(prefix=None)
            config = self.launch(session, [self.steam_mod])
        self.assertEqual(config["enabledMods"], [{"path": str(self.steam_mod)}])
        self.assertTrue(session.translation_fallback)
        self.assertEqual(session.message.key, "session.path_fallback")

    @linux_only
    def test_untranslatable_path_falls_back(self):
        session = self.session()
        # Remove the catch-all drive: workshop path is outside every drive.
        (self.prefix / "dosdevices/z:").unlink()
        config = self.launch(session, [self.local, self.steam_mod])
        written = [entry["path"] for entry in config["enabledMods"]]
        self.assertTrue(written[0].startswith("C:\\"))
        self.assertEqual(written[1], str(self.steam_mod))
        self.assertTrue(session.translation_fallback)


class PlaysetTests(FakePrefix):
    def setUp(self):
        super().setUp()
        self.db_path = self.doc / "launcher-v2.sqlite"
        with closing(sqlite3.connect(self.db_path)) as db:
            db.executescript(SCHEMA)

    def mods(self):
        return {
            "local:my local": dict(name="My Local", path=str(self.local)),
            "123": dict(name="Steam Mod", path=str(self.steam_mod)),
        }

    @linux_only
    def test_register_writes_wine_dirpath_and_reads_back_host(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            launcher = playsets.Launcher(db, self.prefix, self.workshop)
            launcher.register(db, "local:my local", self.mods())
            launcher.register(db, "123", self.mods())
            db.commit()
            rows = dict(db.execute("SELECT steamId, dirPath FROM mods").fetchall())
            local_row = db.execute(
                "SELECT dirPath FROM mods WHERE steamId IS NULL").fetchone()[0]
        self.assertTrue(local_row.startswith("C:\\"), local_row)
        self.assertTrue(rows["123"].startswith("Z:\\"), rows)
        self.assertNotIn("S:", local_row + rows["123"])
        read = playsets.read(self.db_path, self.prefix, self.workshop)
        self.assertEqual(read.dir_paths["local:my local"], self.local)
        self.assertEqual(read.dir_paths["123"], self.steam_mod)

    @linux_only
    def test_local_key_from_windows_dirpath_and_s_alias_row(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            db.execute("INSERT INTO mods VALUES ('l',NULL,?,?,?,?,?,0,0,0)",
                       (r"C:\users\steamuser\Documents\Paradox Interactive"
                        r"\Age of Wonders 4\mods\My Local",
                        "My Local", "My Local", "local", "ready_to_play"))
            db.execute("INSERT INTO mods VALUES ('s','123',?,?,?,?,?,0,0,0)",
                       (r"S:\workshop\content\1669000\123",
                        "Steam Mod", None, "steam", "ready_to_play"))
            db.execute("INSERT INTO playsets_mods VALUES ('a','l',1,0)")
            db.execute("INSERT INTO playsets_mods VALUES ('a','s',1,1)")
            db.commit()
        read = playsets.read(self.db_path, self.prefix, self.workshop)
        self.assertEqual(read.state["lists"]["Main"], ["local:my local", "123"])
        self.assertEqual(read.dir_paths["local:my local"], self.local)
        self.assertEqual(read.dir_paths["123"], self.steam_mod)
        # Canonical divergence compare: same state, no differences.
        self.assertTrue(playsets.matches(read.state, read.state))
        self.assertEqual(
            playsets.canonical_path(r"S:/WORKSHOP/content/1669000/123",
                                    self.prefix, self.workshop),
            playsets.canonical_path(str(self.steam_mod), self.prefix,
                                    self.workshop))

    def test_register_windows_identity_without_prefix(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            launcher = playsets.Launcher(db)
            launcher.register(db, "123", self.mods())
            db.commit()
            row = db.execute("SELECT dirPath FROM mods").fetchone()[0]
        self.assertEqual(row, str(self.steam_mod))
        self.assertFalse(launcher.translation_fallback)


@linux_only
class ManagerPrefixTests(FakePrefix):
    def test_prefix_derived_from_documents(self):
        self.assertEqual(locations.derive_prefix(self.doc), self.prefix)
        self.assertIsNone(locations.derive_prefix(self.root / "Documents"))
        manager = Manager(self.data, self.doc, self.game, self.workshop)
        self.assertEqual(manager.prefix, self.prefix)
        self.assertEqual(manager.session.prefix, self.prefix)
        self.assertEqual(manager.lib.prefix, self.prefix)


if __name__ == "__main__":
    unittest.main()
