"""Status copy shared by the native Audio pages."""

from core.i18n import N_


BLOCKER_COPY = {
    'unsupported': N_('Automatic audio is unavailable.'),
    'approval_required': N_('Audio approval is needed.'),
    'output_missing': N_('Connect speakers or headphones.'),
    'mic_missing': N_('Choose a microphone in Sound settings.'),
    'virtual_mic_missing': N_('This computer needs a virtual microphone.'),
    'unsafe_sound_capture': N_('Choose speakers or output-only headphones.'),
    'pipewire_access': N_('Beamer needs PipeWire access.'),
    'sound_permission_required': N_('Allow system audio recording.'),
    'sound_permission_denied': N_('Allow system audio recording.'),
    'sound_permission_unavailable': N_('System audio recording is unavailable.'),
    'mic_permission_required': N_('Allow Beamer to use your microphone.'),
    'mic_permission_denied': N_('Allow Beamer to use your microphone.'),
    'mic_permission_unavailable': N_('Microphone access is unavailable.'),
    'mic_entitlement': N_('Update Beamer to fix microphone access.'),
    'playback_permission_denied': N_('Audio playback is blocked.'),
}
REMOTE_CAUSE = {
    'output_missing': N_('No usable audio output is connected.'),
    'mic_missing': N_('No usable microphone is selected.'),
    'unsafe_sound_capture': N_('The current output cannot be captured safely.'),
    'sound_permission_required': N_('System audio recording needs permission.'),
    'sound_permission_denied': N_('System audio recording is blocked.'),
    'mic_permission_required': N_('Microphone access needs permission.'),
    'mic_permission_denied': N_('Microphone access is blocked.'),
    'mic_entitlement': N_('Beamer needs an update to restore microphone access.'),
}
LIVE_COPY = {
    'controller': {
        'sound': N_("{name}’s sound plays here"),
        'mic': N_('Your mic reaches {name}'),
    },
    'controlled': {
        'sound': N_('Your sound plays on {name}'),
        'mic': N_('{name}’s mic reaches this computer'),
    },
}
