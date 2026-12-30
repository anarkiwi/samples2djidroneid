#!/usr/bin/env python3
"""Passive BLE legacy-advertising receiver for Remote ID (ASTM F3411) on SDR I/Q.

Target: ANTSDR snapshots at 4 MSPS on BLE advertising channels 37/38/39
(2402/2426/2480 MHz).  Receive-only: no connections, no scan requests, no TX.

Implemented (BLE 4.x legacy advertising, 1 Mbit/s GFSK, BT=0.5):
  * GFSK quadrature discriminator + 4-phase symbol sampling;
  * Access Address 0x8E89BED6 search (tolerant to a few bit errors);
  * dewhitening (LFSR x^7 + x^4 + 1, seed 0x40 | channel_index);
  * CRC24 (poly 0x00065B, init 0x555555) check, bit-exact with the
    BTLE reference (JiaoXianjun/BTLE) test vector;
  * PDU header decode (ADV_IND, ADV_DIRECT_IND, ADV_NONCONN_IND, SCAN_REQ,
    ADV_SCAN_RSP, CONNECT_IND, ADV_SCAN_IND);
  * AD structures; Service Data AD type 0x16 with UUID 0xFFFA (bytes FA FF)
    and app code 0x0D -> remoteid.from_ble_service_data_bytes().

Blind spot: BLE 5 extended advertising (ADV_EXT_IND / AUX_* PDUs) is NOT
decoded; such packets are counted and reported with caveat
``ble_extended_not_decoded``.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import remoteid  # noqa: E402

# ---------------------------------------------------------------------------
AA_ADV_BYTES = bytes.fromhex("d6be898e")  # 0x8E89BED6, LSB-first on air
AA_ADV_BITS = np.unpackbits(np.frombuffer(AA_ADV_BYTES, dtype=np.uint8), bitorder="little").astype(np.int8)
PREAMBLE_BITS = np.unpackbits(np.frombuffer(b"\xaa", dtype=np.uint8), bitorder="little").astype(np.int8)

ADV_CHANNELS = {37: 2402.0, 38: 2426.0, 39: 2480.0}

PDU_TYPES = {
    0: "ADV_IND", 1: "ADV_DIRECT_IND", 2: "ADV_NONCONN_IND", 3: "SCAN_REQ",
    4: "ADV_SCAN_RSP", 5: "CONNECT_IND", 6: "ADV_SCAN_IND", 7: "ADV_EXT_IND",
}

AD_TYPES = {
    0x01: "flags", 0x02: "incomplete_16b_uuids", 0x03: "complete_16b_uuids",
    0x08: "short_local_name", 0x09: "complete_local_name", 0x0A: "tx_power",
    0x16: "service_data_16b", 0x19: "appearance", 0xFF: "manufacturer_data",
}

CAVEAT_EXTENDED = "ble_extended_not_decoded"


# ---------------------------------------------------------------------------
# bit helpers (transmission order = LSB-first within each byte)
def bytes_to_bits(data: bytes) -> np.ndarray:
    if not data:
        return np.zeros(0, dtype=np.int8)
    return np.unpackbits(np.frombuffer(bytes(data), dtype=np.uint8), bitorder="little").astype(np.int8)


def bits_to_bytes(bits) -> bytes:
    b = np.asarray(bits, dtype=np.uint8).ravel()
    pad = (8 - len(b) % 8) % 8
    if pad:
        b = np.concatenate([b, np.zeros(pad, dtype=np.uint8)])
    return np.packbits(b, bitorder="little").tobytes()


def _bits_to_int_lsb(bits) -> int:
    v = 0
    for i, b in enumerate(bits):
        if b:
            v |= (1 << i)
    return v


# ---------------------------------------------------------------------------
# CRC24 (BLE): poly 0x00065B, init 0x555555, input bits LSB-first per byte,
# CRC bits transmitted MSB-first of the register.  Matches the BTLE reference
# vector: PDU 4220...67 79 -> CRC bytes e8 7d 36 on air.
def _crc24_reg(bits) -> int:
    """CRC-24 register value after a bit stream (transmission order)."""
    crc = 0x555555
    for b in np.asarray(bits, dtype=np.uint8).ravel():
        fb = ((crc >> 23) & 1) ^ int(b)
        crc = (crc << 1) & 0xFFFFFF
        if fb:
            crc ^= 0x00065B
    return crc


def crc24_bits(pdu_bits) -> np.ndarray:
    crc = _crc24_reg(pdu_bits)
    return np.array([(crc >> (23 - i)) & 1 for i in range(24)], dtype=np.int8)


def crc24_bytes(data: bytes) -> bytes:
    """Return the 3 CRC bytes as they appear in transmission order."""
    return bits_to_bytes(crc24_bits(bytes_to_bits(data)))


def crc24_value(data: bytes) -> int:
    return _crc24_reg(bytes_to_bits(data))


# ---------------------------------------------------------------------------
# Whitening: LFSR x^7 + x^4 + 1, seed 0x40 | channel_index (0..39)
def whiten_bytes(data: bytes, channel_index: int) -> bytes:
    """XOR whitening sequence for channel_index over bytes (same as TX scramble)."""
    reg = 0x40 | (int(channel_index) & 0x3F)
    out = bytearray()
    for byte in bytes(data):
        ob = 0
        for i in range(8):
            lsb = reg & 1
            if ((byte >> i) & 1) ^ lsb:
                ob |= (1 << i)
            reg = (reg >> 1) & 0x3F
            if lsb:
                reg |= 0x40
                reg ^= 0x04
        out.append(ob)
    return bytes(out)


# ---------------------------------------------------------------------------
# AD structures
def parse_ad_structures(data: bytes) -> list[dict]:
    out: list[dict] = []
    i = 0
    n = len(data)
    while i < n:
        ln = data[i]
        if ln == 0:
            break  # zero padding
        if i + 1 + ln > n:
            out.append({"type": -1, "type_name": "truncated", "length": ln, "data_hex": data[i + 1:].hex()})
            break
        ad_type = data[i + 1]
        payload = data[i + 2:i + 1 + ln]
        out.append({
            "type": ad_type,
            "type_name": AD_TYPES.get(ad_type, f"0x{ad_type:02x}"),
            "length": ln,
            "data_hex": payload.hex(),
        })
        i += 1 + ln
    return out


def _remote_id_from_ads(ads: list[dict]) -> dict | None:
    for ad in ads:
        if ad.get("type") != 0x16:
            continue
        payload = bytes.fromhex(ad.get("data_hex") or "")
        # Service Data - 16-bit UUID: first 2 bytes little-endian UUID
        if len(payload) < 2 or payload[0:2] != b"\xfa\xff":
            continue
        rid = remoteid.from_ble_service_data_bytes(payload[2:])
        rid["source"] = "ble_remoteid"
        rid["ad_type"] = "service_data_16b"
        rid["uuid"] = "0xFFFA"
        return rid
    return None


def _mac(b6: bytes) -> str:
    """6 payload bytes (LSB-first on air) -> human-readable MAC (MSB first)."""
    return ":".join(f"{x:02x}" for x in reversed(b6))


# ---------------------------------------------------------------------------
# PDU decode from whitened bits after the access address
def decode_pdu_bits(pdu_bits, channel_index: int) -> dict | None:
    """Decode whitened PDU+CRC bits (no preamble/AA). Returns dict or None."""
    bits = np.asarray(pdu_bits, dtype=np.int8).ravel()
    if len(bits) < 16 + 24:
        return None
    # dewhiten header first to learn the length
    hdr = bits_to_bytes(bits[:16])
    hdr = whiten_bytes(hdr, channel_index)
    h0, h1 = hdr[0], hdr[1]
    pdu_type = h0 & 0x0F
    tx_add = (h0 >> 6) & 1
    rx_add = (h0 >> 7) & 1
    length = h1
    is_adv = channel_index in (37, 38, 39)
    if is_adv and pdu_type in (0, 1, 2, 4, 6) and length > 37:
        return None
    total_bits = 16 + 8 * length + 24
    if len(bits) < total_bits:
        return None
    raw = bits_to_bytes(bits[:total_bits])
    plain = whiten_bytes(raw, channel_index)
    pdu = plain[:2 + length]
    crc_rx = plain[2 + length:2 + length + 3]
    crc_calc = crc24_bytes(pdu)
    crc_ok = (crc_rx == crc_calc)
    payload = pdu[2:]
    res: dict = {
        "pdu_type": pdu_type,
        "pdu_type_name": PDU_TYPES.get(pdu_type, f"type_{pdu_type}"),
        "tx_add": tx_add, "rx_add": rx_add, "length": length,
        "pdu_hex": pdu.hex(), "crc_rx_hex": crc_rx.hex(), "crc_calc_hex": crc_calc.hex(),
        "crc_ok": bool(crc_ok),
        "adv_a": None, "adv_data_hex": None, "ad": [], "remote_id": None,
        "extended": pdu_type == 7,
    }
    data_for_ads = b""
    if pdu_type in (0, 2, 4, 6):  # ADV_IND / NONCONN / SCAN_RSP / SCAN_IND: AdvA + AdvData
        if len(payload) >= 6:
            res["adv_a"] = _mac(payload[:6])
            data_for_ads = payload[6:]
    elif pdu_type == 1:  # ADV_DIRECT_IND: AdvA + TargetA
        if len(payload) >= 12:
            res["adv_a"] = _mac(payload[:6])
            res["target_a"] = _mac(payload[6:12])
    elif pdu_type == 3:  # SCAN_REQ: ScanA + AdvA
        if len(payload) >= 12:
            res["scan_a"] = _mac(payload[:6])
            res["adv_a"] = _mac(payload[6:12])
    elif pdu_type == 5:  # CONNECT_IND: InitA + AdvA + LLData
        if len(payload) >= 34:
            res["init_a"] = _mac(payload[:6])
            res["adv_a"] = _mac(payload[6:12])
            res["ll_data_hex"] = payload[12:34].hex()
    if data_for_ads:
        res["adv_data_hex"] = data_for_ads.hex()
        ads = parse_ad_structures(data_for_ads)
        res["ad"] = ads
        for ad in ads:
            if ad["type"] == 0x08 or ad["type"] == 0x09:
                try:
                    res["local_name"] = bytes.fromhex(ad["data_hex"]).decode("utf-8", errors="replace")
                except Exception:
                    pass
        if crc_ok:
            rid = _remote_id_from_ads(ads)
            if rid is not None:
                res["remote_id"] = rid
    return res


# ---------------------------------------------------------------------------
# GFSK receiver on complex I/Q
def _discriminator(x: np.ndarray) -> np.ndarray:
    """Instantaneous frequency (arbitrary units) from complex baseband."""
    x = np.asarray(x)
    d = x[1:] * np.conj(x[:-1])
    return np.angle(d).astype(np.float32)


def ble_scan(x, fs: float = 4e6, channel_index: int = 37,
             aa_max_errors: int = 2, smooth: bool = True,
             max_packets: int = 500, verbose: bool = False) -> dict:
    """Find and decode BLE legacy advertising packets in complex I/Q samples.

    x: complex baseband around the BLE advertising channel centre (fs ~= 1 MSPS * sps).
    Returns {"packets": [...], "frames": [...], "remote_ids": [...], "stats": {...}}.
    """
    x = np.asarray(x, dtype=np.complex64).ravel()
    n = len(x)
    sps = int(round(fs / 1e6))
    stats = {
        "n_samples": int(n), "fs_hz": float(fs), "sps": sps,
        "channel_index": channel_index,
        "channel_mhz": ADV_CHANNELS.get(channel_index),
        "n_aa_candidates": 0, "n_crc_ok": 0, "n_packets": 0,
        "caveats": [CAVEAT_EXTENDED],
    }
    if sps < 2 or n < sps * 100:
        return {"packets": [], "frames": [], "remote_ids": [], "stats": stats}
    if abs(fs - sps * 1e6) > 0.05e6:
        stats["note"] = "fs is not an integer multiple of 1 MSPS; timing phases approximate"
    y = _discriminator(x)
    if smooth and sps >= 4:
        y = np.convolve(y, np.array([0.25, 0.5, 0.25], dtype=np.float32), mode="same")
    y = y - float(np.median(y))  # remove CFO / DC bias
    aa = (AA_ADV_BITS * 2 - 1).astype(np.float32)  # +-1
    min_corr = 32 - 2 * aa_max_errors
    packets: list[dict] = []
    seen: list[tuple[float, str]] = []
    ext_seen_times: list[float] = []
    n_cand = 0
    for phase in range(sps):
        soft = y[phase::sps]
        m = len(soft)
        if m < 60:
            continue
        hard = np.where(soft >= 0, 1.0, -1.0).astype(np.float32)
        # sliding correlation with the 32-bit advertising access address
        corr = np.correlate(hard, aa, mode="valid")
        hits = np.flatnonzero(corr >= min_corr)
        for i in hits:
            i = int(i)
            if i + 32 + 16 + 24 > m:
                continue
            n_cand += 1
            bits_after_aa = (soft[i + 32:i + 32 + 16 + 8 * 37 + 24] >= 0).astype(np.int8)
            res = decode_pdu_bits(bits_after_aa, channel_index)
            if res is not None and res.get("extended"):
                # ADV_EXT_IND: extended advertising is a blind spot (payload not decoded)
                if res.get("crc_ok"):
                    t_ext = ((i + 32) * sps + phase) / float(fs)
                    if all(abs(t_ext - t0) >= 0.0003 for t0 in ext_seen_times):
                        ext_seen_times.append(t_ext)
                        stats["n_extended_seen"] = stats.get("n_extended_seen", 0) + 1
                continue
            if res is None or not res.get("crc_ok"):
                continue
            # sample index of the first PDU bit (preamble+AA = 40 bits before PDU... AA starts at i)
            t_pdu = ((i + 32) * sps + phase) / float(fs)
            pdu_hex = res["pdu_hex"]
            dup = False
            for t0, h0 in seen:
                if h0 == pdu_hex and abs(t0 - t_pdu) < 0.0003:
                    dup = True
                    break
            if dup:
                continue
            seen.append((t_pdu, pdu_hex))
            # power over preamble+AA+PDU+CRC (40 bits before PDU start)
            sp0 = (i + 32) * sps + phase
            n_bits_total = 40 + 16 + 8 * res["length"] + 24
            s0 = max(0, sp0 - 40 * sps)
            s1 = min(n, sp0 + n_bits_total * sps)
            seg = x[s0:s1]
            pwr = float(np.mean(seg.real.astype(np.float64) ** 2 + seg.imag.astype(np.float64) ** 2)) if len(seg) else 0.0
            res.update({
                "channel_index": channel_index,
                "channel_mhz": ADV_CHANNELS.get(channel_index),
                "t_s": round(t_pdu, 6),
                "t_pdu_s": round(t_pdu, 6),
                "aa_bit_errors": int(round((32 - float(corr[i])) / 2)),
                "phase": phase,
                "power_dbfs": round(10.0 * math.log10(pwr + 1e-30), 2),
                "crc_ok": True,
            })
            packets.append(res)
            if len(packets) >= max_packets:
                break
        if len(packets) >= max_packets:
            break
    packets.sort(key=lambda p: p["t_s"])
    stats["n_aa_candidates"] = n_cand
    stats["n_crc_ok"] = len(packets)
    stats["n_packets"] = len(packets)
    # aggregate Remote ID entries
    rids: dict[tuple, dict] = {}
    for p in packets:
        rid = p.get("remote_id")
        if not isinstance(rid, dict) or not rid.get("present"):
            continue
        key = (p.get("adv_a") or "", rid.get("source") or "ble_remoteid")
        e = rids.setdefault(key, {
            "source": rid.get("source") or "ble_remoteid", "adv_a": p.get("adv_a"),
            "channel_index": channel_index, "channel_mhz": ADV_CHANNELS.get(channel_index),
            "basic_id": rid.get("basic_id"), "id_type": rid.get("id_type"), "ua_type": rid.get("ua_type"),
            "lat": None, "lon": None, "alt_m": None, "height_agl_m": None, "speed_ms": None,
            "status": None, "operator_lat": None, "operator_lon": None, "operator_id": None,
            "description": None, "count": 0, "valid_packs": 0, "invalid_packs": 0,
            "last_counter": None, "times_s": [], "unauthenticated": True, "errors": [],
        })
        e["count"] += 1
        if rid.get("valid"):
            e["valid_packs"] += 1
        else:
            e["invalid_packs"] += 1
            for err in (rid.get("errors") or [])[:3]:
                if err not in e["errors"]:
                    e["errors"].append(err)
        e["last_counter"] = rid.get("counter")
        if len(e["times_s"]) < 50:
            e["times_s"].append(round(float(p["t_s"]), 4))
        for k in ("basic_id", "id_type", "ua_type", "lat", "lon", "alt_m", "height_agl_m",
                  "speed_ms", "status", "operator_lat", "operator_lon", "operator_id", "description"):
            if rid.get(k) is not None:
                e[k] = rid.get(k)
    remote_list = []
    for e in rids.values():
        e["valid"] = bool(e["valid_packs"] > 0)
        e["repeatable"] = bool(e["valid_packs"] >= 2)
        remote_list.append(e)
    remote_list.sort(key=lambda r: (-(r.get("valid_packs") or 0), r.get("adv_a") or "", r.get("basic_id") or ""))
    return {"packets": packets, "frames": packets, "remote_ids": remote_list, "stats": stats}


# ---------------------------------------------------------------------------
def analyze_channel(x, fs: float = 4e6, channel_index: int = 37, verbose: bool = False) -> dict:
    """Wrapper used by the live pipeline: same shape as air_2g4 analyze_channel."""
    r = ble_scan(x, fs=fs, channel_index=channel_index, verbose=verbose)
    return {
        "channel_index": channel_index, "center_mhz": ADV_CHANNELS.get(channel_index),
        "frames": r["packets"], "packets": r["packets"], "remote_ids": r["remote_ids"],
        "stats": r["stats"],
    }


# ---------------------------------------------------------------------------
def build_adv_pdu(adv_a: bytes, adv_data: bytes, pdu_type: int = 2, tx_add: int = 1) -> bytes:
    """Build unwhitened legacy ADV PDU (header + payload) without CRC."""
    if len(adv_a) != 6:
        raise ValueError("adv_a must be 6 bytes")
    if len(adv_data) > 31:
        raise ValueError("legacy adv data <= 31 bytes")
    payload = adv_a + adv_data
    h0 = (pdu_type & 0x0F) | ((tx_add & 1) << 6)
    return bytes([h0, len(payload)]) + payload


def build_phy_bits(pdu: bytes, channel_index: int, preamble: bytes = b"\xaa") -> np.ndarray:
    """Whitened air bits: preamble + AA + (PDU + CRC whitened)."""
    crc = crc24_bytes(pdu)
    whitened = whiten_bytes(pdu + crc, channel_index)
    return np.concatenate([bytes_to_bits(preamble), AA_ADV_BITS, bytes_to_bits(whitened)])


# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="Decode BLE legacy advertising + Remote ID from cf32 I/Q")
    ap.add_argument("--file", required=True, help="cf32 file (complex float32)")
    ap.add_argument("--fs", type=float, default=4e6, help="sample rate Hz (4 MSPS typical)")
    ap.add_argument("--channel", type=int, default=37, choices=[37, 38, 39], help="BLE advertising channel index")
    ap.add_argument("--out", default="", help="write JSON report here")
    args = ap.parse_args()
    x = np.fromfile(args.file, dtype="<f4").astype(np.float32).view(np.complex64)
    r = ble_scan(x, fs=args.fs, channel_index=args.channel)
    print(f"BLE ch{args.channel} ({ADV_CHANNELS[args.channel]:.0f} MHz): samples={len(x)} packets={len(r['packets'])} remote_ids={len(r['remote_ids'])}")
    for p in r["packets"]:
        print(f"  t={p['t_s']:.4f}s {p['pdu_type_name']} AdvA={p.get('adv_a')} len={p['length']} crc_ok={p['crc_ok']} power={p['power_dbfs']} dBFS")
        if p.get("ad"):
            print("    AD:", [(a["type_name"], a["data_hex"]) for a in p["ad"]])
        if p.get("remote_id"):
            rid = p["remote_id"]
            print("    REMOTE_ID:", {k: rid.get(k) for k in ("valid", "basic_id", "lat", "lon", "alt_m", "status", "operator_lat", "operator_lon", "errors")})
    if args.out:
        Path(args.out).write_text(json.dumps({"stats": r["stats"], "packets": r["packets"], "remote_ids": r["remote_ids"]}, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
