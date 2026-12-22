"""Native Crossing controls for this Mac's local display actions."""

import copy
import getpass
import uuid
import time

import AppKit
import objc

import desktop_mac
import input_injector_mac
import theme
import tokens
import widgets
import feature_details
import shell_windows_mac
from core import display_identity, local_actions, peerlist, return_edge, virtual_desktops, shell_targets, server_ssh
from core.i18n import N_, tr

EDGE_NAMES = {"left": N_("Left"), "right": N_("Right"), "top": N_("Top"), "bottom": N_("Bottom")}
CORNER_NAMES = {"top_left": N_("Top left"), "top_right": N_("Top right"),
                "bottom_left": N_("Bottom left"), "bottom_right": N_("Bottom right")}
ACTION_NAMES = {"next": N_("Next Space"), "previous": N_("Previous Space"), "desktop": N_("Desktop number"),
                "wrap": N_("Wrap to opposite edge"), "escape": N_("Full-screen escape"),
                "shell": N_("Shell window"), "ssh": N_("Open SSH terminal")}
SHORTCUT_NAMES = {"previous": N_("Previous Space shortcut"), "next": N_("Next Space shortcut"),
                  "normal": N_("Normal desktop shortcut")}


class _Preview(AppKit.NSView):
    def init(self):
        self = objc.super(_Preview, self).init()
        if self is not None:
            self.row = None
            self.setHidden_(True)
            self.setAccessibilityElement_(True)
            self.setAccessibilityRole_(AppKit.NSAccessibilityImageRole)
        return self

    @objc.python_method
    def show_assignment(self, row):
        # Only spatial assignments have a diagram. The grouped row follows this view's visibility.
        self.row = row if row and row["shape"] != "hotkey" else None
        self.setHidden_(self.row is None)
        self.setNeedsDisplay_(True)

    def drawRect_(self, _dirty):
        row = self.row
        if row is None:
            return
        bounds = self.bounds()
        x, y, width, height = 20, 14, max(20, bounds.size.width - 40), bounds.size.height - 28
        theme.colour("edge").setStroke()
        outline = AppKit.NSBezierPath.bezierPathWithRect_(((x, y), (width, height)))
        outline.setLineWidth_(1)
        outline.stroke()
        theme.colour("signal").setStroke()
        if row["shape"] == "rectangle":
            rx, ry, rw, rh = row["rect"]
            path = AppKit.NSBezierPath.bezierPathWithRect_(
                ((x + rx * width, y + (1 - ry - rh) * height), (rw * width, rh * height)))
            path.setLineWidth_(3)
            path.stroke()
            return
        edge = row["edge"]
        low, high = row.get("span", [0, 1])
        if row["shape"] == "corner":
            end = row["corner"].split("_")[0 if edge in ("left", "right") else 1]
            low, high = (0, .2) if end in ("top", "left") else (.8, 1)
        def segment(side):
            path = AppKit.NSBezierPath.bezierPath()
            if side in ("left", "right"):
                px = x if side == "left" else x + width
                first, last = (px, y + (1-high)*height), (px, y + (1-low)*height)
            else:
                py = y + height if side == "top" else y
                first, last = (x + low*width, py), (x + high*width, py)
            path.moveToPoint_(first)
            path.lineToPoint_(last)
            path.setLineWidth_(4)
            path.stroke()
        segment(edge)
        if row["action"] == "wrap" or (row["shape"] == "edge" and
                row["action"] in ("next", "previous") and not row.get("peer")):
            theme.colour("ink_2").setStroke()
            segment(return_edge.OPPOSITE[edge])


