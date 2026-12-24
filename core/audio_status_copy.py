"""Status copy shared by the native Audio pages."""

from core.i18n import N_, tr


BLOCKER_COPY = {
    'unsupported': N_('Automatic audio is unavailable. Check for Beamer updates.'),
    'approval_required': N_('Audio needs permission. Open Audio in Beamer to allow it.'),
    'paused': N_('Audio is paused. Select Resume audio in Beamer.'),
    'muted': N_('Audio is off. Check the switches in Beamer’s Audio settings.'),
    'output_missing': N_('Sound can’t play because no speakers or headphones are connected. Connect speakers or headphones.'),
    'mic_missing': N_('Choose a microphone in Sound settings.'),
    'virtual_mic_missing': N_('Install a virtual microphone from Beamer’s Audio settings.'),
    'unsafe_sound_capture': N_('Choose speakers or output-only headphones.'),
    'unsupported_sound_format': N_('The Mac output isn’t using a stereo format. Switch the Mac output to a stereo format in Sound settings, then select Try again.'),
    'pipewire_access': N_('Beamer can’t access sound because PipeWire isn’t reachable. Select View Linux audio setup.'),
    'backend_unavailable': N_('Sound couldn’t start because the audio device isn’t available. Check the device in Sound settings.'),
    'worker_failed': N_('Sound stopped because the audio connection was interrupted. Select Try again.'),
    'sound_timeout': N_('No sound arrived because the other computer didn’t send audio in time. Select Try again.'),
    'connection_timeout': N_('Sound couldn’t connect because the other computer didn’t confirm in time. Select Try again.'),
    'sound_permission_required': N_('Allow system audio recording.'),
    'sound_permission_denied': N_('Allow system audio recording.'),
    'sound_permission_unavailable': N_('Sound recording is unavailable. Check recording permissions for Beamer.'),
    'mic_permission_required': N_('Allow Beamer to use your microphone.'),
    'mic_permission_denied': N_('Allow Beamer to use your microphone.'),
    'mic_permission_unavailable': N_('Microphone access is unavailable. Check microphone permissions for Beamer.'),
    'mic_entitlement': N_('Update Beamer to fix microphone access.'),
    'playback_permission_denied': N_('Audio playback is blocked. Allow Beamer to play sound in system settings.'),
}

SYSTEM_LIMIT_COPY = {
    'windows_11_required': N_('Sending sound needs Windows 11.'),
    'macos_14_2_required': N_('Sound needs macOS 14.2 or later.'),
}

PLAY_ON_THERE = N_('{name} isn’t sending its sound. On {name}, set Play on to Follow keyboard and mouse.')
PLAY_ON_HERE = N_('This computer’s sound isn’t playing on {name}. Set Play on to Follow keyboard and mouse to send it.')

NOTICE_BLOCKER_COPY = {
    'pipewire_access': N_('Beamer can’t access sound because PipeWire isn’t reachable. Open Audio and select View Linux audio setup.'),
    'worker_failed': N_('Sound stopped because the audio connection was interrupted. Open Audio and select Try again.'),
}


def route_problem(name, reason, owner, *, notice=False):
    if reason in SYSTEM_LIMIT_COPY:
        if reason == 'windows_11_required' and owner == 'remote':
            return tr('{name} can’t send sound. Sending sound needs Windows 11.').format(name=name)
        return tr(SYSTEM_LIMIT_COPY[reason])
    if reason == 'play_on_here':
        return tr(PLAY_ON_THERE if owner == 'remote' else PLAY_ON_HERE).format(name=name)
    if reason == 'sound_muted':
        return tr('Sound from {name} is muted on {target}.').format(name=name, target=name)
    if reason == 'sound_kept':
        return tr('{name} is not sending sound. On {name}, set Play on to {target} and unmute it.').format(
            name=name, target=tr('Follow keyboard and mouse'))
    if reason == 'declined':
        return tr('{name} declined audio. Open Audio in Beamer to ask again.').format(name=name)
    if reason == 'expired':
        return tr('{name} didn’t answer. Try again from Audio.').format(name=name)
    if reason == 'permission_needed':
        return tr('Permission needed on {name}. Open Audio or Readiness on {name} to allow system audio recording.').format(name=name)
    if reason == 'indirect':
        return tr('Audio with {name} needs a direct connection. Connect both computers to the same network.').format(name=name)
    if reason == 'secure':
        return tr('Audio is unavailable on the sign-in screen. Sign in on {name} to use audio.').format(name=name)
    if reason == 'unsupported':
        return tr('Audio is unavailable on {name}. Check for Beamer updates there.').format(name=name)
    if reason == 'missing':
        return tr('This computer cannot share audio with {name}. Open Audio in Beamer to check the setup.').format(name=name)
    if notice:
        fix = tr(NOTICE_BLOCKER_COPY.get(
            reason, BLOCKER_COPY.get(reason, N_('Open Audio in Beamer to check the connection.'))))
    else:
        fix = tr(BLOCKER_COPY.get(reason, N_('Check the audio connection and select Try again.')))
    if owner == 'remote':
        return tr('Audio is blocked on {name}. {fix}').format(name=name, fix=fix)
    return tr('Audio with {name} is blocked here. {fix}').format(name=name, fix=fix)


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
