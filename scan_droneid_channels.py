#!/usr/bin/env python3
"""Scan known DJI DroneID channels: capture with ANTSDR, then decode offline.

Channels (MHz):
  2.4 GHz: 2399.5, 2414.5, 2429.5, 2434.5, 2444.5, 2459.5, 2474.5
  5.8 GHz: 5721.5, 5731.5, 5741.5, 5756.5, 5761.5, 5771.5, 5786.5, 5801.5,
           5816.5, 5831.5

Capture and decoding are separated: first every channel is recorded (2 s each,
15.36 MSPS by default -> 122.88 MB per channel), then all recordings are decoded
offline in parallel, so the shared SDR is released as soon as possible.

SDR guard (default on): before every capture the script waits until
  * no iio_readdev / iio_attr process is running, and
  * no fresh *.raw / *.sigmf-data has appeared in the neighbouring project's
    directory (default ..\\cellscope-pluto) during the last --idle-gap seconds.
This protects a neighbouring session that shares the same ANTSDR.

Example:
  python scan_droneid_channels.py --skip 2429.5 --rate 15.36e6 --seconds 2
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
RECORDER = os.path.join(HERE, "record_antsdr_cf32.py")
RUNNER = os.path.join(HERE, "samples2djidroneid_win.py")
DEFAULT_NEIGHBOR = os.path.normpath(os.path.join(HERE, "..", "cellscope-pluto"))

BANDS = {
    "2.4": [2399.5, 2414.5, 2429.5, 2434.5, 2444.5, 2459.5, 2474.5],
    "5.8": [5721.5, 5731.5, 5741.5, 5756.5, 5761.5, 5771.5, 5786.5, 5801.5, 5816.5, 5831.5],
}


def count_iio_processes() -> int:
    cmd = "@(Get-Process iio_readdev,iio_attr -ErrorAction SilentlyContinue).Count"
    done = subprocess.run(
        ["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True
    )
    try:
        return int(done.stdout.strip().splitlines()[-1])
    except Exception:
        return 0


def latest_neighbor_raw_mtime(root: str) -> float:
    latest = 0.0
    if not root or not os.path.isdir(root):
        return latest
    for dirpath, dirnames, filenames in os.walk(root):
        for fn in filenames:
            low = fn.lower()
            if low.endswith(".raw") or low.endswith(".sigmf-data"):
                try:
                    latest = max(latest, os.path.getmtime(os.path.join(dirpath, fn)))
                except OSError:
                    pass
    return latest


def wait_for_idle(neighbor_root: str, idle_gap: float, max_wait: float) -> tuple[bool, str]:
    deadline = time.time() + max_wait
    while True:
        n_proc = count_iio_processes()
        age = time.time() - latest_neighbor_raw_mtime(neighbor_root)
        if n_proc == 0 and age >= idle_gap:
            return True, f"idle (neighbor last raw {age:.1f} s ago)"
        if time.time() >= deadline:
            return False, f"SDR busy (iio procs={n_proc}, neighbor raw age={age:.1f} s)"
        time.sleep(3)


def capture_channel(ch: float, out_cf32: str, args) -> dict:
    cmd = [
        sys.executable, RECORDER,
        "--uri", args.uri,
        "--center", str(int(round(ch * 1e6))),
        "--rate", str(args.rate),
        "--seconds", str(args.seconds),
        "--gain", str(args.gain),
        "--out", out_cf32,
    ]
    t0 = time.time()
    done = subprocess.run(cmd, capture_output=True, text=True)
    rec = {"ok": done.returncode == 0, "capture_s": round(time.time() - t0, 1)}
    meta_path = os.path.splitext(out_cf32)[0] + ".json"
    if done.returncode == 0 and os.path.isfile(meta_path):
        try:
            rec.update(json.load(open(meta_path, encoding="utf-8")))
        except Exception:
            pass
    if done.returncode != 0:
        rec["error"] = (done.stderr or done.stdout).strip()[-400:]
    return rec


def decode_channel(out_cf32: str, rate: float) -> dict:
    cmd = [sys.executable, RUNNER, "--samp-rate", str(rate), out_cf32]
    t0 = time.time()
    done = subprocess.run(cmd, capture_output=True)
    out = done.stdout.decode("utf-8", errors="replace")
    err = done.stderr.decode("utf-8", errors="replace")
    frames = []
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                frames.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return {
        "ok": done.returncode == 0,
        "returncode": done.returncode,
        "decode_s": round(time.time() - t0, 1),
        "frames": frames,
        "n_frames": len(frames),
        "empty": "no DroneID frames detected" in out,
        "stderr_tail": err.strip()[-300:] if done.returncode != 0 else "",
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bands", default="2.4,5.8", help="comma-separated bands to scan: 2.4, 5.8 (default both)")
    ap.add_argument("--channels", default="", help="explicit comma-separated channel list in MHz (overrides --bands)")
    ap.add_argument("--skip", default="", help="comma-separated channels (MHz) to skip, e.g. 2429.5")
    ap.add_argument("--uri", default="ip:192.168.1.11")
    ap.add_argument("--rate", type=float, default=15.36e6, choices=[15.36e6, 30.72e6])
    ap.add_argument("--seconds", type=float, default=2.0)
    ap.add_argument("--gain", type=float, default=40.0)
    ap.add_argument("--outdir", default="")
    ap.add_argument("--workers", type=int, default=2, help="parallel offline decoders (default 2)")
    ap.add_argument("--guard", dest="guard", action="store_true", default=True)
    ap.add_argument("--no-guard", dest="guard", action="store_false")
    ap.add_argument("--neighbor-root", default=DEFAULT_NEIGHBOR)
    ap.add_argument("--idle-gap", type=float, default=8.0, help="seconds of neighbour silence required before capture")
    ap.add_argument("--guard-max-wait", type=float, default=30.0)
    args = ap.parse_args()

    if args.channels.strip():
        channels = [float(x) for x in args.channels.split(",") if x.strip()]
    else:
        channels = []
        for band in args.bands.split(","):
            channels.extend(BANDS[band.strip()])
    skip = {float(x) for x in args.skip.split(",") if x.strip()}
    channels = [c for c in channels if c not in skip]

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    outdir = args.outdir or os.path.join(HERE, "recordings", f"scan_{stamp}")
    os.makedirs(outdir, exist_ok=True)
    print(f"[scan] channels MHz: {', '.join(f'{c:g}' for c in channels)}")
    print(f"[scan] rate={args.rate/1e6:g} MSPS, {args.seconds} s/channel, outdir={outdir}")

    records = []
    for ch in channels:
        out_cf32 = os.path.join(outdir, f"ch_{ch:07.1f}MHz.cf32")
        if args.guard:
            idle, why = wait_for_idle(args.neighbor_root, args.idle_gap, args.guard_max_wait)
            if not idle:
                print(f"[scan] {ch:7.1f} MHz: SKIPPED - {why}", flush=True)
                records.append({"channel_mhz": ch, "skipped": True, "reason": why})
                continue
        print(f"[scan] {ch:7.1f} MHz: capturing... ({why if args.guard else 'guard off'})", flush=True)
        rec = capture_channel(ch, out_cf32, args)
        rec.update({"channel_mhz": ch, "file": out_cf32})
        if rec.get("ok"):
            print(
                f"[scan] {ch:7.1f} MHz: captured {rec.get('samples', '?')} samples, "
                f"rms={rec.get('rms_dbfs', float('nan')):.1f} dBFS, peak={rec.get('peak_dbfs', float('nan')):.1f} dBFS, "
                f"{rec['capture_s']} s",
                flush=True,
            )
        else:
            print(f"[scan] {ch:7.1f} MHz: CAPTURE FAILED: {rec.get('error', '')}", flush=True)
        records.append(rec)

    to_decode = [r for r in records if r.get("ok")]
    print(f"[scan] decoding {len(to_decode)} recording(s) offline with {args.workers} worker(s)...", flush=True)
    results_by_ch = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(decode_channel, r["file"], args.rate): r for r in to_decode}
        for fut in concurrent.futures.as_completed(futs):
            r = futs[fut]
            res = fut.result()
            r["decode"] = res
            results_by_ch[r["channel_mhz"]] = (r, res)
            if res["n_frames"]:
                serials = sorted({f.get("serial_no", "?") for f in res["frames"]})
                print(
                    f"[scan] {r['channel_mhz']:7.1f} MHz: ** {res['n_frames']} DroneID frame(s)**, "
                    f"serial(s)={serials}, decode {res['decode_s']} s",
                    flush=True,
                )
            else:
                print(
                    f"[scan] {r['channel_mhz']:7.1f} MHz: no DroneID frames "
                    f"({'ok' if res['empty'] else 'ERROR rc=' + str(res['returncode'])}, {res['decode_s']} s)",
                    flush=True,
                )

    summary = {
        "created_utc": stamp,
        "uri": args.uri,
        "rate_hz": args.rate,
        "seconds": args.seconds,
        "gain_db": args.gain,
        "outdir": outdir,
        "results": records,
    }
    summary_path = os.path.join(outdir, "scan_results.json")
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print("\n=== SCAN SUMMARY ===")
    print(f"{'MHz':>8}  {'capture':>18}  {'rms dBFS':>9}  {'frames':>6}  serials / note")
    for r in records:
        ch = r["channel_mhz"]
        if r.get("skipped"):
            print(f"{ch:8.1f}  {'SKIPPED':>18}  {'-':>9}  {'-':>6}  {r.get('reason', '')}")
            continue
        if not r.get("ok"):
            print(f"{ch:8.1f}  {'FAILED':>18}  {'-':>9}  {'-':>6}  {r.get('error', '')[:80]}")
            continue
        res = r.get("decode", {})
        serials = ",".join(sorted({f.get("serial_no", "?") for f in res.get("frames", [])}))
        note = serials if serials else ("no DroneID frames" if res.get("empty") else f"decode error rc={res.get('returncode')}")
        rms = r.get("rms_dbfs")
        rms_s = f"{rms:9.1f}" if isinstance(rms, (int, float)) else f"{'-':>9}"
        print(f"{ch:8.1f}  {'ok':>18}  {rms_s}  {res.get('n_frames', 0):6d}  {note}")
    print(f"\nresults json: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
