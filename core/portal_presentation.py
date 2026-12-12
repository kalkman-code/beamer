"""Paint one live aperture with the same mask, transform and rim as Two portals."""
from core import effects, fx_two_portals
from types import SimpleNamespace
from core import return_edge


def arrival_matches(arrival, edge, point, monitors, display_map):
    if arrival['edge'] != edge or not monitors:
        return False
    if arrival['display'] is not None and arrival['display'] not in display_map:
        return False
    expected = return_edge.arrival_position(monitors, **arrival, display_map=display_map)
    return max(abs(expected[0]-point[0]), abs(expected[1]-point[1])) <= 24


def player_view(view, origin):
    if view is None:
        return None
    frame, candidate, deadline = view
    sx, sy, width, height = candidate['screen']
    x, y = candidate['point']
    candidate = dict(candidate, screen=(sx-origin[0], sy-origin[1], width, height),
                     point=(x-origin[0], y-origin[1]))
    return frame, candidate, deadline


def pens(frame, candidate, origin=(0, 0), os_name='windows', reduced=False):
    if frame is None or candidate is None:
        return []
    sx, sy, width, height = candidate['screen']
    x, y = candidate['point']
    edge = candidate['edge']
    region = dict(kind='corner' if candidate.get('corner') else 'edge', edge=edge)
    state = effects.state(width, height, os_name, 'edge', [fx_two_portals.BLUE], reduced=reduced,
        point=effects.point(x-sx, y-sy), region=SimpleNamespace(**region),
        since=None, pressure=.65, portal_frame=frame)
    pen = effects.draw(fx_two_portals.EFFECTS[0], 'depart', state, (sx-origin[0], sy-origin[1]))
    if pen is None:
        return []
    pen.clip = (sx-origin[0], sy-origin[1], sx+width-origin[0], sy+height-origin[1])
    return [pen]
