"""Linux launch options: launch route, Gamescope and Proton upscaler upgrades."""
import shutil

from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QLineEdit,
                               QSpinBox, QVBoxLayout, QWidget)

from aow4mm.i18n import tr
from aow4mm import platform_support
from aow4mm.ui.widgets import combo, label, line


def number(value, high, low=0):
    widget = QSpinBox()
    widget.setRange(low, high)
    widget.setValue(value)
    widget.setButtonSymbols(QSpinBox.NoButtons)
    return widget


def choice(prefix, values, current):
    widget = combo([])
    for value in values:
        widget.addItem(tr(f"{prefix}.{value}"), value)
    widget.setCurrentIndex(widget.findData(current))
    return widget


def note(text):
    widget = label(text, "muted")
    widget.setWordWrap(True)
    return widget


class LaunchDialog(QDialog):
    def __init__(self, prefs, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("options.title"))
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        self.backend = choice("launch.backend", platform_support.BACKENDS, prefs["launch_backend"])
        line(layout, label(tr("launch.backend")), (self.backend, 1))
        self.applaunch = note(tr("options.applaunch_note"))
        layout.addWidget(self.applaunch)

        self.direct = QWidget()  # everything the Steam route cannot pass on
        layout.addWidget(self.direct)
        direct = QVBoxLayout(self.direct)
        direct.setContentsMargins(0, 0, 0, 0)
        direct.setSpacing(12)
        self.gamescope = QCheckBox(tr("options.gamescope"))
        self.gamescope.setChecked(prefs["gamescope"])
        direct.addWidget(self.gamescope)
        if not shutil.which("gamescope"):
            direct.addWidget(note(tr("options.gamescope_missing")))
        self.scaling = QWidget()
        direct.addWidget(self.scaling)
        form = QFormLayout(self.scaling)
        form.setContentsMargins(22, 0, 0, 0)
        form.setVerticalSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        width, height = prefs["gamescope_width"], prefs["gamescope_height"]
        if not (width and height):
            # Gamescope falls back to 1280x720 without an explicit size. The
            # screen's own ratio is rounded up under fractional Wayland
            # scaling; the window's is exact.
            ratio = (parent or self).devicePixelRatioF()
            screen = (parent or self).screen().size()
            width, height = round(screen.width() * ratio), round(screen.height() * ratio)
        self.width_box = number(width, platform_support.MAX_PIXELS, 320)
        self.height_box = number(height, platform_support.MAX_PIXELS, 200)
        size = QWidget()
        size_row = QVBoxLayout(size)
        size_row.setContentsMargins(0, 0, 0, 0)
        line(size_row, (self.width_box, 1), label("×"), (self.height_box, 1))
        self.scale = choice("options.scale", platform_support.RENDER_SCALES, prefs["gamescope_scale"])
        self.filter = choice("options.filter", platform_support.FILTERS, prefs["gamescope_filter"])
        self.sharpness = number(prefs["gamescope_sharpness"], 20)
        self.fps = number(prefs["gamescope_fps"], 999)
        self.fps.setSpecialValueText(tr("options.fps_auto"))
        self.window_mode = choice("options.window", platform_support.WINDOW_MODES, prefs["gamescope_window"])
        self.args = QLineEdit(prefs["gamescope_args"])
        self.args.setPlaceholderText(tr("options.args_example"))
        for key, field in [("output", size), ("scale", self.scale), ("filter", self.filter),
                           ("sharpness", self.sharpness), ("fps", self.fps),
                           ("window", self.window_mode), ("args", self.args)]:
            form.addRow(tr(f"options.{key}"), field)
        self.render_note = note("")
        direct.addWidget(self.render_note)

        self.upscaler = choice("options.upscaler", platform_support.UPSCALERS, prefs["upscaler"])
        line(direct, label(tr("options.upscaler")), (self.upscaler, 1))
        direct.addWidget(note(tr("options.upscaler_note")))
        layout.addStretch()
        self.problem = label(tr("options.invalid"), "warn")
        self.problem.setWordWrap(True)
        layout.addWidget(self.problem)
        actions = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save_button = actions.button(QDialogButtonBox.Save)
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)

        for signal in (self.backend.currentIndexChanged, self.gamescope.toggled,
                       self.width_box.valueChanged, self.height_box.valueChanged,
                       self.scale.currentIndexChanged, self.filter.currentIndexChanged,
                       self.args.textChanged):
            signal.connect(self.update_state)
        self.update_state()
        # Wrapped notes need their real height, which the size hint understates.
        self.resize(620, layout.totalHeightForWidth(620))

    def update_state(self):
        steam = self.backend.currentData() == "applaunch"
        self.applaunch.setVisible(steam)
        self.direct.setEnabled(not steam)
        self.scaling.setEnabled(self.gamescope.isChecked())
        self.sharpness.setEnabled(self.filter.currentData() in platform_support.SHARPENING_FILTERS)
        width, height = platform_support.render_size(
            self.width_box.value(), self.height_box.value(), self.scale.currentData())
        self.render_note.setText(tr("options.render", width=width, height=height))
        valid = platform_support.LAUNCH_CHECKS["gamescope_args"](self.args.text())
        self.problem.setVisible(not valid)
        self.save_button.setEnabled(valid)

    def values(self):
        """Settings changes for Manager.settings()."""
        return dict(
            launch_backend=self.backend.currentData(),
            gamescope=self.gamescope.isChecked(),
            gamescope_width=self.width_box.value(), gamescope_height=self.height_box.value(),
            gamescope_scale=self.scale.currentData(), gamescope_filter=self.filter.currentData(),
            gamescope_sharpness=self.sharpness.value(), gamescope_fps=self.fps.value(),
            gamescope_window=self.window_mode.currentData(), gamescope_args=self.args.text().strip(),
            upscaler=self.upscaler.currentData())
