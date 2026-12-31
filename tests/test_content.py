"""Reading, comparing and tracking game entries, on small generated files."""
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from aow4mm import content, library, manager, steam
from tests.test_manager import array, string, table

ONE, TWO = "000003E3000052D1", "000003E3000052D2"


def entry(uid, name, **values):
    """One game entry whose class properties are values, e.g. f14=b'...'."""
    return b"\x28\x14\x47\x00" + table(f20=string(b"[#%s]0\\1" % uid.encode()), f21=string(name),
                                       f1000=table(**values))


def rpk(*entries):
    records = table(**{f"f{i}": data for i, data in enumerate(entries)})
    body = table(f21=bytes(3) + records, f24=b"\0")
    return b"RPK\0" + bytes(172) + table(f13=bytes(7) + b"\x02\x32\x00\x33\x00" + body)


def acp(pack, **edits):
    items = [table(**(dict(f1=data) if data else {}), f2=b"\x40\0\0\0", f3=string(b"[#%s]0\\1" % uid.encode()))
             for uid, data in edits.items()]
    records = bytes(3) + table(**{f"f{i}": b"\x06\x12@\0" + bytes(13) + item for i, item in enumerate(items)})
    return b"CPR\0" + bytes(32) + table(f38=array(b"\x04\x12@\0", table(f1=string(pack), f2=records)))


def number(value):
    return struct.pack("<i", value)


class ContentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.doc, self.game, self.ws = base / "doc", base / "game", base / "workshop/content/1669000"
        self.doc.mkdir()
        self.pack = self.game / "Content/Packs/Units.rpk"
        self.pack.parent.mkdir(parents=True)
        self.archer = entry(ONE, b"Archer", f14=string(b"Bow"), f20=number(10))
        self.banner = entry(TWO, b"Bannerman", f14=string(b"Flag"))
        self.pack.write_bytes(rpk(self.archer, self.banner))
        self.better = entry(ONE, b"Archer", f14=string(b"Bow") + string(b"Armor"), f20=number(12), f83=b"\0")
        for key, edits in {"1": {ONE: self.better, TWO: None}, "2": {ONE: self.better},
                           "3": {ONE: self.archer}}.items():
            (self.ws / key).mkdir(parents=True)
            (self.ws / key / "mod.acp").write_bytes(acp(b"UNITS.RPK", **edits))

    def scan(self):
        return library.Library(self.doc, self.game, self.ws)

    def test_pack_entries_and_damaged_files(self):
        data = self.pack.read_bytes()
        self.assertEqual(library.pack_entries(data),
                         {ONE: ("Archer", self.archer), TWO: ("Bannerman", self.banner)})
        for damaged in (b"", b"RPK\0", data[:200], data[:-60], b"XXXX" + data[4:], bytes(4096)):
            with self.assertRaises(ValueError):
                library.pack_entries(damaged)

    def test_library_and_lazy_reads(self):
        lib = self.scan()
        self.assertEqual(lib.names, {"UNITS.RPK": {ONE: "Archer", TWO: "Bannerman"}})
        self.assertEqual(set(lib.base["UNITS.RPK"]), {ONE, TWO})
        self.assertEqual(set(lib.mods["1"]["prints"]), {("UNITS.RPK", ONE)})
        reader = content.Content(lib)
        self.assertEqual(reader.edits("1"), {("UNITS.RPK", ONE): self.better, ("UNITS.RPK", TWO): None})
        self.assertEqual(reader.game("UNITS.RPK", ONE), self.archer)
        self.assertIsNone(reader.game("MISSING.RPK", ONE))
        packs = self.ws / "1/Packs"
        packs.mkdir()
        (packs / "New Units.rpk").write_bytes(rpk(entry(ONE, b"Dragon")))
        (packs / "Broken.rpk").write_bytes(b"nope")
        self.assertEqual(reader.added("1"), ({"New Units": ["Dragon"]}, ["Broken.rpk"]))
        self.assertEqual(reader.added("gone"), ({}, []))

    def test_compare(self):
        self.assertEqual(content.compare(self.archer, self.better),
                         dict(added=["Armor"], removed=[], numbers=[(20, 10, 12)], other=1))
        self.assertEqual(content.compare(self.better, self.archer)["removed"], ["Armor"])
        moved = entry(ONE, b"Archer", f14=b"", f15=string(b"Bow"), f20=number(10))
        self.assertEqual(content.compare(self.archer, moved), dict(added=[], removed=[], numbers=[], other=0))
        self.assertIsNone(content.compare(self.archer, b"broken"))
        self.assertEqual(content._number(struct.pack("<f", 1.5)), 1.5)
        self.assertEqual(content.texts(bytes(12) + string(b"Bow") + bytes(9)), ["Bow"])

    def test_identical_edits_are_not_conflicts(self):
        mods = self.scan().mods
        self.assertEqual(manager.conflicts(mods, ["1", "2"]), [("UNITS.RPK", ["1", "2"], {})])
        groups = manager.conflicts(mods, ["1", "2", "3"])
        self.assertEqual(groups[0][2], {ONE: ["1", "2", "3"]})
        self.assertEqual(manager.overrides(groups, mods), ({"3": {"1": 1, "2": 1}}, {"1": {"3": 1}, "2": {"3": 1}}))
        self.assertEqual(manager.content_changes(mods, ["1", "2", "3"], "2")["UNITS.RPK"],
                         [(ONE, [], ["3"], ["1"])])

    def test_only_game_changes_to_edited_entries_count(self):
        records = {}
        def scan(now):
            lib = self.scan()
            for mod in lib.mods.values():
                mod["updated"] = self.updated
            dirty = manager.track(records, lib.mods, lib.base, now)
            return dirty, {key: mod["changed"] for key, mod in lib.mods.items()}
        self.updated = 5
        self.assertEqual(scan(100), (True, {"1": {}, "2": {}, "3": {}}))
        self.assertEqual(scan(101), (False, {"1": {}, "2": {}, "3": {}}))
        # The other entry changes: only mod 1 edits it.
        self.pack.write_bytes(rpk(self.archer, entry(TWO, b"Bannerman", f14=string(b"Horn"))))
        self.assertEqual(scan(102), (False, {"1": {"UNITS.RPK": [TWO]}, "2": {}, "3": {}}))
        # An unreadable game file proves nothing and keeps the records.
        good = self.pack.read_bytes()
        self.pack.write_bytes(b"damaged")
        self.assertEqual(scan(103), (False, {"1": {}, "2": {}, "3": {}}))
        # A removed entry is a change.
        self.pack.write_bytes(rpk(entry(TWO, b"Bannerman", f14=string(b"Flag"))))
        self.assertEqual(scan(104)[1]["2"], {"UNITS.RPK": [ONE]})
        # Updating the mods starts over from the current game.
        self.pack.write_bytes(good)
        self.updated = 6
        self.assertEqual(scan(105), (True, {"1": {}, "2": {}, "3": {}}))
        self.assertEqual(records["1"]["since"], 105)
        self.assertEqual(manager.validate_tracking(records), (records, False))
        self.assertEqual(manager.validate_tracking({"1": records["1"], "2": dict(updated=1)}),
                         ({"1": records["1"]}, True))
        self.assertIsNone(manager.validate_tracking([]))

    def test_tracking_survives_restarts(self):
        paths = (self.doc.parent / "data", self.doc, self.game, self.ws)
        self.assertFalse(manager.Manager(*paths).view()["mods"]["2"]["stale"])
        self.pack.write_bytes(rpk(self.banner, entry(ONE, b"Archer", f14=string(b"Crossbow"))))
        m = manager.Manager(*paths)
        self.assertEqual({key: mod["stale"] for key, mod in m.view()["mods"].items()},
                         {"1": True, "2": True, "3": True})
        with patch.object(manager, "save") as save:
            m.view()
        save.assert_not_called()

    def test_updates_steam_has_not_installed(self):
        acf = self.ws.parent.parent / "appworkshop_1669000.acf"
        def write(installed, latest):
            item = '"1" { "timeupdated" "%d" "manifest" "%d" '
            acf.write_text('"WorkshopItemsInstalled" { ' + item % (installed, installed) + '} }\n'
                           '"WorkshopItemDetails" { ' + item % (latest, installed) +
                           '"subscribedby" "7" "latest_manifest" "%d" } }' % latest)
        write(50, 60)
        self.assertEqual(library.manifest(acf), ({"1": 50}, {"1"}, {"1"}))
        self.assertEqual(library.manifest(acf.with_name("none.acf")), ({}, None, set()))
        m = manager.Manager(self.doc.parent / "data", self.doc, self.game, self.ws)
        m.act(dict(op="order", rev=m.rev, ids=["1", "2"]))
        self.assertEqual([key for key, mod in m.view()["mods"].items() if mod["pending"]], ["1"])
        self.assertEqual(m.waiting_updates(), ["1"])
        # Steam finished: no warning, even before a rescan.
        write(60, 60)
        self.assertEqual(m.waiting_updates(), [])
        # Steam has not noticed yet, but the last sync did.
        m.cache = dict(items={"1": dict(updated=70), "2": dict(updated=70)})
        self.assertEqual(m.waiting_updates(), ["1"])
        m.act(dict(op="toggle", rev=m.rev, key="1"))
        self.assertEqual(m.waiting_updates(), [])

    def test_older_than_the_latest_major_update(self):
        cache = dict(patches=[dict(title="Manta 1.1 Update", date=30),
                              dict(title="The Silver Seas and Manta Update Out Now!", date=20)])
        mods = {key: dict(name=key, updated=when, hooks=hooks) for key, when, hooks in (
            ("old", 19, {"A.RPK": [ONE]}), ("current", 21, {"A.RPK": [ONE]}), ("standalone", 5, {}))}
        view = steam.enrich(mods, cache)
        self.assertEqual({key: mod["before_major"] for key, mod in view.items()},
                         {"old": "Manta", "current": None, "standalone": None})
        self.assertEqual({key: mod["stale"] for key, mod in view.items()},
                         {"old": True, "current": False, "standalone": False})
        self.assertIsNone(steam.latest_major([]))


if __name__ == "__main__":
    unittest.main()
