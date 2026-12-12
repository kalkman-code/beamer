"""Quiet idle links (WIRE.md section 9, "Quiet idle links"): fewer liveness messages while a
link carries nothing real, for peers that both announce `idle_quiet_v1`.

Every idle message wakes a reader and a writer on both machines, and on a Mac whose memory is
compressed each wake pays for page faults, so the idle rate is most of an idle Beamer's CPU.
A link is quiet once QUIET_AFTER_SECONDS pass with no message other than `ping` and `ack` in
either direction. Quiet, the responder's heartbeat `ack` goes every 2 seconds and each end's
`ping` and response probe every 3 seconds; the first real message restores the full rate.

Neither end can see exactly when the other turned quiet, so the silence a reader allows is
chosen by when that silence began: a silence that would end more than SKEW_SECONDS before the
link could turn quiet keeps the full limit (2 s initiator, 2.5 s responder), and any other gets
the quiet limit. The peer's last real message can only be seen up to one transit later than it
was sent, and SKEW_SECONDS covers that.
"""

from core import disk_usage

FIELD = "idle_quiet_v1"
QUIET_AFTER_SECONDS = 10.0
SKEW_SECONDS = 1.0
QUIET_ACK_SECONDS = 2.0
QUIET_PING_SECONDS = 3.0
QUIET_INITIATOR_SILENCE_SECONDS = 4.0
QUIET_RESPONDER_SILENCE_SECONDS = 5.0
LIVENESS_TYPES = frozenset(("ping", "ack"))


def supported(platform) -> bool:
    """Phones keep the full rate: their ports have not changed their watchdogs."""
    return platform in disk_usage.DESKTOPS


def real(message) -> bool:
    """Whether `message` (a dict, or a type string) is anything but liveness."""
    kind = message.get("type") if isinstance(message, dict) else message
    return kind not in LIVENESS_TYPES


class Quiet:
    """One link's view: `enabled` once both ends announced the field."""

    def __init__(self, enabled=False, now=0.0):
        self.enabled = bool(enabled)
        self.last_real = now

    def touch(self, now):
        # Never backwards: a large frame is timed from its first byte, which can be older than a
        # real message sent while it arrived.
        if now > self.last_real:
            self.last_real = now

    def quiet(self, now) -> bool:
        return self.enabled and now - self.last_real >= QUIET_AFTER_SECONDS

    def interval(self, now, full, quiet):
        return quiet if self.quiet(now) else full

    def silence_deadline(self, began, full, quiet) -> float:
        """When a silence that began at `began` ends the link. A real message during it starts
        the full limit again from that message: the peer is back at the full rate one transit
        after it."""
        if not self.enabled:
            return began + full
        start = max(began, self.last_real)
        if start + full <= self.last_real + QUIET_AFTER_SECONDS - SKEW_SECONDS:
            return start + full
        return began + quiet
