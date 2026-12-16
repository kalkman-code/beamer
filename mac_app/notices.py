"""Post user alerts through macOS notifications, including source runs outside an app bundle."""

import secrets

from core.i18n import N_, tr



def user_notifications():
    """Load the framework only when a notification is requested."""
    import UserNotifications

    return UserNotifications


_PRESENTER = None


def _presenter_class():
    """The centre's delegate class, made once: macOS keeps a notice from the app in front out of
    sight unless its delegate asks to show it, and Beamer's window is often in front when a crossing
    from its own page is refused."""
    global _PRESENTER
    if _PRESENTER is None:
        import objc
        from Foundation import NSObject

        try:
            protocols = [objc.protocolNamed("UNUserNotificationCenterDelegate")]
        except Exception:
            protocols = []

        class BeamerNoticePresenter(NSObject, protocols=protocols):
            def userNotificationCenter_willPresentNotification_withCompletionHandler_(self, _centre, _note, handler):
                handler(self.options)

            def userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(self, _centre, response, handler):
                try:
                    from PyObjCTools import AppHelper

                    AppHelper.callAfter(self.activate, response.notification().request().identifier(),
                                       response.actionIdentifier())
                finally:
                    handler()

        _PRESENTER = BeamerNoticePresenter
    return _PRESENTER


class Notices:
    def __init__(self, logger, framework=user_notifications):
        self.logger = logger
        self.framework = framework
        self._asked = False
        # The centre holds its delegate weakly.
        self._presenter = None
        self._audio_action = None
        self._settings_actions = {}

    def _module(self):
        return self.framework() if callable(self.framework) else self.framework

    def ask(self):
        if self._asked:
            return
        self._asked = True
        try:
            framework = self._module()
            centre = framework.UNUserNotificationCenter.currentNotificationCenter()
            self._presenter = _presenter_class().alloc().init()
            self._presenter.options = (framework.UNNotificationPresentationOptionBanner
                                       | framework.UNNotificationPresentationOptionList
                                       | framework.UNNotificationPresentationOptionSound)
            self._presenter.activate = self._activate
            centre.setDelegate_(self._presenter)
            options = framework.UNAuthorizationOptionAlert | framework.UNAuthorizationOptionSound
            centre.requestAuthorizationWithOptions_completionHandler_(options, lambda *_args: None)
        except Exception:
            self.logger.info("Could not request notification authorisation", exc_info=True)

    def _activate(self, identifier, action):
        if action == 'com.apple.UNNotificationDefaultActionIdentifier':
            open_settings = self._settings_actions.pop(identifier, None)
            if open_settings is not None:
                open_settings()
                return
        entry = self._audio_action
        if entry is None or identifier != entry[0]:
            return
        choices = {'beamer-audio-allow': True, 'beamer-audio-decline': False,
                   'com.apple.UNNotificationDefaultActionIdentifier': None}
        if action in choices:
            self._audio_action = None
            entry[1](choices[action])

    def post(self, title, body, *, audio_action=None, open_settings=None) -> bool:
        self.ask()
        try:
            framework = self._module()
            centre = framework.UNUserNotificationCenter.currentNotificationCenter()
            content = framework.UNMutableNotificationContent.alloc().init()
            content.setTitle_(title)
            content.setBody_(body)
            content.setSound_(framework.UNNotificationSound.defaultSound())
            identifier = secrets.token_urlsafe(24)
            if audio_action is not None:
                category = 'beamer-audio-approval'
                options = framework.UNNotificationActionOptionForeground
                choices = (('beamer-audio-allow', N_('Allow')), ('beamer-audio-decline', N_('Decline')))
                actions = [framework.UNNotificationAction.actionWithIdentifier_title_options_(name, tr(label), options)
                           for name, label in choices]
                settings = framework.UNNotificationCategory.categoryWithIdentifier_actions_intentIdentifiers_options_(
                    category, actions, [], 0)
                centre.setNotificationCategories_({settings})
                content.setCategoryIdentifier_(category)
                self._audio_action = identifier, audio_action
            request = framework.UNNotificationRequest.requestWithIdentifier_content_trigger_(identifier, content, None)
            centre.addNotificationRequest_withCompletionHandler_(request, None)
            if open_settings is not None:
                if len(self._settings_actions) >= 32:
                    self._settings_actions.pop(next(iter(self._settings_actions)))
                self._settings_actions[identifier] = open_settings
            return True
        except Exception:
            self.logger.info("Could not show notification %r: %r", title, body, exc_info=True)
            return False
