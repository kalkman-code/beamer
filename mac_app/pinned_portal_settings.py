"""Native Files settings for local portal placement and ordinary file offers."""
import AppKit
import objc
import widgets
import theme
from core import pinned_portal, protocol
from core.i18n import N_, tr


POSITIONS = (("Left", "left"), ("Right", "right"), ("Top", "top"), ("Bottom", "bottom"),
             ("Top left", "top_left"), ("Top right", "top_right"),
             ("Bottom left", "bottom_left"), ("Bottom right", "bottom_right"))


class PinnedPortalSettings(AppKit.NSObject):
    @objc.python_method
    def configure(self, state, save):
        self._state, self._save = state, save
        self._building = False
        self._snapshot = None
        self._choices = {}
        module = widgets.Module()
        self.view = module.view
        module.add(widgets.with_alpha(widgets.Label(tr("Pinned portal"), theme.TYPE["body"], 600).view, "files-pinned-portal"))
        self.enabled = widgets.Switch(tr("Show a file drop target"), on_change=lambda value: self.save(enabled=value))
        self.receive = widgets.Switch(tr("Show verified arrivals from this computer"), on_change=lambda value: self.save(receive_enabled=value))
        module.add(self.enabled.view)
        self.peer = self.popup(module, N_("Drop target computer"), "peer_id", "peerChanged:")
        self.screen = self.popup(module, N_("Screen"), "screen_id", "screenChanged:")
        self.position = self.popup(module, N_("Position"), "position", "positionChanged:")
        opacity_head = widgets.stack(vertical=False, spacing=8)
        opacity_head.setAlignment_(AppKit.NSLayoutAttributeFirstBaseline)
        widgets.add(opacity_head, widgets.Label(tr("Visibility when idle"), theme.TYPE["body"], 500).view)
        self.idle_opacity_figure = widgets.Figure(
            str(pinned_portal.DEFAULT_IDLE_OPACITY), theme.TYPE["numeral_row"], "%", mono=False)
        self.idle_opacity_figure.view.setContentCompressionResistancePriority_forOrientation_(
            AppKit.NSLayoutPriorityRequired, AppKit.NSLayoutConstraintOrientationHorizontal)
        widgets.add(opacity_head, self.idle_opacity_figure.view, full_width=False)
        module.add(opacity_head)
        self.idle_opacity = widgets.Ruler(
            pinned_portal.MIN_IDLE_OPACITY, pinned_portal.MAX_IDLE_OPACITY,
            (10, 30, 50, 100), step=5, arrow_step=5, minor=18,
            on_change=self._opacity_changed, title=tr("Visibility when idle"),
        )
        module.add(self.idle_opacity.view)
        module.add(self.receive.view)
        module.add(widgets.note(tr("Pin a drop target to one edge of a screen. Dropping files sends an offer the other computer can accept in Transfers.")).view)
        self.status = widgets.note("")
        module.add(self.status.view)
        self.refresh()
        return self

    @objc.python_method
    def popup(self, module, title, field, action):
        module.add(widgets.Label(tr(title), theme.TYPE["body"], 500).view)
        control = widgets.choice_state()
        control.setTranslatesAutoresizingMaskIntoConstraints_(False)
        widgets.squeeze(control)
        control.setAccessibilityLabel_(tr(title))
        control.setTarget_(self)
        control.setAction_(action)
        module.add(widgets.themed_popup(control), full_width=False)
        return control

    def peerChanged_(self, _sender):
        self.save(peer_id=self._choices["peer_id"][self.peer.indexOfSelectedItem()][1])

    def screenChanged_(self, _sender):
        self.save(screen_id=self._choices["screen_id"][self.screen.indexOfSelectedItem()][1])

    def positionChanged_(self, _sender):
        self.save(position=self._choices["position"][self.position.indexOfSelectedItem()][1])

    @objc.python_method
    def _opacity_changed(self, value):
        opacity = pinned_portal.normalise_idle_opacity(value)
        self.idle_opacity_figure.set(str(opacity))
        self.save(idle_opacity=opacity)

    @objc.python_method
    def save(self, **changes):
        if self._building:
            return
        if self._save(**changes) is False:
            self.status.set(tr("Could not save pinned portal settings."))
        self._snapshot = None
        self.refresh()

    @objc.python_method
    def fill(self, control, field, choices, value):
        choices = list(choices)
        if value and not any(key == value for _name, key in choices):
            choices.append((tr("Saved choice is unavailable"), value))
        if choices != self._choices.get(field):
            self._choices[field] = choices
            control.removeAllItems()
            control.addItemsWithTitles_([name for name, _key in choices])
        index = next((index for index, (_name, key) in enumerate(choices) if key == value), 0)
        if control.indexOfSelectedItem() != index:
            control.selectItemAtIndex_(index)

    @objc.python_method
    def refresh(self):
        state = self._state()
        if state == self._snapshot:
            return
        self._snapshot = state
        config = pinned_portal.normalise(state.get("config"))
        self._building = True
        try:
            self.enabled.value = config["enabled"]
            self.receive.value = config["receive_enabled"]
            self.idle_opacity.value = config["idle_opacity"]
            self.idle_opacity_figure.set(str(config["idle_opacity"]))
            peers = [(tr("Choose a paired desktop"), "")]
            rows = state.get("peers", ())
            for peer in rows:
                ident = protocol.peer_id_text(peer["id"])
                name = peer["name"] if peer.get("eligible") else tr("{name} is unavailable").format(name=peer["name"])
                peers.append((name, ident))
            self.fill(self.peer, "peer_id", peers, config["peer_id"])
            screens = [(row["name"], row["id"]) for row in state.get("displays", ())]
            if not any(key == "primary" for _name, key in screens):
                screens.insert(0, (tr("Primary screen"), "primary"))
            self.fill(self.screen, "screen_id", screens, config["screen_id"])
            self.fill(self.position, "position", [(tr(name), key) for name, key in POSITIONS], config["position"])
            self.status.set(state.get("reason") or state.get("text", ""))
        finally:
            self._building = False
