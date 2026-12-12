"""The optional Home control: a small button on this screen while another machine drives it, so a
mouse with no side buttons can click its way back. Off by default."""

import AppKit
import objc

import theme
from core import peerlist
from core.i18n import tr
from widgets import callback_target

WIDTH, HEIGHT, MARGIN = 220.0, 40.0, 24.0


def label(enabled, driver):
    """The words on the control, or None while it should not be on screen."""
    if not enabled or not driver:
        return None
    return tr("Home — {name}").format(name=driver)


class _Panel(AppKit.NSPanel):
    # Clicks reach the button, but no window here ever takes the keyboard from the app in front.
    def canBecomeKeyWindow(self):
        return False

    def canBecomeMainWindow(self):
        return False


class HomePill:
    def __init__(self, controller):
        self.controller = controller
        self.panel = None
        self.button = None
        self.target = None

    @objc.python_method
    def _build(self):
        panel = _Panel.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (WIDTH, HEIGHT)),
            AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel,
            AppKit.NSBackingStoreBuffered, False)
        panel.setReleasedWhenClosed_(False)
        panel.setLevel_(AppKit.NSStatusWindowLevel)
        panel.setOpaque_(False)
        panel.setHasShadow_(True)
        panel.setBackgroundColor_(AppKit.NSColor.clearColor())
        panel.setHidesOnDeactivate_(False)
        panel.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle
            | AppKit.NSWindowCollectionBehaviorStationary)
        view = panel.contentView()
        view.setWantsLayer_(True)
        view.layer().setCornerRadius_(HEIGHT / 2)
        view.layer().setBorderWidth_(1)
        theme.tint(view.layer(), background="panel", border="edge")
        self.target = callback_target(self.go_home)
        button = AppKit.NSButton.alloc().initWithFrame_(view.bounds())
        button.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        button.setBordered_(False)
        button.setTarget_(self.target)
        button.setAction_("fire:")
        button.setFont_(theme.font(theme.TYPE["body"], 600))
        button.setContentTintColor_(theme.colour("ink"))
        button.setLineBreakMode_(AppKit.NSLineBreakByTruncatingMiddle)
        view.addSubview_(button)
        self.panel, self.button = panel, button

    @objc.python_method
    def go_home(self):
        send_home = getattr(self.controller, "send_peer_home", None)
        if send_home is not None:
            send_home()

    @objc.python_method
    def sync(self):
        cfg = self.controller.cfg
        driver = self.controller.driver_label
        if driver and getattr(cfg, "hide_addresses", False):
            driver = (peerlist.label_for(self.controller.book.peers(), peer_id=self.controller.driver, hide=True)
                      or tr("Another computer"))
        text = label(cfg.home_pill, driver)
        if text is None:
            if self.panel is not None and self.panel.isVisible():
                self.panel.orderOut_(None)
            return
        if self.panel is None:
            self._build()
        self.button.setTitle_(text)
        self.button.setToolTip_(text)
        if not self.panel.isVisible():
            self._present()

    @objc.python_method
    def _present(self):
        screen = AppKit.NSScreen.mainScreen()
        if screen is None:
            return
        area = screen.visibleFrame()
        self.panel.setFrameOrigin_((area.origin.x + (area.size.width - WIDTH) / 2, area.origin.y + MARGIN))
        self.panel.orderFrontRegardless()
