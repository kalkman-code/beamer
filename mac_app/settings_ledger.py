"""Native settings rows, with single controls inline and richer bodies in disclosures."""

from __future__ import annotations

import re
import weakref

import theme
import tokens
from core import effects
from core import feature_flags
from core.i18n import N_, tr, trn
from core.feature_panels import (PANELS, SETTING_ROWS, available_panels,
                                 is_repeated_row_label)
import AppKit
import objc
import feature_previews
import widgets
from row_controls import detach, logical_controls
from core.row_descriptions import (OPTION_PILL_SIZE, SETTINGS_CHEVRON_GAP, SETTINGS_CHEVRON_WIDTH,
                                   STATE_PILL_SIZE, SETTINGS_ROW_HEIGHT, description_for)

# A card header's side inset: the same 16 points as the body under it (`_attached`, widgets.Module).
HEADER_INSET = tokens.CARD_PADDING


FEATURE_PANELS = (
    ("crossing", "crossing-overview"), ("crossing-profile", "crossing-profile"),
    ("crossing-ways", "crossing-ways"), ("local-displays", "own-screens"),
    ("vm-display", "vm-display"), ("desktop-actions", "desktop-actions"),
    ("desktop-shortcuts", "desktop-shortcuts"), ("desktop-permissions", "desktop-permissions"),
    ("return-home", "return-home"),
    ("mouse-shortcuts", "mouse-shortcuts"), ("crossing-guard", "drag-protection"),
    ("edge-resistance", "edge-resistance"), ("fullscreen-hold", "fullscreen-hold"),
    ("shortcut", "keyboard-shortcut"), ("home-shortcut", "home-shortcut"),
    ("input-mode", "input-mode"), ("input-sources", "input-sources"),
    ("key-routes", "key-routes"), ("key-source", "key-source"),
    ("modifiers", "modifiers"), ("local-keys", "ignored-inputs"),
    ("pointer-feel", "pointer-speed"), ("idle-pointer", "idle-pointer"),
    ("media-keys", "media-keys"), ("beam", "beam"),
    ("beam-library", "beam-library"), ("beam-draft", "beam-draft"),
)

FEATURE_SCOPES = {
    "crossing": N_("Selected computer"),
    "crossing-ways": N_("Selected computer"),
    "crossing-profile": N_("Shared desk and local crossing ways"),
    "key-routes": N_("This keyboard"),
    "pointer-feel": N_("This screen"),
}

_CROSSING_KEYS = frozenset({
    "crossing", "crossing-profile", "crossing-ways", "local-displays", "vm-display",
    "desktop-actions", "desktop-shortcuts", "desktop-permissions", "return-home",
    "mouse-shortcuts", "crossing-guard", "edge-resistance",
    "shortcut", "home-shortcut",
})

ROW_STYLE_PAGES = frozenset({"app", "features", "transfers", "crossing"})
# Row style C.
ROOMY_ROW_HEIGHT = SETTINGS_ROW_HEIGHT
PILL_SIZE = OPTION_PILL_SIZE

CAPABILITIES = {
    "features": tuple((key, PANELS[panel][0], PANELS[panel][1], FEATURE_SCOPES.get(key, N_("This computer")),
                       PANELS[panel][2], key) for key, panel in FEATURE_PANELS if key not in _CROSSING_KEYS),
    "crossing": tuple((key, PANELS[panel][0], PANELS[panel][1], FEATURE_SCOPES.get(key, N_("This computer")),
                       PANELS[panel][2], key) for key, panel in FEATURE_PANELS if key in _CROSSING_KEYS),
    "mobile": (
        ("phone-connection", N_("Phone connection"), N_("Connect"), N_("Phone and computers"),
         N_("Pair a phone and inspect the selected computer’s phone capabilities."), "phone-connection"),
        ("phone-zone", N_("Phone zone"), N_("Place"), N_("This Mac’s screen"),
         N_("Drag files onto a strip at the edge of your screen to send them to your phone."), "phone-zone"),
        ("desktop-shortcuts", N_("Desktop shortcuts"), N_("Shortcut"), N_("This Mac’s keys"),
         N_("Key combinations Pocket can show as a Desktop shortcuts block."), "desktop-shortcuts"),
    ),
    "transfers": (
        ("clipboard", N_("Clipboard"), N_("Share"), N_("This Mac only"),
         N_("Set send and receive privacy rules and inspect transfer status."), "clipboard"),
        ("sending", SETTING_ROWS["file-sending"]["title"], N_("Send"), N_("This Mac to a computer"),
         N_("Choose a destination and send files or folders."), "sending"),
        ("receiving", SETTING_ROWS["file-receiving"]["title"], N_("Receive"), N_("This Mac"),
         N_("Choose whether to accept offers, the destination and size limit."), "receiving"),
        ("pinned-portal", N_("Pinned portal"), N_("Advanced"), N_("This Mac’s screen"),
         N_("Choose which screen edge offers files to a paired computer."), "pinned-portal"),
    ),
    "app": (
        ("appearance", N_("Appearance"), N_("Read"), N_("This window"),
         N_("Choose the palette and language used by this window."), "appearance"),
        ("startup", N_("Startup and window"), N_("Start"), N_("This Mac"),
         N_("Set login behaviour and where Beamer appears."), "startup"),
        ("updates", N_("Updates"), N_("Maintain"), N_("This Mac"),
         N_("Choose whether Beamer checks for updates."), "updates"),
        ("support", N_("Support"), N_("Help"), N_("This Mac"),
         N_("Preview and save a support report when you need help."), "support"),
    ),
}


WAY_NAMES = {"shortcut": N_("Shortcut"), "edge": N_("Edge"), "part": N_("Part of the edge"),
             "corner": N_("Corner"), "notch": N_("Notch")}
# Above the 490 width preferences inside the mounted modules (the atlas legend's, for one) and
# below the 500 that would let content resize the window, as the page column itself is.
HOLD = 499


def state_is_active(state):
    value = state.casefold().strip()
    inactive = (tr("Off").casefold(), tr("Unavailable").casefold(),
                tr("Not applicable").casefold(), tr("Not paired").casefold(),
                tr("Not connected").casefold(), tr("Not shared").casefold(),
                tr("Not allowed").casefold(), tr("No ").casefold())
    if any(re.search(r"(?<!\w)" + re.escape(token.strip()) + r"(?!\w)", value)
           for token in inactive):
        return False
    active = (tr("On"), tr("on"), tr("Ready"), tr("ready"), tr("Paired"), tr("paired"),
              tr("Available"), tr("available"), tr("Enabled"), tr("enabled"), tr("Active"),
              tr("active"), tr("Sending"), tr("sending"), tr("Receiving"), tr("receiving"),
              tr("Shared"), tr("shared"), tr("allowed"), tr("Connected"), tr("connected"))
    if re.match(r"^0(?:\b|[.,])", value):
        return False
    return any(re.search(r"(?<!\w)" + re.escape(token.casefold()) + r"(?!\w)", value)
               for token in active)


