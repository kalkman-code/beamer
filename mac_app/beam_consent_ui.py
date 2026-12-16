"""Asynchronous receiver-local Beam approval; no modal loop on a flow worker."""

import AppKit
from PyObjCTools import AppHelper

from core.beam_consent import ReceiverConfirmation
from core.beam_review import review_report
from core.i18n import tr
from setup_once_ui import countdown


class _Buttons(AppKit.NSObject):
    def approve_(self, sender):
        if self.prompt.runtime.local_approval(self.prompt.serial):
            self.prompt.choose(True)

    def cancel_(self, sender):
        self.prompt.choose(False)

    def windowWillClose_(self, notification):
        self.prompt.choose(False)


class Prompt:
    def __init__(self):
        self.runtime = None
        self.panel = None
        self.timer = None
        self.confirmation = ReceiverConfirmation(self.present, self.dismiss)

    def present(self, record, choose):
        AppHelper.callAfter(self._present, record, choose)

    def _present(self, record, choose):
        self.choose = choose
        self.serial = self.runtime.physical_serial()
        style = AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
        panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (640, 500)), style, AppKit.NSBackingStoreBuffered, False)
        panel.setTitle_(tr('Allow this Beam action on this computer?'))
        panel.setReleasedWhenClosed_(False)
        panel.setLevel_(AppKit.NSFloatingWindowLevel)
        view = panel.contentView()
        heading = AppKit.NSTextField.wrappingLabelWithString_(
            tr("Request from {source}").format(source=record["source_id"]) + "\n" +
            tr("Run “{action}” on this computer once? Review the exact steps and values below.").format(
                action=record["action"]["name"]))
        heading.setFrame_(((20, 400), (600, 80)))
        view.addSubview_(heading)
        detail_label = AppKit.NSTextField.labelWithString_(tr("Full action details"))
        detail_label.setFrame_(((20, 374), (600, 24)))
        view.addSubview_(detail_label)
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(((20, 80), (600, 294)))
        scroll.setHasVerticalScroller_(True)
        text = AppKit.NSTextView.alloc().initWithFrame_(((0, 0), (580, 400)))
        text.setEditable_(False)
        text.setSelectable_(True)
        text.setVerticallyResizable_(True)
        text.setHorizontallyResizable_(False)
        text.textContainer().setWidthTracksTextView_(True)
        text.setString_(
            review_report(record['action'], record['bindings'],
                          content_hash=record['content_hash'], revision=record['revision']))
        text.setAccessibilityLabel_(tr("Complete action, branches, text values and local bindings"))
        scroll.setDocumentView_(text)
        view.addSubview_(scroll)
        self.buttons = _Buttons.alloc().init()
        self.buttons.prompt = self
        for title, selector, x, key in ((tr('Cancel'), 'cancel:', 20, '\x1b'),
                                        (tr('Allow once'), 'approve:', 440, '')):
            button = AppKit.NSButton.alloc().initWithFrame_(((x, 20), (180, 36)))
            button.setTitle_(title)
            button.setBezelStyle_(AppKit.NSBezelStyleRounded)
            button.setTarget_(self.buttons)
            button.setAction_(selector)
            button.setKeyEquivalent_(key)
            view.addSubview_(button)
            if selector == 'cancel:':
                panel.setInitialFirstResponder_(button)
        panel.setDelegate_(self.buttons)
        self.panel = panel
        panel.center()
        label = AppKit.NSTextField.labelWithString_('')
        label.setFrame_(((205, 26), (225, 22)))
        view.addSubview_(label)
        self.timer = countdown(label.setStringValue_, lambda: choose(False),
                               deadline=self.confirmation.deadline)
        panel.orderFrontRegardless()

    def dismiss(self, closed):
        AppHelper.callAfter(self._dismiss, closed)

    def _dismiss(self, closed):
        if self.panel is not None:
            self.panel.close()
            self.panel = None
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
        AppHelper.callAfter(closed)
