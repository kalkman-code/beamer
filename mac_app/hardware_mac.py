"""This Mac's hardware address, for the handshake's `hw` field (WIRE.md section 2).

A peer sends wake-on-LAN to it, so it must be the interface this link leaves from, not the first one
the system lists. The route is read by connecting a UDP socket (nothing is sent) and the address by
walking getifaddrs through ctypes: no subprocess, so nothing can flash a window."""

import ctypes
import fcntl
import socket
import struct
import sys

from core import pairing

AF_INET = 2
AF_LINK = 18
# <sys/sockio.h>: _IOWR('i', 17, struct ifreq), 32 bytes; _IOWR('i', 56, struct ifmediareq),
# 44 bytes under its pack(4); and _IOWR('i', 173, struct ifreq), 32 bytes ("type" in `ifconfig -v`).
SIOCGIFFLAGS = 0xC0206911
SIOCGIFMEDIA = 0xC02C6938
SIOCGIFFUNCTIONALTYPE = 0xC02069AD
IFF_UP = 0x1
IFRTYPE_FUNCTIONAL_WIFI_INFRA = 3
IFM_AVALID = 0x1
IFM_ACTIVE = 0x2
AWDL_INTERFACE = "awdl0"


class Ifaddrs(ctypes.Structure):
    pass


Ifaddrs._fields_ = [
    ("next", ctypes.POINTER(Ifaddrs)),
    ("name", ctypes.c_char_p),
    ("flags", ctypes.c_uint),
    ("addr", ctypes.c_void_p),
    ("netmask", ctypes.c_void_p),
    ("dstaddr", ctypes.c_void_p),
    ("data", ctypes.c_void_p),
]


class SockaddrHeader(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint8), ("family", ctypes.c_uint8)]


class SockaddrIn(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint8), ("family", ctypes.c_uint8), ("port", ctypes.c_uint16), ("addr", ctypes.c_ubyte * 4)]


class SockaddrDl(ctypes.Structure):
    """sockaddr_dl up to sdl_data, where the interface name and then its link-layer address sit."""
    _fields_ = [
        ("length", ctypes.c_uint8), ("family", ctypes.c_uint8), ("index", ctypes.c_uint16),
        ("kind", ctypes.c_uint8), ("name_length", ctypes.c_uint8), ("address_length", ctypes.c_uint8), ("selector_length", ctypes.c_uint8),
    ]


def format_mac(raw: bytes) -> str:
    """Six bytes as `00:00:5e:00:53:01`; anything else, and all zeros, is unknown ('')."""
    if len(raw) != 6 or not any(raw):
        return ""
    return ":".join(f"{b:02x}" for b in raw)


