
import capture_portal
import desktop_portal
import linux_desktop
from core.return_edge import CORNER_PX, EDGES, PARTS


class Edges:

    def __init__(self, displays, desktop="") -> None:
        self._displays = {key: rect for key, rect in displays.items() if rect.width > 0 and rect.height > 0}
        self._open = {}
        self.kept = {}
        monitors = list(self._displays.values())
        for key, rect in self._displays.items():
            for side in EDGES:
                start, length = self._run(rect, side)
                outer = capture_portal._outer(monitors, rect, side)
                refused = desktop == "kde" and outer != [(start, start + length)]
                self._open[key, side] = [] if refused else outer
                if refused and outer:
                    self.kept[key, side] = [((low - start) / length, (high - start) / length) for low, high in outer]

    @staticmethod
    def _run(rect, side):
        return (rect.y, rect.height) if side in ("left", "right") else (rect.x, rect.width)

    def crosses(self, display, side, span=(0.0, 1.0)) -> bool:
        rect = self._displays.get(display)
        if rect is None:
            return True
        start, length = self._run(rect, side)
        return any(min(high, start + span[1] * length) - max(low, start + span[0] * length) > 1
                   for low, high in self._open[display, side])

    def crossing_parts(self, zone, default_side=""):
        side = zone.get("side", default_side)
        display = zone.get("display")
        parts = zone.get("parts", PARTS)
        if not self._displays or side not in EDGES or (display is not None and display not in self._displays):
            return set(parts)
        low, high = zone.get("contact_span", (0.0, 1.0))
        available = set()
        for key in (self._displays if display is None else [display]):
            rect = self._displays[key]
            start, length = self._run(rect, side)
            for part, (a, b) in zip(PARTS, capture_portal._thirds(rect, side)):
                span = max(low, (a - start) / length), min(high, (b - start) / length)
                if part in parts and self.crosses(key, side, span):
                    available.add(part)
        return available

    def corner_crosses(self, display, corner) -> bool:
        rect = self._displays.get(display)
        if rect is None:
            return True
        vertical, horizontal = corner.split("_")
        for side, far in ((vertical, horizontal == "right"), (horizontal, vertical == "bottom")):
            reach = (CORNER_PX + 1) / self._run(rect, side)[1]
            if self.crosses(display, side, (1.0 - reach, 1.0) if far else (0.0, reach)):
                return True
        return False


def current() -> Edges:
    return Edges(desktop_portal.display_map(), linux_desktop.desktop())
