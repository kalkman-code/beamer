# Pocket and mobile pairing stay out of 1.6.4.
PAIRING_QR_VISIBLE = False
PHONE_FEATURES = False
AUDIO_FOLLOW_ENABLED = True
# Virtual audio switch and per-app/per-computer mixer are on by default on desktop.
AUDIO_SWITCH_ENABLED = True
AUDIO_MIXER_ENABLED = True
# A level (not just a mute) for shared apps on the computer that sends them, and Mute here on Linux.
# Off until each platform has been heard on real devices: see docs/feature-flags.md.
AUDIO_LOCAL_LEVEL_ENABLED = False
# Paired setup ("Set up once") is on by default in 1.6.2 test builds.
PAIRED_SETUP_ENABLED = True
# Compatibility builds can inspect saved 1.6 zones with the old editor.
# The release uses only the segment controls on the main map.
LEGACY_ZONE_EDITOR_ENABLED = False
# Beam gestures and local edge, corner and desktop actions share this switch.
# Disabling it preserves saved libraries and actions.
BEAM_ENABLED = False
EDGE_ACTIONS_ENABLED = False
HEADLESS_ENABLED = True
VM_DISPLAY_ENABLED = True
PHONE_VIDEO_ENABLED = False
INTERNATIONAL_TYPING_ENABLED = False
MODIFIER_CROSSING_ENABLED = False
KEEP_AWAKE_ENABLED = False
LIVE_PORTALS_ENABLED = False
APP_BEAM_ENABLED = False
LOCK_ALL_ENABLED = False
PEER_AWAKE_ENABLED = False
LOCAL_CONTROL_ENABLED = True
PRESENTER_LENS_ENABLED = False
MULTI_INTERFACE_FAILOVER_ENABLED = True
NATIVE_LINUX_PACKAGES_ENABLED = True
# The Text size choice on the Windows and Linux App page (GitHub issue 82). Off hides the row and
# draws every size at Standard; a saved choice is kept.
UI_TEXT_SIZE_ENABLED = True
# The 1.5.21 secure desktop service: per-computer administrator approval and its input
# receiver at sign-in, the lock screen and UAC.
SECURE_DESKTOP_SERVICE_ENABLED = True
# Keep locally approved typing at sign-in after a restart disabled until native qualification passes.
SECURE_SIGN_IN_TYPING_ENABLED = False


# The local actions that stay while BEAM_ENABLED is off: leaving full screen is part of crossing home.
ALWAYS_ON_ACTIONS = ("escape",)


def action_runs(kind):
    """Whether a saved local action of this kind may act now."""
    return BEAM_ENABLED or kind in ALWAYS_ON_ACTIONS


def live_portals_enabled(saved):
    # 1.6 keeps the preference for later, but must never activate screen sharing from it.
    return LIVE_PORTALS_ENABLED and saved is True


def edge_actions_enabled():
    """Whether edge/segment action jobs (wrap, virtual desktops, shell) are enabled."""
    return bool(BEAM_ENABLED and EDGE_ACTIONS_ENABLED)


def audio_mixer_enabled():
    return bool(AUDIO_SWITCH_ENABLED and AUDIO_MIXER_ENABLED)


def audio_local_level_enabled():
    return bool(audio_mixer_enabled() and AUDIO_LOCAL_LEVEL_ENABLED)


ANDROID_REVERSE_ENABLED = False


def headless_capabilities(caps):
    result = [cap for cap in caps
            if (VM_DISPLAY_ENABLED or cap not in ("display_peer_v1", "headless_display_v1"))
            and (HEADLESS_ENABLED or cap != "headless_display_v1")
            and (BEAM_ENABLED or cap != "desktop_actions_v1")
            and (AUDIO_SWITCH_ENABLED or cap != "audio_switch_v1")
            and (PAIRED_SETUP_ENABLED or cap != "setup_once_v1")
            and ((PHONE_FEATURES and ANDROID_REVERSE_ENABLED) or cap != "android_reverse_v1")
            and (PHONE_FEATURES or cap not in ("phone_layout_v1", "phone_layout_macros_v1",
                                             "pointer_style", "desktop_context_v1"))]
    if LOCK_ALL_ENABLED or PEER_AWAKE_ENABLED:
        if "desk_power_v1" not in result:
            result.append("desk_power_v1")
    else:
        result = [cap for cap in result if cap != "desk_power_v1"]
    return result


def phone_qr_enabled():
    """A saved phone or a visible Mobile page cannot lift the QR hold."""
    return PHONE_FEATURES and PAIRING_QR_VISIBLE


def phone_peer_allowed(entry):
    return PHONE_FEATURES or not (
        isinstance(entry, dict) and (entry.get("platform") in ("ios", "android")
                                    or entry.get("port") == 0 and not entry.get("from_1_4")))


def runtime_peers(peers):
    return [entry for entry in peers if phone_peer_allowed(entry)]
