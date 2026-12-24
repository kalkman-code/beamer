"""Local VM display assignment controls; confirmation never persists."""

import json

import theme
import widgets
import feature_details
from core import peerlist
from core.i18n import N_, tr
from core.screen_identification import label as screen_number
from settings_store import SettingsError


REASONS = {
    "confirmation_required": N_("Confirm the current viewer for this session."),
    "not_confirmed": N_("Confirm the current viewer for this session."),
    "viewer_missing": N_("Fill this host screen with a supported VM viewer, then confirm it."),
    "peer_offline": N_("The VM is offline or cannot currently accept input."),
    "peer_unready": N_("The VM is offline or cannot currently accept input."),
    "capability_unsupported": N_("Update Beamer in the VM to use VM screen crossing."),
    "display_peer_unsupported": N_("Update Beamer in the VM to use VM screen crossing."),
    "host_topology_changed": N_("Host screens changed. Assign this screen again."),
    "guest_topology_changed": N_("Guest screens changed. Assign this screen again."),
    "no_host_contact": N_("This screen needs a touching unassigned host screen."),
    "paused": N_("Crossing is paused. Resume crossing, then confirm the viewer again."),
    "send_disabled": N_("Allow sending input to this VM on Computers."),
    "peer_inactive": N_("Put this VM back in use on Computers."),
    "peer_missing": N_("Pair this VM again or clear its screen assignment."),
    "host_display_required": N_("Keep at least one screen for this Mac."),
    "target_already_assigned": N_("That guest screen is already assigned to another host screen."),
    "invalid_host_displays": N_("Connect two separate host screens before assigning a VM."),
    "invalid_guest_display": N_("Choose an available guest screen."),
    "displays_unsupported": N_("The VM needs Beamer with screen sharing support."),
    "platform_unsupported": N_("VM screen crossing is unavailable on this host."),
}


def reason_text(reason):
    return tr(REASONS.get(reason, "This assignment is inactive. Assign the displays again."))


