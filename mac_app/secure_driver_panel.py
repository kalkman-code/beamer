import AppKit

from core import secure_driver
from core.i18n import tr
import theme
import widgets
from app_timer import AppTimer


class SecureDriverPanel:
    def __init__(self, screen, *, timer=AppTimer, on_close=None):
        self.model = screen
        self.shown = None
        self.buttons = {}
        self.on_close = on_close
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (460, 220)), AppKit.NSWindowStyleMaskTitled, AppKit.NSBackingStoreBuffered, False)
        self.window.setReleasedWhenClosed_(False)
        self.window.setTitle_(tr("Secure input"))
        body = widgets.stack(spacing=12)
        body.setDetachesHiddenViews_(True)
        self.title = widgets.Label(screen.name, theme.TYPE["body"], 600, wrap=True)
        self.text = widgets.Label("", theme.TYPE["note"], ink="ink_2", wrap=True)
        self.digits = widgets.Label("", theme.TYPE["readout"], 700, mono=True, ink="ink")
        self.actions = widgets.stack(vertical=False, spacing=8)
        for label in (self.title, self.text, self.digits):
            widgets.add(body, label.view)
        body.addArrangedSubview_(self.actions)
        self.window.contentView().addSubview_(body)
        widgets.pin(body, self.window.contentView(), (20, 20, 20, 20))
        body.widthAnchor().constraintEqualToConstant_(420).setActive_(True)
        self.refresh()
        self.timer = timer(lambda _timer: self.refresh(), 0.1)

    def show(self):
        self.timer.start()
        self.window.center()
        self.window.makeKeyAndOrderFront_(None)

    def refresh(self):
        if self.window is None:
            return
        shown = self.model.screen()
        if shown == self.shown:
            return
        self.shown = shown
        self.text.set(shown.text)
        self.digits.set(shown.digits)
        self.digits.view.setHidden_(not shown.digits)
        self.digits.view.setAccessibilityLabel_(
            tr("Pairing digits {digits}").format(digits=" ".join(shown.digits.replace(" ", ""))))
        for button in self.buttons.values():
            self.actions.removeArrangedSubview_(button.view)
            button.view.removeFromSuperview()
        self.buttons = {}
        for action, title in shown.actions:
            button = self.buttons[action] = widgets.action_button(title, lambda action=action: self.act(action))
            self.actions.addArrangedSubview_(button.view)
        self.buttons[secure_driver.LEAVE].view.setKeyEquivalent_("\x1b")

    def act(self, action):
        self.model.act(action, self.shown)
        if self.model.closed:
            self.close()
        else:
            self.refresh()

    def close(self):
        if self.window is None:
            return
        self.model.close()
        self.timer.stop()
        window, self.window = self.window, None
        window.orderOut_(None)
        window.close()
        if self.on_close is not None:
            self.on_close()


def open_panel(identity, entry, name, *, on_close=None, **options):
    panel = SecureDriverPanel(secure_driver.DriverApprovalScreen(identity, entry, name, **options), on_close=on_close)
    panel.show()
    return panel