class _CapabilityHeader(widgets._LayoutPressable):
    def isAccessibilityElement(self):
        return bool(getattr(self, "enabled", True))

    def layout(self):
        owner = self.row_ref() if hasattr(self, "row_ref") else None
        if owner is not None:
            owner.reflow(self.bounds().size.width)
        objc.super(_CapabilityHeader, self).layout()


class CapabilityRow:
    """A keyboard-accessible settings section row: title and summary, the state, an optional
    switch for the feature's own on/off, and a chevron. Opened, it reads as the top of one card
    with its body, so its rule goes."""

    def __init__(self, title, summary, callback, key, roomy=True, toggle=None, scope=None,
                 always_open=False, stack_reading_when_narrow=False, show_state=True):
        import widgets

        self.view = widgets.pressable(callback, fill="panel" if always_open else "ground",
                                      cls=_CapabilityHeader)
        self.view.row_ref = weakref.ref(self)
        self.view.setAccessibilityElement_(True)
        self.expanded = bool(always_open)
        self.roomy = roomy
        self.always_open = bool(always_open)
        self.stack_reading_when_narrow = bool(stack_reading_when_narrow)
        self.show_state = bool(show_state)
        if self.always_open:
            self.view.enabled = False
            self.view.setAccessibilityElement_(False)
            self.view.setAccessibilityRole_(AppKit.NSAccessibilityGroupRole)
        self.scope = scope
        layout = widgets.stack(vertical=False, spacing=8)
        layout.setDetachesHiddenViews_(True)
        content = widgets.stack(spacing=3)
        self.title = widgets.Label(title, theme.TYPE["body"], 700 if always_open else 600)
        self.summary = widgets.Label(tr(description_for(key, summary)), theme.TYPE["small"], ink="ink_2", wrap=True)
        self.scope_label = widgets.eyebrow(tr(scope)) if scope else None
        if self.scope_label is not None:
            widgets.hug(self.scope_label, AppKit.NSLayoutPriorityRequired)
            widgets.squeeze(self.scope_label, AppKit.NSLayoutPriorityRequired)
        # An open card's heading is one row like any other: title and summary as one block, then
        # whose setting it is and its control, all centred on that block. Pinned to the title
        # line instead, the scope word sat above the control beside it and read as off centre
        # The scope word sat above the control beside it and looked off centre.
        self.disclosure = _DisclosureIndicator.alloc().init()
        self.disclosure_slot = widgets.size(widgets.box(), SETTINGS_CHEVRON_WIDTH, SETTINGS_CHEVRON_WIDTH)
        self.disclosure_slot.addSubview_(self.disclosure)
        self.disclosure.centerXAnchor().constraintEqualToAnchor_(self.disclosure_slot.centerXAnchor()).setActive_(True)
        self.disclosure.centerYAnchor().constraintEqualToAnchor_(self.disclosure_slot.centerYAnchor()).setActive_(True)
        self.disclosure_slot.setHidden_(self.always_open)
        caption = widgets.stack(False, spacing=SETTINGS_CHEVRON_GAP)
        caption.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        caption.addArrangedSubview_(widgets.hug(self.title.view, AppKit.NSLayoutPriorityRequired))
        caption.addArrangedSubview_(self.disclosure_slot)
        caption.addArrangedSubview_(widgets.hug(widgets.box(), 1))
        widgets.add(content, caption)
        if self.always_open:
            self.title.view.widthAnchor().constraintGreaterThanOrEqualToConstant_(60).setActive_(True)
        widgets.add(content, self.summary.view)
        widgets.hug(content, AppKit.NSLayoutPriorityDefaultLow)
        widgets.squeeze(content, AppKit.NSLayoutPriorityDefaultLow)
        self.state = widgets.Label("", theme.TYPE["small"], ink="ink_2",
                                   align=AppKit.NSTextAlignmentCenter)
        widgets.squeeze(self.state.view, AppKit.NSLayoutPriorityRequired)
        widgets.hug(self.state.view, AppKit.NSLayoutPriorityDefaultHigh)
        self.state_well = widgets.box()
        pill_line = widgets.stack(vertical=False, spacing=10)
        pill_line.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        pill_line.addArrangedSubview_(self.state.view)
        self.state_well.addSubview_(pill_line)
        self.pill_line = pill_line
        widgets.pin(pill_line, self.state_well, (5, 10, 5, 10))
        self.state_well.widthAnchor().constraintEqualToConstant_(STATE_PILL_SIZE[0]).setActive_(True)
        self.state_well.heightAnchor().constraintEqualToConstant_(STATE_PILL_SIZE[1]).setActive_(True)
        widgets.hug(self.state_well, AppKit.NSLayoutPriorityRequired)
        widgets.squeeze(self.state_well, AppKit.NSLayoutPriorityRequired)
        self.content = content
        self.layout = layout
        self.toggle = toggle
        self.inline_control = None
        self.reading = widgets.stack(vertical=False, spacing=8)
        self.reading.setDetachesHiddenViews_(True)
        self.reading.addArrangedSubview_(content)
        self.reading.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.header = self.reading if self.always_open else None
        if self.scope_label is not None:
            self.reading.addArrangedSubview_(self.scope_label)
        if toggle is not None:
            self.reading.addArrangedSubview_(toggle.view)
        self.reading.addArrangedSubview_(self.state_well)
        layout.addArrangedSubview_(self.reading)
        if self.always_open:
            layout.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
            layout.setAlignment_(AppKit.NSLayoutAttributeLeading)
        self.reading_fill = content.widthAnchor().constraintEqualToAnchor_(self.reading.widthAnchor())
        self.reading.widthAnchor().constraintEqualToAnchor_(layout.widthAnchor()).setActive_(True)
        if self.always_open:
            self.state_well.setHidden_(True)
            self.disclosure.setHidden_(True)
        self.view.addSubview_(layout)
        widgets.pin(layout, self.view, (HEADER_INSET,) * 4)
        self.disclosure.widthAnchor().constraintEqualToConstant_(12).setActive_(True)
        self.disclosure.heightAnchor().constraintEqualToConstant_(12).setActive_(True)
        self.rule = widgets.box("rule")
        self.view.addSubview_(self.rule)
        self._minimum_height = self.view.heightAnchor().constraintGreaterThanOrEqualToConstant_(
            54 if self.always_open else ROOMY_ROW_HEIGHT)
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.rule.heightAnchor().constraintEqualToConstant_(1),
            self.rule.leadingAnchor().constraintEqualToAnchor_(self.view.leadingAnchor()),
            self.rule.trailingAnchor().constraintEqualToAnchor_(self.view.trailingAnchor()),
            self.rule.bottomAnchor().constraintEqualToAnchor_(self.view.bottomAnchor()),
            self._minimum_height,
        ])
        if roomy and not self.always_open:
            preferred_height = self.view.heightAnchor().constraintEqualToConstant_(ROOMY_ROW_HEIGHT)
            preferred_height.setPriority_(AppKit.NSLayoutPriorityDefaultLow)
            preferred_height.setActive_(True)

    def reflow(self, width):
        control = self.inline_control
        if control is None or control is self.toggle:
            return
        width = widgets.available_column_width(self.view, width)
        toggle = self.toggle.view if self.toggle is not None else None
        # Short explanations need no reserved 300pt track; long ones keep that reading width.
        # An open card's line holds its title and scope too, so stacking it moves the whole
        # heading: its text wraps down to 220 pt beside the control first.
        caption_width = self.title.view.intrinsicContentSize().width
        if not self.disclosure_slot.isHidden():
            caption_width += SETTINGS_CHEVRON_GAP + SETTINGS_CHEVRON_WIDTH
        reading_width = max(caption_width, min(220 if self.always_open else 300,
                                              self.summary.view.attributedStringValue().size().width))
        stacked = ((self.stack_reading_when_narrow and 0 < width < 760)
                   or (control != toggle and width > 0
                       and width - 24 < reading_width + control.fittingSize().width + 8))
        if getattr(self, "balanced", False):
            # The control sits inside a fixed state pill beside the scope label. Measuring
            # only the button undercounts this track and can widen the scroll document.
            scope_width = (self.scope_label.fittingSize().width
                           if self.scope_label is not None and not self.scope_label.isHidden() else 0)
            required = reading_width + self.state_well.fittingSize().width + 8
            if scope_width:
                required += scope_width + 8
            stacked = stacked or 0 < width < required + 2 * HEADER_INSET
        orientation = (AppKit.NSUserInterfaceLayoutOrientationVertical if stacked
                       else AppKit.NSUserInterfaceLayoutOrientationHorizontal)
        if self.reading.orientation() == orientation:
            return
        self.reading_fill.setActive_(False)
        self.reading.setOrientation_(orientation)
        self.reading.setAlignment_(AppKit.NSLayoutAttributeLeading if stacked
                                   else AppKit.NSLayoutAttributeCenterY)
        self.reading_fill.setActive_(stacked)

    def set_narrow(self, narrow):
        if self.scope_label is not None:
            self.scope_label.setHidden_((narrow and not self.always_open)
                                        or getattr(self, "module_scope", False))
        stacked = narrow and self.inline_control is None and (not self.always_open or getattr(self, "balanced", False))
        self.reading.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical if stacked
                                     else AppKit.NSUserInterfaceLayoutOrientationHorizontal)
        self.reading.setAlignment_(AppKit.NSLayoutAttributeLeading if stacked
                                  else AppKit.NSLayoutAttributeCenterY)
        self.reading_fill.setActive_(stacked)

    def set_style(self, style):
        import widgets

        selected = style == "primary" or self.always_open
        widgets.paint(self.view, "panel" if selected else "ground")
        self.title.set(weight=700 if selected else 600)
        self._update_accessibility()

    def set_state(self, state):
        import widgets

        self.state.set(state)
        self.state.view.setToolTip_(state)
        if not self.show_state:
            self.state.view.setHidden_(True)
            self.state_well.setHidden_(True)
            self._update_accessibility()
            return
        if self.always_open:
            balanced = getattr(self, "balanced", False)
            self.state.view.setHidden_(not balanced or self.inline_control is not None)
            self.state_well.setHidden_(not balanced)
            self._update_accessibility()
            return
        active = state_is_active(state)
        self.state.set(ink="signal" if active else "ink_2")
        # The card's own switch already says On or Off; the pill stays for anything it adds.
        spoken = self.inline_control is not None or (self.toggle is not None and state in (tr("On"), tr("Off")))
        if self.roomy:
            self.state.view.setHidden_(spoken)
            widgets.paint(self.state_well)
        self.state_well.setHidden_(spoken and not getattr(self, "balanced", False))
        self._update_accessibility()

    def set_expanded(self, expanded):
        self.expanded = bool(expanded)
        self.disclosure.expanded = self.expanded
        self.disclosure.setNeedsDisplay_(True)
        self.rule.setHidden_(self.expanded)
        self._update_accessibility()

    def _update_accessibility(self):
        if self.inline_control is not None or self.always_open:
            self.view.setAccessibilityValue_("")
            return
        words = tr("Expanded") if self.expanded else tr("Collapsed")
        state = self.state.text
        self.view.setAccessibilityValue_("" if self.inline_control is not None else words + (" · " + state if state else ""))

    def mount_inline(self, control, replaces_toggle=False):
        self.inline_control = control
        self._minimum_height.setConstant_(54 if self.always_open and control is None
                                         and not getattr(self, "balanced", False) else ROOMY_ROW_HEIGHT)
        self.state_well.setHidden_(not self.show_state or control is not None)
        self.disclosure.setHidden_(control is not None)
        self.disclosure_slot.setHidden_(control is not None or self.always_open)
        interactive = control is None and not self.always_open
        self.view.enabled = interactive
        self.view.setAccessibilityElement_(interactive)
        self.view.setAccessibilityRole_(AppKit.NSAccessibilityButtonRole if interactive
                                        else AppKit.NSAccessibilityGroupRole)
        if self.toggle is not None:
            detach(self.toggle.view)
            if getattr(self, "balanced", False):
                self.pill_line.addArrangedSubview_(self.toggle.view)
            else:
                self.reading.insertArrangedSubview_atIndex_(self.toggle.view,
                    list(self.reading.arrangedSubviews()).index(self.state_well))
            self.toggle.view.setHidden_(replaces_toggle)
        if control is not None:
            if getattr(self, "balanced", False):
                self.pill_line.addArrangedSubview_(control)
                self.state_well.setHidden_(not self.show_state)
                self.state.view.setHidden_(True)
            else:
                self.reading.addArrangedSubview_(control)
            self.set_expanded(False)
        self._update_accessibility()

    def set_balanced(self):
        self.balanced = True
        self.content.setSpacing_(8)
        self._minimum_height.setConstant_(ROOMY_ROW_HEIGHT)
        self.state_well.setHidden_(not self.show_state)
        self.state.view.setHidden_(not self.show_state or self.inline_control is not None)
        control = self.inline_control
        if control is not None:
            replaces_toggle = self.toggle is not None and self.toggle.view.isHidden()
            detach(control)
            self.mount_inline(control, replaces_toggle=replaces_toggle)
        if self.toggle is not None:
            detach(self.toggle.view)
            self.pill_line.addArrangedSubview_(self.toggle.view)
        self.set_narrow(self.view.bounds().size.width < 600)


