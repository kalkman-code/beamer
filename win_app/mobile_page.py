"""The Mobile workbench: phone connection, phone drop zone and desktop shortcuts."""
from __future__ import annotations
from copy import deepcopy
from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QBoxLayout, QButtonGroup, QComboBox, QDialog, QDialogButtonBox, QFrame,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QSizePolicy, QVBoxLayout, QWidget,
)
import theme
import widgets
import tokens
from app_config import ConfigError
from core import alpha as core_alpha
from core import i18n
from core import desktop_shortcuts_wire
from core import phone_layout
from core import phone_zone
from core import mobile_access
from core import feature_flags, protocol
from core import reverse_desktop
from core.i18n import N_, tr

ICONS = phone_layout.ICONS
ICON_PATHS = {
    'app': '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 8h18M8 8v13"/>',
    'browser': '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c5 5 5 13 0 18-5-5-5-13 0-18"/>',
    'copy': '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 8V3H3v13h5"/>',
    'paste': '<path d="M8 4H4v17h16V4h-4"/><rect x="8" y="2" width="8" height="5" rx="1"/>',
    'cut': '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="m8 8 12 13M8 16 20 3"/>',
    'undo': '<path d="m8 3-5 5 5 5M3 8h10a7 7 0 0 1 0 14"/>',
    'redo': '<path d="m16 3 5 5-5 5M21 8H11a7 7 0 0 0 0 14"/>',
    'keyboard': '<rect x="2" y="5" width="20" height="14" rx="2"/><path d="M5 9h2m3 0h2m3 0h2m-12 4h2m3 0h2m3 0h4M7 16h10"/>',
    'text': '<path d="M3 4h18M12 4v17M7 21h10"/>',
    'folder': '<path d="M2 6h8l2 3h10l-2 12H2zM2 6V3h8l2 3h8v3"/>',
    'media': '<path d="m8 3 13 9-13 9z"/>',
    'window': '<rect x="2" y="3" width="20" height="18" rx="2"/><path d="M2 8h20M5 5h1m2 0h1"/>',
    'arrow': '<path d="M3 12h18m-8-8 8 8-8 8"/>',
    'star': '<path d="m12 2 3 7 7 1-5 5 1 7-6-4-6 4 1-7-5-5 7-1z"/>',
    'code': '<path d="m8 5-6 7 6 7m8-14 6 7-6 7m-3-17-2 20"/>',
    'terminal': '<rect x="2" y="3" width="20" height="18" rx="2"/><path d="m5 8 4 4-4 4m7 0h6"/>',
}


def _open_url(url):
    return QDesktopServices.openUrl(QUrl(url))


def _icon_pixmap(path, stroke):
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
        f'fill="none" stroke="{stroke}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">'
        f'{path}</svg>'
    )
    pixmap = QPixmap()
    pixmap.loadFromData(svg.encode(), 'SVG')
    return pixmap


def tile_icon(name, colour, selected=None):
    """`selected` strokes the checked state, which a choice tile fills with the ink colour."""
    colours = {
        'blue': '#559ce6' if theme.is_dark() else '#185f9f',
        'green': '#65b88b' if theme.is_dark() else '#256940',
        'yellow': theme.colour('amber'),
        'red': theme.colour('fault'),
        'violet': '#b18ce4' if theme.is_dark() else '#7044a1',
        'cyan': theme.colour('signal'),
        'white': theme.colour('ink'),
    }
    stroke = colours.get(colour, theme.colour('ink'))
    path = ICON_PATHS.get(name, ICON_PATHS['keyboard'])
    icon = QIcon(_icon_pixmap(path, stroke))
    if selected is not None:
        icon.addPixmap(_icon_pixmap(path, selected), QIcon.Mode.Normal, QIcon.State.On)
    return icon


def title(value):
    return str(value).replace('_', ' ').capitalize()


def button(text, callback, name=None, role='small'):
    control = widgets.ActionButton(tr(text))
    control.setProperty('vernier', role)
    control.setMinimumHeight(30)
    control.setAccessibleName(tr(text))
    if name:
        control.setObjectName(name)
    control.clicked.connect(lambda _checked=False: callback())
    return control


def combo(name):
    control = QComboBox()
    control.setObjectName(name)
    control.setAccessibleName(tr(name.replace('_', ' ')))
    control.setMinimumWidth(0)
    control.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    return control


