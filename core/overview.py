"""Desk presentation; quick controls retain their canonical settings actions."""

from collections import deque
from math import ceil, floor, isfinite, log10
from statistics import median
from time import monotonic

from core import display_identity, feature_flags, node_mode, peerlist, profiles
from core.i18n import N_, tr, trc, trn
from core.row_descriptions import OPTION_PILL_SIZE, STATE_PILL_SIZE, setting_header_width


PURPOSE = N_("Quick controls for this computer.")
GLOBAL_SEARCH = N_("Search all settings")
PAGE_SEARCH = N_("Search this page")

SECTION_GAP = 4
PAGE_PADDING = 8
HEADING_WIDTH = 132
INLINE_SECTION_WIDTH = 600
LATENCY_GRAPH_MIN = 56
LATENCY_SECONDS = 180
LATENCY_SAMPLES = LATENCY_SECONDS + 1
HISTORY_RANGES = ((180, N_('3 min')), (1800, N_('30 min')), (86400, N_('24 h')))
CHART_MIN = 96
CHART_MAX = 280
FACT_HEIGHT = 50
FACT_GAP = 8
READOUTS = (('now', N_('Now')), ('average', N_('Average')), ('p95', N_('95% under')),
            ('range', N_('Range')), ('jitter', N_('Jitter')))
CONNECTION_ADDRESS_WIDTH = 550
CONNECTION_IDENTITY_ROOM = 72
LATENCY_FIELDS = ('average', 'range', 'jitter')
COMPACT_GROUPS = frozenset(('crossing', 'features'))
# Reserve more of a short Windows viewport for the connection and reduce the chart height.
COMPACT_HEIGHT = 500

# Keep closely related quick controls together within the same page section.
PAIRED_ROWS = {
    'transfers': ('send', 'receive'),
    'audio': ('audio', 'output'),
}

# Each page's most-changed settings, in sidebar order. A row is (key, caption, control kind);
# Computers holds the live connection instead of rows. Readiness is no group: it appears only as
# an attention row when something needs fixing.
GROUPS = (
    ('crossing', N_('Crossing'), (('crossing', N_('Allow crossing'), 'switch'),)),
    ('features', N_('Keyboard & mouse'), (('input', N_('Send keyboard and mouse'), 'menu'),)),
    ('design', N_('Design'), (('animation', N_('Crossing animations'), 'link'),
                              ('shuffle', N_('Shuffle crossing effects'), 'link'))),
    ('mobile', N_('Mobile'), (('phones', N_('Phones'), 'action'),)),
    ('transfers', N_('Transfers'), (('send', N_('Send my clipboard'), 'switch'), ('receive', N_('Accept shared clipboard'), 'switch'),
                                    ('files', N_('Allow incoming file offers'), 'switch'))),
    ('audio', N_('Audio'), (('audio', N_('Hear the computer you control'), 'switch'), ('output', N_('Output device'), 'menu'))),
    ('computers', N_('Computers'), ()),
    ('app', N_('App'), (('appearance', N_('Appearance'), 'menu'),)),
)
QUICK_LINKS = {
    'crossing': N_('Open Crossing settings'),
    'input': N_('Open Keys & mouse settings'),
    'animation': N_('Open Design settings'),
    'shuffle': N_('Open Design settings'),
    'send': N_('Open Transfers settings'),
    'receive': N_('Open Transfers settings'),
    'files': N_('Open Transfers settings'),
    'audio': N_('Open Audio'),
}

QUICK_HELP = {
    'crossing': N_('Turn this off to pause crossings. You can still bring input back.'),
    'shuffle': N_('Changes style, colour, size and length together. Use Design to adjust them separately.'),
}

