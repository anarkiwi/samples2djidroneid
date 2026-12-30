"""Tests for narrowband (non-802.11) emitter detection in a 20 MHz snapshot.

Covers the Autel EVO 2-like signature (~1-1.5 MHz wide bursty signal near
2472.4 MHz) and guards against wideband 802.11 signals / band-edge artifacts.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
from scipy import signal as sp_signal

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for p in (str(ROOT), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import air_2g4_scan as a24  # noqa: E402
from sim_common import awgn_noise as _noise, qpsk_source as _qpsk  # noqa: E402

FS = 20e6
N = int(FS * 0.1)  # 0.1 s -> fast


class NarrowbandTest(unittest.TestCase):
    def test_autel_like_bursty_narrowband_detected(self):
        rng = np.random.default_rng(11)
        n = int(FS * 0.2)
        t = np.arange(n) / FS
        # ~1.2 MHz wide QPSK signal at +0.4 MHz, gated 0.5 ms on / 0.5 ms off
        base = _qpsk(16, n, rng)  # 1.25 MSym/s
        taps = sp_signal.firwin(129, 0.65e6, fs=FS) * 16
        sig = np.convolve(base, taps, mode="same")
        sig = sig / np.sqrt(np.mean(np.abs(sig) ** 2))
        on = (np.arange(n) // int(FS * 0.0005)) % 2 == 0
        sig = sig * on * np.exp(2j * np.pi * 0.4e6 * t) * 0.25
        x = (_noise(n, rng) + sig).astype(np.complex64)
        res = a24.narrowband_metrics(x, FS, 2472.0)
        self.assertTrue(res["present"], res)
        top = res["signals"][0]
        self.assertAlmostEqual(top["center_mhz"], 2472.4, delta=0.35)
        self.assertGreater(top["peak_rel_db"], 5.0)
        self.assertGreater(top["bw10_khz"], 600.0)
        self.assertLess(top["bw10_khz"], 2600.0)

    def test_wideband_80211_like_not_flagged(self):
        rng = np.random.default_rng(12)
        n = int(FS * 0.1)
        base = _qpsk(4, n, rng)  # 5 MSym/s
        taps = sp_signal.firwin(257, 7.5e6, fs=FS) * 4
        sig = np.convolve(base, taps, mode="same")
        sig = sig / np.sqrt(np.mean(np.abs(sig) ** 2)) * 0.3
        x = (_noise(n, rng) + sig).astype(np.complex64)
        res = a24.narrowband_metrics(x, FS, 2437.0)
        self.assertFalse(res["present"], res)
        self.assertEqual(res["signals"], [])

    def test_pure_noise_not_flagged(self):
        rng = np.random.default_rng(13)
        x = _noise(int(FS * 0.1), rng).astype(np.complex64)
        res = a24.narrowband_metrics(x, FS, 2472.0)
        self.assertFalse(res["present"], res)

    def test_band_edge_artifact_ignored(self):
        rng = np.random.default_rng(14)
        n = int(FS * 0.1)
        t = np.arange(n) / FS
        # strong tone at +0.49*fs (digital filter edge region) must be ignored
        edge = 0.02 * np.exp(2j * np.pi * 0.49 * FS * t)
        x = (_noise(n, rng) + edge).astype(np.complex64)
        res = a24.narrowband_metrics(x, FS, 2472.0)
        self.assertFalse(res["present"], res)

    def test_neighbour_channel_tone_ignored(self):
        rng = np.random.default_rng(16)
        n = int(FS * 0.1)
        t = np.arange(n) / FS
        # tone 6.7 MHz below the channel centre belongs to a neighbouring channel
        tone = 0.02 * np.exp(-2j * np.pi * 6.7e6 * t)
        x = (_noise(n, rng) + tone).astype(np.complex64)
        res = a24.narrowband_metrics(x, FS, 2437.0)
        self.assertFalse(res["present"], res)

    def test_tiny_spur_ignored(self):
        rng = np.random.default_rng(17)
        n = int(FS * 0.1)
        t = np.arange(n) / FS
        # narrow tone 3 MHz above centre but far too weak (negligible integrated power)
        tone = 0.0002 * np.exp(2j * np.pi * 3.0e6 * t)
        x = (_noise(n, rng) + tone).astype(np.complex64)
        res = a24.narrowband_metrics(x, FS, 2472.0)
        self.assertFalse(res["present"], res)

    def test_narrow_cw_tone_detected(self):
        rng = np.random.default_rng(15)
        n = int(FS * 0.1)
        t = np.arange(n) / FS
        tone = 0.02 * np.exp(-2j * np.pi * 2.0e6 * t)  # 2450 MHz in a 2452-MHz window
        x = (_noise(n, rng) + tone).astype(np.complex64)
        res = a24.narrowband_metrics(x, FS, 2452.0)
        self.assertTrue(res["present"], res)
        top = res["signals"][0]
        self.assertAlmostEqual(top["center_mhz"], 2450.0, delta=0.05)
        self.assertLess(top["bw10_khz"], 150.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
