"""Desktop entry point for AoW4 Mod Manager."""
import os
from pathlib import Path
import sys
import traceback
from aow4mm.i18n import tr
from aow4mm import ui_support


def venv_python(root, executable=None, os_name=None):
    """Interpreter inside the private .venv for this platform."""
    if (os.name if os_name is None else os_name) == "nt":
        name = Path(sys.executable if executable is None else executable).name
        return root / ".venv" / "Scripts" / name
    return root / ".venv" / "bin" / "python"


def main():
    frozen = getattr(sys, "frozen", False)
    root = Path(sys.executable if frozen else __file__).resolve().parent
    venv = venv_python(root)
    in_venv = Path(sys.prefix).resolve() == (root / ".venv").resolve()
    if not frozen and venv.exists() and not in_venv and not os.environ.get("AOW4MM_VENV_REEXEC"):
        import subprocess
        env = {**os.environ, "AOW4MM_VENV_REEXEC": "1"}
        return subprocess.call([str(venv), str(root / "app.py"), *sys.argv[1:]], env=env)

    from PySide6.QtCore import QLockFile
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox
    from aow4mm.ui.widgets import LanguageMenu, StandardTranslator
    from aow4mm.ui.desktop import Window
    from aow4mm.manager import Manager, ROOT, load, save
    from aow4mm.ui.folders import FolderDialog
    from aow4mm.locations import FolderError

    app = QApplication(sys.argv)
    # Frozen Linux (AppImage) data lives under XDG; source runs and the
    # Windows portable build keep data/ beside the app.
    data = ui_support.prepare_data_dir(root, frozen)
    try:
        settings = load(data / "settings.json", {})
    except (OSError, ValueError, RecursionError):
        settings = {}  # Manager recovers the file and surfaces the warning.
    if not isinstance(settings, dict):
        settings = {}
    language = LanguageMenu(root, settings.get("language"), data)
    translator = StandardTranslator(app)
    app.installTranslator(translator)
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(ROOT / "ui/crest.svg")))
    if "--smoke-test" in sys.argv:
        return smoke_test(app, root, ROOT, language)
    lock = QLockFile(str(data / "desktop.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        QMessageBox.information(None, tr("app.short_name"), tr("app.locked"))
        return 1
    while True:
        try:
            manager = Manager()
            break
        except FolderError as exc:
            picker = FolderDialog(data, message=str(exc))
            if not picker.exec():
                return 0
            save(data / "folders.json", picker.manual)
    window = Window(manager, language)
    window.check_playlists()
    window.show()
    return app.exec()


def smoke_test(app, root, resources, language):
    """Exercise the packaged runtime and native controls without touching game data."""
    from tempfile import TemporaryDirectory
    from aow4mm.ui.desktop import Window
    from aow4mm.manager import Manager, HOME
    with TemporaryDirectory() as scratch:
        base = Path(scratch)
        doc = base / "Age of Wonders 4"
        (doc / "mods").mkdir(parents=True)
        workshop = base / "workshop/content/1669000"
        (workshop / "123").mkdir(parents=True)
        (workshop / "123/Smoke.acp").write_bytes(b"TEST.RPK\0")
        manager = Manager(base / "data", doc, base / "game", workshop)
        window = Window(manager, language)
        window.check_playlists()
        window.show()
        app.processEvents()
        ok = (root == HOME and (resources / "ui/crest.svg").is_file()
              and window.language.actions()[0].data() == "en" and window.menu_button.isVisible()
              and window.windowTitle() == language.catalogs[language.code].get("app.title", tr("app.title"))
              and not app.windowIcon().pixmap(32, 32).isNull()
              and window.left.topLevelItemCount() == 1 and not window.grab().isNull())
        window.close()
        return 0 if ok else 1


def report(kind, value, tb):
    text = "".join(traceback.format_exception(kind, value, tb))
    if sys.stderr:
        print(text, file=sys.stderr)
    if "--smoke-test" in sys.argv:
        return
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, tr("app.short_name"), 16)
        return
    # Linux: a .desktop/AppImage launch has no visible stderr, so keep a
    # log in the data directory and show a dialog when Qt is up.
    try:
        root = Path(sys.executable if getattr(sys, "frozen", False)
                    else __file__).resolve().parent
        data = ui_support.prepare_data_dir(root, getattr(sys, "frozen", False))
        with open(data / "crash.log", "a", encoding="utf-8") as log:
            log.write(text + "\n")
    except OSError:
        pass
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        if QApplication.instance() is not None:
            QMessageBox.critical(None, tr("app.short_name"), text)
    except Exception:
        pass


if __name__ == "__main__":
    sys.excepthook = report
    sys.exit(main())