# Where each row's chevron leads, as (page, section) in the Qt ledger's
# terms; the native window maps the few names it keeps differently.
DESTINATIONS = {
    'crossing': ('crossing', 'map'), 'input': ('features', 'input-mode'),
    'animation': ('design', 'on-screen'), 'shuffle': ('design', 'shuffle'), 'phones': ('mobile', 'phones'),
    'send': ('transfers', 'clipboard'), 'receive': ('transfers', 'clipboard'), 'files': ('transfers', 'receiving'),
    'audio': ('audio', 'routing-status'), 'output': ('audio', 'routing-status'), 'appearance': ('app', 'this-window/appearance'),
    'readiness': ('readiness', 'permissions'),
    'tray': ('app', 'tray'),
}
APPEARANCES = (('system', N_('System')), ('light', N_('Light')), ('dark', N_('Dark')))
INPUT_MODES = (('both', N_('Keyboard and mouse')), ('keyboard', N_('Keyboard only')), ('mouse', N_('Mouse only')))


def profile_choices(settings):
    """The global profile choices and the saved active profile."""
    active = profiles.active_id(settings)
    try:
        choices = [(entry['id'], profiles.profile_label(entry)) for entry in profiles.profile_list(settings)]
    except (KeyError, TypeError, AttributeError):
        choices = []
    # An active register can arrive before the profile's name.
    if choices and all(ident != active for ident, _ in choices):
        choices.append((active, profiles.profile_label(None)))
    return choices, active


def profile_chip_count(widths, available, more, gap=6):
    """Fit a prefix of full profile labels and reserve the overflow action when needed."""
    if sum(widths) + gap * max(0, len(widths) - 1) <= available:
        return len(widths)
    available -= more
    for index, width in enumerate(widths):
        available -= width + gap
        if available < 0:
            return index
    return len(widths)


def node_policy_label(settings, peer):
    name = peerlist.label_for(peerlist.desktops(settings.get('peers', [])), peer_id=peer,
                              hide=bool(settings.get('hide_addresses')))
    return tr('Manage Node policy for {name}…').format(name=name) if name else tr('Manage selected computer')


def node_copy(settings, peer, state):
    if state.checked:
        peer = node_mode.load_record(settings).get('parent_id', peer)
    elif state.offer is not None:
        peer = state.offer['peer_id']
    name = peerlist.label_for(peerlist.desktops(settings.get('peers', [])), peer_id=peer,
                              hide=bool(settings.get('hide_addresses')))
    if not name:
        return state.caption, ''
    return (tr('Node: hand every control to {name}').format(name=name),
            tr('On: this computer gives up its own controls and matches {name} on every page.').format(name=name))


def shuffled(crossing):
    return any(bool(crossing.get(key, False)) for key in ('surprise_style', 'surprise_colour', 'surprise_size', 'surprise_length'))


def readiness_status(grants_ready, launch_ready, input_ready):
    return tr('Ready') if grants_ready and launch_ready and input_ready else tr('Needs attention')

# The two native ledgers use different keys for some of the same controls.
TARGETS = {
    'crossing': ('crossing:crossing-ways', 'crossing:ways', 'crossing-ways'),
    'features': ('input-mode',),
    'design': ('styles', 'animation-styles'),
    'transfers': ('clipboard', 'clipboard-sharing', 'file-sending'),
    'readiness': ('access', 'permissions'),
    'app': ('appearance', 'app-appearance'),
    'advanced': ('diagnostics', 'advanced-details'),
}


def target(entries, page, section=None):
    if page in ('advanced', 'connection'):
        page, section = 'computers', section or 'connection'
    candidates = [entry for entry in entries if entry.page == page]
    if section is not None:
        exact = next((entry for entry in candidates if entry.key == section), None)
        if exact is not None:
            return exact
    titles = {'readiness': N_('Accessibility'), 'audio': N_('Hear the computer you control'),
              'computers': N_('Pair a computer'), 'mobile': N_('Pair a phone')}
    title = titles.get(page)
    if title is not None:
        match = next((entry for entry in candidates if entry.title == tr(title)), None)
        if match is not None:
            return match
    for key in TARGETS.get(page, ()):
        match = next((entry for entry in candidates if entry.key == key), None)
        if match is not None:
            return match
    # Pages without a ledger (Computers, Audio, Mobile) expose native labelled rows.
    return next((entry for entry in candidates if not entry.key.startswith('label:')), None) or next(iter(candidates), None)