class _CapabilityToggle:
    """The on/off a row carries on its card. It presses the module's own switch, so the card and
    the opened controls share one handler and cannot disagree."""

    def __init__(self, title, find):
        import widgets

        self.find = find
        self.switch = widgets.Switch(title, on_change=self._pressed)
        self.switch.words.view.setHidden_(True)
        self.view = self.switch.view
        widgets.hug(self.view)

    def _pressed(self, _value):
        target = self.find()
        if target is not None:
            target._toggle()
        self.sync()

    def sync(self):
        target = self.find()
        self.view.setHidden_(target is None)
        if target is not None:
            # The card carries the switch, so the opened body does not offer the same one again.
            if getattr(target, "view", None) is not None:
                target.view.setHidden_(True)
            self.switch.value = target.value
            self.switch.set_enabled(target.enabled)


class _CapabilitySectionStack(AppKit.NSStackView):
    pass


def _attached(content, picture=None):
    """The body of a fold-out: the row's width, the row's panel, whatever the content's own
    maximum width. A Module already pads itself; anything else is given the row's 16 points."""
    import widgets

    inset = 0 if widgets.is_card(content) else tokens.CARD_PADDING
    body = widgets.box("panel")
    inner = widgets.stack(spacing=0)
    body.addSubview_(inner)
    # The body takes the row's width whatever the content's own maximum; the content fills
    # it only as far as that maximum lets it.
    fill = body.trailingAnchor().constraintEqualToAnchor_constant_(inner.trailingAnchor(), inset)
    fill.setPriority_(AppKit.NSLayoutPriorityDragThatCannotResizeWindow)
    AppKit.NSLayoutConstraint.activateConstraints_([
        inner.topAnchor().constraintEqualToAnchor_constant_(body.topAnchor(), inset),
        inner.leadingAnchor().constraintEqualToAnchor_constant_(body.leadingAnchor(), inset),
        body.bottomAnchor().constraintEqualToAnchor_constant_(inner.bottomAnchor(), inset),
        body.trailingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(inner.trailingAnchor(), inset),
        fill,
    ])
    if picture is not None:
        holder = widgets.box()
        holder.addSubview_(picture)
        # The picture sits 16 points inside the row whatever the body's own inset, so every
        # section's picture lines up; it once took both and sat 32 points in.
        side = 16 - inset
        widgets.pin(picture, holder, (side, side, 4, side))
        widgets.add(inner, holder)
        # Held to the body, not to content whose capped note had narrowed the whole column.
        reach = holder.widthAnchor().constraintEqualToAnchor_constant_(body.widthAnchor(), -2 * inset)
        reach.setPriority_(HOLD)
        reach.setActive_(True)
    widgets.add(inner, content)
    return body


