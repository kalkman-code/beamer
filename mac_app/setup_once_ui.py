"""Modeless AppKit consent and its countdown."""

from time import monotonic

import AppKit

from core import setup_once
from core.i18n import CONSENT_SECONDS, approval_countdown, tr


def countdown(update, decline, *, deadline=None):
    deadline = monotonic() + CONSENT_SECONDS if deadline is None else deadline
    previous = approval_countdown(deadline, now=monotonic())
    update(previous)

    def tick(timer):
        nonlocal previous
        now = monotonic()
        if now >= deadline:
            timer.invalidate()
            decline()
        else:
            label = approval_countdown(deadline, now=now)
            if label != previous:
                previous = label
                update(label)

    timer = AppKit.NSTimer.timerWithTimeInterval_repeats_block_(0.1, True, tick)
    AppKit.NSRunLoop.mainRunLoop().addTimer_forMode_(timer, AppKit.NSRunLoopCommonModes)
    return timer


class _ConsentActions(AppKit.NSObject):
    def answer_(self, sender):
        response = sender.tag()
        if response == self.decline or self.may_approve():
            self.finish(response)

    def windowWillClose_(self, _notification):
        self.finish(self.decline)


def show_alert(alert, decline, answer, *, physical_event=None):
    """Show an alert as a modeless window and resolve its decision once."""
    alert.layout()
    window = alert.window()
    accessory = alert.accessoryView()
    height = accessory.frame().size.height if accessory is not None else 0
    wrapper = AppKit.NSView.alloc().initWithFrame_(((0, 0), (340, height + 24)))
    label = AppKit.NSTextField.labelWithString_('')
    label.setFrame_(((0, 0), (340, 20)))
    wrapper.addSubview_(label)
    if accessory is not None:
        alert.setAccessoryView_(None)
        accessory.setFrameOrigin_((0, 24))
        wrapper.addSubview_(accessory)
    alert.setAccessoryView_(wrapper)
    alert.layout()
    actions = _ConsentActions.alloc().init()
    actions.decline = decline
    resolved = False
    deadline = monotonic() + CONSENT_SECONDS
    timer = monitor = None

    def finish(response):
        nonlocal resolved
        if resolved:
            return
        resolved = True
        timer.invalidate()
        if monitor is not None:
            AppKit.NSEvent.removeMonitor_(monitor)
        window.setDelegate_(None)
        window.orderOut_(None)
        answer(response if monotonic() < deadline else decline)

    actions.finish = finish

    def may_approve():
        if physical_event is None:
            return True
        event = AppKit.NSApplication.sharedApplication().currentEvent()
        return event is not None and event.window() == window and physical_event(event)

    actions.may_approve = may_approve
    for index, button in enumerate(alert.buttons()):
        button.setTag_(AppKit.NSAlertFirstButtonReturn + index)
        button.setTarget_(actions)
        button.setAction_('answer:')
    window.setDelegate_(actions)

    if physical_event is not None:
        def filter_event(event):
            return event if event.window() != window or physical_event(event) else None

        monitor = AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            AppKit.NSEventMaskAny, filter_event)
        if monitor is None:
            raise RuntimeError('Local physical-input consent boundary is unavailable')

    # The timer retains the target until the modeless window is dismissed.
    timer = countdown(label.setStringValue_, lambda: actions.finish(decline), deadline=deadline)
    window.center()
    window.orderFrontRegardless()
    return lambda: actions.finish(decline)


def consent_alert(name, feature):
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_(setup_once.prompt_text(name, feature))
    alert.setInformativeText_(setup_once.prompt_detail(feature))
    alert.addButtonWithTitle_(tr("Turn on")).setKeyEquivalent_("")
    alert.addButtonWithTitle_(tr("Not now")).setKeyEquivalent_("\r")
    return alert


def show(window, name, feature, answer):
    if not window.isVisible() or window.attachedSheet() is not None:
        return False
    alert = consent_alert(name, feature)

    return show_alert(alert, AppKit.NSAlertSecondButtonReturn,
                      lambda response: answer(response == AppKit.NSAlertFirstButtonReturn))
