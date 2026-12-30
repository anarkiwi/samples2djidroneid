#!/usr/bin/env python3
"""Labeled RF session capture for calibration (stage H) — passive, receive-only.

One session = a set of short snapshots under a known device state label, e.g.:
  all_off | drone_only | controller_only | drone_controller
Captures:
  * wide 2.4 GHz: 61.44 MSPS, 2 s, centre 2452 MHz (covers 2424..2480 MHz)
  * 20 MSPS snapshots centred 2472 MHz (ch13) and 2462 MHz (ch11), 0.8 s each
  * wide 5.8 GHz: 61.44 MSPS, 2 s, centre 5790 MHz (covers 5762..5818 MHz)
and computes quick metrics (energy, narrowband, wideband) into a JSON manifest.

Usage:
  python labeled_capture.py --label all_off
  python labeled_capture.py --label drone_controller --note "link active, motors off"
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from scipy import signal

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import air_2g4_scan as a24  # noqa: E402

RECORDER = HERE / "record_antsdr_cf32.py"


def load_cf32(path: Path, max_seconds: float | None = None, fs: float = 20e6) -> np.ndarray:
    x = np.fromfile(path, dtype="<f4").astype(np.float32).view(np.complex64)
    if max_seconds is not None:
        x = x[: int(fs * max_seconds)]
    return x


def spectrum_summary(x: np.ndarray, fs: float, fc_mhz: float, lo_mhz: int, hi_mhz: int) -> dict:
    """1-MHz-bin PSD summary: rms, noise base, bins above base+8 dB (freq: rel dB)."""
    n = len(x)
    rms = 10.0 * np.log10(float(np.mean(x.real.astype(np.float64) ** 2 + x.imag.astype(np.float64) ** 2)) + 1e-30)
    if n < 4096:
        return {"rms_dbfs": round(rms, 2)}
    seg = x[: min(n, int(fs * 2.0))]
    f, P = signal.welch(seg.astype(np.complex64), fs=fs, nperseg=8192, noverlap=4096, return_onesided=False, scaling="spectrum")
    f = np.fft.fftshift(f) + fc_mhz * 1e6
    P = np.fft.fftshift(P)
    d = 10.0 * np.log10(P + 1e-30)
    base = float(np.percentile(d, 25))
    bins = {}
    for m in range(lo_mhz, hi_mhz):
        mm = (f >= m * 1e6) & (f < (m + 1) * 1e6)
        if mm.any():
            bins[m] = round(float(10.0 * np.log10(P[mm].mean() + 1e-30) - base), 1)
    hot = {m: v for m, v in bins.items() if v >= 8.0}
    return {"rms_dbfs": round(rms, 2), "base_rel": 0.0, "hot_bins_1mhz_rel_db": hot}


def capture(cmd: list[str], out_path: Path, log: Path) -> bool:
    t0 = time.time()
    done = subprocess.run(cmd + ["--out", str(out_path)], capture_output=True, text=True)
    ok = done.returncode == 0 and out_path.exists()
    log.write_text((done.stdout or "") + "\n" + (done.stderr or ""), encoding="utf-8")
    print(f"  capture {out_path.name}: {'ok' if ok else 'FAILED'} ({time.time()-t0:.1f}s)", flush=True)
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--label", required=True, help="state label, e.g. all_off / drone_only / controller_only / drone_controller")
    ap.add_argument("--note", default="")
    ap.add_argument("--uri", default="ip:192.168.1.11")
    ap.add_argument("--gain", type=float, default=40.0)
    ap.add_argument("--root", default=str(HERE / "recordings"))
    ap.add_argument("--no-ble", action="store_true", help="skip BLE scan (default: run ble_scan_run)")
    args = ap.parse_args()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    outdir = Path(args.root) / f"labeled_{stamp}"
    outdir.mkdir(parents=True, exist_ok=True)
    lab = args.label
    rec = {"label": lab, "note": args.note, "generated_utc": stamp, "uri": args.uri,
           "gain_db": args.gain, "dir": str(outdir), "captures": {}, "metrics": {}}
    py = sys.executable

    def rc(center_mhz, rate, seconds, rf_bw, name):
        out = outdir / f"{lab}_{name}.cf32"
        ok = capture([py, str(RECORDER), "--uri", args.uri, "--center", str(int(center_mhz * 1e6)),
                      "--rate", str(rate), "--rf-bw", str(rf_bw), "--seconds", str(seconds),
                      "--gain", str(args.gain)], out, outdir / f"{lab}_{name}.log")
        rec["captures"][name] = {"file": out.name, "ok": ok, "center_mhz": center_mhz, "rate_hz": rate, "seconds": seconds}
        return out if ok else None

    print(f"[{lab}] session {stamp} -> {outdir}", flush=True)
    w24 = rc(2452.0, 61.44e6, 2.0, 56e6, "wide24")
    s13 = rc(2472.0, 20e6, 0.8, 20e6, "snap_ch13")
    s11 = rc(2462.0, 20e6, 0.8, 20e6, "snap_ch11")
    w58 = rc(5790.0, 61.44e6, 2.0, 56e6, "wide58")

    m = rec["metrics"]
    if w24:
        x = load_cf32(w24)
        m["wide24"] = spectrum_summary(x, 61.44e6, 2452.0, 2424, 2480)
        del x
    if s13:
        x = load_cf32(s13, max_seconds=0.8, fs=20e6)
        m["snap_ch13"] = {"energy": a24.energy_metrics(x, 20e6), "narrowband": a24.narrowband_metrics(x, 20e6, 2472.0),
                          "wideband": a24.wideband_metrics(x, 20e6, 2472.0)}
    if s11:
        x = load_cf32(s11, max_seconds=0.8, fs=20e6)
        m["snap_ch11"] = {"energy": a24.energy_metrics(x, 20e6), "narrowband": a24.narrowband_metrics(x, 20e6, 2462.0),
                          "wideband": a24.wideband_metrics(x, 20e6, 2462.0)}
    if w58:
        x = load_cf32(w58)
        m["wide58"] = spectrum_summary(x, 61.44e6, 5790.0, 5762, 5818)
        del x

    if not args.no_ble:
        ble_out = outdir / f"{lab}_ble.json"
        done = subprocess.run([py, str(HERE / "ble_scan_run.py"), "--uri", args.uri, "--seconds", "0.8",
                               "--out", str(ble_out), "--dir", str(outdir / "ble")], capture_output=True, text=True)
        (outdir / f"{lab}_ble.log").write_text((done.stdout or "") + "\n" + (done.stderr or ""), encoding="utf-8")
        try:
            b = json.loads(ble_out.read_text(encoding="utf-8"))
            rec["ble"] = {"remote_ids": len(b.get("remote_ids") or []),
                          "channels": [{"ch": c.get("channel_index"), "packets": len(c.get("packets") or []),
                                        "rms": c.get("rms_dbfs")} for c in b.get("channels") or []]}
        except Exception as exc:
            rec["ble"] = {"error": str(exc)}

    (outdir / f"{lab}.json").write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
    # summary
    print(f"[{lab}] summary:")
    if "wide24" in m:
        print("  wide24: rms %.1f hot=%s" % (m["wide24"]["rms_dbfs"], m["wide24"].get("hot_bins_1mhz_rel_db")))
    for k, ch in (("snap_ch13", 2472), ("snap_ch11", 2462)):
        if k in m:
            e = m[k]["energy"]; nb = m[k]["narrowband"]; wb = m[k]["wideband"]
            print("  %s: rms %.1f act %.1f | nb=%s | wb=%s" % (
                k, e.get("rms_dbfs", 0), e.get("activity_db", 0),
                [(s.get("center_mhz"), s.get("bw10_khz"), s.get("peak_rel_db")) for s in nb.get("signals", [])],
                (wb.get("signal") or {}).get("center_mhz") if wb.get("present") else None))
    if "wide58" in m:
        print("  wide58: rms %.1f hot=%s" % (m["wide58"]["rms_dbfs"], m["wide58"].get("hot_bins_1mhz_rel_db")))
    if "ble" in rec:
        print("  ble:", rec["ble"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
