#!/usr/bin/env python3
"""Passive IEEE 802.11a/g OFDM receiver working on raw SDR IQ.

Pure NumPy/SciPy: detects OFDM packets in a 20 MS/s (or resampled to 20 MS/s)
complex baseband stream, recovers the legacy SIGNAL field and DATA field
(6...54 Mbit/s, BPSK/QPSK/16-QAM/64-QAM, rates 1/2, 2/3, 3/4), validates the
FCS and returns the MPDU bytes plus per-frame metadata.

It is intentionally independent of GNU Radio and of any Wi-Fi chipset: the
only input is IQ from the SDR (ANTSDR / PlutoSDR, or a cf32 recording).

PHY reference: IEEE 802.11-2012 clause 18 (OFDM PHY); bit order/interleaver/
puncturing conventions cross-checked against gr-ieee802-11 (B. Bloessl) and
its 2013 decoder.
"""
from __future__ import annotations

import argparse
import math
import sys
import time
import zlib
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly

FS20 = 20_000_000.0
NFFT = 64
CP = 16
SYM = 80
SHORT_LEN = 16          # 0.8 us at 20 MS/s
STF_LEN = 160           # 8 us
LTF_OFFSET = 192        # STF(160) + long GI(32)
SIGNAL_FFT_OFFSET = 144  # after LTF1 start: LTF1(64)+LTF2(64)+CP(16)

# Long training sequence in the frequency domain, indexed by NumPy FFT bin
# (bins 6..58 except 32). Same table as gr-ieee802-11 equalizer/base.cc.
LONG = np.zeros(64, dtype=np.complex64)
LONG[6:32] = [1, 1, -1, -1, 1, 1, -1, 1, -1, 1, 1, 1, 1, 1, 1, -1, -1, 1, 1, -1, 1, -1, 1, 1, 1, 1]
LONG[33:59] = [1, -1, -1, 1, 1, -1, 1, -1, 1, -1, -1, -1, -1, -1, 1, 1, -1, -1, 1, -1, 1, -1, 1, 1, 1, 1]

# Time-domain long symbol (64 samples), unit-ish energy, used for correlation.
LTF_TIME = np.fft.ifft(LONG).astype(np.complex64)

# Pilot polarity p_n (n = 0 is the SIGNAL symbol), from gr-ieee802-11 base.cc.
POLARITY = np.array([
    1, 1, 1, 1, -1, -1, -1, 1, -1, -1, -1, -1, 1, 1, -1, 1, -1, -1, 1, 1, -1, 1,
    1, -1, 1, 1, 1, 1, 1, 1, -1, 1, 1, 1, -1, 1, 1, -1, -1, 1, 1, 1, -1, 1,
    -1, -1, -1, 1, -1, 1, -1, -1, 1, -1, -1, 1, 1, 1, 1, 1, -1, -1, 1, 1, -1, -1,
    1, -1, 1, -1, 1, 1, -1, -1, -1, 1, 1, -1, -1, -1, -1, 1, -1, -1, 1, -1, 1, 1,
    1, 1, -1, 1, -1, 1, -1, 1, -1, -1, -1, -1, -1, 1, -1, 1, 1, -1, 1, -1, 1, 1,
    1, -1, -1, 1, -1, -1, -1, 1, 1, 1, -1, -1, -1, -1, -1, -1, -1,
], dtype=np.float32)

# FFT bins of the 48 data subcarriers and the 4 pilots.
DATA_BINS = np.array(
    list(range(6, 11)) + list(range(12, 25)) + list(range(26, 32))
    + list(range(33, 39)) + list(range(40, 53)) + list(range(54, 59)), dtype=np.intp
)
PILOT_BINS = np.array([11, 25, 39, 53], dtype=np.intp)
PILOT_SIGNS = np.array([1.0, 1.0, 1.0, -1.0], dtype=np.float32)
# per-symbol pilot phase-slope tracking (sampling frequency offset / timing drift).
# A timing offset of tau samples gives a phase ramp 2*pi*k_signed*tau/64 across the
# FFT bins (k_signed = bin index wrapped to +-32); pilot bins 11,25,39,53 are at
# signed frequencies +11,+25,-25,-11.
_PILOT_K = np.where(PILOT_BINS <= 32, PILOT_BINS, PILOT_BINS - 64).astype(np.float64)
_PILOT_K2 = float(np.sum(_PILOT_K ** 2))
_K_SIGNED = np.arange(64, dtype=np.float64)
_K_SIGNED[33:] -= 64.0
_K_SIGNED[32] = 0.0  # DC bin
_SLOPE_LIMIT = 2.0 * np.pi * 2.5 / 64.0              # +-2.5 samples of window drift
USED_BINS = np.concatenate([DATA_BINS, PILOT_BINS])

