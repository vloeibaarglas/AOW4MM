"""Offline checks. Every launch uses a mock process and a temporary Documents directory."""
from pathlib import Path
from datetime import datetime
import json
import struct
import tempfile
import time
import unittest
from unittest.mock import patch

from aow4mm import library
from aow4mm import manager
from aow4mm import steam


def string(value):
    return struct.pack("<I", len(value)) + value


def table(**items):
    directory = b""
    payload = b""
    for key, value in items.items():
        directory += struct.pack("<II", int(key[1:]), len(payload))
        payload += value
    return b"\x80" + struct.pack("<I", len(items)) + directory + payload


def array(code, item):
    return bytes(3) + table(f0=code + bytes(13) + item)


def directory(entries, payload):
    """Object directory with explicit (key, delta) entries over a payload."""
    return (b"\x80" + struct.pack("<I", len(entries)) +
            b"".join(struct.pack("<II", key, delta) for key, delta in entries) + payload)


class Formats(unittest.TestCase):
    def test_package_names_and_requirements(self):
        names = [b"ANIMAL CULTS - SOCIETY TRAITS", b"EXPANDED WILDLIFE PACK"]
        raw = struct.pack("<I",2) + b"".join(string(name) for name in names)
        acp = b"CPR\0" + bytes(32) + table(f20=string(b"COMPAT"), f21=string(b"Animal Cults Patch"),
                                         f33=raw, f39=struct.pack("<I",2))
        info, _ = library.package(acp)
        self.assertEqual(info["package"], "COMPAT")
        self.assertEqual(info["requires"],[n.decode() for n in names])
        mods = {"patch":info, "a":dict(packages=[names[0].decode().lower()]),
                "b":dict(packages=[names[1].decode()])}
        library.resolve_packages(mods)
        self.assertEqual(mods["patch"]["deps"],["a","b"])
        mods["duplicate"] = dict(packages=mods["a"]["packages"])
        del mods["b"]
        library.resolve_packages(mods)
        self.assertEqual(len(mods["patch"]["issues"]),2)
        self.assertFalse(mods["patch"]["deps"])
        invalid, _ = library.package(b"CPR\0"+bytes(32)+table(f33=raw[:-1],f39=string(b"wrong")))
        self.assertTrue(invalid["partial"])
        self.assertNotIn("requires",invalid)

    def test_max_updates_behind(self):
        prefs = dict(threshold=4, cutoff=None)
        for behind in (0, 3, 4):
            self.assertTrue(manager.matches_update_filter(dict(behind=behind), prefs))
        self.assertFalse(manager.matches_update_filter(dict(behind=5), prefs))
        self.assertIsNone(manager.matches_update_filter(dict(behind=None), prefs))
        prefs["threshold"] = 0
        self.assertTrue(manager.matches_update_filter(dict(behind=0), prefs))
        self.assertFalse(manager.matches_update_filter(dict(behind=1), prefs))
        self.assertIsNone(manager.matches_update_filter({}, prefs))

    def test_after_calendar_date(self):
        prefs = dict(cutoff="2026-05-01")
        midnight = datetime(2026, 5, 2).timestamp()
        self.assertFalse(manager.matches_update_filter(dict(updated=midnight-1), prefs))
        self.assertTrue(manager.matches_update_filter(dict(updated=midnight), prefs))
        self.assertIsNone(manager.matches_update_filter({}, prefs))

    def test_real_target_not_cross_reference(self):
        key = "000003E8000000A8"
        marker = string(b"[#" + key.encode() + b"]2\\13")
        target = table(f1=string(b"[#1111111100000000]0\\1"), f3=marker)
        pack = table(f1=string(b"Test.Rpk"), f2=array(b"\x06\x12@\0", target))
        acp = b"CPR\0" + bytes(32) + table(f23=string(b"Author"), f26=string(b"OTHER.RPK"),
                                          f38=array(b"\x04\x12@\0", pack))
        info, refs = library.package(acp)
        self.assertEqual(info["author"], "Author")
        self.assertEqual(refs, {"TEST.RPK": {key}})
        raw = int(key, 16).to_bytes(8, "little")
        for record in [raw + string(b"Interior"), string(b"Interior") + raw]:
            self.assertEqual(library.base_entries(marker+record, {key}), {key:"Interior"})
        self.assertFalse(library.base_entries(marker + string(b"False") + bytes(8), {key}))

    def test_fallback(self):
        info, refs = library.package(b"broken\0hero_events.rpk\0")
        self.assertTrue(info["partial"])
        self.assertEqual(refs, {"HERO_EVENTS.RPK": set()})

    def aliased_acp(self, outer_count, inner_count, packs=1):
        """ACP whose directories alias one pack/item record many times.

        Without offset deduplication the nested aliasing multiplies parse
        work: 2000x2000 in a 32 KB file took ~15 s.
        """
        key = b"000003E8000000A8"
        item = table(f3=string(b"[#" + key + b"]2\\13"))
        inner = b"\x06\x12@\0" + bytes(13) + item
        pack_records = []
        for _ in range(packs):
            inner_array = bytes(3) + directory([(i, 0) for i in range(inner_count)], inner)
            pack = table(f1=string(b"Test.Rpk"), f2=inner_array)
            pack_records.append(b"\x04\x12@\0" + bytes(13) + pack)
        entries = [(0, 0)]
        if packs > 1:
            entries.append((1, len(pack_records[0])))
        entries += [(i, 0) for i in range(len(entries), outer_count)]
        outer_array = bytes(3) + directory(entries, b"".join(pack_records))
        return b"CPR\0" + bytes(32) + table(f38=outer_array), key.decode()

    def test_aliased_acp_records_parsed_once(self):
        acp, key = self.aliased_acp(2000, 2000)
        self.assertLess(len(acp), 64_000)
        start = time.perf_counter()
        info, refs = library.package(acp)
        self.assertLess(time.perf_counter() - start, 2)
        self.assertNotIn("partial", info)
        self.assertEqual(refs, {"TEST.RPK": {key}})

    def test_acp_work_budget_degrades_to_partial(self):
        # Two distinct 100k-entry inner directories plus 100k outer aliases
        # exceed the total-work budget even with deduplication.
        acp, key = self.aliased_acp(100_000, 100_000, packs=2)
        start = time.perf_counter()
        info, refs = library.package(acp)
        self.assertLess(time.perf_counter() - start, 5)
        self.assertTrue(info["partial"])
        self.assertEqual(refs, {"TEST.RPK": {key}})

    def test_numbered_releases(self):
        titles = ["Ogre Update 1.2", "Age of Wonders 4 - Mystic Update 1.1 Hotfix #2",
                  "Age of Wonders 4: Manta 1.2.1 Update - 10/12/2026",
                  "Manta 1.2.1 Hotfix", "Manta 1.3 Update Open Beta",
                  "PC Hotfix [26.05.23]", "The Watcher Update is Here!", "Minor Patch - 26/5/2023"]
        updates = steam.versioned_updates([dict(title=t, date=i+1) for i,t in enumerate(titles)])
        self.assertEqual([u["label"] for u in updates], ["Manta 1.2.1 Hotfix", "Manta 1.2.1",
                                                        "Mystic 1.1 Hotfix #2", "Ogre 1.2"])
        self.assertEqual(updates[0]["date"], 4)
        for prefs in (manager.DEFAULTS, dict(version=updates[0])):
            self.assertFalse(manager.matches_update_filter(dict(updated=3), prefs, updates[0]))
            self.assertFalse(manager.matches_update_filter(dict(updated=4), prefs, updates[0]))
            self.assertTrue(manager.matches_update_filter(dict(updated=5), prefs, updates[0]))
            self.assertIsNone(manager.matches_update_filter(dict(updated=0), prefs, updates[0]))
        self.assertIsNone(manager.matches_update_filter(dict(updated=1,behind=2), manager.DEFAULTS, None))

    def test_legacy_threshold_migration(self):
        self.assertEqual(manager.preferences(dict(threshold=1, cutoff=None, dark=True))["version"], "latest")
        self.assertIsNone(manager.preferences(dict(threshold=3, cutoff=None))["version"])
        self.assertIsNone(manager.preferences(dict(threshold=1, cutoff="2026-03-03"))["version"])
        self.assertIsNone(manager.preferences(dict(threshold=1, cutoff=None, version=None))["version"])

    def test_announcements(self):
        for title in ["Manta 1.1 Hotfix", "The Watcher Update is Here!", "Wolf Update 1.2",
                      "Giant Kings and Ogre Update Out Now!", "Minor Patch - 26/5/2023"]:
            self.assertTrue(steam.released(title))
        for title in ["Manta Update Patch Notes - Coming Tomorrow", "Tiger 1.3 Update Open Beta",
                      "Dev Diary #64 - Empire Tree Update"]:
            self.assertFalse(steam.released(title))

    def test_offline(self):
        cache = {"patches":[{"date":51}, {"date":50}], "items":{}}
        with patch("aow4mm.steam.get", side_effect=OSError):
            new = steam.refresh(["1"], cache)
        self.assertTrue(new["warnings"])
        mod = steam.enrich({"1":{"name":"Test","updated":50}}, new)["1"]
        self.assertEqual(mod["behind"], 1)


