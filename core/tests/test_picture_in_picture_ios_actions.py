"""Action policy without loading either native windowing framework."""
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core import feature_flags
from core.tests.app_methods import load_methods


class IOSScreenActionsTests(unittest.TestCase):
    def test_mac_phone_action_uses_only_available_ios_source(self):
        for flag, platform, available, expected in [
            (True, 'ios', True, True),
            (True, 'ios', False, False),
            (True, 'android', True, False),
            (False, 'ios', True, False),
        ]:
            with self.subTest(phone_video=flag, platform=platform, available=available), \
                    patch.object(feature_flags, 'PHONE_VIDEO_ENABLED', flag):
                widgets = MagicMock()
                widgets.field.return_value = (MagicMock(), MagicMock())
                panel_type = load_methods('mac_app/machines_panel.py', 'MachinesPanel',
                                          ['_row_view', '_chip', '_toggle_row', '_last_shown', '_removal'],
                                          dict(widgets=widgets, AppKit=MagicMock(), theme=MagicMock(),
                                               feature_flags=feature_flags,
                                               _RenameDelegate=MagicMock(), _ComputerActions=MagicMock(),
                                               _MachineRowView=type("MachineRowView", (), {})))
                panel_type._last_shown = staticmethod(panel_type._last_shown)
                panel = panel_type()
                panel.removing, panel.wide = None, True
                peer = dict(id='synthetic-ios', token='synthetic', platform=platform, port=0)
                feature = SimpleNamespace(service=SimpleNamespace(available=lambda _: available,
                                          viewing=lambda _: False), toggle=MagicMock())
                panel.controller = SimpleNamespace(screen_view_feature=feature,
                                                   cfg=SimpleNamespace(hide_addresses=False),
                                                   book=SimpleNamespace(peers=lambda: [peer]))
                panel._rename_views = {}
                panel._status_pills = {}
                panel._toggle_components = []
                panel._context_peer = lambda _: peer
                panel._context_controls = MagicMock()
                panel._shown = lambda value: value
                row = SimpleNamespace(phone=True, token='synthetic', label='Pocket', in_use=True,
                    state=SimpleNamespace(key='linked', word='Connected', led=True, blink=False,
                                          detail='', tone='signal'))
                with patch.dict('sys.modules', {
                        'app_settings': SimpleNamespace(PropertyRow=MagicMock()),
                        'grouped_settings': SimpleNamespace(StatusPill=MagicMock(), OptionRow=MagicMock())}):
                    panel._row_view(row)
                actions = [call for call in widgets.action_button.call_args_list if call.args[0] == 'View screen']
                self.assertEqual(bool(actions), expected)
                if expected:
                    title, action = actions[0].args
                    self.assertEqual(title, 'View screen')
                    action()
                    feature.toggle.assert_called_once_with(peer['id'])

    def test_qt_removal_confirmation_restores_only_available_ios_source_action(self):
        row_type = load_methods('win_app/machines_win.py', 'PeerRow', ['_ask'], {'feature_flags': feature_flags})
        for flag, platform, available, expected in [
            (True, 'ios', True, True),
            (True, 'ios', False, False),
            (True, 'android', True, False),
            (False, 'ios', True, False),
        ]:
            for asking in (True, False):
                with self.subTest(phone_video=flag, platform=platform, available=available, asking=asking), \
                        patch.object(feature_flags, 'PHONE_VIDEO_ENABLED', flag):
                    row = MagicMock()
                    row._phone, row._context_phone = True, True
                    row._entry = dict(id='synthetic-ios', platform=platform, port=0)
                    row._screen_view_info = lambda _: (available, False)
                    row_type._ask(row, asking)
                    row.screen_view.setVisible.assert_called_once_with(expected and not asking)