class MobileAccessPage(QWidget):
    """The download stage and the open phone controls share the page's scroll."""

    def __init__(self, options, has_paired, parent=None):
        super().__init__(parent)
        from machines_win import QrView
        import qr_code

        self.setObjectName('mobile_access_page')
        self._has_paired = has_paired
        self.download = QWidget()
        self.download.setObjectName('mobile_download')
        self.download.setProperty('vernier', 'plain')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(24)
        stage = QVBoxLayout(self.download)
        stage.setContentsMargins(0, 0, 0, 0)
        frame = QFrame()
        frame.setObjectName('mobile_download_stage')
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(20, 20, 20, 20)
        self.qr = QrView()
        self.qr.setObjectName('mobile_download_qr')
        self.qr.setAccessibleName(tr('Get Beamer Pocket'))
        self.qr.setAccessibleDescription(mobile_access.DOWNLOAD_URL)
        self.qr.set_rows(qr_code.modules(mobile_access.DOWNLOAD_URL) or [])
        words = QWidget()
        words.setMinimumWidth(220)
        words.setProperty('vernier', 'plain')
        words_layout = QVBoxLayout(words)
        words_layout.setContentsMargins(0, 0, 0, 0)
        words_layout.setSpacing(6)
        heading = widgets.label(tr('Get Beamer Pocket'), 'body', wrap=True)
        heading.setFont(theme.font(theme.TYPE['body'], 700))
        words_layout.addWidget(heading)
        self.download_description = widgets.label(
            tr('Use your phone as the trackpad and keyboard for this computer.'), 'note', wrap=True)
        words_layout.addWidget(self.download_description)
        self.download_note = widgets.label(
            tr("Pocket for iPhone and Android is in an invited test. Scan the code with your phone's camera to ask for a place."), 'note', wrap=True)
        words_layout.addWidget(self.download_note)
        words_layout.addSpacing(4)
        address_text = mobile_access.DOWNLOAD_URL.removeprefix('https://').rstrip('/')
        self.address = widgets.label(address_text, 'note-quiet', wrap=True)
        self.address.setTextFormat(Qt.TextFormat.RichText)
        self.address.refresh_colours = lambda: self.address.setText(
            '<a href="{}" style="color: {};">{}</a>'.format(
                mobile_access.DOWNLOAD_URL, theme.colour('signal'), address_text))
        self.address.refresh_colours()
        self.address.setOpenExternalLinks(False)
        self.address.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse
                                             | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.address.linkActivated.connect(lambda _href: _open_url(mobile_access.DOWNLOAD_URL))
        self.address.setAccessibleName(tr('Address of Beamer Pocket'))
        words_layout.addWidget(self.address)
        words_layout.addStretch(1)
        stage_layout = widgets.SideBySide(self.qr, words, gap=20)
        stage_layout.layout().setStretch(0, 0)
        stage_layout.layout().setStretch(1, 1)
        frame_layout.addWidget(stage_layout)
        stage.addWidget(frame)
        self.stage_frame = frame
        self.options = options
        layout.addWidget(self.download)
        layout.addWidget(self.options)
        self.refresh()

    def grouped(self):
        """Unpaired, the code that gets Pocket opens the Phones card, over Pair a phone: one
        section, not a bordered stage above a separate Phones card."""
        frame = self.stage_frame
        frame.setObjectName('mobile_download_grouped')
        frame.setProperty('vernier', 'plain')
        frame.layout().setContentsMargins(0, 0, 0, 0)
        stage = self.download.layout()
        stage.setSpacing(12)
        stage.addWidget(widgets.rule(vertical=False))
        self.layout().removeWidget(self.download)
        self.options.connection_module.layout().insertWidget(0, self.download)
        self.refresh()

    def refresh(self):
        self._paired = bool(self._has_paired())
        self.download.setVisible(not self._paired)
        self.options.refresh()