class Sandbox(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.paths = (root/"data", root, root/"game", root/"workshop/content/1669000")
        (root/"game").mkdir()
        (root/"game/AOW4.exe").touch()
        (root/"mods").mkdir()
        for sid in "12345":
            folder = self.paths[-1]/sid
            folder.mkdir(parents=True)
            (folder/"Mod.acp").write_bytes(b"TEST.RPK\0")
        self.config = root / "content_load.json"
        self.original = b'{"enabledMods":[],"disabledDLC":["keep"],"extra":true}\n'
        self.config.write_bytes(self.original)
        self.m = manager.Manager(*self.paths)
        for name, value in [("aow4mm.manager.game_running", False), ("aow4mm.manager.subprocess.Popen", None)]:
            mock = patch(name)
            obj = mock.start()
            self.addCleanup(mock.stop)
            if value is False:
                obj.return_value = False
            else:
                self.proc = obj
                self.exit()
        self.act("order", ids=list("12345"))

    def exit(self):
        self.proc.return_value.poll.return_value = 0
        self.assertFalse(self.m.session.busy())

    def act(self, op, **kw):
        self.m.act(dict(op=op, rev=self.m.rev, **kw))

    def test_refresh_gate_blocks_edits_launch_and_folders(self):
        self.assertFalse(self.m.refresh_active())
        self.assertTrue(self.m.begin_refresh())
        self.assertFalse(self.m.begin_refresh())
        self.assertTrue(self.m.refresh_active())
        before = list(self.m.state["lists"][self.m.state["current"]])
        with self.assertRaises(ValueError):
            self.act("order", ids=["1"])
        with self.assertRaises(ValueError):
            self.act("launch")
        with self.assertRaises(ValueError):
            self.act("toggle", key="1")
        with self.assertRaises(ValueError):
            self.m.change_folders({})
        with self.assertRaises(ValueError):
            self.m.settings(dark=True)
        self.assertEqual(self.m.state["lists"][self.m.state["current"]], before)
        self.proc.assert_not_called()
        # Completion reopens the gate.
        self.m.end_refresh()
        self.assertFalse(self.m.refresh_active())
        self.act("order", ids=["1", "2"])
        self.assertEqual(self.m.enabled(), ["1", "2"])

    def test_refresh_cancel_flag_and_loops(self):
        self.assertFalse(self.m.request_refresh_cancel())
        self.assertTrue(self.m.begin_refresh())
        self.assertTrue(self.m.request_refresh_cancel())
        self.assertTrue(self.m.refresh_cancelled())
        with self.assertRaises(manager.RefreshCancelled):
            self.m.check_refresh_cancel()
        with self.assertRaises(manager.RefreshCancelled):
            library.Library(*self.paths[1:], cancel=self.m.check_refresh_cancel)
        with patch("aow4mm.steam.get") as get:
            with self.assertRaises(manager.RefreshCancelled):
                steam.refresh(["1"], {}, cancel=self.m.check_refresh_cancel)
            get.assert_not_called()
        self.m.end_refresh()
        self.assertFalse(self.m.refresh_cancelled())

    def test_steam_refresh_cancel_between_batches(self):
        calls = []
        def cancel():
            calls.append(1)
            if len(calls) > 2:  # start + first batch pass, second batch stops
                raise manager.RefreshCancelled
        news = {"appnews": {"newsitems": [
            {"gid": "1", "title": "Wolf Update 1.2", "date": 50}]}}
        batch = {"response": {"publishedfiledetails": []}}
        with patch("aow4mm.steam.get", side_effect=[news, batch, batch]) as get:
            with self.assertRaises(manager.RefreshCancelled):
                steam.refresh([str(i) for i in range(60)], {}, cancel=cancel)
        self.assertEqual(get.call_count, 2)  # news + one batch only

    def test_clone_cancel_before_publish(self):
        source = self.paths[-1] / "1"
        def cancel():
            raise manager.RefreshCancelled
        with self.assertRaises(manager.RefreshCancelled):
            library.clone_local(source, self.paths[1] / "mods", cancel=cancel)
        self.assertFalse((self.paths[1] / "mods" / "Mod").exists())

    def test_playlists(self):
        self.act("copy", name="another")
        self.act("order", ids=["2","1"])
        self.act("rename", name="renamed")
        saved = manager.Manager(*self.paths).state
        self.assertEqual(saved["lists"]["renamed"], ["2","1"])
        self.assertEqual(saved["lists"]["My playlist"], list("12345"))
        self.act("delete")
        self.assertEqual(self.m.state["current"], "My playlist")
        self.assertEqual(self.config.read_bytes(), self.original)

    def test_disabled_state(self):
        self.act("toggle",key="2")
        self.act("copy",name="second")
        self.act("toggle",key="3")
        self.act("rename",name="third")
        self.act("order",ids=list("53421"))
        self.m = manager.Manager(*self.paths)
        self.assertEqual(self.m.enabled(),list("541"))
        self.act("order",ids=list("5341"))
        self.act("order",ids=list("53412"))
        self.assertEqual(self.m.enabled(),list("5412"))
        self.act("delete")
        self.assertEqual(self.m.enabled(),list("1345"))
        self.assertNotIn("third",self.m.state["disabled"])

    def test_prompt_and_cascade(self):
        self.act("order",ids=["1","2"])
        self.act("toggle",key="2")
        mods = self.m.lib.mods
        mods["5"]["deps"] = ["3","4"]
        mods["4"]["deps"] = ["2"]
        before = self.m.file.read_bytes()
        with self.assertRaises(manager.EnableRequired) as prompted:
            self.act("order",ids=["1","2","5"])
        self.assertEqual(set(prompted.exception.keys),{"2","3","4"})
        self.assertEqual(self.m.file.read_bytes(),before)
        self.assertEqual(self.m.enabled(),["1"])
        self.act("order",ids=["1","2","5"],approved=prompted.exception.keys)
        enabled = self.m.enabled()
        self.assertEqual(set(enabled),set("12345"))
        self.assertEqual(enabled[-1],"5")
        self.act("toggle",key="2")
        self.assertEqual(self.m.enabled(),["1","3"])
        with self.assertRaises(manager.EnableRequired) as prompted:
            self.act("toggle",key="5")
        self.act("toggle",key="5",approved=prompted.exception.keys)
        self.assertEqual(self.m.enabled(),enabled)
        self.act("order",ids=[k for k in enabled if k!="3"])
        self.assertNotIn("5",self.m.enabled())
        self.assertIn("5",self.m.state["lists"]["My playlist"])

    def test_temporary_binary_dependencies(self):
        self.act("toggle",key="5")
        self.m.lib.mods["1"]["deps"] = ["4"]
        self.m.lib.mods["4"]["deps"] = ["5"]
        for op,expected in [("start","1245"),("fail","145"),("pass","2")]:
            self.act(op)
            config = json.loads(self.config.read_bytes())
            self.assertEqual([Path(x["path"]).name for x in config["enabledMods"]],list(expected))
            self.assertEqual(self.m.enabled(),list("1234"))
            self.exit()
        t = self.m.state["test"]
        self.assertEqual(t["pool"],["1","2"])
        self.assertEqual(t["history"][0]["ids"],list("1245"))
        self.assertEqual(t["history"][0]["candidates"],list("12"))
        self.act("stop")
        self.assertEqual(self.m.enabled(),list("1234"))

    def test_complement_and_cycle(self):
        self.m.lib.mods["4"]["deps"] = ["1"]
        self.m.lib.mods["1"]["deps"] = ["4"]
        self.act("start")
        self.assertEqual(self.m.state["test"]["actual"], list("1234"))
        self.exit()
        self.act("pass")
        self.assertEqual(self.m.state["test"]["actual"], list("145"))
        self.exit()
        self.act("stop")
        self.act("toggle",key="1")
        self.assertEqual(self.m.enabled(),list("235"))

    def test_preexisting_missing_requirements(self):
        self.act("order",ids=["1"])
        self.m.lib.mods["1"]["deps"] = ["3"]
        with self.assertRaises(manager.EnableRequired):
            self.act("launch")
        self.proc.assert_not_called()
        self.act("start")
        self.assertEqual(self.m.state["test"]["actual"],["3","1"])
        self.exit()
        self.act("stop")
        self.assertEqual(self.m.enabled(),["1"])
        self.m.lib.mods["3"]["issues"] = ["BASE (missing)"]
        with self.assertRaisesRegex(ValueError,"BASE"):
            self.act("start")
        self.assertIsNone(self.m.state["test"])
        self.assertEqual(self.config.read_bytes(),self.original)

    def test_disabled_not_in_game_or_trial(self):
        self.act("toggle",key="2")
        self.m.lib.mods["2"]["missing"] = True
        for op,expected in [("launch","1345"),("start","13"),("pass","45")]:
            self.act(op)
            paths = json.loads(self.config.read_bytes())["enabledMods"]
            self.assertEqual([Path(d["path"]).name for d in paths],list(expected))
            self.exit()
        self.act("stop")
        self.assertEqual(self.m.enabled(),list("1345"))

    def test_disabled_all(self):
        for key in "12345":
            self.act("toggle",key=key)
        with self.assertRaises(ValueError):
            self.act("start")
        self.act("launch")
        self.assertEqual(json.loads(self.config.read_bytes())["enabledMods"],[])
        self.exit()

    def test_last_loaded_mod_wins(self):
        mods = {key: dict(hooks={"a.rpk": ids}) for key, ids in
                (("1", ["x", "y"]), ("2", ["x"]), ("3", ["x", "y"]), ("4", ["z"]))}
        beats, loses_to = manager.overrides(manager.conflicts(mods, ["3", "2", "1", "4"]))
        self.assertEqual(beats, {"1": {"3": 2, "2": 1}, "2": {"3": 1}})
        self.assertEqual(loses_to, {"3": {"1": 2, "2": 1}, "2": {"1": 1}})

    def test_content_changes_by_position(self):
        mods = {key: dict(hooks={"a.rpk": ids}) for key, ids in
                (("1", ["x"]), ("2", ["x", "y"]), ("3", ["x"]), ("4", ["x"]))}
        self.assertEqual(manager.content_changes(mods, ["1", "2", "3"], "2"),
                         {"a.rpk": [("x", ["1"], ["3"], []), ("y", [], [], [])]})
        self.assertEqual(manager.content_changes(mods, ["1", "2"], "4"), {"a.rpk": [("x", ["1", "2"], [], [])]})
        self.assertEqual(manager.content_changes(mods, ["1"], "gone"), {})

    def test_disabled_conflicts(self):
        mods = {k:{"hooks":{"ONE.RPK":["abc"]}} for k in "12"}
        self.assertEqual(manager.conflicts(mods,self.m.enabled())[0][2],{"abc":["1","2"]})
        self.act("toggle",key="2")
        self.assertFalse(manager.conflicts(mods,self.m.enabled()))

    def test_old_state_and_preferences(self):
        state = self.m.state.copy()
        state.pop("disabled")
        manager.save(self.m.file,state)
        self.m = manager.Manager(*self.paths)
        self.assertEqual(self.m.enabled(),list("12345"))
        self.m.settings(dark=True,hide=True,threshold=3,cutoff="2026-04-04")
        self.assertEqual(manager.Manager(*self.paths).prefs,self.m.prefs)
        self.m.settings(threshold=0, cutoff=None)
        self.assertEqual(manager.Manager(*self.paths).prefs["threshold"], 0)
        with self.assertRaises(ValueError):
            self.m.settings(threshold=-1)
        self.act("toggle",key="4")
        self.assertEqual(manager.Manager(*self.paths).enabled(),list("1235"))

    def test_open_folder(self):
        if manager.os.name == "nt":
            with patch("aow4mm.manager.os.startfile",create=True) as start:
                self.m.open_folder("3")
                start.assert_called_once_with(str((self.paths[-1]/"3").resolve()),"open")
        else:
            opener = "open" if manager.sys.platform == "darwin" else "xdg-open"
            with patch("aow4mm.manager.subprocess.Popen") as popen:
                self.m.open_folder("3")
                popen.assert_called_once_with([opener, str((self.paths[-1]/"3").resolve())])
        with self.assertRaises(ValueError):
            self.m.open_folder("invalid")

    def test_launch_restore(self):
        self.proc.return_value.poll.return_value = None
        self.act("launch")
        config = json.loads(self.config.read_bytes())
        self.assertEqual(config["disabledDLC"], ["keep"])
        self.assertTrue(config["extra"])
        self.assertEqual([Path(d["path"]).name for d in config["enabledMods"]], list("12345"))
        with self.assertRaises(ValueError):
            self.act("launch")
        self.exit()
        self.assertEqual(self.config.read_bytes(), self.original)

    def test_external_change(self):
        self.act("launch")
        self.config.write_bytes(b"{}")
        self.exit()
        self.assertEqual(self.config.read_bytes(), b"{}")
        backup = next((self.paths[0]/"backups").glob("content_load-*.json"))
        self.assertEqual(backup.read_bytes(), self.original)

    def test_crash_recovery(self):
        self.act("launch")
        self.m = manager.Manager(*self.paths)
        self.exit()
        self.assertEqual(self.config.read_bytes(), self.original)

    def test_failed_start(self):
        self.proc.side_effect = OSError("test")
        with self.assertRaises(OSError):
            self.act("start")
        self.assertEqual(self.config.read_bytes(), self.original)
        self.assertFalse(self.m.state["test"]["launched"])
        self.proc.side_effect = None
        self.act("trial")
        self.assertTrue(self.m.state["test"]["launched"])

    def test_pause_launch_continue_and_resume(self):
        self.act("toggle", key="5")
        self.act("start", cumulative=True)
        self.assertEqual(self.proc.call_args.args[0], [str(self.paths[2]/"AOW4.exe")])
        self.exit()
        self.act("pass")
        self.exit()
        pending = json.loads(self.m.file.read_bytes())["test"]
        with self.assertRaises(ValueError):
            self.act("launch")
        self.act("pause")
        self.m = manager.Manager(*self.paths)
        for operation in ("pass", "fail", "trial", "manual", "toggle", "start"):
            with self.assertRaises(ValueError):
                self.act(operation)
        self.proc.return_value.poll.return_value = None
        self.act("launch", continue_game=True)
        self.assertEqual(self.proc.call_args.args[0], [str(self.paths[2]/"AOW4.exe"), "--continuelastsave"])
        loaded = json.loads(self.config.read_bytes())["enabledMods"]
        self.assertEqual([Path(item["path"]).name for item in loaded], list("1234"))
        with self.assertRaises(ValueError):
            self.act("resume")
        self.exit()
        self.assertEqual(self.config.read_bytes(), self.original)
        self.act("resume")
        self.assertEqual(self.m.state["test"], dict(pending, paused=False))
        self.act("pass", continue_game=True)
        self.assertEqual(self.proc.call_args.args[0][-1], "--continuelastsave")
        self.assertEqual(self.m.state["test"]["actual"], list("1234"))

    def test_manual_grid_and_temporary_requirements(self):
        self.act("toggle", key="4")
        self.m.lib.mods["4"]["deps"] = ["1"]
        for invalid in ([], ["6"]):
            with self.assertRaises(ValueError):
                self.act("manual", ids=invalid)
        self.act("manual", ids=["4","2","2"])
        self.assertEqual(self.m.state["test"]["actual"], list("124"))
        self.exit()
        with self.assertRaises(ValueError):
            self.act("manual", ids=["3"])
        self.act("fail")
        self.assertEqual(manager.test_statuses(self.m.state["test"]), {"1":"Failed","2":"Failed","4":"Failed"})
        self.act("manual", ids=["4"])
        self.exit()
        self.act("pass")
        self.assertEqual(manager.test_statuses(self.m.state["test"]), {"1":"Worked","2":"Failed","4":"Worked"})
        self.assertEqual(self.proc.call_count, 2)
        self.act("stop")
        self.assertEqual(self.m.enabled(), list("1235"))
        self.assertEqual(self.config.read_bytes(), self.original)

    def test_manual_trial_preserves_binary_progress(self):
        self.act("start", cumulative=True)
        self.exit()
        self.act("pass", review=True)
        self.assertEqual(self.proc.call_count, 1)
        self.assertEqual(manager.trial_parts(self.m.state["test"]), (list("123"), ["4"]))
        self.act("manual", ids=["5"])
        self.exit()
        self.m = manager.Manager(*self.paths)
        self.act("fail")
        self.assertEqual(self.proc.call_count, 2)
        self.assertEqual(manager.trial_parts(self.m.state["test"]), (list("123"), ["4"]))
        self.act("trial")
        self.assertEqual(self.m.state["test"]["actual"], list("1234"))
        self.exit()
        self.act("pass")
        self.exit()
        self.act("pass")
        self.assertEqual(self.m.state["test"]["result"], "passed")
        self.assertEqual(self.proc.call_count, 4)

    def test_binary_search(self):
        for op, expected in [("start","123"),("pass","45"),("fail","4"),("pass","5")]:
            self.act(op)
            config = json.loads(self.config.read_bytes())
            self.assertEqual([Path(d["path"]).name for d in config["enabledMods"]],list(expected))
            self.exit()
            self.m = manager.Manager(*self.paths)
        self.act("fail")
        self.assertEqual(self.m.state["test"]["result"], "suspect")
        self.assertEqual(self.m.state["test"]["pool"], ["5"])
        self.act("stop")
        self.assertEqual(self.m.state["lists"]["My playlist"],list("12345"))
        self.assertEqual(self.config.read_bytes(), self.original)

    def test_both_halves_pass(self):
        for op in ["start","pass","pass"]:
            self.act(op)
            self.exit()
        self.assertEqual(self.m.state["test"]["result"], "inconclusive")
        self.assertEqual(self.proc.call_count, 2)

    def test_cumulative_cross_half_interaction(self):
        for sid in "678":
            folder = self.paths[-1]/sid
            folder.mkdir()
            (folder/"Mod.acp").write_bytes(b"TEST.RPK\0")
        self.act("scan")
        self.act("order", ids=list("12345678"))
        self.act("start", cumulative=True)
        for expected in ("1234", "123456", "12345", "123456"):
            paths = json.loads(self.config.read_bytes())["enabledMods"]
            loaded = [Path(d["path"]).name for d in paths]
            self.assertEqual(loaded, list(expected))
            self.exit()
            self.m = manager.Manager(*self.paths)
            self.act("fail" if {"2", "6"}.issubset(loaded) else "pass")
        t = self.m.state["test"]
        self.assertEqual(t["result"], "suspect")
        self.assertEqual(t["pool"], ["6"])
        self.assertEqual(t["kept"], list("12345"))
        self.assertEqual(t["history"][1]["kept"], list("1234"))
        self.assertEqual(t["history"][1]["candidates"], list("56"))
        self.assertEqual(self.proc.call_count, 4)
        self.act("stop")
        self.assertEqual(self.m.enabled(), list("12345678"))
        self.assertEqual(self.config.read_bytes(), self.original)

    def test_cumulative_all_pass_and_retry(self):
        self.act("start", cumulative=True)
        for op, expected in [("pass","123"), ("trial","1234"), ("pass","1234"), ("pass","12345")]:
            self.assertEqual(self.m.state["test"]["actual"], list(expected))
            self.exit()
            self.act(op)
        self.assertEqual(self.m.state["test"]["result"], "passed")
        self.assertEqual(len(self.m.state["test"]["history"]), 3)
        self.assertEqual(self.proc.call_count, 4)

    def test_cumulative_requirements(self):
        self.act("toggle", key="5")
        self.m.lib.mods["1"]["deps"] = ["4","5"]
        self.act("start", cumulative=True)
        self.assertEqual(self.m.state["test"]["actual"], list("1245"))
        self.exit()
        self.act("pass")
        self.assertEqual(self.m.state["test"]["actual"], list("12345"))
        self.exit()
        self.act("pass")
        t = self.m.state["test"]
        self.assertEqual(t["result"], "passed")
        self.assertEqual(t["history"][1]["candidates"], ["3"])
        self.assertEqual(self.m.enabled(), list("1234"))
        self.assertEqual(self.proc.call_count, 2)

    def test_cumulative_failure_does_not_repeat(self):
        self.act("start", cumulative=True)
        for op, expected in [("fail","123"), ("pass","12"), ("pass","123")]:
            self.assertEqual(self.m.state["test"]["actual"], list(expected))
            self.exit()
            self.act(op)
        self.assertEqual(self.m.state["test"]["result"], "inconclusive")


class StateRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.data = root / "data"
        self.data.mkdir()
        (root / "game").mkdir()
        (root / "game/AOW4.exe").touch()
        (root / "mods").mkdir()
        workshop = root / "workshop/content/1669000"
        workshop.mkdir(parents=True)
        self.paths = (self.data, root, root / "game", workshop)

    def write(self, name, content, backup=False):
        folder = self.data / "backups" if backup else self.data
        folder.mkdir(exist_ok=True)
        path = folder / name
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return path

    def preserved(self, stem):
        return list(self.data.glob(stem + ".corrupt-*.json"))

    def test_corrupt_each_file_defaults_and_preserves(self):
        for name in ("playlists.json", "settings.json", "steam.json", "clones.json"):
            self.write(name, "{not json")
        m = manager.Manager(*self.paths)
        self.assertEqual(m.state["lists"], {m.state["current"]: []})
        self.assertEqual(m.prefs, manager.DEFAULTS)
        self.assertEqual(m.cache, {})
        self.assertEqual(m.view()["warnings"][:4], m.load_warnings)
        self.assertEqual(len(m.load_warnings), 4)
        for stem in ("playlists", "settings", "steam", "clones"):
            kept = self.preserved(stem)
            self.assertEqual(len(kept), 1, stem)
            self.assertEqual(kept[0].read_text(), "{not json")
        # Recovered files are valid, so a second startup is warning-free.
        self.assertEqual(manager.Manager(*self.paths).load_warnings, [])

    def test_valid_backup_recovery(self):
        state = dict(lists={"Kept": ["1"]}, current="Kept", test=None, disabled={})
        self.write("playlists.json", state, backup=True)
        self.write("settings.json", dict(dark=True, threshold=5), backup=True)
        self.write("playlists.json", "garbage")
        self.write("settings.json", "[1, 2]")
        m = manager.Manager(*self.paths)
        self.assertEqual(m.state, state)
        self.assertTrue(m.prefs["dark"])
        self.assertEqual(m.prefs["threshold"], 5)
        self.assertTrue(all("restored from its backup" in w for w in m.load_warnings))
        self.assertEqual(len(self.preserved("playlists")), 1)
        self.assertEqual(len(self.preserved("settings")), 1)

    def test_invalid_backup_falls_back_to_defaults(self):
        self.write("steam.json", "garbage", backup=True)
        self.write("steam.json", "also garbage")
        m = manager.Manager(*self.paths)
        self.assertEqual(m.cache, {})
        self.assertTrue(any("reset to defaults" in w for w in m.load_warnings))

    def test_wrong_types_repaired_per_file(self):
        self.write("settings.json", dict(dark="yes", threshold=5000, cutoff="not-a-date",
                                         version=7, language=3, hide=True, future="kept"))
        self.write("steam.json", dict(items={"1": dict(title="T", creator="9", updated=3),
                                              "2": "bad", "3": dict(updated="soon")},
                                      profiles={"9": "Ann", "8": 4}, patches="bad",
                                      warnings=["old", ["steam.partial", {"count": 1, "total": 2}], 5],
                                      checked="never", count=2))
        self.write("clones.json", {"local:a": dict(source="1", path="/x", modified=1, updated=2),
                                   "local:b": dict(source="2")})
        m = manager.Manager(*self.paths)
        self.assertFalse(m.prefs["dark"])
        self.assertTrue(m.prefs["hide"])
        self.assertEqual(m.prefs["threshold"], manager.DEFAULTS["threshold"])
        self.assertEqual(m.prefs["future"], "kept")
        self.assertEqual(list(m.cache["items"]), ["1"])
        self.assertEqual(m.cache["profiles"], {"9": "Ann"})
        self.assertEqual(m.cache["patches"], [])
        self.assertEqual(m.cache["warnings"], ["old", ["steam.partial", {"count": 1, "total": 2}]])
        self.assertNotIn("checked", m.cache)
        self.assertEqual(m.cache["count"], 2)
        m.view()  # clones.json loads lazily on first view
        records = manager.load_state(m.clone_file, {}, manager.validate_clones, [])
        self.assertEqual(list(records), ["local:a"])
        self.assertEqual(len(m.load_warnings), 3)

    def test_missing_and_unknown_current_repaired(self):
        for current in (None, "ghost", 7):
            state = dict(lists={"Main": ["1"], "Other": []}, test=None, disabled={})
            if current is not None:
                state["current"] = current
            self.write("playlists.json", state)
            m = manager.Manager(*self.paths)
            self.assertEqual(m.state["current"], "Main")
            self.assertEqual(m.state["lists"]["Main"], ["1"])
            self.assertEqual(len(m.load_warnings), 1)
            for kept in self.preserved("playlists"):
                kept.unlink()

    def test_unusable_lists_and_bad_test(self):
        self.write("playlists.json", dict(lists={"Main": "1"}, current="Main"))
        m = manager.Manager(*self.paths)
        self.assertEqual(m.state["lists"], {m.state["current"]: []})
        self.write("playlists.json", dict(lists={"Main": ["1"]}, current="Main",
                                          disabled={"Main": "bad", "Other": ["2"]},
                                          test=dict(pool="bad")))
        m = manager.Manager(*self.paths)
        self.assertEqual(m.state["lists"], {"Main": ["1"]})
        self.assertEqual(m.state["disabled"], {"Other": ["2"]})
        self.assertIsNone(m.state["test"])

    def test_malformed_steam_warnings_dropped_not_crashing_view(self):
        # Audit repros: unknown key and missing format arg crashed view().
        self.write("steam.json", dict(warnings=[
            ["ok", {"x": 1}],
            ["steam.partial", {}],
            ["steam.partial", {"count": "1", "total": 2}],
            ["steam.partial", {"count": 3, "total": 2}],
            ["steam.news_error", {"error": 7}],
            ["steam.news_error", {}],
            ["steam.profile_error", {"extra": float("nan")}],
            [["steam.partial"], {}],
            [123, {}],
            ["steam.partial", []],
            "legacy",
            ["steam.partial", {"count": 1, "total": 2}],
        ]))
        m = manager.Manager(*self.paths)
        self.assertEqual(m.cache["warnings"], [
            ["steam.profile_error", {}],
            "legacy",
            ["steam.partial", {"count": 1, "total": 2}],
        ])
        warnings = m.view()["warnings"]  # must not raise
        self.assertTrue(any("repaired" in w for w in warnings))
        self.assertEqual(len(self.preserved("steam")), 1)
        # Repaired file is strict JSON and a second startup is warning-free.
        self.assertNotIn("NaN", (self.data / "steam.json").read_text())
        self.assertEqual(manager.Manager(*self.paths).load_warnings, [])

    def test_nonfinite_and_implausible_numbers_rejected(self):
        nan, inf = float("nan"), float("inf")
        self.write("settings.json", dict(
            version=dict(label="1.2", date=nan), future=inf, dark=True))
        self.write("steam.json", dict(
            checked=inf, count=-5, newsTime=10 ** 30,
            items={"1": dict(title="T", creator="9", updated=nan, checked=1),
                   "2": dict(title="U", creator="9", updated=10, checked=20)},
            patches=[dict(title="bad", date=-1), dict(title="ok", date=10),
                     dict(title="huge", date=10 ** 20)]))
        self.write("clones.json", {
            "local:a": dict(source="1", path="/x", modified=nan, updated=2),
            "local:b": dict(source="2", path="/y", modified=1, updated=-3),
            "local:c": dict(source="3", path="/z", modified=1, updated=2)})
        m = manager.Manager(*self.paths)
        self.assertEqual(m.prefs["version"], manager.DEFAULTS["version"])
        self.assertNotIn("future", m.prefs)
        self.assertTrue(m.prefs["dark"])
        for key in ("checked", "count", "newsTime"):
            self.assertNotIn(key, m.cache)
        self.assertEqual(list(m.cache["items"]), ["2"])
        self.assertEqual(m.cache["patches"], [dict(title="ok", date=10)])
        m.view()
        records = manager.load_state(m.clone_file, {}, manager.validate_clones, [])
        self.assertEqual(list(records), ["local:c"])
        for name in ("settings.json", "steam.json", "clones.json"):
            text = (self.data / name).read_text()
            for token in ("NaN", "Infinity"):
                self.assertNotIn(token, text)
        self.assertEqual(manager.Manager(*self.paths).load_warnings, [])

    def test_save_rejects_nonfinite_without_writing(self):
        path = self.data / "steam.json"
        with self.assertRaises(ValueError):
            manager.save(path, {"checked": float("nan")})
        self.assertFalse(path.exists())

    def test_duplicate_playlist_ids_deduped_preserving_order(self):
        self.write("playlists.json", dict(
            lists={"Main": ["2", "1", "2", "3", "1"], "Other": ["9", "9"]},
            current="Main", test=None,
            disabled={"Main": ["1", "1"], "Other": []}))
        m = manager.Manager(*self.paths)
        self.assertEqual(m.state["lists"], {"Main": ["2", "1", "3"], "Other": ["9"]})
        self.assertEqual(m.state["disabled"], {"Main": ["1"], "Other": []})
        self.assertEqual(m.enabled(), ["2", "3"])
        self.assertEqual(len(m.load_warnings), 1)
        self.assertEqual(len(self.preserved("playlists")), 1)
        self.assertEqual(manager.Manager(*self.paths).load_warnings, [])

    def test_valid_files_load_unchanged(self):
        files = {
            "playlists.json": dict(lists={"Main": ["1"]}, current="Main", test=None,
                                   disabled={"Main": []}),
            "settings.json": dict(dark=True, hide=False, threshold=2, cutoff=None,
                                  version=dict(label="1.2", date=10), language="en"),
            "steam.json": dict(items={}, profiles={}, patches=[], warnings=[], checked=1,
                               count=0, newsTime=1),
            "clones.json": {},
        }
        raw = {name: self.write(name, content).read_bytes() for name, content in files.items()}
        m = manager.Manager(*self.paths)
        m.view()
        self.assertEqual(m.load_warnings, [])
        for name, content in raw.items():
            self.assertEqual((self.data / name).read_bytes(), content)
            self.assertEqual((self.data / "backups" / name).read_bytes(), content)
        self.assertEqual(m.state, files["playlists.json"])


if __name__ == "__main__":
    unittest.main()

