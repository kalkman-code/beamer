"""A disabled Grouped well blocks custom input as well as native controls."""
import unittest
from unittest import mock

import AppKit
import theme
import widgets
from grouped_settings import ChildWell, OptionRow


def key(window, text, code):
    return AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
        AppKit.NSEventTypeKeyDown, (0, 0), 0, 0, window.windowNumber(), None, text, text, False, code)


class ChildControlDisabling(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        AppKit.NSApplication.sharedApplication()
        theme.init_fonts()

    def setUp(self):
        self.well = ChildWell()
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (640, 800)), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        self.window.setReleasedWhenClosed_(False)
        self.addCleanup(self.window.close)
        self.window.setContentView_(self.well.view)

    def mount(self, control):
        self.well.add(OptionRow(content=control.view, child=True))
        self.window.contentView().layoutSubtreeIfNeeded()
        self.assertFalse(self.window.isVisible())

    def test_attached_well_retains_its_python_rows_after_local_owners_leave_scope(self):
        import gc
        import weakref
        from grouped_settings import SectionPanel

        panel = SectionPanel('Synthetic parent')
        parent = panel.add(OptionRow('Parent'))
        well = ChildWell()
        child = well.add(OptionRow('Child', widgets.Switch('Child switch').view, child=True))
        well_reference, child_reference = weakref.ref(well), weakref.ref(child)
        parent.add_well(well)
        self.window.setContentView_(panel.view)
        del well, child
        gc.collect()
        self.assertIsNotNone(well_reference(), 'Mounted well lost its Python owner')
        self.assertIsNotNone(child_reference(), 'Mounted row lost its Python owner')
        self.assertIs(child_reference().view.list_row_owner.view, child_reference().view)

    def test_disabled_custom_controls_refuse_real_key_events_then_work_when_enabled(self):
        changes = []
        ruler = widgets.Ruler(0, 100, (0, 100), title='Sensitivity', on_change=changes.append)
        ruler.value = 50
        segmented = widgets.Segmented([('one', 'One'), ('two', 'Two')], on_change=changes.append)
        segmented.value = 'one'
        self.mount(ruler)
        self.mount(segmented)
        self.well.set_enabled(False)
        ruler.view.keyDown_(key(self.window, AppKit.NSRightArrowFunctionKey, 124))
        segmented.cells[1][1].keyDown_(key(self.window, ' ', 49))
        self.assertEqual((ruler.value, segmented.value, changes), (50, 'one', []))
        self.assertFalse(ruler.view.accessibilityPerformIncrement())
        self.assertFalse(segmented.cells[1][1].accessibilityPerformPress())
        self.assertEqual(self.well.view.alphaValue(), 0.65)
        self.assertEqual(ruler.view.alphaValue(), 1)
        self.assertEqual(segmented.view.alphaValue(), 1)
        self.well.set_enabled(True)
        ruler.view.keyDown_(key(self.window, AppKit.NSRightArrowFunctionKey, 124))
        segmented.cells[1][1].keyDown_(key(self.window, ' ', 49))
        self.assertEqual((ruler.value, segmented.value, changes), (51, 'two', [51, 'two']))

    def test_disabling_cancels_an_armed_recorder_and_blocks_rearming(self):
        recorder = widgets.KeyRecorder('left_alt')
        self.mount(recorder)
        events = mock.Mock()
        events.addLocalMonitorForEventsMatchingMask_handler_.side_effect = [object(), object()]
        space = key(self.window, ' ', 49)
        with mock.patch.object(widgets.AppKit, 'NSEvent', events):
            recorder.view.keyDown_(space)
            self.assertIsNotNone(recorder.monitor)
            self.well.set_enabled(False)
            self.assertIsNone(recorder.monitor)
            self.assertEqual(events.removeMonitor_.call_count, 1)
            recorder.view.keyDown_(space)
            self.assertEqual(events.addLocalMonitorForEventsMatchingMask_handler_.call_count, 1)
            self.well.set_enabled(True)
            recorder.view.keyDown_(space)
            self.assertIsNotNone(recorder.monitor)
            self.assertEqual(events.addLocalMonitorForEventsMatchingMask_handler_.call_count, 2)
            recorder.cancel()

    def test_repeated_group_toggles_preserve_independent_child_disabled_states(self):
        ruler = widgets.Ruler(0, 100, (0, 100), title='Disabled child')
        ruler.set_enabled(False)
        segmented = widgets.Segmented([('one', 'One'), ('two', 'Two'), ('three', 'Three')])
        segmented.value = 'one'
        segmented.set_choice_enabled('three', False)
        self.mount(ruler)
        self.mount(segmented)
        native = AppKit.NSButton.checkboxWithTitle_target_action_('Disabled option', None, None)
        native.setEnabled_(False)
        self.well.add(OptionRow(content=native, child=True))
        for _ in range(2):
            self.well.set_enabled(False)
        self.assertEqual(ruler.view.alphaValue(), 1)
        self.well.set_enabled(True)
        self.assertFalse(ruler.enabled)
        self.assertAlmostEqual(ruler.view.alphaValue(), 0.4)
        self.assertTrue(segmented.enabled)
        self.assertTrue(segmented.cells[1][1].enabled)
        self.assertFalse(segmented.cells[2][1].enabled)
        self.assertFalse(native.isEnabled())