class Editor:
    def __init__(self, window):
        for _ in self._build(window):
            pass

    @classmethod
    def prepare(cls, window):
        editor = cls.__new__(cls)
        yield from editor._build(window)
        return editor

    def _build(self, window):
        self.window = window
        self.controller = window.controller
        # Set by a page that wraps this editor's rows; called once a change shows or hides some.
        self.on_rows_changed = None
        self.module = widgets.Module()
        self.controls = []
        self.geometry_rows = {}
        self.geometry_titles = {}
        self.module.add(widgets.with_alpha(widgets.Label(tr("Spaces and wrap-around"), theme.TYPE["body"], 600).view, "crossing-local-actions"))
        self.module.add(widgets.note(tr("New actions start off. A paired target switches desktops on that computer only when it accepts remote actions.")).view)
        self.saved = widgets.MenuChoice([("", tr("New assignment"))], on_change=self.select_row)
        self._row(tr("Desktop action assignment"), self.saved.view)
        self.display = widgets.MenuChoice([("", tr("No screen available"))], on_change=lambda _: self.preview())
        self._row(tr("Trigger screen"), self.display.view)
        self.action = widgets.MenuChoice([
            ("none", tr("Nothing")), ("next", tr("Next Space")), ("previous", tr("Previous Space")),
            ("desktop", tr("Desktop number")),
            ("wrap", tr("Wrap to opposite edge")), ("escape", tr("Full-screen escape")),
            ("ssh", tr("Open SSH terminal"))],
            on_change=lambda _: self.preview())
        self._row(tr("Desktop action"), self.action.view)
        # The target is the SSH action's main choice, so it sits with the action, not in Zone details.
        self.ssh_peer = widgets.MenuChoice([("", tr("Other…"))], on_change=lambda _: self.preview())
        self.ssh_peer_row = self._row(tr("SSH target"), self.ssh_peer.view)
        ssh_entry_box, self.ssh_entry = widgets.field(mono=False)
        ssh_secret_box, ssh_secret = widgets.field(mono=False, secure=True)
        ssh_secret_box.setHidden_(True)
        self._ssh_entry_boxes = (ssh_entry_box, ssh_secret_box)
        self._ssh_entry_fields = (self.ssh_entry, ssh_secret)
        for field in self._ssh_entry_fields:
            field.setPlaceholderString_(tr("Alias or user@host:port"))
            # The row labels only the stack that holds the plain and private fields, so name each
            # field itself; otherwise VoiceOver reads the placeholder in place of "SSH address".
            field.setAccessibilityLabel_(tr("SSH address"))
        ssh_entries = widgets.stack()
        for box in self._ssh_entry_boxes:
            widgets.add(ssh_entries, box)
        self.ssh_entry_row = self._row(tr("SSH address"), ssh_entries)
        ssh_user_box, self.ssh_user = widgets.field(mono=False)
        self.ssh_user.setStringValue_(getpass.getuser())
        self.ssh_user_row = self._row(tr("SSH user"), ssh_user_box)
        ssh_user_box.setToolTip_(tr("Enter the account name here when your SSH address does not include one."))
        self.ssh_host_status = widgets.note()
        self.module.add(self.ssh_host_status.view)
        self.ssh_targets = {}
        self.ordinary_actions = list(self.action.choices)
        self.enabled = widgets.Switch(tr("Enable this action"), on_change=lambda _: self.preview())
        self.module.add(self.enabled.view)
        action_module = self.module
        self.module = widgets.Module()
        zone_module = self.module
        yield
        self.shape = widgets.MenuChoice([("edge", tr("Edge or part of an edge")),
                                         ("corner", tr("Corner")), ("rectangle", tr("Interior rectangle"))],
                                        on_change=lambda _: self.preview())
        self.shape.set_choices(self.shape.choices + [("hotkey", tr("Shortcut"))])
        self._row(tr("Zone"), self.shape.view)
        self.hotkey = widgets.JumpKeyRecorder("", on_change=self.record_hotkey,
                                              on_arm=self.set_recording)
        self.hotkey.view.setAccessibilityLabel_(tr("Beamer trigger shortcut"))
        self.hotkey_row = self._recorder_row(tr("Trigger shortcut"), self.hotkey)
        yield
        self.desktop = widgets.MenuChoice([(str(number), tr("Desktop {number}").format(number=number))
                                           for number in range(1, 17)], on_change=lambda _: self.preview())
        self.desktop_row = self._row(tr("Desktop number"), self.desktop.view)
        self.machine = widgets.MenuChoice([("", tr("This Mac"))], on_change=lambda _: self.preview())
        self.machine_row = self._row(tr("Computer whose desktop changes"), self.machine.view)
        yield
        self.continuation = widgets.MenuChoice([("", tr("Stay on this Mac"))], on_change=lambda _: self.preview())
        self.continuation.popup.setEnabled_(False)
        self.continuation_row = self._row(tr("After the verified last Space"), self.continuation.view)
        self.edge = widgets.MenuChoice([(key, tr(EDGE_NAMES[key])) for key in return_edge.EDGES],
                                       on_change=lambda _: self.preview())
        self.edge_row = self._row(tr("Side"), self.edge.view)
        yield
        self.corner = widgets.MenuChoice([(key, tr(CORNER_NAMES[key])) for key in return_edge.CORNERS],
                                         on_change=lambda _: self.preview())
        self.corner_row = self._row(tr("Corner"), self.corner.view)
        yield
        self.geometry = {}
        for key, title, default in (("start", N_("Start of edge (%)"), 0), ("end", N_("End of edge (%)"), 100),
                                    ("x", N_("Rectangle left (%)"), 40), ("y", N_("Rectangle top (%)"), 40),
                                    ("width", N_("Rectangle width (%)"), 20), ("height", N_("Rectangle height (%)"), 20)):
            ruler = widgets.Ruler(0, 100, (0, 50, 100), step=1, minor=10,
                                  on_change=lambda _: self.preview(), title=tr(title), arrow_step=1)
            ruler.value = default
            self.geometry[key] = ruler
            self.geometry_titles[key] = title
            self.geometry_rows[key] = self._row(tr(title), ruler.view)
            if key == "start":
                ruler.view.setToolTip_(tr("Measure from the left on a horizontal edge or from the top on a vertical edge."))
            elif key == "end":
                ruler.view.setToolTip_(tr("Measure from the left or top. The end must come after the start."))
            yield
        self.target = widgets.MenuChoice([("normal", tr("Configured normal desktop")),
                                         ("previous", tr("Previous Space")), ("next", tr("Next Space"))],
                                        on_change=lambda _: self.preview())
        self.target_row = self._row(tr("Desktop for fullscreen escape"), self.target.view)
        self.action_module = action_module
        self.module = self.action_module
        self.module.add(feature_details.disclosure(N_("Where or how this action starts"), zone_module.view,
                                                  on_close=self.cancel_recorders))
        self.module.add(widgets.note(tr("Crossing to another computer requires a verified last Space; detection is unavailable on this Mac.")).view)
        self.drawing = _Preview.alloc().init()
        self.drawing.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.drawing.heightAnchor().constraintEqualToConstant_(125).setActive_(True)
        self.module.add(self.drawing)
        yield
        self.preview_note = widgets.note()
        self.module.add(self.preview_note.view)
        self.apply = widgets.action_button(tr("Save desktop action assignment"), self.apply_row)
        self.module.add(self.apply.view)
        self.setup_module = widgets.Module()
        self.module = self.setup_module
        self.shortcut_controls = {}
        self.setup_roots = {}
        self.checked_controls = {}
        yield
        for key, title in SHORTCUT_NAMES.items():
            shortcut_module = widgets.Module()
            self.module = shortcut_module
            recorder = widgets.JumpKeyRecorder("", on_change=lambda value, key=key: self.record(key, value),
                                               on_arm=self.set_recording)
            recorder.view.setAccessibilityLabel_(tr(title))
            self.shortcut_controls[key] = recorder
            self.module.add(recorder.view)
            if key == "normal":
                self.module.add(widgets.note(tr("Record the system shortcut for a regular desktop used by fullscreen escape.")).view)
            button = widgets.action_button(tr("Test shortcut"), lambda key=key: self.check(key))
            button.view.setToolTip_(tr("Sends the recorded shortcut now and may switch your desktop."))
            self.controls.append(button)
            self.module.add(button.view)
            checked = widgets.Switch(tr("I checked this shortcut’s destination"),
                                     on_change=lambda value, key=key: self.mark_checked(key, value))
            self.checked_controls[key] = checked
            self.setup_roots[key] = shortcut_module.view
            self.module.add(checked.view)
            self.setup_module.add(feature_details.disclosure(title, shortcut_module.view,
                                                            on_close=self.cancel_recorders))
            yield
        self.module = self.setup_module
        self.reset = widgets.action_button(tr("Reset system desktop shortcuts"), self.reset_shortcuts)
        reset_row = widgets.stack()
        inset = tokens.GROUPED["option_inset"]
        reset_row.setEdgeInsets_(AppKit.NSEdgeInsetsMake(0, inset, 0, inset))
        widgets.add(reset_row, self.reset.view)
        self.module.add(reset_row)
        yield
        numbered_module = widgets.Module()
        self.module = numbered_module
        self.numbered_index = widgets.MenuChoice([(str(number), tr("Desktop {number}").format(number=number))
                                                  for number in range(1, 17)], on_change=self.load_numbered)
        self._row(tr("Desktop number to configure"), self.numbered_index.view)
        self.numbered_recorder = widgets.JumpKeyRecorder("", on_change=self.record_numbered,
                                                        on_arm=self.set_recording)
        self._recorder_row(tr("Recorded OS shortcut"), self.numbered_recorder)
        yield
        self.numbered_check_button = widgets.action_button(tr("Test shortcut for desktop {number}").format(number=1), self.check_numbered)
        self.numbered_check_button.view.setToolTip_(tr("Sends the recorded shortcut now and may switch your desktop."))
        self.module.add(self.numbered_check_button.view)
        self.numbered_checked = widgets.Switch(tr("I checked this desktop is reached"),
                                               on_change=self.mark_numbered)
        self.module.add(self.numbered_checked.view)
        self.module = self.setup_module
        self.setup_roots['numbered'] = numbered_module.view
        self.module.add(feature_details.disclosure(N_("Numbered desktop shortcuts"), numbered_module.view,
                                                  on_close=self.cancel_recorders))
        self.module.add(feature_details.disclosure(N_("Desktop shortcut requirements"), widgets.note(tr("Enable or change Mission Control shortcuts in System Settings → Keyboard → Keyboard Shortcuts. Beamer cannot verify which desktop a shortcut reaches. Check that the normal shortcut leads to your normal desktop. Relative escape may reach another fullscreen Space; an app can change its own fullscreen state when focus moves.")).view))
        self.setup_status = widgets.note()
        self.module.add(self.setup_status.view)
        yield
        self.permissions_module = widgets.Module()
        self.module = self.permissions_module
        self.accept_remote = widgets.Switch(tr("Allow paired computers to switch this Mac’s Spaces"),
                                            on_change=lambda _: self.save_accept_remote())
        self.module.add(self.accept_remote.view)
        excluded_box, self.excluded = widgets.field(mono=False)
        self.excluded.setPlaceholderString_(tr("App bundle identifiers, separated by commas"))
        self._row(tr("Apps excluded from fullscreen escape"), excluded_box)
        self.excluded_button = widgets.action_button(tr("Save excluded apps"), self.save_excluded)
        self.module.add(self.excluded_button.view)
        self.status = widgets.note()
        self.module.add(self.status.view)
        self.module = self.action_module
        self.action_status = widgets.note()
        self.module.add(self.action_status.view)
        yield
        yield from self.load_steps(self.controller.cfg.virtual_desktops)

    def _row(self, title, view):
        # Let longer captions use their natural width or stack above the control.
        row, _ = widgets.field_row(title, view, label_max=None)
        self.module.add(row)
        return row

    def _recorder_row(self, title, recorder):
        # The two-line keycap is taller than a standard field. Keep both edges clear of the rules.
        inset = widgets.box()
        inset.addSubview_(recorder.view)
        widgets.pin(recorder.view, inset, (5, 0, 5, 0))
        return self._row(title, inset)

    def load(self, config):
        for _ in self.load_steps(config):
            pass

    def load_steps(self, config):
        self.config = virtual_desktops.normalise(config, platform="mac")
        self.refresh_shell_choices()
        yield
        self.refresh_displays()
        self.refresh_machines()
        yield
        for key, recorder in self.shortcut_controls.items():
            recorder.set_value(self.config["shortcuts"][key])
            recorder.view.setAccessibilityLabel_(tr(SHORTCUT_NAMES[key]))
            self.checked_controls[key].value = self.config["setup_checked"][key]
            yield
        self.load_numbered(self.numbered_index.value)
        self.accept_remote.value = self.config["accept_remote"]
        self.excluded.setStringValue_(", ".join(self.config["excluded_apps"]))
        self._saved_choices()
        yield
        self.select_row(self.saved.value)

    def refresh_shell_choices(self):
        self.shell_checked_at = time.monotonic()
        try:
            windows = shell_windows_mac.windows()
        except Exception:
            windows = []
        selected = getattr(self, 'shell_targets', {}).get(self.action.value)
        held = [{'action': 'shell', 'shell': selected}] if selected else []
        self.shell_targets, rows = shell_targets.choices(windows, self.config['actions'] + held)
        self.available_shells = {key for key, _title, available in rows if available}
        self.action.set_choices(self.ordinary_actions + [
            (key, tr('Shell window: {title}').format(title=title) + ('' if available else tr(' — unavailable')))
            for key, title, available in rows])

    def refresh_displays(self):
        displays = self.controller.local_actions_backend.displays()
        self.display_aliases = local_actions.display_aliases(displays)
        self.display_signature = tuple(sorted(displays.items()))
        screens = {desktop_mac.stable_display_key(int(screen.deviceDescription().get("NSScreenNumber", -1))): screen.localizedName()
                   for screen in AppKit.NSScreen.screens() or ()}
        choices = [(key, screens.get(key) or tr("Screen {number}").format(number=index+1))
                   for index, key in enumerate(displays) if key not in self.display_aliases]
        for row in self.config["actions"]:
            if row["display"] not in displays and row["display"] not in dict(choices):
                choices.append((row["display"], tr("Disconnected screen: {name}").format(name=row["display"][-8:])))
        self.display.set_choices(choices or [("", tr("No screen available"))])

    def cancel_recorders(self):
        for recorder in (self.hotkey, self.numbered_recorder, *self.shortcut_controls.values()):
            recorder.cancel()

    def navigation_state(self):
        choices = ('saved', 'display', 'action', 'shape', 'edge', 'corner', 'target', 'desktop',
                   'machine', 'continuation', 'ssh_peer', 'numbered_index')
        return dict(choices={key: getattr(self, key).value for key in choices},
                    enabled=self.enabled.value, hotkey=self.hotkey.value,
                    fields={key: str(getattr(self, key).stringValue()) for key in ('ssh_user', 'ssh_entry')},
                    geometry={key: ruler.value for key, ruler in self.geometry.items()})

    def restore_navigation_state(self, state):
        for key, value in state['choices'].items():
            getattr(self, key).value = value
        self.enabled.value = state['enabled']
        self.hotkey.set_value(state['hotkey'])
        for key, value in state['fields'].items():
            getattr(self, key).setStringValue_(value)
        for key, value in state['geometry'].items():
            self.geometry[key].value = value
        self.load_numbered(self.numbered_index.value)
        self.preview()

    def ssh_target(self):
        """The edited SSH target, or None; a paired peer's address with the typed user."""
        try:
            if self.ssh_peer.value:
                base = self.ssh_targets.get(self.ssh_peer.value)
                return server_ssh.normalise_target(dict(base, user=self.ssh_user.stringValue().strip())) if base else None
            return server_ssh.parse_entry(self.ssh_entry.stringValue(), self.ssh_user.stringValue())
        except server_ssh.SSHError:
            return None

    def refresh_machines(self):
        hide = getattr(self.controller.cfg, "hide_addresses", False)
        field = self._ssh_entry_fields[bool(hide)]
        if self.ssh_entry is not field:
            field.setStringValue_(self.ssh_entry.stringValue())
            self.ssh_entry.setStringValue_("")
            self.ssh_entry = field
        self._ssh_entry_boxes[0].setHidden_(hide)
        self._ssh_entry_boxes[1].setHidden_(not hide)
        choices = [("", tr("This Mac"))]
        departures = [("", tr("Stay on this Mac"))]
        peers = self.controller.book.peers()
        for peer in peers:
            identity = peer.get("id", "")
            if (identity and peer.get("in_use", True) is True and peer.get("port", 0) != 0
                    and peer.get("platform") in ("macos", "windows", "linux")):
                name = (peerlist.label_for(peers, peer_id=identity, hide=True) if hide
                        else peer.get("name") or peer.get("label")) or tr("an unknown computer")
                choices.append((identity, name))
                departures.append((identity, name))
        known = {identity for identity, _name in choices}
        for row in self.config["actions"]:
            for identity in (row.get("peer"), row.get("continuation")):
                if identity and identity not in known:
                    unavailable = tr("Unavailable computer: {name}").format(name=tr("an unknown computer"))
                    choices.append((identity, unavailable))
                    departures.append((identity, unavailable))
                    known.add(identity)
        self.machine.set_choices(choices)
        self.continuation.set_choices(departures)
        self.ssh_targets = {}
        ssh_choices = [("", tr("Other…"))]
        for peer in peers:
            identity = peer.get("id", "")
            host = peer.get("host", "")
            if (identity and host and peer.get("in_use", True) is True and peer.get("port", 0) != 0
                    and peer.get("platform") in ("macos", "windows", "linux")):
                name, address = display_identity.present(peer.get("name") or peer.get("label") or tr("Computer"),
                    host, hide=hide, neutral=peerlist.label_for(peers, peer_id=identity, hide=hide) or tr("Computer"))
                title = " · ".join(part for part in (name, address) if part)
                ssh_choices.append((identity, title))
                self.ssh_targets[identity] = {"host": host, "user": getpass.getuser(), "port": 22,
                                              "peer": identity}
        self.ssh_peer.set_choices(ssh_choices)

    def _saved_choices(self):
        self.saved.set_choices([("", tr("New assignment"))] + [
            (row["id"], " · ".join((tr(ACTION_NAMES[row["action"]]),
                                     tr(EDGE_NAMES[row["edge"]]) if row.get("edge") else
                                     tr("Shortcut") if row["shape"] == "hotkey" else tr("Rectangle"), row["display"][-8:])))
            for row in self.config["actions"]])

    def select_row(self, identity):
        row = next((row for row in self.config["actions"] if row["id"] == identity), {})
        display = row.get("display", self.display.value)
        self.display.value = self.display_aliases.get(display, display)
        self.action.value = (shell_targets.option(row['shell']) if row.get('action') == 'shell'
                             else row.get("action", "none"))
        self.enabled.value = row.get("enabled", False)
        self.shape.value = row.get("shape", "edge")
        self.edge.value = row.get("edge", "left")
        self.corner.value = row.get("corner", "top_left")
        self.target.value = row.get("target", "normal")
        self.desktop.value = str(row.get("desktop", 1))
        self.machine.value = row.get("peer", "")
        target = row.get("ssh", {})
        self.ssh_peer.value = target.get("peer", "")
        self.ssh_user.setStringValue_(target.get("user", getpass.getuser()))
        self.ssh_entry.setStringValue_(target.get("alias", "") if "alias" in target else
                                       server_ssh.format_entry(target) if target else "")
        self.continuation.value = row.get("continuation", "")
        self.hotkey.set_value(row.get("hotkey", ""))
        for key, value in zip(("start", "end"), row.get("span", [0, 1])):
            self.geometry[key].value = round(value * 100)
        for key, value in zip(("x", "y", "width", "height"), row.get("rect", [.4, .4, .2, .2])):
            self.geometry[key].value = round(value * 100)
        self.preview()

    def candidate(self):
        traversing = self.shape.value == "edge" and self.action.value in ("next", "previous") and not self.machine.value
        row = dict(id=self.saved.value or str(uuid.uuid4()), display=self.display.value,
                   action=self.action.value, enabled=self.enabled.value, shape=self.shape.value,
                   edge=self.edge.value, corner=self.corner.value, target=self.target.value,
                   desktop=int(self.desktop.value), peer="" if self.action.value in ("shell", "ssh") else self.machine.value,
                   hotkey=self.hotkey.value,
                   span=[self.geometry[key].value / 100 for key in ("start", "end")],
                   rect=[self.geometry[key].value / 100 for key in ("x", "y", "width", "height")])
        if self.action.value == "ssh":
            row.pop("peer", None)
        if self.action.value in self.shell_targets:
            row.update(action='shell', shell=self.shell_targets[self.action.value], peer='')
        if self.action.value == "ssh":
            row["ssh"] = self.ssh_target() or {}
        if traversing and self.continuation.value:
            row["continuation"] = self.continuation.value
        return row

    def preview(self):
        row = self.candidate()
        if row['action'] == 'shell':
            self.machine.value = ''
        if row["action"] == "ssh":
            self.machine.value = ""
        self.machine.popup.setEnabled_(row['action'] not in ('shell', 'ssh'))
        shape = row["shape"]
        if row["action"] == "ssh":
            self.shape.set_choices([(key, title) for key, title in self.shape.choices if key != "rectangle"])
            if shape == "rectangle":
                self.shape.value = "edge"
                row["shape"] = shape = "edge"
        elif not any(key == "rectangle" for key, _title in self.shape.choices):
            self.shape.set_choices(list(self.shape.choices) + [("rectangle", tr("Interior rectangle"))])
        self.edge_row.setHidden_(shape in ("rectangle", "hotkey"))
        self.corner_row.setHidden_(shape != "corner")
        self.target_row.setHidden_(row["action"] != "escape")
        self.hotkey_row.setHidden_(shape != "hotkey")
        self.desktop_row.setHidden_(row["action"] != "desktop")
        self.machine_row.setHidden_(row["action"] in ("none", "wrap", "escape"))
        ssh = row["action"] == "ssh"
        self.ssh_peer_row.setHidden_(not ssh)
        self.ssh_entry_row.setHidden_(not ssh or bool(self.ssh_peer.value))
        # A paired peer supplies the address; "Other…" takes an alias or user@host:port instead.
        self.ssh_user_row.setHidden_(not ssh or not self.ssh_peer.value)
        self.ssh_host_status.view.setHidden_(not ssh)
        if ssh:
            try:
                target = row.get("ssh") or self.ssh_target()
                status = server_ssh.known_host(target)
                self.ssh_host_status.set(tr("Known host") if status == "known" else
                                         tr("SSH alias: ssh resolves it from your SSH config") if status == "alias" else
                                         tr("First connection: ssh will ask you to check the host key"))
            except server_ssh.SSHError:
                self.ssh_host_status.set("")
        self.continuation_row.setHidden_(shape != "edge" or row["action"] not in ("next", "previous") or bool(row["peer"]))
        for key, view in self.geometry_rows.items():
            visible = (shape == "edge" and key in ("start", "end")) or (
                shape == "rectangle" and key not in ("start", "end"))
            view.setHidden_(not visible)
        valid = virtual_desktops.normalise({"actions": [row]})["actions"]
        self.drawing.show_assignment(valid[0] if valid else None)
        display = self.display.popup.titleOfSelectedItem() or tr("Screen")
        description = (tr("{display}, shortcut {key}, {action}").format(
            display=display, key=row["hotkey"], action=self.action.popup.titleOfSelectedItem()) if shape == "hotkey"
            else tr("{display}, {side}, {start} to {end} percent, {action}").format(
                display=display, side=tr(EDGE_NAMES[row["edge"]]), start=self.geometry["start"].value,
                end=self.geometry["end"].value, action=self.action.popup.titleOfSelectedItem()))
        for control in (self.edge, self.action, self.shape):
            control.popup.setAccessibilityLabel_(description)
        self.drawing.setAccessibilityLabel_(description)
        for key, ruler in self.geometry.items():
            ruler.title = tr("{display}, {geometry}, {action}").format(
                display=display, geometry=tr(self.geometry_titles[key]), action=self.action.popup.titleOfSelectedItem())
        if shape == "rectangle":
            self.drawing.setAccessibilityLabel_(tr("{display}, fullscreen escape rectangle, left {x}, top {y}, width {width}, height {height} percent").format(
                display=display, **{key: self.geometry[key].value for key in ("x", "y", "width", "height")}))
        message = ""
        if row["action"] == "wrap":
            opposite = return_edge.OPPOSITE[row["edge"]]
            arrival = [tr(ACTION_NAMES[item["action"]]) for item in self.config["actions"]
                       if item["display"] == row["display"] and item.get("edge") == opposite
                       and item["id"] != self.saved.value and item["enabled"]]
            message = tr("Returns at the opposite edge of this screen. Departure: {departure}; arrival: {arrival}.").format(
                departure=tr(EDGE_NAMES[row["edge"]]), arrival=tr(EDGE_NAMES[opposite]))
            if arrival:
                message += " " + tr("After retreat, the arrival edge leads to: {actions}.").format(actions=", ".join(arrival))
            displays = desktop_mac.stable_display_map()
            rect = displays.get(row["display"])
            if rect is not None and len(displays) > 1:
                message += " " + tr("This zone replaces normal pointer movement to the next screen along this edge.")
            message += " " + tr("Another pointer-wrapping app may interfere.")
        elif row["action"] == "escape":
            message = tr("Arms only for a confirmed focused fullscreen window on this screen. Edges use resistance; interior rectangles use a 500 ms dwell. Unknown detection leaves the underlying action in place.")
            underlying = [tr(ACTION_NAMES[item["action"]]) for item in self.config["actions"]
                          if item["display"] == row["display"] and item["action"] != "escape"
                          and item.get("edge") == row["edge"] and item["enabled"]]
            if underlying:
                message += " " + tr("Underlying action: {actions}.").format(actions=", ".join(underlying))
        elif shape == "edge" and row["action"] in ("next", "previous") and not row["peer"]:
            message = tr("Continue from this screen's opposite edge after switching Space. Beamer cannot confirm the last Space by counting switches.")
        elif row['action'] == 'shell':
            message = (tr('Focus this existing terminal window. No command runs. Select it again after restarting Beamer.')
                       if self.action.value in self.available_shells else
                       tr('This terminal window is unavailable. Open a terminal, then reopen these settings to select its window.'))
        elif row["action"] == "ssh":
            message = tr("Open a local terminal and connect with your own SSH configuration and keys.")
            target = row.get("ssh")
            if target and local_actions.ssh_unavailable_reason(target, platform="mac") == "no_terminal":
                message += " " + tr("No terminal is available to open this SSH target.")
        if not valid and row["action"] != "none":
            message = tr("Choose a valid zone: edge start must precede end; rectangles must fit inside the screen; corners must share the selected side. Wrap uses an edge, and only escape uses an interior rectangle.")
        self.preview_note.set(message)
        self.refresh_status()
        if self.on_rows_changed is not None:
            # A page that wraps these rows shows or hides each wrapper with the row it holds.
            self.on_rows_changed()

    def apply_row(self):
        candidate = self.candidate()
        rows = [row for row in self.config["actions"] if row["id"] != self.saved.value]
        if candidate["action"] != "none":
            valid = virtual_desktops.normalise({"actions": [candidate]})["actions"]
            if not valid:
                self.preview()
                return
            rows.extend(valid)
        self.config["actions"] = rows
        displays = self.controller.local_actions_backend.displays()
        probe = virtual_desktops.Engine(self.config, platform="mac")
        probe.feed(displays, (0, 0), 0, 0, permission=False,
                   machine_zones=self.controller.local_actions_backend.machine_zones(displays))
        self.config = probe.config
        self.commit()
        self._saved_choices()
        self.saved.value = candidate["id"] if candidate["action"] != "none" else ""
        self.select_row(self.saved.value)

    def record_hotkey(self, value):
        self.preview()

    def set_recording(self, armed):
        recorders = [self.hotkey, self.numbered_recorder] + list(self.shortcut_controls.values())
        self.controller.jump_recording = any(recorder.monitor is not None for recorder in recorders)

    def load_numbered(self, key):
        self.numbered_recorder.cancel()
        chord = self.config["numbered_shortcuts"].get(key, "")
        self.numbered_recorder.set_value(chord)
        self.numbered_check_button.set_title(tr("Test shortcut for desktop {number}").format(number=key))
        self.numbered_recorder.view.setAccessibilityLabel_(
            tr("macOS switch to Desktop {number} shortcut").format(number=key))
        self.numbered_checked.value = self.config["numbered_checked"].get(key, False)
        # Only a recorded shortcut can be marked checked; the saved settings keep no tick without one.
        self.numbered_checked.set_enabled(bool(chord))

    def record_numbered(self, value):
        key = self.numbered_index.value
        self.config["numbered_shortcuts"][key] = value
        self.config["numbered_checked"][key] = False
        self.numbered_checked.value = False
        self.commit()
        self.numbered_checked.set_enabled(bool(self.config["numbered_shortcuts"].get(key)))

    def mark_numbered(self, value):
        key = self.numbered_index.value
        self.config["numbered_checked"][key] = value
        self.commit()
        self.numbered_checked.value = self.config["numbered_checked"].get(key, False)

    def save_accept_remote(self):
        self.config["accept_remote"] = self.accept_remote.value
        self.commit()

    def commit(self):
        self.config = virtual_desktops.normalise(self.config, platform="mac")
        self.controller.cfg.virtual_desktops = copy.deepcopy(self.config)
        self.controller.local_actions.replace(self.config)
        self.window._changed()

    def record(self, key, value):
        self.config["shortcuts"][key] = value
        self.config["setup_checked"][key] = False
        self.checked_controls[key].value = False
        self.commit()

    def mark_checked(self, key, value):
        self.config["setup_checked"][key] = value
        self.commit()

    def reset_shortcuts(self):
        defaults = virtual_desktops.normalise(None, platform="mac")
        self.config.update(shortcuts=defaults["shortcuts"], setup_checked=defaults["setup_checked"])
        self.commit()
        self.load(self.config)

    def save_excluded(self):
        self.config["excluded_apps"] = [part.strip() for part in self.excluded.stringValue().split(",") if part.strip()]
        self.commit()

    def check(self, key):
        self.check_chord(self.config["shortcuts"].get(key))

    def check_numbered(self):
        self.check_chord(self.config["numbered_shortcuts"].get(self.numbered_index.value))

    def check_chord(self, chord):
        backend = self.controller.local_actions_backend
        self.controller.local_actions.cancel()
        buttons, modifiers = backend.physical_held()
        if not chord or buttons or modifiers or self.controller.redirecting:
            self.setup_status.set(tr("Release keys and buttons, return input here, and configure the shortcut before checking."))
            return
        try:
            with input_injector_mac._state_lock:
                if input_injector_mac._mods_down or input_injector_mac._held_codes or input_injector_mac._buttons_down:
                    self.setup_status.set(tr("Release the driving computer’s keys and buttons before checking."))
                    return
                local_actions.inject_chord(input_injector_mac.inject_key, chord)
            self.setup_status.set(tr("Shortcut requested. Check the destination, then mark it checked above; Beamer cannot confirm arrival."))
        except Exception:
            self.setup_status.set(tr("Shortcut failed or needs Accessibility permission. Use Beamer’s existing permission controls."))

    def refresh_status(self):
        if not hasattr(self, "status"):
            return
        # Empty status notes hide their own rows, so their parent modules own visibility.
        if (self.permissions_module.view.isHiddenOrHasHiddenAncestor()
                and self.action_module.view.isHiddenOrHasHiddenAncestor()):
            return
        if time.monotonic() - getattr(self, 'shell_checked_at', 0) > 1:
            self.refresh_shell_choices()
        displays = self.controller.local_actions_backend.displays()
        if tuple(sorted(displays.items())) != self.display_signature:
            self.refresh_displays()
        separate = AppKit.NSScreen.screensHaveSeparateSpaces()
        scope = (tr("Switches the system’s active screen; per-screen shortcut targeting is unverified.") if separate
                 else tr("Switches Spaces across your screens."))
        row = next((row for row in self.controller.cfg.virtual_desktops["actions"] if row["id"] == self.saved.value), {})
        state = tr("Limited detection")
        try:
            permission = self.controller.local_actions_backend.state(log_blocked=False)["permission"]
        except Exception:
            permission = False
        if not permission:
            state = tr("Needs permission: use Beamer’s existing Accessibility controls.")
        elif row.get("conflict"):
            state = tr("Inactive: this stretch conflicts with a computer or another desktop action. Resolve the assignment and apply it again.")
        elif self.display.value not in displays:
            state = tr("Not supported: this screen is disconnected.")
        elif row and row["action"] == "desktop":
            number = str(row["desktop"])
            if row.get("peer"):
                state = tr("Available when the paired computer accepts remote desktop actions.")
            elif not self.config["numbered_shortcuts"].get(number):
                state = tr("Desktop shortcut not configured")
            elif not self.config["numbered_checked"].get(number):
                state = tr("Check the desktop shortcut’s destination before enabling this action.")
        elif row and row.get("peer"):
            state = tr("Available when the paired computer accepts remote desktop actions.")
        elif row and row['action'] == 'shell':
            state = (tr('Available') if shell_targets.option(row['shell']) in self.available_shells
                     else tr('Terminal window unavailable; select its open window again.'))
            scope = tr('Focuses only the selected local terminal window. No command runs.')
        elif row and row["action"] != "wrap":
            key = row.get("target", row["action"])
            if not self.config["shortcuts"].get(key):
                state = tr("Shortcut not configured")
            elif row["action"] == "escape" and not self.config["setup_checked"].get(key):
                state = tr("Check the shortcut’s destination before enabling full-screen escape.")
        elif row and row["action"] == "wrap":
            state = tr("Available")
        self.status.set(state + ". " + scope)
        self.action_status.set(state + ". " + scope)
