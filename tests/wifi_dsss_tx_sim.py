"""Synthetic 802.11b DSSS 1 Mbit/s (DBPSK, long preamble) transmitter for tests.

Independent reference for wifi_dsss.py loopback tests (no SDR):
  * Barker-11 spreading (11 chips/symbol), DBPSK at 1 Msym/s;
  * long PLCP preamble bits, SFD 0xF3A0 (LSB first), 48-bit PLCP header
    (SIGNAL=0x0A, SERVICE, LENGTH us, CRC-16), PSDU with FCS;
  * self-synchronising scrambling c[n] = d[n] ^ c[n-7] ^ c[n-4] (x^7+x^4+1).
"""
from __future__ import annotations

import sys
import zlib
from fractions import Fraction
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from sim_common import add_awgn  # noqa: E402,F401  (re-exported for tests)

FS = 20_000_000.0
BARKER11 = np.array([1, -1, 1, 1, -1, 1, 1, 1, -1, -1, -1], dtype=np.float64)
SFD_BITS = np.unpackbits(np.array([0xA0, 0xF3], dtype=np.uint8), bitorder="little").astype(np.uint8)


def bytes_to_bits(data: bytes) -> np.ndarray:
    return np.unpackbits(np.frombuffer(data, dtype=np.uint8), bitorder="little")


def crc16(data: bytes) -> int:
    c = 0xFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if (c & 1) else (c >> 1)
    return c ^ 0xFFFF


def scramble_selfsync(d: np.ndarray) -> np.ndarray:
    """Self-synchronising scrambler: c[n] = d[n] ^ c[n-7] ^ c[n-4]."""
    d = np.asarray(d, dtype=np.uint8)
    n = len(d)
    c = np.zeros(n, dtype=np.uint8)
    for i in range(n):
        fb = 0
        if i >= 7:
            fb ^= int(c[i - 7])
        if i >= 4:
            fb ^= int(c[i - 4])
        c[i] = int(d[i]) ^ fb
    return c


def make_frame(psdu_payload: bytes, service: int = 0, seed: int = 1) -> tuple[np.ndarray, bytes]:
    """Build air bits for one 1 Mbit/s frame. Returns (air_bits, psdu_with_fcs)."""
    psdu_payload = bytes(psdu_payload)
    psdu = psdu_payload + (zlib.crc32(psdu_payload) & 0xFFFFFFFF).to_bytes(4, "little")
    length_us = len(psdu) * 8
    hdr4 = bytes([0x0A, service & 0xFF, length_us & 0xFF, (length_us >> 8) & 0xFF])
    header = hdr4 + crc16(hdr4).to_bytes(2, "little")
    rng = np.random.default_rng(seed)
    sync = rng.integers(0, 2, 128, dtype=np.uint8)
    d = np.concatenate([sync, SFD_BITS, bytes_to_bits(header), bytes_to_bits(psdu)])
    return scramble_selfsync(d), psdu


def modulate(air_bits: np.ndarray, fs: float = FS, cfo_hz: float = 0.0,
             seed_amp: float = 0.5) -> np.ndarray:
    """DBPSK + Barker-11 spreading; built at 44 MSPS (4 samples/chip) -> fs."""
    bits = np.asarray(air_bits, dtype=np.uint8)
    phase = np.cumsum(np.where(bits > 0, np.pi, 0.0))
    chips44 = np.repeat(BARKER11, 4)  # 44 samples per symbol at 44 MSPS
    sig44 = (np.exp(1j * phase)[:, None] * chips44[None, :]).reshape(-1)
    sig = resample_poly(sig44, 5, 11)  # 44 -> 20 MSPS, 20 samples/symbol
    if abs(fs - 20e6) > 1.0:
        frac = Fraction(fs / 20e6).limit_denominator(10000)
        sig = resample_poly(sig, frac.numerator, frac.denominator)
    if cfo_hz:
        n = np.arange(len(sig), dtype=np.float64)
        sig = sig * np.exp(2j * np.pi * cfo_hz * n / float(fs))
    return (sig * seed_amp).astype(np.complex64)
