#!/usr/bin/env python3
"""Quick passive BLE advertising scan using the host adapter (bleak, passive mode).

This is a stop-gap diagnostic for BLE Remote ID (ASTM F3411 AD type 0x16,
Service Data UUID 0xFFFA / app code 0x0D) until the SDR-based BLE decoder
(ble_remoteid.py, stage B) is implemented.  Passive scanning only: no scan
requests, no connections, no writes.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import remoteid  # noqa: E402

RID_UUID = "0000fffa-0000-1000-8000-00805f9b34fb"
RID_SHORT = "fffa"


def _hex(b: bytes | bytearray | None) -> str:
    return bytes(b).hex() if b else ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=8.0)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    try:
        from bleak import BleakScanner
    except Exception as exc:  # pragma: no cover
        print(f"bleak import failed: {exc}")
        return 2

    devices: dict[str, dict] = {}

    def cb(device, adv) -> None:
        addr = device.address
        e = devices.setdefault(addr, {
            "address": addr, "name": device.name or adv.local_name or "",
            "rssi": None, "count": 0, "local_name": adv.local_name or "",
            "service_uuids": [], "service_data": {}, "manufacturer_data": {},
            "tx_power": adv.tx_power, "remote_id": [], "first_t": time.time(),
        })
        e["count"] += 1
        if adv.rssi is not None:
            e["rssi"] = max(adv.rssi, e["rssi"]) if e["rssi"] is not None else adv.rssi
            e["rssi_last"] = adv.rssi
        if adv.local_name:
            e["local_name"] = adv.local_name
        for u in (adv.service_uuids or []):
            if u not in e["service_uuids"]:
                e["service_uuids"].append(u)
        for u, data in (adv.service_data or {}).items():
            e["service_data"][u] = _hex(data)
            ul = str(u).lower()
            if RID_UUID in ul or ul.startswith("0000fffa") or ul == RID_SHORT:
                # Service Data payload for 0xFFFA: [app_code 0x0D][counter][pack...]
                rid = remoteid.from_ble_service_data_bytes(bytes(data))
                rid["uuid"] = str(u)
                rid["ts"] = time.time()
                e["remote_id"].append(rid)
        for k, v in (adv.manufacturer_data or {}).items():
            e["manufacturer_data"][str(k)] = _hex(v)

    async def run() -> None:
        scanner = BleakScanner(detection_callback=cb, scanning_mode="passive")
        await scanner.start()
        try:
            await asyncio.sleep(args.seconds)
        finally:
            await scanner.stop()

    print(f"passive BLE scan for {args.seconds:g} s ...", flush=True)
    asyncio.run(run())
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    items = []
    for e in devices.values():
        for k in ("first_t",):
            e.pop(k, None)
        items.append(e)
    items.sort(key=lambda x: (x.get("rssi") is None, -(x.get("rssi") or -999)))
    out_path = Path(args.out) if args.out else HERE / "out" / f"ble_host_scan_{now}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"generated_utc": now, "seconds": args.seconds, "devices": items}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"devices={len(items)} -> {out_path}")
    for e in items:
        rid = " REMOTE_ID!" if e["remote_id"] else ""
        print(f"  {e['address']:20s} rssi={e.get('rssi')} n={e['count']:2d} name={e['local_name']!r} svc={e['service_uuids']} sd={e['service_data']} mfg={e['manufacturer_data']}{rid}")
        for r in e["remote_id"]:
            print("      RID:", {k: r.get(k) for k in ("valid", "errors", "app_code", "counter", "basic_id", "lat", "lon", "alt_m", "status", "operator_lat", "operator_lon")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
