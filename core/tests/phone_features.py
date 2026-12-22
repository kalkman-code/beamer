"""Scope phone previews and their import-time page catalogues to a test fixture."""

from contextlib import contextmanager
import importlib
import sys
from unittest import mock

from core import feature_flags


def _reload_pages():
    for name in ("core.support_matrix", "support_matrix", "mac_app.support_matrix",
                 "pages_win", "win_app.pages_win", "pages", "mac_app.pages"):
        module = sys.modules.get(name)
        if module is not None:
            importlib.reload(module)


@contextmanager
def phone_features(enabled=True):
    try:
        with (mock.patch.object(feature_flags, "PHONE_FEATURES", enabled),
              mock.patch.object(feature_flags, "PAIRING_QR_VISIBLE", enabled)):
            _reload_pages()
            yield
    finally:
        _reload_pages()