class Editor:
    def __init__(self, owner):
        self.owner = owner
        self.controller = owner.controller
        self.store = owner.settings_store
        self._key = None
        self.module = widgets.Module()
        self.module.add(widgets.with_alpha(widgets.Label(tr("VM screen"), theme.TYPE["body"], 600).view, "crossing-vm-display"))
        self.host = self._choice(tr("Host screen"), self._host_changed)
        self.peer = self._choice(tr("Virtual machine"), self._peer_changed)
        self.guest = self._choice(tr("Guest screen"), lambda _value: self._update_status())
        row = widgets.stack(vertical=False, spacing=8)
        self.assign = widgets.action_button(tr("Assign screen"), self._assign)
        self.clear = widgets.action_button(tr("Clear assignment"), self._clear)
        row.addArrangedSubview_(self.assign.view)
        row.addArrangedSubview_(self.clear.view)
        self.module.add(row, full_width=False)
        self.summary = widgets.note()
        self.module.add(self.summary.view)
        self.status = widgets.note()
        self.module.add(self.status.view)
        self.confirmation = widgets.Switch(tr("Viewer setup checked"), on_change=lambda _value: self._update_status())
        self.module.add(self.confirmation.view)
        requirements = (
            N_("Fill the host screen with the guest screen."),
            N_("Turn off seamless mouse integration and automatic capture."),
            N_("Release captured input and disconnect physical input passthrough."),
            N_("Keep both return shortcuts available."),
        )
        checklist = [widgets.note("• " + tr(requirement)).view for requirement in requirements]
        self.module.add(feature_details.disclosure(
            N_("Viewer requirements"), *checklist,
            widgets.note(tr("Assignments stay on this computer; confirm the viewer after every restart or reconnect.")).view))
        row = widgets.stack(vertical=False, spacing=8)
        self.confirm = widgets.action_button(tr("Confirm viewer for this session"), self._confirm)
        self.stop = widgets.action_button(tr("Stop using viewer"), self._stop)
        row.addArrangedSubview_(self.confirm.view)
        row.addArrangedSubview_(self.stop.view)
        self.module.add(row, full_width=False)
        self.refresh()

    def _choice(self, label, changed):
        self.module.add(widgets.Label(label, theme.TYPE["small"], ink="ink_2").view)
        choice = widgets.MenuChoice([("", tr("Unavailable"))], on_change=changed)
        choice.popup.setAccessibilityLabel_(label)
        self.module.add(choice.view)
        return choice

    def _settings(self):
        return self.store.current()

    def refresh(self):
        settings = self._settings()
        result = self.controller.refresh_display_peers()
        hide = settings.get("hide_addresses", False)
        key = json.dumps((hide, settings.get("display_peers"), settings.get("layout"),
                          [(p.get("id"), p.get("name"), p.get("label"), p.get("platform"))
                           for p in settings.get("peers", [])],
                          result, self.controller._display_peer_confirmed,
                          self.controller._display_peer_viewers), sort_keys=True)
        if key == self._key:
            return
        self._key = key
        screens = settings.get("layout", {}).get(settings.get("machine_id"), {}).get("displays", {})
        saved = settings.get("display_peers", {}).get("assignments", {})
        self.host.set_choices([(key, tr("Screen {number}").format(number=screen_number(key)))
                               for key in sorted(set(screens) | set(saved))] or [("", tr("Unavailable"))])
        peers = peerlist.desktops(settings.get("peers", []))
        names = {peer["id"]: peerlist.label_for(settings.get("peers", []), peer_id=peer["id"], hide=hide)
                 or tr("an unknown computer") for peer in peers}
        self.peer.set_choices(list(names.items())
                              or [("", tr("Pair a desktop VM first"))])
        assignment_key = (self.host.value, json.dumps(saved, sort_keys=True))
        if assignment_key != getattr(self, "_assignment_key", None):
            self._load_assignment()
            self._assignment_key = assignment_key
        else:
            self._guest_choices()
        self.summary.set("\n".join(tr("Screen {display}: {vm}, guest screen {guest}").format(
            display=screen_number(key), vm=names.get(binding.get("peer"), tr("Unpaired VM")),
            guest=screen_number(binding.get("target_display", ""))) for key, binding in saved.items())
            or tr("No screens assigned to a VM."))
        self._update_status()

    def _guest_choices(self):
        screens = self._settings().get("layout", {}).get(self.peer.value, {}).get("displays", {})
        self.guest.set_choices([(key, tr("Screen {number}").format(number=screen_number(key)))
                                for key in screens] or [("", tr("Guest screens unavailable"))])

    def _load_assignment(self):
        saved = self._settings().get("display_peers", {}).get("assignments", {}).get(self.host.value, {})
        if saved:
            self.peer.value = saved.get("peer", "")
        self._guest_choices()
        if saved:
            self.guest.value = saved.get("target_display", "")

    def _host_changed(self, _value):
        self.confirmation.value = False
        self._load_assignment()
        self._update_status()

    def _peer_changed(self, _value):
        self.confirmation.value = False
        self._guest_choices()
        self._update_status()

    def _update_status(self):
        saved = self._settings().get("display_peers", {}).get("assignments", {})
        assigned = self.host.value in saved
        binding = saved.get(self.host.value, {})
        matches = (binding.get("peer"), binding.get("target_display")) == (self.peer.value, self.guest.value)
        active = self.host.value in self.controller._display_peer_confirmed
        self.clear.set_enabled(assigned)
        self.stop.set_enabled(active)
        self.assign.set_enabled(bool(self.host.value and self.peer.value and self.guest.value))
        self.confirm.set_enabled(assigned and matches and self.confirmation.value and not active)
        if not assigned:
            text = tr("Choose the host screen, VM and guest screen, then assign them.")
        elif getattr(self.controller.cfg, "input_mode", "both") != "both" or self.controller.cfg.ignored_inputs:
            text = tr("Send both keyboard and mouse. Clear Keep keys and mouse buttons on this computer before confirming the VM viewer.")
        elif self.host.value not in self.controller._display_peer_viewers:
            text = reason_text("viewer_missing")
        else:
            reason = self.controller._display_peer_result["inactive"].get(self.host.value)
            text = reason_text(reason) if reason else (tr("VM screen crossing ready for this session.") if active
                                                      else reason_text("confirmation_required"))
        self.status.set(text)

    def _assign(self):
        try:
            self.controller.deactivate_display_peer(self.host.value)
            self.store.set_display_peer(self.host.value, self.peer.value, self.guest.value)
        except SettingsError as exc:
            self.status.set(reason_text(str(exc)), ink="fault")
            return
        self.confirmation.value = False
        self.refresh()

    def _clear(self):
        self.controller.deactivate_display_peer(self.host.value)
        self.store.set_display_peer(self.host.value, None)
        self.confirmation.value = False
        self.refresh()

    def _confirm(self):
        if not self.confirmation.value:
            return
        if not self.controller.activate_display_peer(self.host.value):
            self.status.set(tr("Viewer confirmation failed. Check the screen, VM connection and input permissions."), ink="fault")
            return
        self.confirmation.value = False
        self.refresh()

    def _stop(self):
        self.controller.deactivate_display_peer(self.host.value)
        self.confirmation.value = False
        self.refresh()
