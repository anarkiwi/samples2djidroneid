#!/usr/bin/env python3
"""ASTM F3411 / EN 4709-002 Remote ID parser and validator (receive-only).

Based on the parser in n0rma (MIT, https://github.com/sloppytopp/n0rma),
extended with bytes APIs and structural validation. Remote ID is NOT
authenticated: every result is marked unauthenticated=True.

Wi-Fi Beacon vendor IE (tag 221):
    OUI FA:0B:BC (ASD-STAN) or legacy Parrot 90:3A:E6, OUI type 0x0D,
    counter (1 byte), message pack (or a single 25-byte message).
BLE (legacy advertising):
    AD type 0x16 Service Data, UUID 0xFFFA (bytes FA FF), app code 0x0D,
    counter (1 byte), message pack.
"""
from __future__ import annotations

import struct
from typing import Any

ID_TYPES = {0: "none", 1: "serial (ANSI/CTA-2063-A)", 2: "CAA registration", 3: "UTM session", 4: "specific session"}
UA_TYPES = {
    0: "none", 1: "aeroplane", 2: "helicopter/multirotor", 3: "gyroplane", 4: "VTOL",
    5: "ornithopter", 6: "glider", 7: "kite", 8: "free balloon", 9: "captive balloon",
    10: "airship", 11: "parachute", 12: "rocket", 13: "tethered", 14: "ground obstacle", 15: "other",
}
STATUS = {0: "undeclared", 1: "ground", 2: "airborne", 3: "emergency"}


def _ascii(b: bytes) -> str:
    return b.split(b"\x00")[0].decode("ascii", "replace").strip()


def _printable_ascii(b: bytes) -> bool:
    raw = b.split(b"\x00")[0]
    return all(0x20 <= x <= 0x7E for x in raw)


def _coord(b: bytes, limit: float) -> float | None:
    """Signed 1e-7-degree coordinate (limit 90 for latitude, 180 for longitude)."""
    v = struct.unpack("<i", b)[0] * 1e-7
    return round(v, 7) if v and -limit <= v <= limit else None


def _alt(b: bytes) -> float | None:
    v = struct.unpack("<H", b)[0]
    return None if v == 0xFFFF else round(v * 0.5 - 1000.0, 1)


def parse_message(m: bytes) -> tuple[dict | None, list[str]]:
    """Parse one 25-byte ASTM message -> (fields, errors)."""
    errors: list[str] = []
    if len(m) < 25:
        return None, ["short message"]
    t = m[0] >> 4
    if t == 0:  # Basic ID
        id_type = m[1] >> 4
        ua_type = m[1] & 0xF
        basic_id = _ascii(m[2:22])
        if id_type not in ID_TYPES or id_type == 0:
            errors.append(f"bad basic_id id_type {id_type}")
        if ua_type > 15:
            errors.append("bad ua_type")
        if not _printable_ascii(m[2:22]) or not basic_id:
            errors.append("bad basic_id ascii")
        return {"type": "basic_id", "basic_id": basic_id, "id_type": ID_TYPES.get(id_type, "?"),
                "ua_type": UA_TYPES.get(ua_type, "?")}, errors
    if t == 1:  # Location / Vector
        status = m[1] >> 4
        spd_raw = m[3]
        if spd_raw == 255:
            spd = None
        else:
            spd = spd_raw * 0.75 + 255 * 0.25 if (m[1] & 1) else spd_raw * 0.25
        lat, lon = _coord(m[5:9], 90.0), _coord(m[9:13], 180.0)
        alt, h = _alt(m[15:17]), _alt(m[17:19])
        if status > 3:
            errors.append(f"bad status {status}")
        if lat is not None and not (-90 <= lat <= 90):
            errors.append("lat out of range")
        if lon is not None and not (-180 <= lon <= 180):
            errors.append("lon out of range")
        return {"type": "location", "lat": lat, "lon": lon,
                "speed_ms": None if spd is None else round(spd, 1),
                "alt_m": alt, "height_agl_m": h, "status": STATUS.get(status, "?")}, errors
    if t == 2:  # Authentication (not validated cryptographically here)
        return {"type": "authentication"}, []
    if t == 3:  # Self-ID
        txt = _ascii(m[2:25])
        if not _printable_ascii(m[2:25]):
            errors.append("bad self_id ascii")
        return {"type": "self_id", "description": txt}, errors
    if t == 4:  # System
        lat, lon = _coord(m[2:6], 90.0), _coord(m[6:10], 180.0)
        return {"type": "system", "operator_lat": lat, "operator_lon": lon}, errors
    if t == 5:  # Operator ID
        oid = _ascii(m[2:22])
        if not _printable_ascii(m[2:22]):
            errors.append("bad operator_id ascii")
        return {"type": "operator_id", "operator_id": oid}, errors
    if t == 15:  # Message Pack (inside a message? not standard as 25-byte msg)
        return None, ["unexpected nested message pack"]
    return None, [f"unknown message type {t}"]


