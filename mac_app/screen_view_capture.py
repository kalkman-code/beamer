"""Physical-display JPEG snapshots with local, pairing-bound consent."""
import os
import threading
import Foundation

from core import picture_in_picture as pip
from core.i18n import tr
from core.portal_peek import Frame


class _StopTarget(Foundation.NSObject):
    def stopSharing_(self, _sender):
        self.action()


class ScreenViewCapture:
    def __init__(self, present_name=None):
        self._present_name = present_name or str
        self._approved = False
        self._display = None
        self._binding = None
        self._generation = 0
        self._indicator = None
        self._indicator_name = ""
        self._stop_target = None
        self._dismiss_prompt = None

    def available(self):
        try:
            import ScreenCaptureKit
            return hasattr(ScreenCaptureKit, 'SCScreenshotManager')
        except ImportError:
            return False

    def main_display_binding(self):
        import Quartz
        from desktop_mac import stable_display_key
        display = Quartz.CGMainDisplayID()
        return stable_display_key(display) if self._physical(display) else None

    def request(self, name, callback, *, remembered=None, persist=False):
        self.stop()
        generation = self._generation
        if not self.available() or not self._session_safe():
            callback(None)
            return
        import Quartz
        from desktop_mac import stable_display_key
        display, save = None, False
        restored = False
        if remembered:
            matches = [d for d in self._displays() if stable_display_key(d) == remembered]
            if len(matches) == 1:
                display = matches[0]
                restored = True
        def selected(selection):
            if generation != self._generation:
                return
            self._dismiss_prompt = None
            if selection is None:
                callback(False)
                return
            self._accept_display(name, callback, generation, remembered, restored, *selection)

        if display is None:
            self._dismiss_prompt = self._choose_display(name, selected, persist=persist)
        else:
            selected((display, save))

    def _accept_display(self, name, callback, generation, remembered, restored, display, save):
        import Quartz
        from desktop_mac import stable_display_key

        if generation != self._generation or not self._session_safe() or not self._physical(display):
            callback(None)
            return
        if not (Quartz.CGPreflightScreenCaptureAccess() or Quartz.CGRequestScreenCaptureAccess()):
            callback(None)
            return
        if generation != self._generation or not self._session_safe() or not self._physical(display):
            callback(None)
            return
        self._binding = stable_display_key(display)
        if restored and self._binding != remembered:
            callback(None)
            return
        self._display, self._approved = display, True
        self._show_indicator(name)
        if save and self._binding:
            callback(True, self._binding)
        else:
            callback(True)

    def _displays(self):
        import AppKit
        ids = [int(s.deviceDescription()["NSScreenNumber"]) for s in AppKit.NSScreen.screens()]
        return [display for display in ids if self._physical(display)]

    def _physical(self, display):
        import Quartz as q
        vendor = q.CGDisplayVendorNumber(display)
        return bool(q.CGDisplayIsActive(display) and q.CGDisplayIsOnline(display)
                    and not q.CGDisplayIsAsleep(display) and vendor
                    and not (vendor == 505 and q.CGDisplayModelNumber(display) == 0xB160))

    def _choose_display(self, name, completion, *, persist=False):
        import AppKit as a
        screens = [s for s in a.NSScreen.screens()
                   if self._physical(int(s.deviceDescription()['NSScreenNumber']))]
        if not screens:
            completion(None)
            return None
        alert = a.NSAlert.alloc().init()
        alert.setMessageText_(tr('Share a screen with {computer}?').format(computer=self._present_name(name)))
        alert.setInformativeText_(tr('Everything visible on the selected screen is shared until you press Stop.'))
        alert.addButtonWithTitle_(tr('Share screen'))
        alert.addButtonWithTitle_(tr('Cancel'))
        accessory = a.NSView.alloc().initWithFrame_(a.NSMakeRect(0, 0, 340, 56))
        chooser = a.NSPopUpButton.alloc().initWithFrame_pullsDown_(a.NSMakeRect(0, 28, 340, 28), False)
        accessory.addSubview_(chooser)
        always = a.NSButton.checkboxWithTitle_target_action_(
            tr("Always allow {computer}").format(computer=self._present_name(name)), None, None)
        if persist:
            always.setFrame_(a.NSMakeRect(0, 0, 340, 24))
            accessory.addSubview_(always)
        for index, screen in enumerate(screens):
            chooser.addItemWithTitle_(tr('Screen {number}: {name}').format(number=index + 1, name=screen.localizedName()))
        alert.setAccessoryView_(accessory)
        from setup_once_ui import show_alert

        def finished(response):
            if response != a.NSAlertFirstButtonReturn:
                completion(None)
                return
            display = int(screens[chooser.indexOfSelectedItem()].deviceDescription()["NSScreenNumber"])
            completion((display, persist and always.state() == a.NSControlStateValueOn))

        return show_alert(alert, a.NSAlertSecondButtonReturn, finished)

    def _session_safe(self):
        try:
            import Quartz as q
            current = q.CGSessionCopyCurrentDictionary()
            return bool(current is not None
                        and current.get(q.kCGSessionOnConsoleKey) is True
                        and current.get(q.kCGSessionLoginDoneKey) is True
                        and current.get(q.kCGSessionUserIDKey) == os.getuid()
                        and current.get('CGSSessionScreenIsLocked', False) is False)
        except Exception:
            return False

    def safe(self):
        return self._approved and self._display is not None and self._session_safe()

    def capture(self, viewport=(), quality=60):
        if not self.safe():
            return None
        generation = self._generation
        try:
            result = self._capture_display(viewport, quality) if viewport else self._capture_display()
            return result if generation == self._generation and self.safe() else None
        except Exception:
            return None

    def _selected_display_is_current(self, display):
        from desktop_mac import stable_display_key

        return self._physical(display) and (self._binding is None or stable_display_key(display) == self._binding)

    def _capture_display(self, viewport=(), quality=60):
        import ScreenCaptureKit as sc
        display_id, generation = self._display, self._generation
        arrived, cancelled, result = threading.Event(), threading.Event(), []
        def content_ready(content, error):
            try:
                if (error is not None or content is None or cancelled.is_set()
                        or generation != self._generation or not self.safe()
                        or not self._selected_display_is_current(display_id)):
                    arrived.set()
                    return
                matches = [d for d in content.displays() if d.displayID() == display_id]
                if len(matches) != 1:
                    arrived.set()
                    return
                display = matches[0]
                content_filter = sc.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])
                width, height = display.width(), display.height()
                if viewport:
                    rect = content_filter.contentRect()
                    scale = content_filter.pointPixelScale()
                    width, height = pip.fit_size(round(rect.size.width * scale),
                                                 round(rect.size.height * scale), viewport)
                else:
                    bounds = (960, 540) if width >= height else (540, 960)
                    width, height = pip.fit_size(width, height, bounds)
                config = sc.SCStreamConfiguration.alloc().init()
                config.setWidth_(width)
                config.setHeight_(height)
                config.setShowsCursor_(False)
                def image_ready(image, error):
                    try:
                        if (error is None and image is not None and not cancelled.is_set()
                                and generation == self._generation and self.safe() and self._selected_display_is_current(display_id)):
                            frame = encode_screen_image(image, quality, sharp=bool(viewport))
                            if frame is not None:
                                result.append(frame)
                    finally:
                        arrived.set()
                sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(content_filter, config, image_ready)
            except Exception:
                arrived.set()
        sc.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(True, True, content_ready)
        if not arrived.wait(.8):
            cancelled.set()
        return result[0] if arrived.is_set() and result else None

    def _show_indicator(self, name):
        import AppKit as a
        target = _StopTarget.alloc().init()
        target.action = self.stop
        panel = a.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            a.NSMakeRect(0, 0, 360, 80), a.NSWindowStyleMaskTitled,
            a.NSBackingStoreBuffered, False)
        panel.setLevel_(a.NSFloatingWindowLevel)
        panel.setHidesOnDeactivate_(False)
        panel.setReleasedWhenClosed_(False)
        button = a.NSButton.alloc().initWithFrame_(a.NSMakeRect(12, 20, 336, 32))
        button.setTitle_(tr('Stop sharing'))
        button.setTarget_(target)
        button.setAction_('stopSharing:')
        panel.contentView().addSubview_(button)
        panel.center()
        self._indicator, self._stop_target = panel, target
        self._indicator_name = name
        self.refresh_privacy()
        panel.orderFront_(None)

    def refresh_privacy(self):
        if self._indicator is not None:
            self._indicator.setTitle_(tr('Sharing screen with {computer}').format(
                computer=self._present_name(self._indicator_name)))

    def stop(self):
        self._generation += 1
        dismiss, self._dismiss_prompt = self._dismiss_prompt, None
        if dismiss is not None:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(dismiss)
        self._approved, self._display, self._binding = False, None, None
        panel, self._indicator = self._indicator, None
        self._indicator_name = ""
        if panel is not None:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(panel.close)


def encode_screen_image(image, quality, *, sharp):
    import Quartz as q

    pixels = q.CGImageGetWidth(image), q.CGImageGetHeight(image)
    limit = pip.byte_limit(*pixels) if sharp else pip.MAX_BYTES
    for setting in pip.jpeg_qualities(quality, sharp=sharp):
        data = Foundation.NSMutableData.data()
        destination = q.CGImageDestinationCreateWithData(data, 'public.jpeg', 1, None)
        if destination is None:
            return None
        q.CGImageDestinationAddImage(destination, image, {
            q.kCGImageDestinationLossyCompressionQuality: setting / 100})
        if q.CGImageDestinationFinalize(destination) and len(data) <= limit:
            return Frame(bytes(data), *pixels, 'jpeg')
    return None
