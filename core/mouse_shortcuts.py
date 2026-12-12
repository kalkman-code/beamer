"""Side-button presses reserved by the physical source while its mouse is away."""


class MouseShortcuts:
    def __init__(self):
        self._consumed = set()

    def button(self, name, down, *, away, back=False, forward=False):
        consumed = name in self._consumed
        # A new physical down starts a new press. Wayland may end capture before the previous up.
        self._consumed.discard(name)
        if not down and consumed:
            return "consume"
        if not down or not away:
            return None
        action = "home" if name == "back" and back else "next" if name == "forward" and forward else None
        if action is not None:
            # Ownership and settings can change before release; that release still belongs to us.
            self._consumed.add(name)
        return action
