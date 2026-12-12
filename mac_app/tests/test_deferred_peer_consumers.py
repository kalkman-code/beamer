"""Deferred peer rows must be current when search or Mobile consumes them."""

from unittest import mock

from core import feature_flags
from core.tests.phone_features import phone_features
from tests.test_machines_panel import Base, FIRST, SECOND_TOKEN


class DeferredPeerConsumersTests(Base):
    def setUp(self):
        # The window must be built with the Mobile page in it.
        self.enterContext(phone_features())
        super().setUp()

    def test_global_search_finds_and_opens_a_new_then_renamed_peer(self):
        self.window._select_page("overview")
        self.pair(FIRST, SECOND_TOKEN, "UniqueGardenPeer")
        search = self.window.settings_filter
        search.set_query("UniqueGardenPeer")
        self.assertTrue(search.matches, "A newly paired computer must be searchable from Overview")
        index = next(i for i, entry in enumerate(search.matches) if entry.page == "computers")
        self.assertTrue(search.buttons[index].accessibilityPerformPress())
        self.assertEqual(self.window.page, "computers")
        self.assertIn("UniqueGardenPeer", " ".join(str(row.accessibilityLabel()) for row in self.rows()))

        self.window._select_page("overview")
        self.window._rename_peer(SECOND_TOKEN, "UniqueOrchardPeer")
        search.set_query("UniqueOrchardPeer")
        self.assertTrue(search.matches, "A peer renamed off-page must be searchable immediately")
        index = next(i for i, entry in enumerate(search.matches) if entry.page == "computers")
        self.assertTrue(search.buttons[index].accessibilityPerformPress())
        self.assertEqual(self.window.page, "computers")
        search.set_query("UniqueGardenPeer")
        self.assertFalse(search.matches, "The previous peer name must leave the catalogue")

    def test_another_pages_first_visit_leaves_the_first_row_build_to_computers(self):
        self.window._select_page("app")
        self.panel._rows_key = None
        self.panel.refresh()
        self.assertIsNotNone(self.panel._rows_key, "an ordinary refresh still builds the rows once")
        self.panel._rows_key = None
        self.window._refreshing_page_selection = True
        try:
            self.panel.refresh()
        finally:
            self.window._refreshing_page_selection = False
        self.assertIsNone(self.panel._rows_key)
        self.assertTrue(self.panel._rows_deferred)
        self.window._select_page("computers")
        self.assertIsNotNone(self.panel._rows_key)
        self.assertFalse(self.panel._rows_deferred)
        self.assertTrue(self.rows())

    @mock.patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_pairing_and_removing_a_phone_updates_the_active_mobile_list(self):
        self.window._select_page("mobile")
        self.pair(FIRST, SECOND_TOKEN, "GardenPocket", platform="ios", host="", port=0)
        rows = list(self.panel.phone_list.arrangedSubviews())
        self.assertEqual(len(rows), 1)
        self.assertIn("GardenPocket", str(rows[0].accessibilityLabel()))
        self.assertFalse(self.panel.phone_list.isHiddenOrHasHiddenAncestor(),
                         "The first phone must be visible in the pairing refresh")
        self.assertFalse(rows[0].isHiddenOrHasHiddenAncestor())
        self.store.remove_peer(SECOND_TOKEN)
        self.window.peers_changed()
        self.assertEqual(list(self.panel.phone_list.arrangedSubviews()), [])
        self.assertTrue(self.panel.phone_list.isHidden(),
                        "Removing the last phone must remove the empty list's gap immediately")

    @mock.patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_mobile_shows_current_phone_permission_state(self):
        self.pair(FIRST, SECOND_TOKEN, "GardenPocket", platform="ios", host="", port=0)
        self.window._select_page("mobile")
        self.assertEqual(len(self.panel.phone_list.arrangedSubviews()), 1)
        self.store.set_peer(SECOND_TOKEN, in_use=False)
        self.panel.refresh()
        rows = list(self.panel.phone_list.arrangedSubviews())
        self.assertIn("NOT IN USE", str(rows[0].accessibilityLabel()).upper())
        self.store.set_peer(SECOND_TOKEN, in_use=True)
        self.panel.refresh()
        self.assertNotIn("NOT IN USE", str(self.panel.phone_list.arrangedSubviews()[0].accessibilityLabel()).upper())

    @mock.patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_mobile_arrival_flushes_phone_changes_deferred_on_another_page(self):
        self.pair(FIRST, SECOND_TOKEN, "GardenPocket", platform="ios", host="", port=0)
        self.window._select_page("app")
        self.store.remove_peer(SECOND_TOKEN)
        self.window.peers_changed()
        self.assertTrue(self.panel._rows_deferred)
        self.window._select_page("mobile")
        self.assertEqual(list(self.panel.phone_list.arrangedSubviews()), [])
        self.assertFalse(self.panel._rows_deferred)

    @mock.patch.object(feature_flags, "PHONE_FEATURES", True)
    def test_mobile_arrival_shows_phone_paired_while_on_another_page(self):
        self.window._select_page("mobile")
        self.window._select_page("app")
        self.pair(FIRST, SECOND_TOKEN, "GardenPocket", platform="ios", host="", port=0)
        self.assertTrue(self.panel._rows_deferred)
        self.window._select_page("mobile")
        rows = list(self.panel.phone_list.arrangedSubviews())
        self.assertEqual(len(rows), 1)
        self.assertFalse(self.panel._rows_deferred)
        self.assertFalse(self.panel.phone_list.isHiddenOrHasHiddenAncestor())
        self.assertFalse(rows[0].isHiddenOrHasHiddenAncestor())
