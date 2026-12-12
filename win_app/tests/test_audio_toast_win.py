"""Exercise foreground toast actions without registering a Windows notification."""

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from xml.etree.ElementTree import fromstring

from audio_toast_win import APP_ID, AudioToast, toast_xml


class AudioToastTests(unittest.TestCase):
    def test_xml_preserves_peer_name_and_labels_actions(self):
        message = 'A & B <Computer> wants to share sound with this computer. Allow or decline in Beamer.'
        root = fromstring(toast_xml(message))
        self.assertEqual(root.get('launch'), 'open')
        self.assertEqual(root.find('visual/binding').findall('text')[1].text, message)
        self.assertEqual([(row.get('arguments'), row.get('content'), row.get('activationType'))
                          for row in root.find('actions')],
                         [('allow', 'Allow', 'foreground'), ('decline', 'Decline', 'foreground')])

    def test_native_activation_dispatches_body_and_both_buttons(self):
        document, notification, activate = Mock(), Mock(), Mock()
        notifier = Mock(setting=1)
        manager = Mock()
        manager.create_toast_notifier.return_value = notifier
        modules = {
            'winrt.windows.data.xml.dom': SimpleNamespace(XmlDocument=lambda: document),
            'winrt.windows.ui.notifications': SimpleNamespace(
                NotificationSetting=SimpleNamespace(ENABLED=1), ToastActivatedEventArgs=object,
                ToastNotification=lambda _document: notification, ToastNotificationManager=manager),
        }
        with patch.dict(sys.modules, modules):
            toast = AudioToast()
            self.assertTrue(toast.show('Request', activate))
            callback = notification.add_activated.call_args.args[0]
            for action in ('open', 'allow', 'decline', 'unknown'):
                callback(notification, Mock(as_=lambda _kind: SimpleNamespace(arguments=action)))
            self.assertEqual([call.args for call in activate.call_args_list],
                             [('open',), ('allow',), ('decline',)])
            manager.create_toast_notifier.assert_called_once_with(APP_ID)
            notifier.show.assert_called_once_with(notification)
            toast.clear()
            notifier.hide.assert_called_once_with(notification)
