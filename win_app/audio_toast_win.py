"""Foreground Windows toast actions for the currently running Beamer."""

import logging
from xml.etree.ElementTree import Element, SubElement, tostring

from core.i18n import tr

APP_ID = 'uk.co.kalkman.beamer'
LOG = logging.getLogger(__name__)


def toast_xml(message):
    toast = Element('toast', launch='open')
    binding = SubElement(SubElement(toast, 'visual'), 'binding', template='ToastGeneric')
    SubElement(binding, 'text').text = tr('Audio')
    SubElement(binding, 'text').text = message
    actions = SubElement(toast, 'actions')
    for action, title in (('allow', tr('Allow')), ('decline', tr('Decline'))):
        SubElement(actions, 'action', content=title, arguments=action, activationType='foreground')
    return tostring(toast, encoding='unicode')


class AudioToast:
    def __init__(self):
        self._current = None

    def show(self, message, activate):
        try:
            from winrt.windows.data.xml.dom import XmlDocument
            from winrt.windows.ui.notifications import (
                NotificationSetting, ToastActivatedEventArgs, ToastNotification, ToastNotificationManager,
            )

            notifier = ToastNotificationManager.create_toast_notifier(APP_ID)
            if notifier.setting != NotificationSetting.ENABLED:
                return False
            document = XmlDocument()
            document.load_xml(toast_xml(message))
            toast = ToastNotification(document)

            def clicked(_toast, event):
                action = event.as_(ToastActivatedEventArgs).arguments if event is not None else 'open'
                if action in ('open', 'allow', 'decline'):
                    activate(action)

            token = toast.add_activated(clicked)
            self.clear()
            self._current = notifier, toast, token
            notifier.show(toast)
            return True
        except (ImportError, OSError, RuntimeError, ValueError):
            self.clear()
            LOG.debug('Actionable Windows toast is unavailable', exc_info=True)
            return False

    def clear(self):
        current, self._current = self._current, None
        if current is not None:
            notifier, toast, token = current
            try:
                toast.remove_activated(token)
                notifier.hide(toast)
            except OSError:
                LOG.debug('Could not remove the Audio toast', exc_info=True)
