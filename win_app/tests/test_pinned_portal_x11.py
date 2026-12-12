"""Native XWayland target callbacks on a synthetic Linux/Windows Qt desktop."""
import tempfile
import json
import os
import select
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication


class PinnedHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @patch('pinned_portal_qt.placement_available', return_value=True)
    def test_native_copy_drop_waits_for_parent_acceptance_and_hover_has_no_paths(self, _placement):
        from pinned_portal_x11 import HelperTarget
        messages = []
        helper = None
        def send(message):
            messages.append(message)
            if message['op'] == 'drop':
                helper.reply(dict(op='result', session='test', generation=1,
                    drop_id=message['drop_id'], decision=dict(state='sent', text='Offer sent.', name='Desk')))
        helper = HelperTarget(send, 'test')
        self.addCleanup(helper.close)
        screen = QApplication.primaryScreen().availableGeometry()
        helper.configure(dict(op='configure', session='test', generation=1,
            rect=[screen.x()+24, screen.y()+24, 192, 72],
            screen=[screen.x(), screen.y(), screen.width(), screen.height()],
            visible=True, ready=True, name='Desk', text='Drop files to Desk', arrival=False))
        self.app.processEvents()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'file.txt'
            path.write_text('source', encoding='utf-8')
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(path))])
            enter = QDragEnterEvent(QPointF(10, 10).toPoint(), Qt.DropAction.CopyAction, mime,
                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            helper.target.dragEnterEvent(enter)
            self.assertTrue(enter.isAccepted())
            hover = next(message for message in messages if message['op'] == 'enter')
            self.assertNotIn('paths', hover)
            drop = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            helper.target.dropEvent(drop)
            self.assertTrue(drop.isAccepted())
            submitted = [message for message in messages if message['op'] == 'drop']
            self.assertEqual(1, len(submitted))
            self.assertEqual([str(path)], submitted[0]['paths'])


if __name__ == '__main__':
    unittest.main()


@unittest.skipUnless(sys.platform.startswith('linux') and os.environ.get('QT_QPA_PLATFORM') == 'xcb',
                     'Runs only on an explicitly selected synthetic X11 server')
class PinnedHelperProcessTests(unittest.TestCase):
    def test_real_helper_placement_external_xdnd_copy_and_hidden_surface(self):
        from Xlib import X, display
        from Xlib.protocol import event as xevent
        from pinned_portal_x11 import SESSION_ENV
        connection = display.Display()
        self.addCleanup(connection.close)
        root = connection.screen().root
        geometry = root.get_geometry()
        session, generation = 'a' * 32, 1
        environment = dict(os.environ, QT_QPA_PLATFORM='xcb')
        environment[SESSION_ENV] = session
        helper = subprocess.Popen([sys.executable, str(Path(__file__).resolve().parents[1] / 'pinned_portal_x11.py')],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environment)
        def close():
            if helper.poll() is None:
                helper.stdin.close()
                try:
                    helper.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    helper.kill()
                    helper.wait(timeout=2)
            if not helper.stdin.closed:
                helper.stdin.close()
            helper.stdout.close()
        self.addCleanup(close)
        os.set_blocking(helper.stdout.fileno(), False)
        messages, pending = [], bytearray()
        atom = connection.intern_atom
        source = root.create_window(0, 0, 32, 32, 0, X.CopyFromParent)
        self.addCleanup(source.destroy)
        selection, uri = atom('XdndSelection'), atom('text/uri-list')
        def send(op, **values):
            raw = dict(op=op, session=session, generation=generation, **values)
            helper.stdin.write((json.dumps(raw)+'\n').encode())
            helper.stdin.flush()
        def wait(predicate, timeout=4):
            deadline = time.monotonic()+timeout
            while time.monotonic() < deadline:
                while connection.pending_events():
                    incoming = connection.next_event()
                    if incoming.type == X.SelectionRequest:
                        requestor = incoming.requestor
                        prop = incoming.property or incoming.target
                        requestor.change_property(prop, incoming.target, 8, payload)
                        requestor.send_event(xevent.SelectionNotify(time=incoming.time,
                            requestor=requestor, selection=incoming.selection,
                            target=incoming.target, property=prop), propagate=False)
                        connection.flush()
                if select.select([helper.stdout], [], [], .02)[0]:
                    data = os.read(helper.stdout.fileno(), 65536)
                    if not data:
                        self.fail('Native portal helper stopped before its reply')
                    pending.extend(data)
                    while b'\n' in pending:
                        line, _, rest = pending.partition(b'\n')
                        pending[:] = rest
                        messages.append(json.loads(line))
                if predicate():
                    return True
            return False
        screens = [[0, 0, geometry.width, geometry.height]]
        if connection.has_extension('RANDR'):
            monitors = root.xrandr_get_monitors(is_active=True).monitors
            if monitors:
                screens = [[item.x, item.y, item.width_in_pixels, item.height_in_pixels] for item in monitors]
        screen = next(item for item in screens if item[2] >= 240 and item[3] >= 120)
        rect = [screen[0] + 24, screen[1] + 24, 192, 72]
        send('configure', rect=rect, screen=screen, visible=True, ready=True,
             name='Synthetic destination', text='Drop files', arrival=False)
        self.assertTrue(wait(lambda: any(item['op'] == 'placed' for item in messages)))
        proof = next(item for item in messages if item['op'] == 'placed')
        self.assertTrue(proof['ok'])
        target = connection.create_resource_object('window', proof['window'])
        actual, origin = target.get_geometry(), root.translate_coords(target, 0, 0)
        self.assertEqual(rect, [origin.x, origin.y, actual.width, actual.height])
        self.assertEqual(X.IsViewable, target.get_attributes().map_state)
        self.assertIsNotNone(target.get_full_property(atom('XdndAware'), X.AnyPropertyType))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'synthetic.txt'
            path.write_text('synthetic copy source', encoding='utf-8')
            payload = (path.as_uri()+'\r\n').encode('utf-8')
            source.set_selection_owner(selection, X.CurrentTime)
            def xdnd(kind, fields):
                target.send_event(xevent.ClientMessage(window=target, client_type=atom(kind),
                    data=(32, fields)), propagate=False)
                connection.flush()
            xdnd('XdndEnter', [source.id, 5 << 24, uri, 0, 0])
            position = ((rect[0] + 16) << 16) | (rect[1] + 16)
            xdnd('XdndPosition', [source.id, 0, position, X.CurrentTime, atom('XdndActionCopy')])
            self.assertTrue(wait(lambda: any(item['op'] == 'enter' for item in messages)))
            self.assertFalse(any('paths' in item for item in messages if item['op'] == 'enter'))
            xdnd('XdndDrop', [source.id, 0, X.CurrentTime, 0, 0])
            self.assertTrue(wait(lambda: any(item['op'] == 'drop' for item in messages)))
            drops = [item for item in messages if item['op'] == 'drop']
            self.assertEqual(1, len(drops))
            self.assertEqual([str(path)], drops[0]['paths'])
            send('result', drop_id=drops[0]['drop_id'], decision=dict(state='sent', name='Synthetic destination', text='Accepted'))
            self.assertEqual('synthetic copy source', path.read_text(encoding='utf-8'))
        generation = 2
        send('configure', rect=rect, screen=screen, visible=False, ready=False,
             name='Synthetic destination', text='Hidden', arrival=False)
        self.assertTrue(wait(lambda: any(item['op'] == 'placed' and item['generation'] == 2 for item in messages)))
        hidden = next(item for item in messages if item['op'] == 'placed' and item['generation'] == 2)
        hidden_target = connection.create_resource_object('window', hidden['window'])
        self.assertTrue(wait(lambda: hidden_target.get_attributes().map_state == X.IsUnmapped))
