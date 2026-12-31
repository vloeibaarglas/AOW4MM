"""Native playlist editor. All changes to the game go through Manager."""
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
import sys

from PySide6.QtCore import QDate, QLocale, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDateEdit, QDialog, QDialogButtonBox,
                               QFrame, QInputDialog, QLineEdit, QMainWindow, QMenu, QMessageBox,
                               QSizePolicy, QSpinBox, QSplitter, QTabWidget, QTextBrowser, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from aow4mm.i18n import tr
from aow4mm.manager import (ROOT, EnableRequired, RefreshCancelled, conflicts, matches_update_filter, overrides, save,
                     test_statuses, trial_order, trial_parts)
from aow4mm.library import Library, suffix_paths
from aow4mm.ui.folders import FolderDialog
from aow4mm.ui.launch_dialog import LaunchDialog
from aow4mm.playsets import Diverged
from aow4mm.ui.patch_dialog import PatchDialog
from aow4mm.ui.playlist_dialog import PlaylistDialog
from aow4mm import steam
from aow4mm import ui_support
from aow4mm.ui.widgets import (TEST_COLORS, TEST_LABELS, LanguageMenu, ModGrid, ModList,
                     button, combo, label, line, stamp, theme, thumbnail)


class Refresh(QThread):
    """Keep Steam requests and filesystem scans off the event loop.

    Inputs are snapshotted on the UI thread; the result is installed by
    Window.refreshed() on the UI thread. Cancellation is cooperative: the
    scan, sync and clone loops check the manager's cancel flag between
    units of work, so a request already in flight finishes first.
    """
    ready = Signal(object)

    def __init__(self, manager, op, clone=None):
        super().__init__()
        self.manager = manager
        self.op = op
        self.clone = clone
        self.destination = None
        self.paths = manager.paths
        self.ids = list(manager.lib.mods)
        self.cache = deepcopy(manager.cache)

    def run(self):
        cancel = self.manager.check_refresh_cancel
        try:
            if self.op == "clone":
                result, self.destination = self.manager.clone_workshop(*self.clone, cancel=cancel)
            elif self.op == "sync":
                result = steam.refresh(self.ids, self.cache, cancel=cancel)
                cancel()
                save(self.manager.cachefile, result)
            else:
                result = Library(*self.paths, cancel=cancel)
        except Exception as exc:
            result = exc
        self.ready.emit(result)


def search(placeholder):
    field = QLineEdit()
    field.setPlaceholderText(placeholder)
    field.setClearButtonEnabled(True)
    return field


def contains(query, mod):
    return query in mod["name"].casefold()


SORT_KEYS = ("sort.name", "sort.updated", "sort.uploader")


def display_key(mod, mode):
    name = mod["name"].casefold()
    if mode == "sort.updated":
        return -(mod.get("updated") or 0), name
    if mode == "sort.uploader":
        return (mod.get("uploader") or tr("common.unknown")).casefold(), mod.get("creator") or "", name
    return name