def _first_words(view, depth=0):
    """The first heading, excluding labels that belong to a settings control."""
    metadata = widgets.view_metadata(view)
    if metadata.get("field_owner") is not None or metadata.get("property_owner") is not None:
        return None
    if isinstance(view, AppKit.NSTextField):
        return view if str(view.stringValue()) else None
    if depth > 5:
        return None
    for child in view.subviews():
        if child.isHidden():
            continue
        found = _first_words(child, depth + 1)
        if found is not None:
            return found
    return None


def _hide_repeated_row_labels(root, title, description):
    pending = [root]
    while pending:
        view = pending.pop()
        if isinstance(view, AppKit.NSTextField) and not view.isEditable():
            text = str(view.stringValue())
            if is_repeated_row_label(text, title, description):
                view.setHidden_(True)
        pending.extend(view.subviews())


def prepare_capability_content(content, key, title, summary, scope, always_open):
    if always_open and content.wantsLayer() and content.layer().backgroundColor() is not None:
        widgets.paint(content, "panel", radius=0)
        widgets.embed_card(content)
    heading = _first_words(content)
    if heading is not None and str(heading.stringValue()).rstrip(".").casefold() in {
            tr(title).rstrip(".").casefold(), tr(scope).rstrip(".").casefold() if scope else ""}:
        heading.setHidden_(True)
    _hide_repeated_row_labels(content, tr(title), tr(description_for(key, summary)))


