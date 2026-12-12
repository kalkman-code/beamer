"""Timers whose callbacks are already bound by the application."""
import logging

import rumps


class AppTimer(rumps.Timer):
    def callback_(self, _sender):
        # rumps searches every App member to bind decorator callbacks. Beamer
        # supplies bound methods or functions; that scan repeats PyObjC lookups.
        try:
            return self.callback(self)
        except Exception:
            logging.getLogger("Beamer").exception("Timer callback failed")
