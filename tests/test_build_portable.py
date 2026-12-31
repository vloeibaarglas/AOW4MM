"""Prune-list tests for build_portable.py. No PySide6 or Windows needed."""
import ast
from pathlib import Path
import unittest

from tools import build_portable as build

ROOT = Path(__file__).resolve().parent.parent
APP_MODULES = [ROOT / "app.py", *(ROOT / "aow4mm").rglob("*.py")]

DROPPED = (
    r"PySide6\Qt6Network.dll",
    r"PySide6\QtNetwork.pyd",
    r"PySide6\translations\qt_de.qm",
    r"PySide6\plugins\tls\qopensslbackend.dll",
    r"PySide6\plugins\networkinformation\qnetworklistmanager.dll",
    r"PySide6\plugins\generic\qtuiotouchplugin.dll",
    r"PySide6\plugins\sqldrivers\qsqlite.dll",
    r"PySide6\plugins\imageformats\qgif.dll",
    r"PySide6\plugins\imageformats\qicns.dll",
    r"PySide6\plugins\imageformats\qico.dll",
    r"PySide6\plugins\imageformats\qtga.dll",
    r"PySide6\plugins\imageformats\qtiff.dll",
    r"PySide6\plugins\imageformats\qwbmp.dll",
    r"PySide6\plugins\platforms\qdirect2d.dll",
    r"PySide6\plugins\platforms\qminimal.dll",
)
KEPT = (
    r"PySide6\Qt6Core.dll",
    r"PySide6\Qt6Gui.dll",
    r"PySide6\Qt6Widgets.dll",
    r"PySide6\Qt6Svg.dll",
    r"PySide6\QtWidgets.pyd",
    r"PySide6\plugins\platforms\qwindows.dll",
    # smoke() runs the exe with QT_QPA_PLATFORM=offscreen.
    r"PySide6\plugins\platforms\qoffscreen.dll",
    r"PySide6\plugins\iconengines\qsvgicon.dll",
    r"PySide6\plugins\imageformats\qjpeg.dll",
    r"PySide6\plugins\imageformats\qwebp.dll",
    r"PySide6\plugins\imageformats\qsvg.dll",
    r"PySide6\plugins\styles\qmodernwindowsstyle.dll",
    "python314.dll",
    "sqlite3.dll",
    "ui/crest.svg",
    "locales/en.json",
)


class PruneReasonTest(unittest.TestCase):
    def test_drops_unused_qt_payload(self):
        for path in DROPPED:
            self.assertIsNotNone(build.prune_reason(path), path)

    def test_keeps_used_payload(self):
        for path in KEPT:
            self.assertIsNone(build.prune_reason(path), path)

    def test_opengl_fallback_kept_by_default_dropped_on_request(self):
        path = r"PySide6\opengl32sw.dll"
        self.assertIsNone(build.prune_reason(path))
        self.assertIsNotNone(build.prune_reason(path, drop_opengl=True))

    def test_normalizes_separators_and_case(self):
        self.assertIsNotNone(build.prune_reason("pyside6/translations/QT_DE.QM"))
        self.assertIsNone(build.prune_reason("PySide6/Plugins/Platforms/QWindows.DLL"))


class SpecTextTest(unittest.TestCase):
    def test_spec_carries_build_settings(self):
        spec = build.spec_text(Path("crest.ico"))
        self.assertIn("upx=False", spec)
        self.assertIn("console=False", spec)
        self.assertIn("PySide6.QtSvg", spec)
        self.assertIn("PySide6.QtNetwork", spec)
        for module in build.EXCLUDE_MODULES:
            self.assertIn(module, spec)

    def test_embedded_predicate_agrees_with_prune_reason(self):
        for drop_opengl in (False, True):
            spec = build.spec_text(Path("crest.ico"), drop_opengl=drop_opengl)
            header = spec.split("a = Analysis(")[0]
            namespace = {}
            exec(header, namespace)
            for path in DROPPED + KEPT + (r"PySide6\opengl32sw.dll",):
                self.assertEqual(
                    namespace["_pruned"](path),
                    build.prune_reason(path, drop_opengl=drop_opengl) is not None,
                    (drop_opengl, path))


class ExcludeModulesTest(unittest.TestCase):
    def test_no_excluded_module_is_imported_by_the_app(self):
        imported = set()
        for name in APP_MODULES:
            tree = ast.parse(name.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module)
        for excluded in build.EXCLUDE_MODULES:
            for module in imported:
                self.assertFalse(
                    module == excluded or module.startswith(excluded + "."),
                    f"{module} is imported but {excluded} is excluded")


class SourceTest(unittest.TestCase):
    def test_source_is_complete(self):
        for name in build.SOURCE:
            self.assertTrue((ROOT / name).is_file(), name)
        for module in APP_MODULES:
            self.assertIn(module.relative_to(ROOT).as_posix(), build.SOURCE)


class SummarizeSizesTest(unittest.TestCase):
    def test_groups_and_sorts(self):
        entries = [(r"PySide6\Qt6Core.dll", 300),
                   (r"PySide6\plugins\platforms\qwindows.dll", 50),
                   ("python314.dll", 200),
                   ("base_library.zip", 10),
                   (r"shiboken6\Shiboken.pyd", 100)]
        self.assertEqual(build.summarize_sizes(entries),
                         [("Qt/PySide6", 400),
                          ("Python and other DLLs", 200),
                          ("Qt plugins", 50),
                          ("Bytecode and data", 10)])


if __name__ == "__main__":
    unittest.main()
