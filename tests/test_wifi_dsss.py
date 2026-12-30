"""Tests for wifi_dsss.py (DSSS 1 Mbit/s DBPSK, long preamble) — no SDR."""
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

import wifi_dsss as dsss  # noqa: E402
import wifi_dsss_tx_sim as dtx  # noqa: E402


def _rx_signal(bits: np.ndarray, snr_db: float, rng, cfo_hz: float = 0.0, pad: int = 40000) -> np.ndarray:
    """Modulated frame in 2 ms zero padding with AWGN (SNR relative to frame power)."""
    frame = dtx.modulate(bits, cfo_hz=cfo_hz, seed_amp=0.5)
    p = float(np.mean(np.abs(frame) ** 2))
    padded = np.concatenate([np.zeros(pad, np.complex64), frame, np.zeros(pad, np.complex64)])
    return dtx.add_awgn(padded, snr_db, rng, p_sig_ref=p)


class DsssTest(unittest.TestCase):
    def test_crc16_known_check_value(self):
        # CRC-16/X-25 (poly 0x1021 reflected 0x8408, init 0xFFFF, xorout 0xFFFF)
        self.assertEqual(dsss.crc16(b"123456789"), 0x906E)

    def test_descramble_inverse_of_scrambler(self):
        rng = np.random.default_rng(1)
        d = rng.integers(0, 2, 400, dtype=np.uint8)
        c = dtx.scramble_selfsync(d)
        out = dsss.descramble(c)
        np.testing.assert_array_equal(out, d[7:])

    def test_loopback_short_frame(self):
        rng = np.random.default_rng(2)
        payload = bytes(rng.integers(0, 256, 60, dtype=np.uint8))
        bits, psdu = dtx.make_frame(payload)
        sig = _rx_signal(bits, 20.0, rng, cfo_hz=2000.0)
        res = dsss.dsss_scan(sig, fs=dsss.FS)
        self.assertEqual(len(res["frames"]), 1, res["stats"])
        f = res["frames"][0]
        self.assertEqual(f["psdu"], psdu)
        self.assertTrue(f["fcs_ok"])
        self.assertEqual(f["length_bytes"], len(psdu))
        self.assertEqual(f["plcp_length_us"], len(psdu) * 8)
        self.assertEqual(f["rate_mbps"], 1.0)

    def test_loopback_snr_and_length_scenarios(self):
        """Low-SNR short frame (8 dB) and a 1404-byte PSDU (> old 1288-byte window limit)."""
        scenarios = ((40, 8.0, 40000, 5), (1400, 20.0, 60000, 3))
        for payload_len, snr_db, pad, seed in scenarios:
            with self.subTest(payload_len=payload_len, snr_db=snr_db):
                rng = np.random.default_rng(seed)
                payload = bytes(rng.integers(0, 256, payload_len, dtype=np.uint8))
                bits, psdu = dtx.make_frame(payload)
                sig = _rx_signal(bits, snr_db, rng, pad=pad)
                res = dsss.dsss_scan(sig, fs=dsss.FS)
                self.assertEqual(len(res["frames"]), 1, res["stats"])
                self.assertEqual(res["frames"][0]["psdu"], psdu)

    def test_noise_only_no_frames(self):
        rng = np.random.default_rng(4)
        x = ((rng.standard_normal(200_000) + 1j * rng.standard_normal(200_000)) * 0.01).astype(np.complex64)
        res = dsss.dsss_scan(x, fs=dsss.FS)
        self.assertEqual(res["frames"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