class Window(QMainWindow):
    def __init__(self, manager, language=None):
        super().__init__()
        self.manager = manager
        self.prefs = manager.prefs
        self.worker = None
        self._close_pending = False
        self.pending_sync = False
        self.colors = theme(self.prefs["dark"])
        self.captions = []
        self.choices = []
        self.setMinimumSize(1050, 650)
        screen = self.screen().availableGeometry()
        self.resize(min(1440, int(screen.width()*.94)), min(940, int(screen.height()*.92)))
        body = QWidget()
        self.setCentralWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(0)
        banner = QFrame()
        banner.setObjectName("banner")
        banner.setFixedHeight(66)
        header = QVBoxLayout(banner)
        logo = label("")
        logo.setPixmap(QIcon(str(ROOT / "ui/crest.svg")).pixmap(40,40))
        self.language = language or LanguageMenu(manager.file.parent.parent, self.prefs.get("language"))
        self.language.chosen.connect(self.change_language)
        self.language.catalogChanged.connect(self.apply_language)
        self.menu_button = self.caption(button(""), "menu.button", "menu.button_tip")
        self.menu_button.setMenu(self.build_menu())
        line(header, logo, self.caption(label("", "brand"), "app.game"), self.caption(label("", "tag"), "app.tag"),
             None, self.menu_button, margin=13, gap=13)
        layout.addWidget(banner)
        main = QVBoxLayout()
        main.setContentsMargins(22,16,22,8)
        main.setSpacing(13)
        layout.addLayout(main,1)
        self.playlist = combo([])
        self.playlist.setObjectName("playlist")
        self.playlist.setMinimumWidth(180)
        self.playlist.setMaximumWidth(340)
        self.playlist.textActivated.connect(lambda name: self.act("select", name=name))
        self.manage = self.caption(button("", self.manage_menu), "playlist.manage", "playlist.manage_tip")
        self.continue_game = self.caption(QCheckBox(), "launch.continue_save", "launch.continue_tip")
        self.continue_game.toggled.connect(self.launch_label)
        self.launch = button("", lambda: self.act("launch"), "launch")
        line(main, self.caption(label("", "muted"), "playlist.label"), self.playlist, self.manage,
             None, self.continue_game, self.launch)
        self.trial = QFrame()
        self.trial.setObjectName("panel")
        trial = QVBoxLayout(self.trial)
        self.question = label("")
        self.question.setWordWrap(True)
        actions = [("pass", "test.worked"), ("fail", "test.failed"), ("trial", "test.retry"),
                   ("restore_now", "test.restore_now"),
                   ("pause", "test.pause"), ("resume", "test.resume"), ("stop", "test.stop")]
        self.trial_actions = {op: self.caption(button("", lambda op=op: self.act(op)), key)
                              for op, key in actions}
        line(trial, (self.question, 1), self.caption(button("", self.history), "test.details"),
             *self.trial_actions.values())
        main.addWidget(self.trial)
        self.split = QSplitter()
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(16)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.split, "")
        main.addWidget(self.tabs,1)
        self.left = ModList(self)
        self.right = ModList(self,True)
        self.left.action.connect(self.mod_action)
        self.right.action.connect(self.mod_action)
        self.right.currentItemChanged.connect(lambda *_: self.right.viewport().update())
        self.build_library()
        self.build_order()
        self.split.setSizes([690,640])
        self.draft = None
        self.build_grid()
        self.tabs.currentChanged.connect(self.show_grid)
        self.status = label(tr("status.local"),"muted")
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.patch_link = button("",self.patch_history,"ghost")
        self.cancel_button = self.caption(button("", self.cancel_worker, "ghost"), "common.cancel")
        self.cancel_button.setVisible(False)
        line(main, self.patch_link, (self.status,1), self.cancel_button)
        self.status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.translate_controls()
        self.render()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1400)

    def build_menu(self):
        """Everything that is not needed to edit a playlist and play it."""
        menu = QMenu(self)
        menu.setToolTipsVisible(True)

        def add(key, run, tip=None):
            action = self.caption(menu.addAction(""), key, tip)
            action.triggered.connect(lambda checked=False: run())
            return action
        self.test_action = add("test.start", self.start_test, "menu.test_tip")
        add("tabs.grid", lambda: self.tabs.setCurrentIndex(1), "menu.grid_tip")
        menu.addSeparator()
        self.sync = add("steam.sync", lambda: self.refresh("sync"), "menu.sync_tip")
        if sys.platform.startswith("linux"):
            self.options = add("menu.options", self.launch_options, "menu.options_tip")
        add("folders.button", self.folders, "menu.folders_tip")
        add("sources.button", self.sources, "menu.sources_tip")
        menu.addSeparator()
        self.dark = add("theme.dark", self.toggle_theme, "menu.dark_tip")
        self.dark.setCheckable(True)
        self.dark.setChecked(self.prefs["dark"])
        menu.addMenu(self.language)
        return menu

    def caption(self, widget, key, tip=None):
        self.captions.append((widget, key, tip))
        return widget

    def picker(self, keys):
        widget = combo([])
        for key in keys:
            widget.addItem("", key)
        self.choices.append(widget)
        return widget

    def translate_controls(self):
        self.setWindowTitle(tr("app.title"))
        self.language.setTitle(tr("language.label"))
        self.language.menuAction().setToolTip(tr("language.tip", folder=self.language.root / "locales"))
        self.tabs.setTabText(0, tr("tabs.lists"))
        self.tabs.setTabText(1, tr("tabs.grid"))
        self.grid.setAccessibleName(tr("grid.accessible"))
        self.query.setPlaceholderText(tr("library.search"))
        self.find.setPlaceholderText(tr("playlist.search"))
        self.sort.setToolTip(tr("library.sort"))
        self.playlist_sort.setAccessibleName(tr("playlist.sort"))
        self.playlist_sort.setToolTip(tr("playlist.sort_tip"))
        for widget, key, tip in self.captions:
            widget.setText(tr(key))
            if tip:
                widget.setToolTip(tr(tip))
        for picker in self.choices:
            for i in range(picker.count()):
                picker.setItemText(i, tr(picker.itemData(i)))

    def change_language(self, code):
        try:
            self.manager.settings(language=code)
        except (ValueError, OSError) as exc:
            self.language.select(self.language.code)
            self.error(exc)
            return
        self.language.select(code)
        self.apply_language()

    def apply_language(self):
        self.language.apply()
        self.translate_controls()
        self.render()

    def launch_options(self):
        dialog = LaunchDialog(self.prefs, self)
        try:
            if dialog.exec():
                self.manager.settings(**dialog.values())
                self.prefs = self.manager.prefs
        except (ValueError, OSError) as exc:
            self.error(exc)
        finally:
            dialog.deleteLater()

    def launch_label(self):
        text = tr("launch.continue") if self.continue_game.isChecked() else tr("launch.game")
        self.launch.setText(tr("launch.running") if self.data["busy"] else text)

    def build_grid(self):
        panel = QFrame()
        panel.setObjectName("panel")
        self.tabs.addTab(panel, "")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 10, 14, 10)
        self.grid = ModGrid(self)
        self.grid.choose.connect(self.grid_choose)
        self.grid_count = label("", "count")
        self.grid_hint = label("", "muted")
        self.grid_hint.setWordWrap(True)
        self.grid_reset = self.caption(button("", lambda: self.grid_select(None)), "grid.reset", "grid.reset_tip")
        self.grid_clear = self.caption(button("", lambda: self.grid_select(set())), "grid.clear")
        self.grid_enabled = self.caption(button("", lambda: self.grid_select(set(self.data["enabled"]))), "grid.enabled")
        self.grid_launch = self.caption(button("", self.launch_selection, "launch"), "grid.launch")
        legend = []
        for name, color in TEST_COLORS.items():
            swatch = label("")
            swatch.setFixedSize(13, 13)
            swatch.setStyleSheet(f"background:{color};border-radius:2px")
            legend.extend([swatch, self.caption(label(""), TEST_LABELS[name])])
        line(layout, *legend, self.caption(label("", "muted"), "grid.untested"), None, self.grid_count,
             self.grid_enabled, self.grid_clear, self.grid_reset, self.grid_launch)
        line(layout, self.caption(label(""), "grid.instructions"), None, (self.grid_hint, 1))
        self.grid_hint.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(self.grid, 1)

    def grid_choose(self, key, include):
        if self.worker or (self.test and self.test.get("paused")):
            return
        if include and key in self.absent:
            self.grid_hint.setText(tr("grid.missing"))
            return
        kept, candidates = trial_parts(self.test)
        draft = set(kept + candidates) if self.draft is None else self.draft.copy()
        if include:
            draft.add(key)
        else:
            draft.discard(key)
        self.grid_select(draft)
        if not include and self.grid.status.get(key) == "Next":
            self.grid_hint.setText(tr("grid.dependency"))

    def grid_select(self, draft):
        self.draft = draft
        self.show_trial()
        self.show_grid()

    def launch_selection(self):
        self.act("manual", ids=[key for key in self.ids if key in self.draft])

    def show_grid(self):
        # The tabs only matter around a test; the menu opens the grid otherwise.
        self.tabs.tabBar().setVisible(bool(self.test) or self.tabs.currentIndex() == 1)
        if self.tabs.currentIndex() != 1:
            return
        t = self.test or {}
        kept, candidates = trial_parts(self.test)
        statuses = test_statuses(t)
        roots = set(kept + candidates) if self.draft is None else self.draft
        problem = ""
        try:
            actual = (t["actual"] if self.draft is None and t.get("launched") else
                      trial_order(self.mods, self.ids, [k for k in self.ids if k in roots]))
        except ValueError as exc:
            actual = list(roots)
            problem = str(exc)
        required = set(actual) - roots
        for key in actual:
            if self.draft is None and (key in kept or (key in required and statuses.get(key) == "Worked")):
                continue
            statuses[key] = "Next"
        self.grid.display(statuses, required)
        count = tr("grid.selected", count=len(roots))
        if required:
            count += tr("test.required", count=len(required))
        self.grid_count.setText(count)
        paused = t.get("paused")
        self.grid.setEnabled(not paused and not self.worker)
        self.grid_enabled.setEnabled(not paused and not self.worker and bool(self.data["enabled"]))
        self.grid_reset.setEnabled(not paused and not self.worker and self.draft is not None)
        self.grid_clear.setEnabled(not paused and not self.worker and bool(roots))
        self.grid_launch.setEnabled(bool(self.draft) and not (self.worker or paused or t.get("launched") or
                                    self.data["busy"] or problem or roots.intersection(self.absent)))
        if paused:
            hint = tr("grid.paused")
        elif roots.intersection(self.absent):
            hint = tr("grid.exclude_missing")
        elif problem:
            hint = tr("grid.unresolved")
        elif t.get("launched"):
            hint = tr("grid.report")
        elif self.draft is not None:
            hint = tr("grid.manual")
        elif candidates:
            hint = tr("grid.suggested")
        else:
            hint = tr("grid.dimmed")
        self.grid_hint.setText(hint)
        self.grid_hint.setToolTip(problem)

    def panel(self):
        frame = QFrame()
        frame.setObjectName("panel")
        panel = QVBoxLayout(frame)
        panel.setContentsMargins(0,13,0,6)
        panel.setSpacing(9)
        self.split.addWidget(frame)
        return panel

    def build_library(self):
        panel = self.panel()
        self.total = label("","count")
        self.scan = self.caption(button("", lambda: self.refresh("scan"), "ghost"), "library.rescan")
        self.group = self.caption(QCheckBox(), "library.group")
        self.group.toggled.connect(self.filter_library)
        line(panel, self.caption(label("", "title"), "library.title"), self.total, None, self.group, self.scan, margin=15)
        self.query = search("")
        self.query.textChanged.connect(self.filter_library)
        self.source = self.picker(("library.all_sources", "library.subscribed", "library.local", "library.workshop"))
        self.sort = self.picker(SORT_KEYS)
        for field in [self.source,self.sort]:
            field.currentIndexChanged.connect(self.filter_library)
        line(panel,(self.query,1),self.source,self.sort,margin=15)
        self.hide = self.caption(QCheckBox(), "library.hide", "library.hide_tip")
        self.hide.setChecked(self.prefs["hide"])
        self.hide.clicked.connect(self.hide_changed)
        self.rpk_filter = self.caption(QCheckBox(), "mod.newer_rpks", "library.newer_tip")
        self.rpk_filter.toggled.connect(self.filter_library)
        self.update_filter = self.caption(QCheckBox(), "updates.label", "updates.tip")
        self.update_filter.toggled.connect(self.filter_library)
        self.update_filter.toggled.connect(lambda: self.note())
        self.cutoff = button("", self.edit_cutoff, "ghost")
        self.cutoff.setIcon(QIcon(str(ROOT / "ui/down.svg")))
        self.cutoff.setLayoutDirection(Qt.RightToLeft)
        line(panel,self.hide,self.rpk_filter,None,self.update_filter,self.cutoff,margin=15,gap=8)
        panel.addWidget(self.left,1)

    def build_order(self):
        panel = self.panel()
        self.count = label("","count")
        self.overlaps = button("",self.show_conflicts,"warn")
        self.overlaps.setFixedHeight(30)
        line(panel, self.caption(label("", "title"), "playlist.order"), self.count, None, self.overlaps, margin=15)
        self.find = search("")
        self.find.textChanged.connect(self.filter_order)
        self.scope = self.picker(("playlist.all_mods", "mod.enabled", "mod.disabled", "mod.missing", "mod.newer_rpks"))
        self.scope.currentIndexChanged.connect(self.filter_order)
        self.playlist_sort = self.picker(("playlist.order", *SORT_KEYS))
        self.playlist_sort.currentIndexChanged.connect(self.filter_order)
        self.playlist_sort.currentIndexChanged.connect(lambda: self.right.scrollToTop())
        line(panel,(self.find,1),self.scope,self.playlist_sort,margin=15)
        self.hint = label("","muted")
        self.clear = self.caption(button("", self.clear_all, "ghost"), "playlist.clear_all")
        self.missing = button("",self.review_missing,"warn")
        line(panel,self.hint,None,self.missing,self.clear,margin=15)
        panel.addWidget(self.right,1)

    def mod(self,key):
        return self.mods.get(key) or dict(name=self.manager.lib.labels.get(key,key), missing=True, hooks={})

    def render(self):
        self.data = self.manager.view()
        d = self.data
        self.prefs = self.manager.prefs
        self.mods = d["mods"]
        self.versions = steam.versioned_updates(d["patches"])
        self.latest = self.versions[0] if self.versions else None
        self.test = d["test"]
        self.ids = d["lists"][d["current"]]
        grid_playlist = (d["current"], tuple(self.ids))
        if getattr(self, "grid_playlist", None) != grid_playlist:
            self.draft = None
        self.grid_playlist = grid_playlist
        self.positions = {key:i for i,key in enumerate(self.ids,1)}
        self.off = set(d["disabled"].get(d["current"],[]))
        self.groups = conflicts(self.mods,d["enabled"])
        self.beats, self.loses_to = overrides(self.groups)
        self.absent = [k for k in self.ids if self.mod(k).get("missing")]
        self.playlist.clear()
        self.playlist.addItems(list(d["lists"]))
        self.playlist.setCurrentText(d["current"])
        self.total.setToolTip(tr("library.known", count=len(self.mods)))
        self.count.setText(tr("playlist.count", enabled=len(d['enabled']), total=len(self.ids)))
        self.overlaps.setText(tr("conflicts.button", count=len(self.groups)))
        self.overlaps.setToolTip(tr("conflicts.tip"))
        self.missing.setVisible(bool(self.absent))
        self.missing.setText(tr("playlist.missing", count=len(self.absent)))
        refreshing = bool(self.worker)
        self.clear.setEnabled(bool(self.ids) and not self.test and not refreshing)
        for w in [self.playlist,self.manage]:
            w.setEnabled(not self.test and not refreshing)
        for w in [self.sync,self.scan,self.language,self.dark,self.continue_game]:
            w.setEnabled(not refreshing)
        self.cancel_button.setVisible(refreshing)
        self.cancel_button.setEnabled(refreshing and not self.manager.refresh_cancelled())
        self.launch_label()
        can_launch = not (refreshing or d["busy"] or set(self.absent)-self.off or (self.test and not self.test.get("paused")))
        self.launch.setEnabled(can_launch)
        self.launch.setToolTip(tr("launch.missing_tip") if set(self.absent)-self.off else tr("launch.tip"))
        self.test_action.setEnabled(can_launch and not self.test and bool(d["enabled"]))
        self.show_trial()
        self.show_grid()
        self.patch_link.setText(tr("patches.button", count=len(d['patches'])))
        self.note()
        self.filter_library()
        self.filter_order()

    def note(self, text=""):
        d = self.data
        if self.worker:
            text = {"sync":tr("status.sync"), "clone":tr("status.clone")}.get(self.worker.op, tr("status.scan"))
        elif not text and self.pending_sync:
            text = tr("status.pending")
        elif not text and self.update_filter.isChecked() and self.prefs["version"] == "latest" and not self.latest:
            text = tr("status.no_versions")
        elif not text and d["warnings"]:
            text = d["warnings"][0]
        saved = tr("status.linked") if d["linked"] else tr("status.unlinked")
        self.status.setText(text or d["message"] or tr("status.saved", saved=saved, date=stamp(d['checked'])))
        self.status.setToolTip(text or "\n".join(d["warnings"]) or self.status.text())

    def filter_library(self):
        query = self.query.text().strip().casefold()
        source = self.source.currentIndex()
        cutoff = self.prefs["cutoff"]
        n = self.prefs["threshold"]
        version = self.prefs["version"]
        if version:
            release = self.latest if version == "latest" else version
            if release:
                text = tr("updates.after", value=release["label"])
                tip = tr("updates.after_version_tip", version=release['label'], date=stamp(release['date'], True))
                if version == "latest":
                    tip += "\n" + tr("updates.follow")
            else:
                text = tr("updates.latest")
                tip = tr("updates.no_versions")
        elif cutoff:
            text = tr("updates.after", value=cutoff)
            tip = tr("updates.after_date_tip")
        else:
            text = tr("updates.limit", count=n) if n else tr("updates.zero")
            tip = tr("updates.limit_one" if n == 1 else "updates.limit_many", count=n)
        self.cutoff.setText(text)
        self.cutoff.setToolTip(tip)
        keys = []
        for key, m in self.mods.items():
            if self.prefs["hide"] and key in self.positions:
                continue
            if self.rpk_filter.isChecked() and not m.get("stale"):
                continue
            if self.update_filter.isChecked() and not matches_update_filter(m,self.prefs,self.latest):
                continue
            if not (True, m.get("sub"), m.get("local"), not m.get("local") and not m.get("missing"))[source]:
                continue
            if contains(query,m):
                keys.append(key)
        mode = self.sort.currentData()
        keys.sort(key=lambda key: display_key(self.mods[key],mode))
        self.total.setText(str(len(keys)))
        if self.group.isChecked():
            groups = defaultdict(list)
            for key in keys:
                files = [p for p in self.mods[key]["hooks"] if p in self.data["names"]]
                for file in files or [tr("library.other")]:
                    groups[file].append(key)
            self.left.populate(dict(sorted(groups.items())))
        else:
            self.left.populate({None:keys})

    def filter_order(self):
        q = self.find.text().casefold().strip()
        scope = self.scope.currentIndex()
        visible = [k for k in self.ids if (True,k not in self.off,k in self.off,k in self.absent,self.mod(k).get("stale"))[scope]
                   and contains(q,self.mod(k))]
        sorted_view = self.playlist_sort.currentIndex() != 0
        if sorted_view:
            mode = self.playlist_sort.currentData()
            visible.sort(key=lambda key: display_key(self.mod(key),mode))
        allow = not (q or scope or self.test or sorted_view)
        self.right.setDragDropMode(QAbstractItemView.InternalMove if allow else QAbstractItemView.NoDragDrop)
        self.hint.setText(tr("playlist.shown_sorted", count=len(visible)) if sorted_view else
                          tr("playlist.shown", count=len(visible)) if q or scope else
                          tr("playlist.testing") if self.test else tr("playlist.instructions"))
        self.right.populate({None:visible})

    def toggle_theme(self):
        self.manager.settings(dark=self.dark.isChecked())
        self.prefs = self.manager.prefs
        self.colors = theme(self.prefs["dark"])
        for tree in [self.left,self.right,self.grid]:
            tree.viewport().update()

    def hide_changed(self):
        self.manager.settings(hide=self.hide.isChecked())
        self.prefs = self.manager.prefs
        self.filter_library()

    def edit_cutoff(self):
        dialog, layout = self.dialog(tr("updates.window"),480,240)
        mode = combo([tr("updates.mode_count"), tr("updates.mode_date"),
                      tr("updates.mode_version")])
        version = self.prefs["version"]
        releases = combo([])
        releases.setObjectName("versionPicker")
        releases.setMaxVisibleItems(12)
        def describe(update):
            return tr("updates.release", version=update['label'], date=stamp(update['date']))
        latest = tr("updates.latest_release", release=describe(self.latest)) if self.latest else tr("updates.latest_label")
        releases.addItem(latest, "latest")
        options = self.versions.copy()
        if isinstance(version, dict) and version not in options:
            options.insert(0, version)  # Keep pins even if Steam drops the announcement.
        for update in options:
            releases.addItem(describe(update), update)
            if update == version:
                releases.setCurrentIndex(releases.count()-1)
        note = label("", "muted")
        note.setWordWrap(True)
        count = QSpinBox()
        count.setRange(0,999)
        count.setValue(self.prefs["threshold"])
        date = QDateEdit()
        date.setLocale(QLocale(tr("date.locale")))
        date.setDisplayFormat(tr("date.picker"))
        date.setCalendarPopup(True)
        date.setDate(QDate.fromString(self.prefs["cutoff"],Qt.ISODate) if self.prefs["cutoff"] else QDate.currentDate())
        def show_mode():
            i = mode.currentIndex()
            count.setVisible(i==0)
            date.setVisible(i==1)
            releases.setVisible(i==2)
            if i == 0:
                text = tr("updates.count_hint")
            elif i == 1:
                text = tr("updates.date_hint")
            else:
                auto = releases.currentIndex() == 0
                chosen = self.latest if auto else releases.currentData()
                if chosen:
                    policy = tr("updates.auto_hint" if auto else "updates.pin_hint")
                    text = tr("updates.version_hint", date=stamp(chosen["date"], True), policy=policy)
                else:
                    text = tr("updates.no_matches")
            note.setText(text)
        for field in (mode, count, date, releases, note):
            layout.addWidget(field)
        mode.setCurrentIndex(2 if version else int(bool(self.prefs["cutoff"])))
        mode.currentIndexChanged.connect(show_mode)
        releases.currentIndexChanged.connect(show_mode)
        show_mode()
        actions = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        layout.addWidget(actions)
        if dialog.exec():
            self.manager.settings(threshold=count.value(),
                                  cutoff=date.date().toString(Qt.ISODate) if mode.currentIndex()==1 else None,
                                  version=releases.currentData() if mode.currentIndex()==2 else None)
            self.prefs = self.manager.prefs
            self.filter_library()
            self.right.viewport().update()
            self.note()

    def check_playlists(self, manual=False):
        try:
            remote = self.manager.check_playlists()
            self.pending_sync = remote is not None
            if remote is not None:
                dialog = PlaylistDialog(self.manager, remote, self)
                try:
                    if not dialog.exec():
                        return
                    self.manager.reconcile(remote, dialog.choices, dialog.active.currentData())
                    self.pending_sync = False
                finally:
                    dialog.deleteLater()
            elif manual:
                QMessageBox.information(self, tr("sync.title_short"),
                    tr("sync.match") if self.manager.linked else
                    tr("sync.no_database"))
        except (OSError, ValueError) as exc:
            self.pending_sync = True
            self.error(exc)
        finally:
            self.render()

    def act(self,op,**args):
        if self.worker:
            self.error(tr("app.wait_refresh"))
            return
        if op == "restore_now" and not self.confirm(
                tr("test.restore_now"), tr("test.restore_now_confirm")):
            return
        if op in ("pass","fail") and (self.tabs.currentIndex()==1 or self.draft is not None):
            args["review"] = True
        if self.continue_game.isChecked():
            args["continue_game"] = True
        request = dict(op=op,rev=self.data["rev"],**args)
        disabled = []
        try:
            try:
                disabled = self.manager.act(request)
            except EnableRequired as prompt:
                names = "\n".join("• " + self.mod(key)["name"] for key in prompt.keys)
                question = tr("dependencies.prompt", names=names)
                if not self.confirm(tr("dependencies.confirm"),question):
                    return
                disabled = self.manager.act(dict(request, approved=prompt.keys))
        except Diverged:
            self.check_playlists()
            self.note(tr("sync.retry"))
            return
        except Exception as exc:
            self.error(exc)
        else:
            if op in ("start","stop","manual","trial"):
                self.draft = None
        if op in ("new","select","delete","copy","import"):
            self.find.clear()
            self.scope.setCurrentIndex(0)
            self.right.verticalScrollBar().setValue(0)
        self.render()
        if disabled:
            self.note(tr("status.disabled", names=self.names(disabled)))

    def refresh(self,op,clone=None):
        if self.worker or not self.manager.begin_refresh():
            return
        self.worker = Refresh(self.manager,op,clone)
        self.worker.ready.connect(self.refreshed)
        self.render()
        self.worker.start()

    def cancel_worker(self):
        if self.worker and self.manager.request_refresh_cancel():
            self.cancel_button.setEnabled(False)
            self.status.setText(tr("status.cancelling"))

    def refreshed(self,result):
        self.worker.wait()
        destination = self.worker.destination
        self.worker.deleteLater()
        self.worker = None
        # Install the result atomically on the UI thread, then reopen the gate.
        self.manager.end_refresh()
        cancelled = isinstance(result,RefreshCancelled)
        if cancelled:
            pass
        elif isinstance(result,Exception):
            self.error(result)
        elif isinstance(result,Library):
            self.manager.lib = result
            thumbnail.cache_clear()
            self.check_playlists()
        else:
            self.manager.cache = result
        self.render()
        if cancelled:
            self.note(tr("app.refresh_cancelled"))
        if destination:
            self.note(tr("clone.done", path=destination))
            QMessageBox.information(self, tr("clone.title"),
                                    tr("clone.success", path=destination))
        if self._close_pending:
            self._close_pending = False
            self.close()

    def tick(self):
        try:
            status = self.manager.status()
            if status["busy"] != self.data["busy"] or status["message"] != self.data["message"]:
                self.render()
        except Exception as exc:
            self.status.setText(str(exc))

    def closeEvent(self,event):
        if self.worker:
            # Cancel cooperatively and close once the worker reports back,
            # instead of trapping the user until a long scan/sync finishes.
            event.ignore()
            self._close_pending = True
            self.cancel_worker()
            self.status.setText(tr("status.cancelling"))
            return
        if self.manager.session.busy():
            event.ignore()
            self.error(tr("app.exit_game"))
            return
        super().closeEvent(event)

    def error(self,error):
        QMessageBox.warning(self,tr("app.short_name"),str(error))

    def confirm(self,title,body):
        return QMessageBox.question(self,title,body,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes

    def naming(self,op):
        title = tr({"new": "playlist.create", "copy": "playlist.duplicate",
                    "rename": "playlist.rename", "import": "playlist.import"}[op])
        source = self.data["current"]
        if op=="import":
            source, ok = QInputDialog.getItem(self,title,tr("playlist.playset"),self.data["imports"],0,False)
            if not ok:
                return
        suggestion = {"new": "", "copy": tr("playlist.copy_name", name=source),
                      "rename": source, "import": tr("playlist.import_name", name=source)}[op]
        name, ok = QInputDialog.getText(self,title,tr("playlist.name"),text=suggestion)
        if ok and not (op=="rename" and name==source):
            self.act(op,name=name,source=source)

    def manage_menu(self):
        if self.worker:
            self.error(tr("app.wait_refresh"))
            return
        menu = self.playlist_menu()
        menu.exec(self.manage.mapToGlobal(self.manage.rect().bottomLeft()))
        menu.deleteLater()

    def playlist_menu(self):
        menu = QMenu(self)
        menu.setToolTipsVisible(True)

        def add(key, tip):
            action = menu.addAction(tr(key))
            action.setToolTip(tr(tip))
            return action
        add("playlist.create", "playlist.create_tip").triggered.connect(lambda: self.naming("new"))
        menu.addSeparator()
        add("playlist.sync_menu", "playlist.sync_tip").triggered.connect(lambda: self.check_playlists(manual=True))
        for key, tip, op in [("playlist.rename_menu", "playlist.rename_tip", "rename"),
                             ("playlist.duplicate_menu", "playlist.duplicate_tip", "copy"),
                             ("playlist.import_menu", "playlist.import_tip", "import")]:
            item = add(key, tip)
            item.setEnabled(op!="import" or bool(self.data["imports"]))
            item.triggered.connect(lambda checked=False,op=op:self.naming(op))
        menu.addSeparator()
        delete = add("playlist.delete_menu", "playlist.delete_tip")
        delete.setEnabled(len(self.data["lists"])>1)
        delete.triggered.connect(lambda: self.delete_playlist())
        return menu

    def delete_playlist(self):
        body = tr("playlist.delete_linked" if self.manager.linked else "playlist.delete_local")
        if self.confirm(tr("playlist.delete"), body):
            self.act("delete")

    def clear_all(self):
        if self.confirm(tr("playlist.clear"),tr("playlist.clear_confirm")):
            self.act("order",ids=[])

    def move_mod(self,key,index):
        if self.test or self.playlist_sort.currentIndex() != 0 or key not in self.positions:
            return
        ids = self.ids.copy()
        ids.remove(key)
        ids.insert(max(0,index),key)
        if ids != self.ids:
            self.act("order",ids=ids)
            if self.right.currentItem():
                self.right.scrollToItem(self.right.currentItem())

    def mod_action(self,op,key):
        if op=="folder":
            try:
                self.manager.open_folder(key)
            except (OSError,ValueError,AttributeError) as exc:
                self.error(exc)
        elif op=="clone":
            files = sorted(p.name for p in suffix_paths(Path(self.mod(key)["path"]), ".acp") if p.is_file())
            if not files:
                self.error(tr("clone.no_acp"))
                return
            chosen = files[0]
            if len(files) > 1:
                chosen, ok = QInputDialog.getItem(self,tr("clone.title"),tr("clone.select_acp"),files,0,False)
                if not ok:
                    return
            self.refresh("clone",(key,chosen))
        elif op=="details":
            self.details(key)
        elif op=="workshop":
            # steam:// needs a registered handler; fall back to https so
            # the item still opens in the browser on Linux.
            if not any(QDesktopServices.openUrl(QUrl(url))
                       for url in ui_support.workshop_urls(key)):
                self.error(tr("steam.open_failed"))
        elif op=="conflicts":
            self.show_conflicts(key)
        elif self.worker:
            self.error(tr("app.wait_refresh"))
        elif self.test:
            self.error(tr("test.end_before_edit"))
        elif op=="toggle":
            self.act(op,key=key)
        elif op in ("top","bottom","up","down"):
            pos = self.positions[key]-1
            self.move_mod(key,{"top":0,"bottom":len(self.ids),"up":pos-1,"down":pos+1}[op])
        elif op in ("add","remove"):
            if key in self.positions:
                self.act("order",ids=[k for k in self.ids if k!=key])
            elif op=="add" and not self.mod(key).get("missing"):
                self.act("order",ids=self.ids+[key])

    def menu(self,key):
        menu = QMenu(self)
        def add(text,op,enabled=True):
            action = menu.addAction(text)
            action.setEnabled(enabled)
            action.triggered.connect(lambda checked=False:self.mod_action(op,key))
        add(tr("mod.open_folder"),"folder",bool(self.mod(key).get("path")))
        add(tr("mod.details"),"details")
        if key.isdecimal():
            add(tr("mod.workshop"),"workshop")
            if self.mod(key).get("path") and not self.mod(key).get("missing"):
                add(tr("clone.title"),"clone",not self.worker and not self.test and not self.data["busy"])
        if any(key in group[1] for group in self.groups):
            add(tr("conflicts.title"),"conflicts")
        if not self.test:
            menu.addSeparator()
            if key in self.positions:
                add(tr("mod.enable") if key in self.off else tr("mod.disable"),"toggle",not self.worker)
                add(tr("mod.top"),"top",not self.worker and self.playlist_sort.currentIndex()==0)
                add(tr("mod.bottom"),"bottom",not self.worker and self.playlist_sort.currentIndex()==0)
                add(tr("mod.remove"),"remove",not self.worker)
            else:
                add(tr("mod.add"),"add",not self.worker and not self.mod(key).get("missing"))
        return menu

    def context(self,key,point):
        menu = self.menu(key)
        menu.exec(point)
        menu.deleteLater()

    def dialog(self,title,width=700,height=490):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(width,height)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18,18,18,18)
        layout.setSpacing(12)
        dialog.finished.connect(dialog.deleteLater)
        return dialog,layout

    def info(self,title,text):
        dialog,layout = self.dialog(title)
        view = QTextBrowser()
        view.setPlainText(text)
        layout.addWidget(view)
        line(layout,None,button(tr("common.close"),dialog.accept))
        dialog.exec()

    def folders(self):
        if self.worker or self.data["busy"] or self.test:
            self.error(tr("folders.wait"))
            return
        dialog = FolderDialog(self.manager.file.parent, self)
        if dialog.exec():
            try:
                self.manager.change_folders(dialog.manual)
            except (OSError, ValueError) as exc:
                self.error(exc)
            else:
                thumbnail.cache_clear()
                self.check_playlists()
        dialog.deleteLater()

    def sources(self):
        text = "\n\n".join(tr("sources.path", name=name, path=value) for name,value in zip(
            [tr("sources.documents"),tr("folders.game"),tr("steam.workshop")],self.data["paths"]))
        summary = tr("sources.summary", count=self.data["count"], date=stamp(self.data["checked"]))
        self.info(tr("sources.title"), "\n\n".join([text, summary, "\n".join(self.data["warnings"])]))

    def patch_history(self):
        dialog = PatchDialog(self.data["patches"], [self.mod(key) for key in self.data["enabled"]], self)
        dialog.exec()
        dialog.deleteLater()

    def review_missing(self):
        dialog,layout = self.dialog(tr("missing.title"),560,360)
        layout.addWidget(label(tr("missing.hint")))
        view = QTextBrowser()
        view.setPlainText("\n".join(self.mod(k)["name"] for k in self.absent))
        layout.addWidget(view)
        if not self.test:
            line(layout,None,button(tr("common.cancel"),dialog.reject),button(tr("missing.remove"),dialog.accept))
        if dialog.exec() and not self.test:
            self.act("order",ids=[k for k in self.ids if k not in self.absent])

    def entry(self,file,uid):
        name = self.data["names"].get(file, {}).get(uid, tr("details.unverified"))
        return tr("details.entry", name=name, uid=uid)

    def details(self,key):
        mod = self.mod(key)
        dialog,layout = self.dialog(tr("mod.details"))
        title = label(mod["name"],"title")
        title.setWordWrap(True)
        layout.addWidget(title)
        text = QTextBrowser()
        text.setMaximumHeight(158)
        behind = mod.get("behind")
        lines = [mod.get("description",""), mod.get("uploader","") + "   " + mod.get("creator",""),
                 tr("details.updated", date=stamp(mod.get('updated')), source=mod.get('source','')),
                 tr("details.behind", count=behind) if behind is not None else tr("details.unknown_count"),
                 mod.get("path",tr("mod.missing_disk"))]
        if mod.get("pending"):
            lines.append(tr("details.pending"))
        if mod.get("clone_of"):
            lines.append(tr("details.clone", item=mod['clone_of']))
        if mod.get("partial"):
            lines.append(tr("details.partial"))
        if mod.get("deps"):
            lines.append(tr("details.requires", names=self.names(mod["deps"])))
        if mod.get("issues"):
            lines.append(tr("details.issues", names="  ·  ".join(map(str, mod["issues"]))))
        children = [k for k,m in self.mods.items() if key in m.get("deps", [])]
        if children:
            lines.append(tr("details.required_by", names=self.names(children)))
        text.setPlainText("\n".join(filter(None,lines)))
        layout.addWidget(text)
        tree = QTreeWidget()
        when = stamp(mod.get("installed"), exact=True)
        tree.setHeaderLabel(tr("details.compared", hooks=mod.get("hook_label", tr("hooks.unknown")), date=when))
        tree.setToolTip(tr("details.dates_tip"))
        tree.setWordWrap(True)
        stale = set(mod.get("stale", []))
        for file,entries in sorted(mod["hooks"].items(),key=lambda pair: (pair[0] not in stale, pair[0])):
            pack_time = self.manager.lib.rpk_times.get(file)
            status = tr("details.newer" if file in stale else
                        "common.unknown" if file in mod.get("unknown_hooks", []) else "details.current")
            item = QTreeWidgetItem(tree, [tr("details.entries", file=file, count=len(entries),
                                             status=status, date=stamp(pack_time, exact=True))])
            if file in stale:
                item.setForeground(0,self.colors[6])
            for uid in entries:
                QTreeWidgetItem(item,[self.entry(file,uid)])
        layout.addWidget(tree,1)
        actions = []
        if mod.get("path"):
            actions.append(button(tr("mod.open_folder"),lambda:self.mod_action("folder",key)))
        if key.isdecimal():
            actions.append(button(tr("steam.workshop"),lambda:self.mod_action("workshop",key)))
        if any(key in keys for _,keys,_ in self.groups):
            actions.append(button(tr("conflicts.label"),lambda:self.show_conflicts(key)))
        line(layout,*actions,None,button(tr("common.close"),dialog.accept))
        dialog.exec()

    def names(self,ids):
        return "  ·  ".join(self.mod(k)["name"] for k in ids)

    def conflict_tip(self,key):
        lines = []
        for text, others in (("conflicts.beats", self.beats), ("conflicts.loses_to", self.loses_to)):
            keys = sorted(others.get(key, ()), key=self.positions.get)
            if keys:
                more = tr("conflicts.more", count=len(keys)-5) if len(keys) > 5 else ""
                lines.append(tr(text, names=self.names(keys[:5]) + more))
        return "\n".join(lines)

    def show_conflicts(self,key=None):
        dialog,layout = self.dialog(tr("conflicts.title"),820,565)
        groups = [(file,keys,{uid:list_ for uid,list_ in shared.items() if not key or key in list_})
                  for file,keys,shared in self.groups if not key or key in keys]
        layout.addWidget(label(tr("conflicts.count", files=len(groups), ids=sum(len(g[2]) for g in groups)),"title"))
        hint = label(tr("conflicts.hint"),"muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        query = search(tr("conflicts.search"))
        layout.addWidget(query)
        tree = QTreeWidget()
        tree.setWordWrap(True)
        tree.setHeaderHidden(True)
        tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(tree,1)
        for i,(file,keys,shared) in enumerate(groups):
            desc = tr("conflicts.shared", count=len(shared)) if shared else tr("conflicts.file_only")
            node = QTreeWidgetItem(tree,[tr("conflicts.group", file=file, count=len(keys), description=desc)])
            QTreeWidgetItem(node,[self.names(keys)])
            for uid,owners in shared.items():
                QTreeWidgetItem(node,[self.entry(file,uid)+"\n"+tr(
                    "conflicts.winner", winner=self.names(owners[-1:]), losers=self.names(owners[:-1]))])
            node.setExpanded(i==0)
        def filter_groups(value):
            value = value.casefold()
            for i in range(tree.topLevelItemCount()):
                node = tree.topLevelItem(i)
                found = value in node.text(0).casefold() or any(
                    value in node.child(j).text(0).casefold() for j in range(node.childCount()))
                node.setHidden(not found)
                node.setExpanded(found and (bool(value) or i==0))
        query.textChanged.connect(filter_groups)
        line(layout,None,button(tr("common.close"),dialog.accept))
        dialog.exec()

    def start_test(self):
        enabled = self.data["enabled"]
        n = len(enabled)
        first = enabled[:(n+1)//2]
        try:
            actual = trial_order(self.mods, self.ids, first)
            all_ids = trial_order(self.mods, self.ids, enabled)
        except ValueError as exc:
            self.error(exc)
            return
        restored = [k for k in all_ids if k not in enabled]
        note = "\n\n" + tr("test.restored_note", names=self.names(restored)) if restored else ""
        if self.continue_game.isChecked():
            note = "\n\n" + tr("test.continue_note") + note
        prompt = QMessageBox(QMessageBox.Question, tr("test.confirm_title"),
                             tr("test.confirm", first=len(first), total=n, actual=len(actual)),
                             QMessageBox.Yes | QMessageBox.No, self)
        prompt.setDefaultButton(QMessageBox.No)
        prompt.setInformativeText(
            tr("test.explanation") + note)
        cumulative = QCheckBox(tr("test.cumulative_option"))
        prompt.setCheckBox(cumulative)
        if prompt.exec() == QMessageBox.Yes:
            self.act("start", cumulative=cumulative.isChecked())
        prompt.deleteLater()

    def show_trial(self):
        t = self.test
        self.trial.setVisible(bool(t))
        if not t:
            return
        result = t.get("result") if not t.get("manual") else None
        busy = self.data["busy"]
        paused = t.get("paused")
        kept, candidates = trial_parts(t)
        if paused:
            message = tr("test.paused")
        elif self.draft is not None and not t["launched"]:
            message = tr("test.draft")
        elif result=="suspect" and t.get("kept"):
            message = tr("test.failed_group", names=self.names(t["pool"]))
        elif result=="suspect":
            failed = next(h for h in reversed(t["history"]) if not h.get("manual"))
            with_deps = len(failed["ids"]) > 1
            message = tr("test.failed_dependencies" if with_deps else "test.failed_alone",
                         names=self.names(t["pool"]))
        elif result=="passed":
            message = tr("test.passed")
        elif result and t.get("cumulative"):
            message = tr("test.not_repeated")
        elif result:
            message = tr("test.inconclusive")
        elif not candidates:
            message = tr("test.choose_next")
        else:
            question = tr("test.exit_to_report") if busy else tr("test.question") if t["launched"] else tr("test.ready")
            count = len(candidates)
            extra = len(t["actual"]) - count - len(kept) if "actual" in t else 0
            required = tr("test.required", count=extra) if extra else ""
            selection = (tr("test.manual", count=count) if t.get("manual") else
                         tr("test.cumulative", kept=len(kept), count=count) if t.get("cumulative")
                         else tr("test.candidates", count=count, total=len(t['pool'])))
            message = tr("test.progress", number=len(t['history'])+1, selection=selection,
                         required=required, question=question)
        self.question.setText(message)
        visible = {"stop", "resume" if paused else "pause"}
        if busy and t["launched"]:
            visible.add("restore_now")
        if not paused and candidates and (self.draft is None or t["launched"]):
            visible.add("trial")
            if t["launched"]:
                visible.update(("pass", "fail"))
        for op,btn in self.trial_actions.items():
            btn.setVisible(op in visible)
            # The escape hatch exists precisely for the busy state, but not
            # while a refresh worker owns the manager.
            btn.setEnabled(not self.worker and (not busy or op == "restore_now"))
        self.trial_actions["trial"].setText(tr("test.retry") if t["launched"] else tr("test.launch"))
        self.trial_actions["stop"].setText(tr("test.finish") if result else tr("test.stop"))

    def history(self):
        t = self.test
        lines = []
        def details(trial, candidates, actual):
            kept = trial.get("kept", [])
            names = self.names(candidates)
            lines.append(tr("history.added", names=names) if kept else names)
            if kept:
                lines.append(tr("history.kept", names=self.names(kept)))
            selected = set(kept + candidates)
            extra = [key for key in actual if key not in selected]
            if extra:
                lines.append(tr("history.restored", names=self.names(extra)))
        kept, candidates = trial_parts(t)
        if candidates:
            lines.append(tr("history.manual") if t.get("manual") else tr("history.current"))
            details(dict(kept=kept), candidates, t.get("actual", []))
        elif t["pool"]:
            lines.extend([tr("history.remaining"), self.names(t["pool"])])
        else:
            lines.append(self.question.text())
        for i,h in enumerate(t["history"],1):
            candidates = h.get("candidates",h["ids"])
            title = tr("history.manual") if h.get("manual") else tr("history.trial")
            result = tr("test.worked" if h["passed"] else "test.failed")
            lines.extend(["", tr("history.result", title=title, number=i, result=result)])
            details(h, candidates, h["ids"])
        self.info(tr("history.title"),"\n".join(lines))

