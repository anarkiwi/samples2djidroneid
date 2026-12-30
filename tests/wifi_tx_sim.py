#!/usr/bin/env python3
"""Synthetic IEEE 802.11a/g OFDM transmitter for loopback tests of wifi_phy.py.

Not a production transmitter: it builds one frame (preamble, SIGNAL, DATA) at
20 MS/s for any of the eight legacy rates, with a valid FCS, optional CFO and
AWGN. Used by tests/test_wifi_phy.py and for Phase-0 validation.
"""
from __future__ import annotations

import math
import sys
import zlib
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FS = 20_000_000.0

# --- independent standard tables (do NOT import them from wifi_phy: the TX
# --- must be an independent reference so loopback tests can catch RX table bugs)
LONG_TX = np.zeros(64, dtype=np.complex128)
LONG_TX[6:32] = [1, 1, -1, -1, 1, 1, -1, 1, -1, 1, 1, 1, 1, 1, 1, -1, -1, 1, 1, -1, 1, -1, 1, 1, 1, 1]
LONG_TX[33:59] = [1, -1, -1, 1, 1, -1, 1, -1, 1, -1, -1, -1, -1, -1, 1, 1, -1, -1, 1, -1, 1, -1, 1, 1, 1, 1]
LTF_TIME = np.fft.ifft(LONG_TX).astype(np.complex64)
POLARITY_TX = np.array([
    1, 1, 1, 1, -1, -1, -1, 1, -1, -1, -1, -1, 1, 1, -1, 1, -1, -1, 1, 1, -1, 1,
    1, -1, 1, 1, 1, 1, 1, 1, -1, 1, 1, 1, -1, 1, 1, -1, -1, 1, 1, 1, -1, 1,
    -1, -1, -1, 1, -1, 1, -1, -1, 1, -1, -1, 1, 1, 1, 1, 1, -1, -1, 1, 1, -1, -1,
    1, -1, 1, -1, 1, 1, -1, -1, -1, 1, 1, -1, -1, -1, -1, 1, -1, -1, 1, -1, 1, 1,
    1, 1, -1, 1, -1, 1, -1, 1, -1, -1, -1, -1, -1, 1, -1, 1, 1, -1, 1, -1, 1, 1,
    1, -1, -1, 1, -1, -1, -1, 1, 1, 1, -1, -1, -1, -1, -1, -1, -1,
], dtype=np.float64)
DATA_BINS_TX = np.array(
    list(range(6, 11)) + list(range(12, 25)) + list(range(26, 32))
    + list(range(33, 39)) + list(range(40, 53)) + list(range(54, 59)), dtype=np.intp
)
PILOT_BINS_TX = np.array([11, 25, 39, 53], dtype=np.intp)
PILOT_SIGNS_TX = np.array([1.0, 1.0, 1.0, -1.0])


def _make_gold_constellations():
    """IEEE 802.11a Gray-coded constellations (Fig. 116), independent of wifi_phy."""
    out = {}
    for mod, nbpsc in (("bpsk", 1), ("qpsk", 2), ("qam16", 4), ("qam64", 6)):
        m = 1 << nbpsc
        labels = np.array([[(idx >> j) & 1 for j in range(nbpsc)] for idx in range(m)], dtype=np.int8)
        if mod == "bpsk":
            pts = 2.0 * labels[:, 0] - 1.0
        elif mod == "qpsk":
            s = 1.0 / np.sqrt(2.0)
            pts = (2.0 * labels[:, 0] - 1.0) * s + 1j * (2.0 * labels[:, 1] - 1.0) * s
        elif mod == "qam16":
            lv = 1.0 / np.sqrt(10.0)
            re = np.where(labels[:, 0] == 1, 1.0, -1.0) * np.where(labels[:, 1] == 1, 1.0, 3.0) * lv
            im = np.where(labels[:, 2] == 1, 1.0, -1.0) * np.where(labels[:, 3] == 1, 1.0, 3.0) * lv
            pts = re + 1j * im
        else:  # 64-QAM: 3-bit groups (b0 sign, b1,b2 magnitude): 000->-7, 001->+7, 010->-1, 011->+1, 100->-5, 101->+5, 110->-3, 111->+3
            lv = 1.0 / np.sqrt(42.0)
            lvl = np.array([-7.0, 7.0, -1.0, 1.0, -5.0, 5.0, -3.0, 3.0])
            vr = labels[:, 0] + 2 * labels[:, 1] + 4 * labels[:, 2]
            vi = labels[:, 3] + 2 * labels[:, 4] + 4 * labels[:, 5]
            pts = (lvl[vr] + 1j * lvl[vi]) * lv
        out[mod] = (np.asarray(pts, dtype=np.complex128), labels)
    return out


