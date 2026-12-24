"""Synthetic UI states. This fixture never opens audio devices or network links."""

from unittest import mock

from core import feature_flags
from core.audio_approval import ApprovalState
from core.audio_product import desktop_preferences
from core.protocol import id_text

PEER = id_text(bytes([1]) * 16)
PEER_TWO = id_text(bytes([2]) * 16)


def switch_on_for(case, *names):
    """Opt just the named switch journeys in before their windows are built."""
    if not names or case._testMethodName in names:
        case.enterContext(mock.patch.object(feature_flags, 'AUDIO_SWITCH_ENABLED', True))


def route(state='live', reason='', owner=''):
    return dict(state=state, reason=reason, owner=owner)


class AudioFixture:
    available = True
    offered = True

    def __init__(self, *, platform='macos'):
        self.platform = platform
        self.settings = dict(name='MacBook Pro',
                             peers=[dict(id=PEER, name='Studio PC', platform='windows', in_use=True)],
                             audio_follow=desktop_preferences(None))
        self.states = {}
        self.fixture_model = dict(peer='', state='off', role=None, rows={}, virtual_mic_name='')
        self.approvals = self
        self.calls = []
        self.offer = None
        self.fix = {}
        self.devices = dict(
            outputs=[dict(id='phones', name='Desk headphones', available=True)],
            mic_inputs=[dict(id='desk-mic', name='USB microphone', available=True)],
            sources=[dict(id='music', name='Music')],
        )
        self.switch_model = dict(
            available=True,
            platform=platform,
            capabilities=dict(
                mac_tap_no_blackhole=platform == 'macos',
                tap_only_clock_available=platform == 'macos',
                supports_duplex_all_apps=True,
                supports_per_app_routing=True,
                supports_per_app_remote_only=platform in ('macos', 'linux'),
                supports_other_apps_exclusion=platform in ('macos', 'linux'),
                supports_local_level=True,
            ),
            local_level=0.0,
            master_level=0.0,
            peer_levels={},
            programme_levels={},
            active_send_peers=[],
            active_receive_peers=[],
            peer_links={
                PEER: dict(
                    connected=True,
                    switch_capable=True,
                    approval_capable=True,
                    approved=True,
                    approval=ApprovalState('approved'),
                    remote_route={},
                    send_live=False,
                    receive_live=False,
                    send_starting=False,
                    send_blocker='',
                    receive_blocker='',
                ),
            },
            focused_peer='',
            local_send_blocker='',
            local_receive_blocker='',
            paused=False,
        )

    def switch_status(self):
        return self.switch_model

    def snapshot(self, peer=None, *, discover=False):
        if peer is not None:
            return self.states.get(peer, ApprovalState())
        return self.devices

    def automatic_status(self):
        return self.fixture_model

    def active(self, *, role='controller', sound=None, mic=None, virtual_mic_name=''):
        self.fixture_model = dict(peer=PEER, state='active', role=role, virtual_mic_name=virtual_mic_name,
                                  rows=dict(sound=sound or route(), mic=mic or route('muted', 'muted', 'local')))

    def hear_prompt(self):
        return self.offer

    def respond_to_hear_prompt(self, offer, *, allow):
        if offer is None or offer != self.offer:
            return False
        self.calls.append(('hear_prompt', allow))
        self.offer = None
        if allow:
            self.fixture_model.update(peer=PEER, state='waiting', role='controller')
        return True

    def respond_to_audio_approval(self, peer, request, *, allow):
        if self.snapshot(peer).request != request:
            return False
        self.calls.append(('respond', peer, request, allow))
        self.states.pop(peer)
        return True

    def retry_expired_audio_approval(self, peer, request):
        state = self.snapshot(peer)
        if state.state != 'expired' or state.request != request:
            return False
        self.calls.append(('ask_again', peer, request))
        self.states.pop(peer)
        return True

    def cancel(self, peer, request):
        self.calls.append(('cancel', peer, request))
        return True

    def allow_visit_sound(self, peer):
        self.calls.append(('allow_sound', peer))
        return True

    def ensure_hear_approval(self, peer, *, sending=False):
        self.calls.append(('ask', peer, 'sending') if sending else ('ask', peer))
        return True

    def sound_capture_setup(self):
        return None

    def mic_capture_setup(self):
        return getattr(self, 'mic_setup_fix', None)

    def request_mic_capture_setup(self, *, confirmed=False):
        self.calls.append(('request_mic_setup', confirmed))
        return True

    def take_audio_fix_highlight(self):
        return None

    def local_automatic_fix(self, key):
        return self.fix.get(key)

    def show_remote_audio_fix(self, key):
        self.calls.append(('show_fix', key))
        return True

    def retry_automatic(self, key):
        self.calls.append(('retry', key))
        return True

    def resume(self):
        self.calls.append(('resume',))

    def save(self, raw):
        self.calls.append(('save',))
        self.settings['audio_follow'] = raw
