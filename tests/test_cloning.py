"""Cloning and RPK-date checks use only temporary mock game and mod folders."""
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from aow4mm import library
from aow4mm.manager import Manager
from aow4mm import steam
from tests.test_manager import array, string, table


class CloneTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.doc = base / "Age of Wonders 4"
        self.local = self.doc / "mods"
        self.local.mkdir(parents=True)
        game = base / "game"
        packs = game / "Content/DLC/Packs"
        packs.mkdir(parents=True)
        self.pack = packs / "Hero_Events.rpk"
        self.pack.write_bytes(b"example")
        os.utime(self.pack,(2500,2500))
        self.ws = base / "workshop/content/1669000"
        self.source = self.ws / "123"
        (self.source/".metadata").mkdir(parents=True)
        (self.source/".metadata/metadata.json").write_text('{"name":"Workshop Title"}')
        (self.source/"Packs").mkdir()
        (self.source/"Packs/custom.rpk").write_bytes(b"custom")
        self.acp = self.source / "Package Name.acp"
        pack = array(b"\x04\x12@\0",table(f1=string(b"HERO_EVENTS.RPK")))
        self.acp.write_bytes(b"CPR\0"+bytes(32)+table(f20=string(b"BASE"), f38=pack))
        self.paths = (base/"data",self.doc,game,self.ws)
        self.m = Manager(*self.paths)
        self.m.lib.mods["123"]["updated"] = 2000

    def test_copy_and_rescan(self):
        before = self.m.file.read_bytes()
        lib, dest = self.m.clone_workshop("123")
        self.assertEqual(dest,self.local/"Package Name")
        for p in self.source.rglob("*"):
            if p.is_file():
                other = dest/p.relative_to(self.source)
                self.assertEqual(other.read_bytes(),p.read_bytes())
                self.assertEqual(other.stat().st_mtime_ns,p.stat().st_mtime_ns)
        self.assertIn("local:package name",lib.mods)
        self.assertEqual(self.m.file.read_bytes(),before)
        mod = Manager(*self.paths).view()["mods"]["local:package name"]
        self.assertEqual(mod["installed"],2000)
        self.assertEqual(mod["stale"],["HERO_EVENTS.RPK"])
        os.utime(dest/self.acp.name,(2100000000,2100000000))
        mod = Manager(*self.paths).view()["mods"]["local:package name"]
        self.assertEqual(mod["installed"],2100000000)
        self.assertFalse(mod["stale"])

    def test_existing_folder_untouched(self):
        _, dest = self.m.clone_workshop("123")
        local = dest/self.acp.name
        local.write_bytes(b"my edits")
        with self.assertRaises(FileExistsError):
            self.m.clone_workshop("123")
        self.assertEqual(local.read_bytes(),b"my edits")
        self.assertNotEqual(local.read_bytes(),self.acp.read_bytes())

    def test_bad_sources_and_failed_copy(self):
        with self.assertRaises(ValueError):
            self.m.clone_workshop("local:package name")
        with self.assertRaises(ValueError):
            self.m.clone_workshop("123","../bad.acp")
        with patch("aow4mm.library.shutil.copytree",side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.m.clone_workshop("123")
        self.assertFalse(list(self.local.iterdir()))
        (self.source/"second.acp").touch()
        with self.assertRaises(ValueError):
            self.m.clone_workshop("123")
        _, dest = self.m.clone_workshop("123","second.acp")
        self.assertEqual(dest.name,"second")
        self.assertTrue((dest/self.acp.name).is_file())

    def test_dependency_provider(self):
        (self.ws/"456").mkdir()
        (self.ws/"456/Addon.acp").write_bytes(
            b"CPR\0"+bytes(32)+table(f20=string(b"ADDON"),f33=b"\x01\0\0\0"+string(b"BASE")))
        self.m.lib,_ = self.m.clone_workshop("123")
        self.assertEqual(self.m.view()["mods"]["456"]["deps"],["123"])
        key = "local:package name"
        self.m.act(dict(op="order",rev=self.m.rev,ids=[key]))
        self.assertEqual(self.m.view()["mods"]["456"]["deps"],[key])
        with self.assertRaises(ValueError):
            self.m.act(dict(op="order",rev=self.m.rev,ids=[key,"123"]))

    def test_launch_guard_clone_and_original(self):
        self.m.lib, _ = self.m.clone_workshop("123")
        key = "local:package name"
        (self.paths[2] / "AOW4.exe").touch()
        with patch("aow4mm.manager.game_running", return_value=False), \
                patch("aow4mm.manager.subprocess.Popen") as popen:
            popen.return_value.poll.return_value = 0
            # Either copy alone launches normally.
            for ids in ([key], ["123"]):
                self.m.launch(ids)
                self.assertFalse(self.m.session.busy())
            calls = popen.call_count
            # A pre-existing enabled pair is refused at launch, in any order,
            # before any process is spawned or config substituted.
            for ids in ([key, "123"], ["123", key]):
                with self.assertRaisesRegex(ValueError, "Disable the other copy"):
                    self.m.launch(ids)
            self.assertEqual(popen.call_count, calls)
            self.assertFalse((self.doc / "content_load.json").exists())
            # Binary-test trial launch of the pair is refused too. The pair is
            # planted directly in state, simulating an imported playlist that
            # bypassed the edit-time check.
            self.m.state["lists"][self.m.state["current"]] = [key, "123"]
            self.m.commit()
            with self.assertRaisesRegex(ValueError, "Disable the other copy"):
                self.m.act(dict(op="manual", rev=self.m.rev, ids=[key, "123"]))
            self.assertEqual(popen.call_count, calls)

    def test_compare_independent_of_steam_releases(self):
        m = self.m
        self.assertEqual(m.lib.rpk_times,{"HERO_EVENTS.RPK":2500})
        self.assertEqual(m.view()["mods"]["123"]["stale"],["HERO_EVENTS.RPK"])
        m.cache = {"patches":[{"date":4000}],"items":{"123":{"updated":3000}}}
        mod = m.view()["mods"]["123"]
        self.assertEqual(mod["behind"],1)
        self.assertTrue(mod["pending"])
        self.assertEqual(mod["stale"],["HERO_EVENTS.RPK"])
        m.lib.mods["123"]["updated"] = 3000
        self.assertEqual(m.view()["mods"]["123"]["hook_label"],"No newer game files")

    def test_unknown_and_equal_dates(self):
        mod = dict(updated=1000,behind=4,hooks={"X.RPK":[]})
        steam.check_hooks(mod, {"X.RPK":1000})
        self.assertEqual(mod["hook_status"],"current")
        for changes in [dict(updated=0),dict(partial=True),dict(hooks={"MISSING.RPK":[]}),dict(hooks={})]:
            unverified = mod | changes
            steam.check_hooks(unverified,{"X.RPK":1000})
            self.assertNotEqual(unverified["hook_status"],"current")
        mod["hooks"]["Y.RPK"] = ["a","b"]
        steam.check_hooks(mod,{"X.RPK":1000,"Y.RPK":1001})
        self.assertEqual(mod["stale"],["Y.RPK"])

