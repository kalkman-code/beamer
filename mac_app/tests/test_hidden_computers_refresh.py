import builtins
import unittest
from unittest import mock

import AppKit
import widgets


class HiddenComputersRefreshTests(unittest.TestCase):
    def test_native_row_children_do_not_search_objc_for_python_only_metadata(self):
        AppKit.NSApplication.sharedApplication()
        parent = AppKit.NSStackView.alloc().init()
        parent.setIdentifier_('balanced-setting-list')
        child = AppKit.NSView.alloc().init()
        parent.addArrangedSubview_(child)
        lookups = []

        def lookup(value, name, *default):
            if isinstance(value, AppKit.NSView):
                lookups.append(name)
            return builtins.getattr(value, name, *default)

        with mock.patch.object(widgets, 'getattr', side_effect=lookup, create=True):
            self.assertIs(widgets.balanced_setting_view(parent, child), child)
        self.assertEqual(lookups, [], 'Native views must not resolve Python metadata as Objective-C selectors')


if __name__ == '__main__':
    unittest.main()