def parse_pack(buf: bytes) -> dict[str, Any]:
    """Parse a bare 25-byte message or a message pack ([0xF?][size][count][msgs...]).

    Never raises. Returns dict:
      valid, errors, messages (list), and flattened convenience fields
      (basic_id, ua_type, lat, lon, alt_m, height_agl_m, speed_ms, status,
       operator_lat, operator_lon, operator_id, description).
    """
    out: dict[str, Any] = {"valid": False, "errors": [], "messages": [], "format": None}
    try:
        buf = bytes(buf or b"")
        if not buf:
            out["errors"].append("empty pack")
            return out
        if len(buf) < 25:
            out["errors"].append("short pack")
            return out
        msgs: list[bytes] = []
        if (buf[0] >> 4) == 0xF:
            out["format"] = "pack"
            if len(buf) < 3:
                out["errors"].append("short pack header")
                return out
            size = buf[1] if buf[1] else 25
            count = buf[2]
            if size < 25:
                out["errors"].append(f"bad message size {size}")
            if count < 1 or count > 9:
                out["errors"].append(f"bad message count {count}")
                return out
            need = 3 + size * count
            if len(buf) < need:
                out["errors"].append(f"pack truncated: {len(buf)} < {need}")
                return out
            if len(buf) > need and any(buf[need:]):
                out["errors"].append("trailing non-zero bytes after pack")
                return out
            for i in range(count):
                msgs.append(buf[3 + i * size: 3 + (i + 1) * size])
        else:
            out["format"] = "single"
            msgs = [buf[:25]]
            if len(buf) > 25 and any(buf[25:]):
                out["errors"].append("trailing bytes after message")
        flat: dict[str, Any] = {"basic_id": None, "id_type": None, "ua_type": None,
                                "lat": None, "lon": None, "alt_m": None, "height_agl_m": None,
                                "speed_ms": None, "status": None, "operator_lat": None,
                                "operator_lon": None, "operator_id": None, "description": None}
        for m in msgs:
            fields, errs = parse_message(m)
            out["errors"].extend(errs)
            if fields is None:
                continue
            out["messages"].append(fields)
            for k in flat:
                if k in fields and fields[k] is not None:
                    flat[k] = fields[k]
        out.update(flat)
        out["valid"] = bool(out["messages"]) and not out["errors"]
    except Exception as exc:  # hostile radio data must never crash the caller
        out["errors"].append(f"parse error: {type(exc).__name__}")
    return out


def from_wifi_vendor_ie_bytes(raw: bytes) -> dict[str, Any]:
    """raw = vendor IE data after the 3-byte OUI: [0x0D][counter][pack]."""
    out = {"present": True, "source": "wifi_beacon_ie", "unauthenticated": True, "oui_type": None, "counter": None}
    try:
        raw = bytes(raw or b"")
        if len(raw) < 3:
            out.update(valid=False, errors=["short vendor IE"], messages=[], basic_id=None,
                       lat=None, lon=None, alt_m=None, height_agl_m=None, speed_ms=None,
                       status=None, operator_lat=None, operator_lon=None, operator_id=None,
                       description=None)
            return out
        out["oui_type"] = raw[0]
        out["counter"] = raw[1]
        if raw[0] != 0x0D:
            out.update(valid=False, errors=[f"unexpected OUI type 0x{raw[0]:02x}"], messages=[],
                       basic_id=None, lat=None, lon=None, alt_m=None, height_agl_m=None,
                       speed_ms=None, status=None, operator_lat=None, operator_lon=None,
                       operator_id=None, description=None)
            return out
        res = parse_pack(raw[2:])
        out.update(res)
    except Exception as exc:
        out.update(valid=False, errors=[f"parse error: {type(exc).__name__}"], messages=[], basic_id=None)
    return out


def from_ble_service_data_bytes(payload: bytes) -> dict[str, Any]:
    """BLE AD 0x16 Service Data for UUID 0xFFFA: [app_code 0x0D][counter][pack]."""
    out = {"present": True, "source": "ble_service_data", "unauthenticated": True, "app_code": None, "counter": None}
    try:
        payload = bytes(payload or b"")
        if len(payload) >= 2:
            out["app_code"] = payload[0]
            out["counter"] = payload[1]
        if len(payload) >= 2 and payload[0] == 0x0D:
            out.update(parse_pack(payload[2:]))
        else:
            out.update(parse_pack(payload))
    except Exception as exc:
        out.update(valid=False, errors=[f"parse error: {type(exc).__name__}"], messages=[], basic_id=None)
    return out


def from_ble_service_data(payload: bytes) -> dict[str, Any]:  # alias
    return from_ble_service_data_bytes(payload)
