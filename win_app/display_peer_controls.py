"""Host-only VM viewer assignments, with a fresh confirmation for every session."""

from PySide6.QtWidgets import QCheckBox, QComboBox

from core import crossing_state, display_peers
from core.i18n import N_, tr
import app_config
import widgets
from feature_details import details


REASONS = {
    "input_mode_split": N_('In Keys & mouse, set Send from this computer to Keyboard and mouse before hosting a VM screen.'),
    "inputs_kept_local": N_('Clear Keep keys and mouse buttons on this computer before hosting a VM screen.'),
    "input_settings_unavailable": N_("Input settings are unavailable. Choose Keyboard and mouse and clear Keep keys and mouse buttons on this computer."),
    "platform_unsupported": N_('VM screen hosting is unavailable on Wayland. Use an X11 session.'),
    "host_topology_changed": N_('Host screens changed. Assign the screen again.'),
    "guest_topology_changed": N_('Guest screens changed. Assign the screen again.'),
    "peer_offline": N_("The guest must be connected and allow input."),
    "send_disabled": N_("Turn on sending input to this guest first."),
    "peer_inactive": N_('Put the guest in use before assigning its screen.'),
    "displays_unsupported": N_('Update the guest to a Beamer version that supports screens.'),
    "capability_unsupported": N_('Update the guest to a Beamer version that supports VM screens.'),
    "display_peer_unsupported": N_('Update the guest to a Beamer version that supports VM screens.'),
    "confirmation_required": N_("Confirm the fullscreen viewer for this session."),
    "session_confirmation_required": N_("Confirm the fullscreen viewer for this session."),
    "not_confirmed": N_("Confirm the fullscreen viewer for this session."),
    "paused": N_('Crossing is paused. The screen works as a normal host screen.'),
    "no_host_contact": N_('Place this screen beside an unassigned host screen in system display settings.'),
    "host_display_required": N_('Keep at least one screen for the host.'),
    "target_already_assigned": N_('That guest screen is already assigned to another host screen.'),
    "invalid_host_displays": N_('Connect at least two separate host screens before assigning a VM.'),
    "invalid_guest_display": N_('Choose a guest screen from its current screen list.'),
}


def reason_text(reason):
    return tr(REASONS.get(reason, N_('This assignment is inactive. Check the guest and assign the screen again.')))


