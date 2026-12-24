"""Virtual-controller contracts; all native calls terminate at synthetic adapters."""

import copy
import ctypes
import struct
import unittest
from unittest.mock import patch
from unittest import mock

from core import protocol
from core import feature_flags
from core.tests import made_up_time
from core.tests.responder_harness import B, CAPS, HERE, Initiator, Machine, entry, wait_for


STATE = dict(buttons=0x1001, lx=-32768, ly=32767, rx=12, ry=-34, lt=1, rt=255)
NEUTRAL = dict(buttons=0, lx=0, ly=0, rx=0, ry=0, lt=0, rt=0)


def packet(state=STATE, seq=1):
    return dict(type='gamepad_state', data=dict(state, seq=seq))


@made_up_time.each_test
class ContractTests(unittest.TestCase):
    def test_report_bounds_and_simultaneous_controls_survive_validation(self):
        parsed = protocol.read_input(packet())
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed['report'].as_dict(), STATE)
        self.assertEqual(parsed['seq'], 1)

    def test_bad_bounds_booleans_reserved_bits_and_missing_fields_are_refused(self):
        for field, value in (('buttons', 0x0800), ('buttons', -1), ('lx', -32769),
                             ('ly', 32768), ('lt', 256), ('rt', True), ('rx', 1.5)):
            with self.subTest(field=field, value=value):
                self.assertIsNone(protocol.read_input(packet(dict(STATE, **{field: value}))))
        missing = copy.deepcopy(packet())
        del missing['data']['ry']
        self.assertIsNone(protocol.read_input(missing))
        self.assertIsNone(protocol.read_input(packet(seq=True)))

    def test_builder_round_trips_a_complete_neutral_report(self):
        from core.gamepad import Report
        message = protocol.gamepad_msg(Report(), seq=9)
        self.assertEqual(message, packet(NEUTRAL, 9))
        self.assertTrue(protocol.read_input(message)['report'].neutral)


class Function:
    def __init__(self, result=None):
        self.result, self.calls = result, []

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


class VigemLibrary:
    def __init__(self):
        for name, result in (('alloc', 41), ('connect', 0x20000000),
                             ('target_x360_alloc', 42), ('target_add', 0x20000000),
                             ('target_x360_update', 0x20000000), ('target_remove', 0x20000000),
                             ('target_free', None), ('disconnect', None), ('free', None)):
            setattr(self, 'vigem_' + name, Function(result))


@made_up_time.each_test
class NativeAdapterTests(unittest.TestCase):
    def test_vigem_submits_full_report_and_destroys_only_its_target_on_close(self):
        from core.gamepad import Report
        from core.gamepad_native import WindowsGamepad, XUSBReport
        library = VigemLibrary()
        pad = WindowsGamepad(library=library)
        pad.update(Report(**STATE))
        sent = library.vigem_target_x360_update.calls[-1][2]
        self.assertEqual(ctypes.sizeof(XUSBReport), 12)
        self.assertEqual(bytes(sent), struct.pack('<HBBhhhh', 0x1001, 1, 255, -32768, 32767, 12, -34))
        pad.close()
        pad.close()
        self.assertEqual(library.vigem_target_remove.calls, [(41, 42)])
        self.assertEqual(library.vigem_target_free.calls, [(42,)])
        self.assertEqual(library.vigem_disconnect.calls, [(41,)])
        self.assertEqual(library.vigem_free.calls, [(41,)])

    def test_vigem_connect_failure_releases_client_without_adding_a_target(self):
        from core.gamepad_native import WindowsGamepad
        library = VigemLibrary()
        library.vigem_connect.result = 0xE0000001
        with self.assertRaises(OSError):
            WindowsGamepad(library=library)
        self.assertEqual(library.vigem_free.calls, [(41,)])
        self.assertFalse(library.vigem_target_add.calls)

    def test_vigem_missing_client_uses_secure_cdecl_loader_without_installing_anything(self):
        from core.gamepad_native import WindowsGamepad
        with mock.patch('ctypes.CDLL', side_effect=OSError('synthetic missing DLL')) as loader:
            with self.assertRaises(OSError):
                WindowsGamepad()
        loader.assert_called_once_with('ViGEmClient.dll', winmode=0x00001000)

    def test_uinput_setup_has_bounded_axes_and_report_ends_with_syn(self):
        from core.gamepad import Report
        from core.gamepad_native import LinuxGamepad
        writes, ioctls = [], []
        with mock.patch('os.open', return_value=19) as opened, \
                mock.patch('os.write', side_effect=lambda fd, value: writes.append((fd, value)) or len(value)), \
                mock.patch('os.close') as closed:
            pad = LinuxGamepad(ioctl=lambda *args: ioctls.append(args))
            pad.update(Report(**STATE))
            pad.close()
            pad.close()
        self.assertEqual(opened.call_args.args[0], '/dev/uinput')
        self.assertEqual(closed.call_args_list, [mock.call(19)])
        events = [struct.unpack('@llHHi', write[1][offset:offset + struct.calcsize('@llHHi')])
                  for write in writes for offset in range(0, len(write[1]), struct.calcsize('@llHHi'))]
        self.assertIn((0, 0, 1, 0x130, 1), events)
        self.assertIn((0, 0, 3, 0, -32768), events)
        self.assertIn((0, 0, 3, 5, 255), events)
        self.assertEqual(events[-1], (0, 0, 0, 0, 0))
        setup = next(args[2] for args in ioctls if args[1] == 0x405C5503)
        self.assertEqual(len(setup), 92)
        axes = [struct.unpack('@H2xiiiiii', args[2]) for args in ioctls if args[1] == 0x401C5504]
        self.assertIn((0, 0, -32768, 32767, 0, 0, 0), axes)
        self.assertIn((2, 0, 0, 255, 0, 0, 0), axes)
        self.assertEqual(sum(args[1] == 0x5502 for args in ioctls), 1)

    def test_uinput_permission_failure_does_not_change_permissions_or_fall_back(self):
        from core.gamepad_native import LinuxGamepad
        with mock.patch('os.open', side_effect=PermissionError('synthetic denial')) as opened:
            with self.assertRaises(PermissionError):
                LinuxGamepad(ioctl=lambda *args: None)
        self.assertEqual(opened.call_count, 1)