def connection(settings, response, peer_id, link, samples=(), endpoint=None):
    """Resolve endpoint by identity before formatting any visible or accessible text."""
    label, milliseconds, connected = response
    peers = peerlist.desktops(settings.get('peers', []))
    peer = next((item for item in peers if item.get('id') == peer_id), None)
    if not connected:
        peer = peer or next(iter(peers), None)
        peer_id = peer.get('id') if peer else None
        label = (peer.get('label') or peer.get('name') or tr('Unnamed computer')) if peer else tr('No computer paired')
    measured = connected and milliseconds is not None and isfinite(milliseconds) and milliseconds >= 0
    timing = tr('{value} ms').format(value=milliseconds) if measured else tr('Not measured')
    history = ([value for value in samples if isfinite(value) and value >= 0][-LATENCY_SAMPLES:]
               if measured else [])
    if measured and not history:
        history = [milliseconds]
    address = ''
    if peer is not None:
        host, port = endpoint or (peer.get('host', ''), peer.get('port', ''))
        if host:
            address = f'[{host}]:{port}' if ':' in str(host) else f'{host}:{port}' if port else str(host)
    hide = settings.get('hide_addresses', False)
    if hide and (connected or peer):
        neutral = peerlist.label_for(peers, peer_id=peer_id, hide=True) or tr('Another computer')
        label, address = display_identity.present(label, address, hide=hide, neutral=neutral)
    known = [response[0], *(peer.get(key) for key in ('name', 'label', 'host') if peer)]
    if endpoint:
        known.append(endpoint[0])
    status = display_identity.redact(str(link), hide, known)
    identity = str(label) + (' · ' + status if connected else ' · ' + tr('Offline') if peer else '')
    if hide:
        address = tr('Addresses hidden')
    return dict(peer_id=peer_id, identity=identity, timing=timing, endpoint=address,
                connected=bool(connected), samples=history, fields=latency_fields(history),
                # Only the platform leaves with the card: the peer record holds the address.
                platform=peer.get('platform') if peer else None)


def latency_scale(samples):
    """Keep evenly spaced ticks close to the measured range."""
    target = max(5, max(samples, default=0)) / 5
    magnitude = 10 ** floor(log10(target))
    step = next(factor * magnitude for factor in (1, 2, 2.5, 5, 10) if factor * magnitude >= target)
    return tuple(index * step for index in range(6))


def latency_axis_labels():
    return tuple(tr('−{value} min').format(value=value) for value in (3, 2, 1)) + (tr('Now'),)


