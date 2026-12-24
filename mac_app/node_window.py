"""The Node's local maintenance shell, isolated from Full-mode controllers."""

import AppKit
import weakref

from core.i18n import N_, tr


class _Action(AppKit.NSObject):
    def fire_(self, sender):
        callback = self.callback()
        if callback is not None:
            callback()


class NodeWindow:
    def __init__(self, session, *, restart=None):
        self.session = session
        self.restart = restart
        self._actions = []
        self._callbacks = []
        self._confirmation = None
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 720, 660),
            AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable |
            AppKit.NSWindowStyleMaskMiniaturizable | AppKit.NSWindowStyleMaskResizable,
            AppKit.NSBackingStoreBuffered, False)
        self.window.setTitle_(tr("Overview"))
        self.window.setMinSize_(AppKit.NSMakeSize(640, 560))
        self.window.setReleasedWhenClosed_(False)
        content = self.window.contentView()
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(content.bounds())
        scroll.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        scroll.setHasVerticalScroller_(True)
        scroll.setHasHorizontalScroller_(False)
        content.addSubview_(scroll)
        self.body = AppKit.NSStackView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 672, 640))
        self.body.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
        self.body.setAlignment_(AppKit.NSLayoutAttributeLeading)
        self.body.setDistribution_(AppKit.NSStackViewDistributionFill)
        self.body.setSpacing_(12)
        self.body.setEdgeInsets_(AppKit.NSEdgeInsetsMake(24, 28, 28, 28))
        self.body.setTranslatesAutoresizingMaskIntoConstraints_(False)
        scroll.setDocumentView_(self.body)
        clip = scroll.contentView()
        AppKit.NSLayoutConstraint.activateConstraints_([
            self.body.leadingAnchor().constraintEqualToAnchor_(clip.leadingAnchor()),
            self.body.trailingAnchor().constraintEqualToAnchor_(clip.trailingAnchor()),
            self.body.topAnchor().constraintEqualToAnchor_(clip.topAnchor()),
            self.body.heightAnchor().constraintGreaterThanOrEqualToAnchor_(clip.heightAnchor()),
        ])
        self.title = self._label(tr("Overview"), heading=True)
        switch_row = AppKit.NSStackView.alloc().init()
        switch_row.setSpacing_(12)
        self.leave_label = AppKit.NSTextField.labelWithString_(tr("Node mode"))
        self.leave_button = AppKit.NSSwitch.alloc().init()
        leave_action = self._action(self._begin_leave)
        self.leave_button.setTarget_(leave_action)
        self.leave_button.setAction_("fire:")
        self.leave_button.setIdentifier_('overview-control-node')
        switch_row.addArrangedSubview_(self.leave_label)
        switch_row.addArrangedSubview_(self.leave_button)
        self.recovery_button = self._button(tr("Review recovery options…"), self._begin_leave, parent=switch_row)
        self.body.addArrangedSubview_(switch_row)
        self.following = self._label(tr("Settings follow the paired computer."))
        self.status = self._label("")
        self.permissions = self._section(tr("Permissions"),
            tr("Permissions belong to this computer. A parent cannot grant or restore them."))
        self.displays = self._section(tr("Displays"),
            tr("These displays are reported by this computer. Parent settings cannot replace physical display facts."))
        self.parent_link = self._section(tr("Parent link"), "")
        self.pause_button = self._button(tr("Pause incoming control"), self._pause)
        self.release_button = self._button(tr("Release input now"), self._release)
        self.confirmation = AppKit.NSStackView.alloc().initWithFrame_(AppKit.NSZeroRect)
        self.confirmation.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
        self.confirmation.setAlignment_(AppKit.NSLayoutAttributeLeading)
        self.confirmation.setSpacing_(8)
        self.body.addArrangedSubview_(self.confirmation)
        self._label(tr("Leaving revokes this parent's management here, even offline. Choose the preferences to keep. "
                       "Pairing permissions and physical displays are never restored from a preference snapshot."), parent=self.confirmation)
        self.keep_button = self._button(tr("Leave and keep current settings"), lambda: self._confirm_leave("keep"), parent=self.confirmation)
        self.restore_button = self._button(tr("Leave and restore earlier settings"), lambda: self._confirm_leave("restore"), parent=self.confirmation)
        self.defaults_button = self._button(tr("Recover using safe defaults"), lambda: self._confirm_leave("defaults"), parent=self.confirmation)
        self.cancel_button = self._button(tr("Cancel"), self._cancel_leave, parent=self.confirmation)
        self.confirmation.setHidden_(True)
        self.feedback = self._label("")
        spacer = AppKit.NSView.alloc().init()
        spacer.setContentHuggingPriority_forOrientation_(1, AppKit.NSLayoutConstraintOrientationVertical)
        self.body.addArrangedSubview_(spacer)
        self.refresh()

    def _label(self, text, heading=False, parent=None):
        label = AppKit.NSTextField.wrappingLabelWithString_(text)
        label.setFont_(AppKit.NSFont.systemFontOfSize_weight_(18 if heading else 13,
            AppKit.NSFontWeightSemibold if heading else AppKit.NSFontWeightRegular))
        label.setTextColor_(AppKit.NSColor.labelColor())
        label.setSelectable_(True)
        label.setTranslatesAutoresizingMaskIntoConstraints_(False)
        stack = parent or self.body
        stack.addArrangedSubview_(label)
        label.widthAnchor().constraintEqualToAnchor_constant_(self.body.widthAnchor(), -56).setActive_(True)
        return label

    def _section(self, title, explanation):
        self._label(title, heading=True)
        if explanation:
            self._label(explanation)
        return self._label("")

    def _action(self, callback):
        action = _Action.alloc().init()
        # Keep owner cycles visible to Python's collector, out of the native target.
        self._callbacks.append(callback)
        action.callback = weakref.ref(callback)
        self._actions.append(action)
        return action

    def _button(self, title, callback, parent=None):
        action = self._action(callback)
        button = AppKit.NSButton.buttonWithTitle_target_action_(title, action, "fire:")
        button.setBezelStyle_(AppKit.NSBezelStyleRounded)
        button.setAccessibilityLabel_(title)
        (parent or self.body).addArrangedSubview_(button)
        return button

    @staticmethod
    def _identity(view):
        return view.get("role"), view.get("parent_id"), view.get("generation")

    def _call(self, method, *args, **kwargs):
        try:
            getattr(self.session, method)(*args, **kwargs)
        except Exception:
            self.feedback.setStringValue_(tr("The change could not be saved. Try again here."))
            self.refresh()
            return False
        self.feedback.setStringValue_("")
        self.refresh()
        return True

    def _pause(self):
        self._call("resume" if self.session.view().get("paused") else "pause")

    def _release(self):
        self._call("emergency_release")

    def _begin_leave(self):
        self._confirmation = self._identity(self.session.view())
        self.confirmation.setHidden_(False)
        self.refresh()

    def _cancel_leave(self):
        self._confirmation = None
        self.confirmation.setHidden_(True)

    def _confirm_leave(self, choice):
        view = self.session.view()
        if self._confirmation is None or self._identity(view) != self._confirmation:
            self._cancel_leave()
            self.feedback.setStringValue_(tr("The membership changed. Review the current parent before leaving."))
            return
        if choice == "restore" and not view.get("restore_available"):
            return
        if choice == "defaults" and view.get("role") != "recovery":
            return
        if self._call("leave", choice=choice):
            self._cancel_leave()
            if self.restart is not None and self.session.view().get("role") == "full":
                self.restart()

    def window_active(self):
        return (self.window.isVisible() and not self.window.isMiniaturized()
                and bool(self.window.occlusionState() & AppKit.NSWindowOcclusionStateVisible))

    def refresh_tick(self):
        if self.window_active():
            self.refresh()
        else:
            # Permission/display reconciliation protects live input even with Settings closed.
            self._refresh_input()

    def _refresh_input(self):
        runtime = getattr(self.session, 'input_runtime', None)
        if runtime is not None:
            try:
                runtime.refresh()
            except (OSError, ValueError, RuntimeError):
                runtime.release()
                self.feedback.setStringValue_(tr('Node input could not start. Remote control is stopped.'))

    def refresh(self):
        self._refresh_input()
        view = self.session.view()
        role = view.get("role", "recovery")
        recovery = role == "recovery"
        parent = view.get("parent_name") or view.get("parent_id")
        self.following.setHidden_(role != "node")
        self.following.setStringValue_(tr('Settings follow {name}.').format(name=view['parent_name'])
                                       if view.get('parent_name') else tr("Settings follow the paired computer."))
        self.status.setStringValue_(tr("Management was revoked locally. Full Beamer is available at the next start.") if role == "full" else str(view.get("status") or (
            tr("Node settings need local recovery. Remote control is stopped.") if recovery
            else tr("Paused locally") if view.get("paused") else tr("Parent offline · using the last acknowledged revision"))))
        self.permissions.setStringValue_("\n".join((tr(str(name)) for name in view.get("permissions") or (N_("No local permissions reported."),))))
        self.displays.setStringValue_("\n".join(map(str, view.get("displays") or (tr("No displays reported. Routes stay paused."),))))
        self.parent_link.setStringValue_(tr("Parent: {parent}\nMembership: {generation} · Revision: {revision}").format(
            parent=parent or tr("Unavailable"), generation=view.get("generation", "—"), revision=view.get("revision", "—")))
        self.pause_button.setTitle_(tr("Resume locally") if view.get("paused") else tr("Pause incoming control"))
        self.pause_button.setEnabled_(role == "node")
        self.release_button.setEnabled_(role != "full")
        self.leave_button.setEnabled_(role != "full")
        caption = tr("Node recovery") if recovery else tr("Node mode")
        self.leave_label.setStringValue_(caption)
        self.leave_button.setAccessibilityLabel_(caption)
        self.leave_button.setState_(int(role == "node"))
        self.leave_button.setHidden_(recovery)
        self.recovery_button.setHidden_(not recovery)
        self.keep_button.setEnabled_(role == "node")
        self.restore_button.setEnabled_(role == "node" and bool(view.get("restore_available")))
        self.defaults_button.setHidden_(not recovery)


