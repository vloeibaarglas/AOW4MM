"""Native directory selection shared by startup and the Folders button."""
from pathlib import Path

from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QLineEdit,
                               QVBoxLayout)
from aow4mm.i18n import tr
from aow4mm import locations
from aow4mm.ui.widgets import button, label, line


class FolderDialog(QDialog):
    def __init__(self, data, parent=None, message="", info=""):
        super().__init__(parent)
        self.setWindowTitle(tr("folders.window"))
        self.setMinimumWidth(660)
        self.resize(780, 450)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        layout.addWidget(label(tr("folders.title"), "title"))
        layout.addWidget(label(tr("folders.hint"), "muted"))
        self.message = label(message, "warn")
        self.message.setWordWrap(True)
        self.message.setVisible(bool(message))
        layout.addWidget(self.message)
        self.automatic = locations.discover()
        self.install = locations.discover_install() if locations.IS_LINUX else None
        try:
            saved = locations.overrides(data)
        except (ValueError, OSError, TypeError):
            saved = {}
        hints = [
            tr("folders.documents_hint"),
            tr("folders.game_hint"),
            tr("folders.workshop_hint"),
        ]
        self.fields, self.states = {}, {}
        for i, key in enumerate(locations.KEYS):
            status = label("", "muted")
            self.states[key] = status
            line(layout, label(tr(locations.LABEL_KEYS[i])), None, status)
            field = QLineEdit(saved.get(key, ""))
            field.setAccessibleName(tr(locations.LABEL_KEYS[i]))
            field.setClearButtonEnabled(True)
            self.fields[key] = field
            field.textChanged.connect(self.validate)
            line(layout, (field, 1), button(tr("folders.browse"), lambda key=key: self.browse(key)),
                 button(tr("folders.auto"), field.clear, tip=tr("folders.auto_hint")))
            layout.addWidget(label(hints[i], "muted"))
        if locations.IS_LINUX:
            # Optional Proton overrides, stored in folders.json as the
            # EXTRA_KEYS locations.overrides already understands. Blank
            # means auto-detect, exactly like the folder fields above.
            for key in locations.EXTRA_KEYS:
                status = label("", "muted")
                self.states[key] = status
                line(layout, label(tr(f"folders.{key}")), None, status)
                field = QLineEdit(saved.get(key, ""))
                field.setAccessibleName(tr(f"folders.{key}"))
                field.setClearButtonEnabled(True)
                self.fields[key] = field
                field.textChanged.connect(self.validate)
                line(layout, (field, 1),
                     button(tr("folders.browse"), lambda key=key: self.browse(key)),
                     button(tr("folders.auto"), field.clear,
                            tip=tr("folders.auto_hint")))
                layout.addWidget(label(tr(f"folders.{key}_hint"), "muted"))
        if info:
            text = label(info, "muted")
            text.setWordWrap(True)
            layout.addWidget(text)
        layout.addStretch()
        actions = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save_button = actions.button(QDialogButtonBox.Save)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        line(layout, button(tr("folders.detect"), self.reset), None, actions)
        self.update_auto()

    def update_auto(self):
        for key, path in zip(locations.KEYS, self.automatic):
            self.fields[key].setPlaceholderText(str(path))
        if self.install is not None:
            for key in locations.EXTRA_KEYS:
                value = getattr(self.install, key)
                self.fields[key].setPlaceholderText(str(value) if value else "")
        self.validate()

    def reset(self):
        self.automatic = locations.discover()
        if locations.IS_LINUX:
            self.install = locations.discover_install()
        for field in self.fields.values():
            field.clear()
        self.update_auto()

    def browse(self, key):
        field = self.fields[key]
        start = Path(field.text() or field.placeholderText())
        while not start.is_dir() and start != start.parent:
            start = start.parent
        label_key = (locations.LABEL_KEYS[locations.KEYS.index(key)]
                     if key in locations.KEYS else f"folders.{key}")
        title = tr("folders.select", folder=tr(label_key))
        start = str(start) if start.is_dir() else str(Path.home())
        if key == "proton":
            chosen = QFileDialog.getOpenFileName(self, title, start)[0]
        else:
            chosen = QFileDialog.getExistingDirectory(self, title, start)
        if chosen:
            field.setText(str(Path(chosen)))

    def validate(self):
        self.manual = {k: field.text().strip().strip('"') for k, field in self.fields.items()
                       if field.text().strip().strip('"')}
        paths = locations.resolve(self.automatic, self.manual)
        checks = (locations.valid_documents, locations.valid_game, locations.valid_workshop)
        for key, path, check in zip(locations.KEYS, paths, checks):
            if key not in self.manual:
                self.fields[key].setPlaceholderText(str(path))
            self.fields[key].setToolTip(str(path))
            if path.is_absolute() and check(path):
                status = tr("folders.manual") if key in self.manual else tr("folders.detected")
            elif key == "workshop" and key not in self.manual:
                status = tr("folders.no_downloads")
            else:
                status = tr("folders.unrecognized")
            self.states[key].setText(status)
        # Prefix/Proton overrides never block saving: a wrong value falls
        # back to discovery, and the status line says so.
        for key in locations.EXTRA_KEYS:
            if key not in self.fields:
                continue
            value = self.manual.get(key, "")
            if not value:
                status = tr("folders.detected")
            elif key == "prefix" and (Path(value).expanduser() / "drive_c").is_dir():
                status = tr("folders.manual")
            elif key == "proton" and Path(value).expanduser().is_file():
                status = tr("folders.manual")
            else:
                status = tr("folders.unrecognized")
            self.states[key].setText(status)
        self.save_button.setEnabled(not locations.problems(paths, self.manual))

