"""Phase-0 tests for wifi_phy.py (no SDR, no network).

Run: python -m pytest tests/test_wifi_phy.py -q
  or: python -m unittest tests.test_wifi_phy -v
"""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for p in (str(ROOT), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import wifi_phy as w  # noqa: E402
import wifi_tx_sim as tx  # noqa: E402

try:  # optional dependency for the 30.72 MSPS test
    from scipy.signal import resample_poly
except Exception:  # pragma: no cover
    resample_poly = None


def _stream(x: np.ndarray, pad: int = 1500) -> np.ndarray:
    z = np.zeros(pad, dtype=np.complex64)
    return np.concatenate([z, x, z])


class WifiPhyTest(unittest.TestCase):
    rng: np.random.Generator

    def setUp(self):
        self.rng = np.random.default_rng(12345)

    def _psdu(self, n: int = 100) -> bytes:
        body = bytes(self.rng.integers(0, 256, n, dtype=np.uint8))
        return tx.with_fcs(body)

    def test_all_rates_loopback(self):
        for mbps in (6.0, 9.0, 12.0, 18.0, 24.0, 36.0, 48.0, 54.0):
            with self.subTest(mbps=mbps):
                psdu = self._psdu(110)
                x = tx.make_frame(psdu, mbps, cfo_hz=12000.0, snr_db=28.0, rng=self.rng)
                frames = w.decode_stream(_stream(x), fs=w.FS20)
                self.assertEqual(len(frames), 1)
                self.assertTrue(frames[0]["fcs_ok"])
                self.assertEqual(frames[0]["psdu"], psdu)
                self.assertEqual(frames[0]["rate_mbps"], mbps)

    def test_two_frames_mixed_rates(self):
        p1, p2 = self._psdu(60), self._psdu(140)
        x1 = tx.make_frame(p1, 6.0, snr_db=30.0, rng=self.rng)
        x2 = tx.make_frame(p2, 48.0, cfo_hz=-9000.0, snr_db=30.0, rng=self.rng)
        stream = np.concatenate([x1, np.zeros(2000, np.complex64), x2])
        frames = w.decode_stream(stream, fs=w.FS20)
        got = {f["psdu"]: f["mbps"] for f in frames}
        self.assertIn(p1, got)
        self.assertIn(p2, got)
        self.assertEqual(got[p2], 48.0)

    def test_noise_only_no_frames(self):
        noise = (self.rng.standard_normal(400_000) + 1j * self.rng.standard_normal(400_000)).astype(np.complex64)
        self.assertEqual(w.decode_stream(noise, fs=w.FS20), [])
        res = w.scan_stream(noise, fs=w.FS20)
        self.assertEqual(res["stats"]["n_fcs_ok"], 0)

    def test_bad_fcs_is_candidate_not_frame(self):
        good = self._psdu(80)
        bad = good[:-1] + bytes([good[-1] ^ 0xFF])  # corrupt FCS
        x = tx.make_frame(bad, 12.0, snr_db=35.0, rng=self.rng)
        res = w.scan_stream(_stream(x), fs=w.FS20)
        self.assertEqual(res["stats"]["n_fcs_ok"], 0)
        self.assertEqual(res["stats"]["n_data_fail"], 1)
        cand = [c for c in res["candidates"] if c["outcome"] == "data_fail"]
        self.assertEqual(len(cand), 1)
        self.assertEqual(cand[0]["rate_mbps"], 12.0)
        self.assertEqual(res["stats"]["n_signal_ok"], 1)

    def test_pure_tone_not_decoded(self):
        n = np.arange(200_000, dtype=np.float64)
        tone = (0.1 * np.exp(2j * np.pi * 2.5e6 * n / w.FS20)).astype(np.complex64)
        res = w.scan_stream(tone, fs=w.FS20)
        self.assertEqual(res["stats"]["n_fcs_ok"], 0)
        # STF autocorrelation is fooled by the tone at 1.25 MHz multiple, but
        # the spectral/multitone check rejects it as not-STF-like.
        self.assertTrue(all(c["reason"] == "not_stf_like" for c in res["candidates"] if c["outcome"] == "ltf_fail"))

    @unittest.skipIf(resample_poly is None, "scipy not available")
    def test_channelize_30_72_offsets(self):
        for off in (-5e6, 0.0, 5e6):
            with self.subTest(off=off):
                psdu = self._psdu(90)
                x = tx.make_frame(psdu, 36.0, snr_db=35.0, rng=self.rng)
                y = resample_poly(x, 192, 125).astype(np.complex64)  # 20 -> 30.72 MSPS
                pad = 3000
                y = np.concatenate([np.zeros(pad, np.complex64), y, np.zeros(3000, np.complex64)])
                n = np.arange(len(y), dtype=np.float64)
                y = (y * np.exp(2j * np.pi * off * n / 30.72e6)).astype(np.complex64)
                z = w.channelize_20m(y, 30.72e6, off)
                res = w.scan_stream(z, fs=w.FS20)
                self.assertEqual(res["stats"]["n_fcs_ok"], 1)
                f = res["frames"][0]
                self.assertEqual(f["psdu"], psdu)
                # sample-index alignment after channelization: frame's LTF1 start
                expected_t = pad * (20e6 / 30.72e6) / 20e6 + 192 / 20e6
                self.assertLess(abs(f["t_capture_s"] - expected_t), 2.0 / 20e6)

    @unittest.skipIf(resample_poly is None, "scipy not available")
    def test_channelize_bounds(self):
        x = np.zeros(1000, dtype=np.complex64)
        with self.assertRaises(ValueError):
            w.channelize_20m(x, 30.72e6, 7e6)
        with self.assertRaises(ValueError):
            w.channelize_20m(x, 20e6, 1e6)
        with self.assertRaises(ValueError):
            w.channelize_20m(x, 15.36e6, 0.0)

    def test_scan_stats_fields(self):
        psdu = self._psdu(64)
        x = tx.make_frame(psdu, 24.0, snr_db=30.0, rng=self.rng)
        res = w.scan_stream(_stream(x), fs=w.FS20)
        st = res["stats"]
        for key in ("t_obs_s", "n_stf_candidates", "n_ltf_ok", "n_signal_ok", "n_fcs_ok",
                    "n_data_fail", "n_signal_fail", "n_ltf_fail", "phy_decode_ratio", "signal_ratio"):
            self.assertIn(key, st)
        self.assertEqual(st["n_fcs_ok"], 1)
        self.assertEqual(st["n_ltf_ok"], 1)
        self.assertEqual(st["n_signal_ok"], 1)
        f = res["frames"][0]
        for key in ("t_capture_s", "t_ltf", "rate_mbps", "modulation", "coding_rate",
                    "length_bytes", "mpdu_bytes", "duration_us", "cfo_hz", "snr_est_db",
                    "evm_mean", "ltf_corr", "preamble_dbfs", "preamble_noise_db", "psdu", "fcs_ok"):
            self.assertIn(key, f)
        self.assertEqual(f["mpdu_bytes"], f["length_bytes"] - 4)
        self.assertAlmostEqual(f["duration_us"], 20.0 + 4.0 * f["n_sym"])

    @unittest.skipIf(resample_poly is None, "scipy not available")
    def test_long_frame_with_sampling_offset(self):
        """1500-byte 6 Mbit/s frame with +-20 ppm sampling frequency offset (SFO)."""
        from scipy.signal import resample as _resample
        for ppm in (20.0, -20.0):
            with self.subTest(ppm=ppm):
                payload = bytes(self.rng.integers(0, 256, 1500, dtype=np.uint8))
                psdu = tx.with_fcs(payload)
                x = tx.make_frame(psdu, 6.0, cfo_hz=2500.0, rng=self.rng)
                pad = 3000
                body = np.concatenate([np.zeros(pad, np.complex128), x.astype(np.complex128),
                                       np.zeros(pad + 400, np.complex128)])
                unit = 100000  # N*(1+eps) integer for clean ppm on a multiple of 100000
                n_pad = int(np.ceil(len(body) / unit) * unit)
                body = np.concatenate([body, np.zeros(n_pad - len(body), np.complex128)])
                N = len(body)
                num = int(round(N / (1.0 + ppm * 1e-6)))
                y = _resample(body, num)
                n = np.arange(len(y), dtype=np.float64)
                y = y * np.exp(2j * np.pi * 1500.0 * n / w.FS20)
                p_sig = float(np.mean(np.abs(y) ** 2))
                sigma = np.sqrt(p_sig / (10 ** (30.0 / 10.0)) / 2.0)
                y = y + (self.rng.standard_normal(len(y)) + 1j * self.rng.standard_normal(len(y))) * sigma
                stream = np.concatenate([np.zeros(1500, np.complex64), y.astype(np.complex64),
                                         np.zeros(1500, np.complex64)])
                frames = w.decode_stream(stream, fs=w.FS20)
                self.assertTrue(any(f["fcs_ok"] and f["psdu"] == psdu for f in frames),
                                [f["fcs_ok"] for f in frames])

    def test_constellations_match_standard_tables(self):
        """Golden check vs IEEE 802.11a Gray-coded tables (independent of wifi_tx_sim)."""
        lv10 = 1.0 / math.sqrt(10.0)
        lv42 = 1.0 / math.sqrt(42.0)
        # level for 2-bit group v = b0 | b1<<1: 00->-3, 10->+3, 01->-1, 11->+1
        lvl16 = [-3.0, 3.0, -1.0, 1.0]
        # level for 3-bit group v = b0 | b1<<1 | b2<<2 (802.11a Fig. 116, Gray):
        # (b0 sign; b1,b2 magnitude 00->7, 01->5, 11->3, 10->1)
        lvl64 = [-7.0, 7.0, -1.0, 1.0, -5.0, 5.0, -3.0, 3.0]
        p16 = w._CONST["qam16"][0]
        p64 = w._CONST["qam64"][0]
        for v in range(16):
            b = [(v >> i) & 1 for i in range(4)]
            exp = (lvl16[b[0] | (b[1] << 1)] + 1j * lvl16[b[2] | (b[3] << 1)]) * lv10
            self.assertAlmostEqual(p16[v].real, exp.real, places=9, msg=f"16QAM idx {v}")
            self.assertAlmostEqual(p16[v].imag, exp.imag, places=9, msg=f"16QAM idx {v}")
        for v in range(64):
            b = [(v >> i) & 1 for i in range(6)]
            exp = (lvl64[b[0] | (b[1] << 1) | (b[2] << 2)]
                   + 1j * lvl64[b[3] | (b[4] << 1) | (b[5] << 2)]) * lv42
            self.assertAlmostEqual(p64[v].real, exp.real, places=9, msg=f"64QAM idx {v}")
            self.assertAlmostEqual(p64[v].imag, exp.imag, places=9, msg=f"64QAM idx {v}")

    def test_descramble_short_input(self):
        out = w.descramble(np.array([1, 0, 1], dtype=np.uint8))
        self.assertEqual(len(out), 3)
        self.assertFalse(out.any())


if __name__ == "__main__":
    unittest.main(verbosity=2)
