"""Synthetic ASTM F3411 message builders shared by the Remote ID tests."""
from __future__ import annotations

import struct


def basic_id_msg(basic: str = "ABC123", id_type: int = 1, ua_type: int = 2) -> bytes:
    m = bytearray(25)
    m[0] = 0x00
    m[1] = ((id_type & 0xF) << 4) | (ua_type & 0xF)
    b = basic.encode("ascii")
    m[2:2 + len(b)] = b
    return bytes(m)


def location_msg(lat: float = 55.7558, lon: float = 37.6173, alt: float = 200.0,
                 speed: float = 10.0, status: int = 2) -> bytes:
    m = bytearray(25)
    m[0] = 0x10
    m[1] = (status & 0xF) << 4  # speed multiplier flag = 0
    m[3] = int(round(speed / 0.25)) & 0xFF
    m[5:9] = struct.pack("<i", int(round(lat / 1e-7)))
    m[9:13] = struct.pack("<i", int(round(lon / 1e-7)))
    m[15:17] = struct.pack("<H", int(round((alt + 1000.0) / 0.5)))
    m[17:19] = struct.pack("<H", int(round((alt + 1000.0) / 0.5)))
    return bytes(m)
