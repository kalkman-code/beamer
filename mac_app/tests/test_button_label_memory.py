import ctypes
import unittest

import AppKit
import objc

import widgets


class _Statistics(ctypes.Structure):
    _fields_ = [('blocks_in_use', ctypes.c_uint), ('size_in_use', ctypes.c_size_t),
                ('max_size_in_use', ctypes.c_size_t), ('size_allocated', ctypes.c_size_t)]


def native_blocks():
    library = ctypes.CDLL(None)
    library.malloc_zone_statistics.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Statistics)]
    statistics = _Statistics()
    library.malloc_zone_statistics(None, ctypes.byref(statistics))
    return statistics.blocks_in_use


class ButtonLabelMemoryTests(unittest.TestCase):
    def setUp(self):
        AppKit.NSApplication.sharedApplication()
        self.button = widgets._WrappingButton.alloc().initWithFrame_(((0, 0), (20, 20)))

    def label(self, numbers):
        for number in numbers:
            with objc.autorelease_pool():
                self.button.setAccessibilityLabel_(f'Lock Screen {number} on Bee')

    def test_refreshing_a_button_label_does_not_grow_native_memory(self):
        self.label(range(500))
        before = native_blocks()
        self.label(range(2000))
        self.assertLess(native_blocks() - before, 1000)

    def test_the_button_and_its_cell_both_carry_the_label(self):
        for name in ('Lock', 'Unlock', 'Unlock', ''):
            self.button.setAccessibilityLabel_(name)
            self.assertEqual(self.button.accessibilityLabel(), name)
            self.assertEqual(self.button.cell().accessibilityLabel(), name)


if __name__ == '__main__':
    unittest.main()
