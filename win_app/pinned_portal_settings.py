"""The Files page owns the local pinned destination and independent arrival display."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QSizePolicy, QVBoxLayout, QWidget
import widgets
from core import pinned_portal, protocol
from core.i18n import N_, tr


POSITIONS = (("Left", "left"), ("Right", "right"), ("Top", "top"), ("Bottom", "bottom"),
             ("Top left", "top_left"), ("Top right", "top_right"),
             ("Bottom left", "bottom_left"), ("Bottom right", "bottom_right"))


class PinnedPortalSettings(QWidget):
    def __init__(self, state, save, parent=None):
        super().__init__(parent)
        self._state, self._save = state, save
        self._building = False
        self._snapshot = None
        self.setMinimumWidth(0)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        module = widgets.Module(tr("Pinned portal"), heading=True, alpha="files-pinned-portal")
        layout.addWidget(module)
        self.enabled = widgets.Switch(tr("Show a file drop target"))
        self.receive = widgets.Switch(tr('Show verified arrivals from this computer'))
        self.enabled.toggled.connect(lambda value: self.save(enabled=value))
        self.receive.toggled.connect(lambda value: self.save(receive_enabled=value))
        module.body.addWidget(self.enabled)
        self.peer = self.combo(module, N_('Drop target computer'), "peer_id")
        self.screen = self.combo(module, N_('Screen'), "screen_id")
        self.position = self.combo(module, N_("Position"), "position")
        self.idle_opacity = widgets.Ruler(
            tr("Visibility when idle"), pinned_portal.MAX_IDLE_OPACITY,
            minimum=pinned_portal.MIN_IDLE_OPACITY, step=5, page_step=10,
            ticks=(10, 30, 50, 100))
        self.idle_opacity.valueChanged.connect(self._opacity_changed)
        self.idle_opacity_figure = widgets.Figure(f"{pinned_portal.DEFAULT_IDLE_OPACITY} %")
        self.idle_opacity_figure.setFixedHeight(32)
        self.idle_opacity_row = widgets.FormRow(
            widgets.label(tr("Visibility when idle"), "key"), self.idle_opacity_figure)
        module.body.addWidget(self.idle_opacity_row)
        module.body.addWidget(self.idle_opacity)
        module.body.addWidget(self.receive)
        self.note = widgets.label(tr('Pin a drop target to one edge of a screen. Dropping files sends an offer the other computer can accept in Transfers.'), "note", wrap=True)
        module.body.addWidget(self.note)
        self.status = widgets.label("", "note", wrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        module.body.addWidget(self.status)
        self.refresh()

    def combo(self, module, title, field):
        control = QComboBox(self)
        control.setAccessibleName(tr(title))
        control.setMinimumWidth(0)
        control.setMaximumWidth(320)
        control.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        control.currentIndexChanged.connect(lambda _index: self.save(**{field: control.currentData()}))
        # The hosting OptionRow re-reads this floor on a live font switch (windows-82).
        control.font_minimum_width = lambda: PinnedPortalSettings.choice_width(control)
        module.body.addWidget(widgets.FormRow(widgets.label(tr(title), "key"), control))
        return control

    def _opacity_changed(self, value):
        opacity = pinned_portal.normalise_idle_opacity(value)
        self.idle_opacity_figure.setText(f"{opacity} %")
        self.save(idle_opacity=opacity)

    def save(self, **changes):
        if self._building:
            return
        if self._save(**changes) is False:
            self.status.setText(tr("Could not save pinned portal settings."))
        self._snapshot = None
        self.refresh()

    @staticmethod
    def fill(control, choices, value):
        control.clear()
        for title, key in choices:
            control.addItem(title, key)
        found = control.findData(value)
        if found < 0 and value:
            control.addItem(tr("Saved choice is unavailable"), value)
            found = control.count() - 1
        control.setCurrentIndex(max(0, found))
        PinnedPortalSettings.fit_choices(control)

    @staticmethod
    def choice_width(control):
        metrics = control.fontMetrics()
        widest = max((metrics.horizontalAdvance(control.itemText(index)) for index in range(control.count())), default=0)
        return min(200, widest + 48)

    @staticmethod
    def fit_choices(control):
        """Never narrower than the longest choice (up to 200 px): a translated name such as
        "Основной экран" was elided in the closed box at a wide window."""
        control.setMinimumWidth(min(control.maximumWidth(), PinnedPortalSettings.choice_width(control)))

    def refresh(self):
        state = self._state()
        if state == self._snapshot:
            return
        self._snapshot = state
        config = pinned_portal.normalise(state.get("config"))
        self._building = True
        try:
            self.enabled.setChecked(config["enabled"])
            self.receive.setChecked(config["receive_enabled"])
            self.idle_opacity.setValue(config["idle_opacity"])
            self.idle_opacity_figure.setText(f"{config['idle_opacity']} %")
            choices = [(tr('Choose a paired computer'), "")]
            peers = state.get("peers", ())
            for peer in peers:
                ident = protocol.peer_id_text(peer["id"])
                name = peer["name"] if peer.get("eligible") else tr("{name} is unavailable").format(name=peer["name"])
                choices.append((name, ident))
            self.fill(self.peer, choices, config["peer_id"])
            screens = [(tr('Primary screen') if row["id"] == "primary" else row["name"], row["id"])
                       for row in state.get("displays", ())]
            if not any(key == "primary" for _title, key in screens):
                screens.insert(0, (tr('Primary screen'), "primary"))
            self.fill(self.screen, screens, config["screen_id"])
            self.fill(self.position, [(tr(title), key) for title, key in POSITIONS], config["position"])
            supported = state.get("supported", True)
            for control in (self.enabled, self.receive, self.idle_opacity):
                control.setEnabled(supported)
            self.status.setText(state.get("reason") or state.get("text", ""))
        finally:
            self._building = False
