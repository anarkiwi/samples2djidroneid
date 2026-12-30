"""Tests for the BLE legacy-advertising + Remote ID receiver (no SDR).

Legacy BLE advertising data is limited to 31 bytes, so ASTM F3411 messages are
sent one 25-byte message per advertising packet:
AD structure = [len=30][type 0x16][UUID 0xFFFA][app 0x0D][counter][25-byte msg].
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for p in (ROOT, HERE):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import ble_remoteid as br  # noqa: E402
import ble_tx_sim as tx  # noqa: E402
from rid_msgs import basic_id_msg, location_msg  # noqa: E402

FS = 4e6


def ad_structure(ad_type: int, payload: bytes) -> bytes:
    return bytes([1 + len(payload), ad_type]) + payload


def adv_data_with_rid(msg25: bytes, counter: int = 3) -> bytes:
    """Single legacy-AD Remote ID packet: 31 bytes total."""
    data = ad_structure(0x16, b"\xfa\xff" + bytes([0x0D, counter & 0xFF]) + msg25)
    assert len(data) == 31, len(data)
    return data


def make_packet(msg25: bytes, adv_a: bytes = b"\x06\x05\x04\x03\x02\x01", pdu_type: int = 2,
                channel: int = 37, counter: int = 3):
    ad = adv_data_with_rid(msg25, counter=counter)
    pdu = br.build_adv_pdu(adv_a, ad, pdu_type=pdu_type, tx_add=1)
    bits = br.build_phy_bits(pdu, channel)
    return pdu, ad, bits


class CrcWhiteningVectorTest(unittest.TestCase):
    """Reference vector from JiaoXianjun/BTLE (btle_tx example on channel 37)."""

    PDU = bytes.fromhex("422006050403020119095344522f426c7565746f6f74682f4c6f772f456e65726779")

    def test_crc_matches_reference(self):
        self.assertEqual(br.crc24_bytes(self.PDU).hex(), "e87d36")
        self.assertEqual(br.crc24_value(self.PDU), 0x17BE6C)

    def test_whitening_matches_reference(self):
        allb = self.PDU + bytes.fromhex("e87d36")
        exp = {
            37: "cff251a439a464b16c38420cc458ba8f338cdfbff1275bf7f6f77f0b8e559903c48dbd15f9",
            38: "94e542255ddde38e02acfc0629618f0c9e0756ff439b98e8c1bd208e78c903c21248f935a0",
            39: "5d174c5a81f59e9bd8df960072769c8dfa7ed1c02d0f26e22c84150dd5428a82a0f43a2a97",
        }
        for ch, hx in exp.items():
            self.assertEqual(br.whiten_bytes(allb, ch).hex(), hx, f"channel {ch}")
            # whiten/whiten round-trip
            self.assertEqual(br.whiten_bytes(br.whiten_bytes(allb, ch), ch), allb)

    def test_pdu_decode_reference(self):
        allb = self.PDU + bytes.fromhex("e87d36")
        for ch in (37, 38, 39):
            white = br.whiten_bytes(allb, ch)
            res = br.decode_pdu_bits(br.bytes_to_bits(white), ch)
            self.assertIsNotNone(res)
            self.assertTrue(res["crc_ok"], res)
            self.assertEqual(res["pdu_type"], 2)
            self.assertEqual(res["pdu_type_name"], "ADV_NONCONN_IND")
            self.assertEqual(res["adv_a"], "01:02:03:04:05:06")
            names = [a["type_name"] for a in res["ad"]]
            self.assertIn("complete_local_name", names)


class BleReceiverTest(unittest.TestCase):
    def test_packet_decode_fields_and_remote_id(self):
        msg = basic_id_msg("UAV001")
        pdu, ad, bits = make_packet(msg, counter=5)
        r = br.ble_scan(tx.gfsk_modulate(bits, FS), fs=FS, channel_index=37)
        self.assertEqual(len(r["packets"]), 1, r["stats"])
        pk = r["packets"][0]
        self.assertTrue(pk["crc_ok"])
        self.assertEqual(pk["pdu_type_name"], "ADV_NONCONN_IND")
        self.assertEqual(pk["adv_a"], "01:02:03:04:05:06")
        self.assertEqual(pk["adv_data_hex"], ad.hex())
        rid = pk["remote_id"]
        self.assertIsNotNone(rid)
        self.assertTrue(rid["valid"], rid.get("errors"))
        self.assertEqual(rid["basic_id"], "UAV001")
        self.assertEqual(rid["counter"], 5)
        self.assertEqual(rid["source"], "ble_remoteid")
        self.assertEqual(rid["ua_type"], "helicopter/multirotor")
        self.assertEqual(len(r["remote_ids"]), 1)
        self.assertTrue(r["remote_ids"][0]["unauthenticated"])
        self.assertIn("ble_extended_not_decoded", r["stats"]["caveats"])

    def test_loopback_with_noise_and_cfo(self):
        msg = basic_id_msg("CFO-01")
        pdu, ad, bits = make_packet(msg, channel=38)
        rng = np.random.default_rng(7)
        iq = tx.gfsk_modulate(bits, FS, cfo_hz=60e3)
        iq = tx.add_awgn(iq, 12.0, rng)
        r = br.ble_scan(iq, fs=FS, channel_index=38)
        self.assertEqual(len(r["packets"]), 1, r["stats"])
        pk = r["packets"][0]
        self.assertEqual(pk["remote_id"]["basic_id"], "CFO-01")
        self.assertTrue(pk["crc_ok"])

    def test_channel_isolation(self):
        """Packet whitened for channel 37 must not decode when scanning channel 38."""
        msg = basic_id_msg("CH-37")
        pdu, ad, bits = make_packet(msg, channel=37)
        iq = tx.gfsk_modulate(bits, FS)
        ok = br.ble_scan(iq, fs=FS, channel_index=37)
        bad = br.ble_scan(iq, fs=FS, channel_index=38)
        self.assertEqual(len(ok["packets"]), 1, ok["stats"])
        self.assertEqual(len(bad["packets"]), 0, bad["stats"])

    def test_bad_crc_rejected(self):
        msg = basic_id_msg("BADCRC")
        ad = adv_data_with_rid(msg)
        pdu = br.build_adv_pdu(b"\x01\x02\x03\x04\x05\x06", ad)
        crc = bytearray(br.crc24_bytes(pdu))
        crc[1] ^= 0x01  # corrupt CRC
        white = br.whiten_bytes(pdu + bytes(crc), 37)
        bits = np.concatenate([br.bytes_to_bits(b"\xaa"), br.AA_ADV_BITS, br.bytes_to_bits(white)])
        iq = tx.gfsk_modulate(bits, FS)
        r = br.ble_scan(iq, fs=FS, channel_index=37)
        self.assertEqual(len(r["packets"]), 0, r["stats"])

    def test_two_packets_aggregate_basic_id_and_location(self):
        """Two legacy ads from the same AdvA: Basic ID then Location -> one entity."""
        _, _, bits1 = make_packet(basic_id_msg("TWO-01"), counter=1)
        _, _, bits2 = make_packet(location_msg(lat=55.76, lon=37.62, alt=130.0), counter=2)
        iq = np.concatenate([tx.gfsk_modulate(bits1, FS, lead_s=0.002, tail_s=0.003),
                             tx.gfsk_modulate(bits2, FS, lead_s=0.002, tail_s=0.002)])
        rng = np.random.default_rng(3)
        iq = tx.add_awgn(iq, 20.0, rng)
        r = br.ble_scan(iq, fs=FS, channel_index=37)
        self.assertEqual(len(r["packets"]), 2, r["stats"])
        self.assertEqual(len(r["remote_ids"]), 1)
        agg = r["remote_ids"][0]
        self.assertEqual(agg["valid_packs"], 2)
        self.assertTrue(agg["repeatable"])
        self.assertEqual(agg["basic_id"], "TWO-01")
        self.assertAlmostEqual(agg["lat"], 55.76, places=4)
        self.assertAlmostEqual(agg["lon"], 37.62, places=4)
        self.assertEqual(agg["alt_m"], 130.0)
        self.assertEqual(agg["count"], 2)
        self.assertEqual(len(agg["times_s"]), 2)

    def test_invalid_rid_message_surfaces_errors(self):
        bad = bytes(25)  # type 0 Basic ID with id_type 0 / empty id -> invalid
        ad = adv_data_with_rid(bad)
        pdu = br.build_adv_pdu(b"\x0a\x0b\x0c\x0d\x0e\x0f", ad)
        bits = br.build_phy_bits(pdu, 37)
        r = br.ble_scan(tx.gfsk_modulate(bits, FS), fs=FS, channel_index=37)
        self.assertEqual(len(r["packets"]), 1, r["stats"])
        pk = r["packets"][0]
        self.assertIsNotNone(pk["remote_id"])
        self.assertFalse(pk["remote_id"]["valid"])
        self.assertTrue(pk["remote_id"]["errors"])
        self.assertEqual(len(r["remote_ids"]), 1)
        self.assertEqual(r["remote_ids"][0]["valid_packs"], 0)
        self.assertEqual(r["remote_ids"][0]["invalid_packs"], 1)

    def test_extended_advertising_counted_but_not_decoded(self):
        """ADV_EXT_IND (BLE 5 extended) is a blind spot: counted, not decoded."""
        payload = bytes([0x05]) + b"\x01\x02\x03\x04\x05"  # ExtHdrLen=5 + 5 bytes
        pdu = bytes([7 | (1 << 6), len(payload)]) + payload
        crc = br.crc24_bytes(pdu)
        white = br.whiten_bytes(pdu + crc, 37)
        bits = np.concatenate([br.bytes_to_bits(b"\xaa"), br.AA_ADV_BITS, br.bytes_to_bits(white)])
        r = br.ble_scan(tx.gfsk_modulate(bits, FS), fs=FS, channel_index=37)
        self.assertEqual(len(r["packets"]), 0, r["stats"])
        self.assertEqual(r["stats"].get("n_extended_seen"), 1)
        self.assertIn("ble_extended_not_decoded", r["stats"]["caveats"])

    def test_non_rid_service_data_ignored(self):
        """Service Data for another 16-bit UUID must not be reported as Remote ID."""
        ad = ad_structure(0x16, b"\x34\x12" + bytes(27))  # UUID 0x1234 + 27 bytes
        pdu = br.build_adv_pdu(b"\x01\x02\x03\x04\x05\x06", ad, pdu_type=2)
        bits = br.build_phy_bits(pdu, 37)
        r = br.ble_scan(tx.gfsk_modulate(bits, FS), fs=FS, channel_index=37)
        self.assertEqual(len(r["packets"]), 1, r["stats"])
        self.assertIsNone(r["packets"][0]["remote_id"])
        self.assertEqual(r["remote_ids"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
