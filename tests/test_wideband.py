"""Tests for the wideband (>= ~8 MHz) emission detector in a 20 MHz snapshot.

Targets 20-MHz-class signals such as the AutelLink-like wideband emission
(~18-20 MHz around 2461-2462 MHz) and guards against narrowband signals,
pure noise and digital filter edge artifacts.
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


class WidebandTest(unittest.TestCase):
    def test_wideband_20mhz_class_signal_detected(self):
        rng = np.random.default_rng(21)
        n = int(FS * 0.1)
        base = _qpsk(4, n, rng)  # 5 MSym/s
        taps = sp_signal.firwin(257, 8.5e6, fs=FS) * 4
        sig = np.convolve(base, taps, mode="same")
        sig = sig / np.sqrt(np.mean(np.abs(sig) ** 2)) * 0.3
        # TDD-like gating: 1 ms on / 1 ms off (the detector needs quiet pauses)
        gate = ((np.arange(n) // int(FS * 0.001)) % 2 == 0).astype(np.float64)
        sig = sig * gate
        x = (_noise(n, rng) + sig).astype(np.complex64)
        r = a24.wideband_metrics(x, FS, 2462.0)
        self.assertTrue(r["present"], r)
        s = r["signal"]
        self.assertGreater(s["width_mhz"], 10.0)
        self.assertLessEqual(s["width_mhz"], 20.0)
        self.assertAlmostEqual(s["center_mhz"], 2462.0, delta=1.5)
        self.assertGreater(s["excess_db"], 10.0)
        self.assertGreater(s["frac_windows_above_6db"], 0.2)

    def test_narrowband_autel_like_signal_is_not_wideband(self):
        rng = np.random.default_rng(22)
        n = int(FS * 0.2)
        t = np.arange(n) / FS
        base = _qpsk(16, n, rng)  # 1.25 MSym/s
        taps = sp_signal.firwin(129, 0.65e6, fs=FS) * 16
        sig = np.convolve(base, taps, mode="same")
        sig = sig / np.sqrt(np.mean(np.abs(sig) ** 2))
        on = (np.arange(n) // int(FS * 0.0005)) % 2 == 0
        sig = sig * on * np.exp(2j * np.pi * 0.4e6 * t) * 0.25
        x = (_noise(n, rng) + sig).astype(np.complex64)
        r = a24.wideband_metrics(x, FS, 2472.0)
        self.assertFalse(r["present"], r)

    def test_pure_noise_not_flagged(self):
        rng = np.random.default_rng(23)
        x = _noise(int(FS * 0.1), rng).astype(np.complex64)
        r = a24.wideband_metrics(x, FS, 2437.0)
        self.assertFalse(r["present"], r)

    def test_two_separated_narrow_tones_not_flagged(self):
        rng = np.random.default_rng(24)
        n = int(FS * 0.1)
        t = np.arange(n) / FS
        sig = 0.02 * np.exp(-2j * np.pi * 6.0e6 * t) + 0.02 * np.exp(2j * np.pi * 6.0e6 * t)
        x = (_noise(n, rng) + sig).astype(np.complex64)
        r = a24.wideband_metrics(x, FS, 2462.0)
        self.assertFalse(r["present"], r)

    def test_band_edge_tone_ignored(self):
        rng = np.random.default_rng(25)
        n = int(FS * 0.1)
        t = np.arange(n) / FS
        edge = 0.02 * np.exp(2j * np.pi * 0.49 * FS * t)
        x = (_noise(n, rng) + edge).astype(np.complex64)
        r = a24.wideband_metrics(x, FS, 2462.0)
        self.assertFalse(r["present"], r)


if __name__ == "__main__":
    unittest.main(verbosity=2)
