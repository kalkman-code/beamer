"""Resizable native floating screen viewer with display-only click expansion."""
import AppKit
import Foundation
import objc
from core.i18n import tr
from core.picture_in_picture import frame_dimensions


class _FrameView(AppKit.NSButton):
    def initWithFrame_action_(self, frame, action):
        self = objc.super(_FrameView, self).initWithFrame_(frame)
        if self is not None:
            self._expand = action
            self.setTitle_('')
            self.setBordered_(False)
            self.setImageScaling_(AppKit.NSImageScaleProportionallyUpOrDown)
            self.setTarget_(self)
            self.setAction_('expand:')
            self.setAccessibilityLabel_(tr('Screen view; click to expand or restore'))
        return self

    def expand_(self, _sender):
        self._expand()


class _RetryTarget(AppKit.NSObject):
    def retry_(self, _sender):
        if self.action is not None:
            self.action()


class BeamerScreenViewWindowDelegate(AppKit.NSObject):
    def windowWillClose_(self, notification):
        self.owner._did_close()


class ScreenViewWindow:
    def __init__(self, on_close=None):
        self._on_close, self._closed, self._expanded = on_close, False, False
        style = (AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
                 | AppKit.NSWindowStyleMaskMiniaturizable | AppKit.NSWindowStyleMaskResizable)
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 480, 320), style, AppKit.NSBackingStoreBuffered, False)
        self.window.setReleasedWhenClosed_(False)
        self.window.setTitle_(tr('Screen view'))
        self.window.setMinSize_((320, 220))
        self.window.setLevel_(AppKit.NSFloatingWindowLevel)
        self.delegate = BeamerScreenViewWindowDelegate.alloc().init()
        self.delegate.owner = self
        self.window.setDelegate_(self.delegate)
        self.image_view = _FrameView.alloc().initWithFrame_action_(
            AppKit.NSMakeRect(0, 28, 480, 292), self.toggle_expanded)
        self.image_view.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        self.status = AppKit.NSTextField.labelWithString_(tr('Waiting for approval'))
        self.status.setFrame_(AppKit.NSMakeRect(8, 6, 464, 20))
        self.status.setAlignment_(AppKit.NSTextAlignmentCenter)
        self.status.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewMaxYMargin)
        self.window.contentView().addSubview_(self.image_view)
        self.window.contentView().addSubview_(self.status)
        self.retry_target = _RetryTarget.alloc().init()
        self.retry_target.action = None
        self.retry = AppKit.NSButton.buttonWithTitle_target_action_(tr("Try again"), self.retry_target, "retry:")
        self.retry.setFrame_(AppKit.NSMakeRect(8, 34, 100, 24))
        self.retry.setHidden_(True)
        self.window.contentView().addSubview_(self.retry)

    def show(self):
        if not self._closed:
            self.window.makeKeyAndOrderFront_(None)

    def set_close_callback(self, callback):
        self._on_close = callback

    def pixel_size(self):
        size = self.image_view.convertRectToBacking_(self.image_view.bounds()).size
        return max(1, round(size.width)), max(1, round(size.height))

    def set_frame(self, frame):
        if frame_dimensions(frame.data, sharp=True) != (frame.width, frame.height):
            return False
        data = Foundation.NSData.dataWithBytes_length_(frame.data, len(frame.data))
        image = AppKit.NSImage.alloc().initWithData_(data)
        return image is not None and self.set_image(image)

    def set_image(self, image):
        if self._closed:
            return False
        self.image_view.setImage_(image)
        self.set_status(tr('Screen is live'))
        return True

    def set_status(self, text):
        self.retry_target.action = None
        self.retry.setHidden_(True)
        self.status.setStringValue_(text)

    def show_failure(self, text, retry):
        self.clear()
        self.set_status(text)
        self.retry_target.action = retry
        self.retry.setHidden_(False)

    def clear(self):
        self.image_view.setImage_(None)
        self.set_status(tr('Screen view stopped'))

    def toggle_expanded(self):
        if self._closed:
            return
        frame = self.window.frame()
        if self._expanded:
            self.window.setFrame_display_(self._small_frame, True)
        else:
            self._small_frame = frame
            self.window.setContentSize_((800, 520))
        self._expanded = not self._expanded

    def close(self):
        if not self._closed:
            self.window.close()
            self._did_close()

    def _did_close(self):
        if self._closed:
            return
        self._closed = True
        self.clear()
        callback, self._on_close = self._on_close, None
        if callback is not None:
            callback()