# rate parsed from the SIGNAL field (bits 0..3 read LSB-first) -> parameters
RATES = {
    11: dict(mbps=6.0, mod="bpsk", n_dbps=24, n_cbps=48, rate="1/2"),
    15: dict(mbps=9.0, mod="bpsk", n_dbps=36, n_cbps=48, rate="3/4"),
    10: dict(mbps=12.0, mod="qpsk", n_dbps=48, n_cbps=96, rate="1/2"),
    14: dict(mbps=18.0, mod="qpsk", n_dbps=72, n_cbps=96, rate="3/4"),
    9: dict(mbps=24.0, mod="qam16", n_dbps=96, n_cbps=192, rate="1/2"),
    13: dict(mbps=36.0, mod="qam16", n_dbps=144, n_cbps=192, rate="3/4"),
    8: dict(mbps=48.0, mod="qam64", n_dbps=192, n_cbps=288, rate="2/3"),
    12: dict(mbps=54.0, mod="qam64", n_dbps=216, n_cbps=288, rate="3/4"),
}

# ------------------------------------------------------------------ constellations
def _make_constellation(mod: str) -> tuple[np.ndarray, np.ndarray]:
    """Return (points, bit_labels[M, n_bpsc]) in transmitted bit order (bit 0 first)."""
    if mod == "bpsk":
        n = 1
    elif mod == "qpsk":
        n = 2
    elif mod == "qam16":
        n = 4
    elif mod == "qam64":
        n = 6
    else:
        raise ValueError(mod)
    m = 1 << n
    labels = np.array([[(idx >> i) & 1 for i in range(n)] for idx in range(m)], dtype=np.int8)
    pts = np.zeros(m, dtype=np.complex128)
    if mod == "bpsk":
        pts = (2.0 * labels[:, 0] - 1.0).astype(np.complex128)
    elif mod == "qpsk":
        s = 1.0 / math.sqrt(2.0)
        re = (2.0 * labels[:, 0] - 1.0) * s
        im = (2.0 * labels[:, 1] - 1.0) * s
        pts = re + 1j * im
    elif mod == "qam16":
        lv = math.sqrt(0.1)
        mag_re = np.where(labels[:, 1] == 1, 1.0, 3.0)
        mag_im = np.where(labels[:, 3] == 1, 1.0, 3.0)
        re = np.where(labels[:, 0] == 1, 1.0, -1.0) * mag_re * lv
        im = np.where(labels[:, 2] == 1, 1.0, -1.0) * mag_im * lv
        pts = re + 1j * im
    else:  # 64-QAM
        lv = math.sqrt(1.0 / 42.0)
        # IEEE 802.11a Fig. 116 (Gray): (b1,b2) -> magnitude 00->7, 01->5, 11->3, 10->1
        mags = np.array([7.0, 5.0, 1.0, 3.0])
        idx_re = labels[:, 1] * 2 + labels[:, 2]  # 00->0, 01->1, 10->2, 11->3
        idx_im = labels[:, 4] * 2 + labels[:, 5]
        re = np.where(labels[:, 0] == 1, 1.0, -1.0) * mags[idx_re] * lv
        im = np.where(labels[:, 3] == 1, 1.0, -1.0) * mags[idx_im] * lv
        pts = re + 1j * im
    return pts, labels


_CONST = {m: _make_constellation(m) for m in ("bpsk", "qpsk", "qam16", "qam64")}


def demap_llr(z: np.ndarray, mod: str) -> np.ndarray:
    """Max-log LLRs (positive -> bit 1) for 48 equalised subcarrier symbols.

    Output order matches the interleaver input: for each subcarrier, n_bpsc
    bits in order (the first bit is bit 0 / LSB of the constellation index).
    """
    pts, labels = _CONST[mod]
    z = np.asarray(z, dtype=np.complex128)
    d = np.abs(z[:, None] - pts[None, :]) ** 2  # (48, M)
    n_bits = labels.shape[1]
    out = np.empty((len(z), n_bits), dtype=np.float64)
    for j in range(n_bits):
        b = labels[:, j]
        d0 = d[:, b == 0].min(axis=1)
        d1 = d[:, b == 1].min(axis=1)
        out[:, j] = d0 - d1
    return out.reshape(-1)


# ------------------------------------------------------------------ interleaver / FEC
_IL_CACHE: dict[tuple[int, int], np.ndarray] = {}


