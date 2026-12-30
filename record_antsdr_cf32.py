#!/usr/bin/env python3
"""Record cf32 I/Q from the ANTSDR (AD9364) for samples2djidroneid.

Uses libiio's iio_attr.exe / iio_readdev.exe (same toolchain as cellscope-pluto):
  * configures the AD9361/AD9364 RX path (manual gain, chosen LO / sample rate / RF BW)
  * captures interleaved int16 samples with iio_readdev
  * converts them to interleaved float32 (cf32) expected by samples2djidroneid

DroneID frames are ~10 MHz wide OFDM bursts in 2.4 GHz (often around 2.4295 GHz,
also seen elsewhere in the band) and in 5 GHz on some drones. 30.72 MSPS gives
~61 MB of complex bandwidth at 30.72 MSPS, file size 245.76 MB/s.

WARNING: this script reconfigures the ANTSDR (LO, sample rate, RF bandwidth, gain).
Do not run it while another session is using the same SDR - coordinate first.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

DEFAULT_IIO_DIR = Path(os.environ.get("IIO_DIR", r"D:\research\tools\libiio\Windows-VS-2022-x64"))
SAMPLE_RATES = (4e6, 15.36e6, 20e6, 30.72e6, 61.44e6)


def iio_attr(iio_dir: Path, uri: str, channel: str, name: str, value: str | None = None) -> str:
    argv = [str(iio_dir / "iio_attr.exe"), "-u", uri, "-c", "ad9361-phy", channel, name]
    if value is not None:
        argv.append(value)
    done = subprocess.run(argv, capture_output=True, text=True, timeout=20)
    return (done.stdout + done.stderr).strip()


def configure(iio_dir: Path, uri: str, centre_hz: float, rate_hz: float, gain_db: float, rf_bw_hz: float) -> dict:
    iio_attr(iio_dir, uri, "altvoltage0", "frequency", str(int(centre_hz)))
    iio_attr(iio_dir, uri, "voltage0", "rf_port_select", "A_BALANCED")
    iio_attr(iio_dir, uri, "voltage0", "sampling_frequency", str(int(rate_hz)))
    iio_attr(iio_dir, uri, "voltage0", "rf_bandwidth", str(int(rf_bw_hz)))
    iio_attr(iio_dir, uri, "voltage0", "gain_control_mode", "manual")
    iio_attr(iio_dir, uri, "voltage0", "hardwaregain", f"{gain_db:g}")
    return {
        "lo": iio_attr(iio_dir, uri, "altvoltage0", "frequency"),
        "rate": iio_attr(iio_dir, uri, "voltage0", "sampling_frequency"),
        "bw": iio_attr(iio_dir, uri, "voltage0", "rf_bandwidth"),
        "gain": iio_attr(iio_dir, uri, "voltage0", "hardwaregain"),
        "mode": iio_attr(iio_dir, uri, "voltage0", "gain_control_mode"),
    }


def capture(iio_dir: Path, uri: str, nsamples: int, raw_path: Path, timeout_ms: int = 15000) -> None:
    argv = [
        str(iio_dir / "iio_readdev.exe"), "-u", uri, "-T", str(timeout_ms), "-b", "262144",
        "-s", str(nsamples), "cf-ad9361-lpc", "voltage0", "voltage1",
    ]
    with raw_path.open("wb") as out:
        done = subprocess.run(argv, stdout=out, stderr=subprocess.PIPE, timeout=30 + nsamples // 200_000, text=True)
    if done.stderr.strip():
        sys.stderr.write(f"iio_readdev: {done.stderr.strip()}\n")


def convert_cs16_to_cf32(raw_path: Path, cf32_path: Path, chunk_bytes: int = 16 << 20) -> tuple[int, float, float]:
    """Stream-convert interleaved int16 I/Q to interleaved float32; return (samples, rms, peak)."""
    nsamples = 0
    sum_sq = 0.0
    peak = 0.0
    with raw_path.open("rb") as fin, cf32_path.open("wb") as fout:
        while True:
            buf = fin.read(chunk_bytes)
            if not buf:
                break
            if len(buf) % 4:
                buf = buf[: len(buf) - (len(buf) % 4)]
            x = np.frombuffer(buf, dtype="<i2").astype(np.float32) / 32768.0
            fout.write(x.astype("<f4").tobytes())
            nsamples += len(x) // 2
            sum_sq += float(np.dot(x, x))
            peak = max(peak, float(np.max(np.abs(x))))
    rms = (sum_sq / (2 * nsamples)) ** 0.5 if nsamples else 0.0
    return nsamples, rms, peak


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uri", default="ip:192.168.1.11", help="libiio URI (default: %(default)s)")
    ap.add_argument("--center", type=float, default=2429.5e6, help="LO centre frequency in Hz (default: 2.4295 GHz)")
    ap.add_argument("--rate", type=float, default=30.72e6, choices=SAMPLE_RATES, help="sample rate (4e6 BLE, 15.36e6, 20e6, 30.72e6 or 61.44e6)")
    ap.add_argument("--seconds", type=float, default=2.0, help="capture duration (default: 2 s)")
    ap.add_argument("--gain", type=float, default=40.0, help="manual RX gain dB (default: 40)")
    ap.add_argument("--rf-bw", type=float, default=40e6, help="RF bandwidth Hz (default: 40 MHz for a 30.72 MSPS rate)")
    ap.add_argument("--out", type=Path, default=None, help="output cf32 file (default: recordings/droneid_<freq>_<rate>_<utc>.cf32)")
    ap.add_argument("--keep-cs16", action="store_true", help="also keep the raw int16 capture")
    ap.add_argument("--iio-dir", type=Path, default=DEFAULT_IIO_DIR)
    args = ap.parse_args()

    if args.rate <= 20e6 and args.rf_bw > 20e6:
        args.rf_bw = 20e6
    if args.rate == 30.72e6 and args.rf_bw > 30.72e6:
        args.rf_bw = 30.72e6
    if args.rate >= 60e6 and args.rf_bw > 56e6:
        args.rf_bw = 56e6

    nsamples = int(round(args.rate * args.seconds))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if args.out is None:
        out_dir = Path(__file__).resolve().parent / "recordings"
        out_dir.mkdir(exist_ok=True)
        args.out = out_dir / f"droneid_{args.center/1e6:.3f}MHz_{args.rate/1e6:g}MSPS_{stamp}.cf32"
    args.out.parent.mkdir(parents=True, exist_ok=True)

    print(f"[cfg] uri={args.uri} center={args.center/1e6:.4f} MHz rate={args.rate/1e6:g} MSPS gain={args.gain:g} dB rf_bw={args.rf_bw/1e6:g} MHz")
    readback = configure(args.iio_dir, args.uri, args.center, args.rate, args.gain, args.rf_bw)
    print("[cfg] readback:", json.dumps(readback, ensure_ascii=False))

    raw_path = Path(tempfile.gettempdir()) / f"antsdr_{stamp}_{os.getpid()}.cs16"
    t0 = time.time()
    print(f"[cap] {nsamples} complex samples ({nsamples/args.rate:.2f} s) -> {raw_path}")
    try:
        capture(args.iio_dir, args.uri, nsamples, raw_path)
        got = raw_path.stat().st_size
        expected = nsamples * 4
        if got != expected:
            print(f"[warn] iio_readdev returned {got} bytes, expected {expected}", file=sys.stderr)
        nsamples_got, rms, peak = convert_cs16_to_cf32(raw_path, args.out)
    finally:
        if not args.keep_cs16 and raw_path.exists():
            raw_path.unlink()
        elif args.keep_cs16 and raw_path.exists():
            raw_path.replace(args.out.with_suffix(".cs16"))
    dt = time.time() - t0
    meta = {
        "format": "cf32_le interleaved I/Q",
        "uri": args.uri,
        "center_hz": args.center,
        "sample_rate_hz": args.rate,
        "gain_db": args.gain,
        "rf_bandwidth_hz": args.rf_bw,
        "samples": nsamples_got,
        "duration_s": nsamples_got / args.rate,
        "rms_dbfs": 20 * np.log10(rms + 1e-12),
        "peak_dbfs": 20 * np.log10(peak + 1e-12),
        "captured_utc": stamp,
    }
    args.out.with_suffix(".json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"[ok] {args.out} samples={nsamples_got} ({nsamples_got/args.rate:.3f} s) rms={meta['rms_dbfs']:.1f} dBFS peak={meta['peak_dbfs']:.1f} dBFS in {dt:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
