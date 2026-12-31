"""Exercise the native controls with an isolated, offscreen QApplication."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aow4mm.manager import Manager

os.environ["QT_QPA_PLATFORM"] = "offscreen"
try:
    from PySide6.QtCore import QPoint, Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QComboBox, QMessageBox, QSpinBox
    from aow4mm.ui.desktop import Window
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    QApplication = None


@unittest.skipIf(QApplication is None, "Use the project .venv for native controls")
class NativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        ws = root/"workshop/content/1669000"
        for key in ["1", "2", "3", "4"]:
            folder = ws / key
            folder.mkdir(parents=True)
            (folder/"test.acp").write_bytes(b"TEST.RPK\0")
        (root/"mods").mkdir()
        self.paths = (root/"data",root,root/"game",ws)
        manager = Manager(*self.paths)
        manager.act(dict(op="order",rev=manager.rev,ids=["2","3"]))
        manager.cache = {"patches":[dict(title=str(i), date=i) for i in range(10,15)]}
        for key,m in manager.lib.mods.items():
            m["updated"] = int(key)+9
        self.w = Window(manager)
        self.w.resize(1200,750)
        self.w.show()
        self.app.processEvents()
        self.addCleanup(self.w.close)

    def click(self,tree,row,offset):
        y = tree.visualItemRect(tree.topLevelItem(row)).center().y()
        QTest.mouseClick(tree.viewport(),Qt.LeftButton,Qt.NoModifier,QPoint(tree.viewport().width()-offset,y))
        self.app.processEvents()

    def test_custom_translation_keeps_sort_and_grid_state(self):
        from aow4mm import i18n
        from aow4mm.ui.widgets import StandardTranslator
        from PySide6.QtWidgets import QDialogButtonBox

        data = self.paths[0]
        translation = data / "translation.json"
        translation.write_text('{"sort.updated":"Date", "test.next":"Suivant", "qt.save":"Enregistrer",'
                               '"playlist.default":"Nouvelle liste", "app.title":"Gestionnaire"}', "utf-8")
        self.enterContext(patch.object(i18n, "_strings", i18n.ENGLISH))
        i18n.load_translation(translation)
        translator = StandardTranslator()
        self.app.installTranslator(translator)
        self.addCleanup(self.app.removeTranslator, translator)
        box = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.assertEqual(box.button(QDialogButtonBox.Save).text(), "Enregistrer")
        self.assertEqual(box.button(QDialogButtonBox.Cancel).text(), "Cancel")
        w = Window(self.w.manager)
        self.addCleanup(w.close)
        self.assertEqual(w.windowTitle(), "Gestionnaire")
        self.assertEqual(w.playlist.currentText(), "My playlist")
        w.playlist_sort.setCurrentText("Date")
        self.assertEqual(w.right.topLevelItem(0).text(0), w.mods["3"]["name"])
        self.assertEqual(w.ids, ["2", "3"])
        w.tabs.setCurrentIndex(1)
        w.grid_choose("2", True)
        self.assertEqual(w.grid.status["2"], "Next")
        self.assertIn("Suivant", w.grid.item(0).toolTip())

    def test_language_picker_discovers_files_and_switches_in_place(self):
        from aow4mm import i18n
        self.enterContext(patch.object(i18n, "_strings", i18n.ENGLISH))
        self.addCleanup(self.app.setApplicationName, self.app.applicationName())
        w = self.w
        def names():
            return [a.text() for a in w.language.actions()]
        def pick(name):
            next(a for a in w.language.actions() if a.text() == name).trigger()
        def checked():
            return [a.text() for a in w.language.actions() if a.isChecked()]
        self.assertEqual(names(), ["English"])
        self.assertEqual(checked(), ["English"])
        w.query.setText("3")
        w.playlist_sort.setCurrentText("Last updated")
        w.tabs.setCurrentIndex(1)
        w.grid_choose("2", True)
        folder = self.paths[0].parent / "locales"
        folder.mkdir()
        file = folder / "fr.json"
        file.write_text('{"language.name":"Français", "tabs.grid":"Grille", "sort.updated":"Date",'
                        '"test.next":"Suivant", "steam.sync":"Actualiser", "library.search":"Chercher",'
                        '"library.subscriptions_unavailable":"Hors ligne"}', "utf-8")
        w.language.aboutToShow.emit()
        self.assertEqual(names(), ["English", "Français"])
        pick("Français")
        self.assertEqual(w.language.code, "fr")
        reopened = Window(Manager(*self.paths))
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.language.code, "fr")
        self.assertEqual(reopened.sync.text(), "Actualiser")
        self.assertEqual(w.sync.text(), "Actualiser")
        self.assertEqual(w.query.placeholderText(), "Chercher")
        self.assertEqual(w.query.text(), "3")
        self.assertEqual(w.playlist_sort.currentText(), "Date")
        self.assertEqual(w.ids, ["2", "3"])
        self.assertEqual(w.tabs.currentIndex(), 1)
        self.assertEqual(w.tabs.tabText(1), "Grille")
        self.assertEqual(w.draft, {"2"})
        self.assertIn("Suivant", w.grid.item(0).toolTip())
        self.assertIn("Hors ligne", w.data["warnings"])
        pick("English")
        self.assertEqual(w.sync.text(), "Check for updates")
        self.assertEqual(Manager(*self.paths).prefs["language"], "en")
        pick("Français")
        file.unlink()
        w.language.aboutToShow.emit()
        self.assertEqual(checked(), ["English"])
        self.assertEqual(w.sync.text(), "Check for updates")

    def test_folder_dialog(self):
        from aow4mm.ui.folders import FolderDialog
        data, doc, game, workshop = self.paths
        (doc / "content_load.json").write_text("{}")
        game.mkdir()
        (game / "AOW4.exe").touch()
        with patch("aow4mm.locations.discover", return_value=(doc, game, workshop)):
            dialog = FolderDialog(data,self.w)
            self.assertTrue(dialog.save_button.isEnabled())
            dialog.fields["documents"].setText(str(game))
            self.assertFalse(dialog.save_button.isEnabled())
            with patch("aow4mm.ui.folders.QFileDialog.getExistingDirectory",return_value=str(doc)):
                dialog.browse("documents")
            self.assertTrue(dialog.save_button.isEnabled())
            self.assertEqual(dialog.manual,{"documents":str(doc)})
            dialog.reset()
            self.assertEqual(dialog.manual,{})
            self.assertTrue(dialog.save_button.isEnabled())
            dialog.reject()

    def test_native_controls(self):
        w = self.w
        self.assertEqual(w.left.topLevelItemCount(),4)
        w.hide.click()
        self.assertEqual(w.left.topLevelItemCount(),2)
        self.click(w.right,0,65)
        self.assertEqual(w.ids,["2","3"])
        self.assertEqual(w.data["enabled"],["3"])
        self.assertEqual(w.left.topLevelItemCount(),2)
        w.scope.setCurrentIndex(2)
        self.assertEqual(w.right.topLevelItemCount(),1)
        self.click(w.right,0,24)
        self.assertEqual(w.ids,["3"])
        self.assertEqual(w.left.topLevelItemCount(),3)
        self.click(w.left,0,24)
        self.assertEqual(w.ids,["3","1"])
        w.dark.trigger()
        self.assertTrue(w.manager.prefs["dark"])
        saved = Manager(*self.paths)
        self.assertTrue(saved.prefs["hide"])
        self.assertTrue(saved.prefs["dark"])
        self.assertEqual(saved.enabled(),["3","1"])

    def test_clone_menu_and_rpk_filter(self):
        w = self.w
        (self.paths[1]/"content_load.json").write_text("{}")
        menu = w.menu("2")
        with patch.object(w, "refresh") as refresh:
            next(a for a in menu.actions() if a.text()=="Make editable copy").trigger()
            refresh.assert_called_once_with("clone",("2","test.acp"))
        self.assertFalse(any(a.text()=="Make editable copy" for a in w.menu("local:test").actions()))
        w.mods["2"]["stale"] = ["TEST.RPK"]
        w.shown.setCurrentText("May be outdated")
        w.scope.setCurrentText("May be outdated")
        self.assertEqual(w.left.topLevelItemCount(),1)
        self.assertEqual(w.right.topLevelItemCount(),1)
        self.assertEqual(w.manager.enabled(),["2","3"])

    def test_workshop_menu_opens_steam_client(self):
        key = "3469068865"
        menu = self.w.menu(key)
        item = next(a for a in menu.actions() if a.text() == "Open in Steam Workshop")
        with patch("aow4mm.ui.desktop.QDesktopServices.openUrl", return_value=True) as opened:
            item.trigger()
            opened.assert_called_once()
            self.assertEqual(opened.call_args.args[0].toString(), "steam://url/CommunityFilePage/3469068865")
        with patch("aow4mm.ui.desktop.QDesktopServices.openUrl", return_value=False) as opened, patch.object(self.w, "error") as error:
            item.trigger()
            # steam:// handler missing: https fallback is tried before erroring.
            self.assertEqual([c.args[0].toString() for c in opened.call_args_list],
                             ["steam://url/CommunityFilePage/3469068865",
                              "https://steamcommunity.com/sharedfiles/filedetails/?id=3469068865"])
            error.assert_called_once()
        self.assertFalse(any("Workshop" in a.text() for a in self.w.menu("local:test").actions()))

    def test_latest_and_pinned_cutoffs(self):
        w = self.w
        patches = [dict(title="Manta 1.2 Update", date=12), dict(title="Manta Update 1.1", date=11),
                   dict(title="Minor Patch", date=18)]
        w.manager.cache["patches"] = patches
        w.render()
        w.shown.setCurrentText("Recently updated")
        self.assertEqual(w.left.topLevelItemCount(), 1)
        self.assertIn("After Manta 1.2", w.cutoff.text())
        self.assertEqual(w.mods["3"]["behind"], 1)
        patches.append(dict(title="Manta 1.3 Update", date=13))
        w.render()
        self.assertEqual(w.left.topLevelItemCount(), 0)
        def pin():
            dialog = QApplication.activeModalWidget()
            dialog.findChild(QComboBox, "versionPicker").setCurrentIndex(3)
            dialog.accept()
        QTimer.singleShot(0, pin)
        w.edit_cutoff()
        self.assertEqual(w.left.topLevelItemCount(), 2)
        self.assertEqual(Manager(*self.paths).prefs["version"], dict(label="Manta 1.1", date=11))
        patches.clear()
        w.render()
        self.assertEqual(w.left.topLevelItemCount(), 2)
        self.assertIn("Manta 1.1", w.cutoff.text())
        def automatic():
            dialog = QApplication.activeModalWidget()
            dialog.findChild(QComboBox, "versionPicker").setCurrentIndex(0)
            dialog.accept()
        QTimer.singleShot(0, automatic)
        w.edit_cutoff()
        self.assertEqual(w.left.topLevelItemCount(), 0)
        self.assertIn("Check for updates", w.cutoff.toolTip())
        self.assertEqual(Manager(*self.paths).prefs["version"], "latest")

    def test_secondary_controls_live_in_the_menu(self):
        w = self.w
        actions = w.menu_button.menu().actions()
        for action in (w.test_action, w.sync, w.dark, w.language.menuAction()):
            self.assertIn(action, actions)
        self.assertFalse(w.tabs.tabBar().isVisible())
        next(a for a in actions if a.text() == "Test grid").trigger()
        self.assertEqual(w.tabs.currentIndex(), 1)
        self.assertTrue(w.tabs.tabBar().isVisible())
        w.tabs.setCurrentIndex(0)
        self.assertFalse(w.tabs.tabBar().isVisible())
        with patch.object(w.manager, "launch"):
            w.act("start")
            self.assertTrue(w.tabs.tabBar().isVisible())
            self.assertFalse(w.test_action.isEnabled())
            w.act("stop")
        self.assertFalse(w.tabs.tabBar().isVisible())
        self.assertTrue(w.test_action.isEnabled())

    def test_every_menu_item_explains_itself(self):
        w = self.w
        def check(menu):
            self.assertTrue(menu.toolTipsVisible())
            items = [a for a in menu.actions() if not a.isSeparator()]
            self.assertGreater(len(items), 5)
            for action in items:
                # Qt falls back to the label when no tooltip is set.
                self.assertGreater(len(action.toolTip()), len(action.text()), action.text())
        check(w.menu_button.menu())
        check(w.playlist_menu())
        self.assertTrue(w.menu_button.toolTip())
        self.assertTrue(w.manage.toolTip())

    def test_delete_playlist_from_menu(self):
        w = self.w
        w.act("new", name="Second")
        with patch.object(w, "confirm", return_value=True):
            next(a for a in w.playlist_menu().actions() if a.text().startswith("Delete")).trigger()
        self.assertEqual(list(w.data["lists"]), ["My playlist"])

    def test_conflicts_show_the_winner(self):
        from PySide6.QtWidgets import QTreeWidget
        w = self.w
        for key in ("2", "3"):
            w.manager.lib.mods[key]["hooks"] = {"Pack.rpk": ["abc"]}
        w.render()
        self.assertEqual((w.conflict_tip("2"), w.conflict_tip("3")),
                         (f"Overridden by: {w.mod('3')['name']}", f"Overrides: {w.mod('2')['name']}"))
        shown = []
        def read(dialog):
            tree = dialog.findChild(QTreeWidget)
            item = tree.topLevelItem(0).child(0)
            shown.append([item.text(1), item.text(2)])
            item.setExpanded(True)
            shown.append(item.child(0).text(0))
        with patch("aow4mm.ui.desktop.QDialog.exec", read):
            w.show_conflicts()
        two, three = w.mod("2")["name"], w.mod("3")["name"]
        self.assertEqual(shown, [[three, two], f"Compared with {two}"])
        w.act("order", ids=["3", "2"])
        self.assertTrue(w.conflict_tip("2").startswith("Overrides"))
        w.act("toggle", key="3")
        self.assertEqual(w.conflict_tip("2"), "")
        self.assertTrue(w.overlaps.isHidden())

    def test_details_list_content_and_conflicts(self):
        from aow4mm.ui.details_dialog import DetailsDialog
        w = self.w
        w.mods["2"]["hooks"] = {"UNITS_CULTURE.RPK": ["A", "B"], "OTHER.RPK": []}
        w.mods["3"]["hooks"] = {"UNITS_CULTURE.RPK": ["B"]}
        w.data["names"] = {"UNITS_CULTURE.RPK": {"A": "Archer", "B": "Bannerman"}}
        dialog = DetailsDialog(w, "2")
        self.addCleanup(dialog.deleteLater)
        node = dialog.tree.topLevelItem(0)
        self.assertEqual(node.text(0), "Units Culture   ·   2")
        self.assertEqual([(node.child(i).text(0), node.child(i).text(1)) for i in range(2)],
                         [("Bannerman", f"Overridden by: {w.mod('3')['name']}"), ("Archer", "")])
        self.assertIn("wins 0 and is overridden on 1", dialog.summary.text())
        hidden = lambda: [node.child(0).isHidden(), node.child(1).isHidden(), dialog.tree.topLevelItem(1).isHidden()]
        dialog.only.setChecked(True)
        self.assertEqual(hidden(), [False, True, True])
        dialog.only.setChecked(False)
        dialog.find.setText("archer")
        self.assertEqual(hidden(), [True, False, True])
        dialog.find.clear()
        self.assertEqual(hidden(), [False, False, False])
        with patch.object(w.content(), "added", return_value=({"Units": ["Dragon", ""]}, ["Bad.rpk"])):
            new = DetailsDialog(w, "2")
        self.addCleanup(new.deleteLater)
        group = new.tree.topLevelItem(new.tree.topLevelItemCount() - 1)
        self.assertEqual((group.text(0), group.isExpanded()), ("New content   ·   2", False))
        self.assertEqual([group.child(i).text(0) for i in range(3)], ["Bad.rpk could not be read", "Dragon", "Unnamed"])
        w.mods["4"]["hooks"] = {"UNITS_CULTURE.RPK": ["A"]}
        other = DetailsDialog(w, "4")
        self.addCleanup(other.deleteLater)
        self.assertTrue(other.tree.topLevelItem(0).child(0).text(1).startswith("Also changed by"))
        self.assertIn("Does not change existing game content", DetailsDialog(w, "1").summary.text())

    def test_empty_playlist_offers_all_mods(self):
        w = self.w
        self.assertTrue(w.empty.isHidden())
        w.find.setText("nothing like this")
        self.assertEqual((w.empty_text.text(), w.add_all.isHidden()), ("No mods match.", True))
        w.find.clear()
        w.act("order", ids=[])
        self.assertIn("This playlist is empty", w.empty_text.text())
        self.assertTrue(w.right.isHidden())
        w.add_all.click()
        self.assertEqual(sorted(w.ids), ["1", "2", "3", "4"])
        self.assertTrue(w.empty.isHidden())

    def test_update_check_reports_the_result(self):
        w = self.w
        def report(cache):
            w.manager.cache = cache
            w.render()
            with patch("aow4mm.ui.desktop.QMessageBox.information") as shown:
                w.report_updates()
            return shown.call_args.args[2]
        self.assertEqual(report({}), "All mods are up to date.")
        newer = dict(items={"2": dict(title="Better Units", updated=99)})
        self.assertIn("• Better Units", report(newer))
        failed = report(dict(warnings=[["steam.news_error", {"error": "URLError"}]]))
        self.assertIn("not complete", failed)
        self.assertNotIn("up to date", failed)

    def test_launch_asks_about_waiting_updates(self):
        w = self.w
        for waiting, answer, launched in (([], None, True), (["2"], False, False), (["2"], True, True)):
            with patch.object(w.manager, "waiting_updates", return_value=waiting), \
                    patch.object(w, "confirm", return_value=answer) as confirm, patch.object(w, "act") as act:
                w.launch_game()
            self.assertEqual((confirm.called, act.called), (bool(waiting), launched))
        self.assertIn(w.mod("2")["name"], confirm.call_args.args[1])

    def test_only_outdated_mods_say_what_to_do(self):
        w = self.w
        tree = w.right
        w.mods["2"]["changed"] = {"Pack.rpk": ["A", "B"]}
        tips = []
        for row in range(2):
            pos = tree.visualItemRect(tree.topLevelItem(row)).center()
            QTest.mouseMove(tree.viewport(), pos)
            self.app.processEvents()
            tips.append(tree.topLevelItem(row).toolTip(0))
        self.assertIn("changed 2 entries this mod edits", tips[0])
        self.assertIn("If it breaks, update or disable this mod first", tips[0])
        self.assertNotIn("If it breaks", tips[1])

    def test_patch_history_groups_and_links(self):
        from aow4mm.ui.patch_dialog import PatchDialog
        patches = [dict(title="Manta 1.1 Update", date=30, gid="77"),
                   dict(title="The Silver Seas and Manta Update Out Now!", date=20),
                   dict(title="Minor Patch - 26/5/2023", date=10)]
        dialog = PatchDialog(patches, [dict(updated=15), dict(updated=25), dict(name="undated")], self.w)
        self.addCleanup(dialog.deleteLater)
        tree = dialog.tree
        self.assertEqual([tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())],
                         ["Manta   ·   The Silver Seas", "Other updates"])
        manta = tree.topLevelItem(0)
        self.assertEqual([[manta.child(i).text(c) for c in (0, 1, 3)] for i in range(2)],
                         [["1.1", "Update", "2 of 2"], ["Initial release", "Major update", "1 of 2"]])
        self.assertFalse(dialog.notes.isEnabled())
        with patch("aow4mm.ui.patch_dialog.QDesktopServices.openUrl") as opened:
            for row in range(2):
                tree.setCurrentItem(manta.child(row))
                dialog.notes.click()
        self.assertEqual([c.args[0].toString() for c in opened.call_args_list],
                         ["https://store.steampowered.com/news/app/1669000/view/77",
                          "https://store.steampowered.com/news/app/1669000"])
        self.assertEqual(PatchDialog([], [], self.w).tree.topLevelItemCount(), 0)

    def test_rejected_language_keeps_the_current_one(self):
        w = self.w
        w.language.catalogs["fr"] = {}
        with patch.object(w.manager, "settings", side_effect=ValueError), patch.object(w, "error") as error:
            w.change_language("fr")
        error.assert_called_once()
        self.assertEqual(w.language.code, "en")

    def test_launch_options_dialog(self):
        from aow4mm.ui.launch_dialog import LaunchDialog
        w = self.w
        dialog = LaunchDialog(w.prefs, w)
        self.addCleanup(dialog.deleteLater)
        screen = w.screen().size()
        self.assertEqual((dialog.width_box.value(), dialog.height_box.value()),
                         (screen.width(), screen.height()))
        self.assertFalse(dialog.scaling.isEnabled())
        dialog.gamescope.setChecked(True)
        self.assertTrue(dialog.scaling.isEnabled())
        dialog.width_box.setValue(2560)
        dialog.height_box.setValue(1440)
        self.assertIn("1706 × 960", dialog.render_note.text())
        dialog.filter.setCurrentIndex(dialog.filter.findData("linear"))
        self.assertFalse(dialog.sharpness.isEnabled())
        dialog.args.setText("--foo 'bar")
        self.assertFalse(dialog.save_button.isEnabled())
        dialog.args.setText("--force-grab-cursor")
        self.assertTrue(dialog.save_button.isEnabled())
        dialog.backend.setCurrentIndex(dialog.backend.findData("applaunch"))
        self.assertFalse(dialog.gamescope.isEnabled())
        w.manager.settings(**dialog.values())
        saved = Manager(*self.paths)
        self.assertEqual(saved.prefs["gamescope_width"], 2560)
        self.assertEqual(saved.prefs["gamescope_args"], "--force-grab-cursor")
        self.assertEqual(saved.session.options["gamescope_filter"], "linear")

    def test_threshold_and_menu(self):
        w = self.w
        def threshold():
            dialog = QApplication.activeModalWidget()
            dialog.findChild(QComboBox).setCurrentIndex(0)
            dialog.findChild(QSpinBox).setValue(3)
            dialog.accept()
        QTimer.singleShot(0,threshold)
        w.edit_cutoff()
        w.shown.setCurrentText("Recently updated")
        self.assertEqual(w.left.topLevelItemCount(),3)
        self.assertIn("≤ 3 updates old", w.cutoff.text())
        menu = w.menu("2")
        with patch.object(w.manager,"open_folder") as opened:
            menu.actions()[0].trigger()
            opened.assert_called_once_with("2")
        next(a for a in menu.actions() if a.text()=="Disable mod").trigger()
        self.assertEqual(w.data["enabled"],["3"])
        self.assertEqual(w.groups,[])
        def by_date():
            dialog = QApplication.activeModalWidget()
            dialog.findChild(QComboBox).setCurrentIndex(1)
            dialog.accept()
        QTimer.singleShot(0,by_date)
        w.edit_cutoff()
        self.assertEqual(w.left.topLevelItemCount(),0)
        self.assertTrue(Manager(*self.paths).prefs["cutoff"])
        self.assertIn("After ", w.cutoff.text())

    def test_grouping_and_dialogs(self):
        w = self.w
        w.group.click()
        self.assertEqual(w.left.topLevelItemCount(),1)
        self.assertEqual(w.left.topLevelItem(0).childCount(),4)
        for display in (w.folders,w.patch_history,w.show_conflicts,lambda:w.details("2")):
            QTimer.singleShot(0,lambda:QApplication.activeModalWidget().reject())
            display()

    def test_name_only_in_both_panes(self):
        w = self.w
        w.mods["2"].update(name="Ice Age", description="Hidden", uploader="Hidden",
                           author="Hidden", hooks={"HIDDEN.RPK":[]})
        for search,tree in [(w.query,w.left),(w.find,w.right)]:
            search.setText("HIDDEN")
            self.assertEqual(tree.topLevelItemCount(),0)
            search.setText("age")
            self.assertEqual(tree.topLevelItemCount(),1)
            search.setText("2")
            self.assertEqual(tree.topLevelItemCount(),0)

    def test_required_mod_prompt(self):
        w = self.w
        w.manager.lib.mods["4"]["deps"] = ["1","2"]
        w.mod_action("toggle","2")
        with patch.object(w,"confirm",return_value=False) as prompt:
            w.mod_action("add","4")
            prompt.assert_called_once()
            self.assertEqual(w.data["enabled"],["3"])
            self.assertEqual(w.ids,["2","3"])
        with patch.object(w,"confirm",return_value=True):
            w.mod_action("add","4")
        self.assertEqual(set(w.data["enabled"]),set("1234"))
        w.mod_action("toggle","2")
        self.assertEqual(w.off,{"2","4"})

    def test_binary_mode_selection(self):
        w = self.w
        defaults = []
        def choose(cumulative):
            prompt = QApplication.activeModalWidget()
            defaults.append(prompt.checkBox().isChecked())
            prompt.checkBox().setChecked(cumulative)
            prompt.button(QMessageBox.Yes).click()

        with patch.object(w.manager, "launch") as launch:
            QTimer.singleShot(0, lambda:choose(True))
            w.test_action.trigger()
            launch.assert_called_with(["2"], trial=True)
            w.trial_actions["pass"].click()
            launch.assert_called_with(["2","3"], trial=True)
            self.assertIn("1 kept + 1 new", w.question.text())
            with patch.object(w, "info") as info:
                w.history()
                details = info.call_args.args[1]
                self.assertIn("Kept enabled", details)
                self.assertNotIn("Restored requirements", details)
            w.trial_actions["fail"].click()
            self.assertIn("working group", w.question.text())
            w.trial_actions["stop"].click()
            QTimer.singleShot(0, lambda:choose(False))
            w.test_action.trigger()
            w.trial_actions["pass"].click()
            launch.assert_called_with(["3"], trial=True)
            self.assertEqual(defaults, [False, False])

    def test_grid_manual_selection(self):
        w = self.w
        w.act("order", ids=list("2341"))
        w.act("toggle", key="3")
        w.tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(w.grid.count(), 4)
        self.assertEqual(w.grid.status, {})
        self.assertIn("Disabled", w.grid.item(1).toolTip())
        def click(row, button=Qt.LeftButton):
            point = w.grid.visualItemRect(w.grid.item(row)).center()
            QTest.mouseClick(w.grid.viewport(), button, Qt.NoModifier, point)
            self.app.processEvents()

        with patch.object(w.manager, "launch") as launch:
            click(1)
            click(0)
            click(2)
            click(0, Qt.RightButton)
            self.assertEqual(w.grid.status, {"3":"Next","4":"Next"})
            w.grid_launch.click()
            launch.assert_called_once_with(["3","4"], trial=True)
            w.trial_actions["fail"].click()
            self.assertEqual(w.grid.status, {"3":"Failed","4":"Failed"})
            click(1)
            w.grid_launch.click()
            launch.assert_called_with(["3"], trial=True)
            w.trial_actions["pass"].click()
            self.assertEqual(w.grid.status, {"3":"Worked","4":"Failed"})
            self.assertEqual(w.data["enabled"], list("241"))
            w.grid_enabled.click()
            self.assertEqual(w.draft, set("241"))
            w.grid_clear.click()
            self.assertFalse(w.grid_launch.isEnabled())
            w.trial_actions["stop"].click()
            self.assertEqual(w.grid.status, {})

    def test_grid_binary_pause_and_review(self):
        w = self.w
        w.act("order", ids=list("1234"))
        w.tabs.setCurrentIndex(1)
        with patch.object(w.manager, "launch") as launch:
            w.act("start", cumulative=True)
            self.assertEqual(w.grid.status, {"1":"Next","2":"Next"})
            w.trial_actions["pause"].click()
            self.assertTrue(w.launch.isEnabled())
            self.assertFalse(w.grid.isEnabled())
            self.assertTrue(w.trial_actions["pass"].isHidden())
            w.continue_game.click()
            w.launch.click()
            launch.assert_called_with(list("1234"), continue_game=True)
            w.trial_actions["resume"].click()
            self.assertFalse(w.launch.isEnabled())
            w.trial_actions["pass"].click()
            self.assertEqual(launch.call_count, 2)
            self.assertEqual(w.grid.status, {"1":"Worked","2":"Worked","3":"Next"})
            w.grid_choose("3", False)
            w.grid_choose("4", True)
            self.assertTrue(w.trial_actions["trial"].isHidden())
            w.grid_launch.click()
            launch.assert_called_with(list("124"), trial=True, continue_game=True)
            w.trial_actions["fail"].click()
            self.assertEqual(w.grid.status["4"], "Failed")
            w.trial_actions["trial"].click()
            launch.assert_called_with(list("123"), trial=True, continue_game=True)
            w.trial_actions["fail"].click()
            self.assertEqual(w.grid.status["3"], "Failed")

    def test_playlist_sort_is_visual_only(self):
        w = self.w
        ids = ["2","3","1","4"]
        w.act("order",ids=ids.copy())
        w.mods["2"].update(name="Zulu",uploader="Ada")
        w.mods["3"].update(name="Beta",uploader="Xander")
        w.mods["1"].update(name="Alpha",uploader="Eva")
        w.mods["4"].update(name="Gamma",uploader="Bo")
        before = w.manager.file.read_bytes()
        def visible():
            return [w.right.topLevelItem(i).data(0,Qt.UserRole) for i in range(w.right.topLevelItemCount())]
        for mode,expected in [("Name","1342"),("Last updated","4321"),("Uploader","2413")]:
            w.playlist_sort.setCurrentText(mode)
            self.assertEqual(visible(),list(expected))
            self.assertEqual(w.positions,{key:i for i,key in enumerate(ids,1)})
            self.assertFalse(w.right.dragEnabled())
            w.move_mod("2",3)
            self.assertEqual(w.manager.enabled(),ids)
            self.assertEqual(w.manager.file.read_bytes(),before)
        w.find.setText("a")
        self.assertEqual(visible(),list("413"))
        w.find.clear()
        w.playlist_sort.setCurrentIndex(0)
        self.assertEqual(visible(),ids)
        self.assertTrue(w.right.dragEnabled())
        w.playlist_sort.setCurrentText("Last updated")
        with patch.object(w.manager,"launch") as launch:
            w.act("launch")
            launch.assert_called_once_with(ids)
            w.act("start")
            launch.assert_called_with(ids[:2], trial=True)
            w.act("pass")
            launch.assert_called_with(ids[2:], trial=True)
            w.act("stop")

    def test_sorted_actions_use_mod_identity(self):
        w = self.w
        w.playlist_sort.setCurrentText("Last updated")
        self.click(w.right,0,65)
        self.assertEqual(w.off,{"3"})
        self.assertEqual(w.ids,["2","3"])
        w.scope.setCurrentIndex(2)
        self.click(w.right,0,24)
        self.assertEqual(w.ids,["2"])

