"""The Overview's list of paired machines and the pairing sheet (WIRE.md section 6).

The list shows every machine this Mac has paired, each with its state, the two directions as that
machine's own switches, and a way to remove it. The sheet is the other half of pairing: this Mac
shows a code (and the same code as a QR) for another machine to enter, or enters one shown by a
machine it hears on the network, or at an address typed in. The sentences are core/peerlist.py's,
the same on Windows.

All of it runs on the main thread. The pairing itself blocks, so it runs on a thread of its own
and comes back through AppHelper; `PairingService` calls `store` and `peers` from its socket
threads, so nothing here hops to the main thread from those.
"""

import math
import re
import socket
import threading
import weakref

import AppKit
import objc
from PyObjCTools import AppHelper

import machines
import link_state
import motion
import qr
import theme
import widgets
import mobile_onboarding
from core import alpha as core_alpha
from core import display_identity, disk_usage, feature_flags, group_runtime, pairing, peerlist, desk_power, ways as core_ways
from core import protocol, secure_driver


class _MachineRowView(AppKit.NSView):
    list_row_owner = None


class _ReadoutField(AppKit.NSTextField):
    """Single-line tail-eliding readout line locked to one line height."""

    @objc.python_method
    def sync_line_height(self):
        constraint = getattr(self, "_fixed_height_constraint", None)
        size = getattr(self, "_fixed_height_size", None)
        if constraint is not None and size is not None:
            face = theme.font(size, 400, tabular=True)
            self.setFont_(face)
            sample = widgets.attributed("0", size, 400, "ink_3", wrap=False, tabular=True)
            probe = self.cell().copy()
            probe.setAttributedStringValue_(sample)
            cell_height = probe.cellSizeForBounds_(AppKit.NSMakeRect(0, 0, 1000, 1000)).height
            height = max(math.ceil(sample.size().height), math.ceil(cell_height))
            constraint.setConstant_(height)

    @objc.python_method
    def refresh_fonts(self):
        self.sync_line_height()


class _ComputerActions(AppKit.NSView):
    """Wrap intact action groups, retaining their order and callbacks."""

    def layout(self):
        width = widgets.available_column_width(self, self.bounds().size.width)
        groups = [view for view in self.subviews() if not view.isHidden()]
        sizes = [(min(view.fittingSize().width, width) if width > 0 else view.fittingSize().width,
                  view.fittingSize().height) for view in groups]
        lines, line, used = [], [], 0
        for index, (wide, _high) in enumerate(sizes):
            gap = 16 if index == len(sizes) - 1 else 8
            if line and used + gap + wide > width:
                lines.append(line)
                line, used = [], 0
            used += (gap if line else 0) + wide
            line.append(index)
        if line:
            lines.append(line)
        state = (tuple(tuple(line) for line in lines), tuple(sizes))
        if state != getattr(self, '_flow_state', None):
            self._flow_state = state
            AppKit.NSLayoutConstraint.deactivateConstraints_(getattr(self, '_flow_constraints', []))
            constraints, y = [], 0
            for line in lines:
                height = max(sizes[index][1] for index in line)
                x = 0
                for position, index in enumerate(line):
                    group = groups[index]
                    if position:
                        x += 16 if index == len(sizes) - 1 else 8
                    constraints.extend([
                        group.leadingAnchor().constraintEqualToAnchor_constant_(self.leadingAnchor(), x),
                        group.topAnchor().constraintEqualToAnchor_constant_(self.topAnchor(), y + (height - sizes[index][1]) / 2),
                        group.widthAnchor().constraintEqualToConstant_(sizes[index][0]),
                        group.heightAnchor().constraintEqualToConstant_(sizes[index][1]),
                    ])
                    x += sizes[index][0]
                if line[-1] == len(sizes) - 1 and getattr(self, 'trailing_last', False):
                    # Remove is separated by the free space, never by its position in the flow.
                    last = groups[line[-1]]
                    constraints[-4].setActive_(False)
                    constraints[-4] = last.trailingAnchor().constraintEqualToAnchor_(self.trailingAnchor())
                y += height + 8
            constraints.append(self.heightAnchor().constraintEqualToConstant_(max(0, y - 8)))
            self._flow_constraints = constraints
            AppKit.NSLayoutConstraint.activateConstraints_(constraints)
        objc.super(_ComputerActions, self).layout()

from core.desktop_context_wire import permissions as context_permissions
from core.i18n import tr, N_
from core.easy_pair import SAS_DIGITS

QR_SIDE = 176
CODE_GROUP = 3
CONTEXT_CHOICES = (
    ("enabled", "Share desktop context", "App identity and volume are included when sharing is on."),
    ("window_titles", "Window titles", "May reveal document, site or conversation names."),
    ("media", "Media", "May reveal track, artist and playback state."),
    ("presentation", "Presentation", "Shares the current slide number and slide count."),
    ("notes", "Speaker notes", "May reveal private presenter text. Requires presentation."),
)


def _screen_action(feature, peer):
    """Keep the direct viewer usable before paired setup is attached."""
    if feature.service.viewing(peer):
        return True, tr("Stop screen view")
    can_toggle = getattr(feature, "can_toggle", None) or feature.service.available
    caption = getattr(feature, "caption", None)
    return can_toggle(peer), caption(peer) if caption else tr("View screen")


def context_status(grant):
    if not grant["enabled"]:
        return tr("Desktop context off")
    selected = [label for field, label in (("window_titles", tr("window titles")), ("media", tr("media")),
                                          ("presentation", tr("presentation")), ("notes", tr("speaker notes"))) if grant[field]]
    scopes = (", ".join(selected[:-1]) + tr(" and ") + selected[-1]) if len(selected) > 1 else "".join(selected)
    return tr("Sharing app identity and volume") + (", " + scopes if scopes else "")


def grouped(code):
    """The six digits as two groups of three, which is how a person reads them across a room."""
    return " ".join(code[start:start + CODE_GROUP] for start in range(0, len(code), CODE_GROUP))


def seconds(count):
    return tr("Expires in {n} s").format(n=count)


def response_metrics_text(response, peer_response, jitter):
    values = (
        tr("Here:\u00a0{value}").format(value=f"{response} ms") if response is not None else None,
        tr("Other computer:\u00a0{value}").format(value=f"{peer_response} ms") if peer_response is not None else None,
        tr("Variation:\u00a0{value}").format(value=f"{jitter} ms") if jitter is not None else None,
    )
    return '\u00a0·\u00a0'.join(value for value in values if value)


class _RenameDelegate(AppKit.NSObject):
    def control_textView_doCommandBySelector_(self, control, _text_view, selector):
        if selector == "insertNewline:":
            self.panel._save_rename(self.token, control.stringValue())
            return True
        if selector == "cancelOperation:":
            self.panel._cancel_rename(self.token)
            return True
        return False




class _ComputerDirectionPopup(AppKit.NSPopUpButton):
    """Keep per-peer focus metadata on the native popup."""

    def alignmentRectInsets(self):
        # In its own settings row the popup's native shadow gutter would eat the row padding.
        return AppKit.NSEdgeInsetsMake(0, 0, 0, 0)


