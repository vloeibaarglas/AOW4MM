"""Game updates grouped by major release, compared with the enabled mods."""
import time

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QHeaderView, QTreeWidget, QTreeWidgetItem, QVBoxLayout

from aow4mm import steam
from aow4mm.i18n import tr
from aow4mm.ui.widgets import button, label, line, stamp

LINK = Qt.ItemDataRole.UserRole


def age(date):
    days = max(0, int((time.time() - date) // 86400))
    return tr("patches.today") if not days else tr(
        "patches.day_ago" if days == 1 else "patches.days_ago", count=days)


class PatchDialog(QDialog):
    def __init__(self, patches, mods, parent=None):
        """mods: the enabled mods whose update dates are compared."""
        super().__init__(parent)
        self.setWindowTitle(tr("patches.title"))
        self.resize(820, 600)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)
        groups = steam.release_history(patches)
        dates = [mod["updated"] for mod in mods if mod.get("updated")]
        if groups:
            latest = groups[0]["releases"][0]
            name = " ".join(filter(None, (groups[0]["name"], latest["label"])))
            line(layout, label(name or tr("patches.major"), "title"), label(tr("patches.latest"), "count"), None,
                 label(tr("patches.released", date=stamp(latest["date"]), age=age(latest["date"])), "muted"))
        hint = label(tr("patches.hint") if groups else tr("patches.empty"), "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("patches.update"), tr("patches.type"), tr("patches.date"), tr("patches.older")])
        self.tree.headerItem().setToolTip(3, tr("patches.older_tip"))
        self.tree.setAlternatingRowColors(True)
        for group in groups:
            releases = group["releases"]
            title = "   ·   ".join(filter(None, (group["name"] or tr("patches.other"), group["feature"])))
            node = QTreeWidgetItem(self.tree, [
                title, tr("patches.count_one" if len(releases) == 1 else "patches.count_many", count=len(releases)),
                stamp(releases[-1]["date"])])
            font = node.font(0)
            font.setBold(True)
            node.setFont(0, font)
            for release in releases:
                older = sum(date < release["date"] for date in dates)
                item = QTreeWidgetItem(node, [
                    release["label"] or tr("patches.major"), tr(f"patches.kind_{release['kind']}"),
                    stamp(release["date"]),
                    tr("patches.older_count", count=older, total=len(dates)) if dates else ""])
                item.setData(0, LINK, steam.news_url(release["gid"]))
                item.setToolTip(0, release["title"])
        if groups:
            self.tree.topLevelItem(0).setExpanded(True)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for column in range(1, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        layout.addWidget(self.tree, 1)
        self.notes = button(tr("patches.open"), self.open_notes, tip=tr("patches.open_tip"))
        self.tree.currentItemChanged.connect(self.select)
        self.tree.itemDoubleClicked.connect(lambda item: item.data(0, LINK) and self.open_notes())
        self.select(None)
        line(layout, self.notes, None, button(tr("common.close"), self.accept))

    def select(self, item, previous=None):
        self.notes.setEnabled(bool(item and item.data(0, LINK)))

    def open_notes(self):
        QDesktopServices.openUrl(QUrl(self.tree.currentItem().data(0, LINK)))
