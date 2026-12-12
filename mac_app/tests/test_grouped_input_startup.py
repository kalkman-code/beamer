"""The grouped input page should mount its controls directly."""

import unittest
from unittest import mock

import settings_ledger
from design_offscreen import offscreen_control_window


class GroupedInputStartup(unittest.TestCase):
    def test_grouped_pages_do_not_construct_discarded_ledger_cards(self):
        init_card = settings_ledger.CapabilitySection.__init__
        with mock.patch.object(settings_ledger.CapabilitySection, "__init__",
                               autospec=True, side_effect=init_card) as card:
            control = offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)

        features = control.feature_ledger
        self.assertIs(features.view, control.page_bodies["features"])
        self.assertIs(features.sections["key-routes"].content, features.module_views["key-routes"])
        self.assertTrue(control.route_key.view.isDescendantOf_(features.module_views["key-routes"]))
        self.assertEqual(control.pointer_box.view.toolTip(), control.pointer_box.words.text)
        self.assertTrue(control.files_peer.isDescendantOf_(control.page_bodies["transfers"]))
        sending = next(section for section in control.page_sections["transfers"] if section.key == "sending")
        self.assertIn("Destination computer", [row.title.text for row in sending.panel.rows])
        discarded = [call.args[3] for call in card.call_args_list
                     if call.kwargs.get("identifier") in ("features-capability-", "transfers-capability-")]
        self.assertEqual(discarded, [])
