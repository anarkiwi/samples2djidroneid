"""Tests for ASTM F3411 Remote ID parser/validator and Wi-Fi IE integration (no SDR)."""
from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for p in (str(ROOT), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import air_2g4_scan as a24  # noqa: E402
import remoteid  # noqa: E402
from rid_msgs import basic_id_msg, location_msg  # noqa: E402


def system_msg(op_lat: float = 55.75, op_lon: float = 37.62) -> bytes:
    m = bytearray(25)
    m[0] = 0x40
    m[2:6] = struct.pack("<i", int(round(op_lat / 1e-7)))
    m[6:10] = struct.pack("<i", int(round(op_lon / 1e-7)))
    return bytes(m)


def operator_id_msg(oid: str = "OPER-1") -> bytes:
    m = bytearray(25)
    m[0] = 0x50
    b = oid.encode("ascii")
    m[2:2 + len(b)] = b
    return bytes(m)


def pack(msgs: list[bytes]) -> bytes:
    return bytes([0xF0, 25, len(msgs)]) + b"".join(msgs)


class RemoteIdTest(unittest.TestCase):
    def test_valid_pack_all_messages(self):
        p = pack([basic_id_msg(), location_msg(), system_msg(), operator_id_msg()])
        r = remoteid.parse_pack(p)
        self.assertTrue(r["valid"], r["errors"])
        self.assertEqual(r["basic_id"], "ABC123")
        self.assertEqual(r["ua_type"], "helicopter/multirotor")
        self.assertAlmostEqual(r["lat"], 55.7558, places=4)
        self.assertAlmostEqual(r["lon"], 37.6173, places=4)
        self.assertEqual(r["alt_m"], 200.0)
        self.assertAlmostEqual(r["speed_ms"], 10.0, places=1)
        self.assertEqual(r["status"], "airborne")
        self.assertAlmostEqual(r["operator_lat"], 55.75, places=4)
        self.assertAlmostEqual(r["operator_lon"], 37.62, places=4)
        self.assertEqual(r["operator_id"], "OPER-1")

    def test_single_message(self):
        r = remoteid.parse_pack(basic_id_msg("TEST01"))
        self.assertTrue(r["valid"])
        self.assertEqual(r["basic_id"], "TEST01")

    def test_truncated_and_bad_structure(self):
        r = remoteid.parse_pack(pack([basic_id_msg(), location_msg()])[:-5])
        self.assertFalse(r["valid"])
        self.assertTrue(any("truncated" in e for e in r["errors"]))
        bad_count = bytes([0xF0, 25, 0])
        self.assertFalse(remoteid.parse_pack(bad_count)["valid"])
        r = remoteid.parse_pack(pack([basic_id_msg()]) + b"\x01")
        self.assertFalse(r["valid"])

    def test_bad_basic_id_ascii(self):
        m = bytearray(basic_id_msg())
        m[2:4] = b"\x01\x02"
        r = remoteid.parse_pack(m)
        self.assertFalse(r["valid"])
        self.assertTrue(r["errors"])

    def test_wifi_vendor_ie(self):
        d = bytes.fromhex("fa0bbc") + bytes([0x0D, 7]) + pack([basic_id_msg("UAV001"), location_msg()])
        ies = [(221, d)]
        out = a24.interpret_ies(ies)
        rid = out["remote_id"]
        self.assertIsNotNone(rid)
        self.assertTrue(rid["valid"])
        self.assertEqual(rid["basic_id"], "UAV001")
        self.assertEqual(rid["counter"], 7)
        self.assertTrue(rid["unauthenticated"])

    def test_other_vendor_oui_no_false_remote_id(self):
        out = a24.interpret_ies([(221, bytes.fromhex("0050f202") + b"\x00" * 8)])
        self.assertIsNone(out["remote_id"])

    def test_aggregate_remote_ids_repeatability(self):
        def frame(counter: int, t: float):
            p = bytes.fromhex("fa0bbc") + bytes([0x0D, counter]) + pack([basic_id_msg("UAV001"), location_msg()])
            ies = [(0, b"DroneNet"), (221, p)]
            parsed = a24.interpret_ies(ies)
            parsed.update(type="mgmt", subtype="beacon", type_subtype="mgmt/beacon", phy="dsss",
                          rate_mbps=1.0, bssid="aa:bb:cc:dd:ee:ff", t_s=t)
            return parsed
        recs = [{"channel": 6, "frames": [frame(1, 0.1), frame(2, 0.2)], "energy": {"rms_dbfs": -50}},
                {"channel": 11, "frames": [frame(3, 0.3)], "energy": {"rms_dbfs": -60}}]
        agg = a24.aggregate(recs)
        self.assertEqual(len(agg["remote_ids"]), 1)
        rid = agg["remote_ids"][0]
        self.assertEqual(rid["basic_id"], "UAV001")
        self.assertEqual(rid["valid_packs"], 3)
        self.assertTrue(rid["repeatable"])
        self.assertEqual(rid["channels"], [6, 11])
        self.assertEqual(rid["ssid"], "DroneNet")
        self.assertTrue(rid["unauthenticated"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
