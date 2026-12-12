"""Transient disclosures used by Features; opening help never saves settings."""

import widgets
from row_controls import detach, logical_controls
from core.i18n import tr


class _DisclosureStack(widgets.AppKit.NSStackView):
    # Native NSStackView instances cannot retain Python control attributes.
    feature_button = None
    close_disclosure = None
    grouped_row = None

    @widgets.objc.python_method
    def open_disclosure(self):
        if not self.refresh_disclosure():
            self.feature_body.setHidden_(False)
            self.grouped_row.set_open(True)

    def layout(self):
        if self.feature_button is not None:
            self.refresh_disclosure()
        widgets.objc.super(_DisclosureStack, self).layout()

    @widgets.objc.python_method
    def refresh_disclosure(self):
        single = len(logical_controls(self.feature_body)) == 1
        row = self.grouped_row
        inline = self.feature_body.superview() == self
        if single != inline:
            detach(self.feature_body)
            if single:
                widgets.add(self, self.feature_body)
            else:
                row.well.rows[0].add(self.feature_body)
                row.set_open(False)
        row.view.setHidden_(single)
        self.feature_button.view.setHidden_(single)
        if single:
            self.feature_body.setHidden_(False)
            self.feature_button.view.setAccessibilityValue_("")
        else:
            # The body leaves with its well, after the close has slid shut.
            self.feature_body.setHidden_(row.well.view.isHidden())
        return single


def disclosure(title, *views, on_close=None, reveal=False):
    from grouped_settings import DisclosureRow

    root = _DisclosureStack.alloc().init()
    root.setTranslatesAutoresizingMaskIntoConstraints_(False)
    root.setOrientation_(widgets.AppKit.NSUserInterfaceLayoutOrientationVertical)
    root.setAlignment_(widgets.AppKit.NSLayoutAttributeLeading)
    root.setDistribution_(widgets.AppKit.NSStackViewDistributionFill)
    root.setSpacing_(0)
    body = widgets.stack(spacing=8)
    body.setDetachesHiddenViews_(True)
    body.setHidden_(True)
    for view in views:
        widgets.add(body, view)

    def toggle():
        if root.refresh_disclosure():
            return
        opened = not root.grouped_row.is_open
        if not opened and on_close is not None:
            on_close()
        if opened:
            body.setHidden_(False)
            root.grouped_row.set_open(True)
        else:
            root.grouped_row.set_open(False, done=lambda: body.setHidden_(True))
        if opened and reveal and body.window() is not None:
            body.window().contentView().layoutSubtreeIfNeeded()
            body.scrollRectToVisible_(body.bounds())

    row = DisclosureRow(tr(title), body)
    button = row.button
    button.target.callback = lambda _sender: toggle()
    root.grouped_row = row
    root.feature_button = button
    root.feature_body = body
    def collapse():
        if not root.refresh_disclosure() and root.grouped_row.is_open:
            toggle()
    root.close_disclosure = collapse
    widgets.add(root, row.view)
    root.setDetachesHiddenViews_(True)
    root.refresh_disclosure()
    return root