class CapabilitySection:
    """Keep a sole control on its row; fold richer or informational bodies beneath it."""

    def __init__(self, title, summary, key, content, state, on_toggle=None,
                 initially_expanded=False, roomy=True, toggle=None, identifier="design-capability-",
                 attached=False, scope=None, always_open=False, stack_reading_when_narrow=False,
                 show_state=True):
        import widgets

        self.state = state
        self.key = key
        self.scope = scope
        self.always_open = bool(always_open)
        self.inline_control = None
        self._inline_origin = None
        self._inline_notes = []
        self._inline_cap = None
        self.attached = attached
        self.view = _CapabilitySectionStack.alloc().init()
        self.view.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.view.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
        self.view.setAlignment_(AppKit.NSLayoutAttributeLeading)
        self.view.setSpacing_(0)
        self.view.setDetachesHiddenViews_(True)
        self.content = content
        prepare_capability_content(content, key, title, summary, scope, self.always_open)
        self.body = _attached(content, feature_previews.picture(key)) if attached else content
        if self.always_open and not attached:
            self.body = widgets.stack(spacing=0)
            self.body.setEdgeInsets_((0, tokens.CARD_PADDING, 0, tokens.CARD_PADDING))
            widgets.add(self.body, content)
        self.closing_rule = widgets.box("rule")
        self.closing_rule.heightAnchor().constraintEqualToConstant_(1).setActive_(True)
        self.row = CapabilityRow(tr(title), tr(summary), on_toggle or self.toggle, key,
                                 roomy=roomy, toggle=toggle, scope=scope, always_open=self.always_open,
                                 stack_reading_when_narrow=stack_reading_when_narrow,
                                 show_state=show_state)
        self.row.view.setIdentifier_(identifier + key)
        self.row.view.setAccessibilityLabel_(tr(title))
        self.row.view.setAccessibilityHelp_(tr(summary))
        widgets.add(self.view, self.row.view)
        widgets.add(self.view, self.body)
        if self.body != self.content:
            # A capped note can win an optional stack fill after resizing; the attached panel
            # still owns the title's width while its content keeps its own reading measure.
            self.body.widthAnchor().constraintEqualToAnchor_(self.row.view.widthAnchor()).setActive_(True)
        widgets.add(self.view, self.closing_rule)
        self.view.owner = self
        if self.row.toggle is not None:
            self.row.toggle.sync()
        self.set_open(True if self.always_open else bool(initially_expanded))
        self.refresh()

    def set_open(self, opened):
        import motion

        self._refresh_inline()
        opened = bool((self.always_open or opened) and self.inline_control is None)
        # Attached folds own the wrapper; only the module's owner controls its availability.
        opened = opened and not self._owner_hidden()
        if opened and self.body == self.content:
            self.content.setHidden_(False)
        # The fold slides open and shut like the Windows rows; `is_open` follows where it is
        # going, so a click during the slide reverses it instead of repeating the last one.
        motion.set_hidden(self.body, not opened and self.body != self.inline_control)
        self.closing_rule.setHidden_(not (opened and self.attached))
        self.row.set_expanded(opened)
        self.row.set_style("primary" if opened else "plain")
        self.row.rule.setHidden_(opened and self.attached)

    def _owner_hidden(self):
        import motion

        return self.body != self.content and motion.heading_hidden(self.content)

    @property
    def is_open(self):
        import motion

        return self.inline_control is None and not motion.heading_hidden(self.body)

    def toggle(self):
        self.set_open(not self.is_open)

    def collapse(self):
        self.set_open(False)

    def refresh(self):
        if self.always_open:
            self.set_open(True)
        else:
            self._refresh_inline()
        target = self.row.toggle.find() if self.row.toggle is not None else None
        if self.row.toggle is not None and (target is None or self.inline_control != target.view):
            self.row.toggle.sync()
            if self._owner_hidden():
                self.row.toggle.view.setHidden_(True)
        self.row.set_state(self.state())

    def control_views(self):
        controls = logical_controls(self.content)
        if self.inline_control is not None:
            parent, marker, _constraints, _labels = self._inline_origin
            controls = [control for control in controls if control != self.inline_control]
            bare = self.inline_control == self.content
            shown = (not self.inline_control.isHidden()
                     and self._origin_retained(parent, marker, bare=bare))
            while not bare and parent is not None and parent != self.content:
                shown = shown and not parent.isHidden()
                parent = parent.superview()
            if shown and self.inline_control not in controls:
                controls.append(self.inline_control)
        return controls

    def _origin_retained(self, parent, marker, bare=False):
        if marker.superview() != parent:
            return False
        root = self.view if bare else self.content
        while parent is not None and parent != root:
            parent = parent.superview()
        return parent == root

    @staticmethod
    def _leave_origin(view):
        import widgets

        parent = view.superview()
        arranged = list(parent.arrangedSubviews()) if isinstance(parent, AppKit.NSStackView) else []
        index = arranged.index(view) if view in arranged else None
        # Clearing the source stack must retire an extracted control as well as ordinary children.
        marker = widgets.box()
        marker.setHidden_(True)
        detach(view)
        if index is None:
            parent.addSubview_(marker)
        else:
            parent.insertArrangedSubview_atIndex_(marker, index)
        return parent, marker

    def _restore_origin(self, view, parent, marker, constraints, bare=False):
        retained = self._origin_retained(parent, marker, bare=bare)
        detach(view)
        if retained:
            arranged = list(parent.arrangedSubviews()) if isinstance(parent, AppKit.NSStackView) else []
            if marker in arranged:
                parent.insertArrangedSubview_atIndex_(view, arranged.index(marker))
            else:
                parent.addSubview_(view)
            AppKit.NSLayoutConstraint.activateConstraints_(constraints)
        detach(marker)
        return retained

    def _restore_inline(self):
        if self.inline_control is None:
            return
        if self._inline_cap is not None:
            self._inline_cap.setActive_(False)
            self._inline_cap = None
        control = self.inline_control
        parent, marker, constraints, labels = self._inline_origin
        if self._restore_origin(control, parent, marker, constraints, bare=control == self.content):
            for label in labels:
                label.setHidden_(False)
            if getattr(control, "field_owner", None) is not None:
                control.field_owner.arrange(control.bounds().size.width)
        for note, holder, note_marker, note_constraints in reversed(self._inline_notes):
            self._restore_origin(note, holder, note_marker, note_constraints)
        self._inline_notes = []
        self.inline_control = None
        self._inline_origin = None
        self.row.mount_inline(None)

    def _refresh_inline(self):
        if self._owner_hidden():
            self._restore_inline()
            return
        controls = self.control_views()
        candidate = controls[0] if len(controls) == 1 else None
        if candidate is not None:
            import widgets
            # isinstance first: owner is a class default only on _ResponsiveView, and a miss on
            # any other AppKit view costs a full PyObjC method search every refresh.
            field = candidate.owner if isinstance(candidate, widgets._ResponsiveView) else None
            if isinstance(field, widgets.FieldRow) and hasattr(field, "value_pill"):
                candidate = None
            if (isinstance(candidate, widgets._RulerView)
                    or isinstance(candidate, widgets._ControlBox) and candidate.segmented_owner is not None
                    or isinstance(field, widgets.FieldRow) and field.summary_editor is not None):
                candidate = None
            if isinstance(candidate, AppKit.NSControl):
                intrinsic = candidate.intrinsicContentSize()
                if intrinsic.width > STATE_PILL_SIZE[0] - 20 or intrinsic.height > STATE_PILL_SIZE[1] - 10:
                    candidate = None
            if (isinstance(field, widgets.FieldRow)
                    and (field.selector is not None
                         or self.always_open and field.compact)):
                # A multi-choice field needs its page width. The card's status slot is only a
                # compact value, so extracting the whole FieldRow there crushes its choices.
                # Compact fields in open cards keep their own label and help in the body column.
                candidate = None
        target = self.row.toggle.find() if self.row.toggle is not None else None
        if not controls and target is not None:
            candidate = target.view
        if candidate == self.inline_control:
            retained_notes = []
            for note, holder, marker, constraints in self._inline_notes:
                if self._origin_retained(holder, marker):
                    retained_notes.append((note, holder, marker, constraints))
                else:
                    detach(note)
                    detach(marker)
            self._inline_notes = retained_notes
            if candidate is not None:
                self._mount_inline_notes()
            return
        self._restore_inline()
        if candidate is None:
            return
        parent = candidate.superview()
        if parent is None:
            return
        constraints = []
        ancestor = parent
        while ancestor is not None:
            constraints.extend(constraint for constraint in ancestor.constraints()
                               if constraint.isActive() and (constraint.firstItem() == candidate
                                                            or constraint.secondItem() == candidate))
            if ancestor == self.content:
                break
            ancestor = ancestor.superview()
        AppKit.NSLayoutConstraint.deactivateConstraints_(constraints)
        labels = []
        owner = getattr(getattr(candidate, "callback", None), "__self__", None)
        words = getattr(owner, "words", None)
        names_row = target is None or candidate == target.view or (words is not None and words.text == self.row.title.text)
        if names_row and words is not None and not words.view.isHidden():
            candidate.setToolTip_(words.text)
            labels.append(words.view)
            words.view.setHidden_(True)
        def quiet(view):
            if (isinstance(view, AppKit.NSTextField) and not view.isEditable()
                    and not view.isHidden() and str(view.stringValue()) == self.row.title.text):
                labels.append(view)
                view.setHidden_(True)
            for child in view.subviews():
                quiet(child)
        quiet(candidate)
        parent, marker = self._leave_origin(candidate)
        self._inline_origin = (parent, marker, constraints, labels)
        candidate.setHidden_(False)
        self.inline_control = candidate
        self._compact_inline_option(candidate)
        self.row.mount_inline(candidate, replaces_toggle=target is not None and candidate == target.view)
        self._mount_inline_notes()
        self.body.setHidden_(self.body != candidate)
        self.closing_rule.setHidden_(True)
        self.row.set_style("plain")
        self.row.rule.setHidden_(False)

    def _compact_inline_option(self, view):
        import widgets
        from inline_choice import InlineChoice
        from feature_details import _DisclosureStack

        if isinstance(view, widgets._ResponsiveView) and isinstance(view.owner, widgets.FieldRow):
            view.owner.arrange(view.bounds().size.width)
            view = view.owner.control
        # Segmented controls size their columns from the FieldRow's available width. A pill cap
        # turns a three-choice control into a narrow vertical stack when the row is extracted.
        if isinstance(view, InlineChoice):
            widgets.hug(view, AppKit.NSLayoutPriorityDefaultHigh)
            self._inline_cap = view.widthAnchor().constraintEqualToConstant_(PILL_SIZE[0])
            self._inline_cap.setPriority_(AppKit.NSLayoutPriorityDefaultHigh - 1)
            self._inline_cap.setActive_(True)
        elif isinstance(view, _DisclosureStack):
            view.setAlignment_(AppKit.NSLayoutAttributeTrailing)
            widgets.hug(view, AppKit.NSLayoutPriorityDefaultHigh)

    def _mount_inline_notes(self):
        import widgets

        def notes(view, first=False):
            if (not first and view.isHidden()
                    and not objc.getAssociatedObject(view, widgets.EMPTY_NOTE_KEY)):
                return
            if isinstance(view, AppKit.NSTextField):
                font = view.font()
                if (not view.isEditable() and font is not None and font.pointSize() <= theme.TYPE["note"]
                        and str(view.stringValue()) not in (self.row.title.text, self.row.summary.text)):
                    yield view
                return
            for child in view.subviews():
                yield from notes(child)

        for note in list(notes(self.content, True)):
            holder = note.superview()
            constraints = [constraint for constraint in holder.constraints()
                           if constraint.isActive() and (constraint.firstItem() == note or constraint.secondItem() == note)]
            AppKit.NSLayoutConstraint.deactivateConstraints_(constraints)
            holder, marker = self._leave_origin(note)
            self._inline_notes.append((note, holder, marker, constraints))
            widgets.add(self.row.content, note)


