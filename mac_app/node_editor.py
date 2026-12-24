"""Local Node enrolment and parent policy editor using native AppKit controls."""

import AppKit
import json
import weakref

from core import node_mode, ways
from core.i18n import N_, tr
from core.node_editor_model import CHOICES, LABELS, EditorDraft, words
from inline_choice import choice_state
from node_window import _Action


class NodeEditor:
    def __init__(self, session, *, parent_only=False):
        self.draft = EditorDraft(session)
        self._actions = []
        self._callbacks = []
        self.controls = {}
        self._consent_identity = None
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 760, 720), AppKit.NSWindowStyleMaskTitled |
            AppKit.NSWindowStyleMaskClosable | AppKit.NSWindowStyleMaskResizable,
            AppKit.NSBackingStoreBuffered, False)
        self.window.setTitle_(tr('Node settings'))
        self.window.setMinSize_(AppKit.NSMakeSize(640, 560))
        self.window.setReleasedWhenClosed_(False)
        content = self.window.contentView()
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(content.bounds())
        scroll.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        scroll.setHasVerticalScroller_(True)
        scroll.setHasHorizontalScroller_(False)
        content.addSubview_(scroll)
        self.body = self._stack()
        self.body.setEdgeInsets_(AppKit.NSEdgeInsetsMake(24, 28, 28, 28))
        scroll.setDocumentView_(self.body)
        clip = scroll.contentView()
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.body.leadingAnchor().constraintEqualToAnchor_(clip.leadingAnchor()),
            self.body.trailingAnchor().constraintEqualToAnchor_(clip.trailingAnchor()),
            self.body.topAnchor().constraintEqualToAnchor_(clip.topAnchor()),
        ])
        self._label(N_('Node settings'), heading=True)
        self._label(N_('Manage a paired computer. Pairing alone never grants management.') if parent_only else
                    N_('Manage a paired computer, or accept its offer here. Pairing alone never grants management.'))
        self.peers = self._choice([(None, tr('Choose a paired computer'))], self._select)
        self.peers.setAccessibilityLabel_(tr('Computer for Node settings'))
        self.status = self._label('')
        self.form = self._stack()
        self._add(self.form)
        self._label(N_('Local permissions'), heading=True)
        self._label(N_('These are requirements. They cannot grant permission on the other computer.'))
        self.permissions = {name: self._check(words(name)) for name in sorted(node_mode.PERMISSIONS)}
        self._label(N_('Required displays'), heading=True)
        self.display_box = self._stack()
        self._add(self.display_box)
        self.display_checks = {}
        self._label(N_('Outgoing routes'), heading=True)
        self.routes = self._choice([], lambda: None)
        self.routes.setAccessibilityLabel_(tr('Outgoing routes'))
        self.remove_route = self._button(N_('Remove selected route'), self._remove_route)
        self.target_peer = self._choice([], lambda: None)
        self.target_peer.setAccessibilityLabel_(tr('Route destination'))
        self.target_display = self._choice([], lambda: None)
        self.target_display.setAccessibilityLabel_(tr('Route source display'))
        self.target_side = self._choice([(side, tr(words(side))) for side in ways.EDGES], lambda: None)
        self.target_side.setAccessibilityLabel_(tr('Route side'))
        self._label(N_('Route ways'))
        self.methods = {name: self._check(words(name)) for name in ('edge', 'part', 'corner', 'shortcut')}
        self._label(N_('Edge parts'))
        self.parts = {name: self._check(words(name)) for name in ways.PARTS}
        self.corner = self._choice([(corner, tr(words(corner))) for corner in ways.CORNERS], lambda: None)
        self.corner.setAccessibilityLabel_(tr('Route corner'))
        self.add_route = self._button(N_('Add route'), self._add_route)
        if not parent_only:
            self._label(N_('Enrolment stops Full Beamer here. Node control becomes available at the next local start.'))
        self.consent = self._check(N_('I approve this computer, these settings and this local action'), self._consent_changed)
        self.actions = {}
        for key, title in (('manage', N_('Manage selected computer')), ('accept', N_('Accept parent offer locally')),
                           ('apply', N_('Send complete policy revision')), ('release', N_('Stop managing selected computer'))):
            if parent_only and key == 'accept':
                continue
            self.actions[key] = self._button(title, lambda action=key: self._perform(action))
        self.feedback = self._label('')
        self._button(N_('Refresh connection status'), self.refresh)
        self.refresh()

    @staticmethod
    def _stack():
        stack = AppKit.NSStackView.alloc().initWithFrame_(AppKit.NSZeroRect)
        stack.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
        stack.setAlignment_(AppKit.NSLayoutAttributeLeading)
        stack.setSpacing_(10)
        stack.setTranslatesAutoresizingMaskIntoConstraints_(False)
        return stack

    def _add(self, view, parent=None):
        stack = parent or self.body
        stack.addArrangedSubview_(view)
        view.setTranslatesAutoresizingMaskIntoConstraints_(False)
        if stack == self.body:
            view.widthAnchor().constraintEqualToAnchor_constant_(self.body.widthAnchor(), -56).setActive_(True)
        else:
            view.widthAnchor().constraintEqualToAnchor_(stack.widthAnchor()).setActive_(True)
        return view

    def _label(self, text, heading=False, parent=None):
        label = AppKit.NSTextField.wrappingLabelWithString_(tr(text))
        label.setFont_(AppKit.NSFont.systemFontOfSize_weight_(17 if heading else 13,
            AppKit.NSFontWeightSemibold if heading else AppKit.NSFontWeightRegular))
        label.setTextColor_(AppKit.NSColor.labelColor())
        label.setSelectable_(True)
        return self._add(label, parent)

    def _action(self, control, callback):
        action = _Action.alloc().init()
        # Keep owner cycles visible to Python's collector, out of the native target.
        self._callbacks.append(callback)
        action.callback = weakref.ref(callback)
        self._actions.append(action)
        control.setTarget_(action)
        control.setAction_('fire:')

    def _button(self, title, callback):
        button = AppKit.NSButton.alloc().initWithFrame_(AppKit.NSZeroRect)
        button.setTitle_(tr(title))
        button.setBezelStyle_(AppKit.NSBezelStyleRounded)
        button.setAccessibilityLabel_(tr(title))
        self._action(button, callback)
        return self._add(button)

    def _check(self, title, callback=lambda: None, parent=None):
        button = AppKit.NSButton.checkboxWithTitle_target_action_(tr(title), None, None)
        button.setAccessibilityLabel_(tr(title))
        self._action(button, callback)
        return self._add(button, parent)

    def _choice(self, choices, callback, parent=None):
        popup = choice_state()
        self._fill(popup, choices)
        self._action(popup, callback)
        return self._add(popup, parent)

    @staticmethod
    def _fill(popup, choices):
        popup.removeAllItems()
        popup.values = [identity for identity, _ in choices]
        for _, title in choices:
            popup.addItemWithTitle_(title)

    @staticmethod
    def _value(popup):
        index = popup.indexOfSelectedItem()
        return popup.values[index] if 0 <= index < len(popup.values) else None

    def _refresh_choices(self, popup, choices):
        current = list(zip(popup.values, (item.title() for item in popup.itemArray())))
        if current != choices:
            selected = self._value(popup)
            self._fill(popup, choices)
            if selected in popup.values:
                popup.selectItemAtIndex_(popup.values.index(selected))

    @staticmethod
    def _clear(stack):
        for view in list(stack.arrangedSubviews()):
            stack.removeArrangedSubview_(view)
            view.removeFromSuperview()

    def _select(self):
        self.consent.setState_(AppKit.NSControlStateValueOff)
        self._consent_identity = None
        peer = self._value(self.peers)
        if not peer:
            self.draft.peer_id = None
            self.refresh()
            return
        try:
            policy = self.draft.select(peer)
            self._clear(self.form)
            self.controls = {}
            for key, value in policy['values'].items():
                self._label(LABELS.get(key, words(key)), parent=self.form)
                if isinstance(value, bool):
                    control = self._check(N_('On'), parent=self.form)
                    control.setState_(AppKit.NSControlStateValueOn if value else AppKit.NSControlStateValueOff)
                    kind = 'bool'
                elif key in CHOICES and value in CHOICES[key]:
                    control = self._choice([(item, tr(words(item))) for item in CHOICES[key]], lambda: None, parent=self.form)
                    control.selectItemAtIndex_(control.values.index(value))
                    kind = 'choice'
                else:
                    control = AppKit.NSTextField.alloc().initWithFrame_(AppKit.NSZeroRect)
                    control.setStringValue_(json.dumps(value, ensure_ascii=False, allow_nan=False) if isinstance(value, dict)
                                            else ', '.join(value) if isinstance(value, list) else str(value))
                    self._add(control, self.form)
                    kind = type(value).__name__
                control.setAccessibilityLabel_(tr(LABELS.get(key, words(key))))
                self.controls[key] = kind, control
            for name, control in self.permissions.items():
                control.setState_(AppKit.NSControlStateValueOn if name in policy['permissions'] else AppKit.NSControlStateValueOff)
            self._displays()
            self._routes()
            editable = self.draft.offer() is None
            for control in [*[control for _, control in self.controls.values()], *self.permissions.values(),
                            *self.display_checks.values(), self.target_peer, self.target_display,
                            self.target_side, self.corner, *self.methods.values(), *self.parts.values(), self.remove_route]:
                control.setEnabled_(editable)
            self.add_route.setEnabled_(editable and bool(self.target_display.numberOfItems() and self.target_peer.numberOfItems()))
            self.feedback.setStringValue_('')
        except (ValueError, OSError) as exc:
            self.feedback.setStringValue_(tr(str(exc)))
        self.refresh()

    def _displays(self):
        self._clear(self.display_box)
        self.display_checks = {}
        displays = self.draft.displays()
        for identity, name in self.draft.required_displays():
            control = self._check(name, parent=self.display_box)
            control.setState_(AppKit.NSControlStateValueOn if identity in self.draft.policy['displays'] else AppKit.NSControlStateValueOff)
            self.display_checks[identity] = control
        self._fill(self.target_display, displays)
        peers = self.draft.target_peers()
        self._refresh_choices(self.target_peer, peers)
        self.add_route.setEnabled_(bool(displays and peers))
        self.add_route.setToolTip_(None if displays else tr('Reconnect the selected computer to report its physical displays.'))

    def _routes(self):
        self._refresh_choices(self.routes, self.draft.route_choices())

    @staticmethod
    def _checked(control):
        return control.state() == AppKit.NSControlStateValueOn

    def _add_route(self):
        try:
            self.draft.add_target(self._value(self.target_peer), self._value(self.target_display),
                self._value(self.target_side), [name for name, control in self.methods.items() if self._checked(control)],
                [name for name, control in self.parts.items() if self._checked(control)], self._value(self.corner))
            self.consent.setState_(AppKit.NSControlStateValueOff)
            self._consent_identity = None
            self._routes()
            self.feedback.setStringValue_('')
        except ValueError as exc:
            self.feedback.setStringValue_(tr(str(exc)))

    def _remove_route(self):
        index = self._value(self.routes)
        if index is not None:
            self.draft.policy['targets'].pop(index)
            self.consent.setState_(AppKit.NSControlStateValueOff)
            self._consent_identity = None
            self._routes()

    def _consent_changed(self):
        self._consent_identity = self.draft.selection_identity() if self._checked(self.consent) else None

    def _read_policy(self):
        for key, (kind, control) in self.controls.items():
            if kind == 'bool':
                value = self._checked(control)
            elif kind == 'choice':
                value = self._value(control)
            else:
                value = str(control.stringValue()).strip()
                if kind == 'int':
                    value = int(value)
                elif kind == 'float':
                    value = float(value)
                elif kind == 'list':
                    value = [part.strip() for part in value.split(',') if part.strip()]
                elif kind == 'dict':
                    value = json.loads(value)
                    json.dumps(value, allow_nan=False)
            self.draft.set_value(key, value)
        self.draft.policy['permissions'] = [name for name, control in self.permissions.items() if self._checked(control)]
        self.draft.policy['displays'] = [identity for identity, control in self.display_checks.items() if self._checked(control)]

    def _perform(self, action):
        try:
            if action in ('manage', 'apply'):
                self._read_policy()
            self.draft.perform(action, consent=self._checked(self.consent), identity=self._consent_identity)
            self.consent.setState_(AppKit.NSControlStateValueOff)
            self._consent_identity = None
            self.feedback.setStringValue_(tr('Saved locally. The revision becomes active only after acknowledgement.'))
            self.refresh()
        except (ValueError, OSError) as exc:
            self.feedback.setStringValue_(tr(str(exc)))

    def refresh(self):
        try:
            self.draft.refresh()
            self._refresh_choices(self.peers, [(None, tr('Choose a paired computer')), *self.draft.peer_choices()])
            if self.draft.policy is not None:
                self._refresh_choices(self.target_peer, self.draft.target_peers())
                self._routes()
            self.status.setStringValue_(tr(self.draft.status()))
            child, offer, peer = self.draft.child(), self.draft.offer(), self.draft.peer()
            full = self.draft.view.get('role') == 'full'
            self.actions['manage'].setEnabled_(bool(full and peer and not child and not offer and peer.get('online')))
            if 'accept' in self.actions:
                self.actions['accept'].setEnabled_(bool(full and offer))
            self.actions['apply'].setEnabled_(bool(child and child.get('status') == 'active'))
            self.actions['release'].setEnabled_(bool(child))
        except (ValueError, OSError) as exc:
            self.feedback.setStringValue_(tr(str(exc)))
