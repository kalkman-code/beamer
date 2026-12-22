import unittest

from core import feature_flags
from core import protocol
from unittest import mock


class ReleaseFlagSetTests(unittest.TestCase):
    """Default feature switches for the desktop release."""

    def test_shipping_flags_are_on(self):
        for name in ('AUDIO_FOLLOW_ENABLED',
                     'AUDIO_SWITCH_ENABLED', 'AUDIO_MIXER_ENABLED',
                     'PAIRED_SETUP_ENABLED',
                     'HEADLESS_ENABLED', 'VM_DISPLAY_ENABLED',
                     'LOCAL_CONTROL_ENABLED', 'MULTI_INTERFACE_FAILOVER_ENABLED',
                     'NATIVE_LINUX_PACKAGES_ENABLED'):
            with self.subTest(name=name):
                self.assertIs(getattr(feature_flags, name), True)
        self.assertIs(feature_flags.audio_mixer_enabled(), True)
        self.assertEqual(feature_flags.headless_capabilities(['audio_switch_v1', 'setup_once_v1']),
                         ['audio_switch_v1', 'setup_once_v1'])

    def test_release_disabled_flags_are_off(self):
        for name in ('AUDIO_LOCAL_LEVEL_ENABLED', 'PHONE_VIDEO_ENABLED', 'PAIRING_QR_VISIBLE',
                     'PHONE_FEATURES', 'ANDROID_REVERSE_ENABLED',
                     'BEAM_ENABLED', 'EDGE_ACTIONS_ENABLED',
                     'LEGACY_ZONE_EDITOR_ENABLED',
                     'INTERNATIONAL_TYPING_ENABLED',
                     'MODIFIER_CROSSING_ENABLED', 'KEEP_AWAKE_ENABLED',
                     'LIVE_PORTALS_ENABLED', 'APP_BEAM_ENABLED',
                     'SECURE_SIGN_IN_TYPING_ENABLED'):
            with self.subTest(name=name):
                self.assertIs(getattr(feature_flags, name), False)


class MobileWorkbenchDefaultsTests(unittest.TestCase):
    def test_research2_experiments_are_independently_off(self):
        for name in ('LOCK_ALL_ENABLED', 'PEER_AWAKE_ENABLED',
                     'PRESENTER_LENS_ENABLED'):
            with self.subTest(name=name):
                self.assertIs(getattr(feature_flags, name), False)

    def test_1_6_keeps_the_secure_desktop_service_and_holds_design_c(self):
        self.assertIs(feature_flags.SECURE_DESKTOP_SERVICE_ENABLED, True)
        self.assertIs(feature_flags.SECURE_SIGN_IN_TYPING_ENABLED, False)

    def test_release_keeps_invited_phone_pairing_and_reverse_control_hidden(self):
        self.assertFalse(feature_flags.PAIRING_QR_VISIBLE)
        self.assertFalse(feature_flags.phone_qr_enabled())
        self.assertFalse(feature_flags.ANDROID_REVERSE_ENABLED)
        self.assertEqual(feature_flags.headless_capabilities(['android_reverse_v1']), [])

    def test_mobile_is_off_for_1_6_4(self):
        self.assertIs(feature_flags.PHONE_FEATURES, False)

    def test_restored_phone_capabilities_do_not_offer_desktop_actions(self):
        from core import beam_wire

        phone_caps = [
            'phone_layout_v1', 'phone_layout_macros_v1', 'pointer_style',
            'desktop_context_v1', 'desktop_actions_v1', 'android_reverse_v1']
        self.assertEqual(feature_flags.headless_capabilities(phone_caps), [])
        with mock.patch.object(feature_flags, 'PHONE_FEATURES', True):
            base = feature_flags.headless_capabilities(phone_caps)
            for platform in ('ios', 'android'):
                self.assertEqual(beam_wire.capability_offer(
                    base, ['beam_v1', 'beam_flows_v1'], platform, enabled=False),
                    ['phone_layout_v1', 'phone_layout_macros_v1', 'pointer_style',
                     'desktop_context_v1'])

    def test_vm_display_is_independent_of_headless_capture(self):
        self.assertTrue(feature_flags.VM_DISPLAY_ENABLED)
        with mock.patch.object(feature_flags, 'HEADLESS_ENABLED', False):
            self.assertEqual(feature_flags.headless_capabilities([
                'displays', 'display_peer_v1', 'headless_display_v1']),
                ['displays', 'display_peer_v1'])
        with mock.patch.object(feature_flags, 'VM_DISPLAY_ENABLED', False):
            self.assertEqual(feature_flags.headless_capabilities([
                'displays', 'display_peer_v1', 'headless_display_v1']), ['displays'])

    def test_native_capability_budget_keeps_the_explicit_vm_route(self):
        caps = ['clipboard', 'clipboard_image', 'gestures', 'media_keys', 'text',
                'settings', 'design_sync', 'layout', 'profiles', 'displays',
                'display_peer_v1', 'ping_rtt', 'phone_layout_v1', 'files_v1',
                'files_v2', 'clipboard_v2', 'desktop_context_v1', 'desktop_actions_v1',
                'identify_screens', 'motion_path']
        for platform in ('macos', 'windows', 'linux'):
            for extras in ([], ['file_drag_v1'], ['group_intro_v1'], ['node_mode_v1'],
                           ['node_mode_v1', 'file_drag_v1', 'group_intro_v1']):
                with self.subTest(platform=platform, extras=extras):
                    offered = protocol.caps_for_peer(caps + extras, platform)
                    self.assertIn(protocol.DISPLAY_PEER_CAPABILITY, offered)
                    if 'node_mode_v1' in extras:
                        self.assertIn('node_mode_v1', offered)
                    self.assertLessEqual(len(offered), protocol.MAX_CAPS)