class FakePad:
    def __init__(self):
        self.reports, self.closed = [], 0

    def update(self, report):
        self.reports.append(report.as_dict())

    def close(self):
        self.closed += 1


@made_up_time.each_test
@patch.object(feature_flags, "PHONE_FEATURES", True)
class ReceiverTests(unittest.TestCase):
    def connect(self, own=True, peer=True, take=True):
        machine = Machine([entry(B, 'Synthetic phone', platform='android', port=0)],
                          caps=list(CAPS) + (['gamepad_v1'] if own else []))
        self.pads = []
        def create():
            result = FakePad()
            self.pads.append(result)
            return result
        machine.responder._gamepad_factory = create
        machine.start()
        self.addCleanup(machine.stop)
        phone = Initiator(machine)
        self.addCleanup(phone.close)
        phone.handshake(phone.hello(platform='android', port=0,
                                  caps=list(CAPS) + (['gamepad_v1'] if peer else [])))
        if take:
            route = phone.take()
            self.assertEqual(phone.answer(route), (protocol.MSG_ACCEPT, {'route': route}))
        return machine, phone

    def send(self, phone, state=STATE):
        seq = phone.input(packet(state))
        self.assertIsNotNone(phone.acked(seq))

    def test_mutual_capability_and_current_keyboard_ownership_are_required(self):
        for own, peer, take in ((False, True, True), (True, False, True), (True, True, False)):
            with self.subTest(own=own, peer=peer, take=take):
                machine, phone = self.connect(own, peer, take)
                self.send(phone)
                self.assertFalse(self.pads)
                phone.close()
                machine.stop()

    def test_full_report_reaches_native_adapter_then_revocation_releases_and_closes(self):
        machine, phone = self.connect()
        self.send(phone)
        self.assertEqual(self.pads[0].reports, [STATE])
        machine.settings.data['peers'][0]['allow_drive'] = False
        machine.responder.peers_changed()
        self.assertEqual(self.pads[0].reports[-1], NEUTRAL)
        self.assertEqual(self.pads[0].closed, 1)
        self.send(phone)
        self.assertEqual(len(self.pads), 1)

    def test_link_loss_destroys_controller_and_neutral_input_creates_no_device(self):
        machine, phone = self.connect()
        self.send(phone, NEUTRAL)
        self.assertFalse(self.pads)
        self.send(phone)
        phone.close()
        self.assertTrue(wait_for(lambda: self.pads[0].closed == 1))
        self.assertEqual(self.pads[0].reports[-1], NEUTRAL)

    def test_backend_failure_is_fail_closed_and_later_owner_releases_no_other_pad(self):
        machine, phone = self.connect()
        self.send(phone)
        with self.assertLogs('core.receiver', level='ERROR'), \
                mock.patch.object(self.pads[0], 'update', side_effect=OSError('synthetic driver loss')):
            self.send(phone)
        self.assertEqual(self.pads[0].closed, 1)
        self.assertIsNone(machine.responder._gamepad)
        self.send(phone)
        self.assertEqual(len(self.pads), 1)

    def test_unavailable_backend_is_attempted_once_per_ownership(self):
        machine, phone = self.connect()
        factory = mock.Mock(side_effect=OSError('synthetic missing driver'))
        machine.responder._gamepad_factory = factory
        with self.assertLogs('core.receiver', level='ERROR'):
            self.send(phone)
        self.send(phone)
        self.assertEqual(factory.call_count, 1)

    def test_neutral_report_can_release_during_a_beam_input_fence(self):
        machine, phone = self.connect()
        self.send(phone)
        with mock.patch.object(machine.responder, '_beam_input_fenced', return_value=True):
            self.send(phone, NEUTRAL)
        self.assertEqual(self.pads[0].reports[-1], NEUTRAL)

    def test_pointer_only_ownership_cannot_create_a_controller(self):
        machine, phone = self.connect(take=False)
        route = 1
        message = protocol.focus_v6(route, HERE)
        message['data']['inputs'] = 'mouse'
        phone.send(message)
        self.assertEqual(phone.answer(route), (protocol.MSG_ACCEPT, {'route': route, 'inputs': 'mouse'}))
        self.send(phone)
        self.assertFalse(self.pads)


if __name__ == '__main__':
    unittest.main()