class _DisclosureIndicator(AppKit.NSView):
    expanded = False

    def init(self):
        self = objc.super(_DisclosureIndicator, self).init()
        if self is not None:
            self.setTranslatesAutoresizingMaskIntoConstraints_(False)
            self.setAccessibilityElement_(False)
        return self

    def drawRect_(self, _rect):
        bounds = self.bounds()
        path = AppKit.NSBezierPath.bezierPath()
        path.setLineWidth_(1.6)
        path.setLineCapStyle_(AppKit.NSLineCapStyleRound)
        path.setLineJoinStyle_(AppKit.NSLineJoinStyleRound)
        if self.expanded:
            path.moveToPoint_((3, bounds.size.height * 0.35))
            path.lineToPoint_((bounds.size.width / 2, bounds.size.height * 0.65))
            path.lineToPoint_((bounds.size.width - 3, bounds.size.height * 0.35))
        else:
            path.moveToPoint_((bounds.size.width * 0.35, 3))
            path.lineToPoint_((bounds.size.width * 0.65, bounds.size.height / 2))
            path.lineToPoint_((bounds.size.width * 0.35, bounds.size.height - 3))
        theme.colour("ink_2").setStroke()
        path.stroke()


def hold(view):
    """Raises the fill widgets.add gave `view` so its content's preferences cannot narrow it."""
    import motion

    objc.getAssociatedObject(view, motion.STACK_FILL).setPriority_(HOLD)
    return view


# The module switch each row's card repeats, by attribute path on the window.
CARD_SWITCHES = {
    "local-displays": "own_screens_resistance_box",
    "return-home": "shake_switch",
    "crossing-guard": "dragging_box",
    "fullscreen-hold": "hold_box",
    "input-sources": "independent_sources_switch",
    "idle-pointer": "pointer_box",
    "beam": "beam_workbench.enabled",
    "receiving": "files_receive",
    "updates": "updates_switch",
}


