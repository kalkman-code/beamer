"""Mobile screen selection and a nonactivating, always-visible Stop indicator."""

import threading
from app_timer import AppTimer

import AppKit
import objc
from PyObjCTools import AppHelper

from core import phone_video_controls as controls
from core.i18n import tr
from crossing_page import Section, LOCAL
import widgets


class _IndicatorDelegate(AppKit.NSObject):
    def initWithStop_(self, stop):
        self = objc.super(_IndicatorDelegate, self).init()
        self.stop = stop
        return self

    def windowWillClose_(self, _note):
        self.stop()


class SharingIndicator:
    def __init__(self, stop):
        self.panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (360, 64)), AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
            | AppKit.NSWindowStyleMaskNonactivatingPanel, AppKit.NSBackingStoreBuffered, False)
        self.panel.setTitle_(tr(controls.SHARING))
        self.panel.setLevel_(AppKit.NSFloatingWindowLevel)
        self.panel.setHidesOnDeactivate_(False)
        self.panel.setCanHide_(False)
        self.panel.setReleasedWhenClosed_(False)
        self.panel.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                                         | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
        self.delegate = _IndicatorDelegate.alloc().initWithStop_(stop)
        self.panel.setDelegate_(self.delegate)
        self.label = widgets.Label(tr(controls.SHARING), wrap=True)
        self.stop = widgets.action_button(tr(controls.STOP), stop, scale='small')
        row = widgets.stack(vertical=False, spacing=12)
        widgets.add(row, self.label.view)
        widgets.add(row, self.stop.view)
        self.panel.contentView().addSubview_(row)
        widgets.pin(row, self.panel.contentView(), (12, 12, 12, 12))

    def show(self):
        screen = AppKit.NSScreen.mainScreen()
        if screen is None:
            return False
        visible = screen.visibleFrame()
        frame = self.panel.frame()
        self.panel.setFrameOrigin_((visible.origin.x + (visible.size.width-frame.size.width)/2,
                                    visible.origin.y + visible.size.height-frame.size.height-12))
        self.panel.orderFrontRegardless()
        self.panel.displayIfNeeded()
        return bool(self.panel.isVisible())

    def hide(self):
        self.panel.orderOut_(None)


class PhoneVideoPanel:
    def __init__(self, model):
        self.model = model
        body = widgets.stack(spacing=8)
        self.phone, self.screen = widgets.choice_state(), widgets.choice_state()
        for label, control in ((tr('Phone'), self.phone), (tr('Screen'), self.screen)):
            control.setTranslatesAutoresizingMaskIntoConstraints_(False)
            control.setAccessibilityLabel_(label)
            widgets.squeeze(control)
            widgets.add(body, widgets.Label(label, wrap=True).view)
            widgets.add(body, control)
        self.status = widgets.note('', reading=False)
        widgets.add(body, self.status.view)
        self.start = widgets.action_button(tr(controls.START), self._start)
        self.stop = widgets.action_button(tr(controls.STOP), self._stop)
        self.permission = widgets.action_button(tr(controls.PERMISSION), self._permission, scale='small')
        widgets.add(body, self.start.view)
        widgets.add(body, self.stop.view)
        widgets.add(body, self.permission.view)
        self.section = Section(tr(controls.TITLE), LOCAL, body)
        self.view = self.section.view
        self._rows = ([], [])
        self.refresh()

    def _start(self):
        values = []
        for control, rows in zip((self.phone, self.screen), self._rows):
            index = control.indexOfSelectedItem()
            values.append(rows[index][0] if 0 <= index < len(rows) else None)
        self.model.start(*values)
        self.refresh()

    def _stop(self):
        self.model.stop()
        self.refresh()

    def _permission(self):
        self.model.allow_capture()
        self.refresh()

    def refresh(self):
        self.model.refresh()
        rows = self.model.choices()
        for control, current, previous in zip((self.phone, self.screen), rows, self._rows):
            if current != previous:
                selected = control.indexOfSelectedItem()
                value = previous[selected][0] if 0 <= selected < len(previous) else None
                control.removeAllItems()
                control.addItemsWithTitles_([label for _key, label in current])
                if value in dict(current):
                    control.selectItemAtIndex_([key for key, _label in current].index(value))
        self._rows = rows
        snapshot = self.model.service.snapshot() if self.model.service is not None else {
            'peer': None, 'sharing': False}
        request = snapshot.get('request')
        busy = snapshot['peer'] is not None
        if request is not None:
            phone_keys = [key for key, _label in rows[0]]
            if request['peer'] in phone_keys:
                self.phone.selectItemAtIndex_(phone_keys.index(request['peer']))
        self.start.set_title(tr(controls.ALLOW if request is not None else controls.START))
        self.stop.set_title(tr(controls.DECLINE if request is not None else controls.STOP))
        self.status.set(tr(self.model.status))
        self.start.set_enabled(not snapshot['sharing'] and (request is not None or not busy)
                               and bool(rows[0] and rows[1]))
        self.stop.set_enabled(busy or request is not None)
        self.phone.setEnabled_(not busy and request is None and bool(rows[0]))
        self.screen.setEnabled_(not snapshot['sharing'] and bool(rows[1]))
        self.permission.view.setHidden_(self.model.permission is None or busy
            or self.model.source is not None and self.model.source.available())


class PhoneVideoFeature:
    def __init__(self, app):
        import Quartz
        from phone_video_source import PhoneVideoSource
        self.app = app
        self._generation, self._lock = None, threading.Lock()
        self.indicator = SharingIndicator(self.stop)
        try:
            source = PhoneVideoSource(qualified=True)
        except (OSError, AttributeError):
            source = None
        self.model = controls.PhoneVideoControls(app.controller, source, indicator=self.indicate,
            peers=lambda: app.settings_store.current().get('peers', []), displays=self.displays,
            permission=lambda: bool(Quartz.CGRequestScreenCaptureAccess()))
        if source is None:
            self.model.status = controls.UNAVAILABLE
        self.controls = PhoneVideoPanel(self.model)
        self.view = self.controls.view
        self.timer = AppTimer(self._refresh, .25)
        self.timer.start()

    def _refresh(self, _timer):
        self.controls.refresh()

    def displays(self):
        import desktop_mac
        result = []
        for index, display in enumerate(desktop_mac.display_ids()):
            key = desktop_mac.stable_display_key(display)
            if key:
                result.append((key, tr('Screen {number}').format(number=index+1)))
        return result

    def indicate(self, active):
        ticket, finished, result = object(), threading.Event(), []
        with self._lock:
            self._generation = ticket

        def update():
            try:
                with self._lock:
                    if self._generation is not ticket:
                        return
                if active and self.model.service is not None and self.model.service.snapshot()['sharing']:
                    result.append(self.indicator.show())
                else:
                    self.indicator.hide()
                    result.append(not active)
            finally:
                finished.set()

        if AppKit.NSThread.isMainThread():
            update()
        else:
            AppHelper.callAfter(update)
        if active and (not finished.wait(.75) or result != [True]):
            raise RuntimeError('sharing indicator is not visible')

    def stop(self):
        self.model.stop()

    def refresh(self):
        self.controls.refresh()

    def close(self):
        self.timer.stop()
        self.model.close()
        self.indicator.hide()
