"""One approved outgoing stream, with a positive list of programme captures.

Never subtract an app from a device recording. Even while a saved exception is
closed or changing PID, only the individual sessions selected here can be sent.
"""

import subprocess
import threading
import time

from core import feature_flags
from core.audio_apps import ALL_APPS, app_sources
from core.audio_engine import MAX_PROGRAMME_INPUTS
from core.audio_macos import UnsupportedTapFormatError
from core.audio_product import (
    OTHER_APPS, ROUTE_FOLLOW, ROUTE_LOCAL, VOLUME_MAX, effective_app_route, effective_other_apps_route,
    has_programme_routes, shared_here_edited, shared_here_muted, shared_here_volume,
)
from core.audio_runtime import SourceBusPump

OPEN_BACKOFF_SECONDS = 1.0
OPEN_BACKOFF_MAX_SECONDS = 30.0
# shared_here_volume is absent on purpose. Moving it must not flush the outgoing mix or abandon an open.
CAPTURE_FIELDS = ('capture_app', 'local_route', 'app_routes', 'other_apps', 'mute_shared_here')


class ProgrammeCapture:
    def __init__(self, adapter, platform, peer, prefs, *, following=False):
        self.adapter = adapter
        self.platform = platform
        self.peer = peer
        # A Follow consent cannot stand in for a fixed playback grant. A fixed
        # stream can also carry Follow inputs during an approved control visit.
        self.automatic = following
        self.lock = threading.RLock()
        self.closed = False
        self._fatal_error = None
        self.inputs = {}
        self._captures = {}
        self.local_volume = VOLUME_MAX
        self._local_problem = ''
        self.failed = set()
        self._open_failures = {}
        self._opened_at = {}
        self._drops = {}
        self.pump = SourceBusPump(on_input_error=self._failed)
        self.bus = self.pump.bus_capture(peer)
        self.configure(prefs)

    def _fail_fatal(self, error):
        with self.lock:
            self._fatal_error = error
            self.closed = True
        self.bus.close()

    def _failed(self, name, error):
        if isinstance(error, (PermissionError, UnsupportedTapFormatError)):
            self._fail_fatal(error)
            return
        # Re-resolve the process on the next discovery pass. One process
        # exiting must not tear down the other programmes or the peer.
        with self.lock:
            self.failed.add(name)

    def _route(self, name):
        if self.prefs.get('capture_app', ALL_APPS) not in (ALL_APPS, name):
            return None
        if name in self.prefs.get('app_routes', {}):
            route = effective_app_route(self.prefs, name)
        else:
            route = self.other
        dest = route['destination']
        fixed = not self.automatic and dest == self.peer
        if route['muted'] or not (fixed or (self.following and dest == ROUTE_FOLLOW)):
            return None
        return route['volume'] / 100., self._local_level(route) < VOLUME_MAX

    def _local_level(self, route):
        return 0 if self.mute_here or route.get('local_muted', False) else self.local_volume

    def _level_here(self, name):
        return self._local_level(effective_app_route(self.prefs, name)
                                 if name in self.prefs.get('app_routes', {}) else self.other)

    def apply_local_levels(self):
        """Called only by the control thread: a native level change can wait on a helper."""
        if not feature_flags.audio_local_level_enabled():
            return
        with self.lock:
            levels = [(capture, self._level_here(name)) for name, capture in self._captures.items()]
        problem = ''
        for capture, level in levels:
            set_level = getattr(capture, 'set_local_level', None)
            if set_level is None:
                continue
            set_level(level)
            problem = capture.local_playback_problem() or problem
        with self.lock:
            self._local_problem = problem

    def local_playback_problem(self):
        with self.lock:
            return self._local_problem

    def configure(self, prefs, *, follow_during_control=False):
        # Called under the service lock. Silence withdrawn inputs synchronously,
        # leaving all native open/close work to the control thread.
        with self.lock:
            # Editing incoming levels or the outgoing fader must not flush the other
            # direction, retry failed captures, or retire a programme opening outside the lock.
            following = self.automatic or follow_during_control
            self.local_volume = shared_here_volume(prefs)
            if (hasattr(self, 'prefs') and self.following == following
                    and all(self.prefs.get(key) == prefs.get(key) for key in CAPTURE_FIELDS)):
                return
            self.following = following
            self.prefs = dict(prefs)  # Also invalidate opens begun on a different control visit.
            self.mute_here = (self.platform in ('macos', 'windows')
                              or feature_flags.audio_local_level_enabled()) and shared_here_muted(
                prefs, self.platform, following=self.automatic)
            self.other = effective_other_apps_route(prefs)
            if (self.automatic and shared_here_edited(prefs) and self.other['destination'] == ROUTE_LOCAL
                    and not has_programme_routes(prefs)):
                # An approved legacy Follow visit without a fixed route would normally
                # capture the selected apps directly. Preserve that choice in the mixer.
                self.other['destination'] = ROUTE_FOLLOW
            self._open_failures.clear()
            self._drops.clear()
            for name in self.inputs:
                route = self._route(name)
                self.pump.update_programme(name, gain=route[0] if route else 0., muted=route is None)
            self.bus.flush()

    def release_withdrawn(self):
        """Close old session mute guards before any destination opens replacements."""
        with self.lock:
            remove = []
            for name, (_, muted_here) in self.inputs.items():
                route = self._route(name)
                if route is None or route[1] != muted_here:
                    remove.append(name)
            for name in remove:
                self.inputs.pop(name)
                self._captures.pop(name, None)
                self._opened_at.pop(name, None)
        for name in remove:
            self.pump.remove_programme(name)

    def refresh(self):
        """Called only by the control thread, outside the service lock."""
        with self.lock:
            if self.closed:
                return
            prefs = self.prefs
        discover = getattr(self.adapter, 'mixer_sources', self.adapter.enumerate_sources)
        for attempt in range(2):
            try:
                sources = app_sources(discover())
                break
            except (PermissionError, UnsupportedTapFormatError) as error:
                self._fail_fatal(error)
                raise
            except (OSError, ValueError, subprocess.SubprocessError):
                if attempt:
                    return
        with self.lock:
            if self.closed or prefs is not self.prefs:
                return
            wanted = {}
            # Prefer explicit selections to background programmes at the native limit.
            sources.sort(key=lambda row: row['id'] not in prefs.get('app_routes', {}))
            for source in sources:
                if len(wanted) == MAX_PROGRAMME_INPUTS:
                    break
                name = source['id']
                route = self._route(name)
                if not route or not source.get('audio', True):
                    continue
                targets = source.get('targets', [name])
                if not targets:
                    continue
                try:
                    ids = tuple(sorted(targets if self.platform == 'linux' else map(int, targets)))
                except (ValueError, TypeError):
                    continue
                wanted[name] = (ids, route[1])
            for name in list(self._open_failures):
                if wanted.get(name) != self._open_failures[name][0]:
                    self._open_failures.pop(name, None)
            now = time.monotonic()
            for name in self.failed & self.inputs.keys():
                spec = self.inputs[name]
                dropped, count = self._drops.get(name, (None, 0))
                steady = now - self._opened_at.get(name, now) >= OPEN_BACKOFF_MAX_SECONDS
                count = 1 if steady or dropped != spec else count + 1
                self._drops[name] = spec, count
                if count > 1:
                    delay = min(OPEN_BACKOFF_MAX_SECONDS, OPEN_BACKOFF_SECONDS * 2 ** min(count - 2, 10))
                    self._open_failures[name] = spec, count - 1, now + delay
            for name in list(self._drops):
                if wanted.get(name) != self._drops[name][0]:
                    self._drops.pop(name)
            remove = [name for name, spec in self.inputs.items()
                      if wanted.get(name) != spec or name in self.failed]
            self.failed.clear()
            for name in remove:
                self.inputs.pop(name)
                self._captures.pop(name, None)
                self._opened_at.pop(name, None)
        for name in remove:
            self.pump.remove_programme(name)
        for name, (ids, mute) in wanted.items():
            spec = (ids, mute)
            now = time.monotonic()
            with self.lock:
                if self.closed or prefs is not self.prefs:
                    return
                if name in self.inputs:
                    continue
                failure = self._open_failures.get(name)
                if failure is not None and failure[0] == spec and now < failure[2]:
                    continue
            try:
                options = dict(mute_local=mute)
                if mute and feature_flags.audio_local_level_enabled():
                    with self.lock:
                        # Open at the chosen level, so an app never bursts at full volume first.
                        # If the level has just reached 100%, the next pass reopens the app untouched.
                        options['local_level'] = min(self._level_here(name), VOLUME_MAX - 1)
                capture = self.adapter.capture_program(ids, **options)
            except (PermissionError, UnsupportedTapFormatError) as error:
                self._fail_fatal(error)
                raise
            except (OSError, ValueError, subprocess.SubprocessError):
                # The programme may have quit between discovery and open.
                # Back off repeated failures for the same target rather than
                # spawning helpers on every poll.
                with self.lock:
                    prev = self._open_failures.get(name)
                    attempts = prev[1] + 1 if prev is not None and prev[0] == spec else 1
                    delay = min(OPEN_BACKOFF_MAX_SECONDS, OPEN_BACKOFF_SECONDS * 2 ** min(attempts - 1, 10))
                    self._open_failures[name] = (spec, attempts, time.monotonic() + delay)
                continue
            try:
                with self.lock:
                    if self.closed or prefs is not self.prefs:
                        return
                    gain, _ = self._route(name)
                    self.pump.add_programme(name, capture, self.peer, gain=gain)
                    self.inputs[name] = (ids, mute)
                    self._captures[name] = capture
                    self._opened_at[name] = time.monotonic()
                    self._open_failures.pop(name, None)
                    capture = None
            finally:
                if capture is not None:
                    capture.close()

    def programme_levels(self):
        # Both snapshots are replaced as a whole. A meter read need not
        # wait for programme discovery or take the capture lock.
        routes = self.prefs.get('app_routes', {})
        levels = self.pump.programme_levels()
        levels[OTHER_APPS] = max((level for name, level in levels.items() if name not in routes), default=0.)
        return levels

    def queue_drops(self):
        return dict(self.bus.queue_drops(), programme_queue_drops=self.pump.mixer.dropped)

    def read_frame(self, timeout):
        with self.lock:
            error = self._fatal_error
        if error is not None:
            raise error
        try:
            return self.bus.read_frame(timeout)
        except OSError:
            with self.lock:
                error = self._fatal_error
            if error is not None:
                raise error
            raise

    def cancel(self):
        # The service revokes synchronously, then closes workers outside its lock.
        with self.lock:
            self.closed = True

    def close(self):
        self.cancel()
        with self.lock:
            self.inputs.clear()
            self._captures.clear()
        self.pump.close()