class MachinesPanel:
    def __init__(self, controller, settings_store, logger, owner, *, lazy=False):
        self.controller = controller
        self.settings_store = settings_store
        self.logger = logger
        self.owner = owner
        # Set by the app once the beacon listener exists.
        self.service = None
        self.open = False
        self.removing = None
        self.chosen = None
        self.pairing = False
        self._focus_after = None
        self.wide = True
        self._targets = []
        self._rows_key = None
        self._rows_deferred = False
        self._rename_views = {}
        self._cycle_controls = {}
        self._facts_labels = {}
        self._facts_stacks = {}
        self._response_labels = {}
        self._disk_notes = {}
        self._status_pills = {}
        self._toggle_components = []
        self._computer_wells = {}
        self.computer_more = {}
        self.directions_open = set()
        self._heard_key = None
        self._heard = []
        self._showing = False
        self._shown_outcome = None
        self._hosted = None
        self._pair_ink = "ink_2"
        self._pair_message = ""
        self._pair_private_message = None
        self._hosted_message = ""
        self._hosted_private_message = None
        self._qr_for = None
        self._context_access_notes = {}
        self._nearby_key = None
        self._nearby_confirm_sas = None
        self._nearby_confirm_attempt = None
        self.step = "choose"
        self.machines_module = None
        self._lists_work = None
        self.sheet = None
        self._sheet_work = None
        if not lazy:
            self.build_lists()
            self.build_sheet()

    # Building

    def build_lists(self):
        for _ in self.build_list_steps():
            pass

    def build_list_steps(self):
        while self.machines_module is None:
            if self._lists_work is None:
                self._lists_work = self._build_lists()
            try:
                next(self._lists_work)
            except StopIteration as result:
                self.machines_module = result.value
                self._lists_work = None
            except Exception:
                self._lists_work = None
                raise
            else:
                yield

    def _build_lists(self):
        machines = yield from self._machines_module_steps()
        yield from self._phone_module()
        return machines

    def build_sheet(self):
        for _ in self.build_sheet_steps():
            pass
        return self.sheet

    def build_sheet_steps(self):
        while self.sheet is None:
            if self._sheet_work is None:
                self._sheet_work = self._sheet()
            try:
                next(self._sheet_work)
            except StopIteration as result:
                self.sheet = result.value
                self._sheet_work = None
            except Exception:
                self._sheet_work = None
                raise
            else:
                yield
        return self.sheet

    def _machines_module(self):
        steps = self._machines_module_steps()
        try:
            while True:
                next(steps)
        except StopIteration as result:
            return result.value

    def _machines_module_steps(self):
        module = widgets.Module()
        self.phone_button = widgets.action_button(tr("Pair a phone"), self.owner._pair_mobile)
        self.phone_button.view.setHidden_(not feature_flags.PHONE_FEATURES or not feature_flags.PAIRING_QR_VISIBLE)
        self.pair_button = widgets.action_button(tr("Pair a computer"), self._toggle_sheet, style="primary")
        self.pair_actions = widgets.stack(spacing=8)
        widgets.add(self.pair_actions, self.pair_button.view, full_width=False)
        module.add(self.pair_actions)
        self.pairing_host = widgets.stack(spacing=0)
        self.pairing_host.setDetachesHiddenViews_(True)
        module.add(self.pairing_host)
        yield
        self.list = widgets.stack(spacing=8)
        module.add(self.list)
        self.empty = widgets.note(tr("No computers paired yet."))
        module.add(self.empty.view)
        line = widgets.stack(vertical=False, spacing=10)
        self.list_note = widgets.note(tr("Beamer reconnects when both computers are running."), reading=False)
        line.addArrangedSubview_(self.list_note.view)
        module.add(line)
        yield
        from group_controls import GroupControls
        self.groups = yield from GroupControls.prepare(getattr(self.controller.book, "group_runtime", None),
                                                       lambda: self.controller.cfg.hide_addresses,
                                                       lambda: self._own_name(hide=False))
        return module

    def phone_module(self):
        self.build_lists()
        return self.phone_pairing_module

    def _phone_module(self):
        module = widgets.Module()
        module.add(widgets.eyebrow(tr("Phone")))
        module.add(self.phone_button.view, full_width=False)
        self.phone_list = widgets.stack(spacing=8)
        self.phone_empty = widgets.note(tr("No phone paired yet."))
        self.phone_list_note = widgets.note(tr("Choose what this phone may receive. These permissions stay on this Mac."), reading=False)
        module.add(self.phone_list)
        module.add(self.phone_empty.view)
        module.add(self.phone_list_note.view)
        yield
        self.phone_context_preview = widgets.stack(spacing=8)
        self.phone_context_reason = widgets.note(tr("Pair a phone to enable this."), reading=False)
        widgets.add(self.phone_context_preview, self.phone_context_reason.view)
        self._context_preview_controls = []
        for _field, title, explanation in CONTEXT_CHOICES:
            switch = widgets.Switch(tr(title))
            switch.set_enabled(False)
            switch.view.setAccessibilityHelp_(tr("Pair a phone to enable this."))
            widgets.add(self.phone_context_preview, switch.view)
            widgets.add(self.phone_context_preview, widgets.note(tr(explanation), reading=False).view)
            self._context_preview_controls.append(switch)
            yield
        access = widgets.action_button(tr("Allow app access…"), lambda: None)
        access.set_enabled(False)
        access.view.setAccessibilityHelp_(tr("Pair a phone to enable this."))
        widgets.add(self.phone_context_preview, access.view, full_width=False)
        self._context_preview_controls.append(access)
        module.add(self.phone_context_preview)
        self.phone_pairing_module = module

    def groups_module(self):
        module = widgets.Module()
        module.add(self.groups.view)
        return module

    def own_name_module(self):
        from app_settings import PropertyRow
        module = widgets.Module()
        self.owner.names_same_switch = self.owner._make_same_switch("names")
        self.owner.names_same_marker = self.owner._same_marker("names")
        switch = self.owner.names_same_switch
        switch.words.view.setHidden_(True)
        # The Mac's own name leads, as each paired computer's card does; its facts are fine print
        # under it, and the Same names switch is a separate row after them.
        own_name = self.settings_store.current().get("name", "")
        name = widgets.Label(self._own_name(),
                             theme.TYPE["body"], 600)
        widgets.squeeze(name.view)
        rename = self._chip(tr("Rename"), lambda: self._begin_rename(None), tr("Rename this Mac"))
        own_row = PropertyRow(name.text, rename)
        name = own_row.words
        self._own_name_label = name
        module.add(own_row.view)
        box, edit = widgets.field(mono=False)
        edit.setAccessibilityLabel_(tr("This computer’s name"))
        edit.setStringValue_("" if self.controller.cfg.hide_addresses else own_name)
        box.setHidden_(True)
        note = widgets.note(tr("Only on this Mac"), reading=False)
        note.view.setHidden_(True)
        delegate = _RenameDelegate.alloc().init()
        delegate.panel, delegate.token = self, None
        edit.setDelegate_(delegate)
        # The rename field takes the name's place, directly under it, before the fine print.
        module.add(box)
        module.add(note.view)
        self.own_disk_note = widgets.Label(disk_usage.describe(disk_usage.local_usage()),
                                           theme.TYPE["small"], ink="ink_3", wrap=True)
        module.add(self.own_disk_note.view)
        module.add(widgets.Label(tr("Switch computers at a screen edge, or send input from here."),
                                 theme.TYPE["small"], ink="ink_3", wrap=True).view)
        module.add(widgets.hairline())
        module.add(PropertyRow(switch.words.text, switch.view, self.owner.names_same_marker).view)
        self._own_rename_views = (name.view, rename, box, edit, note, delegate)
        self.own_name_module_view = module.view
        return module

    def _sheet(self):
        module = widgets.Module()
        head = widgets.stack(vertical=False, spacing=10)
        self.pairing_header = head
        head.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        head.addArrangedSubview_(widgets.hug(widgets.eyebrow(tr("Pair a computer")), AppKit.NSLayoutPriorityDefaultLow))
        self.back_button = widgets.action_button(tr("Back"), self.back_to_methods, scale="small")
        self.back_button.view.setAccessibilityLabel_(tr("Back to pairing methods"))
        self.back_button.view.setHidden_(True)
        head.addArrangedSubview_(self.back_button.view)
        module.add(head)
        self.choose_view = self._choose_step()
        module.add(self.choose_view)
        yield
        self.pair_grid = widgets.stack(spacing=20)
        self.pair_grid.setAlignment_(AppKit.NSLayoutAttributeWidth)
        show = self._show_half()
        self.code_host_view = show
        yield
        enter = yield from self._enter_half()
        widgets.add(self.pair_grid, show)
        widgets.add(self.pair_grid, enter)
        module.add(self.pair_grid)
        self._apply_step()
        return module

    def _choose_step(self):
        step = widgets.stack(spacing=10)
        widgets.add(step, widgets.note(tr("Choose how to pair.")).view)
        self.nearby_method_button = widgets.action_button(
            tr("Pair nearby"), self.pair_nearby, style="primary", single_line=True, cap=600)
        self.code_method_button = widgets.action_button(
            tr("Pairing code"), lambda: self.select_step("code"), single_line=True, cap=600)
        self.address_method_button = widgets.action_button(
            tr("Enter an address"), lambda: self.select_step("address"), single_line=True, cap=600)
        self.address_method_button.view.setToolTip_(
            tr("Use a reachable IP address or hostname and a pairing code from the other computer."))
        self.method_buttons = {
            "nearby": self.nearby_method_button,
            "code": self.code_method_button,
            "address": self.address_method_button,
        }
        buttons = widgets.choice_button_row(
            (self.nearby_method_button, self.code_method_button, self.address_method_button),
            spacing=8,
        )
        self.method_button_row = buttons
        widgets.add(step, buttons)
        return step

    def _show_half(self):
        half = widgets.stack(spacing=8)
        widgets.add(half, widgets.label(tr("Show a code on this Mac"), theme.TYPE["body"], 600))
        self.host_instructions = widgets.note(tr(peerlist.PAIRING_HOST_INSTRUCTIONS), reading=False).view
        widgets.add(half, self.host_instructions)
        self.show_button = widgets.action_button(tr("Show a code"), self._show_code, style="primary")
        half.addArrangedSubview_(self.show_button.view)
        self.shown_code_boxes = widgets.CodeBoxes(pairing.CODE_DIGITS, None, editable=False)
        widgets.add(half, self.shown_code_boxes.view)
        self.code_expiry = widgets.Label("", theme.TYPE["small"], ink="ink_3")
        widgets.add(half, self.code_expiry.view)
        self.cancel_button = widgets.action_button(tr("Cancel code"), self._cancel_code, scale="small")
        half.addArrangedSubview_(self.cancel_button.view)
        self.code_address = widgets.Label("", theme.TYPE["small"], ink="ink_3", wrap=True)
        widgets.add(half, self.code_address.view)
        self.qr_view = widgets._autolayout(AppKit.NSImageView.alloc().init())
        # Whole points to a module already: scaling would soften the edges.
        self.qr_view.setImageScaling_(AppKit.NSImageScaleNone)
        self.qr_view.setImageAlignment_(AppKit.NSImageAlignTopLeft)
        self.qr_view.setAccessibilityLabel_(tr("The pairing code as a QR code"))
        widgets.size(self.qr_view, QR_SIDE, QR_SIDE)
        self.qr_block = widgets.stack(spacing=4)
        self.qr_block.setAlignment_(AppKit.NSLayoutAttributeLeading)
        self.qr_block.addArrangedSubview_(self.qr_view)
        self.qr_caption = widgets.note("")
        widgets.add(self.qr_block, self.qr_caption.view)
        widgets.add(half, self.qr_block)
        self.hosted_status = widgets.note()
        widgets.add(half, self.hosted_status.view)
        self._show_code_widgets(False)
        return half

    def _enter_half(self):
        half = widgets.stack(spacing=8)
        nearby = widgets.stack(spacing=6)
        nearby.setAlignment_(AppKit.NSLayoutAttributeWidth)
        self.nearby_status_label = widgets.note(reading=False)
        widgets.add(nearby, self.nearby_status_label.view)
        self.nearby_next_action = widgets.note(tr("Select a nearby computer to continue."), reading=False)
        self.nearby_next_action.view.setHidden_(True)
        widgets.add(nearby, self.nearby_next_action.view)
        self.nearby_expiry = widgets.Label("", theme.TYPE["small"], ink="ink_3")
        widgets.add(nearby, self.nearby_expiry.view)
        self.nearby_choices = widgets.stack(spacing=2)
        widgets.add(nearby, self.nearby_choices)
        self.nearby_sas = widgets.Label("", theme.TYPE["readout"], 700, mono=True, ink="ink")
        self.nearby_sas.view.setAccessibilityLabel_(tr("Nearby pairing digits"))
        widgets.add(nearby, self.nearby_sas.view)
        self.nearby_peer_label = widgets.Label("", theme.TYPE["note"], ink="ink_2", wrap=True)
        widgets.add(nearby, self.nearby_peer_label.view)
        nearby_buttons = widgets._autolayout(widgets.ResponsiveRow.alloc().init())
        nearby_buttons.setSpacing_(8)
        self.nearby_confirm = widgets.action_button(tr("Numbers match"), self._confirm_nearby, style="primary")
        self.nearby_cancel = widgets.action_button(tr("Cancel"), self._cancel_nearby)
        nearby_buttons.addArrangedSubview_(self.nearby_confirm.view)
        nearby_buttons.addArrangedSubview_(self.nearby_cancel.view)
        self.nearby_cancel.view.heightAnchor().constraintEqualToAnchor_(
            self.nearby_confirm.view.heightAnchor()).setActive_(True)
        self.nearby_buttons = nearby_buttons
        self._sync_nearby_action_sizes()
        widgets.add(nearby, nearby_buttons)
        nearby.setCustomSpacing_afterView_(theme.tokens.PAGE_SECTION_GAP, self.nearby_peer_label.view)
        self.nearby_view = nearby
        self._nearby_widgets(False)
        widgets.add(half, nearby)
        nearby.widthAnchor().constraintEqualToAnchor_(half.widthAnchor()).setActive_(True)
        yield
        self.code_entry_view = widgets.stack(spacing=8)
        widgets.add(half, self.code_entry_view)
        outer = half
        half = self.code_entry_view
        widgets.add(half, widgets.label(tr("Enter a code from another computer"), theme.TYPE["body"], 600))
        heard = widgets.stack(spacing=8)
        self.network_section = widgets.stack(spacing=8)
        widgets.add(self.network_section, widgets.label(tr("On this network"), theme.TYPE["note"], 600, ink="ink_2"))
        self.heard_list = widgets.stack(spacing=1)
        self.heard_frame = widgets.box("rule")
        self.heard_frame.addSubview_(self.heard_list)
        widgets.pin(self.heard_list, self.heard_frame, (1, 1, 1, 1))
        widgets.add(self.network_section, self.heard_frame)
        self.heard_empty = widgets.note()
        widgets.add(self.network_section, self.heard_empty.view)
        widgets.add(heard, self.network_section)
        yield
        find_box, self.find_field = widgets.field(mono=False)
        find_secret_box, self.find_secret = widgets.field(secure=True, mono=False)
        find_secret_box.setHidden_(True)
        self.find_boxes = (find_box, find_secret_box)
        for control in (self.find_field, self.find_secret):
            control.setPlaceholderAttributedString_(widgets.attributed(tr("Other computer’s address"), theme.TYPE["small"], ink="ink_3"))
            control.setAccessibilityLabel_(tr("Other computer’s address"))
            control.setTarget_(self._target(self._address_typed))
            control.setAction_("fire:")
        self.address_section = widgets.stack(spacing=8)
        self.address_instructions = widgets.note(tr(peerlist.PAIRING_ADDRESS_INSTRUCTIONS), reading=False).view
        widgets.add(self.address_section, self.address_instructions)
        self.network_help_button = widgets.action_button(tr("Network setup help"), self._toggle_network_help, scale="small")
        widgets.add(self.address_section, widgets.with_alpha(self.network_help_button.view, "overview-network-pairing"))
        self.network_help_hint = widgets.note(tr("Use this if the other computer is missing or cannot connect."), reading=False)
        widgets.add(self.address_section, self.network_help_hint.view)
        self.network_help = widgets.note("")
        self.network_help.view.setHidden_(True)
        widgets.add(self.address_section, self.network_help.view)
        widgets.add(self.address_section, widgets.label(tr("Other computer’s address"), theme.TYPE["small"], 600, ink="ink_2"))
        find_line = widgets.stack(vertical=False, spacing=8)
        for box in self.find_boxes:
            find_line.addArrangedSubview_(widgets.hug(box, AppKit.NSLayoutPriorityDefaultLow))
        widgets.add(self.address_section, find_line)
        widgets.add(heard, self.address_section)
        widgets.add(half, heard)
        yield
        widgets.add(half, widgets.label(tr("Code shown on the other computer"), theme.TYPE["note"], 600, ink="ink_2"))
        self.code_boxes = widgets.CodeBoxes(pairing.CODE_DIGITS, lambda _control: self._pair())
        widgets.add(half, self.code_boxes.view)
        self.confirm_button = widgets.action_button(tr("Pair"), self._pair, style="primary")
        half.addArrangedSubview_(self.confirm_button.view)
        self.pair_status = widgets.note()
        self.pair_status.view.setHidden_(True)
        widgets.add(half, self.pair_status.view)
        return outer

    def _target(self, callback):
        target = widgets.callback_target(callback)
        self._targets.append(target)
        return target

    # Reading the window's state

    def _shown(self, text):
        if not self.controller.cfg.hide_addresses or not text:
            return text
        peers = [*self._heard, self.chosen or {}, self._hosted or {}]
        names = [item.get(key) for item in peers for key in ("name", "label", "host", "address")]
        return link_state.shown(self.controller, text, (*names, self._address_text()))

    def _own_name(self, *, hide=None):
        name = self.settings_store.current().get("name") or socket.gethostname().partition(".")[0] or tr("Mac")
        hide = self.controller.cfg.hide_addresses if hide is None else hide
        return tr("Name hidden") if hide else name

    def _refresh_own_name(self):
        if hasattr(self, "_own_name_label"):
            self._own_name_label.set(self._own_name())

    def _display_candidate(self, item, index=None, *, hide=None):
        hide = self.controller.cfg.hide_addresses if hide is None else hide
        neutral = (tr("Nearby device {number}").format(number=index + 1) if index is not None
                   else tr("Another computer"))
        name, address = display_identity.present(item.get("name") or tr("Another computer"),
                                                  item.get("address") or "", hide=hide, neutral=neutral)
        return name.replace("-", "\u2011"), address

    def _chosen_name(self, *, hide=None):
        chosen = pairing.discovery_endpoint(self.chosen)
        index = self._nearby_index(self.chosen, self._heard) if self.chosen else None
        return self._display_candidate(self.chosen, index, hide=hide)[0]

    @staticmethod
    def _nearby_index(item, peers):
        endpoint = pairing.discovery_endpoint(item)
        ordered = sorted((pairing.discovery_endpoint(candidate) for candidate in peers), key=repr)
        try:
            return ordered.index(endpoint)
        except ValueError:
            return 0

    def rows(self):
        """The list's rows, from the controller and the settings as they stand now."""
        controller = self.controller
        peers = controller.book.read()
        names = peerlist.labels(peers, hide=controller.cfg.hide_addresses)
        inbound = self.owner.inbound_ids()
        rows = []
        for entry in peers:
            link = controller.links.get(entry["token"])
            ident = entry.get("id") or None
            if group_runtime.pending(controller.book, entry):
                entry = dict(entry, _group_pending=True)
            rows.append(machines.row(
                entry, names[entry["token"]],
                live=bool(link is not None and link.live()),
                kind=link.kind if link is not None else "none",
                status=link.status if link is not None else "",
                here=ident is not None and controller.owner.on == ident,
                driving=ident is not None and controller.driver == ident,
                inbound=ident is not None and ident in inbound,
                has_link=link is not None,
                hide=controller.cfg.hide_addresses,
            ))
        return rows

    # The list

    def refresh(self, *, force_rows=False):
        if self.machines_module is None:
            return
        self.refresh_groups()
        rows = self.rows()
        self._refresh_own_name()
        if hasattr(self, 'own_disk_note'):
            self.own_disk_note.set(disk_usage.describe(disk_usage.local_usage()))
        for token, note in self._disk_notes.items():
            note.set(self._disk_text(token))
            note.view.setHidden_(not note.text)
        hide = self.controller.cfg.hide_addresses
        # Not the sentence under each state: a link that is still trying changes it every attempt,
        # and a rebuild takes keyboard and VoiceOver focus off whatever it was on.
        key = (hide, self.removing, self.wide, self.controller.input_ready, tuple(
            (r.token, r.label, r.platform, r.address, r.state.key, r.state.word, r.state.tone, r.state.led,
             r.state.detail if r.state.tone == "fault" or r.state.key == "dormant" else "",
             r.in_use, r.drives, r.driven)
            for r in rows))
        key += (tuple(sorted(self.directions_open)),)
        key += (tuple(sorted(self._context_access_notes.items())),)
        key += (tuple((peer["token"], peer.get("platform"), peer.get("port"),
                       tuple(context_permissions(peer.get("desktop_context")).items()),
                       tuple(desk_power.permissions(peer).items()))
                      for peer in self.settings_store.current()["peers"]),)
        key += (tuple(desk_power.permission_choices()),)
        mode = self.shortcut_destination()
        key += (mode, tuple((entry.get("token"), entry.get("shortcut_cycle") is not False,
                             entry.get("host_pinned") is not False, entry.get("hw"))
                            for entry in self.controller.book.read()))
        screen_feature = getattr(self.controller, 'screen_view_feature', None)
        if screen_feature is not None:
            key += (tuple((entry.get('id'), _screen_action(screen_feature, entry.get('id')))
                          for entry in self.controller.book.read()),)
        if key != self._rows_key:
            # Search consumes retained labels; Mobile owns this panel's phone list.
            # Other hidden rows can wait until a visible owner needs them. The first build waits
            # too when a first visit to another page asks: Computers and Mobile build on arrival.
            if (not force_rows
                    and getattr(self.owner, "page", "computers") not in {"computers", "mobile"}
                    and (self._rows_key is not None
                         or getattr(self.owner, "_refreshing_page_selection", False))):
                self._rows_deferred = True
            else:
                self._rows_key = key
                self._rows_deferred = False
                self._build_rows(rows)
        else:
            self._rows_deferred = False
        # Left out shows only in its own switch, so it is set in place rather than in the key above:
        # a rebuild for it held the main thread ~40 ms a click and moved focus.
        for r in rows:
            switch = getattr(self, "_left_out_switches", {}).get(r.token)
            if switch is not None and switch.value != r.left_out:
                switch.value = r.left_out
        self._refresh_response_metrics()
        computers = [row for row in rows if not row.phone]
        phones = [row for row in rows if row.phone]
        self.empty.view.setHidden_(bool(computers))
        self.list_note.view.setHidden_(not computers)
        self.phone_empty.view.setHidden_(bool(phones))
        self.phone_list_note.view.setHidden_(not phones)
        self.phone_context_preview.setHidden_(bool(phones))
        unlocked = mobile_onboarding.unlocked(self.settings_store.current())
        self.phone_button.set_title(tr("Pair another phone") if unlocked else tr("Pair a phone"))
        reason = tr("Pair a phone to use this.") if unlocked else tr("Pair a phone to enable this.")
        self.phone_context_reason.set(reason)
        for control in self._context_preview_controls:
            control.view.setAccessibilityHelp_(reason)
        wanted = self.open
        if self.sheet is not None:
            motion.set_hidden(self.sheet.view, not wanted)
        self.pair_button.set_title(tr("Close pairing") if self.open else tr("Pair a computer"))
        self.pair_button.view.setToolTip_(
            tr("To revoke a code you are showing, choose Cancel code.") if self.open else "")
        self.pair_button.set_style("plain" if self.open else "primary")
        self.pair_button.view.setHidden_(False)
        if wanted:
            self._refresh_sheet(hide)
        elif self._showing:
            self._cancel_code()
        handler = getattr(self.owner, 'refresh_activity_handler', None)
        if handler is not None:
            handler()

    def refresh_groups(self):
        if hasattr(self, "groups"):
            self.groups.runtime = getattr(self.controller.book, "group_runtime", None)
            self.groups.refresh()

    def shortcut_destination(self):
        saved = getattr(self.controller.cfg, "crossing", {}).get("shortcut_goes_to", "last")
        return getattr(getattr(self.owner, "shortcut_goes_to", None), "value", saved)

    def _build_rows(self, rows):
        # A row still on its way into the window would come back beside the new ones.
        deck = getattr(self.owner, 'page_deck', None)
        if deck is not None:
            deck.finish_entering()
        registered = getattr(self.owner, 'grouped_disclosures', {}).setdefault('computers', [])
        registered[:] = [row for row in registered if row not in self.computer_more.values()]
        self._cycle_controls = {}
        self._left_out_switches = {}
        self._facts_labels = {}
        self._facts_stacks = {}
        self._response_labels = {}
        self._status_pills = {}
        self._toggle_components = []
        self._computer_wells = {}
        self._disk_notes = {}
        self._action_help_labels = {}
        self._computer_direction_controls = {}
        focus = self._focus_after or self._focused_control()
        self._focus_after = None
        for target, selected in ((self.list, [row for row in rows if not row.phone]),
                                 (self.phone_list, [row for row in rows if row.phone])):
            for view in list(target.arrangedSubviews()):
                target.removeArrangedSubview_(view)
                view.removeFromSuperview()
            for row in selected:
                widgets.add(target, self._row_view(row))
        self.computer_more = {r.token: self.computer_more[r.token] for r in rows if not r.phone}
        registered.extend(self.computer_more.values())
        if focus is not None:
            self._focus(focus)

    def _refresh_response_metrics(self):
        incoming = getattr(getattr(self.owner, "windows_input", None), "server", None)
        for token, label in self._response_labels.items():
            response, peer_response, jitter = None, None, None
            link = self.controller.links.get(token)
            if link is not None and link.live():
                response = getattr(link, "response_time_ms", None)
                peer_response = getattr(link, "peer_response_time_ms", None)
                if response is not None:
                    jitter = getattr(link, "response_jitter_ms", None)
            if response is None and incoming is not None and label.peer_id is not None:
                response = incoming.response_time_ms(label.peer_id)
                peer_response = getattr(incoming, "peer_response_time_ms", lambda _peer: None)(label.peer_id)
                if response is not None:
                    jitter = incoming.response_jitter_ms(label.peer_id)
            metrics = response_metrics_text(response, peer_response, jitter)
            label.set(metrics)
            help_text = getattr(label, "_response_help", "")
            tooltip = f"{metrics}\n{help_text}" if metrics and help_text else help_text or metrics
            label.view.setToolTip_(tooltip)
            label.view.setHidden_(False)

    def _disk_text(self, token):
        link = self.controller.links.get(token)
        usage = getattr(link, "disk_usage", None) if link is not None and link.live() else None
        if usage is None:
            book = getattr(self.controller, "book", None)
            entries = book.read() if book is not None else self.settings_store.current().get("peers", [])
            entry = next((peer for peer in entries if peer.get("token") == token), {})
            peer = entry.get("id")
            receiver = getattr(self.owner, "windows_input", None)
            server = getattr(receiver, "server", None)
            if server is not None and peer in self.owner.inbound_ids():
                usage = server.disk_usage_of(protocol.read_id(peer))
        return disk_usage.describe(usage) if usage is not None else ""

    def _focused_control(self):
        """The id of the list control that has keyboard focus, or None."""
        view = self.owner.window.firstResponder()
        if view is None or not hasattr(view, "isDescendantOf_") or not view.isDescendantOf_(self.list):
            return None
        while view is not None and getattr(view, "focus_id", None) is None:
            view = view.superview()
        return getattr(view, "focus_id", None)

    def _focus(self, ident):
        """Gives focus to the control rebuilt under `ident`, as a rebuild takes it off the old one."""
        stack = [self.list]
        while stack:
            view = stack.pop()
            if getattr(view, "focus_id", None) == ident:
                self.owner.window.makeFirstResponder_(view)
                return
            stack.extend(view.subviews())

    def _row_view(self, row):
        if not row.phone:
            return self._computer_row_view(row)
        state = row.state
        frame = widgets.card("ground", radius=theme.RADIUS["field"], cls=_MachineRowView)
        frame.list_row_owner = widgets.SimpleNamespace(view=frame)
        label = row.label
        shown_word = self._shown(tr("Connected") if state.key == "linked" else tr(state.word))
        frame.setAccessibilityLabel_(tr("{name}, {state}").format(name=label, state=shown_word))
        # Same three zones as a computer card: header with Rename, setting rows, one actions row.
        body = widgets.stack(spacing=8)
        body.setDetachesHiddenViews_(True)
        led = widgets.LED()
        led.set(state.led, state.blink)
        title = widgets.stack(vertical=False, spacing=8)
        title.addArrangedSubview_(led.view)
        name = widgets.Label(label, theme.TYPE["body"], 600, wrap=True)
        name.view.setToolTip_(label)
        title.addArrangedSubview_(widgets.squeeze(name.view))
        tag = widgets.Label(shown_word, theme.TYPE["eyebrow"], 700, state.tone,
                            tracking=theme.TRACKING["eyebrow"], upper=state.key not in ("dormant", "pair_again"))
        tag.view.setToolTip_(self._shown(state.detail))
        from grouped_settings import StatusPill
        self._status_pills[row.token] = StatusPill(tag)
        title.addArrangedSubview_(self._status_pills[row.token].view)
        rename = self._chip(tr("Rename"), lambda t=row.token: self._begin_rename(t),
                            tr("Rename {name}").format(name=label), (row.token, "rename"))
        title.addArrangedSubview_(rename)
        widgets.hug(name.view, AppKit.NSLayoutPriorityDefaultLow)
        widgets.add(body, title)
        entry = next((item for item in self.controller.book.peers() if item.get("token") == row.token), {})
        if self.removing == row.token:
            widgets.add(body, self._removal(row))
        if state.key == "waiting":
            widgets.add(body, widgets.note(
                tr("Waiting for {name} to connect. Open Beamer Pocket on the phone to connect.").format(name=label),
                reading=False,
            ).view)
        if state.key == "dormant":
            widgets.add(body, widgets.note(self._shown(state.detail), reading=False).view)
        edit_box, edit = widgets.field(mono=False)
        edit.setAccessibilityLabel_(tr("Computer name"))
        edit.setStringValue_("" if self.controller.cfg.hide_addresses else entry.get("label") or entry.get("name", ""))
        edit_box.setHidden_(True)
        delegate = _RenameDelegate.alloc().init()
        delegate.panel, delegate.token = self, row.token
        edit.setDelegate_(delegate)
        note = widgets.note(tr("Only on this Mac"), reading=False)
        note.view.setHidden_(True)
        self._rename_views[row.token] = (name.view, rename, edit_box, edit, note, delegate)
        widgets.add(body, edit_box)
        widgets.add(body, note.view)
        in_use = widgets.Switch(tr("Allow connection"), on_change=lambda on, t=row.token: self._direction(t, in_use=on))
        in_use.value = row.in_use
        in_use_help = (tr("On: {name} can connect to this computer.") if row.in_use else
                       tr("Off: {name} cannot connect or drive this Mac. Turn it back on here to reconnect.")).format(name=label)
        in_use.view.setToolTip_(in_use_help)
        in_use.view.focus_id = (row.token, "in_use")
        in_use_row = self._toggle_row(in_use, tr("Allow connection"), in_use_help,
                                      tr("{name}: {control}").format(name=label, control=tr("Allow connection")))
        if self.removing != row.token:
            # Hidden rename views are detached, so the gap belongs to the last shown view.
            body.setCustomSpacing_afterView_(16, self._last_shown(body))
            widgets.add(body, in_use_row)
            body.setCustomSpacing_afterView_(16, in_use_row)
        actions = widgets._autolayout(_ComputerActions.alloc().init())
        actions.trailing_last = self.removing != row.token
        context_peer = self._context_peer(row.token)
        if context_peer is not None:
            if self.removing != row.token:
                widgets.add(body, self._context_controls(context_peer, label))
            feature = getattr(self.controller, 'screen_view_feature', None)
            ident = context_peer.get('id')
            if (feature_flags.PHONE_VIDEO_ENABLED and self.removing != row.token and context_peer.get('platform') == 'ios'
                    and feature is not None and feature.service.available(ident)):
                screen = widgets.action_button(tr('Stop screen view') if feature.service.viewing(ident) else tr('View screen'),
                    lambda peer=ident: feature.toggle(peer))
                screen.view.focus_id = (row.token, 'screen_view')
                screen.view.setAccessibilityLabel_(tr('View screen of {name}').format(name=label))
                actions.addSubview_(screen.view)
        if state.key == "dormant":
            repair = widgets.action_button(tr("Pair again"), lambda t=row.token: self.re_pair(t))
            repair.view.setAccessibilityLabel_(tr("Pair again with {name}").format(name=label))
            repair.view.setToolTip_(tr("Get a new pairing code from {name} to restore this pairing.").format(name=label))
            actions.addSubview_(repair.view)
        if self.removing != row.token:
            actions.addSubview_(self._removal(row))
        if actions.subviews():
            body.setCustomSpacing_afterView_(16, self._last_shown(body))
            widgets.add(body, actions)
        frame.addSubview_(body)
        widgets.pin(body, frame)
        return frame

    def _connect_computer(self, token, *, wake=False):
        entry = next((item for item in self.controller.book.read() if item.get("token") == token), None)
        if entry is None:
            self.owner._say(tr("This computer is no longer paired."), "fault")
            return
        if not wake and not entry.get("in_use", True):
            self._direction(token, in_use=True)
            return
        problem = peerlist.try_connection(entry, self.controller.links.get(token),
                                          wake=self.controller.wake if wake else None)
        if problem:
            self.owner._say(problem, "fault")
        else:
            self.owner._say(tr("Sending a wake request…") if wake else tr("Connecting…"), "signal")

    def _readout_line(self, text="", *, help_text=None):
        size = theme.TYPE["small"]
        label = widgets.Label(text, size, ink="ink_3", wrap=False, tabular=True, view_cls=_ReadoutField)
        view = label.view
        view.setMaximumNumberOfLines_(1)
        view.cell().setWraps_(False)
        view.cell().setScrollable_(False)
        view.cell().setUsesSingleLineMode_(True)
        view.cell().setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        view.cell().setTruncatesLastVisibleLine_(True)
        widgets.squeeze(view)
        widgets.hug(view, AppKit.NSLayoutPriorityDefaultLow)
        constraint = view.heightAnchor().constraintEqualToConstant_(1)
        constraint.setActive_(True)
        view._fixed_height_constraint = constraint
        view._fixed_height_size = size
        view.sync_line_height()
        if help_text:
            label._response_help = help_text
            view.setToolTip_(help_text)
            view.setAccessibilityHelp_(help_text)
        return label

    def _computer_row_view(self, row):
        state = row.state
        label = row.label
        entry = next((item for item in self.controller.book.peers() if item.get("token") == row.token), {})
        frame = widgets.card("ground", radius=theme.RADIUS["field"], cls=_MachineRowView)
        frame.list_row_owner = widgets.SimpleNamespace(view=frame)
        frame.setAccessibilityLabel_(tr("{name}, {state}").format(
            name=label, state=self._shown(tr("Connected") if state.key == "linked" else tr(state.word))))
        body = widgets.stack(spacing=8)
        body.setDetachesHiddenViews_(True)
        led = widgets.LED()
        led.set(state.led, state.blink)
        title = widgets.stack(vertical=False, spacing=8)
        title.addArrangedSubview_(led.view)
        name = widgets.Label(label, theme.TYPE["body"], 600, wrap=True)
        title.addArrangedSubview_(widgets.squeeze(name.view))
        rename = self._chip(tr("Rename"), lambda t=row.token: self._begin_rename(t),
                            tr("Rename {name}").format(name=label), (row.token, "rename"))
        hardware = entry.get('hw') if not self.controller.cfg.hide_addresses else ''
        mac = tr("MAC address: {address}").format(address=hardware) if hardware else ""
        facts_prefix = ' · '.join(part for part in (row.platform, row.address, mac) if part)
        facts_label = self._readout_line(facts_prefix)
        self._facts_labels[row.token] = facts_label
        response_help = tr("Here shows this computer's round trip. Other computer shows the paired computer's round trip. Variation is the change between this computer's two latest measurements.")
        response = self._readout_line("", help_text=response_help)
        response.facts_prefix = facts_prefix
        response.peer_id = protocol.read_id(entry.get("id"))
        self._response_labels[row.token] = response
        tag = widgets.Label(self._shown(tr("Connected") if state.key == "linked" else tr(state.word)),
                            theme.TYPE["eyebrow"], 700, 'ink',
                            tracking=theme.TRACKING["eyebrow"], upper=state.key not in ("dormant", "pair_again"))
        in_use = widgets.Switch(tr("Allow connection"), on_change=lambda on, t=row.token: self._direction(t, in_use=on))
        in_use.value = row.in_use
        in_use_help = tr("The paired computer can connect." if row.in_use else
                         "The paired computer is disconnected. Its pairing, input directions, crossings and shortcut are kept.")
        in_use.view.setToolTip_(in_use_help)
        in_use.view.focus_id = (row.token, "in_use")
        from grouped_settings import StatusPill
        self._status_pills[row.token] = StatusPill(tag)
        # Header: the state reads beside the name, Rename keeps the trailing edge; the facts are
        # one fine-print block under the name rather than loose lines at the card's edge.
        title.addArrangedSubview_(self._status_pills[row.token].view)
        title.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
        title.addArrangedSubview_(rename)
        remove = self._chip(tr("Forget"), lambda: self._confirm_computer_removal(row.token, label),
                            tr("Forget {name}").format(name=label), (row.token, "remove"), ink="fault")
        title.addArrangedSubview_(remove)
        widgets.hug(name.view, AppKit.NSLayoutPriorityDefaultHigh)
        widgets.add(body, title)
        repair = state.key in {"dormant", "pair_again"}
        if state.tone == "fault" or repair or state.key == "group_pending":
            reason = self._shown(state.detail) or tr("Check the address under More or pair this computer again.")
            widgets.add(body, widgets.note(reason, reading=False).view)
        if repair:
            action = self._action(tr("Pair again"), lambda: self.re_pair(row.token),
                                  tr("Pair again with {name}").format(name=label))
            widgets.add(body, action, full_width=False)
        elif state.key not in {"linked", "driving", "here", "group_pending"}:
            actions = widgets.stack(vertical=False, spacing=8)
            connect = self._action(tr("Connect"), lambda: self._connect_computer(row.token),
                                   tr("Connect to {name}").format(name=label), (row.token, "connect"))
            connect.setToolTip_(tr("Allow this computer to connect and try again now."))
            actions.addArrangedSubview_(connect)
            if row.in_use and entry.get("hw") and state.key not in {"token", "version"}:
                wake = self._action(tr("Wake"), lambda: self._connect_computer(row.token, wake=True),
                                    tr("Wake {name}").format(name=label), (row.token, "wake"))
                wake.setToolTip_(tr("Send a wake request over the local network."))
                actions.addArrangedSubview_(wake)
            widgets.add(body, actions, full_width=False)
        details = widgets.stack(spacing=8)
        disk = self._readout_line(self._disk_text(row.token))
        disk.view.setHidden_(not disk.text)
        self._disk_notes[row.token] = disk
        facts = widgets.stack(spacing=2)
        # Keep every readout slot's height reserved even when disk usage is absent.
        facts.setDetachesHiddenViews_(False)
        facts.setEdgeInsets_((0, led.view.fittingSize().width + 8, 0, 0))
        widgets.add(facts, facts_label.view)
        widgets.add(facts, response.view)
        widgets.add(facts, disk.view)
        self._facts_stacks[row.token] = facts
        body.setCustomSpacing_afterView_(4, title)
        widgets.add(details, facts)
        from grouped_settings import destination_link, DisclosureRow
        widgets.add(details, destination_link(self.owner, N_('Arrange in Crossing'), 'crossing', 'map',
                                          peer=entry.get('id')).view)

        directions = _ComputerDirectionPopup.alloc().initWithFrame_pullsDown_(((0, 0), (172, 30)), False)
        directions.setTranslatesAutoresizingMaskIntoConstraints_(False)
        choices = (3, 1, 2, 0)
        directions.addItemsWithTitles_([tr("Both directions"), tr("This Mac drives it"),
                                       tr("It drives this Mac"), tr("Neither direction")])
        direction = int(row.drives) + 2 * int(row.driven)
        directions.selectItemAtIndex_(choices.index(direction))
        panel_ref = weakref.ref(self)

        def changed(sender, token=row.token):
            panel = panel_ref()
            if panel is not None:
                value = choices[sender.indexOfSelectedItem()]
                panel._direction(token, send=bool(value & 1), allow_drive=bool(value & 2))

        target = widgets._Target.alloc().initWithCallback_(changed)
        directions.setTarget_(target)
        directions.setAction_("fire:")
        directions.setFont_(theme.font(theme.TYPE["small"]))
        directions.widthAnchor().constraintLessThanOrEqualToConstant_(172).setActive_(True)
        directions.heightAnchor().constraintEqualToConstant_(28).setActive_(True)
        directions.focus_id = (row.token, "directions")
        directions.setAccessibilityLabel_(tr("Directions for {name}").format(name=label))
        directions.setToolTip_(tr("Input moves only when both computers allow that direction."))
        self._computer_direction_controls[row.token] = (directions, target)
        ident = entry.get("id")
        here = ident is not None and self.controller.owner.on == ident
        send_title = tr("Bring input back") if here else tr("Send input")
        send = widgets.action_button(send_title, lambda peer=ident: self.owner._send_input_to(peer))
        send.view.setAccessibilityLabel_(tr("Bring input back") if here else tr("Send input to {name}").format(name=label))
        send.view.focus_id = (row.token, "send_input")
        send_ready = here or (row.in_use and row.drives and state.key in {"linked", "driving"})
        send.set_enabled(send_ready)
        pin = widgets.Switch(tr("Keep saved address"),
                             on_change=lambda on, t=row.token: self._direction(t, host_pinned=on))
        pin.value = bool(entry.get("host")) and entry.get("host_pinned") is not False
        pin.set_enabled(bool(entry.get("host")))
        pin_help = peerlist.keep_final_words_together(tr("Use the saved address even if Beamer finds a new one."))
        pin.view.setToolTip_(pin_help)
        pin.view.focus_id = (row.token, "host_pinned")
        # Leave out / Put back is a state, so it is a toggle row like In use: on means left out.
        left_out = widgets.Switch(tr("Exclude from pointer crossings"), on_change=lambda on, t=row.token: self._left_out(t, on))
        left_out.value = row.left_out
        self._left_out_switches[row.token] = left_out
        left_out_help = tr("Skip this computer at screen edges. Shortcuts and the clipboard still work.")
        left_out.view.focus_id = (row.token, "left_out")
        primary = widgets.stack(vertical=False, spacing=8)
        primary.addArrangedSubview_(send.view)
        viewing_actions = widgets.stack(vertical=False, spacing=8)
        feature = getattr(self.controller, 'screen_view_feature', None)
        if feature is not None:
            can_view, caption = _screen_action(feature, ident)
            screen = widgets.action_button(caption, lambda peer=ident: feature.toggle(peer))
            screen.set_enabled(can_view)
            screen.view.setToolTip_(tr("The other computer approves screen access."))
            screen.view.setAccessibilityLabel_(tr('View screen of {name}').format(name=label))
            viewing_actions.addArrangedSubview_(screen.view)
        if secure_driver.offered(entry):
            secure = widgets.action_button(tr("Secure input"), lambda t=row.token: self._open_secure_input(t, label))
            secure.view.setAccessibilityLabel_(tr("{name}: {control}").format(name=label, control=tr("Secure input")))
            secure.view.focus_id = (row.token, "secure_input")
            viewing_actions.addArrangedSubview_(secure.view)
        # State toggles are settings, so they read as rows; the strip below holds only actions.
        from grouped_settings import ChildWell, OptionRow
        toggle_well = ChildWell()
        self._computer_wells[row.token] = toggle_well
        widgets.paint(toggle_well.view, None, None, 0)
        self._toggle_row(in_use, tr("Allow connection"), in_use_help,
                         tr("{name}: {control}").format(name=label, control=tr("Allow connection")), well=toggle_well)
        self._toggle_row(pin, tr("Keep saved address"), pin_help,
                         tr("{name}: {control}").format(name=label, control=tr("Keep saved address")), well=toggle_well)
        self._toggle_row(left_out, tr("Exclude from pointer crossings"), left_out_help,
                         tr("{name}: {control}").format(name=label, control=tr("Exclude from pointer crossings")), well=toggle_well)
        if self.shortcut_destination() == "ticked":
            cycle = widgets.Switch(tr("Include in the switch shortcut cycle"),
                                   on_change=lambda on, peer=ident: self.owner._set_shortcut_cycle(peer, on))
            cycle.value = entry.get("shortcut_cycle") is not False
            cycle.set_enabled(row.in_use)
            cycle.view.focus_id = (row.token, "shortcut_cycle")
            self._cycle_controls[row.token] = cycle
            self._toggle_row(cycle, tr("Include in the switch shortcut cycle"),
                             tr("Visit this computer when cycling with the switch shortcut."),
                             tr("{name}: {control}").format(name=label, control=tr("Include in the switch shortcut cycle")), well=toggle_well)
        direction_row = OptionRow(tr("Input direction"), directions,
                                  tr(peerlist.INPUT_DIRECTION_HELP[direction]), child=True)
        toggle_well.add(direction_row)
        widgets.add(details, toggle_well.view)
        details.setCustomSpacing_afterView_(16, toggle_well.view)
        details.setCustomSpacing_afterView_(16, facts)
        controls = widgets._autolayout(_ComputerActions.alloc().init())
        controls.addSubview_(primary)
        if viewing_actions.arrangedSubviews():
            controls.addSubview_(viewing_actions)
        widgets.add(details, controls)
        action_help = []
        if not send_ready:
            if not row.in_use:
                action_help.append(tr("Turn on Allow connection for this computer."))
            elif state.key not in {"linked", "driving"}:
                action_help.append(tr("Connect this computer first."))
            elif not row.drives:
                action_help.append(tr("Allow this direction to send input."))
        elif not here and not self.controller.input_ready:
            action_help.append(tr("Choose Send input to check this Mac’s permissions in Readiness."))
        if feature is not None and not can_view and (not action_help or state.key in {"linked", "driving"}):
            action_help.append(tr("Screen viewing is unavailable on this computer.")
                               if state.key in {"linked", "driving"} else
                               tr("Connect this computer to check whether it supports screen viewing."))
        if action_help:
            help_label = widgets.Label(" ".join(action_help), theme.TYPE["small"], ink="ink_2", wrap=True)
            self._action_help_labels[row.token] = help_label
            widgets.add(details, help_label.view)

        edit_box, edit = widgets.field(mono=False)
        edit.setAccessibilityLabel_(tr("Computer name"))
        edit.setStringValue_("" if self.controller.cfg.hide_addresses else entry.get("label") or entry.get("name", ""))
        edit_box.setHidden_(True)
        delegate = _RenameDelegate.alloc().init()
        delegate.panel, delegate.token = self, row.token
        edit.setDelegate_(delegate)
        note = widgets.note(tr("Only on this Mac"), reading=False)
        note.view.setHidden_(True)
        self._rename_views[row.token] = (name.view, rename, edit_box, edit, note, delegate)
        widgets.add(body, edit_box)
        widgets.add(body, note.view)
        if desk_power.permission_choices() and entry.get("port") != 0:
            widgets.add(details, self._power_controls(entry, label))
        previous = self.computer_more.get(row.token)
        more = DisclosureRow(tr("More"), details, opened=previous is not None and previous.is_open)
        # The peer card and its switches already own their insets and background.
        more.set_inset(0)
        more.well.rows[0].set_inset(0)
        widgets.paint(more.well.view, None, None, 0)
        more.button.view.setAccessibilityLabel_(tr("More settings for {name}").format(name=label))
        more.button.view.focus_id = (row.token, "more")
        self.computer_more[row.token] = more
        widgets.add(body, more.view)
        frame.addSubview_(body)
        widgets.pin(body, frame, (0, 20, 0, 20))
        return frame

    def _begin_rename(self, token):
        views = self._own_rename_views if token is None else self._rename_views.get(token)
        if views is None:
            return
        name, button, box, edit, note, _delegate = views
        if self.controller.cfg.hide_addresses:
            edit.setStringValue_("")
        elif token is None:
            edit.setStringValue_(self.settings_store.current().get("name", ""))
        else:
            entry = next((peer for peer in self.controller.book.peers() if peer.get("token") == token), {})
            edit.setStringValue_(entry.get("label", "") or entry.get("name", ""))
        name.setHidden_(True)
        button.setHidden_(True)
        box.setHidden_(False)
        note.set(peerlist.rename_help(self.controller.cfg.same_on_both and "names" in self.controller.cfg.same_groups))
        note.view.setHidden_(False)
        self.owner.window.makeFirstResponder_(edit)
        edit.selectText_(None)

    def navigation_drafts(self):
        drafts = {}
        for token, views in ((None, self._own_rename_views), *self._rename_views.items()):
            _name, _button, box, edit, _note, _delegate = views
            if not box.isHidden():
                editor = edit.currentEditor()
                drafts[token] = str(editor.string() if editor is not None else edit.stringValue())
        return drafts

    def restore_navigation_drafts(self, drafts):
        if self.controller.cfg.hide_addresses:
            return
        present = {entry.get('token') for entry in self.settings_store.current().get('peers', ())}
        for token, text in drafts.items():
            if token is not None and token not in present:
                continue
            views = self._own_rename_views if token is None else self._rename_views.get(token)
            if views is not None and views[2].window() == self.owner.window:
                self._begin_rename(token)
                views[3].setStringValue_(text)
                editor = views[3].currentEditor()
                if editor is not None:
                    editor.setString_(text)

    def _save_rename(self, token, text):
        if text.strip() or not self.controller.cfg.hide_addresses:
            self.owner._rename_own(text) if token is None else self.owner._rename_peer(token, text)
        self._cancel_rename(token)

    def _cancel_rename(self, token):
        views = self._own_rename_views if token is None else self._rename_views.get(token)
        if views is None:
            return
        name, button, box, _edit, note, _delegate = views
        name.setHidden_(False)
        button.setHidden_(False)
        box.setHidden_(True)
        note.view.setHidden_(True)

    @staticmethod
    def _last_shown(stack):
        return next((view for view in reversed(stack.arrangedSubviews()) if not view.isHidden()),
                    stack.arrangedSubviews()[-1])

    def _toggle_row(self, switch, title, help_text, accessible, *, well=None):
        from grouped_settings import OptionRow
        switch.words.view.setHidden_(True)
        row = OptionRow(title, switch.view, help_text, child=well is not None)
        self._toggle_components.append(row)
        if well is not None:
            well.add(row)
        switch.view.setAccessibilityLabel_(accessible)
        return row.view

    def _action(self, text, callback, label, focus_id=None):
        button = widgets.action_button(text, callback)
        if focus_id is not None:
            button.view.focus_id = focus_id
        button.view.setAccessibilityLabel_(label)
        return button.view

    def _chip(self, text, callback, label, focus_id=None, *, ink="ink"):
        chip = widgets.pressable(callback, "well", "edge", 5)
        chip.focus_id = focus_id
        chip.setAccessibilityLabel_(label)
        word = widgets.Label(text, theme.TYPE["small"], 600, ink=ink)
        widgets.hug(word.view)
        chip.addSubview_(word.view)
        widgets.pin(word.view, chip, (6, 12, 6, 12))
        chip.heightAnchor().constraintGreaterThanOrEqualToConstant_(28).setActive_(True)
        return chip

    def _controls(self, row, in_use, left_out, disclosure, drives, driven, remove, repair=None):
        if not row.phone:
            column = widgets.stack(spacing=8)
            widgets.add(column, in_use.view)
            entry = next((item for item in self.controller.book.peers() if item.get("token") == row.token), {})
            ident = entry.get("id")
            here = ident is not None and self.controller.owner.on == ident
            title = tr("Bring input back") if here else tr("Send input to {name}").format(name=row.label)
            send = widgets.action_button(title, lambda peer=ident: self.owner._send_input_to(peer))
            send.view.focus_id = (row.token, "send_input")
            send.set_enabled(here or (row.in_use and row.drives and row.state.key in {"linked", "driving"}))
            widgets.add(column, send.view)
            feature = getattr(self.controller, 'screen_view_feature', None)
            if feature is not None:
                can_view, caption = _screen_action(feature, ident)
                screen = widgets.action_button(caption, lambda peer=ident: feature.toggle(peer))
                screen.set_enabled(can_view)
                widgets.add(column, screen.view)
            for view in (drives.view, driven.view):
                widgets.add(column, view)
            actions = widgets.stack(vertical=False, spacing=8)
            for view in (left_out, repair, remove):
                if view is not None:
                    actions.addArrangedSubview_(view)
            widgets.add(column, actions, full_width=False)
            return column
        if self.removing == row.token:
            column = widgets.stack(spacing=6)
            for view in (remove,):
                widgets.add(column, view)
            return column
        context_peer = self._context_peer(row.token) if hasattr(self, "_context_peer") else None
        line = widgets.stack(vertical=not self.wide, spacing=12)
        if not self.wide:
            line.setAlignment_(AppKit.NSLayoutAttributeTrailing)
        if self.wide:
            line.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
        if repair is not None:
            line.addArrangedSubview_(repair)
        widgets.add(line, in_use.view, full_width=not self.wide)
        if not row.phone:
            line.addArrangedSubview_(left_out)
        line.addArrangedSubview_(remove)
        column = widgets.stack(spacing=4)
        widgets.add(column, line)
        if context_peer is not None:
            column.setCustomSpacing_afterView_(12, line)
            column.addArrangedSubview_(self._context_controls(context_peer, self._shown(row.label)))
        return column

    def _power_controls(self, peer, label):
        grant = desk_power.permissions(peer)
        column = widgets.stack(spacing=8)
        widgets.add(column, widgets.note(tr("Power permissions stay on this computer."), reading=False).view)
        for key, title in desk_power.permission_choices():
            translated = tr(title)
            switch = widgets.Switch(translated, on_change=lambda on, field=key, token=peer["token"]:
                                    self._desk_power(token, field, on))
            switch.value = grant[key] and peerlist.shares(peer)
            if not peerlist.shares(peer):
                switch.set_enabled(False)
            switch.view.focus_id = (peer["token"], "power_" + key)
            widgets.add(column, self._toggle_row(switch, translated, "",
                                                 tr("{name}: {control}").format(name=label, control=translated)))
        return column

    def _desk_power(self, token, key, value):
        try:
            self.settings_store.set_peer_desk_power(token, key, value)
        except Exception as exc:
            self.logger.warning("Could not save power permissions", exc_info=True)
            self.owner._say(tr("Could not save the change: {error}").format(error=exc), "fault")
        self._rows_key = None
        self.refresh()

    def _context_peer(self, token):
        return next((peer for peer in self.settings_store.current()["peers"] if peer["token"] == token
                     and peer.get("platform") in ("ios", "android") and peer.get("port") == 0), None)

    def _context_controls(self, peer, label):
        grant = context_permissions(peer.get("desktop_context"))
        column = widgets.stack(spacing=12)
        widgets.add(column, widgets.with_alpha(widgets.note(tr("Choose what this phone may receive. These permissions stay on this Mac."), reading=False).view, "overview-phone-context"))
        if feature_flags.PHONE_VIDEO_ENABLED:
            screen_note = ("Shares Beamer Pocket only, after approval on your iPhone."
                           if peer.get('platform') == 'ios' else "Live screen viewing is unavailable on Android.")
            widgets.add(column, widgets.note(tr(screen_note), reading=False).view)
        for field, title, explanation in CONTEXT_CHOICES:
            translated_title = tr(title)
            translated_explanation = tr(explanation)
            switch = widgets.Switch(translated_title, on_change=lambda on, field=field, token=peer["token"]:
                                    self._desktop_context(token, **{field: on}))
            switch.value = grant[field]
            switch.set_enabled(field == "enabled" or (grant["enabled"] and (field != "notes" or grant["presentation"])))
            switch.view.focus_id = (peer["token"], "context_" + field)
            switch.view.setAccessibilityLabel_(tr("{name}: {control}").format(name=label, control=translated_title))
            switch.view.setToolTip_(translated_explanation)
            widgets.add(column, self._toggle_row(switch, translated_title, translated_explanation,
                                                 tr("{name}: {control}").format(name=label, control=translated_title)))
        if grant["enabled"] and (grant["media"] or grant["presentation"]):
            widgets.add(column, widgets.note(
                tr("Media and presentations need macOS access. Allow app access requests permission for supported apps that are already open."),
                reading=False,
            ).view)
            widgets.add(column, self._chip(tr("Allow app access…"), lambda: self._context_access(peer["token"]),
                                          tr("Allow supported apps to share context with {name}").format(name=label),
                                          (peer["token"], "context_access")), full_width=False)
            feedback = self._context_access_notes.get(peer["token"])
            if feedback:
                widgets.add(column, widgets.note(feedback, reading=False).view)
        return column

    def _context_access(self, token):
        handler = getattr(self.owner, "desktop_context_access_handler", None)
        if handler is not None:
            self._context_access_notes[token] = tr("Requesting app access…")
            self.refresh()
            if handler(token) is False:
                self._context_access_notes[token] = tr("App access could not be requested. Check sharing is enabled and wait for any current request to finish, then try again.")
                self.refresh()

    def context_access_result(self, token, result):
        statuses = set(result.values())
        if not statuses:
            message = "No supported apps are open. Open a media or presentation app, then try again."
        elif "denied" in statuses:
            message = "App access was denied. Check Beamer's access in macOS privacy settings, then try again."
        elif "unavailable" in statuses:
            message = "Some apps could not be reached. Open the app, then try Allow app access again."
        else:
            message = "App access allowed. Only the context you enabled is shared with this phone."
        self._context_access_notes[token] = tr(message)
        self.refresh()

    def _desktop_context(self, token, **choices):
        self._context_access_notes.pop(token, None)
        handler = getattr(self.owner, "desktop_context_handler", None)
        if handler is not None:
            handler(token, **choices)
        self.refresh()

    def _toggle_directions(self, token):
        if token in self.directions_open:
            self.directions_open.remove(token)
        else:
            self.directions_open.add(token)
        self.refresh()

    def _open_secure_input(self, token, label):
        from secure_driver_panel import open_panel
        entry = next((peer for peer in self.controller.book.peers() if peer.get("token") == token), None)
        if entry is None or not secure_driver.offered(entry):
            return
        held = getattr(self, "secure_input_panel", None)
        if held is not None:
            held.close()
        self.secure_input_panel = open_panel(self.controller.identity(), entry, label,
                                             on_close=lambda: setattr(self, "secure_input_panel", None))

    def _confirm_computer_removal(self, token, label):
        alert = AppKit.NSAlert.alloc().init()
        alert.setAlertStyle_(AppKit.NSAlertStyleWarning)
        alert.setMessageText_(tr("Forget {name}?").format(name=label))
        alert.setInformativeText_(tr("This removes the pairing from this computer. If {name} still lists this computer, remove it there before pairing again.").format(name=label))
        cancel = alert.addButtonWithTitle_(tr("Cancel"))
        remove = alert.addButtonWithTitle_(tr("Forget"))
        cancel.setKeyEquivalent_("\r")
        remove.setKeyEquivalent_("")
        if hasattr(remove, "setHasDestructiveAction_"):
            remove.setHasDestructiveAction_(True)
        if alert.runModal() == AppKit.NSAlertSecondButtonReturn:
            self._remove(token)

    def _removal(self, row):
        label = self._shown(row.label)
        if self.removing != row.token:
            remove = widgets.action_button(tr("Remove"), lambda t=row.token: self._ask_to_remove(t),
                                           style="destructive")
            remove.view.focus_id = (row.token, "remove")
            remove.view.setAccessibilityLabel_(tr("Remove {name}").format(name=label))
            return remove.view
        line = widgets.stack(vertical=not self.wide, spacing=8)
        words = widgets.note(tr("Remove {name}? It stays paired on that computer until you remove this one there too.").format(name=label), ink="ink", reading=False)
        line.addArrangedSubview_(words.view)
        line.addArrangedSubview_(self._chip(tr("Remove"), lambda t=row.token: self._remove(t), tr("Confirm removing {name}").format(name=label), (row.token, "confirm")))
        line.addArrangedSubview_(self._chip(tr("Keep"), self._keep, tr("Keep {name}").format(name=label), (row.token, "keep")))
        return line

    def _ask_to_remove(self, token):
        # Focus goes to Keep: pressing Space twice must not remove a machine.
        self.removing = token
        self._focus_after = (token, "keep")
        self.refresh()

    def _keep(self):
        token, self.removing = self.removing, None
        self._focus_after = (token, "remove")
        self.refresh()

    def _remove(self, token):
        self.removing = None
        before = core_ways.way_back_state(self.settings_store.current())
        try:
            removed = self.settings_store.remove_peer(token)
        except Exception as exc:
            self.logger.warning("could not remove a machine: %s", exc)
            # Translators: {error} is the system error message.
            self.owner._say(tr("Could not remove it: {error}").format(error=exc), "fault")
            self.refresh()
            return
        if removed is not None:
            if removed.get("platform") == "windows":
                secure_driver.forget_later(self.controller.identity(), removed)
            self.logger.info("removed %s", peerlist.label_for([removed], token=token) or "a machine")
        self.owner.peers_changed()
        after = core_ways.way_back_state(self.settings_store.current())
        changed_peers = [peer for peer, state in after.items() if before.get(peer) != state]
        for peer in changed_peers:
            self.owner._tell(peer)

    def _direction(self, token, **change):
        handler = self.owner.direction_handler
        if handler is not None:
            handler(token, **change)
        self.refresh()

    def _left_out(self, token, enabled):
        handler = self.owner.left_out_handler
        if handler is not None:
            handler(token, enabled)
        self.refresh()

    # The sheet

    def _toggle_sheet(self):
        self.open = not self.open
        if self.open:
            self.step = "choose"
            self.owner._mount_pairing_sheet("computers")
        if not self.open:
            self._cancel_nearby()
            for field in (self.find_field, self.find_secret):
                field.setStringValue_("")
            self._leave_sheet()
            self.step = "choose"
        self._apply_step()
        self.refresh()
        if self.open:
            self.owner._reveal_pairing_sheet()

    def select_step(self, step):
        self.step = step
        if step == "nearby":
            self.pair_nearby()
            return
        self._cancel_nearby()
        if step != "code" and (self._showing or (self.service is not None and self.service.code is not None)):
            self._cancel_code()
        if step == "code":
            for field in (self.find_field, self.find_secret):
                field.setStringValue_("")
        elif step == "address":
            self.chosen = None
            self._heard_key = None
        self._apply_step()
        if self.open or not self.rows():
            self.refresh()
        window = getattr(self.owner, "window", None)
        if window is None:
            return
        if step == "choose":
            window.makeFirstResponder_(self.nearby_method_button.view)
        elif step == "code":
            window.makeFirstResponder_(self.show_button.view)
        elif step == "address":
            field = self.find_secret if self.controller.cfg.hide_addresses else self.find_field
            window.makeFirstResponder_(field)

    def back_to_methods(self):
        self._cancel_nearby()
        if self._showing or (self.service is not None and self.service.code is not None):
            self._cancel_code()
        for field in (self.find_field, self.find_secret):
            field.setStringValue_("")
        self._leave_sheet()
        self.select_step("choose")

    def _apply_step(self):
        step = getattr(self, "step", "choose")
        status = self.service.nearby_status if self.service is not None else {"state": "inactive"}
        active = status.get("state", "inactive") in {"searching", "choosing", "exchanging", "confirm", "waiting"}
        choosing = step == "choose"
        if hasattr(self, "choose_view"):
            self.choose_view.setHidden_(not choosing)
        if hasattr(self, "back_button"):
            self.back_button.view.setHidden_(choosing)
        if hasattr(self, "pair_grid"):
            self.pair_grid.setHidden_(choosing)
        if hasattr(self, "code_host_view"):
            self.code_host_view.setHidden_(step != "code" or active)
        if hasattr(self, "code_entry_view"):
            self.code_entry_view.setHidden_(step not in {"code", "address"} or active)
        if hasattr(self, "network_section"):
            self.network_section.setHidden_(step != "code")
        if hasattr(self, "address_section"):
            self.address_section.setHidden_(step != "address")

    def pair_phone(self):
        self.owner._pair_mobile()

    def pair_nearby(self):
        """Open the pairing sheet and begin a fresh nearby pairing window."""
        self.owner._mount_pairing_sheet("computers")
        self.open = True
        self.step = "nearby"
        self._apply_step()
        self.refresh()
        self.owner._reveal_pairing_sheet()
        self._cancel_code()
        service = self.service
        if service is None or service.error:
            message = (tr("Pairing is unavailable on this Mac.") if service is None
                       else tr("Pairing is not available: {error}").format(error=service.error))
            self._say(message, "fault")
            self.nearby_status_label.set(message, ink="fault")
            self.nearby_status_label.view.setHidden_(False)
            self.nearby_view.setHidden_(False)
            return
        try:
            service.begin_nearby()
        except pairing.PairingError as exc:
            # Translators: {error} is the system error message.
            message = tr("Nearby pairing is not available: {error}").format(error=exc)
            self._say(message, "fault")
            self.nearby_status_label.set(message, ink="fault")
            self.nearby_status_label.view.setHidden_(False)
            self.nearby_view.setHidden_(False)
            return
        self._nearby_key = None
        self._refresh_nearby()

    def _sync_nearby_action_sizes(self):
        buttons = (self.nearby_confirm, self.nearby_cancel)
        width = max(
            min(button.cap, max(64, math.ceil(button.view.attributedTitle().size().width) + 24))
            for button in buttons
        )
        for button in buttons:
            button.maximum_width.setConstant_(width)
            button.width.setConstant_(width)
            button.minimum_width.setConstant_(width)
        self.nearby_buttons.setNeedsLayout_(True)

    def _nearby_widgets(self, showing):
        for view in (self.nearby_status_label.view, self.nearby_expiry.view, self.nearby_sas.view,
                     self.nearby_peer_label.view, self.nearby_buttons,
                     self.nearby_confirm.view, self.nearby_cancel.view):
            view.setHidden_(not showing)
        self.nearby_view.setHidden_(not showing)

    def _refresh_nearby(self):
        status = self.service.nearby_status if self.service is not None else {"state": "inactive"}
        state = status.get("state", "inactive")
        visible = state != "inactive"
        active = state in {"searching", "choosing", "exchanging", "confirm", "waiting"}
        if visible:
            self.step = "nearby"
        if active and not self.code_entry_view.isHidden():
            self.code_boxes.clear()
            self.owner.window.makeFirstResponder_(None)
        self._nearby_widgets(visible)
        self._apply_step()
        if not visible:
            self._nearby_key = None
            self.nearby_sas.set("")
            self.nearby_peer_label.set("")
            self.nearby_expiry.set("")
            self._nearby_confirm_sas = None
            self._nearby_confirm_attempt = None
            return

        message = peerlist.nearby_pairing_message(state)
        if state == "searching" and status.get("outdated"):
            names = status["outdated"]
            name = tr("Another computer") if self.controller.cfg.hide_addresses else ", ".join(names)
            message = tr("{name} needs Beamer 1.6 to pair nearby.").format(name=name)
        tone = "fault" if state in {"refused", "expired", "not_saved"} else "ink_2"
        self.nearby_status_label.set(message, ink=tone)
        seconds_left = status.get("seconds_left", 0)
        self.nearby_expiry.set(seconds(seconds_left) if state in {"searching", "choosing", "exchanging", "confirm", "waiting"} else "")
        self.nearby_expiry.view.setHidden_(state not in {"searching", "choosing", "exchanging", "confirm", "waiting"})

        peers = status.get("peers") or []
        peer = status.get("peer")
        choices_visible = state == "choosing"
        self.nearby_choices.setHidden_(not choices_visible)
        self.nearby_next_action.view.setHidden_(not choices_visible)
        key = (state, tuple(tuple(sorted((k, str(v)) for k, v in candidate.items())) for candidate in peers),
               tuple(sorted((k, str(v)) for k, v in peer.items())) if isinstance(peer, dict) else None,
               self.controller.cfg.hide_addresses)
        if key != self._nearby_key:
            self._nearby_key = key
            for view in list(self.nearby_choices.arrangedSubviews()):
                self.nearby_choices.removeArrangedSubview_(view)
                view.removeFromSuperview()
            if choices_visible:
                for index, candidate in enumerate(peers):
                    picked = isinstance(peer, dict) and candidate == peer
                    row = widgets.pressable(lambda item=candidate: self._choose_nearby(item),
                                            "signal_dim" if picked else "ground", "rule", 5,
                                            role=AppKit.NSAccessibilityRadioButtonRole)
                    label, address = self._display_candidate(candidate, self._nearby_index(candidate, peers))
                    platform = machines.platform_name(candidate.get("platform") or "")
                    detail = " · ".join(part for part in (label, platform, address) if part)
                    row.setAccessibilityLabel_(detail)
                    row.setAccessibilityValue_(tr("Selected") if picked else tr("Not selected"))
                    text = widgets.Label(detail, theme.TYPE["note"], 600 if picked else 400, wrap=True)
                    row.addSubview_(text.view)
                    widgets.pin(text.view, row, (7, 10, 7, 10))
                    self.nearby_choices.addArrangedSubview_(row)
                    row.widthAnchor().constraintEqualToAnchor_(self.nearby_choices.widthAnchor()).setActive_(True)
                    text.view.setNeedsDisplay_(True)
                    row.setNeedsLayout_(True)
                    row.setNeedsDisplay_(True)
            self.nearby_choices.setNeedsLayout_(True)
            self.nearby_view.setNeedsLayout_(True)
            self.nearby_view.layoutSubtreeIfNeeded()

        sas = status.get("sas") if state in {"confirm", "waiting"} else None
        valid_sas = isinstance(sas, str) and len(sas) == SAS_DIGITS and sas.isascii() and sas.isdigit()
        shown_sas = f"{sas[:3]} {sas[3:]}" if valid_sas else ""
        self.nearby_sas.set(shown_sas)
        self.nearby_sas.view.setHidden_(not shown_sas)
        if isinstance(peer, dict) and state in {"confirm", "waiting", "exchanging"}:
            index = self._nearby_index(peer, peers)
            peer_name, _address = self._display_candidate(peer, index)
            peer_platform = machines.platform_name(peer.get("platform") or "")
            selected = tr("Selected: {name} · {platform}").format(name=peer_name, platform=peer_platform)
        else:
            selected = ""
        self.nearby_peer_label.set(selected)
        self.nearby_peer_label.view.setHidden_(not selected)
        has_peer = bool(selected)
        self.nearby_view.setCustomSpacing_afterView_(
            AppKit.NSStackViewSpacingUseDefault if has_peer else theme.tokens.PAGE_SECTION_GAP,
            self.nearby_sas.view,
        )
        self.nearby_view.setCustomSpacing_afterView_(
            theme.tokens.PAGE_SECTION_GAP if has_peer else AppKit.NSStackViewSpacingUseDefault,
            self.nearby_peer_label.view,
        )
        if state == "confirm" and shown_sas and status.get("attempt"):
            self._nearby_confirm_sas = sas
            self._nearby_confirm_attempt = status["attempt"]
        else:
            self._nearby_confirm_sas = None
            self._nearby_confirm_attempt = None
        self.nearby_confirm.set_enabled(state == "confirm" and bool(shown_sas) and bool(status.get("attempt")))
        self.nearby_confirm.view.setHidden_(state != "confirm")
        self.nearby_cancel.set_title(tr("Numbers differ") if state == "confirm" else tr("Cancel"))
        self.nearby_cancel.view.setHidden_(state != "confirm")
        self.nearby_buttons.setHidden_(state != "confirm")
        self._sync_nearby_action_sizes()

    def _choose_nearby(self, machine):
        if self.service is None:
            return
        if self.service.nearby_status.get("state") != "choosing":
            self._nearby_key = None
            self._refresh_nearby()
            return
        try:
            self.service.choose_nearby(machine)
        except pairing.PairingError:
            self._nearby_key = None
            self._refresh_nearby()
            return
        self._nearby_key = None
        self._refresh_nearby()

    def _confirm_nearby(self):
        sas, attempt = self._nearby_confirm_sas, self._nearby_confirm_attempt
        self._nearby_confirm_sas = None
        self._nearby_confirm_attempt = None
        if self.service is None or not sas or not attempt:
            return
        try:
            self.service.confirm_nearby(sas, attempt)
        except pairing.PairingError:
            self._refresh_nearby()
            return
        self._refresh_nearby()

    def _cancel_nearby(self):
        if self.service is not None:
            self.service.cancel_nearby()
        self._nearby_key = None
        self._nearby_confirm_sas = None
        self._nearby_confirm_attempt = None
        if getattr(self, "step", "choose") == "nearby":
            self.step = "choose"
        self._refresh_nearby()

    def re_pair(self, token):
        entry = next((item for item in self.controller.book.peers() if item.get("token") == token), None)
        if entry is None:
            return
        if self.sheet is None:
            # A Re-pair button can be pressed before Computers or the sheet has been built.
            self.owner._mount_pairing_sheet("computers")
        self._cancel_nearby()
        self.open = True
        self.step = "address"
        self._apply_step()
        self.chosen = None
        for field in (self.find_field, self.find_secret):
            field.setStringValue_("")
        address = entry.get("host") or ""
        field = self.find_secret if self.controller.cfg.hide_addresses else self.find_field
        field.setStringValue_(address)
        self._heard_key = None
        self.refresh()
        self.code_boxes.focus(self.owner.window)

    def _leave_sheet(self):
        self.code_boxes.clear()
        self.chosen = None
        self._heard_key = None
        self._say("")

    def _refresh_sheet(self, hide):
        self._refresh_code(hide)
        self._refresh_heard()
        self._refresh_nearby()
        self._apply_step()
        self.pair_status.set(self._message(self._pair_message, self._pair_private_message))
        self.hosted_status.set(self._message(self._hosted_message, self._hosted_private_message))
        self.code_boxes.view.setAccessibilityLabel_(
            tr("Code shown on {name}").format(name=self._chosen_name()) if self.chosen is not None
            else tr("Code shown on the other computer")
        )
        can_pair = (not self.pairing and self._wanted() is not None
                    and pairing._code_ok(self.code_boxes.value))
        self.confirm_button.set_enabled(can_pair)
        self.confirm_button.set_style("primary" if can_pair and not getattr(self, "_host_open_error", False) else "plain")

    def invalidate(self):
        """Draw the rows again from the settings on the next refresh."""
        self._rows_key = None

    def stop_showing(self):
        """The window closed: a code nobody can see does not stay up."""
        if self.sheet is None:
            return
        self._cancel_nearby()
        if self._showing or (self.service is not None and self.service.code is not None):
            self._cancel_code()
        self.open = False
        self.step = "choose"
        self._apply_step()

    def _message(self, message, private):
        return private if self.controller.cfg.hide_addresses and private is not None else self._shown(message)

    def _say(self, message, ink="ink_2", *, private=None):
        self._pair_ink = ink
        self._pair_message = message
        self._pair_private_message = private
        self.pair_status.set(self._message(message, private), ink=ink)
        self.pair_status.view.setHidden_(not message)

    def _say_hosted(self, message, ink="ink_2", *, private=None):
        self._hosted_message = message
        self._hosted_private_message = private
        self.hosted_status.set(self._message(message, private), ink=ink)

    # Showing a code

    def _show_code_widgets(self, showing):
        self.show_button.view.setHidden_(showing)
        for view in (self.shown_code_boxes.view, self.code_expiry.view, self.code_address.view, self.qr_view,
                     self.qr_caption.view, self.cancel_button.view):
            view.setHidden_(not showing)

    def _show_code(self):
        service = self.service
        if service is None:
            return
        self._cancel_nearby()
        self.step = "code"
        self._apply_step()
        try:
            service.begin_pairing()
        except pairing.PairingError as exc:
            self._host_open_error = True
            self.confirm_button.set_style("plain")
            message = (peerlist.host_outcome_text("full", None) if str(exc) == pairing.ERROR_FULL else
                       tr("This computer could not open a pairing connection. Choose Back to select another method."))
            self._say_hosted(message, ink="fault", private=message)
            self.hosted_status.view.setHidden_(False)
            return
        self._host_open_error = False
        self._hosted = None
        self._shown_outcome = None
        self._qr_for = None
        self._say_hosted("")
        self.refresh()

    def _cancel_code(self):
        if self.service is not None:
            self.service.cancel_pairing()
        self._showing = False
        self._shown_outcome = None
        self._say_hosted("")
        self._show_code_widgets(False)

    def _toggle_network_help(self):
        self.step = "address"
        self._apply_step()
        service = self.service
        opened = self.network_help.view.isHidden()
        self.network_help.set(peerlist.network_pairing_help(
            service.tcp_port if service is not None else pairing.PAIRING_PORT, self.controller.own_port))
        self.network_help.view.setHidden_(not opened)
        self.network_help_button.view.setAccessibilityHelp_(tr("Network setup help is open") if opened else tr("Network setup help is closed"))

    def _refresh_code(self, hide):
        service = self.service
        code = service.code if service is not None else None
        if code is not None:
            if getattr(self, "step", "choose") == "choose":
                self.step = "code"
            self._showing = True
            self._show_code_widgets(True)
            for control, digit in zip(self.shown_code_boxes.fields, code):
                control.setStringValue_(digit)
            self.code_expiry.set(seconds(service.seconds_left))
            address = "" if hide else pairing.pairing_address()
            others = () if hide else tuple(item for item in pairing.pairing_addresses() if item != address)
            address_text = peerlist.host_pairing_addresses(address, others, service.tcp_port, hide=hide)
            if hide:
                self._set_qr(None, "")
            elif not mobile_onboarding.unlocked(self.settings_store.current()) or not feature_flags.PAIRING_QR_VISIBLE:
                self._set_qr(None, "")
            else:
                qr_text = service.qr_text(address)
                if qr_text is None:
                    address_text = address_text or tr("No network address found")
                    self._set_qr(None, tr("No QR: {reason}").format(reason=service.tcp_error)
                                 if service.tcp_error else tr("No QR while this Mac has no address."))
                else:
                    self._set_qr(qr_text, tr("The same code as a QR, for a phone to scan."))
            self.code_address.set(address_text)
            self.code_address.view.setHidden_(not address_text)
            self.hosted_status.view.setHidden_(not self.hosted_status.text)
            return
        if self._showing:
            self._showing = False
            self._show_code_widgets(False)
            self._shown_outcome = service.outcome if service is not None else None
            known = service.known if service is not None else None
            entry = self._hosted if self._shown_outcome == "paired" else known
            text = peerlist.host_outcome_text(self._shown_outcome, entry)
            ink = "signal" if self._shown_outcome == "paired" else "fault"
            self._say_hosted(text, ink=ink, private=peerlist.host_outcome_text(self._shown_outcome, entry, hide=True))
        self.hosted_status.view.setHidden_(not self.hosted_status.text)

    def _set_qr(self, text, caption):
        if not mobile_onboarding.unlocked(self.settings_store.current()) or not feature_flags.PAIRING_QR_VISIBLE:
            text, caption = None, ""
        self.qr_caption.set(caption)
        self.qr_caption.view.setHidden_(not caption)
        self.qr_view.setHidden_(text is None)
        if text == self._qr_for:
            return
        self._qr_for = text
        self.qr_view.setImage_(qr.image(text, QR_SIDE) if text is not None else None)

    def hosted_pairing(self, entry):
        """A machine paired with the code this Mac showed (on the main thread, after the entry was stored)."""
        self._hosted = entry
        self.open = False
        self.step = "choose"
        if self.sheet is not None:
            self._apply_step()
        self.owner.peers_changed()
        self.owner._say(peerlist.host_outcome_text("paired", entry, hide=self.controller.cfg.hide_addresses), "signal")

    # Entering a code

    def _address_text(self):
        if self.sheet is None:
            return ""
        field = self.find_secret if self.controller.cfg.hide_addresses else self.find_field
        return field.stringValue().strip()

    def _address_typed(self):
        if self._address_text():
            self.step = "address"
            self._apply_step()
            self.chosen = None
            self._heard_key = None
        self._refresh_heard()
        self.code_boxes.focus(self.owner.window)

    def _wanted(self):
        """What a code would be entered for: the address typed, else the machine chosen, else None."""
        address = self._address_text()
        if address:
            return ("address", address)
        if self.chosen is not None:
            return ("machine", self.chosen)
        return None

    def _refresh_heard(self):
        service = self.service
        heard = service.machines() if service is not None else []
        chosen = pairing.discovery_endpoint(self.chosen) if self.chosen is not None else None
        hide = self.controller.cfg.hide_addresses
        error = service.error if service is not None else None
        key = (chosen, hide, error, tuple(tuple(sorted((k, str(v)) for k, v in item.items())) for item in heard))
        if key == self._heard_key:
            return
        self._heard_key = key
        self._heard = heard
        current = pairing.refreshed_discovery(self.chosen, heard)
        if current is not None and current != self.chosen:
            showed = self.chosen["pair_id"]
            self.chosen = current
            chosen = pairing.discovery_endpoint(current)
            fault = self._pair_ink == "fault"
            if current["pair_id"] != showed and not self.pairing and (current["pair_id"] or not fault):
                self._say_choice()
        for view in list(self.heard_list.arrangedSubviews()):
            self.heard_list.removeArrangedSubview_(view)
            view.removeFromSuperview()
        for index, (item, shared) in enumerate(zip(heard, peerlist.sharing_a_name(heard))):
            self._heard_row(index, item, pairing.discovery_endpoint(item) == chosen, shared)
        if error:
            text = (tr("Beamer cannot look for computers.") if hide else
                    tr("Beamer cannot look for computers: {reason}").format(reason=error))
            self.heard_empty.set(text, ink="fault")
        else:
            self.heard_empty.set(tr(peerlist.PAIRING_DISCOVERY_EMPTY), ink="ink_2")
        self.heard_frame.setHidden_(not heard)
        self.heard_empty.view.setHidden_(bool(heard))
        if chosen is not None and chosen not in {pairing.discovery_endpoint(item) for item in heard}:
            self.chosen = None
            self._heard_key = None
            self.step = "address"
            self._apply_step()
            self._say(tr("That computer is no longer available. Enter its address below or choose another computer."),
                      "fault")

    def _heard_row(self, index, item, picked, shared_name):
        older = item.get("pairing") != pairing.PAIRING_V3
        showing = item["pair_id"] is not None and not older
        row = widgets.pressable(lambda index=index: self._choose(index), "signal_dim" if picked else "ground",
                                "signal" if picked else "rule",
                                role=AppKit.NSAccessibilityRadioButtonRole)
        row.ring_inset = 1.0
        row.setAccessibilityValue_(1 if picked else 0)
        platform = machines.platform_name(item.get("platform") or "")
        name_text, address = self._display_candidate(item, index)
        sentence = tr("Update Beamer on this computer") if older else (
            tr("Code ready") if showing else tr("Show a code on this computer first"))
        row.setAccessibilityLabel_(", ".join(part for part in (name_text, address, sentence) if part))
        line = widgets.stack(vertical=False, spacing=9)
        led = widgets.LED()
        led.set("amber" if older else "signal" if showing else "off")
        line.addArrangedSubview_(led.view)
        name = widgets.Label(name_text.replace("-", "\u2011"), theme.TYPE["note"], 600 if picked else 400, wrap=True)
        accessible_name = name_text.replace("\u2011", "-")
        name.view.setToolTip_(accessible_name)
        name.view.setAccessibilityLabel_(accessible_name)
        line.addArrangedSubview_(widgets.hug(widgets.squeeze(name.view), AppKit.NSLayoutPriorityDefaultLow))
        name.view.widthAnchor().constraintEqualToConstant_(180).setActive_(True)
        # A current machine's row always says where it is; an older one's only where its name is shared.
        where = address if shared_name or not older else ""
        detail = " · ".join(part for part in (platform, where, sentence) if part)
        detail_label = widgets.Label(detail, theme.TYPE["small"], ink="amber" if older else "ink_3", wrap=True)
        detail_label.view.setToolTip_(detail)
        detail_label.view.setAccessibilityLabel_(detail)
        line.addArrangedSubview_(widgets.squeeze(detail_label.view, AppKit.NSLayoutPriorityDefaultLow))
        row.addSubview_(line)
        widgets.pin(line, row, (7, 10, 7, 10))
        widgets.add(self.heard_list, row)

    def _choose(self, index):
        if not 0 <= index < len(self._heard):
            return
        self.step = "code"
        self._apply_step()
        self.chosen = self._heard[index]
        for box_field in (self.find_field, self.find_secret):
            box_field.setStringValue_("")
        self.code_boxes.clear()
        self.code_boxes.view.setAccessibilityLabel_(tr("Code shown on {name}").format(name=self._chosen_name()))
        self._say_choice()
        self._heard_key = None
        self._refresh_heard()
        self.code_boxes.focus(self.owner.window)

    def _say_choice(self):
        chosen = self.chosen
        if chosen.get("pairing") != pairing.PAIRING_V3:
            self._say_error(pairing.PairingError(pairing.ERROR_VERSION), chosen["name"])
            return
        template = (tr("{name} is not showing a code yet. Show one in Beamer on it first.")
                    if chosen["pair_id"] is None else tr("Six digits, as shown on {name}."))
        self._say(template.format(name=chosen["name"]), private=template.format(name=self._chosen_name(hide=True)))

    def _pair(self):
        if self.service is not None and self.service.nearby_status.get("state") in {
                "searching", "choosing", "exchanging", "confirm", "waiting"}:
            return
        wanted = self._wanted()
        service = self.service
        if wanted is None or self.pairing or service is None:
            return
        code = re.sub(r"\D", "", self.code_boxes.value)
        if len(code) != pairing.CODE_DIGITS:
            self._say(tr("The code is {n} digits.").format(n=pairing.CODE_DIGITS), "fault")
            return
        kind, target = wanted
        self._cancel_nearby()
        if kind == "machine":
            # The list may have refreshed since the row was chosen; pair with the latest beacon.
            target = pairing.refreshed_discovery(target, self._heard) or target
            name = target["name"]
            if target.get("pairing") != pairing.PAIRING_V3:
                self.chosen = target
                self._say_choice()
                return
            if target["pair_id"] is None:
                self._say_error(pairing.PairingError(pairing.ERROR_NOT_PAIRING), name)
                return
            run = lambda: service.pair(target, code)
        else:
            name = tr("That computer")
            run = lambda: service.pair_by_address(target, code)
        self.pairing = True
        self.confirm_button.set_enabled(False)
        self._say(tr("Pairing with {name}…").format(name=name if kind == "machine" else target),
                  private=tr("Pairing with {name}…").format(name=tr("another computer")))

        def work():
            try:
                result = run()
            except pairing.PairingError as exc:
                result = exc
            except Exception as exc:
                self.logger.exception("pairing failed")
                result = pairing.PairingError(str(exc))
            AppHelper.callAfter(self._finished, name, result)

        threading.Thread(target=work, name="pair", daemon=True).start()

    def _finished(self, name, result):
        self.pairing = False
        if isinstance(result, pairing.PairingError):
            self._say_error(result, name)
            return
        # The name the exchange proved, not the one a beacon claimed.
        proved = peerlist.label_for(self.controller.book.peers(), token=result.get("token")) or name
        self.code_boxes.clear()
        for box_field in (self.find_field, self.find_secret):
            box_field.setStringValue_("")
        self.chosen = None
        self._heard_key = None
        self.open = False
        self.step = "choose"
        self._apply_step()
        self._say("")
        self.owner.peers_changed()
        shown = (peerlist.label_for(self.controller.book.peers(), token=result.get("token"), hide=True)
                 or tr("another computer")) if self.controller.cfg.hide_addresses else proved
        self.owner._say(tr("Paired with {name}. Connecting…").format(name=shown), "signal")
        self.logger.info("paired with %s", proved)

    def _say_error(self, error, name):
        self._say(peerlist.pairing_error_text(error, name), "fault",
                  private=peerlist.pairing_error_text(error, name, hide=True))
