"""Switch Beam and the desktop actions on for named tests of a module that otherwise runs with them off.

Beamer 1.6 ships with feature_flags.BEAM_ENABLED off. A test that exercises an action screen calls
actions_on_for at the start of its setUp, before the window is built, so it keeps covering the feature
for 1.6.1. Every other test of the module runs with the flag off.
"""

from unittest import mock

from core import feature_flags


def actions_on_for(case, *names):
    if case._testMethodName in names:
        case.enterContext(mock.patch.multiple(feature_flags, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True))
