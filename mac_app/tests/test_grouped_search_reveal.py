"""Search reveals nested Grouped bodies inside the matched section only."""
import unittest
from types import SimpleNamespace

import AppKit
import grouped_settings as grouped
import settings_filter
import widgets
from feature_details import disclosure
from core.settings_catalogue import SearchEntry, search_settings
from design_offscreen import settle


class GroupedSearchReveal(unittest.TestCase):
    def test_search_opens_nested_bodies_before_revealing_the_destination(self):
        app = AppKit.NSApplication.sharedApplication()
        app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((100000, 100000), (640, 860)), AppKit.NSWindowStyleMaskBorderless,
            AppKit.NSBackingStoreBuffered, False)
        window.setReleasedWhenClosed_(False)
        self.addCleanup(window.close)
        host = widgets.box('ground')
        window.setContentView_(host)
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(((0, 0), (640, 860)))
        scroll.setHasVerticalScroller_(True)
        scroll.setHasHorizontalScroller_(False)
        host.addSubview_(scroll)
        document = widgets.box(cls=widgets._Flipped)
        body = widgets.stack(spacing=20)
        document.addSubview_(body)
        widgets.pin(body, document, (16, 16, 16, 16))
        scroll.setDocumentView_(document)
        document.widthAnchor().constraintEqualToAnchor_(scroll.contentView().widthAnchor()).setActive_(True)
        document.heightAnchor().constraintGreaterThanOrEqualToAnchor_(scroll.contentView().heightAnchor()).setActive_(True)

        target = widgets.action_button('Needle grouped option', lambda: None)
        inner = grouped.DisclosureRow('Nested details', target.view, nested=True)
        outer = grouped.DisclosureRow('Extra details', inner.view)
        matched = grouped.SectionPanel('Matched section')
        matched.add(outer)
        legacy_actions = [widgets.action_button(title, lambda: None) for title in ('Legacy first', 'Legacy second')]
        legacy = disclosure('Legacy details', *(action.view for action in legacy_actions))
        matched.add(grouped.OptionRow(content=legacy))
        unrelated = grouped.DisclosureRow('Unrelated details', widgets.note('Other section content').view)
        other = grouped.SectionPanel('Other section')
        other.add(unrelated)
        widgets.add(body, matched.view)
        widgets.add(body, other.view)
        settle(window)
        self.assertTrue(target.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(legacy.feature_body.isHidden())

        entry = SearchEntry('app', 'grouped-section', 'Matched section', '', settings_filter.labels(matched.view))
        self.assertEqual(search_settings([entry], 'Needle grouped option'), [entry])
        selected = []
        search = settings_filter.SettingsFilter.__new__(settings_filter.SettingsFilter)
        search.targets = {(entry.page, entry.key): (matched.view, None, None)}
        search.highlighted = None
        search.window = SimpleNamespace(window=window, _select_page=selected.append, grouped_disclosures={})
        grouped.register_disclosures(search.window, entry.page, outer, inner, unrelated)
        search.set_query = lambda _query, **_kwargs: None
        search.open_result(entry)
        settle(window)

        self.assertEqual(selected, ['app'])
        self.assertTrue(outer.is_open)
        self.assertTrue(inner.is_open)
        self.assertFalse(unrelated.is_open)
        self.assertFalse(legacy.feature_body.isHidden())
        self.assertFalse(target.view.isHiddenOrHasHiddenAncestor())
        rect = target.view.convertRect_toView_(target.view.bounds(), scroll.contentView())
        self.assertTrue(AppKit.NSIntersectsRect(rect, scroll.contentView().bounds()))
        self.assertGreater(rect.size.height, 0)
        self.assertFalse(window.isVisible())
