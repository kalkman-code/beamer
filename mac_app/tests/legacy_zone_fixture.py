"""Opt only painter acceptance modules into the compatibility controls."""

import unittest
from unittest import mock

from core import feature_flags


def setUpModule():
    unittest.enterModuleContext(mock.patch.multiple(
        feature_flags, LEGACY_ZONE_EDITOR_ENABLED=True, BEAM_ENABLED=True, EDGE_ACTIONS_ENABLED=True))
