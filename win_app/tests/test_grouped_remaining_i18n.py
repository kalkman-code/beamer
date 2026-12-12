"""Repeat the original French App text-fit journey, including all eight capability states."""
import unittest
from test_i18n_pages import LocalisedPages


class FrenchApp(LocalisedPages):
    FIT_LANGUAGES = ('fr',)
    FIT_PAGES = ('app',)
    FIT_INSPECTORS = True


def load_tests(loader, tests, pattern):
    return unittest.TestSuite((FrenchApp('test_all_shipped_languages_render_and_fit_at_narrow_and_wide_widths'),))
