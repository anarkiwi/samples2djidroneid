#!/usr/bin/env python3
"""BLE Remote ID scan on the ANTSDR: channels 37/38/39 at 4 MSPS, receive-only.

Captures one short snapshot per BLE advertising channel (2402/2426/2480 MHz),
demodulates legacy BLE advertising packets (GFSK, AA 0x8E89BED6, CRC24,
dewhitening) and extracts ASTM F3411 Remote ID from Service Data UUID 0xFFFA.

Output: out/identifiers_ble.json (merged remote_ids + per-channel packets).
Only passive reception: no BLE connections, no scan requests, nothing transmitted.
Blind spot: BLE 5 extended advertising (ADV_EXT_IND/AUX) is not decoded.

Example:
  python ble_scan_run.py --seconds 0.8
  python ble_scan_run.py --analyze-only --dir recordings/ble_20261229T120000Z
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

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import ble_remoteid  # noqa: E402

RECORDER = HERE / "record_antsdr_cf32.py"
BLE_CHANNELS = {37: 2402.0, 38: 2426.0, 39: 2480.0}


def merge_remote_ids(per_channel: list[dict]) -> list[dict]:
    merged: dict[tuple, dict] = {}
    for ch_res in per_channel:
        ch = ch_res["channel_index"]
        for r in ch_res.get("remote_ids", []):
            key = (r.get("adv_a") or "", r.get("source") or "ble_remoteid")
            e = merged.get(key)
            if e is None:
                e = dict(r)
                e["channels"] = sorted({ch} | set(r.get("channels") or []))
                e["times_s"] = list(r.get("times_s") or [])[:50]
                merged[key] = e
            else:
                e["count"] = e.get("count", 0) + r.get("count", 0)
                e["valid_packs"] = e.get("valid_packs", 0) + r.get("valid_packs", 0)
                e["invalid_packs"] = e.get("invalid_packs", 0) + r.get("invalid_packs", 0)
                e["channels"] = sorted(set(e.get("channels") or []) | {ch} | set(r.get("channels") or []))
                e["times_s"] = (e.get("times_s") or []) + list(r.get("times_s") or [])
                e["times_s"] = e["times_s"][:50]
                for err in r.get("errors") or []:
                    if err not in e.setdefault("errors", []):
                        e["errors"].append(err)
                for k in ("basic_id", "id_type", "ua_type", "lat", "lon", "alt_m", "height_agl_m",
                          "speed_ms", "status", "operator_lat", "operator_lon", "operator_id", "description"):
                    if r.get(k) is not None:
                        e[k] = r.get(k)
                if r.get("last_counter") is not None:
                    e["last_counter"] = r.get("last_counter")
    out = []
    for e in merged.values():
        e["valid"] = bool(e.get("valid_packs", 0) > 0)
        e["repeatable"] = bool(e.get("valid_packs", 0) >= 2)
        out.append(e)
    out.sort(key=lambda r: (-(r.get("valid_packs") or 0), r.get("adv_a") or "", r.get("basic_id") or ""))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uri", default="ip:192.168.1.11")
    ap.add_argument("--channels", default="37,38,39", help="BLE advertising channel indices (37,38,39)")
    ap.add_argument("--seconds", type=float, default=0.8, help="capture seconds per channel")
    ap.add_argument("--fs", type=float, default=4e6, help="sample rate Hz (4 MSPS default)")
    ap.add_argument("--gain", type=float, default=40.0)
    ap.add_argument("--out", default=str(HERE / "out" / "identifiers_ble.json"))
    ap.add_argument("--dir", default="", help="capture directory (default recordings/ble_<UTC>)")
    ap.add_argument("--analyze-only", action="store_true", help="do not touch the SDR, analyze cf32 files in --dir")
    args = ap.parse_args()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    outdir = Path(args.dir) if args.dir else (HERE / "recordings" / f"ble_{stamp}")
    outdir.mkdir(parents=True, exist_ok=True)
    wanted = [int(c) for c in args.channels.split(",") if c.strip()]
    per_channel: list[dict] = []
    any_capture = False
    for ch in wanted:
        if ch not in BLE_CHANNELS:
            print(f"[ble] skip unknown channel index {ch}")
            continue
        freq = BLE_CHANNELS[ch]
        cf32 = outdir / f"ble_ch{ch:02d}_{int(freq)}MHz.cf32"
        if not args.analyze_only:
            cmd = [
                sys.executable, str(RECORDER),
                "--uri", args.uri, "--center", str(int(freq * 1e6)),
                "--rate", str(args.fs), "--rf-bw", str(min(args.fs, 20e6)),
                "--seconds", str(args.seconds), "--gain", str(args.gain),
                "--out", str(cf32),
            ]
            print(f"[ble] ch{ch} ({freq:.0f} MHz): capturing {args.seconds} s @ {args.fs/1e6:g} MSPS...", flush=True)
            t0 = time.time()
            done = subprocess.run(cmd, capture_output=True, text=True)
            if done.returncode != 0 or not cf32.exists():
                print(f"[ble] ch{ch}: capture FAILED rc={done.returncode}: {(done.stderr or done.stdout or '')[-300:]}")
                per_channel.append({"channel_index": ch, "center_mhz": freq, "ok": False,
                                    "error": (done.stderr or done.stdout or "")[-300:], "packets": [], "remote_ids": []})
                continue
            any_capture = True
            print(f"[ble] ch{ch}: captured {cf32.stat().st_size} bytes in {time.time()-t0:.1f}s", flush=True)
        if not cf32.exists():
            print(f"[ble] ch{ch}: missing {cf32}")
            per_channel.append({"channel_index": ch, "center_mhz": freq, "ok": False, "error": "missing file",
                                "packets": [], "remote_ids": []})
            continue
        x = np.fromfile(cf32, dtype="<f4").astype(np.float32).view(np.complex64)
        r = ble_remoteid.ble_scan(x, fs=args.fs, channel_index=ch)
        pk = r["packets"]
        rms = 10.0 * np.log10(float(np.mean(x.real.astype(np.float64) ** 2 + x.imag.astype(np.float64) ** 2)) + 1e-30) if len(x) else None
        rec = {
            "channel_index": ch, "center_mhz": freq, "ok": True, "file": cf32.name,
            "n_samples": int(len(x)), "rms_dbfs": round(float(rms), 2) if rms is not None else None,
            "stats": r["stats"], "packets": pk, "remote_ids": r["remote_ids"],
        }
        per_channel.append(rec)
        print(f"[ble] ch{ch} ({freq:.0f} MHz): rms={rec['rms_dbfs']} dBFS packets={len(pk)} remote_ids={len(r['remote_ids'])}")
        for p in pk:
            print(f"       t={p['t_s']:.4f}s {p['pdu_type_name']} AdvA={p.get('adv_a')} len={p['length']} "
                  f"crc_ok={p['crc_ok']} ad={[(a['type_name'], a['data_hex']) for a in p.get('ad', [])]}")
            if p.get("remote_id"):
                rid = p["remote_id"]
                print(f"       REMOTE_ID valid={rid.get('valid')} basic_id={rid.get('basic_id')} "
                      f"lat={rid.get('lat')} lon={rid.get('lon')} alt={rid.get('alt_m')} errors={rid.get('errors')}")

    merged = merge_remote_ids(per_channel)
    doc = {
        "tool": "ble_scan_run / ble_remoteid (passive BLE legacy advertising)",
        "generated_utc": stamp, "uri": args.uri, "fs_hz": args.fs, "seconds": args.seconds,
        "gain_db": args.gain, "capture_dir": str(outdir), "captured": any_capture,
        "channels": per_channel, "remote_ids": merged,
        "caveats": [ble_remoteid.CAVEAT_EXTENDED, "unauthenticated"],
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out_path)
    print(f"[ble] remote_ids={len(merged)} -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