class CapabilityLedger:
    """A page's rows, each with its controls folded out directly beneath it. One row is open at a
    time; none is ever laid beside the list, at any width."""

    def __init__(self, window, page, module_views, *, grouped_body=None):
        import widgets

        self.window = window
        self.page = page
        beam_actions_available = (feature_flags.BEAM_ENABLED
                                  and module_views.get("beam-library") is not None
                                  and module_views.get("beam-draft") is not None)
        unavailable = () if feature_flags.VM_DISPLAY_ENABLED and feature_flags.HEADLESS_ENABLED else ("vm-display",)
        self.capabilities = tuple(item for item in available_panels(
            CAPABILITIES[page], beam_actions_available=beam_actions_available,
            unavailable_keys=unavailable)
            if (not item[0].startswith("beam") or feature_flags.BEAM_ENABLED)
            and (item[0] not in ("desktop-actions", "desktop-permissions") or feature_flags.BEAM_ENABLED)
            and module_views.get(item[5]) is not None)
        self.module_views = module_views
        self.selected = None
        self.drawer_open = False
        self.rows = {}
        self.sections = {}
        self.extra_keys = frozenset()
        if page == "crossing":
            self.extra_keys = frozenset({"vm-display", "desktop-actions", "desktop-shortcuts",
                                         "desktop-permissions", "mouse-shortcuts"})
        self.showing_extras = False
        self._main_selection = None
        self._main_scroll = 0.0
        self.view = grouped_body if grouped_body is not None else widgets.stack(spacing=0)
        self.detail_host = self.view
        if grouped_body is not None:
            return
        self.view.setIdentifier_(page + ("-capability-deck" if page == "crossing" else "-capability-ledger"))
        identifier = "design-capability-" if page == "crossing" else page + "-capability-"
        for key, title, _group, _scope, summary, module_key in self.capabilities:
            toggle = self._card_toggle(key, title)
            section = CapabilitySection(title, summary, key, module_views[module_key],
                                        lambda key=key: self._state(key),
                                        on_toggle=lambda key=key: self.toggle(key),
                                        roomy=page in ROW_STYLE_PAGES, toggle=toggle,
                                        identifier=identifier, attached=True, scope=_scope,
                                        always_open=page in ("features", "transfers"))
            self.sections[key] = section
            self.rows[key] = section.row
            section.view.setHidden_(key in self.extra_keys)
            hold(widgets.add(self.view, section.view))
        self.refresh()

    def card_switch(self, key):
        path = CARD_SWITCHES.get(key)
        if path is None:
            return None
        target = self.window
        for name in path.split("."):
            target = getattr(target, name, None)
        return target

    def _card_toggle(self, key, title):
        if key not in CARD_SWITCHES:
            return None
        return _CapabilityToggle(tr(title), lambda: self.card_switch(key))

    def select(self, key, reveal=True):
        if key not in self.sections:
            raise ValueError(f"Unknown {self.page} capability: {key}")
        if self.selected is not None and self.selected != key:
            self.window._deactivate_capability(self.page, self.selected)
        if reveal and self.page in ("features", "crossing") and key == "desktop-shortcuts":
            self.window.shortcut_customiser.refresh()
        for section_key, section in self.sections.items():
            section.set_open(reveal and section_key == key)
        self.sections[key].refresh()
        self.selected = key
        self.drawer_open = bool(reveal)
        self.window.window.contentView().layoutSubtreeIfNeeded()
        self.window._reflow_nested_pairs()
        if reveal:
            self._reveal(key)

    def _reveal(self, key):
        """Bring the opened controls into view even when their header already fits."""
        scroll = self.view.enclosingScrollView()
        if scroll is None:
            return
        document = scroll.documentView()
        row = self.rows[key].view
        top = row.convertRect_toView_(row.bounds(), document).origin.y
        clip = scroll.contentView()
        visible = clip.bounds()
        section = self.sections[key].view
        rect = section.convertRect_toView_(section.bounds(), document)
        if top < visible.origin.y or rect.origin.y + rect.size.height > visible.origin.y + visible.size.height:
            clip.scrollToPoint_((0, max(0, top - 8)))
            scroll.reflectScrolledClipView_(clip)

    def toggle(self, key):
        if self.selected == key and self.drawer_open:
            self.window._deactivate_capability(self.page, key)
            self.selected = None
            self.drawer_open = False
            self.sections[key].set_open(False)
            self.window.window.makeFirstResponder_(self.rows[key].view)
            self.window.window.contentView().layoutSubtreeIfNeeded()
            self.window._reflow_nested_pairs()
            return
        self.select(key)

    def show_extras(self, enabled):
        if not self.extra_keys or bool(enabled) == self.showing_extras:
            return
        scroll = self.view.enclosingScrollView()
        if enabled:
            if scroll is not None:
                self._main_scroll = scroll.contentView().bounds().origin.y
            self._main_selection = self.selected if self.drawer_open else None
            self.collapse_all()
        self.showing_extras = bool(enabled)
        for key, section in self.sections.items():
            section.view.setHidden_((key in self.extra_keys) != self.showing_extras)
        if not enabled and self._main_selection is not None:
            self.select(self._main_selection)
        self.window.window.contentView().layoutSubtreeIfNeeded()
        if scroll is not None:
            point = (0, 0 if enabled else self._main_scroll)
            scroll.contentView().scrollToPoint_(point)
            scroll.reflectScrolledClipView_(scroll.contentView())

    def close_emptied(self):
        """Closes an open row whose module its owner has since hidden (a way turned off, another
        machine's ways in view), so a row is never left open and empty."""
        import motion

        for key, section in self.sections.items():
            if section.is_open and motion.heading(section.content):
                if self.selected == key:
                    self.window._deactivate_capability(self.page, key)
                    self.selected = None
                    self.drawer_open = False
                section.collapse()

    def collapse_all(self):
        if self.selected is not None:
            self.window._deactivate_capability(self.page, self.selected)
        self.selected = None
        self.drawer_open = False
        for section in self.sections.values():
            section.collapse()

    def _state(self, key):
        raw = self.window.settings_store.current()
        crossing = raw.get("crossing", {})
        methods = self.window._selected_ways().get("methods", []) if key in ("crossing", "crossing-ways", "shortcut") else []
        if self.page in ("features", "crossing"):
            from core import beam_source, key_routes, profiles
            from config import key_map_style
            from key_codes import key_title
            cfg = self.window.controller.cfg
            modifier_style = raw.get("key_map", key_map_style(cfg.key_map))
            assignments = len(raw.get("display_peers", {}).get("assignments", {}))
            actions = len(raw.get("virtual_desktops", {}).get("actions", []))
            sources = len({source for values in raw.get("key_route_sources", {}).values() for source in values})
            routes = len(raw.get("key_routes", []))
            choices, target = key_routes.media_choices(
                crossing.get("media_policy", SETTING_ROWS["media-keys"]["default"]),
                raw.get("media_route_mode", ""), raw.get("key_routes", {}),
                vars(self.window).get("_key_route_peer_names", {}))
            local_keys = len(raw.get("ignored_inputs", []))
            input_mode_control = getattr(self.window, "input_mode_select", None)
            input_mode = (dict(input_mode_control.choices).get(
                raw.get("input_mode", "mouse" if raw.get("mouse_only", False) else "both"),
                tr("Keyboard and mouse")) if input_mode_control is not None else tr("Keyboard and mouse"))
            states = {
                "crossing": (tr("On") + " · " + ", ".join(tr(WAY_NAMES.get(name, name)) for name in methods)) if methods else tr("Off"),
                "crossing-ways": (tr("On") + " · " + ", ".join(tr(WAY_NAMES.get(name, name)) for name in methods)) if methods else tr("Off"),
                "crossing-profile": tr("Shared") if profiles.same_ways_on(raw) else tr("Local"),
                "local-displays": tr("Resistance {state}").format(state=tr("on") if crossing.get("own_screens_resistance") else tr("off")),
                "vm-display": trn("{count} assignment", "{count} assignments", assignments).format(count=assignments),
                "desktop-actions": trn("{count} action", "{count} actions", actions).format(count=actions),
                "desktop-shortcuts": tr("Local keyboard shortcuts"),
                "desktop-permissions": tr("On") if raw.get("virtual_desktops", {}).get("accept_remote") else tr("Off"),
                "return-home": tr("On") if profiles.shake_on(raw) else tr("Off"),
                "mouse-shortcuts": tr("Back button {back} · forward button {forward}").format(
                    back=tr("on") if raw.get("mouse_back_home") else tr("off"),
                    forward=tr("on") if raw.get("mouse_forward_cycle") else tr("off")),
                "crossing-guard": tr("On") if crossing.get("block_while_dragging", True) else tr("Off"),
                "edge-resistance": (tr("On") if crossing.get("resistance_px", 120) > 0 else tr("Off")) + " · " + tr("{pixels} px resistance").format(pixels=crossing.get("resistance_px", 120)),
                "fullscreen-hold": tr("On") if crossing.get("hold_full_screen", True) else tr("Off"),
                "shortcut": tr("{state} · {key}").format(state=tr("On") if "shortcut" in methods else tr("Off"),
                    key=key_title(raw.get("trigger_key", cfg.trigger_key))),
                "input-mode": input_mode,
                "home-shortcut": self.window.home_chord._title(),
                "media-keys": dict(choices).get(target, tr("Unavailable computer")),
                "input-sources": tr("On") if raw.get("independent_sources") else tr("Off"),
                "key-source": trn("{count} source", "{count} sources", sources).format(count=sources),
                "modifiers": tr("Same shortcuts") if modifier_style == "semantic" else
                             tr("Same positions") if modifier_style == "positional" else tr("Custom"),
                "idle-pointer": tr("On") if raw.get("hide_idle_pointer", cfg.hide_idle_pointer) else tr("Off"),
                "key-routes": trn("{count} route", "{count} routes", routes).format(count=routes),
                "local-keys": trn("{count} key stays here", "{count} keys stay here", local_keys).format(count=local_keys),
                "pointer-feel": tr("Pointer {speed}% · scroll {scroll}%").format(
                    speed=round(float(raw.get("pointer_speed", 1.0)) * 100),
                    scroll=round(float(raw.get("scroll_speed", 1.0)) * 100)),
                "crossing-feedback": tr("{state} · {style} · {size}% depth").format(
                    state=tr("On") if crossing.get("glow", True) else tr("Off"),
                    style=str(crossing.get("glow_style", "glow")).replace("_", " ").title(),
                    size=round(float(crossing.get("effect_size_fraction", 0.045)) * 100, 1)),
                "arrival-feedback": tr("{state} · {style}").format(
                    state=tr("On") if crossing.get("shortcut_arrival", True) else tr("Off"),
                    style=str(crossing.get("shortcut_arrival_style", "match")).replace("_", " ").title()),
                "trackpad-feedback": tr("Haptics {state} · {steps}").format(
                    state=tr("on") if crossing.get("haptics", True) else tr("off"),
                    steps=str(crossing.get("haptic_steps", "quarters")).replace("_", " ")),
                "visits": tr("Unavailable in this version"),
                "beam": tr("On") if beam_source.preferences(raw.get("beam_source")).get("enabled") else tr("Off"),
                "beam-library": tr("Saved actions and drafts"),
                "beam-draft": tr("Disabled drafts only"),
            }
            return states[key]
        return self._page_state(raw, key)

    def _page_state(self, raw, key):
        app = self.window
        if self.page == "mobile":
            if key == "phone-zone":
                from core import phone_zone
                zone = phone_zone.normalise(raw.get("phone_zone"))
                return tr("{state} · {size} · {position}").format(
                    state=tr("On") if zone["enabled"] else tr("Off"), size=tr(phone_zone.SIZE_NAMES[zone["size"]]),
                    position=tr(phone_zone.POSITION_NAMES[zone["position"]]))
            if key == "desktop-shortcuts":
                from core.desktop_shortcuts_wire import document
                count = len(document(raw.get("mobile_shortcuts"))["shortcuts"])
                return tr("{count} shortcuts").format(count=count) if count != 1 else tr("1 shortcut")
            from core.desktop_context_wire import permissions
            phones = [peer for peer in raw.get("peers", ())
                      if peer.get("platform") in ("ios", "android") and peer.get("port") == 0]
            live = [row for row in app._mobile_peers()
                    if row.get("platform") in ("ios", "android") and row.get("port") == 0]
            enabled = sum(permissions(peer.get("desktop_context"))["enabled"] for peer in phones)
            return trn("{connected} of {count} phone connected · context shared with {shared}",
                       "{connected} of {count} phones connected · context shared with {shared}", len(phones)).format(
                connected=sum(bool(row.get("connected")) for row in live), count=len(phones), shared=enabled)
        if self.page == "transfers":
            if key == "sending":
                count = sum(
                    item.get("direction") == "send"
                    and item.get("state") not in ("complete", "rejected", "cancelled", "error")
                    for item in app.controller.file_transfers.snapshot())
                return trn("{count} active transfer", "{count} active transfers", count).format(count=count)
            if key == "receiving":
                return tr("Offers {state} · {limit} MB max").format(
                    state=tr("allowed") if raw.get("files_receive", True) else tr("off"),
                    limit=raw.get("files_max_mib", 1024))
            if key == "clipboard":
                prefs = app.controller.clipboard_settings()
                return tr("Send {send} · receive {receive}").format(
                    send=tr("on") if prefs.get("send_enabled") else tr("off"),
                    receive=tr("on") if prefs.get("receive_enabled") else tr("off"))
            config = app._pinned_portal_config()
            return tr("Send {send} · receive {receive}").format(
                send=tr("on") if config["enabled"] else tr("off"),
                receive=tr("on") if config["receive_enabled"] else tr("off"))
        if key == "appearance":
            return tr("{appearance} · {language}").format(
                appearance=dict(app.appearance_select.choices).get(raw.get("appearance", "system"), tr("System")),
                language=dict(app.language_select.choices).get(raw.get("language", "auto"), tr("Automatic")))
        if key == "startup":
            return tr("Login {login} · Dock {dock} · menu bar {menu}").format(
                login=tr("on") if app.login_switch.value else tr("off"),
                dock=tr("on") if raw.get("show_in_dock", True) else tr("off"),
                menu=tr("on") if raw.get("show_in_tray", True) else tr("off"))
        if key == "updates":
            return tr("Automatic checks {state}").format(
                state=tr("on") if raw.get("check_updates", True) else tr("off"))
        return tr("A safe report preview is available")

    def refresh(self):
        for section in self.sections.values():
            section.refresh()

    def set_narrow(self, narrow):
        for section in self.sections.values():
            section.row.set_narrow(narrow)

    def mount(self, body):
        import widgets

        hold(widgets.add(body, self.view))