def history_axis_labels(seconds):
    if seconds == LATENCY_SECONDS:
        return latency_axis_labels()
    unit = tr('−{value} h') if seconds >= 3600 else tr('−{value} min')
    width = seconds // (3600 if seconds >= 3600 else 60)
    return tuple(unit.format(value=value) for value in (width, 2 * width // 3, width // 3)) + (tr('Now'),)


class LatencyLog:
    def __init__(self):
        self._samples = deque(maxlen=HISTORY_RANGES[-1][0] + 1)
        self._events = deque()
        self.peer = None
        self.owner = None
        self.connected = False
        self.connected_at = None

    def clear(self):
        self._samples.clear()
        self._events.clear()

    def observe(self, peer, connected, owner, *, at=None):
        now = monotonic() if at is None else at
        if peer is not None and self.peer is not None and peer != self.peer:
            self.clear()
            self.connected = False
            self.connected_at = None
        if peer is not None:
            self.peer = peer
        if connected and not self.connected:
            if self.connected_at is not None:
                self._events.append((now, 'reconnect'))
            self.connected_at = now
        if self.owner is not None and owner != self.owner:
            self._events.append((now, 'crossing'))
        self.connected = bool(connected)
        self.owner = owner
        cutoff = now - HISTORY_RANGES[-1][0]
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()

    def append(self, value, *, at=None):
        if isfinite(value) and value >= 0:
            self._samples.append((monotonic() if at is None else at, value))

    def recent(self, seconds=LATENCY_SECONDS):
        now = monotonic()
        while self._samples and now - self._samples[0][0] > HISTORY_RANGES[-1][0]:
            self._samples.popleft()
        samples = []
        for at, value in reversed(self._samples):
            if now - at > seconds:
                break
            samples.append((value, max(0, now - at)))
        samples.reverse()
        return [value for value, _ in samples], [age for _, age in samples]

    def events(self, seconds):
        now = monotonic()
        return [(max(0, now - at), kind) for at, kind in self._events if now - at <= seconds]


def latency_readouts(samples, current):
    values = {'now': current}
    if samples:
        ordered = sorted(samples)
        values['average'] = f'{sum(samples) / len(samples):.1f}'
        values['p95'] = f'{ordered[ceil(len(ordered) * .95) - 1]:g}'
        if len(samples) > 1:
            values['range'] = f'{ordered[0]:g}–{ordered[-1]:g}'
            jitter = sum(abs(current - previous) for previous, current in zip(samples, samples[1:]))
            values['jitter'] = f'{jitter / (len(samples) - 1):.1f}'
    return values


def chart_data(samples, ages, seconds, width):
    """Use five-second bands, combining bins only when they share screen pixels."""
    stats = latency_readouts(samples, None)
    target = max(3, float(stats.get('p95', 0)) * 1.25) / 3
    magnitude = 10 ** floor(log10(target))
    step = next(factor * magnitude for factor in (1, 2, 2.5, 4, 5, 10) if factor * magnitude >= target)
    ticks = tuple(index * step for index in range(4))
    interval = 5 * max(1, ceil(seconds / max(1, width) / 5))
    buckets = {}
    spikes = []
    events = []
    for age, value in zip(ages, samples):
        buckets.setdefault(int(age // interval), []).append(value)
        if value > ticks[-1]:
            spikes.append((age, value))
        if value > 20:
            events.append((age, 'spike'))
    bin_values = [(min(seconds, (index + .5) * interval), min(values), median(values), max(values))
                  for index, values in sorted(buckets.items(), reverse=True)]
    return ticks, bin_values, spikes, events, stats.get('average')


def section_columns(width, *, compact=False):
    # Keep room for the widest ordinary menu before putting settings in adjacent columns.
    control = OPTION_PILL_SIZE[0] if compact else STATE_PILL_SIZE[0]
    minimum = setting_header_width(0, control, inset=32)
    return 3 if width >= 3 * minimum + 16 else 2 if width >= 2 * minimum + 8 else 1


def section_span(index, count, columns):
    return columns - index % columns if index == count - 1 else 1


def field_capacity(width, height, minimum=218):
    rows = 2 if height >= 720 else 1
    columns = min(3 if rows == 2 else 4, max(1, int((width + 8) // (max(218, minimum) + 8))))
    if width < 530 or height < 490:
        return columns, 0
    return columns, columns * rows


def dashboard_space(width, height, minimum, facts, measured):
    """Give each complete fact row room once the response chart is readable."""
    pitch = FACT_HEIGHT + FACT_GAP
    columns = min(4, max(1, int((width + FACT_GAP) // (max(218, minimum) + FACT_GAP))))
    rows = min(facts // columns, max(0, int((height - CHART_MIN) // pitch)))
    chart_minimum = 64 if height < CHART_MIN else CHART_MIN
    chart_limit = CHART_MAX if measured else CHART_MIN
    chart = max(chart_minimum, min(height - rows * pitch, chart_limit))
    return columns, columns * rows, chart


def dashboard_facts(settings, card, history, *, input_status, version):
    facts = {key: (key, title, value) for key, title, value in
             live_fields(settings, card, input_status=input_status)}
    for key in ('input', 'platform', 'address'):
        if key in facts:
            yield facts[key]
    if settings.get('name'):
        yield 'computer', tr('This computer'), settings['name']
    if history.connected and history.connected_at is not None:
        minutes = max(0, int((monotonic() - history.connected_at) / 60))
        yield 'uptime', tr('Link up for'), tr('{value} min').format(value=minutes)
    crossings = [age for age, kind in history.events(86400) if kind == 'crossing']
    if crossings:
        minutes = int(crossings[-1] / 60)
        yield 'last-crossing', tr('Last crossing'), tr('{value} min ago').format(value=minutes)
        yield 'crossings', tr('Crossings in 24 h'), str(len(crossings))
    if version:
        yield 'version', tr('Beamer version'), version


def live_fields(settings, card, *, input_status='', audio_state=None, transfers=None):
    """Yield measured or saved facts in the order they earn space on the Overview."""
    if input_status:
        yield 'input', tr('Input owner'), input_status
    if card['endpoint'] and card['peer_id']:
        yield 'address', tr('Address'), card['endpoint']
    platform = {
        'mac': tr('macOS'), 'macos': tr('macOS'),
        'windows': tr('Windows'), 'linux': tr('Linux'),
    }.get(card['platform'])
    if platform:
        yield 'platform', tr('Paired platform'), platform
    if audio_state and audio_state.get('status'):
        status = tr('Unavailable') if audio_state.get('permission') == 'unavailable' else audio_state['status']
        yield 'audio', tr('Audio'), status
    if feature_flags.PHONE_FEATURES:
        count = sum(peerlist.is_phone(peer) for peer in settings.get('peers', []))
        yield 'phones', tr('Phones'), trn('{count} paired phone', '{count} paired phones', count).format(count=count)
    if transfers is not None:
        count = sum(item.get('state') in ('preparing', 'awaiting_accept', 'transferring') for item in transfers)
        yield 'transfers', tr('Transfers'), trn('{count} active transfer', '{count} active transfers', count).format(count=count)


def latency_fields(samples):
    if not samples:
        return {}
    fields = {'average': tr('Average {value} ms').format(value=f'{sum(samples) / len(samples):.1f}')}
    if len(samples) > 1:
        fields['range'] = tr('Range {low}–{high} ms').format(low=f'{min(samples):g}', high=f'{max(samples):g}')
        jitter = sum(abs(current - previous) for previous, current in zip(samples, samples[1:]))
        fields['jitter'] = tr('Jitter {value} ms').format(value=f'{jitter / (len(samples) - 1):.1f}')
    return fields


def visible_latency_fields(available, field_widths):
    visible = []
    for key in LATENCY_FIELDS:
        if key not in field_widths or available < field_widths[key]:
            break
        visible.append(key)
        available -= field_widths[key]
    return visible


def summaries(settings, *, response, link, readiness, audio, paused=False):
    """Only derive values from current settings and live adapter snapshots."""
    peers = settings.get('peers', [])
    desktops = peerlist.desktops(peers)
    mobile = [peer for peer in peers if peerlist.is_phone(peer)]
    _, milliseconds, connected = response
    timing = tr('{value} ms').format(value=milliseconds) if connected and milliseconds is not None else tr('Not measured')
    mode = {"both": N_("Keyboard and mouse"), "keyboard": N_("Keyboard only"),
            "mouse": N_("Mouse only")}.get(settings.get('input_mode', 'both'), N_("Keyboard and mouse"))
    appearance = {'system': tr('System'), 'light': trc('appearance', 'Light'), 'dark': tr('Dark')}.get(settings.get('appearance'), tr('System'))
    def paired(items):
        names = [str(item.get('label') or item.get('name') or '') for item in items]
        names = [name for name in names if name]
        count = tr('{count} paired').format(count=len(items))
        return count + (' · ' + ', '.join(names) if names else '')
    return {
        'crossing': tr('Paused') if paused else tr('On'),
        'features': tr(mode),
        'design': tr('Shuffle styles') if settings.get('crossing', {}).get('surprise_style', False) else tr('Fixed style'),
        'mobile': paired(mobile),
        'transfers': tr('Send') + ': ' + tr('On' if settings.get('clipboard_send_enabled', True) else 'Off') + ' · ' + tr('Receive') + ': ' + tr('On' if settings.get('clipboard_receive_enabled', True) else 'Off'),
        'audio': audio,
        'computers': paired(desktops),
        'readiness': readiness,
        'app': appearance,
        'advanced': link + ' · ' + timing,
        'app-beam': tr('View only'),
    }
