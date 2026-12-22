"""Execute Mac search routing without AppKit or a native window."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from core.settings_catalogue import SearchEntry
from core.tests.app_methods import load_methods
import tokens


class MacSettingsFilterTests(unittest.TestCase):
    def filter(self):
        def walk(view):
            yield view
            for child in view.subviews():
                yield from walk(child)

        quartz = Mock(kCALayerWidthSizable=2, kCALayerHeightSizable=16)
        cls = load_methods('mac_app/settings_filter.py', 'SettingsFilter',
                           ['resize', 'active_field', 'open_result', 'clear_highlight'],
                           {'walk': walk, 'theme': Mock(), 'widgets': SimpleNamespace(
                               view_metadata=lambda view: {'feature_button': view.feature_button},
                               is_card=lambda _view: False),
                            'AppKit': SimpleNamespace(NSContainsRect=lambda *_: True), 'Quartz': quartz,
                            'NSTimer': Mock(), 'motion': Mock(),
                            'closed_rows': SimpleNamespace(
                                subviews=lambda view: view.subviews(), bring_back_steps=lambda _root: (),
                                bring_back_around=Mock(), bring_back_all=Mock()),
                            'HIGHLIGHT_HOLD_SECONDS': 1.5, 'HIGHLIGHT_FADE_SECONDS': 0.35,
                            'band_inset': lambda _target: 0, 'tokens': tokens})
        search = cls()
        search.highlighted = None
        search.window = SimpleNamespace(window=Mock(), _select_page=Mock(), grouped_disclosures={})
        return search

    def view(self, focusable=False, children=()):
        view = Mock()
        view.subviews.return_value = children
        view.acceptsFirstResponder.return_value = focusable
        view.isHiddenOrHasHiddenAncestor.return_value = False
        view.enclosingScrollView.return_value = None
        view.superview.return_value = None
        view.bounds.return_value = SimpleNamespace(size=SimpleNamespace(width=100, height=20))
        view.feature_button = None
        return view

    def test_inline_search_focuses_its_control_instead_of_the_row(self):
        for inline in (True, False):
            with self.subTest(inline=inline):
                search = self.filter()
                control = self.view(focusable=True)
                row = self.view(focusable=True, children=(control,))
                body = self.view(children=() if inline else (control,))
                unrelated_heading = self.view()
                unrelated_heading.isDescendantOf_.return_value = False
                title = self.view()
                title.superview.return_value = unrelated_heading
                section = SimpleNamespace(row=SimpleNamespace(view=row, title=SimpleNamespace(view=title)),
                                          view=row, content=body,
                                          inline_control=control if inline else None, set_open=Mock())
                entry = SearchEntry('app', 'language', 'Language', '', ())
                search.targets = {('app', 'language'): (row, section, None)}
                search.set_query = Mock()
                search.open_result(entry)
                search.window.window.makeFirstResponder_.assert_called_once_with(control)
                control.scrollRectToVisible_.assert_any_call(control.bounds())
                self.assertIs(search.highlighted[0], control if inline else body)
                self.assertIsNot(search.highlighted[0], unrelated_heading)

    def test_resize_keeps_the_same_page_search_without_stealing_focus(self):
        search = self.filter()
        search.scope = 'app'
        search.line_width = Mock()
        search.holder_max = Mock()
        search.line_leading = Mock()
        search.line_centre = Mock()
        # The search now uses the window's sidebar width (02f593efa).
        search.window._sidebar_width_at = Mock(return_value=56)
        for editing in (True, False):
            with self.subTest(editing=editing):
                field = Mock()
                field.currentEditor.return_value = Mock() if editing else None
                search.fields = [field]
                for width, content_width in ((480, 423), (479, 479)):
                    search.resize(width)
                    search.window._sidebar_width_at.assert_called_with(width)
                    search.holder_max.setConstant_.assert_called_with(tokens.PAGE_CONTENT_MAX)
                    search.line_leading.setActive_.assert_called_with(False)
                    search.line_centre.setActive_.assert_called_with(True)
                    search.line_width.setConstant_.assert_called_with(
                        content_width - 2 * tokens.CARD_PADDING)
                    self.assertIs(search.active_field(), field)
                    self.assertEqual(search.scope, 'app')
                search.window.window.makeFirstResponder_.assert_not_called()


if __name__ == '__main__':
    unittest.main()