class ShortcutDialog(QDialog):
    def __init__(self, item=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr('Edit shortcut' if item else 'Add shortcut'))
        self.setObjectName('desktop_shortcut_editor')
        self.value = None
        self._item = deepcopy(item) if item else desktop_shortcuts_wire.new_shortcut(
            tr('Shortcut'), 'keyboard', {'key': 'a', 'modifiers': []})
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        self.heading = widgets.label(self.windowTitle(), 'heading', wrap=True)
        self.heading.setFont(theme.font(tokens.TYPE['page_title'], 600))
        layout.addWidget(self.heading)

        self.name = QLineEdit(item['name'] if item else '')
        self.name.setMaxLength(desktop_shortcuts_wire.MAX_NAME)
        self.name.setObjectName('shortcut_name')
        self.name.setAccessibleName(tr('Name'))
        name_label = widgets.label(tr('Name'), 'note')
        name_label.setBuddy(self.name)
        layout.addWidget(name_label)
        layout.addWidget(self.name)

        layout.addWidget(widgets.label(tr('Symbol'), 'note'))
        symbols = QGridLayout()
        symbols.setSpacing(6)
        self.symbols = QButtonGroup(self)
        self.symbols.setExclusive(True)
        self.icon_buttons = {}
        for index, icon in enumerate(ICON_PATHS):
            control = button(title(icon), lambda: None, f'shortcut_icon_{icon}', role='choice')
            control.setText('')
            control.setIcon(tile_icon(icon, 'white', selected=theme.selected_ink()))
            control.setIconSize(QSize(24, 24))
            control.setToolTip(tr(title(icon)))
            control.setCheckable(True)
            self.symbols.addButton(control)
            self.icon_buttons[icon] = control
            symbols.addWidget(control, index // 4, index % 4)
        self.icon_buttons[self._item['icon']].setChecked(True)
        layout.addLayout(symbols)

        layout.addWidget(widgets.label(tr('Modifiers'), 'note'))
        modifiers = QGridLayout()
        modifiers.setSpacing(6)
        self.modifiers = {}
        self.modifier_layout = modifiers
        for index, (value, label) in enumerate((('primary', N_('Primary (Ctrl)')), ('cmd', N_('Win')),
                                                 ('ctrl', N_('Ctrl')), ('alt', N_('Alt')), ('shift', N_('Shift')))):
            control = button(label, lambda: None, f'shortcut_modifier_{value}', role='choice')
            control.setCheckable(True)
            control.setChecked(value in self._item['chord']['modifiers'])
            self.modifiers[value] = control
            modifiers.addWidget(control, index // 3, index % 3)
            modifiers.setColumnStretch(index % 3, 1)
            control.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for control in self.modifiers.values():
            control.ensurePolished()
        button_width = max(max(control.sizeHint().width(),
                               control.fontMetrics().horizontalAdvance(control.text()) + 32)
                           for control in self.modifiers.values())
        for control in self.modifiers.values():
            control.setMinimumWidth(button_width)
        layout.addLayout(modifiers)

        self.key = QLineEdit()
        self.key.setMaxLength(1)
        self.key.setObjectName('shortcut_character')
        self.key.setAccessibleName(tr('Character key'))
        character_label = widgets.label(tr('Character key'), 'note')
        character_label.setBuddy(self.key)
        layout.addWidget(character_label)
        layout.addWidget(self.key)
        self.named_key = combo('shortcut_named_key')
        self.named_key.setAccessibleName(tr('Named key'))
        self.named_key.addItem(tr('Use character key'), None)
        for key in desktop_shortcuts_wire.NAMED_KEYS:
            self.named_key.addItem(tr(desktop_shortcuts_wire.chord_text({'key': key, 'modifiers': []})), key)
        named_label = widgets.label(tr('Or choose a named key'), 'note')
        named_label.setBuddy(self.named_key)
        layout.addWidget(named_label)
        layout.addWidget(self.named_key)
        key = self._item['chord']['key'] if item else ''
        if key in desktop_shortcuts_wire.NAMED_KEYS:
            self.named_key.setCurrentIndex(self.named_key.findData(key))
        else:
            self.key.setText(key)
        self.error = widgets.label('', 'note', wrap=True)
        self.error.setObjectName('shortcut_error')
        self.error.setAccessibleName(tr('Shortcut validation'))
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        self.save_button.setText(tr('Save'))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr('Cancel'))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.name.textChanged.connect(self._validate)
        self.key.textChanged.connect(self._character_changed)
        self.named_key.currentIndexChanged.connect(self._named_key_changed)
        self.symbols.buttonToggled.connect(self._validate)
        for control in self.modifiers.values():
            control.toggled.connect(self._validate)
        self._validate()

    def _character_changed(self, text):
        if text:
            self.named_key.setCurrentIndex(0)
        self._validate()

    def _named_key_changed(self):
        if self.named_key.currentData() is not None:
            self.key.clear()
        self._validate()

    def _validate(self, *_args):
        icon = next(name for name, control in self.icon_buttons.items() if control.isChecked())
        try:
            self.value = desktop_shortcuts_wire.shortcut({
                'id': self._item['id'], 'name': self.name.text(), 'icon': icon,
                'chord': {'key': self.named_key.currentData() or self.key.text(),
                          'modifiers': [name for name in desktop_shortcuts_wire.MODIFIERS
                                        if self.modifiers[name].isChecked()]},
            })
        except ValueError as exc:
            self.value = None
            self.error.setText(str(exc))
        else:
            self.error.setText('')
        self.save_button.setEnabled(self.value is not None)

    @theme.qt_override
    def accept(self):
        self._validate()
        if self.value is not None:
            super().accept()


class _PhoneZonePreviewFrame(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.screen_rect = (0.0, 0.0, 1.0, 1.0)
        self.aspect_ratio = phone_zone.preview_aspect_ratio(None, ())
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    @theme.qt_override
    def heightForWidth(self, width):
        return max(2, round((width - 2) / self.aspect_ratio) + 2)

    def set_aspect_ratio(self, ratio):
        if self.aspect_ratio != ratio:
            self.aspect_ratio = ratio
            self.updateGeometry()

    @theme.qt_override
    def paintEvent(self, event):
        super().paintEvent(event)
        sx, sy, sw, sh = self.screen_rect
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(theme.colour('edge')), 1))
        painter.setBrush(QColor(theme.colour('panel')))
        painter.drawRoundedRect(QRectF(sx, sy, sw, sh), 5, 5)


