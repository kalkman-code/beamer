"""Run a module's tests with the Beam and desktop actions switched on.

Beamer 1.6 ships with feature_flags.BEAM_ENABLED off. A module that tests the action engines
imports setUpModule and tearDownModule from here, so its tests keep covering them for 1.6.1.
"""

from unittest import mock

from core import feature_flags

_patch = None


def setUpModule():
    global _patch
    _patch = mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True)
    _patch.start()


def tearDownModule():
    global _patch
    if _patch is not None:
        _patch.stop()
        _patch = None
