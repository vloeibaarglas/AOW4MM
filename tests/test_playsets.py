"""Exercise sync against a temporary launcher database, never the live installation."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from aow4mm.manager import Manager
from aow4mm import playsets


SCHEMA = """
CREATE TABLE mods(id TEXT PRIMARY KEY, steamId TEXT, dirPath TEXT, displayName TEXT,
    name TEXT, source TEXT NOT NULL, status TEXT NOT NULL, timeUpdated INTEGER,
    createdDate INTEGER, isNew INTEGER);
CREATE TABLE playsets(id TEXT PRIMARY KEY, name TEXT, isActive INTEGER, loadOrder TEXT,
    createdOn INTEGER NOT NULL, updatedOn INTEGER, isRemoved INTEGER DEFAULT 0, pdxId INTEGER);
CREATE TABLE playsets_mods(playsetId TEXT REFERENCES playsets(id), modId TEXT REFERENCES mods(id),
    enabled INTEGER, position INTEGER);
INSERT INTO mods(id,steamId,displayName,source,status) VALUES
    ('one','1','First','steam','ready_to_play'), ('two','2','Second','steam','unsubscribed');
INSERT INTO playsets(id,name,isActive,createdOn,pdxId) VALUES
    ('a','Main',1,777,123), ('b','Other',0,888,NULL), ('c','Hidden',0,999,NULL);
