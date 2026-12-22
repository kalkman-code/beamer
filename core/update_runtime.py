"""User-requested download and staging; only the UI thread may close the app."""

import logging
import threading

from core.i18n import N_, tr
from core import quit_reason


LOGGER = logging.getLogger(__name__)

STATUS = {
    'downloading': N_('Downloading update…'),
    'verifying': N_('Verifying update…'),
    'installing': N_('Installing update. Beamer will restart.'),
    'failed': N_("The update could not be installed. Use What's new to download it manually."),
}


def status_text(state):
    return tr(STATUS[state])


class InstallJob:
    def __init__(self, version, platform, *, prepare, dispatch, changed, quit, download=None):
        if download is None:
            from core.update_download import download_release
            download = download_release
        self.version, self.platform = version, platform
        self._prepare, self._download = prepare, download
        self._dispatch, self._changed, self._quit = dispatch, changed, quit
        self._lock = threading.Lock()
        self._cancelled = threading.Event()
        self._running = False
        self._quit_after = None
        self._worker = None

    @property
    def running(self):
        with self._lock:
            return self._running

    def start(self):
        with self._lock:
            if self._running or self._cancelled.is_set():
                return False
            self._running = True
        self._changed('downloading')
        self._worker = threading.Thread(target=self._run, name='Beamer-update-install', daemon=True)
        self._worker.start()
        return True

    def cancel(self):
        with self._lock:
            self._cancelled.set()

    def defer_quit(self, callback):
        with self._lock:
            self._cancelled.set()
            if not self._running:
                return False
            self._quit_after = callback
            return True

    def _post(self, state):
        def deliver():
            if not self._cancelled.is_set():
                self._changed(state)
        self._dispatch(deliver)

    def _run(self):
        asset = prepared = None
        launched = False
        try:
            asset = self._download(self.version, self.platform, cancelled=self._cancelled.is_set)
            if self._cancelled.is_set():
                return
            self._post('verifying')
            prepared = self._prepare(asset)
            if prepared is None:
                raise OSError('This installation cannot be updated automatically')
            with self._lock:
                if self._cancelled.is_set():
                    return
                # The helper owns replacement after this point; ordinary Quit must not
                # discard a verified stage while the helper is checking readiness.
            self._post('installing')
            if prepared.launch() is not True:
                raise OSError('The verified update helper did not report readiness')
            launched = True
        except Exception:
            LOGGER.exception('The requested update could not be prepared or started')
        finally:
            if prepared is not None and not launched:
                try:
                    prepared.cleanup()
                except Exception:
                    LOGGER.exception('Could not clean the private update stage')
            if asset is not None:
                try:
                    asset.cleanup()
                except Exception:
                    LOGGER.exception('Could not clean the downloaded update')
            self._dispatch(lambda: self._finish(launched))

    def _finish(self, launched):
        with self._lock:
            self._running = False
            final_quit, self._quit_after = self._quit_after, None
        if final_quit is not None:
            final_quit()
            return
        if self._cancelled.is_set():
            return
        if launched:
            quit_reason.record("update", source=f"version={self.version}")
            self._quit()
        else:
            self._changed('failed')
