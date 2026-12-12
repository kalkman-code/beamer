"""Check synthetic parent delivery without loading Qt."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from core.tests.app_methods import load_methods


class WheelForwardingTests(unittest.TestCase):
    def setUp(self):
        self.event = Mock()
        self.event.spontaneous.return_value = False
        self.factory = Mock(side_effect=lambda *_: Mock(isAccepted=Mock(return_value=False)))
        self.send = Mock()
        owner = load_methods("win_app/widgets.py", "_ScrollFocus", ["_pass_wheel"], {
            "QWheelEvent": self.factory,
            "QApplication": SimpleNamespace(sendEvent=self.send),
            "Qt": SimpleNamespace(WidgetAttribute=SimpleNamespace(WA_NoMousePropagation=1)),
        })
        self.forward = owner()._pass_wheel
        self.page = Mock()
        self.page.isWindow.return_value = True
        self.container = Mock()
        self.container.isWindow.return_value = False
        self.container.testAttribute.return_value = False
        self.container.parentWidget.return_value = self.page
        self.widget = Mock()
        self.widget.parentWidget.return_value = self.container

    def test_synthetic_delivery_walks_to_accepting_parent_once_and_keeps_metadata(self):
        def deliver(parent, event):
            event.isAccepted.return_value = parent is self.page

        self.send.side_effect = deliver
        self.assertTrue(self.forward(self.widget, self.event))
        self.assertEqual([call.args[0] for call in self.send.call_args_list],
                         [self.container, self.page])
        self.event.accept.assert_called_once_with()
        forwarded = self.send.call_args.args[1]
        forwarded.setTimestamp.assert_called_once_with(self.event.timestamp())
        self.assertEqual(self.factory.call_args.args, (
            self.page.mapFromGlobal(self.event.globalPosition()), self.event.globalPosition(),
            self.event.pixelDelta(), self.event.angleDelta(), self.event.buttons(), self.event.modifiers(),
            self.event.phase(), self.event.inverted(), self.event.source(), self.event.pointingDevice()))

    def test_native_delivery_keeps_qt_propagation_without_resending(self):
        self.event.spontaneous.return_value = True
        self.assertTrue(self.forward(self.widget, self.event))
        self.event.ignore.assert_called_once_with()
        self.send.assert_not_called()

    def test_synthetic_delivery_stops_at_no_propagation_boundary(self):
        self.container.testAttribute.return_value = True
        self.assertTrue(self.forward(self.widget, self.event))
        self.send.assert_called_once()
        self.event.accept.assert_not_called()


if __name__ == "__main__":
    unittest.main()
