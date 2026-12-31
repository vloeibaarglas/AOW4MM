"""Linux Steam/Proton discovery checks against fake Steam trees."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests import linux_only
from aow4mm import locations
from aow4mm import platform_support as ps


def make_library(base, installdir="Age of Wonders 4", game=True,
                 workshop=True, prefix=True, documents=True):
    """Create <base>/steamapps with the requested pieces; return steamapps."""
    apps = base / "steamapps"
    if game:
        folder = apps / "common" / installdir
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "AOW4.exe").touch()
        (apps / "appmanifest_1669000.acf").write_text(
            '"AppState"\n{\n"installdir"\t' + json.dumps(installdir) + "\n}")
    if workshop:
        mod = apps / "workshop/content/1669000/123"
        mod.mkdir(parents=True, exist_ok=True)
        (mod / "Test.acp").write_bytes(b"TEST.RPK\0")
    if prefix:
        doc = ps.prefix_documents(apps / "compatdata/1669000/pfx")
        doc.mkdir(parents=True, exist_ok=True)
        if documents:
            (doc / "mods").mkdir(exist_ok=True)
            (doc / "content_load.json").write_text("{}")
    return apps


def make_proton(folder, internal=None):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "proton").write_text("#!/bin/sh\n")
    if internal:
        (folder / "compatibilitytool.vdf").write_text(
            '"compatibilitytools"\n{\n"compat_tools"\n{\n'
            + json.dumps(internal)
            + '\n{\n"install_path"\t"."\n}\n}\n}\n')
    return folder


def write_mapping(root, mapping):
    config = root / "config"
    config.mkdir(parents=True, exist_ok=True)
    entries = "".join(
        json.dumps(key) + '\n{\n"name"\t' + json.dumps(name)
        + '\n"config"\t""\n"priority"\t"75"\n}\n'
        for key, name in mapping.items())
    (config / "config.vdf").write_text(
        '"InstallConfigStore"\n{\n"Software"\n{\n"Valve"\n{\n"Steam"\n{\n'
        '"CompatToolMapping"\n{\n' + entries + "}\n}\n}\n}\n}\n")


class Discovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.steam = self.home / ".local/share/Steam"
        self.steam.mkdir(parents=True)

    def test_native_layout(self):
        apps = make_library(self.steam)
        install = ps.discover_install(home=self.home)
        self.assertEqual(install.steam_root, self.steam)
        self.assertEqual(install.library, apps)
        self.assertEqual(install.game, apps / "common/Age of Wonders 4")
        self.assertEqual(install.workshop, apps / "workshop/content/1669000")
        self.assertEqual(install.compatdata, apps / "compatdata/1669000")
        self.assertEqual(install.prefix, apps / "compatdata/1669000/pfx")
        self.assertEqual(install.documents, ps.prefix_documents(install.prefix))
        self.assertTrue((install.documents / "content_load.json").is_file())
        self.assertIsNone(install.proton)

    def test_symlinked_roots_dedupe(self):
        make_library(self.steam)
        link = self.home / ".steam/steam"
        link.parent.mkdir(parents=True)
        link.symlink_to(self.steam, target_is_directory=True)
        install = ps.discover_install(
            roots=[link, self.steam, self.home / ".steam/root"])
        self.assertEqual(install.steam_root, self.steam)
        self.assertEqual(install.game,
                         self.steam / "steamapps/common/Age of Wonders 4")

    def test_multiple_libraries_custom_installdir(self):
        other = self.root / "Games Library"
        other.mkdir()
        apps = make_library(other, installdir="Custom install")
        (self.steam / "steamapps").mkdir()
        (self.steam / "steamapps/libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n"1"\n{\n"path"\t'
            + json.dumps(str(other)) + "\n}\n}")
        install = ps.discover_install(home=self.home)
        self.assertEqual(install.library, apps)
        self.assertEqual(install.game, apps / "common/Custom install")
        self.assertEqual(install.compatdata, apps / "compatdata/1669000")

    def test_compatdata_in_other_library(self):
        # Game moved to a new library; prefix lagged in the old one.
        other = self.root / "Old Library"
        other.mkdir()
        old_apps = make_library(other, game=False, workshop=False)
        apps = make_library(self.steam, prefix=False)
        (self.steam / "steamapps/libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n"1"\n{\n"path"\t'
            + json.dumps(str(other)) + "\n}\n}")
        install = ps.discover_install(home=self.home)
        self.assertEqual(install.game, apps / "common/Age of Wonders 4")
        self.assertEqual(install.compatdata, old_apps / "compatdata/1669000")
        self.assertTrue((install.documents / "content_load.json").is_file())

    def test_game_library_prefix_preferred(self):
        other = self.root / "Old Library"
        other.mkdir()
        make_library(other, game=False, workshop=False)
        apps = make_library(self.steam)
        (self.steam / "steamapps/libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n"1"\n{\n"path"\t'
            + json.dumps(str(other)) + "\n}\n}")
        install = ps.discover_install(home=self.home)
        self.assertEqual(install.compatdata, apps / "compatdata/1669000")

    def test_flatpak_root(self):
        flatpak = (self.home
                   / ".var/app/com.valvesoftware.Steam/.local/share/Steam")
        flatpak.mkdir(parents=True)
        apps = make_library(flatpak)
        install = ps.discover_install(home=self.home)
        self.assertEqual(install.steam_root, flatpak)
        self.assertEqual(install.library, apps)

    def test_no_install_defaults(self):
        install = ps.discover_install(home=self.home)
        self.assertEqual(install.steam_root, self.steam)
        self.assertEqual(
            install.game,
            self.steam / "steamapps/common/Age of Wonders 4")
        self.assertEqual(
            install.documents,
            ps.prefix_documents(
                self.steam / "steamapps/compatdata/1669000/pfx"))

    def test_prefix_override_forms(self):
        make_library(self.steam)
        compatdata = self.root / "elsewhere/1669000"
        (compatdata / "pfx").mkdir(parents=True)
        for value in (str(compatdata), str(compatdata / "pfx")):
            install = ps.discover_install(home=self.home,
                                          prefix_override=value)
            self.assertEqual(install.compatdata, compatdata)
            self.assertEqual(install.prefix, compatdata / "pfx")
            self.assertEqual(install.documents,
                             ps.prefix_documents(compatdata / "pfx"))


class ProtonResolution(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.steam = self.home / ".local/share/Steam"
        self.steam.mkdir(parents=True)
        self.apps = make_library(self.steam)

    def test_assigned_experimental_alias(self):
        proton = make_proton(self.apps / "common/Proton - Experimental")
        make_proton(self.apps / "common/Proton 9.0")
        write_mapping(self.steam, {"0": "proton_experimental"})
        install = ps.discover_install(home=self.home)
        self.assertEqual(install.proton, proton)

    def test_per_app_mapping_beats_global(self):
        make_proton(self.apps / "common/Proton - Experimental")
        ge = make_proton(
            self.steam / "compatibilitytools.d/GE-Proton9-20",
            internal="GE-Proton9-20")
        write_mapping(self.steam, {"0": "proton_experimental",
                                   "1669000": "GE-Proton9-20"})
        install = ps.discover_install(home=self.home)
        self.assertEqual(install.proton, ge)

    def test_internal_name_from_compatibilitytool_vdf(self):
        custom = make_proton(self.steam / "compatibilitytools.d/My Build",
                             internal="my_custom_proton")
        write_mapping(self.steam, {"1669000": "my_custom_proton"})
        install = ps.discover_install(home=self.home)
        self.assertEqual(install.proton, custom)

    def test_numbered_proton_alias_and_extra_dir(self):
        extra = self.root / "usr-share-steam/compatibilitytools.d"
        proton = make_proton(extra / "Proton 9.0")
        write_mapping(self.steam, {"0": "proton_9"})
        install = ps.discover_install(home=self.home,
                                      extra_proton_dirs=[extra])
        self.assertEqual(install.proton, proton)

    def test_unresolved_mapping_is_none_not_a_guess(self):
        make_proton(self.apps / "common/Proton 9.0")
        write_mapping(self.steam, {"1669000": "GE-Proton99-1"})
        install = ps.discover_install(home=self.home)
        self.assertIsNone(install.proton)

    def test_proton_override_dir_and_script(self):
        proton = make_proton(self.root / "custom/GE-Proton")
        write_mapping(self.steam, {"0": "proton_experimental"})
        for value in (str(proton), str(proton / "proton")):
            install = ps.discover_install(home=self.home,
                                          proton_override=value)
            self.assertEqual(install.proton, proton)


class LocationsIntegration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.steam = self.root / "Steam"
        self.steam.mkdir()
        self.apps = make_library(self.steam)
        for target, value in [("aow4mm.locations.IS_LINUX", True),
                              ("aow4mm.locations.steam_roots", [self.steam])]:
            mock = patch(target, value) if isinstance(value, bool) else \
                patch(target, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_discover_triple_uses_prefix_documents(self):
        doc, game, workshop = locations.discover()
        self.assertEqual(
            doc, ps.prefix_documents(self.apps / "compatdata/1669000/pfx"))
        self.assertEqual(game, self.apps / "common/Age of Wonders 4")
        self.assertEqual(workshop, self.apps / "workshop/content/1669000")
        install = locations.discover_install()
        self.assertEqual(install.documents, doc)
        self.assertEqual(install.prefix,
                         self.apps / "compatdata/1669000/pfx")

    @linux_only
    def test_overrides_prefix_proton_and_tilde(self):
        data = self.root / "data"
        data.mkdir()
        proton = make_proton(self.root / "GE-Proton")
        (data / "folders.json").write_text(json.dumps(
            {"proton": str(proton), "prefix": "~/some-prefix",
             "documents": "~/docs"}))
        manual = locations.overrides(data)
        self.assertEqual(manual["proton"], str(proton))
        self.assertEqual(manual["prefix"], "~/some-prefix")
        with patch.dict(os.environ, {"HOME": str(self.root)}):
            doc, _, _ = locations.resolve(locations.discover(), manual)
        self.assertEqual(doc, self.root / "docs")
        install = locations.discover_install(manual)
        self.assertEqual(install.proton, proton)


if __name__ == "__main__":
    unittest.main()
