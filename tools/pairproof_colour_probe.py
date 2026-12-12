"""Measure the wide colour body's allocation against its live child hints."""
import unittest
import test_qtport_gallery as gallery


class ColourAllocationProbe(unittest.TestCase):
    def test_allocation(self):
        gallery.QtPortGalleryTests.setUpClass()
        case = gallery.QtPortGalleryTests()
        case.setUp()
        self.addCleanup(case.tearDown)
        case.window.resize(1300, 720)
        palette = case.colours()
        palette.mode._buttons['custom'].click()
        case.window.custom_colour_mode._buttons['solid'].click()
        case.window.custom_colour_stops[0].setText('0, 128, 255')
        case.settle()
        module = case.window.colour_module
        for name, widget in [('module', module), ('parent', module.parentWidget()),
                             *[(type(child).__name__, child) for child in module.findChildren(gallery.QWidget)
                               if child.isVisibleTo(module)]]:
            box = widget.geometry()
            layout = widget.layout()
            print('ALLOCATION', name, dict(actual=[box.x(), box.y(), box.width(), box.height()],
                hint=widget.sizeHint().height(), minimum=widget.minimumSizeHint().height(),
                floor=widget.minimumHeight(), ceiling=widget.maximumHeight(),
                hfw=widget.heightForWidth(widget.width()),
                layout_hfw=layout.heightForWidth(widget.width()) if layout else None), flush=True)