UPDATE playsets SET isRemoved=1 WHERE id='c';
INSERT INTO playsets_mods VALUES ('a','two',0,1),('a','one',1,0),('c','one',1,0);
"""


class SyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.data = root / "data"
        self.db = root / "launcher-v2.sqlite"
        self.paths = (self.data, root, root/"game", root/"workshop/content/1669000")
        for mod in (root/"mods"/"New Local", self.paths[-1]/"1", self.paths[-1]/"3"):
            mod.mkdir(parents=True)
            (mod/"Example.acp").write_bytes(b"TEST.RPK\0")
        self.sql(SCHEMA)
        self.m = Manager(*self.paths)

    def sql(self, sql):
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript(sql)

    def query(self, sql):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql).fetchall()

    def act(self, op, **params):
        self.m.act(dict(op=op, rev=self.m.rev, **params))
        self.assert_synced()

    def assert_synced(self):
        self.assertIsNone(Manager(*self.paths).check_playlists())
        self.assertEqual(json.loads(self.m.file.read_bytes()), self.m.state)
        self.assertTrue(playsets.matches(self.m.state, playsets.read(self.db).state))
        self.assertEqual(self.query("PRAGMA foreign_key_check"), [])

    def test_first_run_and_matches_do_not_write_launcher(self):
        self.assertEqual(self.m.state["lists"], {"Main":["1","2"], "Other":[]})
        self.assertEqual(self.m.enabled(), ["1"])
        before = self.db.read_bytes()
        self.assert_synced()
        self.act("select", name="Main")
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual([d for d in (self.data/"backups").iterdir() if d.is_dir()], [])

    def test_edits_ids_metadata_and_backup(self):
        before = self.m.file.read_bytes()
        self.act("toggle", key="2")
        self.act("order", ids=["2","1"])
        self.act("rename", name="Renamed")
        self.assertEqual(self.query("SELECT name,pdxId,createdOn FROM playsets WHERE id='a'"),
                         [("Renamed",123,777)])
        self.assertEqual(self.query("SELECT modId,enabled,position FROM playsets_mods "
                                    "WHERE playsetId='a' ORDER BY position"), [("two",1,0),("one",1,1)])
        self.act("copy", name="Duplicate")
        self.act("delete")
        self.act("new", name="New playlist")
        self.act("select", name="Renamed")
        self.assertEqual(self.query("SELECT id FROM playsets WHERE isActive=1"), [("a",)])
        self.assertEqual(self.query("SELECT modId FROM playsets_mods WHERE playsetId='c'"), [("one",)])
        pair, = [d for d in (self.data/"backups").iterdir() if d.is_dir()]
        self.assertEqual((pair/"playlists.json").read_bytes(), before)
        self.assertTrue(playsets.matches(playsets.read(pair/self.db.name).state, json.loads(before)))

    def test_new_playset_stays_in_profile_without_using_old_cloud_id(self):
        self.sql("ALTER TABLE playsets ADD COLUMN pdxUserId TEXT; "
                 "UPDATE playsets SET pdxUserId='owner' WHERE isActive=1")
        self.act("new", name="Private")
        self.assertEqual(self.query("SELECT pdxUserId,pdxId FROM playsets WHERE name='Private'"),
                         [("owner", None)])

    def test_wal_backup_sees_uncheckpointed_launcher_edits(self):
        with closing(sqlite3.connect(self.db)) as launcher:
            launcher.execute("PRAGMA journal_mode=WAL")
            launcher.execute("UPDATE playsets_mods SET enabled=1 WHERE modId='two'")
            launcher.commit()
            remote = self.m.check_playlists()
            self.m.reconcile(remote, {"Main":"manager"}, "Main")
            pair, = [d for d in (self.data/"backups").iterdir() if d.is_dir()]
            self.assertTrue(playsets.matches(playsets.read(pair/self.db.name).state, remote))
            self.assert_synced()

    def test_new_workshop_and_local_entries(self):
        self.act("order", ids=["3","local:new local","1"])
        self.act("toggle", key="local:new local")
        self.act("copy", name="More")
        self.assertEqual(self.query("SELECT count(*) FROM mods"), [(4,)])
        self.assertEqual(self.query("SELECT name FROM mods WHERE source='local'"), [("New Local",)])

    def test_external_change_detected_even_after_comparison(self):
        self.sql("UPDATE playsets_mods SET enabled=1 WHERE modId='two'")
        conflict = self.m.check_playlists()
        self.assertEqual(playsets.differences(self.m.saved, conflict), ["Main"])
        self.sql("UPDATE playsets_mods SET position=3 WHERE modId='one'")
        before = self.m.file.read_bytes()
        with self.assertRaises(playsets.Diverged):
            self.m.reconcile(conflict, {"Main":"manager"}, "Main")
        with self.assertRaises(playsets.Diverged):
            self.act("new", name="Lost")
        self.assertEqual(before, self.m.file.read_bytes())
        self.assertEqual(self.m.state, json.loads(before))
        self.assertEqual(playsets.read(self.db).state["lists"]["Main"], ["2","1"])

    def test_select_launcher_for_all(self):
        self.sql("UPDATE playsets SET isActive=(id='b'); UPDATE playsets_mods SET position=5 WHERE modId='one'")
        before = self.db.read_bytes()
        remote = self.m.check_playlists()
        self.m.reconcile(remote, {"Main":"launcher"}, "Other")
        self.assertEqual(self.m.state["lists"]["Main"], ["2","1"])
        self.assertEqual(self.m.state["current"], "Other")
        self.assertEqual(self.db.read_bytes(), before)
        self.assert_synced()

    def test_mixed_sources_and_one_sided_lists(self):
        self.sql("UPDATE playsets SET name='Remote' WHERE id='b'; "
                 "UPDATE playsets_mods SET enabled=1 WHERE modId='two'")
        remote = self.m.check_playlists()
        self.m.reconcile(remote, {"Main":"manager", "Other":"manager", "Remote":"launcher"}, "Remote")
        self.assertEqual(set(self.m.state["lists"]), {"Main","Other","Remote"})
        self.assertEqual(self.m.state["disabled"]["Main"], ["2"])
        self.assert_synced()
        self.sql("UPDATE playsets SET isRemoved=1 WHERE name='Other'")
        self.m.reconcile(self.m.check_playlists(), {"Other":"launcher"}, "Main")
        self.assertNotIn("Other", self.m.state["lists"])
        self.assert_synced()

    def test_active_only_and_order_only(self):
        self.sql("UPDATE playsets SET isActive=(id='b')")
        remote = self.m.check_playlists()
        self.assertEqual(playsets.differences(self.m.saved, remote), [])
        self.m.reconcile(remote, {}, "Main")
        self.assert_synced()
        self.sql("UPDATE playsets_mods SET position=8 WHERE modId='one'")
        self.assertEqual(playsets.differences(self.m.saved, self.m.check_playlists()), ["Main"])

    def test_failed_json_rolls_back_sql(self):
        before = self.m.file.read_bytes()
        with patch("aow4mm.manager.save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.act("toggle", key="1")
        self.assertEqual(self.m.file.read_bytes(), before)
        self.assert_synced()

    def test_failed_sql_rolls_back_json(self):
        self.sql("""CREATE TRIGGER fail BEFORE INSERT ON playsets_mods
                 BEGIN SELECT RAISE(ABORT,'busy'); END;""")
        with self.assertRaisesRegex(ValueError, "busy"):
            self.act("toggle", key="1")
        self.assert_synced()

    def test_commit_failure_after_json_replace(self):
        self.sql("""CREATE TABLE bad(ref TEXT REFERENCES mods(id) DEFERRABLE INITIALLY DEFERRED);
                 CREATE TRIGGER bad_insert AFTER INSERT ON playsets_mods
                 BEGIN INSERT INTO bad VALUES ('missing'); END;""")
        before = self.m.file.read_bytes()
        with self.assertRaisesRegex(ValueError, "FOREIGN KEY"):
            self.act("toggle", key="1")
        self.assertEqual(self.m.file.read_bytes(), before)
        self.assert_synced()

    def test_binary_trials_are_private(self):
        before = self.db.read_bytes()
        with patch.object(self.m, "launch"):
            self.act("start")
            self.act("pause")
            self.act("launch", continue_game=True)
            self.act("resume")
            self.act("pass", review=True)
            self.act("manual", ids=["1"])
            self.act("fail")
            self.act("stop")
        self.assertEqual(self.db.read_bytes(), before)

    def test_launcher_missing_after_start(self):
        self.db.rename(self.db.with_suffix(".old"))
        with self.assertRaises(ValueError):
            self.act("toggle", key="1")
        self.assertFalse(self.db.exists())
        self.assertEqual(self.m.state, json.loads(self.m.file.read_bytes()))

    def test_native_prompt_and_cancel(self):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        try:
            from PySide6.QtWidgets import QApplication
            from PySide6.QtCore import QTimer
            from aow4mm.ui.desktop import Window, PlaylistDialog
        except ModuleNotFoundError as exc:
            if exc.name == "PySide6":
                self.skipTest("Requires PySide6")
            raise
        app = QApplication.instance() or QApplication([])
        self.sql("UPDATE playsets_mods SET enabled=1 WHERE modId='two'")
        before = self.db.read_bytes(), self.m.file.read_bytes()
        w = Window(self.m)
        self.addCleanup(w.close)
        with patch.object(PlaylistDialog, "exec", return_value=0):
            w.check_playlists()
        self.assertTrue(w.pending_sync)
        self.assertEqual(before, (self.db.read_bytes(), self.m.file.read_bytes()))
        seen = []
        def choose():
            dialog = app.activeModalWidget()
            seen.append((list(dialog.sources), dialog.apply.isEnabled(), dialog.details.toPlainText()))
            dialog.choose_all(2)
            if dialog.apply.isEnabled():
                dialog.apply.click()
            else:
                dialog.reject()
        QTimer.singleShot(0, choose)
        w.check_playlists()
        self.assertEqual(seen[0][:2], (["Main"],False))
        self.assertIn("Second", seen[0][2])
        self.assertFalse(w.pending_sync)
        self.assertEqual(self.m.enabled(), ["1","2"])
        self.assert_synced()

