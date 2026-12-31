"""B10: read-only recovery, corrupt session journal, Linux no-install."""
from pathlib import Path
from base64 import b64encode
from hashlib import sha256
import json
import tempfile
import unittest
from unittest.mock import patch

from aow4mm import locations
from aow4mm import manager


def make_dirs(root):
    data, doc = root / "data", root / "doc"
    game, workshop = root / "game", root / "workshop"
    for folder in (data, doc / "mods", game, workshop):
        folder.mkdir(parents=True)
    (game / "AOW4.exe").touch()
    (doc / "content_load.json").write_bytes(b'{"enabledMods":[]}\n')
    return data, doc, game, workshop


def fake_proc(root, game=True):
    proc = root / "proc"
    entry = proc / "4242"
    entry.mkdir(parents=True)
    (entry / "cmdline").write_bytes(
        b"/games/Age of Wonders 4/AOW4.exe\0" if game else b"/usr/bin/editor\0")
    (entry / "environ").write_bytes(b"SteamAppId=1669000\0")
    (entry / "stat").write_text("4242 (AOW4.exe) S " + " ".join(["1"] * 30))
    return proc


class ReadOnlyRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data, self.doc, self.game, self.workshop = make_dirs(self.root)

    def construct(self):
        return manager.Manager(self.data, self.doc, self.game, self.workshop)

    def test_corrupt_state_readonly_degrades_in_memory(self):
        (self.data / "playlists.json").write_text("{corrupt")
        (self.data / "settings.json").write_text('{"dark": "yes", "hide": true}')
        with patch.object(manager, "save", side_effect=PermissionError("read-only")):
            m = self.construct()
        self.assertTrue(m.state["lists"])
        self.assertTrue(m.prefs["hide"])
        self.assertFalse(m.prefs["dark"])
        self.assertTrue(any("could not be saved" in w for w in m.load_warnings))

    def test_missing_state_readonly_degrades_in_memory(self):
        with patch.object(manager, "save", side_effect=PermissionError("read-only")):
            m = self.construct()
        self.assertTrue(m.state["lists"])
        self.assertTrue(m.digest)

    def test_valid_state_readonly_still_loads(self):
        m = self.construct()
        with patch.object(manager, "save", side_effect=PermissionError("read-only")):
            again = self.construct()
        self.assertEqual(again.state["lists"], m.state["lists"])


class CorruptJournal(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data, self.doc, self.game, self.workshop = make_dirs(self.root)
        self.target = self.doc / "content_load.json"
        self.sentinel = self.target.read_bytes()

    def session(self, **kw):
        return manager.GameSession(self.doc, self.game, self.data, **kw)

    def valid_record(self, **over):
        record = dict(original=b64encode(self.sentinel).decode(),
                      target=str(self.target),
                      hash=sha256(b"payload").hexdigest())
        record.update(over)
        return record

    def test_journal_corruption_matrix(self):
        variants = [
            b"", b"{", b"null", b"[]", b'"text"', b"42",
            json.dumps({"target": str(self.target)}).encode(),
            json.dumps(self.valid_record(hash="xyz")).encode(),
            json.dumps(self.valid_record(original="!!!not-base64!!!")).encode(),
            json.dumps(self.valid_record(original=123)).encode(),
            json.dumps(self.valid_record(target=123)).encode(),
            json.dumps(self.valid_record(phase="bogus")).encode(),
            json.dumps(self.valid_record(snapshot=[["a", 1]])).encode(),
            json.dumps(self.valid_record(started="yes")).encode(),
        ]
        for raw in variants:
            with self.subTest(raw=raw[:40]):
                journal = self.data / "session.json"
                journal.write_bytes(raw)
                session = self.session()
                self.assertIsNone(session.check_target())
                self.assertFalse(session.busy())
                session.restore()
                self.assertEqual(self.target.read_bytes(), self.sentinel)
                self.assertFalse(journal.exists())
                self.assertTrue(list(self.data.glob("session.corrupt-*.json")))
                self.assertEqual(session.message.key, "session.journal_corrupt")
                for aside in self.data.glob("session.corrupt-*.json"):
                    aside.unlink()

    def test_corrupt_journal_readonly_preserve_failure(self):
        journal = self.data / "session.json"
        journal.write_bytes(b"")
        session = self.session()
        with patch.object(manager, "_preserve", return_value=None):
            self.assertIsNone(session.check_target())
            self.assertFalse(session.busy())
            self.assertIsNone(session.check_target())
        self.assertEqual(self.target.read_bytes(), self.sentinel)
        self.assertTrue(journal.exists())

    def test_valid_journal_and_wrong_target_unchanged(self):
        journal = self.data / "session.json"
        journal.write_text(json.dumps(self.valid_record()))
        self.assertIsNotNone(self.session().check_target())
        journal.write_text(json.dumps(
            self.valid_record(target=str(self.root / "elsewhere/content_load.json"))))
        with self.assertRaises(locations.FolderError):
            self.session().check_target()

    def test_manager_startup_with_empty_journal(self):
        (self.data / "session.json").write_bytes(b"")
        m = manager.Manager(self.data, self.doc, self.game, self.workshop)
        self.assertEqual(self.target.read_bytes(), self.sentinel)
        self.assertTrue(any("corrupt" in w for w in m.load_warnings))


class LinuxNoInstall(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data, self.doc, self.game, self.workshop = make_dirs(self.root)

    def test_game_running_generic_proc_scan(self):
        with patch.object(locations, "IS_LINUX", True):
            self.assertTrue(manager.game_running(None, fake_proc(self.root, True)))
            self.assertFalse(manager.game_running(None, fake_proc(self.root / "b", False)))

    def test_busy_with_journal_no_install_record(self):
        target = self.doc / "content_load.json"
        original = target.read_bytes()
        payload = b'{"enabledMods":[{"path":"x"}]}'
        target.write_bytes(payload)
        record = dict(original=b64encode(original).decode(), target=str(target),
                      hash=sha256(payload).hexdigest())
        (self.data / "session.json").write_text(json.dumps(record))
        session = manager.GameSession(self.doc, self.game, self.data,
                                      proc_root=fake_proc(self.root, True))
        with patch.object(locations, "IS_LINUX", True):
            self.assertTrue(session.busy())  # no AttributeError, game seen
            self.assertEqual(target.read_bytes(), payload)
            session.proc_root = fake_proc(self.root / "c", False)
            self.assertFalse(session.busy())  # exited: restore
        self.assertEqual(target.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
