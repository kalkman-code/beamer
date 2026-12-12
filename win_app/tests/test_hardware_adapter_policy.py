"""Native adapter buffer parsing and resize limits with inert IP Helper calls."""
import ctypes as c
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import hardware_win as hardware


class AdapterPolicyTests(unittest.TestCase):
    def test_table_walks_unicast_addresses_and_ignores_other_families(self):
        ipv4, ipv6 = hardware.SockaddrIn(), hardware.SockaddrIn()
        ipv4.family, ipv6.family = hardware.AF_INET, 23
        ipv4.addr[:] = (192, 0, 2, 5)
        first, second, empty = hardware.UnicastAddress(), hardware.UnicastAddress(), hardware.UnicastAddress()
        first.address.sockaddr = c.addressof(ipv4)
        first.next = c.pointer(second)
        second.address.sockaddr = c.addressof(ipv6)
        second.next = c.pointer(empty)
        def read(family, flags, reserved, buffer, size):
            self.assertEqual(family, hardware.AF_INET)
            adapter = c.cast(buffer, c.POINTER(hardware.AdapterAddresses)).contents
            adapter.physical_address[:] = (2, 3, 4, 5, 6, 7, 8, 9)
            adapter.physical_address_length = 6
            adapter.first_unicast = c.pointer(first)
            return hardware.ERROR_SUCCESS
        with patch.object(c, "WinDLL", return_value=SimpleNamespace(GetAdaptersAddresses=read), create=True):
            self.assertEqual(hardware._adapter_table(), [("192.0.2.5", b"\x02\x03\x04\x05\x06\x07")])

    def test_repeated_adapter_growth_is_bounded_and_reported_as_unavailable(self):
        sizes = []
        def growing(family, flags, reserved, buffer, size):
            sizes.append(len(buffer))
            size._obj.value += 1024
            return hardware.ERROR_BUFFER_OVERFLOW
        with patch.object(c, "WinDLL", return_value=SimpleNamespace(GetAdaptersAddresses=growing), create=True):
            with self.assertRaisesRegex(OSError, "111"):
                hardware._adapter_table()
        self.assertEqual(sizes, [16384, 17408, 18432, 19456])
