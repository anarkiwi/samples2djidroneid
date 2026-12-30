#!/usr/bin/env python3
"""802.11b DSSS 1 Mbit/s (DBPSK, long preamble) receiver for raw IQ.

Scope (Phase 3 of the traffic-analysis spec):
  * 1 Mbit/s DBPSK with the 11-chip Barker code and long PLCP preamble
    (128 sync + 16 SFD, SFD on air = 0xF3A0 LSB first), PLCP header at 1 Mbit/s
    (SIGNAL=0x0A, SERVICE, LENGTH in microseconds, CRC-16), PSDU with FCS.
  * 2/5.5/11 Mbit/s (CCK/DQPSK), short preamble (header at 2 Mbit/s DQPSK),
    PBCC are NOT decoded.

Demodulation follows the same structure as a published 1 Mbit/s 802.11b
decoder (greenforest.io/one-pin-wifi, MIT): Barker matched filter, symbol
timing search, squared-symbol carrier recovery, differential DBPSK decisions
and the self-synchronising descrambler x^7 + x^4 + 1.

Input: complex64 IQ at 20 MSPS (or any fs; resampled to 20 MSPS internally).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
import zlib
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np
from scipy.signal import fftconvolve, resample_poly

from wifi_phy import load_iq  # noqa: E402  (shared cf32/cs16 loader)

FS = 20_000_000.0
SYM = 20                 # samples per symbol at 20 MSPS (1 Msym/s)
BARKER11 = np.array([1, -1, 1, 1, -1, 1, 1, 1, -1, -1, -1], dtype=np.float64)
# Reference uses 4 samples/chip at 44 MSPS; convert the same filter to 20 MSPS.
_BARKER_44 = np.repeat(BARKER11, 4)                 # 44 samples at 44 MSPS
BARKER_T = resample_poly(_BARKER_44, 5, 11)         # ~20 samples at 20 MSPS
BARKER_T = BARKER_T / max(float(np.sum(BARKER_T ** 2)), 1e-12)
# Long SFD: on air 0xF3A0 transmitted LSB first = bytes A0 F3, LSB first.
SFD_BITS = np.unpackbits(np.array([0xA0, 0xF3], dtype=np.uint8), bitorder="little")


def crc16(data: bytes) -> int:
    """PLCP header CRC-16 (reflected 0x8408, init/final 0xFFFF)."""
    c = 0xFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if (c & 1) else (c >> 1)
    return c ^ 0xFFFF


def descramble(bits: np.ndarray) -> np.ndarray:
    """Self-synchronising descrambler x^7+x^4+1 (7-bit transient dropped)."""
    b = np.asarray(bits, dtype=np.uint8)
    if len(b) < 8:
        return np.zeros(0, dtype=np.uint8)
    return (b[7:] ^ b[3:-4] ^ b[:-7]).astype(np.uint8)


def _sfd_positions(dec: np.ndarray, max_hits: int = 16) -> list[int]:
    if len(dec) < 16:
        return []
    sw = np.lib.stride_tricks.sliding_window_view(dec, 16)
    hits = np.flatnonzero(np.all(sw == SFD_BITS, axis=1))
    return [int(x) for x in hits[:max_hits]]


def validate_frame_bits(dec: np.ndarray, start: int) -> dict | None:
    """dec = descrambled bit stream; start = index of SFD in dec."""
    hs = start + 16
    if hs + 48 > len(dec):
        return None
    h = np.packbits(dec[hs:hs + 48], bitorder="little").tobytes()
    if len(h) < 6 or h[0] != 0x0A:          # 1 Mbit/s DBPSK
        return None
    if crc16(h[:4]) != int.from_bytes(h[4:6], "little"):
        return None
    length = int.from_bytes(h[2:4], "little")    # microseconds = payload bits at 1 Mbps
    if length < 32 or length % 8 or length > 32768:
        return None
    bs = hs + 48
    if bs + length > len(dec):
        return None
    frame = np.packbits(dec[bs:bs + length], bitorder="little").tobytes()
    if len(frame) < 8:
        return None
    stored = int.from_bytes(frame[-4:], "little")
    if stored != (zlib.crc32(frame[:-4]) & 0xFFFFFFFF):
        return None
    return {
        "psdu": frame,
        "length_bytes": len(frame),
        "mpdu_bytes": len(frame) - 4,
        "plcp_length_us": length,
        "sfd_bit_index": int(start),
        "plcp_crc_ok": True,
        "fcs_ok": True,
    }


@dataclass
class DsssFrame:
    t_capture_s: float
    psdu: bytes
    length_bytes: int
    mpdu_bytes: int
    plcp_length_us: int
    duration_us: float
    symbol_phase: float
    carrier_window: int
    dc_removed: bool
    inversion: int
    sfd_bit_index: int
    preamble_dbfs: float | None = None

    def as_dict(self) -> dict:
        d = {
            "t_capture_s": float(self.t_capture_s),
            "rate_mbps": 1.0,
            "modulation": "dsss_dbpsk",
            "coding_rate": "n/a",
            "length_bytes": int(self.length_bytes),
            "mpdu_bytes": int(self.mpdu_bytes),
            "duration_us": float(self.duration_us),
            "plcp_length_us": int(self.plcp_length_us),
            "fcs_ok": True,
            "psdu": self.psdu,
            "snr_est_db": None,
            "evm_mean": None,
            "ltf_corr": None,
            "cfo_hz": None,
            "symbol_phase": float(self.symbol_phase),
            "carrier_window": int(self.carrier_window),
            "dc_removed": bool(self.dc_removed),
            "inversion": int(self.inversion),
            "sfd_bit_index": int(self.sfd_bit_index),
            "preamble_dbfs": self.preamble_dbfs,
        }
        return d


def _try_decode_burst(seg: np.ndarray, t0_s: float, verbose: bool = False) -> tuple[DsssFrame | None, dict]:
    """Try to decode one DSSS burst (segment of IQ at 20 MSPS)."""
    mf = fftconvolve(seg.astype(np.complex64), BARKER_T[::-1].astype(np.float32), mode="valid").astype(np.complex64)
    ns = len(mf)
    if ns < SYM * 220:
        return None, {"tried": 0}
    # choose best symbol timing phases by energy at symbol-rate samples
    base = np.arange(ns)
    phases = np.arange(0.0, float(SYM), 0.25)
    energies = np.zeros(len(phases), dtype=np.float64)
    for i, ph in enumerate(phases):
        pos = np.arange(ph, ns - 1, float(SYM))
        if len(pos) < 220:
            continue
        re = np.interp(pos, base, mf.real)
        im = np.interp(pos, base, mf.imag)
        energies[i] = float(np.mean(re * re + im * im))
    if energies.max() <= 0:
        return None, {"tried": 0}
    # keep the best few (local maxima) phases: top 4 spaced >= 1 sample apart
    order = np.argsort(energies)[::-1]
    best: list[float] = []
    for idx in order:
        ph = float(phases[idx])
        if all(min(abs(ph - b), SYM - abs(ph - b)) >= 1.0 for b in best):
            best.append(ph)
        if len(best) >= 4:
            break
    tried = 0
    for ph in best:
        pos = np.arange(ph, ns - 1, float(SYM))
        if len(pos) < 220:
            continue
        symbols = (np.interp(pos, base, mf.real) + 1j * np.interp(pos, base, mf.imag)).astype(np.complex128)
        for remove_dc in (False, True):
            sym = symbols - symbols.mean() if remove_dc else symbols
            sq = sym * sym
            for window in (4, 8, 16, 24):
                ang = 0.5 * np.unwrap(np.angle(np.convolve(sq, np.ones(window), mode="same")))
                proj = np.real(sym * np.exp(-1j * ang))
                diff = (proj[1:] * proj[:-1] < 0).astype(np.uint8)
                for inv in (0, 1):
                    tried += 1
                    bits = diff ^ inv
                    if len(bits) < 7 + 16 + 48 + 32:
                        continue
                    dec = descramble(bits)
                    for start in _sfd_positions(dec):
                        res = validate_frame_bits(dec, start)
                        if res is None:
                            continue
                        # timestamp: symbol index of SFD start; preamble starts 144 symbols earlier
                        sfd_sym = start + 7
                        frame_sym = sfd_sym - 144
                        t_frame = t0_s + (ph + SYM * frame_sym) / FS
                        p = (ph + SYM * (sfd_sym + 50)) / SYM
                        k = int(max(0, min(len(seg) - 1, p)))
                        seg_power = float(np.mean(np.abs(seg[max(0, k - 200):k + 200]) ** 2))
                        fr = DsssFrame(
                            t_capture_s=float(t_frame),
                            psdu=res["psdu"],
                            length_bytes=res["length_bytes"],
                            mpdu_bytes=res["mpdu_bytes"],
                            plcp_length_us=res["plcp_length_us"],
                            duration_us=192.0 + res["plcp_length_us"],
                            symbol_phase=ph,
                            carrier_window=window,
                            dc_removed=remove_dc,
                            inversion=inv,
                            sfd_bit_index=start,
                            preamble_dbfs=10 * math.log10(seg_power + 1e-30),
                        )
                        if verbose:
                            print(f"  [dsss] decoded frame len={fr.length_bytes} t={fr.t_capture_s:.4f}s "
                                  f"phase={ph} win={window} dc={remove_dc} inv={inv}", flush=True)
                        return fr, {"tried": tried}
    return None, {"tried": tried}


def find_bursts(x: np.ndarray, thresh_db: float = 8.0, win_us: float = 100.0,
                merge_gap_ms: float = 0.25, margin_ms: float = 1.5,
                max_burst_ms: float = 35.0) -> list[tuple[int, int]]:
    """Energy-burst finder on 20 MSPS IQ (used only to bound the DSSS search)."""
    win = max(20, int(round(win_us * 1e-6 * FS)))
    nw = len(x) // win
    if nw < 4:
        return []
    p = (x.real.astype(np.float64) ** 2 + x.imag.astype(np.float64) ** 2)
    env = 10.0 * np.log10(p[:nw * win].reshape(nw, win).mean(axis=1) + 1e-30)
    noise = float(np.percentile(env, 20))
    above = env > noise + thresh_db
    edges = np.flatnonzero(np.diff(np.concatenate(([0], above.astype(np.int8), [0]))))
    runs: list[list[int]] = []
    gap_w = max(1, int(round(merge_gap_ms * 1e-3 * FS / win)))
    for s, e in zip(edges[0::2], edges[1::2]):
        if runs and s - runs[-1][1] <= gap_w:
            runs[-1][1] = int(e)
        else:
            runs.append([int(s), int(e)])
    margin = int(round(margin_ms * 1e-3 * FS))
    max_len = int(round(max_burst_ms * 1e-3 * FS))
    out: list[tuple[int, int]] = []
    last_end = -1
    for s, e in runs:
        a = max(0, s * win - margin)
        b = min(len(x), e * win + margin)
        if b - a > max_len:
            b = a + max_len
        if a <= last_end:
            a = min(last_end + 1, b - 1)
        if b - a < 2000:
            continue
        out.append((a, b))
        last_end = b
    return out


def dsss_scan(x: np.ndarray, fs: float = FS, verbose: bool = False, max_frames: int | None = None) -> dict:
    """Detect/decode 802.11b 1 Mbit/s DSSS frames in complex IQ x."""
    x = np.asarray(x, dtype=np.complex64)
    if abs(fs - FS) > 1.0:
        frac = Fraction(FS / float(fs)).limit_denominator(10000)
        x = resample_poly(x, frac.numerator, frac.denominator).astype(np.complex64)
    t0 = time.time()
    bursts = find_bursts(x)
    frames: list[dict] = []
    candidates: list[dict] = []
    seen: set[tuple[bytes, int]] = set()
    for (a, b) in bursts:
        if max_frames is not None and len(frames) >= max_frames:
            break
        seg = x[a:b]
        fr, dbg = _try_decode_burst(seg, a / FS, verbose=verbose)
        cand = {"t_capture_s": a / FS, "burst_len_samples": int(b - a),
                "outcome": "fcs_ok" if fr is not None else "dsss_fail",
                "tried": dbg.get("tried", 0)}
        if fr is not None:
            key = (fr.psdu, int(round(fr.t_capture_s * FS)))
            if key in seen:
                cand["outcome"] = "duplicate"
            else:
                seen.add(key)
                frames.append(fr.as_dict())
                cand.update(outcome="fcs_ok", t_capture_s=fr.t_capture_s,
                            length_bytes=fr.length_bytes)
        candidates.append(cand)
    stats = {
        "n_samples": int(len(x)), "t_obs_s": len(x) / FS,
        "n_bursts": len(bursts),
        "n_fcs_ok": len(frames),
        "n_failed": sum(1 for c in candidates if c["outcome"] == "dsss_fail"),
    }
    stats["dsss_decode_ratio"] = stats["n_fcs_ok"] / max(len(bursts), 1)
    if verbose:
        print(f"[dsss] bursts={len(bursts)} frames={len(frames)} in {time.time()-t0:.1f}s", flush=True)
    return {"frames": frames, "candidates": candidates, "stats": stats}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", help="cf32 (or cs16) IQ recording")
    ap.add_argument("--fs", type=float, default=20e6)
    ap.add_argument("--dtype", choices=["cf32", "cs16"], default="cf32")
    ap.add_argument("--seconds", type=float, default=0.0)
    ap.add_argument("--max-frames", type=int, default=None)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    x = load_iq(args.file, args.dtype)
    if args.seconds > 0:
        x = x[: int(args.seconds * args.fs)]
    res = dsss_scan(x, fs=args.fs, verbose=args.verbose, max_frames=args.max_frames)
    if args.verbose:
        print("[dsss] stats:", res["stats"])
    for i, f in enumerate(res["frames"]):
        psdu = f["psdu"]
        fc = psdu[0] | (psdu[1] << 8)
        print(f"#{i} t={f['t_capture_s']:.4f}s 1Mbps len={f['length_bytes']} fc={fc:#06x} "
              f"{psdu.hex()[:96]}{'...' if len(psdu) > 48 else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
