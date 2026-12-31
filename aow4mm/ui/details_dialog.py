"""What one mod changes in the game, and which enabled mods change it too."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QHeaderView, QTreeWidget, QTreeWidgetItem, QVBoxLayout

from aow4mm.i18n import tr
from aow4mm.manager import content_changes
from aow4mm.ui.widgets import button, label, line, search, stamp

CONFLICT = Qt.ItemDataRole.UserRole


def file_title(file):
    """CULTURE_DARK_MODULARITY.RPK -> Culture Dark Modularity"""
    stem = file[:-4] if file.casefold().endswith(".rpk") else file
    return stem.replace("_", " ").title()


class DetailsDialog(QDialog):
    def __init__(self, owner, key):
        super().__init__(owner)
        self.owner, self.key = owner, key
        self.mod = mod = owner.mod(key)
        self.setWindowTitle(tr("mod.details"))
        self.resize(900, 660)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)
        title = label(mod["name"], "title")
        title.setTextFormat(Qt.PlainText)
        title.setWordWrap(True)
        layout.addWidget(title)
        about = label("\n".join(filter(None, self.about())), "muted")
        about.setTextFormat(Qt.PlainText)
        about.setWordWrap(True)
        about.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(about)

        enabled = owner.data["enabled"]
        changes = content_changes(owner.mods, enabled, key)
        rows = [row for entries in changes.values() for row in entries]
        clashes = [row for row in rows if row[1] or row[2]]
        lost = sum(bool(row[2]) for row in rows)
        if not rows:
            summary = tr("details.no_changes")
        elif not clashes:
            summary = tr("details.summary", count=len(rows), files=len(changes))
        elif key in enabled:
            summary = tr("details.summary_conflicts", count=len(rows), files=len(changes),
                         shared=len(clashes), won=len(clashes)-lost, lost=lost)
        else:
            summary = tr("details.summary_shared", count=len(rows), files=len(changes), shared=len(clashes))
        self.summary = label(summary)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.find = search(tr("details.search"))
        self.only = QCheckBox(tr("details.only_conflicts"))
        self.only.setEnabled(bool(clashes))
        line(layout, (self.find, 1), self.only)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("details.content"), tr("conflicts.label")])
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setStretchLastSection(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Interactive)
        self.tree.setColumnWidth(0, 500)
        stale = set(mod.get("stale", []))
        for file, entries in sorted(changes.items(), key=lambda pair: (
                not any(row[1] or row[2] for row in pair[1]), pair[0] not in stale, pair[0])):
            self.add_file(file, entries, file in stale, key in enabled)
        if self.tree.topLevelItemCount() <= 3:
            self.tree.expandAll()
        layout.addWidget(self.tree, 1)
        note = label(tr("details.note"), "muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.find.textChanged.connect(self.filter)
        self.only.toggled.connect(self.filter)

        actions = []
        if mod.get("path"):
            actions.append(button(tr("mod.open_folder"), lambda: owner.mod_action("folder", key), tip=mod["path"]))
        if key.isdecimal():
            actions.append(button(tr("steam.workshop"), lambda: owner.mod_action("workshop", key)))
        line(layout, *actions, None, button(tr("common.close"), self.accept))

    def about(self):
        mod, names = self.mod, self.owner.names
        behind = mod.get("behind")
        yield " ".join(mod.get("description", "").split())
        yield "   ·   ".join(filter(None, (mod.get("uploader", ""), tr(
            "details.updated", date=stamp(mod.get("updated")), source=mod.get("source", "")))))
        yield tr("details.behind", count=behind) if behind is not None else tr("details.unknown_count")
        if mod.get("hook_status") in ("stale", "unknown"):
            yield mod["hook_label"]
        if mod.get("missing"):
            yield tr("mod.missing_disk")
        if mod.get("pending"):
            yield tr("details.pending")
        if mod.get("clone_of"):
            yield tr("details.clone", item=mod["clone_of"])
        if mod.get("partial"):
            yield tr("details.partial")
        if mod.get("deps"):
            yield tr("details.requires", names=names(mod["deps"]))
        if mod.get("issues"):
            yield tr("details.issues", names="  ·  ".join(map(str, mod["issues"])))
        children = [k for k, m in self.owner.mods.items() if self.key in m.get("deps", [])]
        if children:
            yield tr("details.required_by", names=names(children))

    def add_file(self, file, entries, stale, enabled):
        colors, names = self.owner.colors, self.owner.names
        muted, accent, amber = colors[2], colors[5], colors[6]
        clashes = sum(bool(above or below) for _, above, below in entries)
        status = [tr("details.shared_count", count=clashes)] if clashes else []
        if stale:
            status.append(tr("details.newer"))
        node = QTreeWidgetItem(self.tree, [
            tr("details.file", name=file_title(file), count=len(entries)) if entries
            else tr("details.file_empty", name=file_title(file)), "   ·   ".join(status)])
        font = node.font(0)
        font.setBold(True)
        node.setFont(0, font)
        times = self.owner.manager.lib.rpk_times
        node.setToolTip(0, tr("details.file_tip", file=file, game=stamp(times.get(file), exact=True),
                              mod=stamp(self.mod.get("installed"), exact=True)))
        if stale:
            node.setToolTip(1, tr("details.dates_tip"))
        if status:
            node.setForeground(1, amber)
        known = self.owner.data["names"].get(file, {})
        for uid, above, below in sorted(entries, key=lambda row: (
                not row[2], not row[1], known.get(row[0], "\uffff").casefold(), row[0])):
            texts = []
            if not enabled:
                if above or below:
                    texts.append(tr("details.also", names=names(above + below)))
            else:
                if below:
                    texts.append(tr("conflicts.loses_to", names=names(below)))
                if above:
                    texts.append(tr("conflicts.beats", names=names(above)))
            item = QTreeWidgetItem(node, [known.get(uid) or tr("details.entry", name=tr("details.unverified"), uid=uid),
                                          texts[0] if texts else ""])
            item.setData(0, CONFLICT, bool(texts))
            item.setToolTip(0, tr("details.entry", name=item.text(0), uid=uid) if uid in known else "")
            item.setToolTip(1, "\n".join(texts))
            item.setForeground(1, muted if not enabled else amber if below else accent)
        node.setExpanded(bool(clashes))

    def filter(self, *_):
        query = self.find.text().casefold().strip()
        only = self.only.isChecked()
        for i in range(self.tree.topLevelItemCount()):
            node = self.tree.topLevelItem(i)
            whole = query in node.text(0).casefold() or query in node.toolTip(0).casefold()
            shown = 0
            for j in range(node.childCount()):
                item = node.child(j)
                visible = (not only or item.data(0, CONFLICT)) and (
                    whole or query in f"{item.text(0)}\n{item.toolTip(0)}\n{item.toolTip(1)}".casefold())
                item.setHidden(not visible)
                shown += visible
            node.setHidden(not shown and (only or not whole))
            if query or only:
                node.setExpanded(bool(shown))
