#!/usr/bin/env python3
"""Self-test for the Windows samples2djidroneid pipeline.

Uses the public RUB-SysSec/DroneSecurity sample `samples/mini2_sm` (DJI Mini 2,
recorded at 50 MSPS, cf32, DroneID signal ~9.619 MHz above the tuning centre) as
a real DroneID signal source:

  1. downloads the sample into tests/data/ (5.8 MB, cached)
  2. mixes the DroneID signal to 0 Hz and resamples 50 -> 30.72 (or 15.36) MSPS
  3. runs samples2djidroneid_win.py and checks the decoded payload

Expected: 10 decoded frames, serial number "SysSecWasHere ",
app position 51.447176 N, 7.266528 E (same as the DroneSecurity reference receiver).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile

import numpy as np
from scipy import signal

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE_URL = "https://raw.githubusercontent.com/RUB-SysSec/DroneSecurity/public_squash/samples/mini2_sm"
SAMPLE_FS = 50e6
MINI2_CFO_HZ = 9619140.625  # estimate_offset() from DroneSecurity for samples/mini2_sm
EXPECTED_SERIAL = "SysSecWasHere "
EXPECTED_APP_LAT = 51.447176178716916
EXPECTED_APP_LON = 7.266528392911369
RATES = {
    15.36e6: (192, 625),
    30.72e6: (384, 625),
}


def ensure_sample() -> str:
    path = os.path.join(HERE, "tests", "data", "mini2_sm")
    if not os.path.isfile(path) or os.path.getsize(path) != 5820000:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        print(f"[selftest] downloading {SAMPLE_URL}", file=sys.stderr)
        subprocess.run(["curl.exe", "-sSL", "--retry", "3", "-o", path, SAMPLE_URL], check=True)
    return path


def make_test_iq(sample_path: str, sample_rate: float, out_path: str) -> int:
    raw = np.fromfile(sample_path, dtype="<f4").astype(np.float32).view(np.complex64)
    n = np.arange(len(raw), dtype=np.float64)
    shifted = raw * np.exp(-2j * np.pi * MINI2_CFO_HZ * n / SAMPLE_FS)
    up, down = RATES[sample_rate]
    resampled = signal.resample_poly(shifted.astype(np.complex128), up, down).astype(np.complex64)
    interleaved = np.empty(len(resampled) * 2, dtype="<f4")
    interleaved[0::2] = resampled.real
    interleaved[1::2] = resampled.imag
    interleaved.tofile(out_path)
    return len(resampled)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--samp-rate", type=float, default=30.72e6, choices=sorted(RATES))
    ap.add_argument("--keep-dir", default=None, help="keep generated test cf32 in this directory")
    args = ap.parse_args()

    sample_path = ensure_sample()
    if args.keep_dir:
        os.makedirs(args.keep_dir, exist_ok=True)
        test_iq = os.path.join(args.keep_dir, f"mini2_sm_{args.samp_rate/1e6:g}msps.cf32")
        n = make_test_iq(sample_path, args.samp_rate, test_iq)
        cleanup = None
    else:
        cleanup = tempfile.TemporaryDirectory()
        test_iq = os.path.join(cleanup.name, f"mini2_sm_{args.samp_rate/1e6:g}msps.cf32")
        n = make_test_iq(sample_path, args.samp_rate, test_iq)
    print(f"[selftest] {test_iq}: {n} complex samples at {args.samp_rate/1e6:g} MSPS ({n/args.samp_rate*1e3:.2f} ms)")

    try:
        runner = os.path.join(HERE, "samples2djidroneid_win.py")
        proc = subprocess.run(
            [sys.executable, runner, "--samp-rate", str(args.samp_rate), test_iq],
            capture_output=True,
        )
        out = proc.stdout.decode("utf-8", errors="replace")
        err = proc.stderr.decode("utf-8", errors="replace")
        if proc.returncode != 0:
            sys.stderr.write(err)
            print("[selftest] FAIL: decoder exited with code", proc.returncode)
            return 1
        frames = [json.loads(line) for line in out.splitlines() if line.strip().startswith("{")]
        if not frames:
            print(err)
            print("[selftest] FAIL: no frames decoded")
            return 1
        f0 = frames[0]
        ok = (
            len(frames) >= 1
            and f0.get("serial_no") == EXPECTED_SERIAL
            and abs(f0.get("phone_app_latitude", 0) - EXPECTED_APP_LAT) < 1e-5
            and abs(f0.get("phone_app_longitude", 0) - EXPECTED_APP_LON) < 1e-5
        )
        print(
            f"[selftest] decoded {len(frames)} frame(s); serial={f0.get('serial_no')!r} "
            f"seq={f0.get('seqno')} app=({f0.get('phone_app_latitude'):.6f}, {f0.get('phone_app_longitude'):.6f})"
        )
        print("[selftest] PASS" if ok else "[selftest] FAIL: payload mismatch")
        return 0 if ok else 1
    finally:
        if cleanup is not None:
            cleanup.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
