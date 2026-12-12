"""Native, offline design library. No selection applies until the Apply button is pressed."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog,
                              QLabel, QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget)

from core import design_presets as presets, effects
from core import custom_colours
from core import alpha as core_alpha
from core.feature_panels import SETTING_ROWS
from core.i18n import N_, tr
from core.design_library_flow import NOTICE, FOLLOW_NOTICE, Flow as SharedFlow
from effect_previews import EffectStill
from app_config import palette_colours
import theme
import pages_win


class Flow(SharedFlow):
    def changes(self, value):
        current = self.read()
        before = presets.settings_values(presets.from_settings(current, "current",
            palette=self.palette(current.get("glow_colour", "colourful"))))
        before["surprise_style"] = current.get("surprise_style", False)
        after = presets.settings_values(value)
        labels = {"glow_style": tr("Style"), "glow_colour": tr(SETTING_ROWS["colour-palette"]["title"]),
                  "effect_pace": tr("Length"), "effect_size_fraction": tr("Size"),
                  "shortcut_arrival_style": tr("Shortcut & menu arrival"),
                  "shortcut_colour": f"{tr('Shortcut')} · {tr('Colour')}", "surprise_style": tr("Shuffle styles")}

        def display(key, item):
            if key == "effect_pace":
                return effects.format_pace(item) + "×"
            if key == "effect_size_fraction":
                return f"{item * 100:g}%"
            if key == "surprise_style":
                return tr("On") if item else tr("Off")
            if key in {"glow_colour", "shortcut_colour"}:
                if item == "match":
                    return tr("Same as crossing")
                custom = custom_colours.parse(item)
                for _group, choices in pages_win.colour_groups():
                    for colour, name in choices:
                        if colour == item or (custom and custom["angle"] == 0
                                              and list(self.palette(colour)) == custom["stops"]):
                            return tr(name)
                if custom:
                    return ", ".join(custom["stops"]) + (f" · {custom['angle']}°" if len(custom["stops"]) > 1 else "")
                return item
            groups = pages_win.style_groups() if key == "glow_style" else effects.switch_style_groups()
            return next((tr(entry[1]) for _group, entries in groups for entry in entries if entry[0] == item), item)

        return "\n".join(f"{label}: {display(key, before[key])} → {display(key, after[key])}"
                         for key, label in labels.items() if before[key] != after[key]) or tr("Current choices stay in place.")


class LibraryDialog(QDialog):
    WIDTH = 620

    def __init__(self, parent, flow, capability):
        super().__init__(parent)
        self.flow, self.entry, self.preview = flow, None, None
        self.setWindowTitle(core_alpha.titled(tr("Saved designs")))
        self.setFont(theme.font(theme.TYPE["body"]))
        body = QVBoxLayout(self)
        body.setContentsMargins(20, 20, 20, 16)
        body.setSpacing(12)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        self.body = QVBoxLayout(content)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(12)
        self.scroll.setWidget(content)
        body.addWidget(self.scroll, 1)
        # The chosen design and what applying it changes read first; the standing notes read last.
        self.choice = QComboBox()
        self.choice.setAccessibleName(tr("Saved design"))
        self.body.addWidget(self.choice)
        self.choice.currentIndexChanged.connect(self.selected)
        self.metadata = self.label("")
        self.details = self.label("")
        self.preview_box = QVBoxLayout()
        self.body.addLayout(self.preview_box)
        self.error = self.label("")
        self.label(tr(NOTICE), "note")
        self.label(capability, "note")
        self.follow = self.label(tr(FOLLOW_NOTICE) if flow.locked() else tr("Local library · available offline"), "note")
        self.body.addStretch(1)
        self.buttons = {}
        # The first row acts on the chosen design. The second adds a design or closes the window.
        for names in ((N_("Apply"), N_("Undo"), N_("Rename"), N_("Export"), N_("Remove")),
                      (N_("Save current"), N_("Import"))):
            row = QHBoxLayout()
            row.setSpacing(8)
            captions = {
                "Save current": N_("Save current design…"),
                "Undo": N_("Undo last design application"),
                "Import": N_("Import design…"),
                "Export": N_("Export design…"),
                "Remove": N_("Remove saved design…"),
            }
            for name in names:
                button = QPushButton(tr(captions.get(name, name)))
                button.clicked.connect(lambda _checked=False, action=name: self.action(action))
                if name == "Import":
                    button.setToolTip(tr("Adds a .beamerdesign file to this library. Apply it separately."))
                if name == "Export":
                    button.setToolTip(tr("Choose sharing terms, then save a .beamerdesign file."))
                self.buttons[name] = button
                row.addWidget(button)
            row.addStretch(1)
            body.addLayout(row)
        # Return opened "Save current" when it was the first button made; it still does.
        self.buttons["Save current"].setDefault(True)
        close = QPushButton(tr("Close"))
        close.clicked.connect(self.accept)
        row.addWidget(close)
        self.refresh()

    def label(self, text, role="body"):
        label = QLabel(text)
        label.setProperty("vernier", role)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.addWidget(label)
        if not text:
            label.hide()
        return label

    @theme.qt_override
    def showEvent(self, event):
        super().showEvent(event)
        # The style sheet has set the text sizes by now, so the first measure can be corrected.
        self._fit(grow_only=False)

    def _fit(self, grow_only=True):
        """The window is as tall as what it shows, up to 720: at a fixed 620 by 720 an empty
        library was a mostly blank window. An open window only grows, so it never jumps shorter."""
        margins = self.layout().contentsMargins()
        width = max(self.WIDTH, self.minimumSizeHint().width(), self.width() if self.isVisible() else 0)
        content = self.body.totalHeightForWidth(width - margins.left() - margins.right())
        chrome = self.layout().totalSizeHint().height() - self.scroll.sizeHint().height()
        height = min(720, content + chrome)
        if not grow_only or height > self.height():
            self.resize(width, height)

    def refresh(self, selected=None):
        self.entries = self.flow.library.list()
        self.choice.blockSignals(True)
        self.choice.clear()
        for entry in self.entries:
            self.choice.addItem(entry["preset"]["name"], entry["id"])
        if selected:
            self.choice.setCurrentIndex(max(0, self.choice.findData(selected)))
        # An empty list is a blank field with a chevron; the line below already says there are none.
        self.choice.setVisible(bool(self.entries))
        self.choice.blockSignals(False)
        self.selected()

    def selected(self, *_args):
        index = self.choice.currentIndex()
        self.entry = self.entries[index] if index >= 0 else None
        if self.preview:
            self.preview_box.removeWidget(self.preview)
            self.preview.deleteLater()
            self.preview = None
        value = self.entry["preset"] if self.entry else None
        self._say(self.metadata, tr("{name}\nCreator: {author}\nLicence: {licence}").format(
            name=value['name'], author=value.get('author', tr("Not supplied")),
            licence=value.get('licence', tr("Private use · no redistribution permission")))
            if value else tr("No saved designs. Save your current choices or import a .beamerdesign file."))
        self._say(self.details, self.flow.changes(value) if value else "")
        if value:
            settings = presets.settings_values(value)
            self.preview = EffectStill(settings["glow_style"], palette_colours(settings["glow_colour"]))
            self.preview.pace = settings["effect_pace"]
            self.preview.effect_size = settings["effect_size"]
            self.preview.effect_size_fraction = settings["effect_size_fraction"]
            self.preview.setAccessibleName(tr("Still preview of selected crossing design"))
            self.preview_box.addWidget(self.preview)
        for name in ("Rename", "Export", "Remove"):
            self.buttons[name].setEnabled(value is not None)
        self.buttons["Apply"].setEnabled(value is not None and not self.flow.locked())
        self.buttons["Undo"].setEnabled(self.flow.snapshot is not None and not self.flow.locked())
        self._fit()

    def _say(self, label, text):
        # An empty line still took its row and the gap after it.
        label.setText(text)
        label.setVisible(bool(text))

    def action(self, name):
        try:
            self._action(name)
            self._say(self.error, "")
        except (OSError, ValueError, TypeError) as error:
            self._say(self.error, str(error))
            self._fit()

    def _text_dialog(self, title, caption, confirm, *, initial=""):
        dialog = QInputDialog(self)
        dialog.setWindowTitle(title)
        dialog.setLabelText(caption)
        dialog.setTextValue(initial)
        dialog.setOkButtonText(confirm)
        return dialog.textValue() if dialog.exec() else None

    def _action(self, name):
        entry = self.entry
        if name == "Save current":
            title = self._text_dialog(tr("Save current design"), tr("Design name"), tr("Continue"))
            if title is None:
                return
            author = self._text_dialog(tr("Save current design"), tr("Creator (optional)"), tr("Save design"))
            if author is not None:
                self.refresh(self.flow.save(title, author)["id"])
        elif name == "Import":
            path, _filter = QFileDialog.getOpenFileName(self, tr("Import design"), "", tr("Beamer design") + " (*.beamerdesign)")
            if path:
                self.refresh(self.flow.library.save(presets.read_file(path))["id"])
        elif name == "Rename" and entry:
            title = self._text_dialog(tr("Rename design"), tr("Design name"), tr("Rename design"),
                                      initial=entry["preset"]["name"])
            if title is not None:
                self.flow.library.rename(entry["id"], title)
                self.refresh(entry["id"])
        elif name == "Apply" and entry:
            self.flow.apply(entry["preset"])
            self.selected()
        elif name == "Undo":
            self.flow.undo()
            self.selected()
        elif name == "Remove" and entry:
            message = (tr('Remove this design and use built-in Glow on this computer?') if self.flow.is_active(entry["preset"])
                       else tr("Remove this saved design? Current choices stay in place."))
            dialog = QMessageBox(QMessageBox.Icon.Warning, tr("Remove design"), message,
                                 QMessageBox.StandardButton.Cancel, self)
            remove = dialog.addButton(tr("Remove saved design"), QMessageBox.ButtonRole.DestructiveRole)
            dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
            dialog.exec()
            accepted = dialog.clickedButton() is remove
            dialog.deleteLater()
            if accepted:
                self.flow.delete(entry)
                self.refresh()
        elif name == "Export" and entry:
            terms = [entry["preset"]["licence"]] if "licence" in entry["preset"] else list(presets.LICENCES)
            dialog = QInputDialog(self)
            dialog.setWindowTitle(tr("Sharing terms"))
            dialog.setLabelText(tr("Keep any existing terms. If none are given, choose whether to allow others to share the file."))
            dialog.setComboBoxItems(terms)
            dialog.findChild(QComboBox).setCurrentIndex(-1)
            dialog.setOkButtonText(tr("Choose export location…"))
            if not dialog.exec() or not (licence := dialog.textValue()):
                return
            path, _filter = QFileDialog.getSaveFileName(self, tr("Export design"), "design.beamerdesign", tr("Beamer design") + " (*.beamerdesign)")
            if path:
                presets.write_file(path, entry["preset"], licence=licence)
