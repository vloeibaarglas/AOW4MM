"""C6 launch backends, /proc detection, and session state machine.

Everything is faked: fake /proc trees, scripted process scans, fake
clock, fake or scripted wrapper processes. No Steam, Proton, or game
is ever launched.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tests import linux_only
from aow4mm import manager
from aow4mm import platform_support
from aow4mm.platform_support import Install, ProcessIdentity


def identity(pid, start=1000):
    return ProcessIdentity(pid, start)


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.root = root
        self.steam_root = root / "Steam"
        library = self.steam_root / "steamapps"
        self.game = library / "common/Age of Wonders 4"
        self.workshop = library / "workshop/content/1669000"
        self.compatdata = library / "compatdata/1669000"
        self.prefix = self.compatdata / "pfx"
        self.doc = (self.prefix / "drive_c/users/steamuser/Documents"
                    / "Paradox Interactive/Age of Wonders 4")
        self.proton = library / "common/Proton 10.0"
        for folder in (self.game, self.workshop, self.doc / "mods",
                       self.proton, root / "data"):
            folder.mkdir(parents=True)
        (self.game / "AOW4.exe").touch()
        (self.proton / "proton").touch()
        self.original = b'{"enabledMods":[],"disabledDLC":["keep"]}\n'
        (self.doc / "content_load.json").write_bytes(self.original)
        self.data = root / "data"
        self.install = Install(
            documents=self.doc, game=self.game, workshop=self.workshop,
            prefix=self.prefix, compatdata=self.compatdata,
            steam_root=self.steam_root, proton=self.proton, library=library)
        self.now = [10000.0]

    def clock(self):
        return self.now[0]

    def session(self, scans, backend="proton", proc=None, steam=True,
                timeout=180, debounce=3, grace=10):
        """scans: list of (game identities, launcher identities)."""
        queue = list(scans)

        def scan():
            game, launcher = queue.pop(0) if len(queue) > 1 else queue[0]
            return {"game": set(game), "launcher": set(launcher)}

        class FakeProc:
            def __init__(self):
                self.code = None

            def poll(self):
                return self.code

        self.proc = proc or FakeProc()
        calls = []

        def popen(args, cwd=None, env=None):
            calls.append((args, cwd, env))
            return self.proc

        self.popen_calls = calls
        return manager.GameSession(
            self.doc, self.game, self.data, self.prefix, self.workshop,
            install=self.install, backend=backend, linux=True,
            startup_timeout=timeout, exit_debounce=debounce,
            exit_grace=grace, clock=self.clock, scan=scan,
            steam_check=lambda: steam, popen=popen,
            which=lambda name: f"/usr/bin/{name}")

    def config(self):
        return (self.doc / "content_load.json").read_bytes()


class BackendCommands(Fixture):
    def test_proton_command_env_and_continue(self):
        argv, cwd, env = platform_support.launch_command(
            self.install, "proton", continue_game=True, env={"PATH": "/bin"})
        self.assertEqual(argv, [str(self.proton / "proton"), "run",
                                str(self.game / "AOW4.exe"),
                                "--continuelastsave"])
        self.assertEqual(cwd, self.game)
        self.assertEqual(env["STEAM_COMPAT_DATA_PATH"], str(self.compatdata))
        self.assertEqual(env["STEAM_COMPAT_CLIENT_INSTALL_PATH"],
                         str(self.steam_root))
        self.assertEqual(env["SteamAppId"], "1669000")
        self.assertEqual(env["SteamGameId"], "1669000")
        self.assertEqual(env["PATH"], "/bin")

    def test_umu_command_same_prefix(self):
        argv, cwd, env = platform_support.launch_command(
            self.install, "umu", env={}, which=lambda name: "/usr/bin/umu-run")
        self.assertEqual(argv, ["/usr/bin/umu-run", str(self.game / "AOW4.exe")])
        self.assertEqual(env["WINEPREFIX"], str(self.prefix))
        self.assertEqual(env["GAMEID"], "umu-1669000")
        self.assertEqual(env["PROTONPATH"], str(self.proton))

    def test_gamescope_wraps_direct_backends_only(self):
        options = dict(gamescope=True, gamescope_width=2560, gamescope_height=1440,
                       gamescope_scale="quality", gamescope_fps=60,
                       gamescope_args="--force-grab-cursor --cursor 'a b'")
        which = lambda name: f"/usr/bin/{name}"
        wrapper = ["/usr/bin/gamescope", "-W", "2560", "-H", "1440", "-w", "1706", "-h", "960",
                   "-F", "fsr", "--sharpness", "2", "-r", "60", "-f",
                   "--force-grab-cursor", "--cursor", "a b", "--"]
        for backend in platform_support.BACKENDS:
            plain = platform_support.launch_command(self.install, backend, env={}, which=which)
            wrapped = platform_support.launch_command(self.install, backend, env={}, which=which,
                                                      options=options)
            expected = plain[0] if backend == "applaunch" else wrapper + plain[0]
            self.assertEqual(wrapped, (expected, *plain[1:]))
        with self.assertRaises(platform_support.LaunchUnavailable) as caught:
            platform_support.launch_command(self.install, "proton", env={}, options=options,
                                            which=lambda name: None)
        self.assertEqual(caught.exception.key, "launch.gamescope_missing")

    def test_gamescope_filter_and_native_scale(self):
        argv = platform_support.gamescope_command(
            platform_support.LAUNCH_DEFAULTS | dict(
                gamescope_width=1921, gamescope_height=1081, gamescope_scale="native",
                gamescope_filter="linear", gamescope_window="windowed"),
            lambda name: name)
        self.assertEqual(argv, ["gamescope", "-W", "1921", "-H", "1081", "-w", "1921",
                                "-h", "1081", "-F", "linear", "--"])

    def test_upscaler_environment(self):
        for upscaler, key in (("dlss", "PROTON_DLSS_UPGRADE"), ("fsr4", "PROTON_FSR4_UPGRADE")):
            env = platform_support.launch_command(
                self.install, "proton", env={}, options=dict(upscaler=upscaler))[2]
            self.assertEqual({k: v for k, v in env.items() if k.endswith("_UPGRADE")}, {key: "1"})

    def test_frozen_build_restores_library_path(self):
        with patch.object(sys, "frozen", True, create=True):
            clean = platform_support._child_environment
            self.assertEqual(clean({"LD_LIBRARY_PATH": "/bundle"}), {})
            self.assertEqual(clean({"LD_LIBRARY_PATH": "/bundle", "LD_LIBRARY_PATH_ORIG": "/mine"}),
                             {"LD_LIBRARY_PATH": "/mine"})

    def test_umu_missing_and_proton_none_never_guessed(self):
        with self.assertRaises(platform_support.LaunchUnavailable) as caught:
            platform_support.launch_command(
                self.install, "umu", env={}, which=lambda name: None)
        self.assertEqual(caught.exception.key, "launch.umu_missing")
        no_proton = Install(**{**self.install.__dict__, "proton": None})
        for backend in ("proton", "umu"):
            with self.assertRaises(platform_support.LaunchUnavailable) as caught:
                platform_support.launch_command(
                    no_proton, backend, env={}, which=lambda name: "/usr/bin/umu-run")
            self.assertEqual(caught.exception.key, "launch.proton_missing")

    def test_applaunch_command_is_steam_native_route(self):
        argv, cwd, env = platform_support.launch_command(
            self.install, "applaunch", continue_game=True,
            which=lambda name: "/usr/bin/steam")
        self.assertEqual(argv, ["/usr/bin/steam", "-applaunch", "1669000",
                                "--continuelastsave"])
        self.assertIsNone(env)

    def test_unknown_backend_and_prefs_fallback(self):
        with self.assertRaises(platform_support.LaunchUnavailable):
            platform_support.launch_command(self.install, "wine")
        self.assertEqual(manager.preferences({})["launch_backend"], "proton")
        self.assertEqual(manager.preferences(
            {"launch_backend": "bogus"})["launch_backend"], "proton")
        self.assertEqual(manager.preferences(
            {"launch_backend": "umu"})["launch_backend"], "umu")


class ProcScan(Fixture):
    def fake_proc(self, entries):
        self._proc_count = getattr(self, "_proc_count", 0) + 1
        proc = self.root / f"proc{self._proc_count}"
        for pid, (argv, env, start) in entries.items():
            folder = proc / str(pid)
            folder.mkdir(parents=True)
            (folder / "cmdline").write_bytes(
                b"\0".join(a.encode() for a in argv) + b"\0")
            (folder / "environ").write_bytes(
                b"\0".join(f"{k}={v}".encode() for k, v in env.items()) + b"\0")
            fields = ["S"] + ["0"] * 18 + [str(start)]
            (folder / "stat").write_text(f"{pid} (AOW4.exe) " + " ".join(fields))
        return proc

    def test_scan_identity_env_uid_and_decoys(self):
        mine = {"STEAM_COMPAT_DATA_PATH": str(self.compatdata)}
        proc = self.fake_proc({
            101: (["/games/Age of Wonders 4/AOW4.exe"], mine, 555),
            102: (["C:\\launcher-se\\Paradox Launcher.exe"], mine, 556),
            103: (["wineserver"], {"WINEPREFIX": str(self.prefix)}, 557),
            # Decoy: right name, another prefix.
            104: (["/other/AOW4.exe"],
                  {"STEAM_COMPAT_DATA_PATH": "/elsewhere/compatdata/1669000"}, 558),
            # Decoy: editor with the exe in argv, no compat env.
            105: (["vim", "/games/AOW4.exe"], {}, 559),
            # Gamescope and its reaper repeat the game's command line.
            107: (["/usr/bin/gamescope", "-f", "--", "/games/AOW4.exe"], mine, 561),
            108: (["gamescopereaper", "--", "/games/AOW4.exe"], mine, 562),
            # Wine-prefix form also identifies the install.
            106: (["Z:\\games\\AOW4.exe"], {"WINEPREFIX": str(self.prefix)}, 560),
        })
        found = platform_support.scan_processes(self.install, proc)
        self.assertEqual(found["game"], {identity(101, 555), identity(106, 560)})
        self.assertEqual(found["launcher"], {identity(102, 556)})
        # Wrong uid sees nothing.
        other_uid = (os.getuid() + 12345) if hasattr(os, "getuid") else 999999
        self.assertEqual(
            platform_support.scan_processes(self.install, proc, uid=other_uid),
            {"game": set(), "launcher": set()})

    def test_steam_running_detection(self):
        proc = self.fake_proc({
            201: (["/usr/lib/steam/steam"], {}, 1),
            202: (["python3", "steam.py"], {}, 2),
        })
        self.assertTrue(platform_support.steam_running(proc))
        proc2 = self.fake_proc({203: (["python3", "app.py", "steam"], {}, 3)})
        self.assertFalse(platform_support.steam_running(proc2))


class SessionMachine(Fixture):
    def test_normal_start_flicker_debounce_restore_once(self):
        game = {identity(101)}
        session = self.session([
            (set(), set()),          # pre-launch snapshot
            (set(), set()),          # starting, not seen yet
            (game, set()),           # running
            (set(), set()),          # flicker 1
            (set(), set()),          # flicker 2
            (game, set()),           # back: debounce resets
            (set(), set()),          # absent 1
            (set(), set()),          # absent 2
            (set(), set()),          # absent 3, child done: restore
        ])
        session.launch([], trial=True, trial_ids=["1"])
        self.assertNotEqual(self.config(), self.original)
        journal = json.loads(session.journal.read_text())
        self.assertEqual(journal["backend"], "proton")
        self.assertEqual(journal["phase"], "starting")
        self.assertFalse(journal["started"])
        self.assertTrue(journal["trial"])
        self.assertEqual(journal["trial_ids"], ["1"])
        self.assertTrue(session.busy())   # starting
        self.assertNotEqual(self.config(), self.original)
        self.assertTrue(session.busy())   # running
        journal = json.loads(session.journal.read_text())
        self.assertTrue(journal["started"])
        self.assertEqual(journal["observed"], [[101, 1000]])
        self.proc.code = 0
        for _ in range(5):
            self.assertTrue(session.busy())
            self.assertNotEqual(self.config(), self.original)
        self.assertFalse(session.busy())
        self.assertEqual(self.config(), self.original)
        self.assertEqual(session.outcome, "exited")
        self.assertFalse(session.journal.exists())
        # Restore is exactly once; further polls change nothing.
        self.assertFalse(session.busy())
        self.assertEqual(self.config(), self.original)

    def test_wrapper_fork_exit_game_lives_on(self):
        game = {identity(102)}
        session = self.session([
            (set(), set()), (game, set()), (game, set()),
            (set(), set()), (set(), set()), (set(), set()),
        ])
        session.launch([])
        self.proc.code = 0  # wrapper exited immediately
        self.assertTrue(session.busy())  # game seen
        self.assertTrue(session.busy())  # still running despite child exit
        self.assertNotEqual(self.config(), self.original)
        self.assertTrue(session.busy())
        self.assertTrue(session.busy())
        self.assertFalse(session.busy())
        self.assertEqual(session.outcome, "exited")

    @linux_only
    def test_fake_launcher_script_forks_and_exits(self):
        script = self.root / "wrapper.py"
        marker = self.root / "child-done"
        script.write_text(
            "import os, time\n"
            "if os.fork() == 0:\n"
            "    time.sleep(0.3)\n"
            f"    open({str(marker)!r}, 'w').write('done')\n"
            "    os._exit(0)\n")
        game = {identity(103)}
        session = self.session([(set(), set()), (game, set()), (game, set())])
        session._popen = lambda args, cwd=None, env=None: subprocess.Popen(
            [sys.executable, str(script)], cwd=cwd)
        session.launch([])
        session.proc.wait(timeout=5)  # wrapper gone, child still running
        self.assertTrue(session.busy())
        deadline = time.time() + 5
        while not marker.exists() and time.time() < deadline:
            time.sleep(0.02)
        self.assertTrue(marker.exists())
        self.assertTrue(session.busy())  # scan still shows game
        self.assertTrue(session.restore_now())
        self.assertEqual(self.config(), self.original)

    def test_delayed_appearance_within_grace(self):
        game = {identity(104)}
        session = self.session([(set(), set())] * 4 + [(game, set())],
                               timeout=180)
        session.launch([])
        for _ in range(3):
            self.now[0] += 30
            self.assertTrue(session.busy())
        self.assertTrue(session.busy())
        self.assertEqual(session.phase, "running")
        self.assertTrue(session.started)

    def test_never_started_timeout_restores_no_verdict(self):
        session = self.session([(set(), set())], timeout=60)
        session.launch([], trial=True, trial_ids=["1"])
        self.now[0] += 30
        self.assertTrue(session.busy())
        self.now[0] += 31
        self.assertFalse(session.busy())
        self.assertEqual(session.outcome, "never_started")
        self.assertFalse(session.started)
        self.assertEqual(self.config(), self.original)
        self.assertFalse(session.journal.exists())

    def test_started_then_crashed_is_a_trial_outcome(self):
        game = {identity(105)}
        session = self.session([(set(), set()), (game, set())]
                               + [(set(), set())] * 3)
        session.launch([], trial=True)
        self.assertTrue(session.busy())
        self.proc.code = 1  # crash exit code: messaging only
        self.assertTrue(session.busy())
        self.assertTrue(session.busy())
        self.assertFalse(session.busy())
        self.assertEqual(session.outcome, "exited")
        self.assertTrue(session.started)

    def test_pid_reuse_does_not_resurrect(self):
        session = self.session([
            (set(), set()), ({identity(106, 111)}, set()),
            ({identity(106, 222)}, set()), ({identity(106, 222)}, set()),
            ({identity(106, 222)}, set()),
        ])
        session.launch([])
        self.assertTrue(session.busy())
        self.proc.code = 0
        self.assertTrue(session.busy())
        self.assertTrue(session.busy())
        self.assertFalse(session.busy())
        self.assertEqual(session.outcome, "exited")

    def test_decoy_launcher_and_wineserver_do_not_block_exit(self):
        game, launcher = {identity(107)}, {identity(108)}
        session = self.session([
            (set(), set()), (game, launcher),
            (set(), launcher), (set(), launcher), (set(), launcher),
        ])
        session.launch([])
        self.assertTrue(session.busy())
        self.proc.code = 0
        self.assertTrue(session.busy())
        self.assertTrue(session.busy())
        self.assertFalse(session.busy())
        self.assertEqual(session.outcome, "exited")

    def test_gamescope_exit_without_game_is_never_started(self):
        session = self.session([(set(), set())])
        session.options = dict(gamescope=True)
        session.launch([])
        self.assertTrue(session.busy())
        self.proc.code = 1
        self.assertFalse(session.busy())
        self.assertEqual(session.outcome, "never_started")
        self.assertEqual(self.config(), self.original)

    def test_steam_launched_instance_counts_busy_and_blocks_launch(self):
        game = {identity(109)}
        session = self.session([(game, set())])
        self.assertTrue(session.busy())
        with self.assertRaises(ValueError):
            session.launch([])
        self.assertEqual(self.config(), self.original)
        self.assertFalse(session.journal.exists())

    def test_steam_not_running_refuses_before_touching_config(self):
        session = self.session([(set(), set())], steam=False)
        with self.assertRaises(ValueError):
            session.launch([])
        self.assertEqual(self.config(), self.original)
        self.assertFalse(session.journal.exists())
        self.assertEqual(self.popen_calls, [])

    def test_proton_missing_refuses_before_touching_config(self):
        self.install = Install(**{**self.install.__dict__, "proton": None})
        session = self.session([(set(), set())])
        with self.assertRaises(ValueError):
            session.launch([])
        self.assertEqual(self.config(), self.original)
        self.assertFalse(session.journal.exists())

    def test_applaunch_launcher_phase_then_game(self):
        launcher, game = {identity(110)}, {identity(111)}
        session = self.session([
            (set(), set()), (set(), launcher), (game, launcher),
            (set(), set()), (set(), set()), (set(), set()),
        ], backend="applaunch", steam=False)
        session.launch([])
        self.assertEqual(self.popen_calls[0][0][1:],
                         ["-applaunch", "1669000"])
        self.assertTrue(session.busy())   # launcher phase counts busy
        self.assertFalse(session.started)
        self.assertTrue(session.busy())   # game appeared
        self.assertTrue(session.started)
        self.proc.code = 0
        self.assertTrue(session.busy())
        self.assertTrue(session.busy())
        self.assertFalse(session.busy())
        self.assertEqual(session.outcome, "exited")

    def test_applaunch_launcher_closed_without_playing_never_started(self):
        launcher = {identity(112)}
        session = self.session([
            (set(), set()), (set(), launcher), (set(), set()),
        ], backend="applaunch", steam=False)
        session.launch([], trial=True)
        self.assertTrue(session.busy())
        self.proc.code = 0
        self.assertFalse(session.busy())
        self.assertEqual(session.outcome, "never_started")
        self.assertEqual(self.config(), self.original)

    def test_escape_hatch_started_and_never_started(self):
        game = {identity(113)}
        session = self.session([(set(), set()), (game, set())])
        session.launch([], trial=True)
        self.assertTrue(session.busy())
        self.assertTrue(session.restore_now())
        self.assertEqual(session.outcome, "manual")
        self.assertEqual(self.config(), self.original)

        session = self.session([(set(), set())])
        session.launch([], trial=True)
        self.assertTrue(session.restore_now())
        self.assertEqual(session.outcome, "never_started")
        self.assertEqual(self.config(), self.original)
        self.assertFalse(session.restore_now())  # nothing left

    def test_manager_restart_recovery_both_ways(self):
        game = {identity(114)}
        session = self.session([(set(), set()), (game, set())])
        session.launch([], trial=True, trial_ids=["1"])
        self.assertTrue(session.busy())  # running, journal persisted

        # Restart while the game is still running: resume, no restore.
        resumed = self.session([(game, set()), (set(), set()),
                                (set(), set()), (set(), set())])
        self.assertTrue(resumed.busy())
        self.assertEqual(resumed.phase, "running")
        self.assertTrue(resumed.started)
        self.assertNotEqual(self.config(), self.original)
        resumed.proc = self.proc
        resumed.proc.code = 0
        self.assertTrue(resumed.busy())
        self.assertTrue(resumed.busy())
        self.assertFalse(resumed.busy())
        self.assertEqual(resumed.outcome, "exited")
        self.assertEqual(self.config(), self.original)

        # Restart after the game already exited: settle as exited.
        session = self.session([(set(), set()), (game, set())])
        session.launch([], trial=True)
        self.assertTrue(session.busy())
        settled = self.session([(set(), set())])
        self.assertFalse(settled.busy())
        self.assertEqual(settled.outcome, "exited")
        self.assertTrue(settled.started)
        self.assertEqual(self.config(), self.original)

        # Restart before the game was ever seen: never started.
        session = self.session([(set(), set())])
        session.launch([], trial=True)
        orphaned = self.session([(set(), set())])
        self.assertFalse(orphaned.busy())
        self.assertEqual(orphaned.outcome, "never_started")
        self.assertEqual(self.config(), self.original)


class ManagerIntegration(Fixture):
    def make_manager(self, scans, timeout=60):
        for sid in "12":
            folder = self.workshop / sid
            folder.mkdir(parents=True)
            (folder / "Mod.acp").write_bytes(b"TEST.RPK\0")
        m = manager.Manager(self.data, self.doc, self.game, self.workshop,
                            prefix=self.prefix, install=self.install)
        queue = list(scans)

        def scan():
            game, launcher = queue.pop(0) if len(queue) > 1 else queue[0]
            return {"game": set(game), "launcher": set(launcher)}

        class FakeProc:
            code = None

            def poll(self):
                return self.code

        m.session._scan = scan
        m.session._steam_check = lambda: True
        m.session._popen = lambda args, cwd=None, env=None: FakeProc()
        m.session.clock = self.clock
        m.session.startup_timeout = timeout
        m.act(dict(op="order", ids=["1", "2"], rev=m.rev))
        return m

    @linux_only
    def test_never_started_clears_verdict_and_allows_retry(self):
        m = self.make_manager([(set(), set())])
        m.act(dict(op="start", rev=m.rev))
        self.assertTrue(m.state["test"]["launched"])
        self.now[0] += 61
        status = m.status()
        self.assertFalse(status["busy"])
        self.assertEqual(status["outcome"], "never_started")
        self.assertFalse(m.state["test"]["launched"])
        self.assertNotIn("actual", m.state["test"])
        with self.assertRaises(ValueError):
            m.act(dict(op="pass", rev=m.rev))
        self.assertEqual(self.config(), self.original)

    @linux_only
    def test_started_then_exited_asks_verdict(self):
        game = {identity(120)}
        m = self.make_manager([(set(), set())] * 2 + [(game, set())]
                              + [(set(), set())] * 3)
        m.act(dict(op="start", rev=m.rev))
        self.assertTrue(m.session.busy())
        m.session.proc.code = 0
        for _ in range(3):
            m.session.busy()
        self.assertEqual(m.session.outcome, "exited")
        self.assertTrue(m.state["test"]["launched"])
        m.act(dict(op="pass", rev=m.rev))
        self.assertEqual(len(m.state["test"]["history"]), 1)

    def test_backend_setting_validation_and_switch(self):
        m = self.make_manager([(set(), set())])
        m.settings(launch_backend="umu")
        self.assertEqual(m.session.backend, "umu")
        self.assertEqual(m.prefs["launch_backend"], "umu")
        with self.assertRaises(ValueError):
            m.settings(launch_backend="wine")
        self.assertEqual(m.session.backend, "umu")

    def test_launch_options_validation_repair_and_session(self):
        m = self.make_manager([(set(), set())])
        m.settings(gamescope=True, upscaler="dlss")
        self.assertTrue(m.session.options["gamescope"])
        for bad in (dict(gamescope_args="'"), dict(gamescope_args="-f -- sh"),
                    dict(gamescope_sharpness=21), dict(gamescope_filter="nope"),
                    dict(upscaler=[])):
            with self.assertRaises(ValueError):
                m.settings(**bad)
            repaired, changed = manager.validate_settings(bad)
            self.assertEqual((repaired, changed), ({}, True))
        self.assertEqual(m.session.options["upscaler"], "dlss")

    def test_restore_now_op_during_test(self):
        game = {identity(121)}
        m = self.make_manager([(set(), set())] * 2 + [(game, set())])
        m.act(dict(op="start", rev=m.rev))
        self.assertTrue(m.session.busy())
        m.act(dict(op="restore_now", rev=m.rev))
        self.assertEqual(m.session.outcome, "manual")
        self.assertEqual(self.config(), self.original)
        self.assertTrue(m.state["test"]["launched"])  # verdict still asked


if __name__ == "__main__":
    unittest.main()
