"""Portable installation and launch target checks, with no writes to the game."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aow4mm import locations
from aow4mm.manager import Manager, GameSession, save


class Locations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "Portable tools/AOW4MM/data"
        self.data.mkdir(parents=True)
        documents = self.root / "Redirected Documents"
        self.doc = documents / "Paradox Interactive/Age of Wonders 4"
        (self.doc / "mods").mkdir(parents=True)
        self.cfg = self.doc / "content_load.json"
        self.cfg.write_bytes(b'{"disabledDLC":["original"]}')
        self.steam = self.root / "Steam"
        self.other = self.root / "Another Steam Library"
        self.game = self.other / "steamapps/common/Custom install"
        self.game.mkdir(parents=True)
        (self.game / "AOW4.exe").touch()
        (self.other / "steamapps/appmanifest_1669000.acf").write_text('"installdir"   "Custom install"')
        self.ws = self.steam / "steamapps/workshop/content/1669000"
        (self.ws / "123").mkdir(parents=True)
        (self.ws / "123/Test.acp").write_bytes(b"TEST.RPK\0")
        (self.steam / "steamapps/libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n"1"\n{\n"path"\t' + json.dumps(str(self.other)) + '\n}\n}')
        # These fixtures model the Windows layout; select that branch
        # explicitly so the suite also passes on Linux.
        flag = patch("aow4mm.locations.IS_LINUX", False)
        flag.start()
        self.addCleanup(flag.stop)
        for target, value in [("aow4mm.locations.document_roots", [self.root/"empty", documents]),
                              ("aow4mm.locations.steam_roots", [self.steam]), ("aow4mm.manager.game_running", False)]:
            mock = patch(target,return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_auto_and_moved_manager(self):
        self.assertEqual(locations.discover(), (self.doc, self.game, self.ws))
        for data in [self.data, self.root/"new folder"]:
            m = Manager(data)
            self.assertEqual(m.paths, (self.doc, self.game, self.ws))
            self.assertIn("123",m.lib.mods)
            self.assertEqual(m.session.target,self.cfg)
            self.assertEqual(m.session.exe,self.game/"AOW4.exe")
            self.assertFalse((data.parent.parent/"content_load.json").exists())

    def test_legacy_library_and_optional_workshop(self):
        (self.steam / "steamapps/libraryfolders.vdf").write_text('"1"  '+json.dumps(str(self.other)))
        self.ws.rename(self.ws.with_name("other"))
        self.assertEqual(locations.configured(self.data)[:2],(self.doc,self.game))
        self.assertFalse(locations.configured(self.data)[2].is_dir())

    def test_manual_selection_and_reset(self):
        m = Manager(self.data)
        manual = self.root / "Custom game data"
        (manual / "mods/Local").mkdir(parents=True)
        (manual / "content_load.json").write_text("{}")
        (manual / "mods/Local/test.acp").write_bytes(b"TEST.RPK\0")
        original = m.file.read_bytes()
        m.change_folders({"documents":str(manual)})
        self.assertIn("local:local",m.lib.mods)
        self.assertEqual(m.session.target,manual/"content_load.json")
        self.assertEqual(Manager(self.data).paths, (manual,self.game,self.ws))
        m.change_folders({})
        self.assertNotIn("local:local",m.lib.mods)
        self.assertEqual(Manager(self.data).paths, (self.doc,self.game,self.ws))
        self.assertEqual(original,m.file.read_bytes())

    def test_wrong_parent_or_bad_override(self):
        m = Manager(self.data)
        parent = self.doc.parent
        (parent/"content_load.json").write_text("{}")
        for key in locations.KEYS:
            with self.assertRaises(ValueError):
                m.change_folders({key:str(parent)})
        self.assertEqual(m.paths,(self.doc,self.game,self.ws))
        self.assertFalse((self.data/"folders.json").exists())
        with self.assertRaises(ValueError):
            GameSession(parent,self.game,self.data).launch([])
        self.assertEqual((parent/"content_load.json").read_text(),"{}")
        save(self.data/"folders.json",{"documents":str(parent)})
        with self.assertRaises(locations.FolderError):
            Manager(self.data)

    def test_game_change_and_launch_target(self):
        new_game = self.root/"other/steamapps/common/Age of Wonders 4"
        new_game.mkdir(parents=True)
        (new_game/"AOW4.exe").touch()
        ws = new_game.parent.parent/"workshop/content/1669000"
        (ws/"456").mkdir(parents=True)
        (ws/"456/test.acp").write_bytes(b"Test.RPK\0")
        m = Manager(self.data)
        m.change_folders({"game":str(new_game)})
        self.assertEqual(m.paths,(self.doc,new_game,ws))
        before = self.cfg.read_bytes()
        with patch("aow4mm.manager.subprocess.Popen") as start:
            start.return_value.poll.return_value = None
            m.launch(["456"])
            start.assert_called_once_with([str(new_game/"AOW4.exe")],cwd=new_game)
            self.assertEqual(json.loads(self.cfg.read_bytes())["enabledMods"],[{"path":str(ws/"456")}])
            with self.assertRaises(ValueError):
                m.change_folders({})
            save(self.data/"folders.json",{"documents":str(self.doc.parent)})
            with self.assertRaises(locations.FolderError):
                Manager(self.data)
            with self.assertRaises(locations.FolderError):
                GameSession(self.doc.parent,new_game,self.data).restore()
            self.assertTrue(m.session.journal.exists())
            save(self.data/"folders.json",{})
            Manager(self.data).session.busy()
            self.assertEqual(self.cfg.read_bytes(),before)

