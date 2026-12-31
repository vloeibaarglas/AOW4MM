"""Shared native controls and rendering for both mod lists."""
from functools import lru_cache

from PySide6.QtCore import QDateTime, QLocale, QRect, QSize, Qt, QTranslator, Signal
from PySide6.QtGui import (QActionGroup, QColor, QFont, QFontMetrics, QIcon, QImageReader, QPainter,
                           QPainterPath, QPalette, QPen, QPixmap)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QPushButton, QStyle, QStyledItemDelegate, QTreeWidget, QTreeWidgetItem)
from aow4mm.i18n import LEGACY, languages, select_language, tr
from aow4mm.manager import ROOT
from aow4mm import ui_support

KEY = Qt.ItemDataRole.UserRole
LEFT = Qt.AlignLeft | Qt.AlignVCenter
CENTER = Qt.AlignCenter


class StandardTranslator(QTranslator):
    """Route Qt's standard buttons and editing menus through the same catalog."""
    buttons = {"OK": "qt.ok", "Save": "qt.save", "Cancel": "common.cancel",
               "&Yes": "qt.yes", "&No": "qt.no", "Close": "common.close"}
    editing = {"&Undo": "qt.undo", "&Redo": "qt.redo", "Cu&t": "qt.cut",
               "&Copy": "qt.copy", "&Paste": "qt.paste", "Delete": "qt.delete",
               "Copy &Link Location": "qt.copy_link", "Select All": "qt.select_all",
               "&Select All": "qt.spin_select_all", "&Step up": "qt.step_up", "Step &down": "qt.step_down"}

    def isEmpty(self):
        return False

    def translate(self, context, sourceText, disambiguation=None, n=-1):
        if context == "QPlatformTheme":
            key = self.buttons.get(sourceText)
        elif context in ("QLineEdit", "QWidgetTextControl", "QAbstractSpinBox"):
            key = self.editing.get(sourceText)
        else:
            return None
        return tr(key) if key else None


def stamp(ts, exact=False):
    if not ts:
        return tr("date.unknown")
    fmt = tr("date.exact" if exact else "date.short")
    return QLocale(tr("date.locale")).toString(QDateTime.fromSecsSinceEpoch(int(ts)), fmt)


def label(text, name=""):
    widget = QLabel()
    widget.setTextFormat(Qt.PlainText)
    widget.setText(text)
    if name:
        widget.setObjectName(name)
    return widget


def search(placeholder):
    field = QLineEdit()
    field.setPlaceholderText(placeholder)
    field.setClearButtonEnabled(True)
    return field


def button(text, fn=None, name="", tip=""):
    widget = QPushButton(text)
    if fn:
        widget.clicked.connect(lambda checked=False: fn())
    if name:
        widget.setObjectName(name)
    widget.setToolTip(tip)
    widget.setCursor(Qt.PointingHandCursor)
    return widget


def combo(items):
    widget = QComboBox()
    widget.addItems(items)
    return widget


class LanguageMenu(QMenu):
    """Refresh on open, including when the locales folder was just created."""
    chosen = Signal(str)
    catalogChanged = Signal()

    def __init__(self, root, code, data=None):
        super().__init__()
        self.root = root
        self.data = data
        self.group = None
        self.setToolTipsVisible(True)
        self.aboutToShow.connect(self.reload)
        self.refresh(code)
        # Apply before startup dialogs or the manager create translated text.
        self.apply()

    def apply(self):
        select_language(self.catalogs, self.code)
        QApplication.setApplicationName(tr("app.name"))

    def refresh(self, code):
        self.catalogs = languages(self.root, self.data)
        self.clear()
        if self.group:
            self.group.deleteLater()
        self.group = QActionGroup(self)
        for identifier, catalog in self.catalogs.items():
            action = self.addAction(catalog["language.name"].replace("&", "&&"))
            action.setData(identifier)
            action.setCheckable(True)
            self.group.addAction(action)
        self.group.triggered.connect(lambda action: self.chosen.emit(action.data()))
        self.select(code)

    def select(self, code):
        """Mark a language without announcing a choice; unknown means English."""
        code = LEGACY if code is None else code
        self.code = code if code in self.catalogs else next(iter(self.catalogs))
        for action in self.actions():
            action.setChecked(action.data() == self.code)

    def reload(self):
        previous = self.catalogs[self.code]
        self.refresh(self.code)
        if self.catalogs[self.code] != previous:
            self.catalogChanged.emit()