class BeamerNodeWindowDelegate(AppKit.NSObject):
    def timer_(self, timer):
        self.shell.refresh_tick()

    def open_(self, sender):
        self.shell.refresh()
        self.shell.window.makeKeyAndOrderFront_(None)

    def windowDidDeminiaturize_(self, notification):
        self.shell.refresh()

    def status_(self, sender):
        event = AppKit.NSApplication.sharedApplication().currentEvent()
        if (event is not None and (event.type() == AppKit.NSEventTypeRightMouseUp
                or event.modifierFlags() & AppKit.NSEventModifierFlagControl)):
            self.status.popUpStatusItemMenu_(self.status_menu)
        else:
            self.open_(sender)

    def release_(self, sender):
        self.shell._release()

    def about_(self, sender):
        AppKit.NSApplication.sharedApplication().orderFrontStandardAboutPanel_(sender)

    def quit_(self, sender):
        close_runtime = getattr(self, 'close_runtime', None)
        if close_runtime is not None:
            close_runtime()
        close = getattr(self.shell.session, "close", None)
        if close is not None:
            close()
        AppKit.NSApplication.sharedApplication().terminate_(None)


def _item(menu, title, action, target, key=""):
    item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
    item.setTarget_(target)
    menu.addItem_(item)
    return item


