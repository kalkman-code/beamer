import unittest

try:
    import theme
    import widgets
    from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
except ImportError:  # PySide6 is only in the Windows build venv
    theme = None


@unittest.skipIf(theme is None, "PySide6 is not installed")
class EmptyNoteTextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_text_set_on_an_unparented_empty_note_does_not_open_a_window(self):
        note = widgets.label("", "note", wrap=True)
        note.setText("Saved")
        self.assertFalse(note.isVisible())
        self.assertFalse(note.isWindow() and note.isVisible())

    def test_the_note_still_shows_once_a_layout_adopts_it(self):
        note = widgets.label("", "note", wrap=True)
        note.setText("Saved")
        host = QWidget()
        QVBoxLayout(host).addWidget(note)
        host.show()
        self.assertTrue(note.isVisible())
        host.close()


if __name__ == "__main__":
    unittest.main()
