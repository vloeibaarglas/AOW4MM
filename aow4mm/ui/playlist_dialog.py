"""Let the user resolve differences without changing either copy on cancel."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QTextBrowser
from aow4mm.i18n import tr
from aow4mm.playsets import differences, entries
from aow4mm.ui.widgets import button, combo, label, line


def summary(items):
    if items is None:
        return tr("sync.absent")
    enabled = sum(on for _, on in items)
    return tr("sync.summary", total=len(items), disabled=len(items) - enabled)


class PlaylistDialog(QDialog):
    def __init__(self, manager, remote, parent=None):
        super().__init__(parent)
        self.local, self.remote = manager.saved, remote
        self.lib = manager.lib
        self.setWindowTitle(tr("sync.window"))
        names = differences(self.local, remote)
        self.resize(815, 550 if names else 210)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        layout.addWidget(label(tr("sync.title"), "title"))
        hint = label(tr("sync.compare_hint" if names else "sync.selection_hint"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.sources = {}
        if names:
            line(layout, button(tr("sync.all_manager"), lambda: self.choose_all(1)),
                 button(tr("sync.all_launcher"), lambda: self.choose_all(2)), None)
            self.rows = QTreeWidget()
            self.rows.setRootIsDecorated(False)
            self.rows.setHeaderLabels([tr("playlist.label"), tr("sync.manager_header"), tr("sync.launcher_header"), tr("sync.keep")])
            for i, width in enumerate((218, 150, 155)):
                self.rows.setColumnWidth(i, width)
            layout.addWidget(self.rows, 2)
            for name in names:
                a, b = entries(self.local, name), entries(remote, name)
                item = QTreeWidgetItem(self.rows, [name, summary(a), summary(b)])
                item.setToolTip(0, name)
                choose = combo([tr("sync.choose"), tr("sync.manager") if a is not None else tr("sync.manager_remove"),
                                 tr("sync.launcher") if b is not None else tr("sync.launcher_remove")])
                self.sources[name] = choose
                self.rows.setItemWidget(item, 3, choose)
                choose.currentIndexChanged.connect(self.update_active)
            self.details = QTextBrowser()
            layout.addWidget(self.details, 1)
            self.rows.currentItemChanged.connect(self.compare)
            self.rows.setCurrentItem(self.rows.topLevelItem(0))
        local_name, remote_name = self.local["current"], remote["current"]
        self.active = combo([])
        active_hint = label(tr("sync.active_hint", manager=local_name, launcher=remote_name or tr("sync.none")), "muted")
        active_hint.setWordWrap(True)
        line(layout, label(tr("sync.active")), (self.active, 1), (active_hint, 1))
        self.active.currentIndexChanged.connect(self.validate)
        self.warning = label("", "warn")
        self.warning.setWordWrap(True)
        layout.addWidget(self.warning)
        self.apply = button(tr("sync.save"), self.accept, "launch")
        line(layout, None, button(tr("common.cancel"), self.reject), self.apply)
        self.update_active()
        if local_name == remote_name:
            self.active.setCurrentText(local_name)

    def compare(self, item):
        if not item:
            return
        name = item.text(0)
        def index(state):
            return {key: (pos, on) for pos, (key, on) in enumerate(entries(state, name) or [], 1)}

        def describe(item):
            if not item:
                return tr("sync.mod_absent")
            return tr("sync.mod_on" if item[1] else "sync.mod_off", position=item[0])

        left, right = index(self.local), index(self.remote)
        changes, moves = [], []
        for key in dict.fromkeys([*left, *right]):
            a, b = left.get(key), right.get(key)
            if a == b:
                continue
            title = self.lib.mods.get(key, {}).get("name") or self.lib.labels.get(key, key)
            lines = moves if a and b and a[1] == b[1] else changes
            lines.append(tr("sync.compare", title=title, manager=describe(a), launcher=describe(b)))
        self.details.setPlainText("\n".join(changes + moves) or tr("sync.empty"))

    def choose_all(self, index):
        for field in self.sources.values():
            field.setCurrentIndex(index)
        name = (self.local if index == 1 else self.remote)["current"]
        if name:
            self.active.setCurrentText(name)

    @property
    def choices(self):
        return {name: ("", "manager", "launcher")[field.currentIndex()]
                for name, field in self.sources.items()}

    def update_active(self):
        choices = self.choices
        removed = []
        kept = []
        for name in dict.fromkeys([*self.local["lists"], *self.remote["lists"]]):
            source = choices.get(name)
            if source and name not in (self.local if source == "manager" else self.remote)["lists"]:
                removed.append(name)
            else:
                kept.append(name)
        self.removed = removed
        current = self.active.currentText()
        self.active.blockSignals(True)
        self.active.clear()
        self.active.addItem(tr("sync.choose_active"), None)
        for name in kept:
            self.active.addItem(name, name)
        if current in kept:
            self.active.setCurrentText(current)
        elif len(kept) == 1:
            self.active.setCurrentIndex(1)
        self.active.blockSignals(False)
        self.validate()

    def validate(self):
        current = self.active.currentData()
        warnings = []
        if self.removed:
            warnings.append(tr("sync.remove", names=", ".join(self.removed)))
        if self.local["test"] and current and (current != self.local["current"] or
                self.choices.get(current) == "launcher"):
            warnings.append(tr("sync.end_test"))
        self.warning.setText("\n".join(warnings))
        self.warning.setVisible(bool(warnings))
        self.apply.setEnabled(bool(current) and all(self.choices.values()))