def interleaver_rx_index(n_cbps: int, n_bpsc: int) -> np.ndarray:
    """Index map idx[k] = position in coded stream of received bit k (RX of 802.11 interleaver)."""
    key = (n_cbps, n_bpsc)
    if key in _IL_CACHE:
        return _IL_CACHE[key]
    s = max(n_bpsc // 2, 1)
    k = np.arange(n_cbps)
    first = s * (k // s) + ((k + np.floor(16.0 * k / n_cbps).astype(int)) % s)
    i = np.arange(n_cbps)
    second = 16 * i - (n_cbps - 1) * np.floor(16.0 * i / n_cbps).astype(int)
    idx = second[first].astype(np.intp)
    _IL_CACHE[key] = idx
    return idx


def deinterleave_llr(llr: np.ndarray, n_cbps: int, n_bpsc: int) -> np.ndarray:
    idx = interleaver_rx_index(n_cbps, n_bpsc)
    out = np.empty(n_cbps, dtype=np.float64)
    out[idx] = llr
    return out


def depuncture_llr(llr: np.ndarray, rate: str) -> np.ndarray:
    """Insert zero LLRs at punctured positions (802.11a puncturing patterns)."""
    if rate == "1/2":
        return llr
    if rate == "2/3":
        nblocks = len(llr) // 3
        out = np.zeros(nblocks * 4, dtype=np.float64)
        out[0::4] = llr[0:3 * nblocks:3]
        out[1::4] = llr[1:3 * nblocks:3]
        out[2::4] = llr[2:3 * nblocks:3]
        return out
    if rate == "3/4":
        nblocks = len(llr) // 4
        out = np.zeros(nblocks * 6, dtype=np.float64)
        out[0::6] = llr[0:4 * nblocks:4]
        out[1::6] = llr[1:4 * nblocks:4]
        out[2::6] = llr[2:4 * nblocks:4]
        out[5::6] = llr[3:4 * nblocks:4]
        return out
    raise ValueError(rate)


def _parity7(x: int) -> int:
    return bin(x).count("1") & 1


# Encoder state includes the newest input bit: 7 bits (128 states).  Two
# predecessors of state ns are ns>>1 and (ns>>1)|0x40.
_NS = np.arange(128, dtype=np.intp)
_OUT_A = np.array([_parity7(int(s) & 0o155) for s in _NS], dtype=np.float64)
_OUT_B = np.array([_parity7(int(s) & 0o117) for s in _NS], dtype=np.float64)
_SIG_A = np.where(_OUT_A > 0.5, 1.0, -1.0)
_SIG_B = np.where(_OUT_B > 0.5, 1.0, -1.0)
_PRED0 = _NS >> 1
_PRED1 = (_NS >> 1) | 0x40


def viterbi_decode(llrs: np.ndarray, n_out_bits: int, traceback_state: int | None = None) -> np.ndarray:
    """Soft-decision Viterbi for the 802.11 K=7, rate-1/2 code (G0=133, G1=171).

    With 6 zero tail bits the last six input bits are zero, so in our 7-bit
    state (bit 0 = newest input) the final state is 0 or 64; when
    traceback_state is None the better of those two is used.
    """
    L = np.asarray(llrs, dtype=np.float64).reshape(n_out_bits, 2)
    met = np.full(128, -1e30, dtype=np.float64)
    met[0] = 0.0
    choice = np.zeros((n_out_bits, 128), dtype=np.uint8)
    for k in range(n_out_bits):
        bm = L[k, 0] * _SIG_A + L[k, 1] * _SIG_B
        m0 = met[_PRED0]
        m1 = met[_PRED1]
        ch = m1 > m0
        met = np.where(ch, m1, m0) + bm
        choice[k] = ch
    if traceback_state is None:
        state = 0 if met[0] >= met[64] else 64
    else:
        state = int(traceback_state)
    bits = np.empty(n_out_bits, dtype=np.uint8)
    for k in range(n_out_bits - 1, -1, -1):
        bits[k] = state & 1
        state = (state >> 1) | (int(choice[k, state]) << 6)
    return bits


def descramble(bits: np.ndarray) -> np.ndarray:
    """802.11 descrambler (x^7 + x^4 + 1); first 7 received bits seed the state."""
    b = np.asarray(bits, dtype=np.uint8)
    n = len(b)
    if n < 7:
        return np.zeros(n, dtype=np.uint8)
    state = 0
    for i in range(7):
        state = (state << 1) | int(b[i])
    out = np.zeros(n, dtype=np.uint8)
    for i in range(7, n):
        fb = ((state >> 6) & 1) ^ ((state >> 3) & 1)
        out[i] = fb ^ int(b[i])
        state = ((state << 1) & 0x7E) | fb
    return out


@dataclass
class ChannelInfo:
    band: str | None
    channel: int | None
    center_hz: float
    capture_center_hz: float
    offset_hz: float
    sample_rate_hz: float

    def as_dict(self) -> dict:
        return asdict(self)


def channelize_20m(x: np.ndarray, fs: float, offset_hz: float = 0.0) -> np.ndarray:
    """Shift by -offset_hz, low-pass and resample to 20 MSPS (complex64).

    fs == 20e6: only offset 0 is allowed (no guard band to shift into).
    fs == 30.72e6: |offset_hz| <= 6 MHz (three overlapping 2.4 GHz channels).
    Other fs: offset must keep the 20 MHz channel inside the captured band.
    """
    x = np.asarray(x, dtype=np.complex64)
    if abs(fs - FS20) < 1.0:
        if abs(offset_hz) > 1.0:
            raise ValueError("fs=20 MSPS supports only offset 0 Hz")
        return x
    if fs < FS20:
        raise ValueError(f"sample rate {fs} is too low for 20 MHz PHY")
    if abs(fs - 30.72e6) < 1.0:
        max_off = 6.0e6
    else:
        max_off = max(0.0, fs / 2.0 - 9.6e6)
    if abs(offset_hz) > max_off + 1.0:
        raise ValueError(f"offset {offset_hz} Hz exceeds {max_off} Hz at fs={fs}")
    if abs(offset_hz) < 1e-6:
        y = x
    else:
        n = np.arange(len(x), dtype=np.float64)
        y = (x * np.exp(-2j * np.pi * offset_hz * n / fs).astype(np.complex64)).astype(np.complex64)
    frac = Fraction(FS20 / float(fs)).limit_denominator(10000)
    out = resample_poly(y, frac.numerator, frac.denominator)
    return np.asarray(out, dtype=np.complex64)


# ------------------------------------------------------------------ packet detection
def stf_metric(x: np.ndarray, d: int = SHORT_LEN, L: int = 32, block: int = 2_000_000) -> np.ndarray:
    """Normalised lag-d autocorrelation metric; ~1 on the short training field."""
    n = len(x)
    out_len = n - d - L + 1
    if out_len <= 0:
        return np.zeros(0, dtype=np.float32)
    M = np.empty(out_len, dtype=np.float32)
    pos = 0
    while pos < out_len:
        end = min(pos + block, out_len)
        seg = x[pos : end + d + L - 1]
        pr = seg[d:] * np.conj(seg[:-d])
        cpr = np.cumsum(pr, dtype=np.complex128)
        a2 = seg.real.astype(np.float64) ** 2 + seg.imag.astype(np.float64) ** 2
        c2 = np.cumsum(a2)
        m = end - pos
        nn = np.arange(m)
        prev = np.maximum(nn - 1, 0)
        S = cpr[nn + L - 1] - np.where(nn > 0, cpr[prev], 0.0)
        E1 = c2[nn + L - 1] - np.where(nn > 0, c2[prev], 0.0)
        E2 = c2[nn + d + L - 1] - np.where(nn > 0, c2[nn + d - 1], 0.0)
        M[pos:end] = (np.abs(S) / np.sqrt(E1 * E2 + 1e-30)).astype(np.float32)
        pos = end
    return M


def find_stf_regions(M: np.ndarray, thresh: float = 0.55, min_len: int = 24, merge_gap: int = 24) -> list[tuple[int, int]]:
    above = M > thresh
    edges = np.flatnonzero(np.diff(np.concatenate(([0], above.view(np.int8), [0]))))
    starts = edges[0::2]
    ends = edges[1::2]
    regions: list[list[int]] = []
    for s, e in zip(starts, ends):
        if e - s < min_len:
            continue
        if regions and s - regions[-1][1] <= merge_gap:
            regions[-1][1] = int(e)
        else:
            regions.append([int(s), int(e)])
    return [(s, e) for s, e in regions]


def _ltf_corr_norm(seg: np.ndarray) -> np.ndarray:
    """Normalised sliding correlation with the 64-sample long training symbol."""
    t = LTF_TIME.astype(np.complex128)
    n = len(seg) - 64 + 1
    if n <= 0:
        return np.zeros(0)
    c = np.correlate(seg, t, mode="valid")  # sum seg[j+k]*conj(t[k])
    a2 = seg.real.astype(np.float64) ** 2 + seg.imag.astype(np.float64) ** 2
    cs = np.cumsum(a2)
    e = cs[64 - 1:64 - 1 + n].copy()
    e[1:] -= cs[: n - 1]
    tn = float(np.sum(np.abs(t) ** 2))
    return np.abs(c) / np.sqrt(e * tn + 1e-30)


def stf_is_multitone(x: np.ndarray, region: tuple[int, int], min_bins: int = 6) -> bool:
    """Reject CW tones: a real 802.11 STF has 12 equally spaced subcarriers.

    A pure carrier at a multiple of 1.25 MHz also makes the lag-16 metric
    equal to ~1, but its 64-sample spectrum has essentially one strong bin.
    """
    s, e = region
    a = s + 32
    if a + 64 > len(x) or a + 64 > e + 64:
        return False
    seg = x[a:a + 64].astype(np.complex128)
    seg = seg * np.hanning(64)
    P = np.abs(np.fft.fft(seg)) ** 2
    P[0] = 0.0  # ignore DC leakage
    if P.max() <= 0:
        return False
    # count bins above -10 dB of the peak (DC bin excluded above)
    thr = 0.1 * P.max()
    return int(np.count_nonzero(P > thr)) >= min_bins


def refine_packet(x: np.ndarray, region: tuple[int, int], fs: float = FS20,
                  min_corr: float = 0.5) -> dict | None:
    """From an STF region find t_ltf (sample index of LTF1 start) and total CFO in Hz."""
    s, e = region
    n = len(x)
    if not stf_is_multitone(x, region):
        return None
    # coarse CFO from the STF periodicity (lag d)
    n_c = s + max(0, min((e - s) // 2 - 16, 48))
    n_c = min(max(n_c, s), max(s, e - 48), n - 48 - 17)
    if n_c < 0:
        return None
    k = np.arange(32)
    r = np.sum(x[n_c + SHORT_LEN + k].astype(np.complex128) * np.conj(x[n_c + k].astype(np.complex128)))
    cfo_coarse = float(np.angle(r) * fs / (2 * np.pi * SHORT_LEN))

    lo = max(0, s - 8)
    hi = min(n, s + 384)
    if hi - lo < 200:
        return None
    lc = x[lo:hi].astype(np.complex64) * np.exp(
        -1j * 2 * np.pi * cfo_coarse * np.arange(lo, hi, dtype=np.float64) / fs
    ).astype(np.complex64)
    norm = _ltf_corr_norm(lc)
    if len(lc) < 192 or len(norm) < 65:
        return None
    # only positions that leave room for LTF1 + LTF2 (64 + 64 samples)
    valid_n = len(lc) - 128 + 1
    nv = norm[:valid_n]
    mx = float(nv.max())
    if mx < min_corr:
        return None
    # local maxima above 0.85*max; choose the earliest strong one (LTF1, not LTF2)
    cand = np.flatnonzero(nv >= 0.85 * mx)
    peaks = [int(j) for j in cand if (j == 0 or nv[j] >= nv[j - 1]) and (j == len(nv) - 1 or nv[j] >= nv[j + 1])]
    if not peaks:
        peaks = [int(np.argmax(nv))]
    j = peaks[0]
    t_ltf = lo + j
    if t_ltf + 128 > n:
        return None
    # fine CFO from the two identical long training symbols
    rf = np.sum(
        lc[j + 64:j + 128].astype(np.complex128) * np.conj(lc[j:j + 64].astype(np.complex128))
    )
    cfo_fine = float(np.angle(rf) * fs / (2 * np.pi * 64))
    cfo = cfo_coarse + cfo_fine
    # wrap the total CFO estimate into +-fs/2
    while cfo > fs / 2:
        cfo -= fs
    while cfo < -fs / 2:
        cfo += fs
    return {"t_ltf": int(t_ltf), "cfo_hz": float(cfo), "ltf_corr": float(norm[j]),
            "cfo_coarse_hz": cfo_coarse, "cfo_fine_hz": cfo_fine}


# ------------------------------------------------------------------ frame decoding
def _fft64(xw: np.ndarray, start: int) -> np.ndarray:
    return np.fft.fft(xw[start:start + 64]).astype(np.complex128)


def parse_signal_bits(bits: np.ndarray) -> dict | None:
    bits = np.asarray(bits, dtype=np.uint8)
    if len(bits) < 24:
        return None
    parity = 0
    r = 0
    length = 0
    for i in range(17):
        parity ^= int(bits[i])
        if i < 4 and bits[i]:
            r |= 1 << i
        if 5 <= i < 17 and bits[i]:
            length |= 1 << (i - 5)
    if parity != int(bits[17]):
        return None
    if any(int(b) for b in bits[18:24]):
        return None
    if r not in RATES:
        return None
    info = dict(RATES[r])
    info["rate_code"] = r
    info["length"] = int(length)
    n_dbps = info["n_dbps"]
    info["n_sym"] = int(math.ceil((16 + 8 * length + 6) / n_dbps))
    return info


def decode_frame_at(x: np.ndarray, t_ltf: int, cfo_hz: float, fs: float = FS20,
                    max_len_bytes: int = 4095) -> dict | None:
    """Decode one OFDM frame starting at LTF1 sample t_ltf (x already at 20 MS/s)."""
    n = len(x)
    if t_ltf < 0 or t_ltf + SIGNAL_FFT_OFFSET + 64 > n:
        return None
    # enough room for worst-case frame, but do not copy the whole file
    need = SIGNAL_FFT_OFFSET + 64 + int(max_len_bytes * 8 / 24 * SYM) + 512
    end = min(n, t_ltf + need)
    idx = np.arange(t_ltf, end, dtype=np.float64)
    xw = x[t_ltf:end].astype(np.complex64) * np.exp(-2j * np.pi * cfo_hz * idx / fs).astype(np.complex64)

    Y1 = _fft64(xw, 0)
    Y2 = _fft64(xw, 64)
    Y = (Y1 + Y2) / 2.0
    H = np.zeros(64, dtype=np.complex128)
    nz = LONG != 0
    with np.errstate(divide="ignore", invalid="ignore"):
        H[nz] = Y[nz] / LONG[nz]
    H[~nz] = 1.0

    # SNR estimate from the two LTF halves (before equalisation)
    sig_p = float(np.mean(np.abs(Y[nz]) ** 2))
    dif = Y1[nz] - Y2[nz]
    # E|Y1-Y2|^2 = 2*sigma^2; the average Y has noise power sigma^2/2 -> divide by 4
    noise_p = float(np.mean(np.abs(dif) ** 2) / 4.0)
    snr_est = float(10 * np.log10((sig_p / (noise_p + 1e-30)) + 1e-30))

    # per-symbol (common phase error, pilot phase slope) prediction used to unwrap
    # the pilot phases; starts at zero on the SIGNAL symbol
    pred = [0.0, 0.0]

    def equalize_symbol(sym_idx: int) -> np.ndarray:
        start = SIGNAL_FFT_OFFSET + 80 * sym_idx
        if start + 64 > len(xw):
            raise IndexError("frame truncated")
        Z = _fft64(xw, start)
        S = Z / H
        p = float(POLARITY[sym_idx % 127])
        zp = S[PILOT_BINS]
        exp = p * PILOT_SIGNS
        ph = np.angle(zp * exp)  # residual pilot phases (wrapped to +-pi)
        # unwrap the 4 pilot phases against the previous symbol's (cpe, slope)
        # prediction, then fit phase = cpe + slope * k over the pilot bins
        base = pred[0] + pred[1] * _PILOT_K
        u = base + np.angle(np.exp(1j * (ph - base)))
        cpe = float(np.mean(u))  # pilot bins are symmetric: mean(k) = 0
        slope = float(np.sum(_PILOT_K * (u - cpe)) / _PILOT_K2)
        slope = max(-_SLOPE_LIMIT, min(_SLOPE_LIMIT, slope))
        pred[0], pred[1] = cpe, slope
        S = S * np.exp(-1j * (cpe + slope * _K_SIGNED))
        return S[DATA_BINS]

    # ---- SIGNAL symbol (symbol index 0)
    try:
        z_sig = equalize_symbol(0)
    except IndexError:
        return None
    llr_sig = demap_llr(z_sig, "bpsk")  # 48
    llr_sig_de = deinterleave_llr(llr_sig, 48, 1)
    sig_bits = viterbi_decode(llr_sig_de, 24)
    sig = parse_signal_bits(sig_bits)
    if sig is None:
        return None
    info = sig
    n_sym = info["n_sym"]
    if n_sym <= 0 or n_sym > 1400:
        return None
    # last data symbol (index n_sym) FFT window ends at 144 + 80*n_sym + 64
    required = SIGNAL_FFT_OFFSET + 80 * n_sym + 64
    if required > len(xw):
        return None

    # ---- DATA symbols
    n_bpsc = {"bpsk": 1, "qpsk": 2, "qam16": 4, "qam64": 6}[info["mod"]]
    n_cbps = info["n_cbps"]
    n_dbps = info["n_dbps"]
    llrs = []
    symbol_evm = []
    for s in range(1, n_sym + 1):
        try:
            z = equalize_symbol(s)
        except IndexError:
            return None
        # rough EVM for diagnostics
        pts, _ = _CONST[info["mod"]]
        d2 = np.abs(z[:, None] - pts[None, :]) ** 2
        symbol_evm.append(float(np.mean(np.min(d2, axis=1))))
        llr = demap_llr(z, info["mod"])
        llrs.append(deinterleave_llr(llr, n_cbps, n_bpsc))
    llr_punc = np.concatenate(llrs)
    llr_dep = depuncture_llr(llr_punc, info["rate"])
    n_data_bits = n_sym * n_dbps
    if len(llr_dep) != 2 * n_data_bits:
        return None
    scr_bits = viterbi_decode(llr_dep, n_data_bits)
    bits = descramble(scr_bits)
    nbytes = info["length"]
    if 16 + 8 * nbytes > len(bits):
        return None
    payload_bits = bits[16:16 + 8 * nbytes]
    psdu = np.packbits(payload_bits.reshape(nbytes, 8), axis=1, bitorder="little").reshape(-1)
    psdu = psdu.tobytes()
    fcs_ok = False
    fcs_calc = None
    if len(psdu) >= 4:
        fcs_calc = zlib.crc32(psdu) & 0xFFFFFFFF
        fcs_ok = (fcs_calc == 0x2144DF1C)
    info.update({
        "t_ltf": int(t_ltf),
        "cfo_hz": float(cfo_hz),
        "snr_est_db": snr_est,
        "evm_mean": float(np.mean(symbol_evm)) if symbol_evm else None,
        "psdu": psdu,
        "fcs_ok": bool(fcs_ok),
        "fcs_calc": fcs_calc,
        "n_data_bits": n_data_bits,
    })
    return info


def scan_stream(x: np.ndarray, channel: ChannelInfo | dict | None = None,
                fs: float = FS20, verbose: bool = False,
                max_frames: int | None = None) -> dict:
    """Decode all 802.11a/g OFDM frames in x (already at 20 MSPS).

    Returns {'frames': [...], 'candidates': [...], 'stats': {...}, 'channel': ...}.
    Every STF region becomes a candidate with an outcome, so coverage can be
    computed even when decoding fails (HT/VHT frames, interference, tones).
    """
    x = np.asarray(x, dtype=np.complex64)
    if abs(fs - FS20) > 1.0:
        raise ValueError("scan_stream expects 20 MSPS; use channelize_20m first")
    ch = channel.as_dict() if isinstance(channel, ChannelInfo) else channel
    stats = {"n_samples": int(len(x)), "t_obs_s": len(x) / FS20,
             "n_stf_candidates": 0, "n_ltf_ok": 0, "n_signal_ok": 0, "n_fcs_ok": 0,
             "n_data_fail": 0, "n_signal_fail": 0, "n_ltf_fail": 0,
             "phy_decode_ratio": 0.0, "signal_ratio": 0.0}
    frames: list[dict] = []
    candidates: list[dict] = []
    if len(x) < 512:
        return {"frames": frames, "candidates": candidates, "stats": stats, "channel": ch}
    t0 = time.time()
    M = stf_metric(x)
    regions = find_stf_regions(M)
    noise_sq = float(np.median(x.real.astype(np.float64) ** 2 + x.imag.astype(np.float64) ** 2)) + 1e-30
    if verbose:
        print(f"[phy] {len(x)} samples, STF regions: {len(regions)} ({time.time()-t0:.1f}s)", flush=True)
    for reg in regions:
        if max_frames is not None and len(frames) >= max_frames:
            break
        s, e = reg
        cand = {"stf_start_sample": int(s), "stf_len": int(e - s),
                "stf_peak": float(M[s:e].max()), "t_capture_s": float(s / FS20),
                "outcome": None, "reason": None}
        if not stf_is_multitone(x, reg):
            cand.update(outcome="ltf_fail", reason="not_stf_like")
            candidates.append(cand)
            continue
        ref = refine_packet(x, reg, fs=FS20)
        if ref is None:
            cand.update(outcome="ltf_fail", reason="ltf_below_threshold")
            candidates.append(cand)
            continue
        cand.update(t_capture_s=float(ref["t_ltf"] / FS20),
                    t_ltf_sample=int(ref["t_ltf"]), ltf_corr=float(ref["ltf_corr"]),
                    cfo_hz=float(ref["cfo_hz"]))
        info = decode_frame_at(x, ref["t_ltf"], ref["cfo_hz"], fs=FS20)
        if info is None:
            cand.update(outcome="signal_fail", reason="signal_or_truncated")
            candidates.append(cand)
            continue
        if not info["fcs_ok"]:
            cand.update(outcome="data_fail", reason="fcs_mismatch",
                        rate_mbps=float(info["mbps"]), length_bytes=int(info["length"]),
                        signal_ok=True)
            candidates.append(cand)
            if verbose:
                print(f"  [phy] t={ref['t_ltf']}: {info['mbps']:g} Mbps len={info['length']} FCS FAIL")
            continue
        seg = x[ref["t_ltf"]:ref["t_ltf"] + 128]
        p_sig = float(np.mean(np.abs(seg.astype(np.complex128)) ** 2))
        info.update({
            "t_capture_s": float(ref["t_ltf"] / FS20),
            "preamble_dbfs": 10 * np.log10(p_sig + 1e-30),
            "preamble_noise_db": 10 * np.log10(p_sig / noise_sq + 1e-30),
            "ltf_corr": float(ref["ltf_corr"]),
            "region": (int(s), int(e)),
            "rate_mbps": float(info["mbps"]),
            "modulation": info["mod"],
            "coding_rate": info["rate"],
            "length_bytes": int(info["length"]),
            "mpdu_bytes": max(0, int(info["length"]) - 4),
            "duration_us": 20.0 + 4.0 * int(info["n_sym"]),
        })
        frames.append(info)
        cand.update(outcome="fcs_ok", rate_mbps=float(info["mbps"]),
                    length_bytes=int(info["length"]))
        candidates.append(cand)
        if verbose:
            print(f"  [phy] t={ref['t_ltf']:9d}: {info['mbps']:g} Mbps len={info['length']:4d} "
                  f"snr~{info['snr_est_db']:.1f} dB FCS ok")
    stats["n_stf_candidates"] = len(candidates)
    stats["n_fcs_ok"] = len(frames)
    stats["n_data_fail"] = sum(1 for c in candidates if c["outcome"] == "data_fail")
    stats["n_signal_fail"] = sum(1 for c in candidates if c["outcome"] == "signal_fail")
    stats["n_ltf_fail"] = sum(1 for c in candidates if c["outcome"] == "ltf_fail")
    stats["n_ltf_ok"] = stats["n_fcs_ok"] + stats["n_data_fail"] + stats["n_signal_fail"]
    stats["n_signal_ok"] = stats["n_fcs_ok"] + stats["n_data_fail"]
    n = max(stats["n_stf_candidates"], 1)
    stats["phy_decode_ratio"] = stats["n_fcs_ok"] / n
    stats["signal_ratio"] = stats["n_signal_ok"] / n
    if verbose:
        print(f"[phy] decoded {len(frames)} frame(s), candidates {len(candidates)} "
              f"(fcs_ok={stats['n_fcs_ok']}, data_fail={stats['n_data_fail']}, "
              f"signal_fail={stats['n_signal_fail']}, ltf_fail={stats['n_ltf_fail']}) "
              f"in {time.time()-t0:.1f}s", flush=True)
    return {"frames": frames, "candidates": candidates, "stats": stats, "channel": ch}


def decode_stream(x: np.ndarray, fs: float = FS20, verbose: bool = False,
                  max_frames: int | None = None, offset_hz: float = 0.0) -> list[dict]:
    """Backward-compatible wrapper: channelize (if needed) + scan_stream -> frames."""
    if abs(fs - FS20) > 1.0:
        if verbose:
            frac = Fraction(FS20 / float(fs)).limit_denominator(10000)
            print(f"[phy] channelize offset {offset_hz/1e6:+g} MHz, resample {fs/1e6:g} -> 20 MS/s "
                  f"(up {frac.numerator}, down {frac.denominator})", flush=True)
        x = channelize_20m(x, fs, offset_hz)
    elif abs(offset_hz) > 1.0:
        raise ValueError("offset_hz is not supported at 20 MSPS")
    res = scan_stream(x, fs=FS20, verbose=verbose, max_frames=max_frames)
    return res["frames"]


def load_iq(path: str | Path, dtype: str = "cf32") -> np.ndarray:
    """Load cf32_le (interleaved float32) or cs16_le (interleaved int16) recording."""
    p = Path(path)
    if dtype == "cf32":
        a = np.fromfile(p, dtype="<f4").astype(np.float32)
        return (a[0::2] + 1j * a[1::2]).astype(np.complex64)
    if dtype == "cs16":
        a = np.fromfile(p, dtype="<i2").astype(np.float32) / 2048.0
        return (a[0::2] + 1j * a[1::2]).astype(np.complex64)
    raise ValueError(dtype)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", help="cf32 (or cs16) IQ recording")
    ap.add_argument("--fs", type=float, default=20e6, help="sample rate of the recording (default 20e6)")
    ap.add_argument("--dtype", choices=["cf32", "cs16"], default="cf32")
    ap.add_argument("--center-mhz", type=float, default=0.0)
    ap.add_argument("--offset-mhz", type=float, default=0.0,
                    help="channel offset from capture centre in MHz (for fs != 20e6)")
    ap.add_argument("--max-frames", type=int, default=None)
    ap.add_argument("--seconds", type=float, default=0.0, help="use only the first N seconds (0 = all)")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    x = load_iq(args.file, args.dtype)
    if args.seconds > 0:
        x = x[: int(args.seconds * args.fs)]
    if abs(args.fs - FS20) > 1.0:
        x = channelize_20m(x, args.fs, args.offset_mhz * 1e6)
    res = scan_stream(x, fs=FS20, verbose=args.verbose, max_frames=args.max_frames)
    st = res["stats"]
    if args.verbose:
        print(f"[phy] stats: {st}", flush=True)
    for i, f in enumerate(res["frames"]):
        psdu = f["psdu"]
        print(f"#{i} t={f['t_ltf']} {f['mbps']:g}Mbps len={f['length']} cfo={f['cfo_hz']:.0f}Hz "
              f"preamble={f['preamble_dbfs']:.1f}dBFS +{f['preamble_noise_db']:.1f}dB "
              f"fc={psdu[0] | (psdu[1] << 8):#06x} {psdu.hex()[:64]}{'...' if len(psdu) > 32 else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
