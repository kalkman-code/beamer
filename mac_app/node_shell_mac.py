"""Native Node controls, independent of the Full capture and settings shell."""

import AppKit
from Foundation import NSObject
from types import SimpleNamespace
import objc

from core import display_identity, node_receiver_runtime as node_mode, peerlist, protocol
from core.i18n import tr


def _label(text):
    label = AppKit.NSTextField.wrappingLabelWithString_(text)
    label.setFont_(AppKit.NSFont.systemFontOfSize_(13))
    return label


def _confirm(text):
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_(tr('Node mode'))
    alert.setInformativeText_(text)
    alert.addButtonWithTitle_(tr('Leave Node mode and restart'))
    alert.addButtonWithTitle_(tr('Cancel'))
    return alert.runModal() == AppKit.NSAlertFirstButtonReturn


class _BeamerNodeSettingsPanel(NSObject):
    @objc.python_method
    def build(self, title):
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 520, 380), AppKit.NSWindowStyleMaskTitled |
            AppKit.NSWindowStyleMaskClosable | AppKit.NSWindowStyleMaskMiniaturizable,
            AppKit.NSBackingStoreBuffered, False)
        self.window.setReleasedWhenClosed_(False)
        self.window.setTitle_(title)
        self.stack = AppKit.NSStackView.alloc().init()
        self.stack.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
        self.stack.setAlignment_(AppKit.NSLayoutAttributeLeading)
        self.stack.setSpacing_(16)
        self.stack.setEdgeInsets_((24, 24, 24, 24))
        self.stack.setFrame_(self.window.contentView().bounds())
        self.stack.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        self.window.contentView().addSubview_(self.stack)

    @objc.python_method
    def button(self, text, selector):
        button = AppKit.NSButton.buttonWithTitle_target_action_(text, self, selector)
        self.stack.addArrangedSubview_(button)
        return button

    @objc.python_method
    def show(self):
        self.window.center()
        self.window.makeKeyAndOrderFront_(None)


class NodeWindow(_BeamerNodeSettingsPanel):
    def __new__(cls, runtime, *, restart, confirm=None):
        return cls.alloc().init()

    @objc.python_method
    def __init__(self, runtime, *, restart, confirm=None):
        self.runtime, self.restart = runtime, restart
        self.confirm = confirm or _confirm
        self.build(tr('Overview'))
        self.leave_button = self.button(tr('Node mode'), 'leave:')
        self.leave_button.setButtonType_(AppKit.NSButtonTypeSwitch)
        self.leave_button.setIdentifier_('overview-control-node')
        self.status = _label('')
        self.stack.addArrangedSubview_(self.status)
        # The parent's values fill these once it shares them; until then they stay hidden, so the
        # local values never pass for the parent's.
        self.waiting = _label('')
        self.stack.addArrangedSubview_(self.waiting)
        self._preference_rows = []
        values = node_mode.LOCAL_DEFAULTS
        self.pointer = self.speed(tr('Pointer speed'), values['pointer_speed'])
        self.scroll = self.speed(tr('Scroll speed'), values['scroll_speed'])
        self.reverse = AppKit.NSButton.checkboxWithTitle_target_action_(tr('Reverse scrolling'), self, 'localChanged:')
        self.stack.addArrangedSubview_(self.reverse)
        self._preference_rows.append(self.reverse)
        for control in (self.pointer, self.scroll, self.reverse):
            control.setEnabled_(False)
        self.pause_button = self.button(tr('Pause Node'), 'pause:')
        self.refresh()

    @objc.python_method
    def speed(self, title, value):
        row = AppKit.NSStackView.alloc().init()
        row.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationHorizontal)
        row.setSpacing_(16)
        row.addArrangedSubview_(_label(title))
        slider = AppKit.NSSlider.sliderWithValue_minValue_maxValue_target_action_(value, 0.25, 4.0, self, 'localChanged:')
        slider.setFrameSize_((240, 24))
        slider.setAccessibilityLabel_(title)
        row.addArrangedSubview_(slider)
        self.stack.addArrangedSubview_(row)
        self._preference_rows.append(row)
        return slider

    def localChanged_(self, sender):
        self.runtime.set_local(pointer_speed=self.pointer.doubleValue(), scroll_speed=self.scroll.doubleValue(),
                               reverse_scroll=bool(self.reverse.state()))

    def pause_(self, sender):
        self.runtime.pause(not self.runtime.state()['paused'])
        self.refresh()

    def leave_(self, sender):
        if self.confirm(tr('Stop parent control and restart Beamer in Full mode? Your settings and paired computers stay saved.')):
            self.runtime.leave()
            self.leave_button.setState_(AppKit.NSControlStateValueOff)
            self.restart()
        else:
            self.leave_button.setState_(AppKit.NSControlStateValueOn)

    @objc.python_method
    def refresh(self):
        self.runtime.refresh()
        state = self.runtime.state()
        if state['role'] != 'node':
            return
        settings = self.runtime._cached_settings
        hide = settings.get('hide_addresses', False)
        raw_name = self.runtime.parent_name()
        name, _ = display_identity.present(raw_name, '', hide=hide, neutral=tr('Approved parent'))
        following = tr('Settings follow {name}.').format(name=name)
        hosts = (peer.get('host') for peer in settings.get('peers', ()))
        status = (tr('Paused locally.') if state['paused'] else
                  display_identity.redact(tr(self.runtime.detail), hide, (raw_name, *hosts)))
        self.status.setStringValue_(f'{following} {status}'.strip())
        values = self.runtime.parent_values
        self.waiting.setStringValue_(tr('Waiting for {name}…').format(name=name))
        self.waiting.setHidden_(values is not None)
        for row in self._preference_rows:
            row.setHidden_(values is None)
        if values is not None:
            self.pointer.setDoubleValue_(values['pointer_speed'])
            self.scroll.setDoubleValue_(values['scroll_speed'])
            self.reverse.setState_(int(values['reverse_scroll']))
        self.leave_button.setState_(AppKit.NSControlStateValueOn)
        self.pause_button.setTitle_(tr('Resume Node') if state['paused'] else tr('Pause Node'))


