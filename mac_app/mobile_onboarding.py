"""Local onboarding presentation; pairing trust and deadlines stay in the core service."""
from core import pairing, feature_flags, mobile_access
from core.i18n import N_


def unlocked(settings):
    return mobile_access.paired(settings)


def device_status(device, *, loaded=True):
    if device is None:
        return N_('Pair a phone to use this')
    if not device.get('connected'):
        return N_('Paired · offline')
    if not device.get('supported'):
        return N_('Update Pocket to edit layouts')
    if not loaded:
        return N_('Connected · loading layouts')
    return N_('Connected')


class PairingCards:
    def __init__(self):
        self.opened = False
        self.live = False
        self.status = 'idle'

    def open(self, service, *, refresh=False):
        if not feature_flags.phone_qr_enabled():
            return
        if self.opened and not refresh:
            return
        if self.live:
            self.cancel(service)
        self.opened = True
        self.live = False
        self.status = 'unavailable'
        if service is None:
            return
        try:
            service.begin_pairing()
        except (pairing.PairingError, OSError):
            service.cancel_pairing()
            return
        self.live = True
        self.status = 'live'

    def cancel(self, service):
        if self.live and service is not None:
            service.cancel_pairing()
        self.live = False
        self.status = 'cancelled'

    def snapshot(self, service, *, hide_addresses=False):
        urls = dict(pairing.POCKET_URLS)
        manual = ''
        seconds = 0
        if self.live and service is not None:
            code = service.code
            seconds = service.seconds_left
            if code is None or seconds <= 0:
                self.live = False
                self.status = service.outcome or 'expired'
            elif not hide_addresses:
                try:
                    urls = service.pocket_qr_texts()
                    if urls['ios'] != pairing.POCKET_URLS['ios']:
                        fields = pairing.read_qr(urls['ios'])
                        manual = f"{fields['host']} · {fields['port']} · {fields['code']}"
                    else:
                        # No LAN address means no usable QR, but the manual code remains useful.
                        manual = code
                except pairing.PairingError:
                    self.cancel(service)
                    self.status = 'unavailable'
                    urls = dict(pairing.POCKET_URLS)
        return dict(urls=urls, manual=manual, seconds=seconds if self.live else 0,
                    live=self.live, status=self.status)
