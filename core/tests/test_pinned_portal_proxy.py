"""Only a proven current XWayland target can submit a deliberate native Copy drop."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace

from core import pinned_portal, protocol


class PinnedPortalProxyTests(unittest.TestCase):
    def setUp(self):
        from win_app.pinned_portal_x11 import PinnedPortalProxy
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name).resolve() / 'source.txt'
        self.path.write_text('source', encoding='utf-8')
        self.config = dict(enabled=True, peer_id=protocol.id_text(b'p' * 16))
        self.offer = Mock(return_value='transfer')
        self.policy = pinned_portal.Controller(self.offer, [dict(id=b'p' * 16, name='Desk',
            platform='linux', port=24820, connected=True, caps=['files_v1'])], lambda: self.config)
        self.sent, self.hidden = [], []
        self.proxy = PinnedPortalProxy(self.policy, lambda: self.config, lambda: self.hidden.append(True),
            screens=lambda: [dict(id='primary', primary=True, name='Display', rect=(0, 0, 1920, 1080))],
            send=self.sent.append, environ={'DISPLAY': ':99', 'XDG_CURRENT_DESKTOP': 'GNOME'})
        self.proxy.refresh()

    def message(self, op, **values):
        return dict(op=op, session=self.proxy.session, generation=self.proxy.generation, **values)

    def prove(self):
        command = self.sent[-1]
        self.proxy.handle(self.message('placed', ok=True, rect=command['rect'], screen=command['screen']))
        self.assertTrue(self.proxy.supported)

    def test_support_requires_current_absolute_geometry_acknowledgement(self):
        self.assertFalse(self.proxy.supported)
        self.proxy.handle(self.message('placed', ok=True, rect=[0, 0, 1, 1], screen=[0, 0, 1920, 1080]))
        self.assertFalse(self.proxy.supported)
        self.prove()
        self.config['position'] = 'left'
        self.proxy.refresh()
        self.assertFalse(self.proxy.supported)

    def test_hover_has_no_filesystem_or_offer_effect_and_copy_drop_offers_once(self):
        self.prove()
        with patch('core.phone_zone._validated_paths', side_effect=AssertionError('hover must not read files')):
            self.proxy.handle(self.message('enter', copy=True))
        self.offer.assert_not_called()
        drop = self.message('drop', copy=True, drop_id=1, paths=[str(self.path)])
        self.proxy.handle(drop)
        self.proxy.handle(drop)
        self.offer.assert_called_once_with(b'p' * 16, (self.path,))

    def test_nonce_generation_configuration_and_copy_are_revalidated(self):
        self.prove()
        self.proxy.handle(self.message('enter', copy=True))
        drop = self.message('drop', copy=True, drop_id=1, paths=[str(self.path)])
        self.proxy.handle(dict(drop, session='stale'))
        self.proxy.handle(dict(drop, generation=self.proxy.generation-1))
        self.proxy.handle(dict(drop, copy=False))
        self.offer.assert_not_called()
        self.proxy.handle(self.message('enter', copy=True))
        self.config['peer_id'] = protocol.id_text(b'q' * 16)
        self.proxy.handle(dict(drop, drop_id=2))
        self.offer.assert_not_called()

    def test_unsupported_compositor_or_missing_xwayland_never_creates_target(self):
        from win_app.pinned_portal_x11 import environment_available
        self.assertFalse(environment_available({'XDG_CURRENT_DESKTOP': 'GNOME'}))
        self.assertFalse(environment_available({'DISPLAY': ':99', 'XDG_CURRENT_DESKTOP': 'unknown'}))
        self.assertTrue(environment_available({'DISPLAY': ':99', 'XDG_CURRENT_DESKTOP': 'KDE'}))

    def test_relative_native_paths_are_not_reinterpreted_in_the_parent_working_directory(self):
        self.prove()
        self.proxy.handle(self.message('enter', copy=True))
        self.proxy.handle(self.message('drop', copy=True, drop_id=1, paths=['source.txt']))
        self.offer.assert_not_called()


if __name__ == '__main__':
    unittest.main()


class XServerPlacementTests(unittest.TestCase):
    def display(self, *, origin=(24, 24), size=(192, 72), root_size=(1920, 1080), workarea=None):
        window = SimpleNamespace(get_geometry=lambda: SimpleNamespace(width=size[0], height=size[1]),
            get_attributes=lambda: SimpleNamespace(map_state=2, override_redirect=True))
        properties = {} if workarea is None else {'_NET_WORKAREA': SimpleNamespace(value=workarea)}
        root = SimpleNamespace(get_geometry=lambda: SimpleNamespace(width=root_size[0], height=root_size[1]),
            translate_coords=lambda source, x, y: SimpleNamespace(x=origin[0], y=origin[1]),
            get_full_property=lambda atom, kind: properties.get(atom))
        return SimpleNamespace(screen=lambda: SimpleNamespace(root=root),
            create_resource_object=lambda kind, ident: window, has_extension=lambda name: False,
            intern_atom=lambda name: name, sync=lambda: None, close=lambda: None)

    def test_server_geometry_and_root_translation_must_match_requested_rectangle(self):
        from win_app.pinned_portal_x11 import server_placement
        rect, screen = [24, 24, 192, 72], [0, 0, 1920, 1080]
        self.assertTrue(server_placement(77, rect, screen, connect=lambda: self.display()))
        self.assertFalse(server_placement(77, rect, screen, connect=lambda: self.display(origin=(25, 24))))
        self.assertFalse(server_placement(77, rect, screen, connect=lambda: self.display(size=(384, 144))))

    def test_root_physical_dimensions_and_workarea_reject_logical_dpi_mismatch(self):
        from win_app.pinned_portal_x11 import server_placement
        rect = [24, 24, 192, 72]
        self.assertFalse(server_placement(77, rect, [0, 0, 960, 540], connect=lambda: self.display()))
        display = self.display(workarea=[0, 32, 1920, 1048])
        self.assertTrue(server_placement(77, [24, 40, 192, 72], [0, 32, 1920, 1048],
            connect=lambda: self.display(origin=(24, 40), workarea=[0, 32, 1920, 1048])))
        self.assertFalse(server_placement(77, rect, [0, 0, 1920, 1080], connect=lambda: display))
