"""Page actions recheck current authority and keep local controls useful without peers."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from core import crossing_state, peerlist, profiles
from core.tests.app_methods import load_methods


class ProfileRemovalTests(unittest.TestCase):
    def test_a_remote_client_without_profiles_cannot_be_changed_from_either_page(self):
        mac = load_methods("mac_app/kvm_bridge_app.py", "ControlWindow",
                           ["_remove_unknown_profile_peers"], {"crossing_state": crossing_state})()
        mac.own_id = lambda: "local"
        mac.viewed_machine = "remote"
        mac._editing_other = lambda: True
        mac._profile_caps = lambda: {"remote": {"layout"}}
        mac._profile_unknown_peers = ["waiting"]
        mac._profile_event = Mock()
        mac._remove_unknown_profile_peers()
        mac._profile_event.assert_not_called()

        qt = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                          ["_remove_unknown_profile_peers"], {"crossing_state": crossing_state})()
        qt._profile_read_only = lambda: True
        qt._profile_unknown_peers = ["waiting"]
        qt._profile_event = Mock()
        qt._remove_unknown_profile_peers()
        qt._profile_event.assert_not_called()

    def test_local_removal_remains_available(self):
        qt = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication",
                          ["_remove_unknown_profile_peers"], {"crossing_state": crossing_state})()
        qt._profile_read_only = lambda: False
        qt._profile_machine = lambda: "local"
        qt._profile_unknown_peers = ["waiting"]
        qt._profile_event = Mock()
        qt._remove_unknown_profile_peers()
        qt._profile_event.assert_called_once_with(crossing_state.remove_unpaired_peers, "local", ["waiting"])


class SoloCrossingTests(unittest.TestCase):
    def test_no_peer_keeps_local_map_tools_and_displays_available(self):
        cls = load_methods("mac_app/kvm_bridge_app.py", "ControlWindow",
                           ["_reflect_crossing_visibility"],
                           {"peerlist": peerlist, "pages": SimpleNamespace(shortcut_only=lambda _: False)})
        window = cls()
        window.settings_store = SimpleNamespace(current=lambda: {"peers": []})
        window._show_crossing_mode = Mock()
        window._layout_picker_visible = lambda: False
        window.controller = SimpleNamespace(crossing=SimpleNamespace(armed=True))
        window.pause_button = SimpleNamespace(view=Mock())
        window.atlas_canvas = Mock()
        window.crossing_tool = SimpleNamespace(view=Mock())
        window._refresh_crossing_tool_visibility = Mock()
        window.atlas_legend = Mock()
        window.atlas_canvas_hint = SimpleNamespace(view=Mock())
        window.atlas_controls_disclosure = Mock()
        window.identify_screens_button = SimpleNamespace(view=Mock())
        window.zone_job_choice = SimpleNamespace(view=Mock())
        window.crossing_modules = {key: Mock() for key in
            ("crossing-ways", "local-displays", "edge-resistance", "crossing-guard", "fullscreen-hold")}
        window.page_heading_layout_labels = {}
        window._reflect_crossing_visibility()
        window.atlas_canvas.setHidden_.assert_called_once_with(False)
        window.crossing_tool.view.setHidden_.assert_called_once_with(False)
        window._refresh_crossing_tool_visibility.assert_called_once_with(False)
        window.pause_button.view.setHidden_.assert_called_once_with(False)
        window.crossing_modules["crossing-ways"].setHidden_.assert_called_once_with(False)
        window.crossing_modules["edge-resistance"].setHidden_.assert_called_once_with(True)
        window.crossing_modules["local-displays"].setHidden_.assert_called_once_with(False)
        window.crossing_modules["crossing-guard"].setHidden_.assert_called_once_with(True)
        window.crossing_modules["fullscreen-hold"].setHidden_.assert_not_called()

        window.atlas_canvas.reset_mock()
        window.crossing_tool.view.reset_mock()
        window._refresh_crossing_tool_visibility.reset_mock()
        window.pause_button.view.reset_mock()
        for module in window.crossing_modules.values():
            module.reset_mock()
        window._reflect_crossing_visibility(True)
        window.atlas_canvas.setHidden_.assert_called_once_with(True)
        window.crossing_tool.view.setHidden_.assert_called_once_with(True)
        window._refresh_crossing_tool_visibility.assert_called_once_with(True)
        window.pause_button.view.setHidden_.assert_called_once_with(True)
        for key, module in window.crossing_modules.items():
            if key == "fullscreen-hold":
                module.setHidden_.assert_not_called()
            else:
                module.setHidden_.assert_called_once_with(True)


class InactiveSharedModeTests(unittest.TestCase):
    def test_mode_actions_cannot_edit_an_inactive_shared_desk(self):
        settings = {"crossing_desk": {"on": {"value": False}}}
        for path, name in (("mac_app/kvm_bridge_app.py", "ControlWindow"),
                           ("win_app/kvm_bridge_win.py", "WindowsApplication")):
            with self.subTest(platform=path):
                window = load_methods(path, name, ["_set_crossing_mode"], {"profiles": profiles})()
                window.settings_store = SimpleNamespace(current=lambda: settings)
                window._profile_settings = lambda: settings
                window._profile_event = Mock()
                window._set_crossing_mode("shortcut")
                window._profile_event.assert_not_called()


if __name__ == "__main__":
    unittest.main()
