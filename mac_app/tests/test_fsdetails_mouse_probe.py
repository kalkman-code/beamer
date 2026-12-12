"""Read-only native mouse admission diagnosis; no product changes."""

import json
import unittest

import test_nd1_rows as nd


class MouseAdmissionProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        nd.ND1RowsTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        nd.ND1RowsTests.tearDownClass.__func__(cls)

    def snapshot(self, name, phase, button, opened, calls):
        event = nd.mouse(self.window, button, nd.AppKit.NSEventTypeLeftMouseDown)
        point = event.locationInWindow()
        root = self.window.contentView().superview()
        hit = root.hitTest_(point)
        current = nd.AppKit.NSApplication.sharedApplication().currentEvent()
        ancestors = []
        view = button
        while view is not None:
            rect = view.convertRect_toView_(view.bounds(), None)
            ancestors.append(dict(kind=type(view).__name__, rect=nd.rect_values(rect),
                                  hidden=bool(view.isHidden()),
                                  visible=nd.rect_values(view.visibleRect())))
            view = view.superview()
        print(json.dumps(dict(probe=name, phase=phase, point=[point.x, point.y],
                              hit=type(hit).__name__ if hit is not None else None,
                              button_hit=hit == button, enabled=bool(button.isEnabled()),
                              window_number=self.window.windowNumber(),
                              event_window_number=event.windowNumber(),
                              event_has_window=event.window() is not None,
                              event_owns_window=event.window() == self.window,
                              cell_hit=button.cell().hitTestForEvent_inRect_ofView_(event, button.bounds(), button),
                              action=str(button.action()), target=type(button.target()).__name__,
                              current_event_type=current.type() if current is not None else None,
                              opened=opened(), callback_calls=len(calls),
                              button_state=button.state(), ancestors=ancestors)), flush=True)

    def probe(self, name, wrapper, opened):
        button = wrapper.view
        calls = []
        original = wrapper.target.callback

        def record(sender):
            calls.append(1)
            return original(sender)

        wrapper.target.callback = record
        try:
            button.scrollRectToVisible_(button.bounds())
            nd.settle(self.window)
            self.snapshot(name, "nd1-before", button, opened, calls)
            nd.click(self.window, button)
            nd.settle(self.window)
            self.snapshot(name, "nd1-after", button, opened, calls)
            ancestor = button.superview()
            while ancestor is not None:
                if isinstance(ancestor, nd.AppKit.NSScrollView):
                    document = ancestor.documentView()
                    document.scrollRectToVisible_(button.convertRect_toView_(button.bounds(), document))
                ancestor = ancestor.superview()
            nd.settle(self.window)
            self.snapshot(name, "ancestor-reveal-before", button, opened, calls)
            nd.click(self.window, button)
            nd.settle(self.window)
            self.snapshot(name, "ancestor-reveal-after", button, opened, calls)
            down = nd.mouse(self.window, button, nd.AppKit.NSEventTypeLeftMouseDown)
            up = nd.mouse(self.window, button, nd.AppKit.NSEventTypeLeftMouseUp)
            nd.AppKit.NSApplication.sharedApplication().postEvent_atStart_(up, True)
            self.window.sendEvent_(down)
            self.window.sendEvent_(up)
            nd.settle(self.window)
            self.snapshot(name, "window-dispatch-after", button, opened, calls)
            from Foundation import NSDate
            app = nd.AppKit.NSApplication.sharedApplication()
            app.postEvent_atStart_(up, False)
            app.postEvent_atStart_(down, True)
            admitted = app.nextEventMatchingMask_untilDate_inMode_dequeue_(
                nd.AppKit.NSEventMaskLeftMouseDown, NSDate.dateWithTimeIntervalSinceNow_(.1),
                nd.AppKit.NSDefaultRunLoopMode, True)
            self.assertIsNotNone(admitted)
            watchdog = nd.threading.Timer(3, lambda: nd.os._exit(124))
            watchdog.daemon = True
            watchdog.start()
            try:
                app.sendEvent_(admitted)
            finally:
                watchdog.cancel()
            nd.settle(self.window)
            self.snapshot(name, "app-queue-dispatch-after", button, opened, calls)
            self.assertTrue(self.window.makeFirstResponder_(button))
            key_events = [nd.AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
                kind, (0, 0), 0, 0, self.window.windowNumber(), None, " ", " ", False, 49)
                for kind in (nd.AppKit.NSEventTypeKeyDown, nd.AppKit.NSEventTypeKeyUp)]
            before = len(calls)
            self.window.sendEvent_(key_events[0])
            self.window.sendEvent_(key_events[1])
            nd.settle(self.window)
            self.snapshot(name, "space-window-dispatch-after", button, opened, calls)
            print(json.dumps(dict(probe=name, phase="space-window-callback-delta",
                                  callbacks=len(calls) - before)), flush=True)
            before = len(calls)
            button.keyDown_(key_events[0])
            button.keyUp_(key_events[1])
            nd.settle(self.window)
            self.snapshot(name, "space-responder-dispatch-after", button, opened, calls)
            print(json.dumps(dict(probe=name, phase="space-responder-callback-delta",
                                  callbacks=len(calls) - before)), flush=True)
        finally:
            wrapper.target.callback = original

    def test_mouse_admission(self):
        self.window.setFrame_display_(((100000, 100000), (640, 900)), False)
        self.control._select_page("crossing")
        page = self.control.crossing_page
        page.show_extras(False)
        nd.settle(self.window)
        self.probe("Crossing routes by computer", page.other_ways_button,
                   lambda: not page.other_ways_box.isHidden())
        disclosure = self.control.ways_explained
        self.probe("How to edit edges", disclosure.feature_button,
                   lambda: disclosure.grouped_row.is_open)
