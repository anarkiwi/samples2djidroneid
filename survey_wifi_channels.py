#!/usr/bin/env python3
"""Passive survey of standard 20 MHz Wi-Fi channels with the ANTSDR.

2.4 GHz: channels 1-13, centre = 2412 + 5*(ch-1) MHz
5 GHz:   20 MHz channels 36..165 (UNII-1/2/3), centre = 5000 + 5*ch MHz (149+ = 5000+5*ch)

For every channel a short cf32 snapshot is recorded (default 0.5 s, 15.36 MSPS,
gain 40 dB) and reduced to activity metrics:
  rms_dbfs         mean power over the snapshot
  peak_dbfs        max |I+jQ|
  max_win_dbfs     strongest 1 ms window RMS (catches beacons / bursts)
  activity_db      max_win_dbfs - 10th percentile window RMS (burstiness)
  frac_above       fraction of 1 ms windows above (10th percentile + 6 dB)
  events           number of contiguous bursts of 1 ms windows above that threshold
Channels are marked `active` relative to the band's noise baseline
(10th percentile of rms_dbfs across the band): rms > baseline + 6 dB or
(max_win > baseline + 12 dB and events >= 3). Requiring at least 3 bursts keeps
an isolated 1 ms glitch from flagging a quiet channel, while still catching a
quiet network that only sends periodic beacons (e.g. 5-10 bursts in 0.5 s).

Captures are deleted after analysis unless --keep is given; survey_results.json stays.
The same shared-SDR guard as scan_droneid_channels.py is used before every capture.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

import numpy as np

from scan_droneid_channels import (
    DEFAULT_NEIGHBOR,
    RECORDER,
    wait_for_idle,
)

import air_2g4_scan  # noqa: E402

# 20 MHz channel centre frequencies, MHz
CHANNELS_24 = [(ch, 2412.0 + 5.0 * (ch - 1)) for ch in range(1, 14)]
CHANNELS_5 = [
    (36, 5180.0), (40, 5200.0), (44, 5220.0), (48, 5240.0),
    (52, 5260.0), (56, 5280.0), (60, 5300.0), (64, 5320.0),
    (100, 5500.0), (104, 5520.0), (108, 5540.0), (112, 5560.0),
    (116, 5580.0), (120, 5600.0), (124, 5620.0), (128, 5640.0),
    (132, 5660.0), (136, 5680.0), (140, 5700.0), (144, 5720.0),
    (149, 5745.0), (153, 5765.0), (157, 5785.0), (161, 5805.0), (165, 5825.0),
]


def analyze_cf32(path: str, rate: float, window_s: float = 1e-3) -> dict:
    """Energy metrics of a cf32 snapshot (delegates to air_2g4_scan.energy_metrics)."""
    x = np.fromfile(path, dtype="<f4").astype(np.float32).view(np.complex64)
    if len(x) == 0:
        return {}
    e = air_2g4_scan.energy_metrics(x, rate, window_s)
    return {
        "samples": int(len(x)),
        "rms_dbfs": e["rms_dbfs"],
        "peak_dbfs": e["peak_dbfs"],
        "max_win_dbfs": e["max_1ms_dbfs"],
        "activity_db": e["activity_db"],
        "frac_above": e["frac_above_6db"],
        "events": e["burst_events"],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bands", default="2.4,5", help="comma-separated bands: 2.4, 5 (default both)")
    ap.add_argument("--channels", default="", help="explicit comma-separated Wi-Fi channel numbers (overrides --bands)")
    ap.add_argument("--uri", default="ip:192.168.1.11")
    ap.add_argument("--rate", type=float, default=15.36e6, choices=[15.36e6, 30.72e6])
    ap.add_argument("--seconds", type=float, default=0.5)
    ap.add_argument("--gain", type=float, default=40.0)
    ap.add_argument("--outdir", default="")
    ap.add_argument("--keep", action="store_true", help="keep per-channel cf32 files (otherwise delete after analysis)")
    ap.add_argument("--guard", dest="guard", action="store_true", default=True)
    ap.add_argument("--no-guard", dest="guard", action="store_false")
    ap.add_argument("--neighbor-root", default=DEFAULT_NEIGHBOR)
    ap.add_argument("--idle-gap", type=float, default=8.0)
    ap.add_argument("--guard-max-wait", type=float, default=30.0)
    args = ap.parse_args()

    if args.channels.strip():
        wanted = [int(x) for x in args.channels.split(",") if x.strip()]
        by_num = {ch: (ch, f) for ch, f in CHANNELS_24 + CHANNELS_5}
        channels = []
        for n in wanted:
            if n in by_num:
                ch, f = by_num[n]
                band = "2.4" if ch <= 14 else "5"
                channels.append((band, ch, f))
    else:
        channels = []
        for band in args.bands.split(","):
            band = band.strip()
            if band == "2.4":
                channels += [("2.4", ch, f) for ch, f in CHANNELS_24]
            elif band == "5":
                channels += [("5", ch, f) for ch, f in CHANNELS_5]

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    outdir = args.outdir or os.path.join(os.path.dirname(os.path.abspath(__file__)), "recordings", f"wifi_survey_{stamp}")
    os.makedirs(outdir, exist_ok=True)
    print(f"[survey] {len(channels)} channel(s), rate={args.rate/1e6:g} MSPS, {args.seconds} s/channel, gain={args.gain:g} dB")
    print(f"[survey] outdir={outdir}")

    results = []
    for band, ch, freq_mhz in channels:
        cf32 = os.path.join(outdir, f"wifi_{band}GHz_ch{ch:03d}_{freq_mhz:.0f}MHz.cf32")
        if args.guard:
            idle, why = wait_for_idle(args.neighbor_root, args.idle_gap, args.guard_max_wait)
            if not idle:
                print(f"[survey] {band:>3} GHz ch {ch:3d} ({freq_mhz:6.0f} MHz): SKIPPED - {why}", flush=True)
                results.append({"band": band, "channel": ch, "center_mhz": freq_mhz, "skipped": True, "reason": why})
                continue
        cmd = [
            sys.executable, RECORDER,
            "--uri", args.uri,
            "--center", str(int(round(freq_mhz * 1e6))),
            "--rate", str(args.rate),
            "--seconds", str(args.seconds),
            "--gain", str(args.gain),
            "--out", cf32,
        ]
        done = subprocess.run(cmd, capture_output=True, text=True)
        rec = {"band": band, "channel": ch, "center_mhz": freq_mhz}
        if done.returncode != 0 or not os.path.isfile(cf32):
            rec["ok"] = False
            rec["error"] = (done.stderr or done.stdout).strip()[-300:]
            print(f"[survey] {band:>3} GHz ch {ch:3d} ({freq_mhz:6.0f} MHz): CAPTURE FAILED", flush=True)
            results.append(rec)
            continue
        rec["ok"] = True
        rec.update(analyze_cf32(cf32, args.rate))
        if not args.keep:
            try:
                os.remove(cf32)
                meta = os.path.splitext(cf32)[0] + ".json"
                if os.path.isfile(meta):
                    os.remove(meta)
            except OSError:
                pass
        else:
            rec["file"] = cf32
        print(
            f"[survey] {band:>3} GHz ch {ch:3d} ({freq_mhz:6.0f} MHz): rms={rec['rms_dbfs']:6.1f} dBFS  "
            f"peak={rec['peak_dbfs']:6.1f}  max1ms={rec['max_win_dbfs']:6.1f}  activity={rec['activity_db']:4.1f} dB  "
            f"ev={rec['events']:3d}  frac={rec['frac_above']:.3f}",
            flush=True,
        )
        results.append(rec)

    # band-relative activity flags
    baselines = {}
    for band in sorted({r["band"] for r in results if r.get("ok")}):
        vals = sorted(r["rms_dbfs"] for r in results if r.get("ok") and r["band"] == band)
        if vals:
            baselines[band] = float(vals[max(0, int(0.1 * (len(vals) - 1)))])
    for r in results:
        if not r.get("ok"):
            r["active"] = False
            continue
        base = baselines.get(r["band"], r["rms_dbfs"])
        r["active"] = bool(
            r["rms_dbfs"] > base + 6.0
            or (r["max_win_dbfs"] > base + 12.0 and r.get("events", 0) >= 3)
        )

    summary = {
        "created_utc": stamp,
        "uri": args.uri,
        "rate_hz": args.rate,
        "seconds": args.seconds,
        "gain_db": args.gain,
        "baselines_rms_dbfs": baselines,
        "results": results,
    }
    summary_path = os.path.join(outdir, "survey_results.json")
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print("\n=== WI-FI CHANNEL SURVEY SUMMARY (20 MHz channels) ===")
    print(f"baselines (10th pct RMS): " + ", ".join(f"{b} GHz: {v:.1f} dBFS" for b, v in baselines.items()))
    print(f"{'band':>5} {'ch':>4} {'MHz':>7} {'rms dBFS':>9} {'peak':>7} {'max1ms':>8} {'act dB':>7} {'ev':>4} {'frac':>6}  status")
    for r in sorted(results, key=lambda x: (x["band"], x["channel"])):
        if r.get("skipped"):
            print(f"{r['band']:>5} {r['channel']:>4} {r['center_mhz']:>7.0f}  SKIPPED")
            continue
        if not r.get("ok"):
            print(f"{r['band']:>5} {r['channel']:>4} {r['center_mhz']:>7.0f}  FAILED")
            continue
        print(
            f"{r['band']:>5} {r['channel']:>4} {r['center_mhz']:>7.0f} {r['rms_dbfs']:>9.1f} {r['peak_dbfs']:>7.1f} "
            f"{r['max_win_dbfs']:>8.1f} {r['activity_db']:>7.1f} {r.get('events', 0):>4d} {r.get('frac_above', 0.0):>6.3f}  {'ACTIVE' if r['active'] else '-'}"
        )
    print(f"\nresults json: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
