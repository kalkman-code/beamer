"""Non-activating Mac screen numbers, in Quartz enumeration order like the Crossing map."""

import AppKit
from PyObjCTools import AppHelper

import desktop_mac
import theme
import widgets
from core import screen_identification as identify
from core.return_edge import Rect


class ScreenNumberView(AppKit.NSView):
    def drawRect_(self, dirty):
        bounds = self.bounds()
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            bounds, theme.RADIUS["keycap"], theme.RADIUS["keycap"])
        theme.colour("panel").setFill()
        path.fill()
        text = widgets.attributed(self.number, min(theme.TYPE["code"], bounds.size.height * .6),
                                  weight=600, ink="ink", mono=True)
        size = text.size()
        text.drawInRect_(AppKit.NSMakeRect((bounds.size.width - size.width) / 2,
                                          (bounds.size.height - size.height) / 2,
                                          size.width, size.height))


class ScreenIdentifier:
    def __init__(self):
        self.panels = []
        self.serial = 0

    def show(self):
        self.hide()
        serial = self.serial
        screens = {int(screen.deviceDescription()["NSScreenNumber"]): screen
                   for screen in AppKit.NSScreen.screens()}
        try:
            for index, display_id in enumerate(desktop_mac.display_ids()):
                screen = screens.get(int(display_id))
                if screen is None:
                    continue
                frame = screen.frame()
                x, y, w, h = identify.badge(Rect(frame.origin.x, frame.origin.y,
                                                frame.size.width, frame.size.height))
                panel = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                    AppKit.NSMakeRect(x, y, w, h),
                    AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
                    AppKit.NSBackingStoreBuffered, False)
                panel.setReleasedWhenClosed_(False)
                self.panels.append(panel)
                panel.setLevel_(AppKit.NSStatusWindowLevel)
                panel.setOpaque_(False)
                panel.setBackgroundColor_(AppKit.NSColor.clearColor())
                panel.setHasShadow_(False)
                panel.setIgnoresMouseEvents_(True)
                panel.setHidesOnDeactivate_(False)
                panel.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                    | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
                    | AppKit.NSWindowCollectionBehaviorIgnoresCycle
                    | AppKit.NSWindowCollectionBehaviorStationary)
                view = ScreenNumberView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, w, h))
                view.number = identify.label(str(index))
                panel.setContentView_(view)
                panel.orderFrontRegardless()
        except Exception:
            self.hide()
            raise
        AppHelper.callLater(identify.DURATION_MS / 1000, lambda: serial == self.serial and self.hide())

    def hide(self):
        self.serial += 1
        for panel in self.panels:
            panel.orderOut_(None)
            panel.close()
        self.panels.clear()