_CONST = _make_gold_constellations()

# rate (Mbit/s) -> (n_bpsc, n_cbps, n_dbps, rate string, RATE field value)
RATE_TABLE = {
    6.0: (1, 48, 24, "1/2", 0x0D),
    9.0: (1, 48, 36, "3/4", 0x0F),
    12.0: (2, 96, 48, "1/2", 0x05),
    18.0: (2, 96, 72, "3/4", 0x07),
    24.0: (4, 192, 96, "1/2", 0x09),
    36.0: (4, 192, 144, "3/4", 0x0B),
    48.0: (6, 288, 192, "2/3", 0x01),
    54.0: (6, 288, 216, "3/4", 0x03),
}

# 160-sample short training field (10 repetitions of the 16-sample short
# symbol; standard IEEE 802.11a sequence taken from gr-ieee802-11).
_STF_SRC = HERE / "wifi_preamble_320.npy"


def _load_stf() -> np.ndarray:
    a = np.load(_STF_SRC)
    stf = np.asarray(a[:160], dtype=np.complex64)
    # make it exactly periodic in 16 samples (source has tiny numeric noise)
    period = stf[:16]
    stf = np.tile(period, 10).astype(np.complex64)
    # scale to roughly the same RMS as the long symbol
    rms_target = float(np.sqrt(np.mean(np.abs(LTF_TIME) ** 2)))
    stf *= rms_target / max(float(np.sqrt(np.mean(np.abs(stf) ** 2))), 1e-12)
    return stf


STF = _load_stf()
LTF = LTF_TIME.astype(np.complex64)
LGI = np.zeros(32, dtype=np.complex64)


def bytes_to_bits(data: bytes) -> np.ndarray:
    return np.unpackbits(np.frombuffer(data, dtype=np.uint8), bitorder="little")


def bits_to_bytes(bits: np.ndarray) -> bytes:
    return np.packbits(np.asarray(bits, dtype=np.uint8), bitorder="little").tobytes()


def with_fcs(psdu: bytes) -> bytes:
    return psdu + (zlib.crc32(psdu) & 0xFFFFFFFF).to_bytes(4, "little")


def scramble(bits: np.ndarray, seed: int = 0x5D) -> np.ndarray:
    state = int(seed) & 0x7F
    if state == 0:
        state = 0x5D
    out = np.empty(len(bits), dtype=np.uint8)
    for i, b in enumerate(bits):
        fb = ((state >> 6) & 1) ^ ((state >> 3) & 1)
        out[i] = fb ^ int(b)
        state = ((state << 1) & 0x7E) | fb
    return out


def conv_encode(bits: np.ndarray) -> np.ndarray:
    state = 0
    out = np.empty(len(bits) * 2, dtype=np.uint8)
    for i, b in enumerate(bits):
        state = ((state << 1) & 0x7E) | int(b)
        out[2 * i] = bin(state & 0o155).count("1") & 1
        out[2 * i + 1] = bin(state & 0o117).count("1") & 1
    return out


def puncture(bits: np.ndarray, rate: str) -> np.ndarray:
    if rate == "1/2":
        return bits.copy()
    if rate == "2/3":
        keep = np.array([i % 4 != 3 for i in range(len(bits))])
        return bits[keep]
    if rate == "3/4":
        keep = np.array([i % 6 not in (3, 4) for i in range(len(bits))])
        return bits[keep]
    raise ValueError(rate)


