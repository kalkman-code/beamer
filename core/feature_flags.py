PAIRING_QR_VISIBLE = True
# Mobile and Pocket return in 1.6.1.
PHONE_FEATURES = False
AUDIO_FOLLOW_ENABLED = True
# Beam gestures and actions, and every edge, corner and desktop action (wrap, next and previous
# desktop, go to desktop, switch to a terminal, SSH), return in 1.6.1. Off, no screen offers them and
# nothing runs them, but saved Beam libraries and saved actions stay in the profile untouched.
BEAM_ENABLED = False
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
# A paired Android phone must still offer android_reverse_v1 itself; the flag is not the gate.
ANDROID_REVERSE_ENABLED = True


def headless_capabilities(caps):
    result = [cap for cap in caps
            if (VM_DISPLAY_ENABLED or cap not in ("display_peer_v1", "headless_display_v1"))
            and (HEADLESS_ENABLED or cap != "headless_display_v1")
            and (BEAM_ENABLED or cap != "desktop_actions_v1")
            and (PHONE_FEATURES or cap not in ("phone_layout_v1", "phone_layout_macros_v1",
                                             "pointer_style", "desktop_context_v1"))]
    if LOCK_ALL_ENABLED or PEER_AWAKE_ENABLED:
        if "desk_power_v1" not in result:
            result.append("desk_power_v1")
    else:
        result = [cap for cap in result if cap != "desk_power_v1"]
    return result


def phone_peer_allowed(entry):
    return PHONE_FEATURES or not (
        isinstance(entry, dict) and (entry.get("platform") in ("ios", "android")
                                    or entry.get("port") == 0 and not entry.get("from_1_4")))


def runtime_peers(peers):
    return [entry for entry in peers if phone_peer_allowed(entry)]