class ManagementWindow(_BeamerNodeSettingsPanel):
    def __new__(cls, path, peer, parent_state, *, send):
        return cls.alloc().init()

    @objc.python_method
    def __init__(self, path, peer, parent_state, *, send):
        self.peer, self.parent_state = protocol.peer_id_text(peer), parent_state
        self.send = send
        self.path = path
        self.build(tr('Node mode'))
        self.status = _label('')
        self.stack.addArrangedSubview_(self.status)
        self.input_check = AppKit.NSButton.checkboxWithTitle_target_action_('', self, 'inputPolicyChanged:')
        self.clipboard_check = AppKit.NSButton.checkboxWithTitle_target_action_('', self, None)
        self.stack.addArrangedSubview_(self.input_check)
        self.stack.addArrangedSubview_(self.clipboard_check)
        self.apply_button = self.button(tr('Apply parent policy'), 'apply:')
        self._shown_state = None
        self.refresh()

    @objc.python_method
    def refresh(self):
        settings = node_mode._read(self.path)
        self.name = (peerlist.label_for(settings.get('peers', ()), peer_id=self.peer,
                                       hide=settings.get('hide_addresses', False)) or tr('Computer'))
        self.window.setTitle_(tr('Beamer · Node mode · {name}').format(name=self.name))
        self.input_check.setTitle_(tr('Allow this computer to control {name}').format(name=self.name))
        self.clipboard_check.setTitle_(tr('Share this computer’s clipboard with {name} while controlling it').format(name=self.name))
        self.apply_button.setTitle_(tr("Send permissions to {name}").format(name=self.name))
        state = self.parent_state.nodes.get(self.peer)
        enabled = state is not None and not state['paused']
        for control in (self.input_check, self.clipboard_check, self.apply_button):
            control.setEnabled_(enabled)
        if state is None:
            self.status.setStringValue_(tr('To manage {name}, approve this computer as its parent there first.').format(name=self.name))
            return
        self.status.setStringValue_(tr('{name}: {status}, policy {revision}.').format(name=self.name,
            status=tr('paused locally') if state['paused'] else tr('last acknowledged'), revision=state['revision']))
        if state != self._shown_state:
            self.input_check.setState_(int('input' in state['policy']['capabilities']))
            self.clipboard_check.setState_(int('clipboard' in state['policy']['capabilities']))
            self._shown_state = state.copy()
        self.clipboard_check.setEnabled_(enabled and bool(self.input_check.state()))

    def inputPolicyChanged_(self, sender):
        if not self.input_check.state():
            self.clipboard_check.setState_(0)
        self.clipboard_check.setEnabled_(bool(self.input_check.state()) and self.apply_button.isEnabled())

    def apply_(self, sender):
        capabilities = [name for name, control in (('input', self.input_check), ('clipboard', self.clipboard_check))
                        if bool(control.state())]
        message = protocol.settings_msg(self.parent_state.policy(self.peer, capabilities))
        self.status.setStringValue_(tr('Waiting for Node acknowledgement.') if self.send(self.peer, message)
                                   else tr('Node is offline. No policy was changed.'))


def install_window_menu():
    menu = AppKit.NSMenu.alloc().initWithTitle_('Beamer')
    window_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(tr('Window'), None, '')
    window_menu = AppKit.NSMenu.alloc().initWithTitle_(tr('Window'))
    close = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(tr('Close Window'), 'performClose:', 'w')
    close.setKeyEquivalentModifierMask_(AppKit.NSEventModifierFlagCommand)
    window_menu.addItem_(close)
    window_item.setSubmenu_(window_menu)
    menu.addItem_(window_item)
    AppKit.NSApplication.sharedApplication().setMainMenu_(menu)
    return close


def run(path, *, app_version, restart, hidden=False):
    import clipboard_mac
    import desktop_mac
    import input_injector_mac
    import no_unlock
    import rumps
    from app_timer import AppTimer
    parts = SimpleNamespace(injector=input_injector_mac, desktop=desktop_mac,
                            clipboard=clipboard_mac, unlock=no_unlock)
    runtime = node_mode.NodeRuntime(path, platform='macos', app_version=app_version, parts=parts)
    panel = NodeWindow(runtime, restart=restart)
    install_window_menu()
    def quit_node(_sender=None):
        try:
            runtime.stop()
        finally:
            rumps.quit_application()
    app = rumps.App('Beamer', title='', quit_button=None)
    image = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_('display.2', tr('Beamer Node'))
    image.setTemplate_(True)
    app._icon_nsimage = image
    app.menu = [rumps.MenuItem(tr('Overview'), callback=lambda _: panel.show()),
                rumps.MenuItem(tr('Quit Beamer'), callback=quit_node)]
    timer = AppTimer(lambda _: panel.refresh(), 1)
    runtime.start()
    timer.start()
    from instance_signal import InstanceSignalServer, instance_socket_path
    from PyObjCTools import AppHelper
    import threading
    listener = InstanceSignalServer(instance_socket_path(), lambda: AppHelper.callAfter(panel.show),
        quit=lambda: AppHelper.callAfter(quit_node))
    listener_thread = threading.Thread(target=listener.serve_forever, daemon=True)
    listener_thread.start()
    if not hidden:
        panel.show()
    try:
        app.run()
    finally:
        listener.close()
        listener_thread.join(1)
        timer.stop()
        runtime.stop()