def line(layout, *items, margin=0, gap=9):
    row = QHBoxLayout()
    row.setContentsMargins(margin, 0, margin, 0)
    row.setSpacing(gap)
    for item in items:
        if item is None:
            row.addStretch()
        elif isinstance(item, tuple):
            row.addWidget(*item)
        else:
            row.addWidget(item)
    layout.addLayout(row)
    return row


def theme(dark):
    if dark:
        bg, paper, text, muted, border = "#141d20", "#1c282c", "#eff4ed", "#acbfbe", "#35474b"
        soft, accent, amber, warm, hover = "#25463e", "#82daba", "#f4bf7a", "#493724", "#26373b"
    else:
        bg, paper, text, muted, border = "#f2f3ef", "#ffffff", "#203733", "#62726f", "#d9e0db"
        soft, accent, amber, warm, hover = "#e1f1e9", "#116044", "#904d10", "#fff2df", "#f2f7f4"
    app = QApplication.instance()
    palette = QPalette()
    for role, value in dict(Window=bg, WindowText=text, Text=text, Base=paper, AlternateBase=hover,
                            Button=paper, ButtonText=text, Highlight="#217459", HighlightedText="#ffffff",
                            ToolTipBase=paper, ToolTipText=text, PlaceholderText=muted, Light=border,
                            Mid=muted, Dark=border, Link=accent).items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(value))
    app.setPalette(palette)
    sans, serif = ui_support.font_stack("sans"), ui_support.font_stack("serif")
    down = ui_support.stylesheet_url(ROOT / "ui/down.svg")
    checked = ui_support.stylesheet_url(ROOT / "ui/checked.svg")
    app.setStyleSheet(f"""
    QWidget {{font: 13px {sans}; color:{text}}}
    QMainWindow, QDialog, QMessageBox {{background:{bg}}}
    QFrame#banner {{background:#123b33; border-bottom:2px solid #caa46b}}
    #brand {{font: 23px {serif}; color:white}}
    #tag {{font: 600 11px {sans};letter-spacing:2px;color:#e9c995}}
    #panel {{background:{paper};border:1px solid {border};border-radius:11px}}
    QTabWidget::pane {{border:0;padding-top:6px}}
    QTabBar::tab {{padding:7px 18px;color:{muted};font-weight:600;border-bottom:2px solid {border}}}
    QTabBar::tab:selected {{color:{accent};border-bottom:2px solid {accent}}}
    QTabBar::tab:hover {{background:{hover}}}
    QLabel#title {{font: 21px {serif}}}
    QLabel#muted {{color:{muted};font-size:12px}}
    QLabel#count {{color:{accent};background:{soft};border-radius:6px;font-weight:600;padding:3px 8px}}
    QPushButton,QComboBox,QLineEdit,QSpinBox,QDateEdit {{
        border:1px solid {border};background:{paper};border-radius:6px;
        min-height:22px;padding:5px 10px}}
    QComboBox,QSpinBox,QDateEdit {{padding-right:18px}}
    QComboBox::drop-down {{width:24px;border:none}}
    QComboBox::down-arrow {{image:url("{down}");width:12px;height:12px}}
    QComboBox#playlist {{font:600 16px {sans};min-height:26px}}
    QPushButton {{font-weight:600}}
    QPushButton:hover,QComboBox:hover,QPushButton:checked {{background:{soft};color:{accent}}}
    QLineEdit:focus,QComboBox:focus,QPushButton:focus,QSpinBox:focus,QDateEdit:focus {{border-color:{accent}}}
    QPushButton#launch {{background:#176548;color:white;border:none;padding:9px 24px;font-size:14px}}
    QPushButton#launch:hover {{background:#227f5d}}
    QPushButton#ghost {{background:transparent;color:{accent};border:0;padding:4px 6px}}
    QPushButton#ghost:hover {{background:{soft}}}
    QPushButton#warn,QLabel#warn {{background:{warm};color:{amber};border:0;padding:4px 10px;border-radius:6px}}
    QPushButton#warn:hover {{border:1px solid {amber};padding:3px 9px}}
    #banner QPushButton {{background:#214d44;color:white;border-color:#467167;padding:5px 14px}}
    #banner QPushButton:hover {{background:#326456}}
    #banner QPushButton::menu-indicator {{image:none;width:0}}
    QPushButton:disabled,QPushButton#launch:disabled,QComboBox:disabled {{color:{muted}; background:{border}}}
    QTreeWidget,QTextBrowser,QListView {{background:{paper};border:1px solid {border};border-radius:6px;outline:0}}
    QTreeWidget#mods {{border:0;border-radius:0;border-top:1px solid {border}}}
    QTreeWidget::item {{padding:4px}}
    QTreeWidget::item:selected,QListView::item:selected {{background:{soft};color:{accent}}}
    QCheckBox {{spacing:6px}}
    QCheckBox::indicator {{width:14px;height:14px;border:1px solid {muted};border-radius:3px;background:{paper}}}
    QCheckBox::indicator:checked {{background:#207557;border-color:#207557;image:url("{checked}")}}
    QMenu {{background:{paper};padding:5px;border:1px solid {border}}}
    QMenu::item {{padding:7px 24px 7px 12px;border-radius:4px}}
    QMenu::item:selected {{background:{soft};color:{accent}}}
    QMenu::separator {{height:1px;background:{border};margin:4px}}
    QMenu::item:disabled {{color:{muted}}}
    QToolTip {{background:{paper};color:{text};padding:5px;border:1px solid {border}}}
    QScrollBar:vertical {{background:{paper};width:10px;margin:0}}
    QScrollBar::handle:vertical {{background:{border};border-radius:4px;min-height:35px}}
    QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {{height:0}}
    QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {{background:transparent}}
    """)
    return tuple(map(QColor, (paper, text, muted, border, soft, accent, amber, hover, warm)))