class DisplayPeerModule(widgets.Module):
    def __init__(self, app):
        super().__init__(tr('VM screen'), alpha="crossing-vm-display")
        self.app = app
        self._signature = None
        self.host, self.peer, self.guest = QComboBox(), QComboBox(), QComboBox()
        for title, choice in ((tr('Host screen'), self.host), (tr("Virtual machine"), self.peer), (tr('Guest screen'), self.guest)):
            choice.setAccessibleName(title)
            choice.setMinimumContentsLength(12)
            choice.setMaximumWidth(320)
            self.body.addWidget(app._row(widgets.label(title, "key"), choice))
        self.host.currentIndexChanged.connect(self._host_changed)
        self.peer.currentIndexChanged.connect(self._guests)
        self.assign = widgets.ActionButton(tr('Assign screen'))
        self.clear = widgets.ActionButton(tr("Clear assignment"))
        self.body.addWidget(app._row(self.assign, self.clear))
        setup, setup_body = details(tr("Viewer requirements"))
        requirements = (
            N_("Fill the host screen with the guest screen."),
            N_("Turn off seamless mouse integration and automatic capture."),
            N_("Release captured input and disconnect physical input passthrough."),
            N_("Keep both return shortcuts available."),
        )
        for requirement in requirements:
            setup_body.addWidget(widgets.label("• " + tr(requirement), "note", wrap=True))
        self.body.addWidget(setup)
        self.ready = QCheckBox(tr("Viewer setup checked"))
        self.ready.setToolTip(tr('The viewer fills this screen and its keyboard and mouse capture is off'))
        self.body.addWidget(self.ready)
        self.confirm = widgets.ActionButton(tr("Confirm viewer for this session"))
        self.stop = widgets.ActionButton(tr("Stop using viewer"))
        self.body.addWidget(app._row(self.confirm, self.stop))
        self.note = widgets.label("", "note", wrap=True)
        self.body.addWidget(self.note)
        self.assign.clicked.connect(self._assign)
        self.clear.clicked.connect(lambda: self._assign(clear=True))
        self.confirm.clicked.connect(self._confirm)
        self.stop.clicked.connect(self._stop)
        self.ready.toggled.connect(self._selection)
        self.refresh()

    def _settings(self):
        config = self.app._config or app_config.default_config()
        return {"machine_id": config.machine_id, "peers": self.app._peer_entries,
                "layout": config.layout, "display_peers": config.display_peers}

    @staticmethod
    def _fill(choice, rows):
        held = choice.currentData()
        choice.blockSignals(True)
        choice.clear()
        for key, label in rows:
            choice.addItem(label, key)
        found = choice.findData(held)
        choice.setCurrentIndex(max(0, found))
        choice.blockSignals(False)

    def refresh(self):
        settings = self._settings()
        signature = repr((settings["layout"], settings["peers"], settings["display_peers"]))
        if signature != self._signature:
            self._signature = signature
            screens = settings["layout"].get(settings["machine_id"], {}).get("displays", {})
            self._fill(self.host, [(key, tr('Screen {number}').format(number=index+1)) for index, key in enumerate(screens)])
            self._fill(self.peer, [(peer["id"], self.app._profile_machine_name(settings, peer["id"]))
                                  for peer in settings["peers"] if display_peers._peer_reason(settings, peer.get("id")) == ""])
            self._guests()
        self._selection()

    def _guests(self, *_args):
        settings = self._settings()
        screens = settings["layout"].get(self.peer.currentData(), {}).get("displays", {})
        self._fill(self.guest, [(key, tr('Screen {number}').format(number=index+1)) for index, key in enumerate(screens)])
        self._selection()

    def _host_changed(self, *_args):
        stored = self._settings()["display_peers"].get("assignments", {})
        binding = stored.get(self.host.currentData()) if isinstance(stored, dict) else None
        self.ready.setChecked(False)
        if isinstance(binding, dict):
            selected = self.peer.findData(binding.get("peer"))
            if selected >= 0:
                self.peer.setCurrentIndex(selected)
                self._guests()
                selected = self.guest.findData(binding.get("target_display"))
                if selected >= 0:
                    self.guest.setCurrentIndex(selected)
        self._selection()

    def _selection(self, *_args):
        settings = self._settings()
        display = self.host.currentData()
        stored = settings["display_peers"].get("assignments", {})
        stored = stored if isinstance(stored, dict) else {}
        binding = stored.get(display)
        binding = binding if isinstance(binding, dict) else None
        result = self.app.sender.display_peer_state()
        active = any(route["host_display"] == display for route in result["routes"])
        reason = result["inactive"].get(display)
        input_reason = self.app.sender.display_peer_input_reason()
        wayland = self.app.sender._display_peers.platform == "wayland"
        self.assign.setEnabled(not wayland and display is not None and self.guest.currentData() is not None)
        self.clear.setEnabled(binding is not None)
        self.confirm.setEnabled(not wayland and not input_reason and binding is not None
                                and self.ready.isChecked() and not active)
        self.stop.setEnabled(active)
        if wayland:
            message = reason_text("platform_unsupported")
        elif input_reason:
            message = reason_text(input_reason)
        elif active:
            message = tr('Hosting {name} on this screen for this session. Choose Stop using viewer to restore normal pointer movement.').format(name=self.app._profile_machine_name(settings, binding["peer"]))
        elif binding is not None:
            message = reason_text(reason or "session_confirmation_required")
        else:
            message = tr('Choose a host screen and a guest screen, then choose Assign screen. Keep one screen for this computer. Confirm again after restarting or reconnecting.')
        self.note.setText(message)

    def _assign(self, _checked=False, *, clear=False):
        display = self.host.currentData()
        try:
            with app_config.SETTINGS_LOCK:
                settings = app_config.load_settings(self.app.config_path)
                outcome = crossing_state.assign_display_peer(settings, display,
                    None if clear else self.peer.currentData(), target_display=self.guest.currentData())
                if not outcome["accepted"]:
                    self.note.setText(reason_text(outcome.get("reason")))
                    return
                self.app.sender.cancel_display_peer(display)
                self.app._carry_crossing(outcome)
            self.ready.setChecked(False)
            self.refresh()
        except (app_config.ConfigError, OSError):
            self.note.setText(tr('The screen assignment could not be saved. Try again.'))

    def _confirm(self):
        if not self.ready.isChecked():
            return
        if not self.app.sender.confirm_display_peer(self.host.currentData()):
            self.note.setText(tr('Cannot confirm. Check that the guest allows input and the viewer fills the screen. Screen-edge capture must be available.'))
            return
        self._selection()

    def _stop(self):
        self.app.sender.cancel_display_peer(self.host.currentData())
        self.ready.setChecked(False)
        self._selection()
