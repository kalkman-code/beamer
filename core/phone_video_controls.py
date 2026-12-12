"""Attended Mobile-page actions for a session-only phone screen view."""

from core.i18n import N_

TITLE = N_('Screen on phone')
CHOOSE = N_('Choose a connected phone and a screen.')
SHARING = N_('Shown on a phone')
WAITING = N_('Waiting for the phone.')
UNAVAILABLE = N_('Screen sharing is unavailable. Check permissions and reconnect the phone.')
START = N_('Start sharing')
ALLOW = N_('Allow screen view')
DECLINE = N_('Decline request')
REQUESTED = N_('Your phone asks to view a screen. Choose a screen, then allow sharing.')
STOP = N_('Stop sharing')
PERMISSION = N_('Allow screen capture')


class PhoneVideoControls:
    def __init__(self, controller, source, *, indicator, peers, displays, permission=None):
        self.controller, self.source = controller, source
        self.indicator, self._peers, self._displays = indicator, peers, displays
        self.permission = permission
        self.status, self._serial = CHOOSE, None
        self.refresh()

    def runtime(self):
        owner = getattr(self.controller, 'sender', self.controller)
        return getattr(getattr(owner, 'beam_endpoint', None), 'runtime', None)

    @property
    def service(self):
        return getattr(self.controller, 'video_service', None)

    def arm(self):
        runtime = self.runtime()
        self._serial = runtime.physical_serial() if runtime is not None else None

    def refresh(self):
        if self.source is not None and self.service is None:
            self.controller.install_phone_video_source(self.source, indicator=self.indicator)
        if self._serial is None:
            self.arm()
        if self.service is not None:
            snapshot = self.service.snapshot()
            if snapshot.get('request') is not None and not snapshot['sharing']:
                if self.status != UNAVAILABLE:
                    self.status = REQUESTED
                return
            if snapshot['sharing']:
                self.status = SHARING
            elif snapshot['peer'] is not None:
                self.status = WAITING
            elif self.status in (SHARING, WAITING):
                self.status = CHOOSE

    def choices(self):
        targets = dict((peer, key) for key, peer in self.service.targets()) if self.service is not None else {}
        peers = [(row['id'], row.get('name') or row.get('platform') or '') for row in self._peers()
                 if row.get('id') in targets and row.get('platform') in ('ios', 'android')
                 and row.get('in_use', True) is True]
        return peers, list(self._displays())

    def start(self, peer, display):
        service = self.service
        target = next((key for key, candidate in service.targets() if candidate == peer), None) if service else None
        valid_peers, displays = self.choices()
        request = service.request_snapshot() if service is not None else None
        try:
            result = bool(target is not None and peer in dict(valid_peers) and display in dict(displays)
                and (request is None or request['peer'] == peer)
                and service.start(target, display, request['profile'] if request else 'small',
                                  local_serial=self._serial))
            self.status = WAITING if result else UNAVAILABLE
            return result
        finally:
            self.arm()

    def allow_capture(self):
        runtime = self.runtime()
        try:
            if (self.permission is None or runtime is None or self._serial is None
                    or runtime.local_approval(self._serial) is not True):
                self.status = UNAVAILABLE
                return False
            result = self.permission() is True
            self.status = CHOOSE if result else UNAVAILABLE
            self.refresh()
            return result
        finally:
            self.arm()

    def stop(self):
        request = self.service.request_snapshot() if self.service is not None else None
        if self.service is not None:
            if request is not None:
                self.service.decline_request(request['peer'])
            self.service.stop()
        self.status = CHOOSE

    def close(self):
        if self.service is not None and self.service.source is self.source:
            self.service.close()
        elif self.source is not None:
            self.source.stop()
