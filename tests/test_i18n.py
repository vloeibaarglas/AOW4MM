"""Translation overrides must work with partial files and existing user data."""
import ast
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aow4mm import i18n
from aow4mm import steam
from aow4mm.i18n import ENGLISH, load_translation, placeholders, tr


class TranslationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "translation.json"
        self.enterContext(patch.object(i18n, "_strings", ENGLISH))

    def translate(self, overrides):
        self.path.write_text(json.dumps(overrides, ensure_ascii=False), "utf-8-sig")
        load_translation(self.path)

    def test_partial_catalog_and_reordered_fields(self):
        self.translate({"playlist.count": "{total} 件中 {enabled} 件が有効",
                        "playlist.copy_name": "Copie de {name}", "obsolete": "ignored"})
        self.assertEqual(tr("playlist.count", enabled=2, total=4), "4 件中 2 件が有効")
        self.assertEqual(tr("playlist.copy_name", name="{test}"), "Copie de {test}")
        self.assertEqual(tr("playlist.label"), "Playlist")
        load_translation(self.path.with_name("missing.json"))
        self.assertEqual(tr("playlist.count", enabled=2, total=4), "2 enabled  /  4")

    def test_invalid_overrides_fall_back_individually(self):
        for invalid in [None, 1, "", " ", "{", "no fields", "{wrong}", "{count.real}",
                        "{count[0]}", "{count!r}", "{count:1000}"]:
            with self.subTest(invalid=invalid):
                self.translate({"playlist.missing": invalid, "common.close": "Fermer"})
                self.assertEqual(tr("playlist.missing", count=3), "3 missing")
                self.assertEqual(tr("common.close"), "Fermer")
        for broken in [b"{", b"[]", b"\xff"]:
            self.path.write_bytes(broken)
            load_translation(self.path)
            self.assertEqual(tr("common.close"), "Close")

    def test_saved_steam_warnings_use_current_translation(self):
        with patch("aow4mm.steam.get", side_effect=OSError):
            cache = json.loads(json.dumps(steam.refresh(["123"], {})))
        self.translate({"steam.partial": "Détails pour {count} sur {total}."})
        self.assertIn("Détails pour 0 sur 1.", steam.warning_messages(cache))
        self.assertEqual(steam.warning_messages({"warnings": ["old message"]}), ["old message"])

    def test_discovery_and_startup_fallback(self):
        root = self.path.parent
        self.assertEqual(list(i18n.languages(root)), ["en"])
        folder = root / "locales"
        folder.mkdir()
        (folder / "en.json").write_text('{"language.name":"Duplicate"}')
        (folder / "bad.json").write_text("{")
        (folder / "unrelated.json").write_text('{"other":true}')
        (folder / "Deutsch.json").write_text('{"folders.button":"Ordner"}')
        catalogs = i18n.languages(root)
        self.assertEqual(list(catalogs), ["en", "deutsch"])
        self.assertEqual(catalogs["deutsch"]["language.name"], "Deutsch")
        self.assertEqual(i18n.select_language(catalogs, "deutsch"), "deutsch")
        self.assertEqual(tr("folders.button"), "Ordner")
        self.assertEqual(i18n.select_language(catalogs, "missing"), "en")
        self.assertEqual(tr("folders.button"), "Folders")

    def test_legacy_override_respects_explicit_english(self):
        root = self.path.parent
        (root / "data").mkdir()
        (root / "data/translation.json").write_text('{"folders.button":"Dossiers"}')
        catalogs = i18n.languages(root)
        self.assertEqual(i18n.select_language(catalogs), i18n.LEGACY)
        self.assertEqual(tr("folders.button"), "Dossiers")
        i18n.select_language(catalogs, "en")
        self.assertEqual(tr("folders.button"), "Folders")

    def test_catalog_matches_literal_calls(self):
        for key, value in ENGLISH.items():
            self.assertTrue(value.strip(), key)
            placeholders(value)
        root = Path(__file__).resolve().parent.parent
        modules = [root / "app.py", *(root / "aow4mm").rglob("*.py")]
        self.assertGreater(len(modules), 10)
        for path in modules:
            for node in ast.walk(ast.parse(path.read_text("utf-8"))):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == "tr"):
                    continue
                keys = [node.args[0]]
                while keys:
                    arg = keys.pop()
                    if isinstance(arg, ast.IfExp):
                        keys.extend([arg.body, arg.orelse])
                    elif isinstance(arg, ast.Constant):
                        with self.subTest(file=path.name, line=node.lineno, key=arg.value):
                            self.assertEqual(placeholders(ENGLISH[arg.value]), {kw.arg for kw in node.keywords})
