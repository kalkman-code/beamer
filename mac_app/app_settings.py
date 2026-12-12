"""Balanced property rows for desktop setting lists."""

import AppKit
import objc
import widgets
import theme
import settings_ledger
from row_controls import detach
from core.row_descriptions import SETTINGS_CAPTION_MINIMUM, SETTINGS_CONTROL_GAP, SETTINGS_ROW_HEIGHT, setting_header_width


class _PropertyStack(AppKit.NSStackView):
    property_owner = None

    def layout(self):
        owner = self.property_owner
        if owner is not None:
            caption = owner.words.view.intrinsicContentSize().width
            required = setting_header_width(caption, owner.value_pill.fittingSize().width)
            narrow = self.bounds().size.width < required
            orientation = (AppKit.NSUserInterfaceLayoutOrientationVertical if narrow
                           else AppKit.NSUserInterfaceLayoutOrientationHorizontal)
            if self.orientation() != orientation:
                owner.stacked_reading.setActive_(False)
                self.setOrientation_(orientation)
                self.setAlignment_(AppKit.NSLayoutAttributeTrailing if narrow else AppKit.NSLayoutAttributeCenterY)
                owner.stacked_reading.setActive_(narrow)
        objc.super(_PropertyStack, self).layout()


class PropertyRow:
    def __init__(self, title, control, help_text=""):
        self.control = control
        self.words = widgets.Label(title, theme.TYPE["body"], 600)
        self.help = help_text if isinstance(help_text, (widgets.Label, widgets.SameMarker)) else widgets.note(help_text, reading=False)
        detach(self.help.view)
        self.view = _PropertyStack.alloc().init()
        self.view.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.view.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationHorizontal)
        self.view.setSpacing_(SETTINGS_CONTROL_GAP)
        self.view.setDistribution_(AppKit.NSStackViewDistributionFill)
        self.view.property_owner = self
        self.view.setAlignment_(AppKit.NSLayoutAttributeCenterY)
        self.reading = widgets.stack(spacing=8)
        widgets.add(self.reading, self.words.view)
        widgets.add(self.reading, self.help.view)
        if isinstance(self.help, widgets.Label):
            self.help.view.setHidden_(not self.help.text)
        widgets.hug(self.reading, AppKit.NSLayoutPriorityDefaultLow)
        widgets.squeeze(self.reading, AppKit.NSLayoutPriorityDefaultLow)
        detach(control)
        self.view.addArrangedSubview_(self.reading)
        self.stacked_reading = self.reading.widthAnchor().constraintEqualToAnchor_(self.view.widthAnchor())
        self.stacked_reading.setPriority_(AppKit.NSLayoutPriorityRequired - 1)
        self.value_pill = widgets.setting_value_pill(control)
        self.view.addArrangedSubview_(self.value_pill)
        widgets.hug(control, AppKit.NSLayoutPriorityDefaultHigh)
        self.view.heightAnchor().constraintGreaterThanOrEqualToConstant_(SETTINGS_ROW_HEIGHT).setActive_(True)
        self.reading.widthAnchor().constraintGreaterThanOrEqualToConstant_(SETTINGS_CAPTION_MINIMUM).setActive_(True)
        rule = widgets.box("rule")
        self.view.addSubview_(rule)
        AppKit.NSLayoutConstraint.activateConstraints_([
            rule.leadingAnchor().constraintEqualToAnchor_(self.view.leadingAnchor()),
            rule.trailingAnchor().constraintEqualToAnchor_(self.view.trailingAnchor()),
            rule.bottomAnchor().constraintEqualToAnchor_(self.view.bottomAnchor()),
            rule.heightAnchor().constraintEqualToConstant_(1),
        ])
        control.setAccessibilityLabel_(title)
        control.setAccessibilityHelp_(self.help.text if isinstance(self.help, widgets.Label) else '')


class AppSection(settings_ledger.CapabilitySection):
    def _refresh_inline(self):
        # App rows already own their labels, help and controls; extraction would split them.
        return


class UpdateStatus(widgets.Label):
    def __init__(self):
        super().__init__("", theme.TYPE["note"], ink="ink_2", wrap=True)
        self.view.widthAnchor().constraintLessThanOrEqualToConstant_(theme.READING_WIDTH).setActive_(True)

    def _render(self):
        super()._render()
        self.view.setHidden_(not self.text)


def module(rows, extras=()):
    result = widgets.box("ground")
    column = widgets.stack(spacing=8)
    result.addSubview_(column)
    widgets.pin(column, result, (4, 16, 4, 16))
    for row in rows:
        widgets.add(column, row.view)
    for view in extras:
        detach(view)
        widgets.add(column, view)
    return result
