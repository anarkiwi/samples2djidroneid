"""Synthetic BLE legacy advertising GFSK transmitter for receiver tests (no SDR)."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from sim_common import add_awgn  # noqa: E402,F401  (re-exported for tests)


def gfsk_modulate(bits, fs: float = 4e6, symbol_rate: float = 1e6, bt: float = 0.5,
                  deviation_hz: float = 250e3, cfo_hz: float = 0.0,
                  lead_s: float = 0.002, tail_s: float = 0.002) -> np.ndarray:
    """GFSK modulate a bit sequence (transmission order) into complex baseband."""
    sps = int(round(fs / symbol_rate))
    nrz = np.where(np.asarray(bits, dtype=np.int8).ravel() > 0, 1.0, -1.0)
    up = np.repeat(nrz, sps).astype(np.float64)
    # Gaussian pulse, BT = 0.5, +-2 symbols
    span = 2 * sps
    t = np.arange(-span, span + 1) / float(sps)  # in symbol periods
    sigma = np.sqrt(np.log(2.0)) / (2.0 * np.pi * bt)
    h = np.exp(-(t ** 2) / (2.0 * sigma ** 2))
    h /= h.sum()
    freq = np.convolve(up, h, mode="same")  # +-1 peak
    n = len(freq)
    phase = 2.0 * np.pi * deviation_hz / fs * np.cumsum(freq) + 2.0 * np.pi * cfo_hz / fs * np.arange(n)
    sig = np.exp(1j * phase)
    if lead_s > 0:
        sig = np.concatenate([np.zeros(int(round(lead_s * fs)), dtype=np.complex128), sig])
    if tail_s > 0:
        sig = np.concatenate([sig, np.zeros(int(round(tail_s * fs)), dtype=np.complex128)])
    return sig.astype(np.complex64)
