"""A string that sends the user to a page names a page the 1.6 window really has.

Both desktop windows include Computers and Mobile, read here from their source.
Connection, Files and Permissions were pages of 1.5 and
earlier, and strings kept naming them after the redesign. Overview now owns the desk summary.
This walks every marked string, so a
page renamed again, or a string written from memory of an old one, fails here.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
import unittest
from pathlib import Path

from core.settings_catalogue import PAGE_TITLES


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location("i18n_extract", ROOT / "tools" / "i18n_extract.py")
i18n_extract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(i18n_extract)

RETIRED = ("Connection", "Files", "Permissions")
# Not the window's pages: Beamer Pocket's own settings screen, and the Beam menu's page.
ELSEWHERE = {
    "Every page",
    "Use Crossing ways to set each computer’s ways. Turning on shared desk profiles keeps each computer’s own ways.",
    "No connected phone can receive files. Check Files in Beamer Pocket's settings.",
    "Menu page is too large",
    "Menu page needs a saved snapshot",
    "This version of Beamer Pocket cannot receive files. Check Files in the phone's settings.",
    "Settings page",
    "Hold the chosen button or key, draw, then release. Escape or Cancel stops capture. Reduced motion keeps text feedback. Other apps may reserve the button. This setting applies to this Mac, separately from Crossing.",
    # Crossing here is the setting group and the style chooser's own label, not a page.
    "The trigger is separate from Crossing. Drawing never changes the selected crossing key.",
    "{name} also has {other} on its {facing}, so no edge leads back here. On {name}'s Crossing page, split that side into thirds or move a computer.",
    "{name} also has {other}, so no edge leads back here. On {name}'s Crossing page, split that side into thirds or move a computer.",
    "No edge on {name} leads back here. Check its Crossing page.",
}
GOES_TO = re.compile(r"\b(?:[Oo]n|[Ii]n|[Uu]nder|[Tt]o|[Ff]rom|[Oo]pen|[Cc]heck|[Ss]ee|[Uu]se)\s+(?:the\s+)?(%s)\b" % "|".join(RETIRED))
AS_SUBJECT = re.compile(r"^(%s) (?:shows|lists|holds)\b" % "|".join(RETIRED))
NAMED_PAGE = re.compile(r"\b([A-Z][a-z]+) (?:page|tab)\b")


def root_pages(path):
    """The ordered page keys and display names declared in PAGES."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "PAGES" for t in node.targets):
            pages = []
            for entry in node.value.elts:
                key, title, *_ = entry.elts
                name = PAGE_TITLES[title.slice.value] if isinstance(title, ast.Subscript) else title.args[0].value
                pages.append((key.value, name))
            return pages
    raise AssertionError("no PAGES in %s" % path)


class PageNames(unittest.TestCase):
    def test_both_desktops_have_matching_task_pages(self):
        mac = root_pages(ROOT / "mac_app" / "pages.py")
        win = root_pages(ROOT / "win_app" / "pages_win.py")
        self.assertEqual(mac, [
            ("overview", "Overview"),
            ("crossing", "Crossing"),
            ("features", "Keys & mouse"),
            ("design", "Design"),
            ("mobile", "Mobile"),
            ("transfers", "Transfers"),
            ("audio", "Audio"),
            ("computers", "Computers"),
            ("readiness", "Readiness"),
            ("app", "App"),
        ])
        self.assertEqual(win, mac)

    def test_no_string_sends_the_user_to_a_retired_page(self):
        found = [text for (_ctx, text, _plural) in i18n_extract.extract() if text not in ELSEWHERE and (GOES_TO.search(text) or AS_SUBJECT.search(text))]
        self.assertEqual(found, [])

    def test_the_beamto_helper_names_no_retired_page(self):
        stale = []
        for path in (ROOT / "native").rglob("*"):
            if path.suffix in (".m", ".strings") and re.search(r"\b(?:%s) page\b" % "|".join(RETIRED), path.read_text(encoding="utf-8")):
                stale.append(path.name)
        self.assertEqual(stale, [])

    def test_a_named_page_is_one_that_exists(self):
        real = {name for _, name in root_pages(ROOT / "mac_app" / "pages.py")}
        wrong = []
        for (_ctx, text, _plural) in i18n_extract.extract():
            if text in ELSEWHERE:
                continue
            for name in NAMED_PAGE.findall(text):
                if name not in real:
                    wrong.append((name, text))
        self.assertEqual(wrong, [])


if __name__ == "__main__":
    unittest.main()
