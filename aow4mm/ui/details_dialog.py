"""What mods change in the game, and what each side of a conflict contains."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QHeaderView, QTreeWidget, QTreeWidgetItem, QVBoxLayout

from aow4mm.content import compare
from aow4mm.i18n import tr
from aow4mm.manager import content_changes
from aow4mm.ui.widgets import button, label, line, search, stamp

CONFLICT = Qt.ItemDataRole.UserRole
FILL = CONFLICT + 1
MAX_VALUES = 40


def file_title(file):
    """CULTURE_DARK_MODULARITY.RPK -> Culture Dark Modularity"""
    stem = file[:-4] if file.casefold().endswith(".rpk") else file
    return stem.replace("_", " ").title()


class ContentTree(QTreeWidget):
    """Entries grouped by game file. Differences are read when expanded."""

    def __init__(self, owner, headers, widths):
        super().__init__()
        self.owner = owner
        self.content = owner.content()
        self.setHeaderLabels(headers)
        self.setAlternatingRowColors(True)
        self.setUniformRowHeights(True)
        self.header().setStretchLastSection(True)
        self.header().setSectionResizeMode(0, QHeaderView.Interactive)
        for column, width in enumerate(widths):
            self.setColumnWidth(column, width)
        self.itemExpanded.connect(self.fill)

    def group(self, texts, tip=""):
        node = QTreeWidgetItem(self, texts)
        font = node.font(0)
        font.setBold(True)
        node.setFont(0, font)
        node.setToolTip(0, tip)
        return node

    def entry(self, node, file, uid, texts, fill):
        known = self.owner.data["names"].get(file, {}).get(uid)
        full = tr("details.entry", name=known or tr("details.unverified"), uid=uid)
        item = QTreeWidgetItem(node, [known or full, *texts])
        item.setToolTip(0, full)
        item.setData(0, FILL, fill)
        item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        return item

    def fill(self, item):
        fill = item.data(0, FILL)
        if fill:
            item.setData(0, FILL, None)
            fill(item)

    def note(self, item, text, color=2):
        child = QTreeWidgetItem(item, [text])
        child.setFirstColumnSpanned(True)
        child.setForeground(0, self.owner.colors[color])
        child.setToolTip(0, text)
        return child

    def differences(self, item, old, new, same):
        """List what new has and lacks compared with old."""
        result = compare(old, new) if old != new else None
        if old == new:
            self.note(item, same)
        elif result is None:
            self.note(item, tr("details.unreadable"))
        else:
            for key, values, color in (("details.has", result["added"], 5), ("details.lacks", result["removed"], 6)):
                for value in values[:MAX_VALUES]:
                    self.note(item, tr(key, value=" ".join(value.split())), color)
                if len(values) > MAX_VALUES:
                    self.note(item, tr("details.more", count=len(values)-MAX_VALUES))
            for number, before, after in result["numbers"]:
                self.note(item, tr("details.number", number=number, before=before, after=after), 1)
            if result["other"]:
                self.note(item, tr("details.other", count=result["other"]))
            if not item.childCount():
                self.note(item, tr("details.order_only"))

    def versus(self, item, key, other, file, uid):
        """How key's version of the entry differs from another mod's."""
        node = self.note(item, tr("details.versus", name=self.owner.mod(other)["name"]), 1)
        mine, theirs = (self.content.edits(k).get((file, uid)) for k in (key, other))
        missing = [k for k, content in ((key, mine), (other, theirs)) if content is None]
        if missing:
            self.note(node, tr("details.no_copy", names=self.owner.names(missing)))
        else:
            self.differences(node, theirs, mine, tr("details.same"))
        node.setExpanded(True)

    def filter(self, query, only=False):
        query = query.casefold().strip()
        for i in range(self.topLevelItemCount()):
            node = self.topLevelItem(i)
            whole = query in node.text(0).casefold() or query in node.toolTip(0).casefold()
            shown = 0
            for j in range(node.childCount()):
                item = node.child(j)
                text = "\n".join([item.toolTip(0)] + [item.text(c) + item.toolTip(c) for c in range(self.columnCount())])
                visible = (not only or bool(item.data(0, CONFLICT))) and (whole or query in text.casefold())
                item.setHidden(not visible)
                shown += visible
            node.setHidden(not shown and (only or not whole))
            if query or only:
                node.setExpanded(bool(shown))


class DetailsDialog(QDialog):
    def __init__(self, owner, key):
        super().__init__(owner)
        self.owner, self.key = owner, key
        self.mod = mod = owner.mod(key)
        self.setWindowTitle(tr("mod.details"))
        self.resize(960, 700)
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
        reason = owner.outdated(mod)
        if reason:
            warning = label(reason, "warn")
            warning.setWordWrap(True)
            layout.addWidget(warning)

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
        self.tree = ContentTree(owner, [tr("details.content"), tr("details.status")], [540])
        base = owner.manager.lib.base
        changed = mod.get("changed", {})
        for file, entries in sorted(changes.items(), key=lambda pair: (
                pair[0] not in changed, not any(row[1] or row[2] for row in pair[1]), pair[0])):
            self.add_file(file, entries, set(changed.get(file, ())), base.get(file), key in enabled)
        if self.tree.topLevelItemCount() <= 3:
            for i in range(self.tree.topLevelItemCount()):
                self.tree.topLevelItem(i).setExpanded(True)
        self.add_new()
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

    def add_file(self, file, entries, changed, base, enabled):
        colors, names = self.owner.colors, self.owner.names
        muted, accent, amber = colors[2], colors[5], colors[6]
        clashes = sum(bool(row[1] or row[2]) for row in entries)
        status = [tr("details.changed_count", count=len(changed))] if changed else []
        if clashes:
            status.append(tr("details.shared_count", count=clashes))
        node = self.tree.group([
            tr("details.file", name=file_title(file), count=len(entries)) if entries
            else tr("details.file_empty", name=file_title(file)), "   ·   ".join(status)], file)
        if status:
            node.setForeground(1, amber)
        known = self.owner.data["names"].get(file, {})
        for uid, above, below, same in sorted(entries, key=lambda row: (
                row[0] not in changed, not row[2], not row[1], known.get(row[0], "\uffff").casefold(), row[0])):
            texts = []
            if uid in changed:
                texts.append(tr("details.changed"))
            if not enabled:
                if above or below:
                    texts.append(tr("details.also", names=names(above + below)))
            else:
                if below:
                    texts.append(tr("conflicts.loses_to", names=names(below)))
                if above:
                    texts.append(tr("conflicts.beats", names=names(above)))
            if same:
                texts.append(tr("details.identical", names=names(same)))
            if base is not None and uid not in base and uid not in changed:
                texts.append(tr("details.gone"))
            item = self.tree.entry(node, file, uid, [texts[0] if texts else ""], lambda item, file=file, uid=uid,
                                   others=above + below: self.fill(item, file, uid, others))
            item.setData(0, CONFLICT, bool(above or below))
            item.setToolTip(1, "\n".join(texts))
            item.setForeground(1, amber if uid in changed or below and enabled
                               else accent if above and enabled else muted)
        node.setExpanded(bool(clashes or changed))

    def fill(self, item, file, uid, others):
        tree = self.tree
        mine, game = tree.content.edits(self.key).get((file, uid)), tree.content.game(file, uid)
        if mine is None:
            tree.note(item, tr("details.no_copy", names=self.mod["name"]))
        elif game is None:
            tree.note(item, tr("details.gone"))
        else:
            tree.differences(item, game, mine, tr("details.unchanged"))
        for other in others:
            tree.versus(item, self.key, other, file, uid)

    def add_new(self):
        packs, unreadable = self.tree.content.added(self.key)
        items = sorted(((name or tr("details.unnamed"), pack) for pack, names in packs.items() for name in names),
                       key=lambda pair: (pair[0].casefold(), pair[1]))
        if items or unreadable:
            node = self.tree.group([tr("details.new", count=len(items)), ""])
            node.addChildren([QTreeWidgetItem([tr("details.new_unreadable", name=pack)]) for pack in unreadable]
                             + [QTreeWidgetItem([name, pack]) for name, pack in items])

    def filter(self, *_):
        self.tree.filter(self.find.text(), self.only.isChecked())


class ConflictsDialog(QDialog):
    """Entries that enabled mods edit differently, with the winner of each."""

    def __init__(self, owner, key=None):
        super().__init__(owner)
        self.setWindowTitle(tr("conflicts.title"))
        self.resize(1000, 640)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)
        groups = [(file, {uid: owners for uid, owners in shared.items() if not key or key in owners})
                  for file, _, shared in owner.groups]
        groups = [group for group in groups if group[1]]
        layout.addWidget(label(tr("conflicts.count", files=len(groups), ids=sum(len(g[1]) for g in groups)), "title"))
        hint = label(tr("conflicts.hint") if groups else tr("conflicts.none"), "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        find = search(tr("details.search"))
        layout.addWidget(find)
        self.tree = tree = ContentTree(owner, [tr("details.content"), tr("conflicts.wins"),
                                               tr("conflicts.overridden")], [430, 260])
        for i, (file, shared) in enumerate(groups):
            node = tree.group([tr("details.file", name=file_title(file), count=len(shared)), "", ""], file)
            for uid, owners in shared.items():
                winner, losers = owners[-1], owners[:-1]
                item = tree.entry(node, file, uid, [owner.mod(winner)["name"], owner.names(losers)],
                                  lambda item, file=file, uid=uid, winner=winner, losers=losers: [
                                      tree.versus(item, winner, other, file, uid) for other in losers])
                item.setForeground(1, owner.colors[5])
                item.setForeground(2, owner.colors[6])
                item.setToolTip(2, owner.names(losers))
            node.sortChildren(0, Qt.AscendingOrder)
            node.setExpanded(i == 0 or bool(key))
        layout.addWidget(tree, 1)
        find.textChanged.connect(tree.filter)
        line(layout, None, button(tr("common.close"), self.accept))