@lru_cache(maxsize=300)
def thumbnail(path):
    if path:
        reader = QImageReader(str(path))
        size = reader.size()
        if size.isValid() and max(size.width(), size.height()) <= 10000:
            reader.setScaledSize(size.scaled(88, 88, Qt.KeepAspectRatioByExpanding))
            image = reader.read()
            if not image.isNull():
                return QPixmap.fromImage(image.copy((image.width()-88)//2, (image.height()-88)//2, 88, 88))
    return QIcon(str(ROOT / "ui/crest.svg")).pixmap(88, 88)


TEST_COLORS = {"Worked":"#26b96f", "Failed":"#e64b50", "Next":"#f3c528"}
TEST_LABELS = {"Worked": "test.worked", "Failed": "test.failed", "Next": "test.next"}


def test_label(status):
    return tr(TEST_LABELS.get(status, "test.untested"))


class Tiles(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(96, 96)

    def paint(self, painter, opt, index):
        grid = self.parent()
        owner = grid.owner
        key = index.data(KEY)
        color = TEST_COLORS.get(grid.status.get(key))
        tile = opt.rect.adjusted(4, 4, -4, -4)
        painter.save()
        painter.setClipRect(opt.rect)
        painter.fillRect(tile, owner.colors[0])
        off = key in owner.off
        if off:
            painter.setOpacity(0.45)
        painter.drawPixmap(tile, thumbnail(owner.manager.lib.thumbs.get(key)))
        painter.setOpacity(1)
        if color:
            tint = QColor(color)
            tint.setAlpha(72)
            painter.fillRect(tile, tint)
            painter.setPen(QPen(QColor(color), 4))
            painter.drawRect(tile.adjusted(2, 2, -2, -2))
        if opt.state & (QStyle.State_MouseOver | QStyle.State_HasFocus):
            painter.setPen(QPen(owner.colors[1], 1))
            painter.drawRect(tile.adjusted(-2, -2, 2, 2))
        tag = str(owner.positions[key])
        if owner.mod(key).get("missing"):
            tag = tr("grid.badge_missing", position=tag)
        elif off:
            tag = tr("grid.badge_off", position=tag)
        badge_font = QFont()
        badge_font.setFamilies(ui_support.font_families("sans"))
        badge_font.setPointSize(8)
        badge_font.setWeight(QFont.DemiBold)
        painter.setFont(badge_font)
        badge = QRect(tile.x()+5, tile.bottom()-21, painter.fontMetrics().horizontalAdvance(tag)+10, 17)
        painter.fillRect(badge, QColor(12, 24, 27, 210))
        painter.setPen(Qt.white)
        painter.drawText(badge, CENTER, tag)
        painter.restore()


class ModGrid(QListWidget):
    choose = Signal(str, bool)

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.ids = []
        self.status = {}
        self.setViewMode(QListWidget.IconMode)
        self.setMovement(QListWidget.Static)
        self.setResizeMode(QListWidget.Adjust)
        self.setGridSize(QSize(96, 96))
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setItemDelegate(Tiles(self))
        self.setAccessibleName(tr("grid.accessible"))

    def display(self, status, required):
        owner = self.owner
        if self.ids != owner.ids:
            self.clear()
            self.ids = owner.ids.copy()
            for key in self.ids:
                item = QListWidgetItem()
                item.setData(KEY, key)
                self.addItem(item)
        self.status = status
        for i, key in enumerate(self.ids):
            mod = owner.mod(key)
            state = tr("mod.missing" if mod.get("missing") else
                       "mod.disabled" if key in owner.off else "mod.enabled")
            text = tr("grid.tooltip", position=i+1, name=mod['name'], state=state, result=test_label(status.get(key)))
            if key in required:
                text += "\n" + tr("grid.required")
            item = self.item(i)
            item.setToolTip(text)
            item.setData(Qt.AccessibleTextRole, text)
        self.viewport().update()

    def mousePressEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if item and event.button() in (Qt.LeftButton, Qt.RightButton):
            self.setCurrentItem(item)
            self.choose.emit(item.data(KEY), event.button() == Qt.LeftButton)
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if self.currentItem() and event.key() in (Qt.Key_Space, Qt.Key_Delete):
            self.choose.emit(self.currentItem().data(KEY), event.key() == Qt.Key_Space)
            return
        super().keyPressEvent(event)


class Rows(QStyledItemDelegate):
    def __init__(self, tree):
        super().__init__(tree)
        self.tree = tree

    def sizeHint(self, option, index):
        return QSize(100, 64 if index.data(KEY) else 36)

    def paint(self, painter, opt, index):
        owner, right = self.tree.owner, self.tree.right
        paper, ink, muted, border, soft, accent, amber, hover, warm = owner.colors
        key = index.data(KEY)
        rect = opt.rect
        x, y, end = rect.left()+13, rect.top(), rect.right()
        painter.save()
        painter.setClipRect(rect)
        painter.setRenderHint(QPainter.Antialiasing)
        selected = opt.state & QStyle.State_Selected
        # Relation to the selected mod in the load order.
        current = owner.right.currentItem() if right and not selected else None
        chosen = current.data(0, KEY) if current and current.isSelected() else None
        wins = key in owner.loses_to.get(chosen, ())
        loses = key in owner.beats.get(chosen, ())
        painter.fillRect(rect, soft if selected else warm if wins else hover if loses or opt.state & QStyle.State_MouseOver else paper)
        if selected:
            painter.fillRect(rect.x(), y, 3, rect.height(), accent)

        def text(box, value, color, size=12, bold=False, align=LEFT):
            font = QFont()
            font.setFamilies(ui_support.font_families("sans"))
            font.setPixelSize(size)
            if bold:
                font.setWeight(QFont.DemiBold)
            painter.setFont(font)
            painter.setPen(color)
            painter.drawText(box, align, painter.fontMetrics().elidedText(value, Qt.ElideRight, box.width()))

        if not key:
            text(rect.adjusted(6, 0, -6, 0), index.data(), accent, 12, True)
            painter.restore()
            return
        mod = owner.mod(key)
        disabled = key in owner.off
        included = key in owner.positions
        missing = mod.get("missing")
        if right:
            text(QRect(x-5, y, 30, 64), str(owner.positions[key]), muted, align=CENTER)
            x += 34
        pic = QRect(x, y+11, 42, 42)
        mask = QPainterPath()
        mask.addRoundedRect(pic.toRectF(), 6, 6)
        painter.save()
        painter.setClipPath(mask)
        if right and disabled:
            painter.setOpacity(0.45)
        painter.drawPixmap(pic, thumbnail(owner.manager.lib.thumbs.get(key)))
        painter.restore()
        x += 54
        detail, detail_color = "", amber
        if right:
            if disabled:
                detail = tr("mod.disabled")
            elif wins or loses:
                detail = tr("conflicts.wins_selected" if wins else "conflicts.loses_selected")
                detail_color = amber if wins else accent
            elif key in owner.beats and key in owner.loses_to:
                detail = tr("conflicts.badge_both")
            elif key in owner.beats:
                detail, detail_color = tr("conflicts.badge_beats"), accent
            elif key in owner.loses_to:
                detail = tr("conflicts.badge_loses")
            stop = end-84
        else:
            stop = end-49
            if disabled:
                detail = tr("mod.disabled")
        if mod.get("pending") or mod.get("stale"):
            badge = QRect(stop-125, y+21, 120, 22)
            painter.setPen(Qt.NoPen)
            painter.setBrush(soft if mod.get("pending") else warm)
            painter.drawRoundedRect(badge, 5, 5)
            text(badge, tr("mod.pending" if mod.get("pending") else "mod.outdated"),
                 accent if mod.get("pending") else amber, 12, True, CENTER)
            stop -= 132
        info = tr("mod.local_info" if mod.get("local") else "mod.info",
                  uploader=mod.get("uploader",""), date=stamp(mod.get("updated")))
        text(QRect(x,y+10,stop-x,22), mod["name"], muted if disabled and right else ink, 14, True)
        if detail:
            font = QFont()
            font.setFamilies(ui_support.font_families("sans"))
            font.setPixelSize(12)
            font.setWeight(QFont.DemiBold)
            detail_width = min(QFontMetrics(font).horizontalAdvance(detail) + 12, max(59, stop-x))
            text(QRect(x,y+33,detail_width,20), detail, muted if disabled else detail_color,12,True)
            x += detail_width
        text(QRect(x,y+33,stop-x,20), tr("mod.missing_disk") if missing else info, amber if missing else muted)
        if right:
            cx = end-64
            painter.setPen(QPen(muted, 1.5) if disabled else Qt.NoPen)
            painter.setBrush(paper if disabled else QColor("#207557"))
            painter.drawRoundedRect(QRect(cx-9,y+23,18,18),4,4)
            if not disabled:
                painter.setPen(QPen(QColor("white"), 1.8))
                painter.drawLine(cx-5,y+32,cx-1,y+36)
                painter.drawLine(cx-1,y+36,cx+5,y+28)
        else:
            painter.setPen(QPen(border, 1) if not included else Qt.NoPen)
            painter.setBrush(soft if included else paper)
            painter.drawRoundedRect(QRect(end-39,y+18,28,28),6,6)
        text(QRect(end-40,y+14,30,35), "×" if right else "✓" if included else "+",
             muted if right or missing else accent, 19, False, CENTER)
        painter.setPen(border)
        painter.drawLine(rect.left()+12, rect.bottom(), end-12, rect.bottom())
        painter.restore()


class ModList(QTreeWidget):
    action = Signal(str, str)

    def __init__(self, owner, right=False):
        super().__init__()
        self.owner, self.right = owner, right
        self.setObjectName("mods")
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setIndentation(18)
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setItemDelegate(Rows(self))
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.popup)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setExpandsOnDoubleClick(False)

    def populate(self, groups):
        scroll = self.verticalScrollBar().value()
        current = self.currentItem()
        focus = current.data(0, KEY) if current else None
        expanded = {self.topLevelItem(i).data(0, KEY+1) for i in range(self.topLevelItemCount())
                    if self.topLevelItem(i).isExpanded()}
        self.setUpdatesEnabled(False)
        self.clear()
        self.setRootIsDecorated(None not in groups)
        for group, ids in groups.items():
            parent = self
            if group:
                parent = QTreeWidgetItem(self, [tr("library.group_count", group=group, count=len(ids))])
                parent.setData(0, KEY+1, group)
                parent.setExpanded(group in expanded)
            for key in ids:
                name = self.owner.mod(key)["name"]
                item = QTreeWidgetItem(parent, [name])
                item.setData(0, KEY, key)
                item.setFlags(item.flags() & ~Qt.ItemIsDropEnabled)
                if focus == key and (not group or group in expanded):
                    self.setCurrentItem(item)
        self.setUpdatesEnabled(True)
        self.verticalScrollBar().setValue(scroll)

    def zone(self, point):
        offset = self.viewport().width()-point.x()
        if offset < 46:
            return "remove" if self.right else "add"
        if self.right and offset < 86:
            return "toggle"
        return "details"

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        point = event.position().toPoint()
        item = self.itemAt(point)
        if item and (key := item.data(0, KEY)):
            op = self.zone(point)
            conflict = self.owner.conflict_tip(key) if self.right else ""
            pending = tr("details.pending") if self.owner.mod(key).get("pending") else ""
            outdated = self.owner.outdated(self.owner.mod(key))
            extra = "".join(f"\n\n{text}" for text in (pending, outdated, conflict) if text)
            item.setToolTip(0, {"remove":tr("mod.remove"), "toggle":tr("mod.toggle"),
                                "add":tr("mod.remove") if key in self.owner.positions else tr("mod.add"),
                                "details":tr("mod.tooltip", name=item.text(0)) + extra}[op])
            self.viewport().setCursor(Qt.PointingHandCursor if op != "details" else Qt.ArrowCursor)

    def mousePressEvent(self, event):
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        op = self.zone(pos)
        if item and event.button() == Qt.LeftButton:
            if not (key := item.data(0, KEY)):
                item.setExpanded(not item.isExpanded())
                return
            if op != "details":
                self.action.emit(op, key)
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if item and (key := item.data(0, KEY)):
            if self.zone(event.position().toPoint()) == "details":
                self.action.emit("details", key)

    def keyPressEvent(self, event):
        item = self.currentItem()
        if item and (key := item.data(0, KEY)):
            op = {Qt.Key_Return:"details", Qt.Key_Enter:"details", Qt.Key_Space:"toggle" if self.right else "add"}.get(event.key())
            if self.right:
                if event.key() == Qt.Key_Delete:
                    op = "remove"
                if event.modifiers() & Qt.AltModifier:
                    op = {Qt.Key_Up:"up", Qt.Key_Down:"down"}.get(event.key())
            if op:
                self.action.emit(op, key)
                return
        super().keyPressEvent(event)

    def popup(self, point):
        item = self.itemAt(point)
        if item and (key := item.data(0, KEY)):
            self.owner.context(key, self.viewport().mapToGlobal(point))

    def dropEvent(self, event):
        source = self.currentItem()
        if event.source() is not self or not source or not self.right:
            event.ignore()
            return
        key = source.data(0, KEY)
        target = self.itemAt(event.position().toPoint())
        dest = self.indexOfTopLevelItem(target) if target else self.topLevelItemCount()
        if target and event.position().y() > self.visualItemRect(target).center().y():
            dest += 1
        if dest > self.indexOfTopLevelItem(source):
            dest -= 1
        # The manager owns the order. Prevent Qt from deleting a second copy.
        event.ignore()
        self.owner.move_mod(key, dest)