def interleave(bits: np.ndarray, n_cbps: int, n_bpsc: int) -> np.ndarray:
    """Forward 802.11a interleaver (clause 18.3.5.7): coded bit k -> position j."""
    s = max(n_bpsc // 2, 1)
    n_sym = len(bits) // n_cbps
    k = np.arange(n_cbps)
    i = (n_cbps // 16) * (k % 16) + (k // 16)
    j = s * (i // s) + (i + n_cbps - np.floor(16.0 * i / n_cbps).astype(int)) % s
    out = np.empty_like(bits)
    for sym in range(n_sym):
        chunk = bits[sym * n_cbps:(sym + 1) * n_cbps]
        out[sym * n_cbps + j] = chunk[k]
    return out


def map_bits(bits: np.ndarray, mod: str) -> np.ndarray:
    pts, labels = _CONST[mod]
    n_bpsc = labels.shape[1]
    b = bits.reshape(-1, n_bpsc)
    idx = np.zeros(len(b), dtype=np.int64)
    for j in range(n_bpsc):
        idx |= (b[:, j].astype(np.int64) << j)
    return pts[idx]


def make_signal_symbol(length: int, rate_mbps: float) -> np.ndarray:
    n_bpsc, n_cbps, n_dbps, rate, rate_field = RATE_TABLE[rate_mbps]
    hdr = np.zeros(24, dtype=np.uint8)
    # first 4 bits: RATE field, MSB first (as in gr-ieee802-11 utils.cc)
    for i in range(4):
        hdr[i] = (rate_field >> (3 - i)) & 1
    hdr[4] = 0
    for i in range(12):
        hdr[5 + i] = (length >> i) & 1
    hdr[17] = int(np.sum(hdr[:17])) & 1
    enc = conv_encode(hdr)
    il = interleave(enc, 48, 1)
    sym = map_bits(il, "bpsk").reshape(48)
    return sym


def make_data_symbols(psdu: bytes, rate_mbps: float) -> tuple[np.ndarray, int]:
    n_bpsc, n_cbps, n_dbps, rate, rate_field = RATE_TABLE[rate_mbps]
    n_sym = int(math.ceil((16 + 8 * len(psdu) + 6) / n_dbps))
    n_data = n_sym * n_dbps
    n_pad = n_data - (16 + 8 * len(psdu) + 6)
    bits = np.zeros(n_data, dtype=np.uint8)
    bits[16:16 + 8 * len(psdu)] = bytes_to_bits(psdu)
    scr = scramble(bits, 0x5D)
    # tail bits after the PSDU (before padding) are reset to zero after scrambling
    scr[n_data - n_pad - 6:n_data - n_pad] = 0
    enc = conv_encode(scr)
    punc = puncture(enc, rate)
    il = interleave(punc, n_cbps, n_bpsc)
    mod = {1: "bpsk", 2: "qpsk", 4: "qam16", 6: "qam64"}[n_bpsc]
    sym = map_bits(il, mod).reshape(n_sym, 48)
    return sym, n_sym


def ofdm_symbol(data_syms: np.ndarray, sym_index: int) -> np.ndarray:
    bins = np.zeros(64, dtype=np.complex128)
    bins[DATA_BINS_TX] = data_syms
    bins[PILOT_BINS_TX] = float(POLARITY_TX[sym_index % 127]) * PILOT_SIGNS_TX
    t = np.fft.ifft(bins)
    return np.concatenate([t[-16:], t]).astype(np.complex64)


def make_frame(psdu_with_fcs: bytes, rate_mbps: float = 6.0, *,
               seed_amp: float = 0.5, cfo_hz: float = 0.0, snr_db: float | None = None,
               rng: np.random.Generator | None = None) -> np.ndarray:
    """Return complex64 IQ at 20 MS/s for one frame (preamble+SIGNAL+DATA)."""
    n_bpsc, n_cbps, n_dbps, rate, rate_field = RATE_TABLE[rate_mbps]
    length = len(psdu_with_fcs)
    sig = make_signal_symbol(length, rate_mbps)
    data_syms, n_sym = make_data_symbols(psdu_with_fcs, rate_mbps)
    parts = [STF, LGI, LTF, LTF, ofdm_symbol(sig, 0)]
    for s in range(n_sym):
        parts.append(ofdm_symbol(data_syms[s], s + 1))
    x = np.concatenate(parts).astype(np.complex64) * np.float32(seed_amp)
    if cfo_hz:
        n = np.arange(len(x), dtype=np.float64)
        x = (x * np.exp(2j * np.pi * cfo_hz * n / FS)).astype(np.complex64)
    if snr_db is not None:
        if rng is None:
            rng = np.random.default_rng(1234)
        p_sig = float(np.mean(np.abs(x) ** 2))
        p_noise = p_sig / (10 ** (snr_db / 10.0))
        noise = np.sqrt(p_noise / 2.0) * (
            rng.standard_normal(len(x)) + 1j * rng.standard_normal(len(x))
        )
        x = (x + noise).astype(np.complex64)
    return x


if __name__ == "__main__":
    rng = np.random.default_rng(1)
    psdu = with_fcs(bytes(rng.integers(0, 256, 80, dtype=np.uint8)))
    for mbps in RATE_TABLE:
        x = make_frame(psdu, mbps, cfo_hz=15000.0, snr_db=25.0)
        print(mbps, len(x), float(np.sqrt(np.mean(np.abs(x) ** 2))))