class MobilePage(QWidget):
    """Phone connection, phone drop zone and desktop shortcuts surface for Qt."""

    def __init__(self, controller_or_parent=None, parent=None, *, phone_zone_state=None,
                 update_phone_zone=None, has_paired=None, pair=None,
                 mobile_shortcuts=None, update_mobile_shortcuts=None,
                 reverse_offers=None, reverse_action=None):
        if isinstance(controller_or_parent, QWidget) and parent is None:
            parent = controller_or_parent
            self.controller = None
        else:
            self.controller = controller_or_parent
        super().__init__(parent)
        self._ready = False
        self._pairing_open = False
        self._pair_callback = pair
        self._reverse_offers = reverse_offers
        self._reverse_action = reverse_action
        self._reverse_signature = None
        self._has_paired = has_paired or (
            lambda: bool(self.controller and hasattr(self.controller, 'snapshot')
                         and self.controller.snapshot().get('devices'))
        )
        self._phone_zone_state = phone_zone_state
        self._update_phone_zone = update_phone_zone
        self._mobile_shortcuts = mobile_shortcuts
        self._update_mobile_shortcuts = update_mobile_shortcuts
        self._shortcuts_snapshot = None
        self._phone_zone_snapshot = None
        self._phone_zone_config = {}
        self._phone_zone_displays = []
        self.state = {}
        self._building = False
        self.setObjectName('mobile_workbench')
        self.setProperty('vernier', 'plain')
        self.setMinimumWidth(0)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(24)

        self.connection_module = QFrame()
        self.connection_module.setObjectName('mobile_connection')
        self.connection_module.setProperty('vernier', 'plain')
        connection_layout = QVBoxLayout(self.connection_module)
        connection_layout.setContentsMargins(0, 0, 0, 0)
        connection_layout.setSpacing(12)
        self.phones_heading = QWidget()
        heading = self.heading_layout = QHBoxLayout(self.phones_heading)
        heading.setContentsMargins(0, 0, 0, 0)
        heading.setSpacing(10)
        label = widgets.label(tr('Phones'), 'body', wrap=True)
        label.setFont(theme.font(theme.TYPE['body'], 700))
        self.heading_title = label
        self.pair_button = button(N_('Pair a phone'), lambda: self._call('pair'), 'mobile_pair')
        self.pair_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        heading.addWidget(self.heading_title, 1)
        self.heading_scope = widgets.label(i18n.upper(tr('This computer')), 'note-quiet')
        heading.addWidget(self.heading_scope)
        heading.addWidget(self.pair_button)
        connection_layout.addWidget(self.phones_heading)
        self.unlock_note = widgets.label(tr('Once Pocket is on your phone, pair it here.'), 'note', wrap=True)
        self.unlock_note.setObjectName('mobile_unlock_note')
        self.pair_row = self.unlock_note
        connection_layout.addWidget(self.unlock_note)
        self.reverse_controls = QWidget()
        self.reverse_layout = QVBoxLayout(self.reverse_controls)
        self.reverse_layout.setContentsMargins(0, 0, 0, 0)
        self.reverse_layout.setSpacing(10)
        connection_layout.addWidget(self.reverse_controls)
        outer.addWidget(self.connection_module)

        self.phone_zone_module = self._build_phone_zone()
        self.zone_section = QWidget()
        self.zone_section.setObjectName('mobile_zone_section')
        zone_layout = QVBoxLayout(self.zone_section)
        zone_layout.setContentsMargins(0, 0, 0, 0)
        zone_layout.setSpacing(12)
        zone_heading = QHBoxLayout()
        zone_title = widgets.label(tr('Phone zone'), 'body', wrap=True)
        zone_title.setFont(theme.font(theme.TYPE['body'], 700))
        zone_heading.addWidget(zone_title, 1)
        zone_heading.addWidget(widgets.label(i18n.upper(tr('This computer')), 'note-quiet'))
        zone_layout.addLayout(zone_heading)
        zone_layout.addWidget(self.phone_zone_module)
        outer.addWidget(self.zone_section)
        self.shortcuts_module = self._build_shortcuts()
        outer.addWidget(self.shortcuts_module)
        outer.addStretch(1)
        self._ready = True
        self.refresh()

    def grouped(self):
        from grouped_settings import SectionPanel, OptionRow, ChildWell
        self._grouped_panels = []
        self._grouped_legacy = [self.zone_section]
        outer = self.layout()
        outer.setSpacing(30)
        self.heading_title.hide()
        self.heading_scope.hide()
        # Unstyled, the heading row paints a grey strip beside Pair another phone inside the card.
        self.phones_heading.setProperty('vernier', 'plain')
        for title, root in ((tr('Phones'), self.connection_module),
                            (tr('Phone zone'), self.phone_zone_module),
                            (tr('Desktop shortcuts'), self.shortcuts_module)):
            host = self.zone_section if root is self.phone_zone_module else root
            index = outer.indexOf(host)
            outer.removeWidget(host)
            panel = SectionPanel(title, tr('This computer'))
            if root is self.phone_zone_module:
                introduction = QWidget()
                introduction.setProperty('vernier', 'plain')
                introduction_layout = QVBoxLayout(introduction)
                introduction_layout.setContentsMargins(16, 0, 16, 0)
                introduction_layout.addWidget(widgets.detach_widget(self.phone_zone_intro))
                panel.body.addWidget(introduction)
                self.phone_zone_enabled.setText('')
                master = panel.add(OptionRow(tr('Enable Phone zone'), self.phone_zone_enabled))
                self.phone_zone_well = master.add_well(ChildWell())
                for field_title, control in ((tr('Screen'), self.phone_zone_screen),
                                       (tr('Position'), self.phone_zone_position), (tr('Size'), self.phone_zone_size)):
                    self.phone_zone_well.add(OptionRow(field_title, control, child=True,
                                                     full_caption=control is self.phone_zone_screen))
                # One card for the caption, the preview and its summary: a card each left a small
                # preview and two short lines alone in three tall cards.
                preview = QWidget()
                preview.setProperty('vernier', 'plain')
                preview_layout = QVBoxLayout(preview)
                preview_layout.setContentsMargins(0, 0, 0, 0)
                preview_layout.setSpacing(8)
                for view in (self.phone_zone_fallback_note, self.phone_zone_preview_label,
                             self.phone_zone_preview, self.phone_zone_note):
                    preview_layout.addWidget(widgets.detach_widget(view))
                panel.add(OptionRow(content=preview))
                self._grouped_legacy.append(root)
                root.hide()
                self.phone_zone_module = panel
                panel.installEventFilter(self)
            elif isinstance(root, widgets.Module):
                widgets.embed_card(root)
                root.eyebrow.hide()
                panel.add(OptionRow(content=root))
            else:
                root.setProperty('vernier', 'plain')
                if root.layout() is not None:
                    QVBoxLayout.setContentsMargins(root.layout(), 0, 0, 0, 0)
                if root is self.shortcuts_module:
                    root.layout().itemAt(0).widget().hide()
                panel.add(OptionRow(content=root))
            outer.insertWidget(index, panel)
            if title == tr('Phone zone'):
                host.hide()
                self.zone_section = panel
            if root is self.shortcuts_module:
                # The panel now carries the paired gate; an unpaired refresh before grouping hid the body.
                root.show()
                self.shortcuts_section = panel
            self._grouped_panels.append(panel)
        self._phone_zone_snapshot = None
        self.refresh()

    def _build_shortcuts(self):
        module = QFrame()
        module.setObjectName('mobile_desktop_shortcuts')
        module.setProperty('vernier', 'module')
        layout = widgets.CardLayout(module)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        layout.addWidget(widgets.label(tr('Desktop shortcuts'), 'heading', wrap=True))
        layout.addWidget(widgets.label(
            tr('Add shortcuts your phone can press on this desktop.'), 'note', wrap=True))
        layout.addWidget(widgets.label(
            tr('Shortcuts appear on your paired phone when you save them.'), 'note', wrap=True))
        self.shortcut_rows = QVBoxLayout()
        self.shortcut_rows.setSpacing(10)
        layout.addLayout(self.shortcut_rows)
        self.shortcuts_empty = widgets.label(
            tr('No desktop shortcuts yet.'), 'note-quiet', wrap=True)
        layout.addWidget(self.shortcuts_empty)
        self.add_shortcut_button = button(N_('Add shortcut'), self._add_shortcut, 'mobile_add_shortcut')
        layout.addWidget(self.add_shortcut_button)
        self.shortcuts_limit = widgets.label(
            tr('You can add up to 32 shortcuts.'), 'note-quiet', wrap=True)
        layout.addWidget(self.shortcuts_limit)
        self.shortcuts_error = widgets.label('', 'note', wrap=True)
        self.shortcuts_error.setObjectName('mobile_shortcuts_error')
        layout.addWidget(self.shortcuts_error)
        return module

    def _shortcut_document(self):
        return desktop_shortcuts_wire.document(self._mobile_shortcuts() if self._mobile_shortcuts else None)

    def _refresh_shortcuts(self, force=False):
        doc = self._shortcut_document()
        items = doc['shortcuts']
        self.shortcuts_module.setEnabled(self._has_paired() and self._update_mobile_shortcuts is not None)
        self.add_shortcut_button.setEnabled(len(items) < desktop_shortcuts_wire.MAX_SHORTCUTS)
        self.shortcuts_limit.setVisible(len(items) >= desktop_shortcuts_wire.MAX_SHORTCUTS)
        self.shortcuts_empty.setVisible(not items)
        if not force and doc == self._shortcuts_snapshot:
            return
        self._shortcuts_snapshot = deepcopy(doc)
        while self.shortcut_rows.count():
            old = widgets.take_widget(self.shortcut_rows)
            old.hide()
            old.deleteLater()
        for index, item in enumerate(items):
            row = QWidget()
            row.setObjectName(f"shortcut_row_{item['id']}")
            grid = QGridLayout(row)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(8)
            grid.setVerticalSpacing(6)
            icon = widgets.label('', 'note')
            icon.setPixmap(tile_icon(item['icon'], 'white').pixmap(QSize(24, 24)))
            icon.setAccessibleName(tr(title(item['icon'])))
            grid.addWidget(icon, 0, 0, 2, 1, Qt.AlignmentFlag.AlignTop)
            name = widgets.label(item['name'], 'note', wrap=True)
            name.setTextFormat(Qt.TextFormat.PlainText)
            name.setObjectName('shortcut_row_name')
            grid.addWidget(name, 0, 1)
            chord = widgets.label(desktop_shortcuts_wire.chord_text(item['chord']), 'note-quiet', wrap=True)
            chord.setTextFormat(Qt.TextFormat.PlainText)
            chord.setObjectName('shortcut_row_chord')
            grid.addWidget(chord, 1, 1)
            grid.setColumnStretch(1, 1)
            actions = QGridLayout()
            ident = item['id']
            for column, (label, callback, enabled) in enumerate((
                (N_('Edit'), lambda ident=ident: self._edit_shortcut(ident), True),
                (N_('Up'), lambda ident=ident: self._move_shortcut(ident, -1), index > 0),
                (N_('Down'), lambda ident=ident: self._move_shortcut(ident, 1), index < len(items) - 1),
                (N_('Delete'), lambda ident=ident: self._delete_shortcut(ident), True),
            )):
                control = button(label, callback, f'shortcut_{label.lower()}')
                control.setAccessibleName(tr('{action} {name}').format(action=tr(label), name=item['name']))
                control.setEnabled(enabled)
                actions.addWidget(control, column // 2, column % 2)
            grid.addLayout(actions, 2, 0, 1, 2)
            self.shortcut_rows.addWidget(row)

    def _save_shortcuts(self, items):
        if not self._has_paired() or self._update_mobile_shortcuts is None:
            return
        try:
            self._update_mobile_shortcuts(items)
        except (ConfigError, OSError, ValueError) as exc:
            self.shortcuts_error.setText(tr('Could not save shortcuts: {error}').format(error=str(exc)))
            return
        self.shortcuts_error.setText('')
        self._refresh_shortcuts(force=True)

    def _add_shortcut(self):
        if (not self._has_paired() or self._update_mobile_shortcuts is None
                or len(self._shortcut_document()['shortcuts']) >= desktop_shortcuts_wire.MAX_SHORTCUTS):
            return
        editor = ShortcutDialog(parent=self)
        try:
            if editor.exec() == QDialog.DialogCode.Accepted:
                self._save_shortcuts(self._shortcut_document()['shortcuts'] + [editor.value])
        finally:
            editor.deleteLater()

    def _edit_shortcut(self, ident):
        if not self._has_paired() or self._update_mobile_shortcuts is None:
            return
        item = next((item for item in self._shortcut_document()['shortcuts'] if item['id'] == ident), None)
        if item is None:
            return
        editor = ShortcutDialog(item, self)
        try:
            if editor.exec() == QDialog.DialogCode.Accepted:
                self._save_shortcuts([editor.value if item['id'] == ident else item
                                      for item in self._shortcut_document()['shortcuts']])
        finally:
            editor.deleteLater()

    def _delete_shortcut(self, ident):
        self._save_shortcuts([item for item in self._shortcut_document()['shortcuts'] if item['id'] != ident])

    def _move_shortcut(self, ident, direction):
        items = self._shortcut_document()['shortcuts']
        index = next((i for i, item in enumerate(items) if item['id'] == ident), -1)
        target = index + direction
        if index < 0 or not 0 <= target < len(items):
            return
        items[index], items[target] = items[target], items[index]
        self._save_shortcuts(items)

    def _build_phone_zone(self):
        module = QFrame()
        module.setProperty('vernier', 'module')
        module.setObjectName('mobile_phone_zone')
        module.adapt_to_width = self._adapt_zone_width
        module.installEventFilter(self)
        layout = widgets.CardLayout(module)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        self.phone_zone_intro = widgets.label(
            tr(N_('Drag files onto a strip at the edge of your screen to send them to your phone.')),
            'note', wrap=True)
        self.phone_zone_intro.setObjectName('phone_zone_intro')
        layout.addWidget(self.phone_zone_intro)
        controls = self.zone_controls_layout = QVBoxLayout()
        self.zone_control_rows = []
        controls.setSpacing(0)
        self.phone_zone_enabled = widgets.Switch(tr(N_('Enable')))
        self.phone_zone_enabled.setObjectName('phone_zone_enabled')
        self.phone_zone_enabled.toggled.connect(lambda value: self._change_phone_zone(enabled=value))
        controls.addWidget(widgets.FormRow(widgets.label(tr(N_('Enable')), 'note-quiet', wrap=True),
                                          self.phone_zone_enabled))
        self.phone_zone_screen = combo('phone_zone_screen')
        self.phone_zone_position = combo('phone_zone_position')
        self.phone_zone_size = combo('phone_zone_size')
        for row, (label, control) in enumerate(((N_('Screen'), self.phone_zone_screen),
                                                    (N_('Position'), self.phone_zone_position),
                                                    (N_('Size'), self.phone_zone_size)), 1):
            name = widgets.label(tr(label), 'note-quiet', wrap=True)
            self.zone_control_rows.append((name, control))
            control.setMaximumWidth(240)
            controls.addWidget(widgets.FormRow(name, control))
        self.phone_zone_screen.currentIndexChanged.connect(
            lambda: self._change_phone_zone(screen_id=self.phone_zone_screen.currentData()))
        self.phone_zone_position.currentIndexChanged.connect(
            lambda: self._change_phone_zone(position=self.phone_zone_position.currentData()))
        self.phone_zone_size.currentIndexChanged.connect(
            lambda: self._change_phone_zone(size=self.phone_zone_size.currentData()))
        layout.addLayout(controls)
        self.phone_zone_fallback_note = widgets.label(
            tr(N_('Screen unavailable — using primary')), 'note-quiet', wrap=True)
        self.phone_zone_fallback_note.setObjectName('phone_zone_fallback_note')
        self.phone_zone_fallback_note.setVisible(False)
        layout.addWidget(self.phone_zone_fallback_note)
        self.phone_zone_preview_label = widgets.label(
            tr(N_('Where the strip sits on your screen')), 'note-quiet', wrap=True)
        self.phone_zone_preview_label.setObjectName('phone_zone_preview_label')
        layout.addWidget(self.phone_zone_preview_label)
        self.phone_zone_preview = _PhoneZonePreviewFrame()
        self.phone_zone_preview.setObjectName('phone_zone_preview_screen')
        self.phone_zone_preview.setProperty('vernier', 'plain')
        self.phone_zone_preview.installEventFilter(self)
        self.phone_zone_preview_target = QLabel(self.phone_zone_preview)
        self.phone_zone_preview_target.setObjectName('phone_zone_preview_target')
        self._fit_phone_zone_target(self._phone_zone_config)
        layout.addWidget(self.phone_zone_preview)
        self.phone_zone_note = widgets.label(phone_zone.status_text(self._phone_zone_config),
                                              'note-quiet', wrap=True)
        self.phone_zone_note.setObjectName('phone_zone_note')
        layout.addWidget(self.phone_zone_note)
        return module

    def _change_phone_zone(self, **changes):
        if (not self._has_paired() or self._building or not self._update_phone_zone
                or not any(value is not None for value in changes.values())):
            return
        self._update_phone_zone(**changes)
        self._refresh_phone_zone(force=True)

    def _refresh_phone_zone(self, force=False):
        if self._phone_zone_state is None:
            return
        state = self._phone_zone_state()
        config = state.get('config', {})
        self._phone_zone_config = dict(config)
        self._phone_zone_displays = list(state.get('displays', []))
        signature = (state.get('config'), tuple((d['id'], d['name'], d.get('rect')) for d in self._phone_zone_displays),
                     state.get('fallback'), state.get('supported'))
        if not force and signature == self._phone_zone_snapshot:
            self._fit_phone_zone_target(config)
            return
        self._phone_zone_snapshot = deepcopy(signature)
        supported = bool(state.get('supported'))
        self._building = True
        if hasattr(self, 'phone_zone_well'):
            self.phone_zone_well.set_enabled(True)
        self.phone_zone_intro.setText(tr(phone_zone.SUMMARY) if supported else
                                      tr(N_('This computer cannot show a drop strip. Use Transfers to send to your phone.')))
        self.phone_zone_enabled.setChecked(bool(config.get('enabled')))
        self.phone_zone_enabled.setEnabled(supported)
        self.phone_zone_screen.setEnabled(supported and bool(config.get('enabled')))
        self.phone_zone_position.setEnabled(supported and bool(config.get('enabled')))
        self.phone_zone_size.setEnabled(supported)
        if hasattr(self, 'phone_zone_well'):
            self.phone_zone_well.set_enabled(supported)
        screen_rows = [(display['name'], display['id']) for display in self._phone_zone_displays]
        if state.get('fallback') and config.get('screen_id') != 'primary':
            screen_rows.insert(0, (N_('Unavailable screen'), config.get('screen_id')))
        self._fill(self.phone_zone_screen, screen_rows, config.get('screen_id', 'primary'))
        self._fill(self.phone_zone_position,
                   [(label, value) for value, label in phone_zone.POSITION_NAMES.items()],
                   config.get('position', 'right'))
        size_names = phone_zone.SIZE_NAMES
        self._fill(self.phone_zone_size,
                   [(size_names.get(value, title(value)), value) for value in phone_zone.SIZES],
                   config.get('size', 'standard'))
        self._building = False
        self.phone_zone_fallback_note.setText(tr(N_('Screen unavailable — using primary')))
        self.phone_zone_fallback_note.setVisible(supported and bool(state.get('fallback')))
        self.phone_zone_preview_label.setVisible(supported)
        self.phone_zone_preview.setVisible(supported)
        position = config.get('position', 'right')
        self._fit_phone_zone_target(config)
        width, height = phone_zone.SIZES.get(config.get('size', 'standard'), phone_zone.SIZES['standard'])
        detail = tr('{state} · {position} · {width} × {height} logical pixels').format(
            state=tr('On' if config.get('enabled') else 'Off'),
            position=tr(position.replace('_', ' ').capitalize()), width=width, height=height)
        self.phone_zone_preview_target.setAccessibleName(detail)
        self.phone_zone_preview_target.setToolTip(detail)
        status = phone_zone.status_text(config, self._phone_zone_displays)
        self.phone_zone_note.setToolTip(status)
        if not supported:
            self.phone_zone_note.setText(tr(N_('Use Transfers to send to your phone from this computer')))
        else:
            self.phone_zone_note.setText(status)

    def _fit_phone_zone_target(self, config):
        self.phone_zone_preview.set_aspect_ratio(
            phone_zone.preview_aspect_ratio(config, self._phone_zone_displays))
        enabled = bool(config.get('enabled'))
        border = theme.colour('signal' if enabled else 'edge')
        background = theme.colour('signal_dim' if enabled else 'well')
        self.phone_zone_preview_target.setStyleSheet(
            f"QLabel {{ border: 1px solid {border}; background: {background}; "
            "border-radius: 3px; }")
        frame_width = self.phone_zone_preview.width() or self.phone_zone_module.width() or self.width() or 320
        frame_height = self.phone_zone_preview.height()
        screen_rect, zone_rect = phone_zone.preview_geometry(
            config, self._phone_zone_displays, (0, 0, frame_width, frame_height), inset=1)
        self.phone_zone_preview.screen_rect = screen_rect
        zx, zy, zw, zh = zone_rect
        self.phone_zone_preview_target.setFixedSize(max(1, round(zw)), max(1, round(zh)))
        self.phone_zone_preview_target.move(round(zx), round(zy))
        self.phone_zone_preview.update()

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not getattr(self, '_ready', False):
            return
        self._adapt()
        if hasattr(self, 'phone_zone_preview'):
            self._fit_phone_zone_target(self._phone_zone_config)

    @theme.qt_override
    def eventFilter(self, watched, event):
        if not getattr(self, '_ready', False):
            return super().eventFilter(watched, event)
        if watched is getattr(self, 'phone_zone_preview', None) and event.type() == QEvent.Type.Resize:
            self._fit_phone_zone_target(self._phone_zone_config)
        if watched is self.phone_zone_module and event.type() == QEvent.Type.Resize:
            self._adapt_zone_width(event.size().width())
        return super().eventFilter(watched, event)

    def _adapt(self):
        self._adapt_connection_width(self.connection_module.width())
        self._adapt_zone_width(self.phone_zone_module.width())

    def _adapt_connection_width(self, width):
        margins = self.connection_module.layout().contentsMargins()
        required = self.heading_title.sizeHint().width() + self.pair_button.sizeHint().width() + self.heading_layout.spacing()
        stacked = width - margins.left() - margins.right() < required
        self.heading_scope.setVisible(not hasattr(self, '_grouped_panels') and
                                      width >= required + self.heading_scope.sizeHint().width() + self.heading_layout.spacing())
        direction = QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        # Grouped hides the Phones title, so an unaligned button floated mid-card above its left-set hint.
        alignment = (Qt.AlignmentFlag.AlignLeft if stacked or hasattr(self, '_grouped_panels')
                     else Qt.AlignmentFlag.AlignRight)
        if self.heading_layout.direction() != direction:
            self.heading_layout.setDirection(direction)
        if getattr(self, '_pair_alignment', None) != alignment:
            self._pair_alignment = alignment
            self.heading_layout.setAlignment(self.pair_button, alignment)

    def set_pairing_open(self, opened):
        self._pairing_open = bool(opened)
        self.pair_row.setVisible(not opened and not self._unlocked)
        self.pair_button.setVisible(not opened)
        if hasattr(self, 'pairing_cards'):
            self.pairing_cards.setVisible(opened)

    def _adapt_zone_width(self, width):
        for _label, control in self.zone_control_rows:
            if control is self.phone_zone_screen:
                if hasattr(self, 'phone_zone_well'):
                    continue
                # Allow the native style to fit long display names and its text padding.
                margins = self.phone_zone_module.layout().contentsMargins()
                control.setMaximumWidth(max(240, width - margins.left() - margins.right()))
            else:
                control.setMaximumWidth(240)

    def _call(self, method, *args, **kwargs):
        if method != 'pair' and not self._has_paired():
            return False
        if method == 'pair' and self._pair_callback is not None:
            self._pair_callback()
            self.refresh()
            return True
        if self.controller is None or not hasattr(self.controller, method):
            return False
        try:
            getattr(self.controller, method)(*args, **kwargs)
        except (ValueError, KeyError, IndexError, RuntimeError):
            return False
        self.refresh()
        return True

    def handle_legacy_message(self, peer_id=None, message=None):
        return phone_layout.handle_legacy_message(peer_id, message)

    receive = handle_legacy_message

    def _fill(self, control, rows, selected):
        control.blockSignals(True)
        control.clear()
        for name, value in rows:
            control.addItem(tr(str(name)), value)
        index = control.findData(selected)
        control.setCurrentIndex(index if index >= 0 else 0 if rows else -1)
        control.blockSignals(False)

    def refresh(self):
        if not self._ready:
            return
        before = (self._phone_zone_snapshot, self._shortcuts_snapshot,
                  getattr(self, '_unlocked', None), getattr(self, '_layout_pairing_open', None))
        self._refresh_phone_zone()
        self._refresh_shortcuts()
        self._refresh_reverse_controls()
        unlocked = self._has_paired()
        self._unlocked = unlocked
        self.phone_zone_module.setEnabled(unlocked)
        self.zone_section.setVisible(unlocked)
        # As on the Mac: until a phone is paired the page is the QR and Pair a phone, no options.
        getattr(self, 'shortcuts_section', self.shortcuts_module).setVisible(unlocked)
        if hasattr(self, 'transfers_link'):
            self.transfers_link.setVisible(unlocked)
        self.phones_heading.setVisible(True)
        self.unlock_note.setVisible(not unlocked and not self._pairing_open)
        self.pair_button.setVisible(not self._pairing_open)
        label = tr('Pair another phone' if unlocked else 'Pair a phone')
        self.pair_button.setText(label)
        self.pair_button.setAccessibleName(label)
        self.pair_button.setEnabled(True)
        self._layout_pairing_open = self._pairing_open
        after = (self._phone_zone_snapshot, self._shortcuts_snapshot, unlocked, self._pairing_open)
        if before != after:
            self._adapt()
            widgets.order_tab_groups([self])

    def _refresh_reverse_controls(self):
        """A row for each phone that offers control: its state, Accept or Stop. Hidden when none does."""
        rows = self._reverse_offers() if getattr(feature_flags, "ANDROID_REVERSE_ENABLED", False) and self._reverse_offers else []
        signature = tuple((row['id'], row['name'], row['state']) for row in rows)
        if signature == self._reverse_signature:
            return
        self._reverse_signature = signature
        while self.reverse_layout.count():
            control = widgets.take_widget(self.reverse_layout)
            if control is not None:
                control.setParent(None)
                control.deleteLater()
        for row in rows:
            view = reverse_desktop.row_view(row)
            title = widgets.label(view['title'], 'heading', wrap=True)
            title.setObjectName('reverse-title')
            self.reverse_layout.addWidget(title)
            status = widgets.label(view['status'], 'note', wrap=True)
            status.setObjectName('reverse-status')
            self.reverse_layout.addWidget(status)
            if view['action'] is not None:
                control = button(view['action_label'],
                                 lambda peer=row['id'], action=view['action']: self._reverse_act(peer, action),
                                 name='reverse-' + view['action'])
                self.reverse_layout.addWidget(control)
        self.reverse_controls.setVisible(bool(rows))

    def refresh_reverse_controls(self):
        """The phone rows alone, when an offer arrives or ends while the page is open."""
        self._refresh_reverse_controls()

    def _reverse_act(self, peer, action):
        if self._reverse_action is not None:
            self._reverse_action(protocol.read_id(peer), action)
        self._reverse_signature = None
        self._refresh_reverse_controls()
