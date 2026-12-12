"""Non-activating laser marker. Construct and call only on the AppKit thread."""

import AppKit


class LaserPanel(AppKit.NSPanel):
    def canBecomeKeyWindow(self):
        return False

    def canBecomeMainWindow(self):
        return False


class LaserOverlay:
    SIZE = 20.0

    def __init__(self):
        self.panel = None

    @staticmethod
    def position():
        point = AppKit.NSEvent.mouseLocation()
        return point.x, point.y

    def show_at(self, point):
        if self.panel is None:
            panel = LaserPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                ((0, 0), (self.SIZE, self.SIZE)),
                AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
                AppKit.NSBackingStoreBuffered, False)
            panel.setReleasedWhenClosed_(False)
            panel.setLevel_(AppKit.NSStatusWindowLevel)
            panel.setOpaque_(False)
            panel.setHasShadow_(False)
            panel.setBackgroundColor_(AppKit.NSColor.clearColor())
            panel.setIgnoresMouseEvents_(True)
            panel.setHidesOnDeactivate_(False)
            panel.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                                        | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
                                        | AppKit.NSWindowCollectionBehaviorIgnoresCycle
                                        | AppKit.NSWindowCollectionBehaviorStationary)
            view = panel.contentView()
            view.setWantsLayer_(True)
            layer = view.layer()
            layer.setCornerRadius_(self.SIZE / 2)
            layer.setBackgroundColor_(AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                1.0, 0.12, 0.12, 0.88).CGColor())
            layer.setBorderWidth_(2.0)
            layer.setBorderColor_(AppKit.NSColor.whiteColor().CGColor())
            self.panel = panel
        self.panel.setFrameOrigin_((point[0] - self.SIZE / 2, point[1] - self.SIZE / 2))
        if not self.panel.isVisible():
            self.panel.orderFrontRegardless()

    def hide(self):
        if self.panel is not None:
            self.panel.orderOut_(None)

    def close(self):
        if self.panel is not None:
            self.panel.orderOut_(None)
            self.panel.close()
            self.panel = None