def run(session, hidden=False):
    """Construct only the Node shell. The caller owns the single-instance lease."""
    app = AppKit.NSApplication.sharedApplication()
    from node_input import configure
    runtime = configure(session)
    delegate = BeamerNodeWindowDelegate.alloc().init()
    delegate.close_runtime = runtime.close
    def restart():
        from core.node_receiver_runtime import launch_again
        launch_again(session.path)
        delegate.quit_(None)
    delegate.shell = NodeWindow(session, restart=restart)
    delegate.shell.window.setDelegate_(delegate)
    main = AppKit.NSMenu.alloc().initWithTitle_("Beamer")
    root = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Beamer", None, "")
    main.addItem_(root)
    menu = AppKit.NSMenu.alloc().initWithTitle_("Beamer")
    root.setSubmenu_(menu)
    _item(menu, tr("About Beamer"), "about:", delegate)
    close = _item(menu, tr("Close window"), "performClose:", delegate.shell.window, "w")
    close.setKeyEquivalentModifierMask_(AppKit.NSEventModifierFlagCommand)
    _item(menu, tr("Quit Beamer"), "quit:", delegate, "q")
    app.setMainMenu_(main)
    status = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSVariableStatusItemLength)
    image = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("display", tr("Beamer Node"))
    image.setTemplate_(True)
    status.button().setImage_(image)
    status_menu = AppKit.NSMenu.alloc().initWithTitle_(tr("Beamer Node"))
    _item(status_menu, tr("Overview"), "open:", delegate)
    _item(status_menu, tr("Release input now"), "release:", delegate)
    status_menu.addItem_(AppKit.NSMenuItem.separatorItem())
    _item(status_menu, tr("Quit Beamer"), "quit:", delegate)
    delegate.status = status
    delegate.status_menu = status_menu
    status.button().setTarget_(delegate)
    status.button().setAction_("status:")
    status.button().sendActionOn_(AppKit.NSEventMaskLeftMouseUp | AppKit.NSEventMaskRightMouseUp)
    timer = AppKit.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(1, delegate, "timer:", None, True)
    from instance_signal import InstanceSignalServer, instance_socket_path
    from PyObjCTools import AppHelper
    import threading
    listener = InstanceSignalServer(instance_socket_path(),
        lambda: AppHelper.callAfter(delegate.open_, None),
        quit=lambda: AppHelper.callAfter(delegate.quit_, None))
    listener_thread = threading.Thread(target=listener.serve_forever, daemon=True)
    listener_thread.start()
    if not hidden or session.view().get("role") == "recovery":
        delegate.shell.window.makeKeyAndOrderFront_(None)
    try:
        app.run()
    finally:
        listener.close()
        listener_thread.join(1)
        timer.invalidate()
        AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(status)
        runtime.close()
    return 0
