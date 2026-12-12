"""Session-local arming of saved display assignments; native adapters own viewer checks."""

import copy

from core import display_peers, protocol


class Runtime:
    def __init__(self, platform, live):
        self.platform, self.live = platform, live
        self._confirmed = {}
        self._settings = {}
        self._paused = False
        self._visit = None

    def _snapshot(self, settings, display):
        saved = settings.get('display_peers', {})
        if not isinstance(saved, dict):
            return None
        assignments = saved.get('assignments')
        binding = assignments.get(display) if isinstance(assignments, dict) else None
        return copy.deepcopy((saved.get('host_displays'), binding))

    def activate(self, settings, display):
        """Call only after explicit confirmation of the visible viewer and its input settings."""
        compiled = display_peers.compile_routes(settings, platform=self.platform, live=self.live)
        if compiled['inactive'].get(display) not in (None, 'no_host_contact'):
            return False
        candidate = self._selected(settings, {display})
        compiled = display_peers.compile_routes(candidate, platform=self.platform, live=self.live)
        if not any(route['host_display'] == display for route in compiled['routes']):
            return False
        self._confirmed[display] = self._snapshot(settings, display)
        return any(route['host_display'] == display for route in self.refresh(settings)['routes'])

    def deactivate(self, display=None):
        if display is None:
            self._confirmed.clear()
        else:
            self._confirmed.pop(display, None)

    def _selected(self, settings, displays):
        selected = copy.deepcopy(settings)
        saved = selected.get('display_peers')
        if isinstance(saved, dict) and isinstance(saved.get('assignments'), dict):
            saved['assignments'] = {key: value for key, value in saved['assignments'].items() if key in displays}
        return selected

    def refresh(self, settings, paused=False):
        self._paused = paused
        result = display_peers.compile_routes(settings, platform=self.platform, live=self.live, paused=paused)
        for display in list(self._confirmed):
            if (result['inactive'].get(display) not in (None, 'no_host_contact')
                    or self._confirmed[display] != self._snapshot(settings, display)):
                self._confirmed.pop(display, None)
        routes = []
        entries = settings.get('peers')
        peers = {entry['id']: entry for entry in entries
                 if isinstance(entry, dict) and isinstance(entry.get('id'), str)} if isinstance(entries, list) else {}
        for display in list(self._confirmed):
            binding = self._snapshot(settings, display)[1]
            caps = peers.get(binding.get('peer'), {}).get('caps') if isinstance(binding, dict) else None
            if not isinstance(caps, (list, tuple, set)) or protocol.DISPLAY_PEER_CAPABILITY not in caps:
                self._confirmed.pop(display, None)
                result['inactive'][display] = 'display_peer_unsupported'
        for route in result['routes']:
            display, peer = route['host_display'], route['zone']['peer']
            if protocol.DISPLAY_PEER_CAPABILITY not in peers.get(peer, {}).get('caps', []):
                result['inactive'][display] = 'display_peer_unsupported'
                self._confirmed.pop(display, None)
            elif self._confirmed.get(display) != self._snapshot(settings, display):
                result['inactive'][display] = 'confirmation_required'
            else:
                routes.append(route)
        if routes or self._confirmed:
            selected = display_peers.compile_routes(self._selected(settings, self._confirmed),
                                                    platform=self.platform, live=self.live, paused=paused)
            result['routes'] = selected['routes']
            for display in self._confirmed:
                result['inactive'].pop(display, None)
            result['inactive'].update(selected['inactive'])
        else:
            result['routes'] = []
        self._settings = copy.deepcopy(settings) if result['routes'] else {}
        return result

    def begin(self, route):
        """Recheck readiness immediately before requesting ownership; never returns wire state."""
        if route not in self.refresh(self._settings, self._paused)['routes']:
            return None
        self._visit = copy.deepcopy(route)
        return copy.deepcopy(route['return_zone'])

    def cancel(self):
        route, self._visit = self._visit, None
        return route