def _interface_table() -> tuple:
    """({IPv4 text: interface name}, {interface name: link-layer address bytes})."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.getifaddrs.argtypes = [ctypes.POINTER(ctypes.POINTER(Ifaddrs))]
    libc.freeifaddrs.argtypes = [ctypes.POINTER(Ifaddrs)]
    head = ctypes.POINTER(Ifaddrs)()
    if libc.getifaddrs(ctypes.byref(head)) != 0:
        raise OSError(ctypes.get_errno(), "getifaddrs failed")
    ips, macs = {}, {}
    try:
        node = head
        while node:
            entry = node.contents
            if entry.addr and entry.name:
                name = entry.name.decode("ascii", "replace")
                family = ctypes.cast(entry.addr, ctypes.POINTER(SockaddrHeader)).contents.family
                if family == AF_INET:
                    parsed = ctypes.cast(entry.addr, ctypes.POINTER(SockaddrIn)).contents
                    ips[".".join(str(b) for b in parsed.addr)] = name
                elif family == AF_LINK:
                    link = ctypes.cast(entry.addr, ctypes.POINTER(SockaddrDl)).contents
                    # The data follows the 8-byte header; the sockaddr's own length bounds the read.
                    whole = ctypes.string_at(entry.addr, max(link.length, 8))
                    start = 8 + link.name_length
                    macs[name] = whole[start:start + link.address_length]
            node = entry.next
    finally:
        libc.freeifaddrs(head)
    return ips, macs


def hardware_address_towards(host: str) -> str:
    """The MAC of the interface that would reach `host` (an IPv4 string), or '' when unknown.
    Never raises: the field is optional on the wire, so a failure only costs the peer its wake."""
    if sys.platform != "darwin" or not host:
        return ""
    try:
        local = pairing.local_address_towards(host)
        ips, macs = _interface_table()
        return format_mac(macs.get(ips.get(local), b""))
    except Exception:
        return ""


def _interface_flags(probe, name: str) -> int:
    """BSD interface flags (`SIOCGIFFLAGS`) for `name`."""
    request = bytearray(struct.pack("=16s16x", name.encode("ascii")))
    fcntl.ioctl(probe.fileno(), SIOCGIFFLAGS, request)
    return struct.unpack_from("=H", request, 16)[0]


def _functional_type(probe, name: str) -> int:
    request = bytearray(struct.pack("=16s16x", name.encode("ascii")))
    fcntl.ioctl(probe.fileno(), SIOCGIFFUNCTIONALTYPE, request)
    return struct.unpack_from("=I", request, 16)[0]


def _media_active(probe, name: str) -> bool:
    """What `ifconfig` prints as "status: active"."""
    request = bytearray(struct.pack("=16s5iQ", name.encode("ascii"), 0, 0, 0, 0, 0, 0))
    fcntl.ioctl(probe.fileno(), SIOCGIFMEDIA, request)
    status = struct.unpack_from("=i", request, 24)[0]
    return status & (IFM_AVALID | IFM_ACTIVE) == IFM_AVALID | IFM_ACTIVE


def awdl_exists() -> bool:
    """Whether macOS exposes the AWDL interface (`awdl0`) on this machine. Never raises."""
    if sys.platform != "darwin":
        return False
    try:
        socket.if_nametoindex(AWDL_INTERFACE)
        return True
    except Exception:
        return False


def awdl_up() -> bool:
    """Whether `awdl0` has `IFF_UP` set. Reads only; False when unknown or off macOS."""
    if sys.platform != "darwin":
        return False
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            return bool(_interface_flags(probe, AWDL_INTERFACE) & IFF_UP)
        finally:
            probe.close()
    except Exception:
        return False


def awdl_active() -> bool:
    """Whether `awdl0` is currently up (`IFF_UP`) or media-active. Reads only; False when down,
    absent, unknown, or off macOS, never raises."""
    if sys.platform != "darwin":
        return False
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            if bool(_interface_flags(probe, AWDL_INTERFACE) & IFF_UP):
                return True
            try:
                return _media_active(probe, AWDL_INTERFACE)
            except OSError:
                return False
        finally:
            probe.close()
    except Exception:
        return False


def is_wifi_at(local: str) -> bool:
    """Whether this Mac's address `local` (a link socket's own end) is on a Wi-Fi infrastructure
    interface, regardless of whether `awdl0` is currently up or down. Reads only; never raises."""
    if sys.platform != "darwin" or not local:
        return False
    try:
        name = _interface_table()[0].get(local)
        if not name:
            return False
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            return _functional_type(probe, name) == IFRTYPE_FUNCTIONAL_WIFI_INFRA
        finally:
            probe.close()
    except Exception:
        return False


def wifi_with_awdl_at(local: str) -> bool:
    """Whether this Mac's address `local` (a link socket's own end) is on Wi-Fi while awdl0 is
    active: the only case in which AWDL (AirDrop, Handoff) can pause that link. Reads only; False
    when unknown, never raises."""
    if sys.platform != "darwin" or not local:
        return False
    try:
        name = _interface_table()[0].get(local)
        if not name:
            return False
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            return (_functional_type(probe, name) == IFRTYPE_FUNCTIONAL_WIFI_INFRA
                    and _media_active(probe, AWDL_INTERFACE))
        finally:
            probe.close()
    except Exception:
        return False
