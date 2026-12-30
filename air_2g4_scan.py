#!/usr/bin/env python3
"""Passive 2.4 GHz Wi-Fi channel scan (ch1..ch13) for the ANTSDR.

Two modes (can be combined, capture runs first):

  --capture            Take one 20 MSPS / 20 MHz-RF-BW snapshot per channel
                       (1.0 s default, cf32, gain 40 dB) into
                       recordings/air_2g4_<UTC>/chNN_<MHz>MHz.cf32 and restore
                       the SDR afterwards (56 MSPS, 56 MHz RF BW, LO 880 MHz).
  --analyze-dir DIR    Offline analysis of existing snapshots (no SDR):
                       energy metrics (RMS / peak / 1 ms noise / bursts),
                       OFDM decode (wifi_phy.scan_stream, legacy 802.11a/g),
                       DSSS 1 Mbit/s decode (wifi_dsss.dsss_scan, 802.11b),
                       MAC-layer parsing of every FCS-valid PSDU (types,
                       addresses, SSID, DS channel, rates, RSN/WPA/HT/VHT,
                       data direction / Protected bit).  Writes JSON, PNG and
                       prints tables.

Only passive reception is performed: nothing is transmitted, associated or
deauthenticated.  Never decrypts payloads.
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
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import remoteid  # noqa: E402
import wifi_dsss  # noqa: E402
import wifi_phy  # noqa: E402
from record_antsdr_cf32 import iio_attr as _iio_attr  # noqa: E402

CHANNELS_24 = [(ch, 2412.0 + 5.0 * (ch - 1)) for ch in range(1, 14)]
RECORDER = ROOT / "record_antsdr_cf32.py"
DEFAULT_IIO_DIR = Path(os.environ.get("IIO_DIR", r"D:\research\tools\libiio\Windows-VS-2022-x64"))
DEFAULT_URI = "ip:192.168.1.11"
# mode the SDR must be left in after the scan
RESTORE_LO_HZ = 880_000_000
RESTORE_RATE_HZ = 56_000_000
RESTORE_BW_HZ = 56_000_000

TYPE_NAMES = {0: "mgmt", 1: "ctrl", 2: "data", 3: "ext"}
MGMT_SUB = {
    0: "assoc_req", 1: "assoc_resp", 2: "reassoc_req", 3: "reassoc_resp",
    4: "probe_req", 5: "probe_resp", 6: "timing_adv", 8: "beacon", 9: "atim",
    10: "disassoc", 11: "auth", 12: "deauth", 13: "action", 14: "action_noack",
}
CTRL_SUB = {
    2: "trigger", 4: "beamforming_report_poll", 5: "vht_ndp_ann", 6: "control_frame_ext",
    7: "control_wrapper", 8: "block_ack_req", 9: "block_ack", 10: "ps_poll",
    11: "rts", 12: "cts", 13: "ack", 14: "cf_end", 15: "cf_end_ack",
}
DATA_SUB = {
    0: "data", 1: "data_cf_ack", 2: "data_cf_poll", 3: "data_cf_ack_poll", 4: "null",
    5: "cf_ack", 6: "cf_poll", 7: "cf_ack_poll", 8: "qos_data", 9: "qos_data_cf_ack",
    10: "qos_data_cf_poll", 11: "qos_data_cf_ack_poll", 12: "qos_null",
    14: "qos_cf_poll", 15: "qos_cf_ack_poll",
}
CIPHER_NAMES = {
    0: "use_group", 1: "WEP-40", 2: "TKIP", 3: "reserved3", 4: "CCMP-128", 5: "WEP-104",
    6: "BIP-CMAC-128", 7: "group_addressed_no_unicast", 8: "GCMP-128", 9: "GCMP-256",
    10: "CCMP-256", 11: "BIP-GMAC-128", 12: "BIP-GMAC-256",
}
AKM_NAMES = {
    1: "802.1X", 2: "PSK", 3: "FT-802.1X", 4: "FT-PSK", 5: "802.1X-SHA256",
    6: "PSK-SHA256", 7: "TDLS", 8: "SAE", 9: "FT-SAE", 11: "802.1X-SUITE-B",
    12: "802.1X-SUITE-B-192", 18: "OWE",
}
NAMED_IES = {
    0: "SSID", 1: "SupportedRates", 2: "FHParams", 3: "DSParams", 4: "CFParams", 5: "TIM",
    6: "IBSSParams", 7: "Country", 8: "HoppingPattern", 10: "Request", 11: "ChallengeText",
    32: "PowerConstraint", 33: "PowerCapability", 36: "SupportedChannels", 42: "ERP",
    45: "HTCapabilities", 46: "QoSCapability", 48: "RSN", 50: "ExtendedRates",
    51: "APChannelReport", 52: "NeighborReport", 54: "MobilityDomain", 57: "RICData",
    59: "SupportedOperatingClasses", 61: "HTOperation", 64: "2040BSSCoexistence",
    66: "MeasurementRequest", 70: "RMEnabledCapabilities", 71: "MultipleBSSID",
    72: "20_40_BSS_Coexistence", 74: "OverlappingBSSScanParams", 107: "Interworking",
    108: "AdvertisementProtocol", 111: "RoamingConsortium", 114: "MeshID", 127: "ExtendedCapabilities",
    191: "VHTCapabilities", 192: "VHTOperation", 197: "ReducedNeighborReport",
    201: "ReducedNeighborReport", 221: "VendorSpecific", 255: "Extension",
}


# --------------------------------------------------------------------------- MAC parsing
def mac_str(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b)


def _u16(b: bytes, off: int) -> int:
    return int.from_bytes(b[off:off + 2], "little")


def parse_rsn(data: bytes) -> dict:
    """Parse RSN / WPA1 cipher-suite body (after the 4-byte WPA vendor header for WPA1)."""
    out: dict = {"present": True}
    try:
        if len(data) < 2:
            return out
        out["version"] = _u16(data, 0)
        p = 2
        if len(data) >= p + 4:
            out["group_cipher"] = CIPHER_NAMES.get(data[p + 3], f"0x{data[p + 3]:02x}")
            p += 4
        if len(data) >= p + 2:
            n = _u16(data, p)
            p += 2
            pw = []
            for _ in range(min(n, 8)):
                if len(data) < p + 4:
                    break
                pw.append(CIPHER_NAMES.get(data[p + 3], f"0x{data[p + 3]:02x}"))
                p += 4
            out["pairwise_ciphers"] = pw
        if len(data) >= p + 2:
            n = _u16(data, p)
            p += 2
            akm = []
            for _ in range(min(n, 8)):
                if len(data) < p + 4:
                    break
                akm.append(AKM_NAMES.get(data[p + 3], f"0x{data[p + 3]:02x}"))
                p += 4
            out["akm_suites"] = akm
        if len(data) >= p + 2:
            # RSN capabilities (2 bytes) precede PMKID count
            out["rsn_capabilities"] = f"0x{_u16(data, p):04x}"
            p += 2
        if len(data) >= p + 2:
            out["pmkid_count"] = _u16(data, p)
            p += 2
            p += 16 * min(out["pmkid_count"], 4)
        if len(data) >= p + 4:
            out["group_mgmt_cipher"] = CIPHER_NAMES.get(data[p + 3], f"0x{data[p + 3]:02x}")
    except Exception:
        pass
    return out


def parse_ies(data: bytes) -> list[tuple[int, bytes]]:
    ies: list[tuple[int, bytes]] = []
    i = 0
    n = len(data)
    while i + 2 <= n:
        eid = data[i]
        elen = data[i + 1]
        i += 2
        if i + elen > n:
            break  # truncated IE
        ies.append((eid, data[i:i + elen]))
        i += elen
    return ies


def interpret_ies(ies: list[tuple[int, bytes]]) -> dict:
    out: dict = {
        "ssid": None, "ssid_hex": None, "ssid_hidden": None, "ds_channel": None,
        "supported_rates_mbps": [], "extended_rates_mbps": [], "basic_rates_mbps": [],
        "rsn": None, "wpa": None, "wmm": False, "ht": None, "ht_operation": None,
        "vht": None, "vendor_ies": [], "ie_names": [],
        "remote_id": None, "nan_vendor": False,
    }
    for eid, d in ies:
        name = NAMED_IES.get(eid, f"id{eid}")
        out["ie_names"].append(name)
        if eid == 0:  # SSID
            raw = d
            out["ssid_hex"] = raw.hex()
            trimmed = raw.rstrip(b"\x00")
            out["ssid"] = trimmed.decode("utf-8", errors="replace")
            out["ssid_hidden"] = bool(len(raw) == 0 or len(trimmed) == 0)
        elif eid in (1, 50):  # supported / extended supported rates
            key = "supported_rates_mbps" if eid == 1 else "extended_rates_mbps"
            for b in d:
                rate = (b & 0x7F) * 0.5
                out[key].append(rate)
                if b & 0x80:
                    out["basic_rates_mbps"].append(rate)
        elif eid == 3 and len(d) >= 1:  # DS parameter set
            out["ds_channel"] = int(d[0])
        elif eid == 48:  # RSN
            out["rsn"] = parse_rsn(d)
        elif eid == 221 and len(d) >= 4:  # vendor specific
            oui = d[0:3].hex(":")
            vtype = d[3]
            out["vendor_ies"].append(f"{oui}:{vtype:02x}")
            if oui == "00:50:f2" and vtype == 1 and len(d) >= 8:
                out["wpa"] = parse_rsn(d[4:])
            elif oui == "00:50:f2" and vtype == 2:
                out["wmm"] = True
            elif oui == "fa:0b:bc" and vtype == 0x0D:
                # ASTM F3411 / EN 4709-002 Remote ID Wi-Fi Beacon
                out["remote_id"] = remoteid.from_wifi_vendor_ie_bytes(d[3:])
            elif oui == "90:3a:e6" and vtype == 0x0D:
                # legacy Parrot Remote ID OUI (same payload layout, if present)
                rid = remoteid.from_wifi_vendor_ie_bytes(d[3:])
                if rid.get("valid") or rid.get("messages"):
                    out["remote_id"] = rid
            elif oui == "50:6f:9a":
                # Wi-Fi Alliance vendor IE (P2P/NAN); NAN Remote ID is P2 (detect only)
                out["nan_vendor"] = True
        elif eid == 45 and len(d) >= 13:  # HT capabilities
            mcs = int.from_bytes(d[3:13], "little")
            out["ht"] = {
                "mcs_max": mcs.bit_length() - 1 if mcs else None,
                "ldpc": bool(d[2] & 0x01),
                "short_gi_20": bool(d[2] & 0x20),
                "short_gi_40": bool(d[2] & 0x40),
            }
        elif eid == 61 and len(d) >= 2:  # HT operation
            out["ht_operation"] = {
                "primary_channel": int(d[0]),
                "secondary_offset": {0: "none", 1: "above", 3: "below"}.get(d[1] & 0x03, "reserved"),
            }
        elif eid == 191:
            out["vht"] = {"capabilities": True}
        elif eid == 192:
            out["vht"] = {**(out["vht"] or {}), "operation": True}
    return out


def parse_frame(psdu: bytes) -> dict:
    """Parse one FCS-valid PSDU (PSDU = MPDU + 4-byte FCS)."""
    n = len(psdu)
    res: dict = {"length_bytes": n, "mpdu_bytes": max(0, n - 4), "fcs_hex": psdu[-4:].hex() if n >= 4 else None}
    mpdu = psdu[:-4] if n >= 4 else psdu
    if len(mpdu) < 2:
        res.update(type=None, subtype="malformed", type_subtype="malformed")
        return res
    fc = _u16(mpdu, 0)
    res.update(
        fc=fc, version=fc & 3, type_id=(fc >> 2) & 3, subtype_id=(fc >> 4) & 0xF,
        to_ds=(fc >> 8) & 1, from_ds=(fc >> 9) & 1, more_frag=(fc >> 10) & 1,
        retry=(fc >> 11) & 1, pwr_mgmt=(fc >> 12) & 1, more_data=(fc >> 13) & 1,
        protected=(fc >> 14) & 1, order=(fc >> 15) & 1,
    )
    typ = res["type_id"]
    sub = res["subtype_id"]
    res["type"] = TYPE_NAMES.get(typ, f"type{typ}")
    if typ == 0:
        sub_name = MGMT_SUB.get(sub, f"reserved{sub}")
        res["type_subtype"] = f"mgmt/{sub_name}"
        res["subtype"] = sub_name
        if len(mpdu) >= 24:
            res.update(addr1=mac_str(mpdu[4:10]), addr2=mac_str(mpdu[10:16]), addr3=mac_str(mpdu[16:22]))
            sc = _u16(mpdu, 22)
            res.update(frag=sc & 0xF, seq=sc >> 4)
        if sub in (5, 8) and len(mpdu) >= 36:  # probe_resp / beacon
            res["bssid"] = res.get("addr3")
            res["timestamp"] = int.from_bytes(mpdu[24:32], "little")
            res["beacon_interval_tu"] = _u16(mpdu, 32)
            cap = _u16(mpdu, 34)
            res["capability"] = {
                "raw": f"0x{cap:04x}", "ess": bool(cap & 0x1), "ibss": bool(cap & 0x2),
                "privacy": bool(cap & 0x10), "short_preamble": bool(cap & 0x20),
                "spectrum_mgmt": bool(cap & 0x100), "qos": bool(cap & 0x200),
                "short_slot": bool(cap & 0x400), "radio_measurement": bool(cap & 0x1000),
            }
            res.update(interpret_ies(parse_ies(mpdu[36:])))
        elif sub == 4 and len(mpdu) >= 24:  # probe_req
            res.update(interpret_ies(parse_ies(mpdu[24:])))
        elif sub in (0, 2):  # assoc_req (fixed 4) / reassoc_req (fixed 10)
            off = 28 if sub == 0 else 34
            if len(mpdu) >= off:
                res.update(interpret_ies(parse_ies(mpdu[off:])))
        elif sub in (1, 3):  # assoc_resp / reassoc_resp (fixed 6)
            if len(mpdu) >= 30:
                res.update(interpret_ies(parse_ies(mpdu[30:])))
    elif typ == 1:
        sub_name = CTRL_SUB.get(sub, f"reserved{sub}")
        res["type_subtype"] = f"ctrl/{sub_name}"
        res["subtype"] = sub_name
        if len(mpdu) >= 10:
            res["addr1"] = mac_str(mpdu[4:10])
        if sub in (8, 9, 10, 11, 14, 15) and len(mpdu) >= 16:
            res["addr2"] = mac_str(mpdu[10:16])
    elif typ == 2:
        sub_name = DATA_SUB.get(sub, f"reserved{sub}")
        res["type_subtype"] = f"data/{sub_name}"
        res["subtype"] = sub_name
        qos = bool(sub & 0x08)
        to_ds, from_ds = res["to_ds"], res["from_ds"]
        hdr = 24 + (6 if (to_ds and from_ds) else 0) + (2 if qos else 0) + (4 if (qos and res["order"]) else 0)
        if len(mpdu) >= 24:
            res.update(addr1=mac_str(mpdu[4:10]), addr2=mac_str(mpdu[10:16]), addr3=mac_str(mpdu[16:22]))
            sc = _u16(mpdu, 22)
            res.update(frag=sc & 0xF, seq=sc >> 4)
        if to_ds and from_ds and len(mpdu) >= 30:
            res["addr4"] = mac_str(mpdu[24:30])
        res["direction"] = {
            (0, 0): "IBSS", (1, 0): "STA->AP (ToDS)", (0, 1): "AP->STA (FromDS)",
            (1, 1): "WDS (ToDS+FromDS)",
        }.get((to_ds, from_ds), "?")
        res.update(qos=qos, hdr_len=hdr, payload_bytes=max(0, len(mpdu) - hdr))
    else:
        res.update(type_subtype=f"type{typ}/sub{sub}", subtype=f"sub{sub}")
    return res


# --------------------------------------------------------------------------- energy metrics
def energy_metrics(x: np.ndarray, fs: float = 20e6, window_s: float = 1e-3) -> dict:
    power = x.real.astype(np.float64) ** 2 + x.imag.astype(np.float64) ** 2
    mean_p = float(np.mean(power))
    rms_db = 10.0 * np.log10(mean_p + 1e-30)
    peak_db = 10.0 * np.log10(float(np.max(power)) + 1e-30)
    w = max(1, int(round(window_s * fs)))
    nwin = len(power) // w
    if nwin >= 2:
        win_db = 10.0 * np.log10(power[: nwin * w].reshape(nwin, w).mean(axis=1) + 1e-30)
        noise_db = float(np.percentile(win_db, 10))
        max_win_db = float(np.max(win_db))
        activity_db = max_win_db - noise_db
        above = win_db > (noise_db + 6.0)
        frac_above = float(np.mean(above))
        edges = np.diff(np.concatenate(([0], above.astype(np.int8), [0])))
        events = int(np.sum(edges == 1))
        med_db = float(np.median(win_db))
    else:
        noise_db = max_win_db = med_db = rms_db
        activity_db = frac_above = 0.0
        events = 0
    return {
        "rms_dbfs": round(rms_db, 2), "peak_dbfs": round(peak_db, 2),
        "noise_p10_dbfs": round(noise_db, 2), "median_1ms_dbfs": round(med_db, 2),
        "max_1ms_dbfs": round(max_win_db, 2), "activity_db": round(activity_db, 2),
        "frac_above_6db": round(frac_above, 4), "burst_events": events,
        "window_ms": window_s * 1e3, "n_windows": int(nwin),
    }


def narrowband_metrics(x: np.ndarray, fs: float = 20e6, center_mhz: float | None = None,
                       threshold_db: float = 10.0, max_bw_khz: float = 4000.0,
                       smooth_bins: int = 5, edge_frac: float = 0.85,
                       max_offset_mhz: float = 4.0, min_rel_int_db: float = -2.0,
                       nfft: int = 2048) -> dict:
    """Detect narrowband (<= max_bw_khz) emissions near the channel centre.

    Targets non-802.11 emitters inside a 20 MHz snapshot (e.g. the Autel EVO 2
    link at ~2472.4 MHz: ~1-1.5 MHz wide, bursty, 0 decoded 802.11 frames).
    Wideband 802.11 signals (>10 MHz) are excluded by the bandwidth limit;
    the band edges (+-fs/2) are ignored (digital filter transition artifacts),
    signals truncated by the analysis window and signals far from the channel
    centre (|offset| > max_offset_mhz, i.e. belonging to a neighbour channel)
    are skipped, as are tiny spurs carrying a negligible fraction of noise power.
    """
    try:
        from scipy import signal as _sig
    except Exception:  # pragma: no cover
        return {"present": False, "signals": [], "note": "scipy unavailable"}
    n = int(x.shape[0]) if hasattr(x, "shape") else len(x)
    if n < nfft * 2:
        return {"present": False, "signals": [], "note": "too few samples"}
    f, P = _sig.welch(x, fs=fs, nperseg=nfft, noverlap=nfft // 2, return_onesided=False, scaling="spectrum")
    f = np.fft.fftshift(f)
    P = np.fft.fftshift(P).astype(np.float64)
    db = 10.0 * np.log10(P + 1e-30)
    floor = float(np.median(db))
    p_noise_bin = float(np.median(P))
    df = float(f[1] - f[0])
    f0 = float(center_mhz) * 1e6 if center_mhz is not None else 0.0
    a, b = 0, len(f)
    edge = edge_frac * fs / 2.0
    idx_in = np.flatnonzero(np.abs(f) <= edge)
    if len(idx_in) < smooth_bins:
        return {"present": False, "signals": []}
    a, b = int(idx_in[0]), int(idx_in[-1]) + 1
    dbs = np.convolve(db, np.ones(smooth_bins) / smooth_bins, mode="same")
    mask = dbs > floor + threshold_db
    mask[:a] = False
    mask[b:] = False
    idx = np.flatnonzero(mask)
    signals: list[dict] = []
    if len(idx):
        groups = np.split(idx, np.where(np.diff(idx) > 1)[0] + 1)
        runs: list[list[int]] = []
        for g in groups:
            s, e = int(g[0]), int(g[-1])
            if runs and s - runs[-1][1] <= 3:
                runs[-1][1] = e
            else:
                runs.append([s, e])
        total_noise = p_noise_bin * len(P)
        for s, e in runs:
            gg = np.arange(s, e + 1)
            pk_i = int(gg[int(np.argmax(dbs[gg]))])
            pk_abs = float(dbs[pk_i])
            pk_rel = pk_abs - floor
            run_khz = (e - s + 1) * df / 1e3
            lo = pk_i
            while lo > a and dbs[lo - 1] > pk_abs - 10.0:
                lo -= 1
            hi = pk_i
            while hi < b - 1 and dbs[hi + 1] > pk_abs - 10.0:
                hi += 1
            bw10_khz = (hi - lo + 1) * df / 1e3
            if pk_rel < threshold_db + 2.0 or bw10_khz > max_bw_khz or run_khz > max_bw_khz:
                continue
            if lo <= a or hi >= b - 1:
                continue  # truncated by the analysis window (edge / neighbour signal)
            band_c = 0.5 * (f[lo] + f[hi])
            if center_mhz is not None and abs(band_c) > max_offset_mhz * 1e6:
                continue  # belongs to a neighbouring 20 MHz channel
            sig_excess = float(np.sum(P[lo:hi + 1] - p_noise_bin))
            rel_int_db = 10.0 * np.log10(max(sig_excess, 0.0) / total_noise + 1e-30)
            # ignore tiny spurs that carry a negligible fraction of the noise power
            if rel_int_db < min_rel_int_db:
                continue
            signals.append({
                "center_mhz": round((f0 + band_c) / 1e6, 3),
                "peak_mhz": round((f0 + f[pk_i]) / 1e6, 3),
                "peak_rel_db": round(pk_rel, 1),
                "bw10_khz": round(bw10_khz, 1),
                "rel_int_db": round(rel_int_db, 1),
            })
    signals.sort(key=lambda r: -r["peak_rel_db"])
    return {"present": bool(signals), "floor_dbfs": round(floor, 2), "signals": signals[:4]}


def wideband_metrics(x: np.ndarray, fs: float = 20e6, center_mhz: float | None = None,
                     min_width_mhz: float = 8.0, smooth_bins: int = 5,
                     edge_frac: float = 0.85, min_excess_db: float = 6.0,
                     min_frac_windows: float = 0.05, nfft: int = 2048) -> dict:
    """Detect a wideband (>= min_width_mhz) emission in a 20 MHz snapshot.

    Targets 20-MHz-class signals: 802.11 (legacy/HT/VHT, decoded or not) and
    proprietary links such as AutelLink (~20 MHz around 2461-2462 MHz, TDD
    2 ms / 5 ms bursts or nearly continuous, not 802.11).

    Excess power is measured against the quietest 1-ms windows (works while
    the signal has any pauses, including TDD and high-duty traffic); the
    occupied width and centre come from the -10 dB contour of the smoothed
    Welch PSD around its peak (band edges are ignored: filter roll-off).
    Known limitation: a signal that fills the entire snapshot band and never
    pauses cannot be separated from noise without an absolute reference.
    """
    try:
        from scipy import signal as _sig
    except Exception:  # pragma: no cover
        return {"present": False, "note": "scipy unavailable"}
    x = np.asarray(x, dtype=np.complex64).ravel()
    n = int(x.size)
    w = max(1, int(round(fs * 1e-3)))
    m = n // w
    if m < 4 or n < nfft * 2:
        return {"present": False, "note": "too few samples"}
    pw = (x.real.astype(np.float64)[:m * w] ** 2 + x.imag.astype(np.float64)[:m * w] ** 2).reshape(m, w).mean(axis=1)
    noise_p = float(np.percentile(pw, 10))
    mean_p = float(np.mean(pw))
    excess_db = 10.0 * np.log10(max(mean_p - noise_p, 0.0) / max(noise_p, 1e-30) + 1e-30)
    frac_hi = float(np.mean(pw > noise_p * 4.0))
    max1_rel = 10.0 * np.log10(float(np.max(pw)) / max(noise_p, 1e-30) + 1e-30)
    if excess_db < min_excess_db or frac_hi < min_frac_windows:
        return {"present": False, "excess_db": round(excess_db, 1), "frac_windows": round(frac_hi, 3)}
    f, P = _sig.welch(x, fs=fs, nperseg=nfft, noverlap=nfft // 2, return_onesided=False, scaling="spectrum")
    f = np.fft.fftshift(f)
    P = np.fft.fftshift(P).astype(np.float64)
    db = 10.0 * np.log10(P + 1e-30)
    dbs = np.convolve(db, np.ones(smooth_bins) / smooth_bins, mode="same")
    df = float(f[1] - f[0])
    f0 = float(center_mhz) * 1e6 if center_mhz is not None else 0.0
    idx_in = np.flatnonzero(np.abs(f) <= edge_frac * fs / 2.0)
    if len(idx_in) < 8:
        return {"present": False}
    a, b = int(idx_in[0]), int(idx_in[-1]) + 1
    pk_i = a + int(np.argmax(dbs[a:b]))
    pk = float(dbs[pk_i])
    lo = pk_i
    while lo > a and dbs[lo - 1] > pk - 10.0:
        lo -= 1
    hi = pk_i
    while hi < b - 1 and dbs[hi + 1] > pk - 10.0:
        hi += 1
    width_mhz = (hi - lo + 1) * df / 1e6
    if width_mhz < min_width_mhz:
        return {"present": False, "width_mhz": round(float(width_mhz), 1), "excess_db": round(excess_db, 1)}
    floor_p10 = float(np.percentile(dbs[a:b], 10))
    sig = {
        "width_mhz": round(float(width_mhz), 1),
        "center_mhz": round((f0 + 0.5 * (f[lo] + f[hi])) / 1e6, 2),
        "peak_mhz": round((f0 + float(f[pk_i])) / 1e6, 2),
        "peak_rel_db": round(pk - floor_p10, 1),
        "excess_db": round(excess_db, 1),
        "max1ms_rel_db": round(max1_rel, 1),
        "frac_windows_above_6db": round(frac_hi, 3),
    }
    return {"present": True, "signal": sig}


def _r(v, nd=2):
    return None if v is None else round(float(v), nd)


# --------------------------------------------------------------------------- per-channel analysis
def find_channel_files(dirpath: Path):
    """Return [(ch, center_mhz, path)] sorted by channel from chNN_<MHz>MHz.cf32 names."""
    found = []
    for p in sorted(dirpath.glob("ch*.cf32")):
        stem = p.stem  # ch01_2412MHz
        try:
            ch_s, rest = stem.split("_", 1)
            ch = int(ch_s.lstrip("ch"))
            freq = float(rest.replace("MHz", ""))
        except Exception:
            continue
        found.append((ch, freq, p))
    # fallback: any cf32 with channel info from sibling json
    if not found:
        for p in sorted(dirpath.glob("*.cf32")):
            js = p.with_suffix(".json")
            if js.exists():
                try:
                    meta = json.loads(js.read_text(encoding="utf-8"))
                    c = float(meta.get("center_hz", 0)) / 1e6
                    ch = int(round((c - 2412.0) / 5.0)) + 1
                    if 1 <= ch <= 13:
                        found.append((ch, c, p))
                except Exception:
                    pass
    return sorted(found, key=lambda t: t[0])


def analyze_channel(ch: int, freq_mhz: float, path: Path, do_ofdm: bool = True, do_dsss: bool = True,
                    verbose: bool = False) -> dict:
    t_start = time.time()
    x = wifi_phy.load_iq(path, "cf32")
    nsamp = len(x)
    rec: dict = {
        "channel": ch, "center_mhz": freq_mhz, "file": path.name,
        "samples": int(nsamp), "duration_s": round(nsamp / 20e6, 4),
        "size_bytes": path.stat().st_size,
    }
    meta_path = path.with_suffix(".json")
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            rec["capture_meta"] = {k: meta.get(k) for k in ("captured_utc", "gain_db", "rf_bandwidth_hz", "center_hz", "sample_rate_hz")}
        except Exception:
            pass
    rec["energy"] = energy_metrics(x, 20e6)
    try:
        rec["narrowband"] = narrowband_metrics(x, 20e6, freq_mhz)
    except Exception as exc:  # never break the main decode path
        rec["narrowband"] = {"present": False, "signals": [], "error": f"{type(exc).__name__}: {exc}"}
    try:
        rec["wideband"] = wideband_metrics(x, 20e6, freq_mhz)
    except Exception as exc:  # never break the main decode path
        rec["wideband"] = {"present": False, "error": f"{type(exc).__name__}: {exc}"}

    frames: list[dict] = []
    # ---------------- OFDM (legacy 802.11a/g)
    ofdm_block: dict = {"ran": False}
    if do_ofdm:
        t0 = time.time()
        try:
            of = wifi_phy.scan_stream(x, fs=20e6)
            st = dict(of["stats"])
            outcomes: dict[str, int] = {}
            for c in of["candidates"]:
                key = c["outcome"] if c.get("outcome") != "ltf_fail" else f"ltf_fail/{c.get('reason')}"
                outcomes[key] = outcomes.get(key, 0) + 1
            rate_hist: dict[str, int] = {}
            for fr in of["frames"]:
                k = f"{fr['rate_mbps']:g}"
                rate_hist[k] = rate_hist.get(k, 0) + 1
                p = parse_frame(fr["psdu"])
                entry = {
                    "phy": "ofdm", "t_s": _r(fr["t_capture_s"], 6), "rate_mbps": fr["rate_mbps"],
                    "modulation": fr.get("modulation"), "coding_rate": fr.get("coding_rate"),
                    "preamble_dbfs": _r(fr.get("preamble_dbfs")),
                    "preamble_noise_db": _r(fr.get("preamble_noise_db")),
                    "snr_est_db": _r(fr.get("snr_est_db")),
                    "cfo_hz": _r(fr.get("cfo_hz"), 1),
                    "psdu_head_hex": fr["psdu"][:64].hex(),
                }
                entry.update(p)
                frames.append(entry)
            ofdm_block = {
                "ran": True, "elapsed_s": round(time.time() - t0, 2), "stats": st,
                "outcome_hist": outcomes, "rate_hist": rate_hist,
            }
        except Exception as exc:  # keep going for the other PHY
            ofdm_block = {"ran": True, "error": f"{type(exc).__name__}: {exc}", "elapsed_s": round(time.time() - t0, 2)}
    rec["ofdm"] = ofdm_block

    # ---------------- DSSS (802.11b 1 Mbit/s DBPSK long preamble)
    dsss_block: dict = {"ran": False}
    if do_dsss:
        t0 = time.time()
        try:
            ds = wifi_dsss.dsss_scan(x, fs=20e6)
            st = dict(ds["stats"])
            rate_hist = {}
            for fr in ds["frames"]:
                k = f"{fr['rate_mbps']:g}"
                rate_hist[k] = rate_hist.get(k, 0) + 1
                p = parse_frame(fr["psdu"])
                entry = {
                    "phy": "dsss", "t_s": _r(fr["t_capture_s"], 6), "rate_mbps": 1.0,
                    "modulation": fr.get("modulation"), "coding_rate": fr.get("coding_rate"),
                    "preamble_dbfs": _r(fr.get("preamble_dbfs")),
                    "plcp_length_us": fr.get("plcp_length_us"),
                    "psdu_head_hex": fr["psdu"][:64].hex(),
                }
                entry.update(p)
                frames.append(entry)
            dsss_block = {
                "ran": True, "elapsed_s": round(time.time() - t0, 2), "stats": st,
                "rate_hist": rate_hist,
                "note": "decoder covers 1 Mbit/s DBPSK long preamble only; 2/5.5/11 Mbit/s CCK bursts are counted as bursts but not decoded",
            }
        except Exception as exc:
            dsss_block = {"ran": True, "error": f"{type(exc).__name__}: {exc}", "elapsed_s": round(time.time() - t0, 2)}
    rec["dsss"] = dsss_block
    del x

    frames.sort(key=lambda f: (f.get("t_s") or 0.0, f.get("phy") or ""))
    type_counts: dict[str, int] = {}
    for f in frames:
        k = f.get("type_subtype", "?")
        type_counts[k] = type_counts.get(k, 0) + 1
    data_frames = [f for f in frames if f.get("type") == "data"]
    rec["n_frames"] = len(frames)
    rec["n_frames_ofdm"] = sum(1 for f in frames if f["phy"] == "ofdm")
    rec["n_frames_dsss"] = sum(1 for f in frames if f["phy"] == "dsss")
    rec["type_counts"] = dict(sorted(type_counts.items()))
    rec["data_summary"] = {
        "n_data": len(data_frames),
        "protected": sum(1 for f in data_frames if f.get("protected") == 1),
        "unprotected": sum(1 for f in data_frames if f.get("protected") == 0),
        "directions": _count([f.get("direction") for f in data_frames]),
        "by_type": _count([f.get("type_subtype") for f in data_frames]),
        "payload_bytes_min": min((f.get("payload_bytes", 0) for f in data_frames), default=None),
        "payload_bytes_max": max((f.get("payload_bytes", 0) for f in data_frames), default=None),
    }
    rec["frames"] = frames
    rec["elapsed_s"] = round(time.time() - t_start, 2)
    return rec


def _count(items) -> dict:
    out: dict[str, int] = {}
    for it in items:
        k = str(it)
        out[k] = out.get(k, 0) + 1
    return out


# --------------------------------------------------------------------------- aggregation
def aggregate(ch_recs: list[dict]) -> dict:
    nets: dict[str, dict] = {}
    probes: dict[str, dict] = {}
    addrs: dict[str, dict] = {}
    remote_ids: dict[tuple, dict] = {}

    def addr_entry(mac: str):
        e = addrs.setdefault(mac, {"mac": mac, "channels": set(), "as_addr1_rx": 0, "as_addr2_tx": 0,
                                   "as_addr3": 0, "as_addr4": 0, "tx_types": {}, "ssids_probed": set()})
        return e

    def net_entry(bssid: str):
        e = nets.setdefault(bssid, {
            "bssid": bssid, "ssids": set(), "channels": set(), "ds_channels": set(), "count": 0,
            "beacon_count": 0, "probe_resp_count": 0, "best_preamble_dbfs": None, "best_snr_db": None,
            "rates": set(), "rsn": None, "wpa": None, "wmm": False, "ht": None, "ht_operation": None,
            "vht": None, "privacy": None, "beacon_interval_tu": None, "capabilities": None,
            "vendor_ies": set(), "ht_op_primary": set(), "phy": set(),
        })
        return e

    for rec in ch_recs:
        ch = rec["channel"]
        for f in rec.get("frames", []):
            for key, field in (("addr1", "as_addr1_rx"), ("addr2", "as_addr2_tx"), ("addr3", "as_addr3"), ("addr4", "as_addr4")):
                a = f.get(key)
                if a and a not in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
                    e = addr_entry(a)
                    e["channels"].add(ch)
                    e[field] += 1
                    if key == "addr2":
                        # addr2 is the transmitter (TA) in every frame that carries it
                        e["tx_types"][f.get("type_subtype", "?")] = e["tx_types"].get(f.get("type_subtype", "?"), 0) + 1
            if f.get("type") == "mgmt" and f.get("subtype") == "probe_req":
                sa = f.get("addr2")
                if sa:
                    pe = probes.setdefault(sa, {"sa": sa, "ssids": set(), "channels": set(), "count": 0,
                                                 "ssids_hex": set()})
                    pe["count"] += 1
                    pe["channels"].add(ch)
                    pe["ssids"].add(f.get("ssid") or "")
                    if f.get("ssid_hex"):
                        pe["ssids_hex"].add(f["ssid_hex"])
                    addr_entry(sa)["ssids_probed"].add(f.get("ssid") or "")
            if f.get("type") == "mgmt" and f.get("subtype") in ("beacon", "probe_resp"):
                bssid = f.get("bssid")
                if not bssid:
                    continue
                e = net_entry(bssid)
                e["ssids"].add(f.get("ssid") if f.get("ssid") is not None else "")
                e["channels"].add(ch)
                if f.get("ds_channel") is not None:
                    e["ds_channels"].add(f["ds_channel"])
                if f.get("ht_operation") and f["ht_operation"].get("primary_channel") is not None:
                    e["ht_op_primary"].add(f["ht_operation"]["primary_channel"])
                e["count"] += 1
                e["phy"].add(f["phy"])
                e["beacon_count" if f["subtype"] == "beacon" else "probe_resp_count"] += 1
                pd = f.get("preamble_dbfs")
                if pd is not None and (e["best_preamble_dbfs"] is None or pd > e["best_preamble_dbfs"]):
                    e["best_preamble_dbfs"] = pd
                snr = f.get("snr_est_db")
                if snr is not None and (e["best_snr_db"] is None or snr > e["best_snr_db"]):
                    e["best_snr_db"] = snr
                for r in (f.get("supported_rates_mbps") or []) + (f.get("extended_rates_mbps") or []):
                    e["rates"].add(r)
                if f.get("rsn") is not None:
                    e["rsn"] = f["rsn"]
                if f.get("wpa") is not None:
                    e["wpa"] = f["wpa"]
                e["wmm"] = e["wmm"] or bool(f.get("wmm"))
                if f.get("ht") is not None:
                    e["ht"] = f["ht"]
                if f.get("ht_operation") is not None:
                    e["ht_operation"] = f["ht_operation"]
                if f.get("vht") is not None:
                    e["vht"] = f["vht"]
                cap = f.get("capability")
                if cap is not None:
                    e["privacy"] = cap.get("privacy")
                    e["beacon_interval_tu"] = f.get("beacon_interval_tu")
                    e["capabilities"] = cap
                for v in f.get("vendor_ies") or []:
                    e["vendor_ies"].add(v)

    def set_to_list(v):
        if isinstance(v, dict):
            return {k: set_to_list(x) for k, x in v.items()}
        if isinstance(v, set):
            return sorted(v, key=lambda x: (str(type(x)), x if isinstance(x, (int, float)) else str(x)))
        if isinstance(v, list):
            return [set_to_list(x) for x in v]
        return v

    networks = []
    for b in nets.values():
        e = set_to_list(b)
        e["ssids"] = sorted(e["ssids"])
        e["channels"] = sorted(e["channels"])
        e["ds_channels"] = sorted(e["ds_channels"])
        e["ht_op_primary"] = sorted(e["ht_op_primary"])
        e["rates"] = sorted(e["rates"])
        e["vendor_ies"] = sorted(e["vendor_ies"])
        e["phy"] = sorted(e["phy"])
        if e["best_preamble_dbfs"] is not None:
            e["best_preamble_dbfs"] = round(e["best_preamble_dbfs"], 2)
        if e["best_snr_db"] is not None:
            e["best_snr_db"] = round(e["best_snr_db"], 2)
        e["channels_overlap"] = len(e["channels"]) > 1
        networks.append(e)
    networks.sort(key=lambda n: (-n["count"], n["bssid"]))

    ssids: dict[str, dict] = {}
    for n in networks:
        for s in n["ssids"] or [""]:
            se = ssids.setdefault(s, {"ssid": s, "bssids": set(), "channels": set(), "ds_channels": set(),
                                      "hidden": s == ""})
            se["bssids"].add(n["bssid"])
            se["channels"].update(n["channels"])
            se["ds_channels"].update(n["ds_channels"])
    ssid_list = []
    for s in ssids.values():
        e = set_to_list(s)
        e["bssids"] = sorted(e["bssids"])
        e["channels"] = sorted(e["channels"])
        e["ds_channels"] = sorted(e["ds_channels"])
        ssid_list.append(e)
    ssid_list.sort(key=lambda s: (s["hidden"], s["ssid"]))

    probe_list = []
    for p in probes.values():
        e = set_to_list(p)
        e["ssids"] = sorted(e["ssids"])
        e["ssids_hex"] = sorted(e["ssids_hex"])
        e["channels"] = sorted(e["channels"])
        probe_list.append(e)
    probe_list.sort(key=lambda p: (-p["count"], p["sa"]))

    addr_list = []
    for a in addrs.values():
        e = set_to_list(a)
        e["channels"] = sorted(e["channels"])
        e["ssids_probed"] = sorted(e["ssids_probed"])
        e["is_decoded_bssid"] = e["mac"] in nets
        e["bssid_ssids"] = sorted(nets[e["mac"]]["ssids"]) if e["mac"] in nets else []
        addr_list.append(e)
    addr_list.sort(key=lambda a: (-a["as_addr2_tx"], -a["as_addr1_rx"], a["mac"]))

    # Remote ID (ASTM F3411) events from Wi-Fi Beacon vendor IEs
    for rec in ch_recs:
        ch = rec["channel"]
        for f in rec.get("frames", []):
            rid = f.get("remote_id")
            if not isinstance(rid, dict) or not rid.get("present"):
                continue
            bssid = f.get("bssid") or f.get("addr2") or ""
            key = (bssid, rid.get("basic_id") or "", rid.get("source") or "wifi_beacon_ie")
            e = remote_ids.setdefault(key, {
                "source": rid.get("source") or "wifi_beacon_ie", "bssid": bssid,
                "ssid": f.get("ssid"), "basic_id": rid.get("basic_id"),
                "id_type": rid.get("id_type"), "ua_type": rid.get("ua_type"),
                "lat": None, "lon": None, "alt_m": None, "height_agl_m": None,
                "speed_ms": None, "status": None, "operator_lat": None, "operator_lon": None,
                "operator_id": None, "description": None, "count": 0, "valid_packs": 0,
                "invalid_packs": 0, "last_counter": None, "channels": set(), "times_s": [],
                "unauthenticated": True, "errors": [],
            })
            e["count"] += 1
            e["channels"].add(ch)
            if f.get("t_s") is not None and len(e["times_s"]) < 50:
                e["times_s"].append(round(float(f["t_s"]), 3))
            if rid.get("valid"):
                e["valid_packs"] += 1
            else:
                e["invalid_packs"] += 1
                for err in (rid.get("errors") or [])[:3]:
                    if err not in e["errors"]:
                        e["errors"].append(err)
            e["last_counter"] = rid.get("counter")
            if f.get("ssid"):
                e["ssid"] = f.get("ssid")
            for k in ("basic_id", "id_type", "ua_type", "lat", "lon", "alt_m", "height_agl_m",
                      "speed_ms", "status", "operator_lat", "operator_lon", "operator_id", "description"):
                if rid.get(k) is not None:
                    e[k] = rid.get(k)

    remote_list = []
    for e in remote_ids.values():
        e["channels"] = sorted(e["channels"])
        e["valid"] = bool(e["valid_packs"] > 0)
        e["repeatable"] = bool(e["valid_packs"] >= 2)
        remote_list.append(e)
    remote_list.sort(key=lambda r: (-(r.get("valid_packs") or 0), r.get("bssid") or "", r.get("basic_id") or ""))

    return {
        "networks": networks,
        "ssids": ssid_list,
        "bssids": sorted(nets.keys()),
        "probe_requests": probe_list,
        "addresses": addr_list,
        "remote_ids": remote_list,
    }


def flag_activity(ch_recs: list[dict]) -> float | None:
    vals = sorted(r["energy"]["rms_dbfs"] for r in ch_recs if r.get("energy"))
    if not vals:
        return None
    baseline = float(vals[max(0, int(0.1 * (len(vals) - 1)))])
    for r in ch_recs:
        e = r.get("energy")
        if not e:
            continue
        e_active = bool(e["rms_dbfs"] > baseline + 6.0 or
                        (e["max_1ms_dbfs"] > baseline + 12.0 and e["burst_events"] >= 3))
        r["active_energy"] = e_active
        r["active"] = bool(e_active or r.get("n_frames", 0) > 0)
    return round(baseline, 2)


# --------------------------------------------------------------------------- reporting
def _fmt_rates(f):
    rates = []
    for k in ("supported_rates_mbps", "extended_rates_mbps"):
        for r in f.get(k) or []:
            if r not in rates:
                rates.append(r)
    return "/".join(f"{r:g}" for r in sorted(rates))


def print_report(doc: dict) -> None:
    print("\n=== 2.4 GHz Wi-Fi SCAN: PER-CHANNEL TABLE (20 MSPS snapshot) ===")
    print(f"source: {doc['source_dir']}   baseline RMS (10th pct): {doc['baseline_rms_dbfs']} dBFS")
    hdr = (f"{'ch':>2} {'MHz':>5} {'RMS':>7} {'peak':>7} {'noise':>7} {'max1ms':>7} {'actdB':>6} {'ev':>4} "
           f"{'OFDM stf/ltf/sig/fcs/df':>24} {'DSSS br/fcs':>11} {'fr':>4}  status  notes")
    print(hdr)
    for r in doc["channels"]:
        e = r["energy"]
        of = r.get("ofdm", {})
        ds = r.get("dsss", {})
        if of.get("ran") and "stats" in of:
            s = of["stats"]
            ofs = f"{s['n_stf_candidates']}/{s['n_ltf_ok']}/{s['n_signal_ok']}/{s['n_fcs_ok']}/{s['n_data_fail']}"
        else:
            ofs = "-"
        if ds.get("ran") and "stats" in ds:
            d = ds["stats"]
            dss = f"{d['n_bursts']}/{d['n_fcs_ok']}"
        else:
            dss = "-"
        notes = []
        for f in r.get("frames", []):
            if f.get("type") == "mgmt" and f.get("subtype") in ("beacon", "probe_resp"):
                notes.append(f"beacon {f.get('ssid')!r} bssid={f.get('bssid')} ds={f.get('ds_channel')}")
        for f in r.get("frames", []):
            if f.get("type") == "mgmt" and f.get("subtype") == "probe_req":
                s = f"probe_req {f.get('ssid')!r} sa={f.get('addr2')}"
                if s not in notes:
                    notes.append(s)
        print(f"{r['channel']:>2} {r['center_mhz']:>5.0f} {e['rms_dbfs']:>7.1f} {e['peak_dbfs']:>7.1f} "
              f"{e['noise_p10_dbfs']:>7.1f} {e['max_1ms_dbfs']:>7.1f} {e['activity_db']:>6.1f} {e['burst_events']:>4d} "
              f"{ofs:>24} {dss:>11} {r.get('n_frames', 0):>4d}  {'ACTIVE' if r.get('active') else '  -   '}  "
              + "; ".join(dict.fromkeys(notes))[:110])

    print("\n=== DECODED FRAMES BY TYPE (FCS-valid only) ===")
    for k, v in doc["totals"]["type_counts"].items():
        print(f"  {k:<28} {v:>4}")
    print("OFDM rate histogram (Mbps):", doc["totals"]["ofdm_rate_hist"])
    print("DSSS rate histogram (Mbps):", doc["totals"]["dsss_rate_hist"])

    print("\n=== NETWORKS (beacon / probe_resp, grouped by BSSID) ===")
    if not doc["networks"]:
        print("  (none)")
    for n in doc["networks"]:
        sec = []
        if n.get("rsn"):
            sec.append("RSN=" + "+".join((n["rsn"].get("akm_suites") or []) + (n["rsn"].get("pairwise_ciphers") or [])))
        if n.get("wpa"):
            sec.append("WPA=" + "+".join((n["wpa"].get("akm_suites") or [])))
        if n.get("wmm"):
            sec.append("WMM")
        if n.get("ht"):
            sec.append("HT")
        if n.get("vht"):
            sec.append("VHT")
        print(f"  SSID={n['ssids']!r} BSSID={n['bssid']} seen_on_ch={n['channels']} DS={n['ds_channels']} "
              f"ht_primary={n['ht_op_primary']} frames={n['count']} (bc={n['beacon_count']},pr={n['probe_resp_count']}) "
              f"preamble={n['best_preamble_dbfs']} dBFS rates={_rate_list(n['rates'])} "
              f"int={n['beacon_interval_tu']}TU {' '.join(sec)}")
    print("\n=== UNIQUE SSIDs ===")
    for s in doc["ssids"]:
        print(f"  {s['ssid']!r} (hidden={s['hidden']}) bssids={s['bssids']} on_ch={s['channels']} ds={s['ds_channels']}")
    print("\n=== PROBE REQUESTS (client -> broadcast) ===")
    for p in doc["probe_requests"]:
        print(f"  sa={p['sa']} ssids={p['ssids']} n={p['count']} ch={p['channels']}")


def _rate_list(rates):
    return "/".join(f"{r:g}" for r in sorted(set(rates))) if rates else "-"


def make_plot(doc: dict, png_path: Path) -> bool:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:  # pragma: no cover
        print(f"[plot] matplotlib unavailable: {exc}")
        return False
    chans = doc["channels"]
    if not chans:
        return False
    chs = [r["channel"] for r in chans]
    rms = [r["energy"]["rms_dbfs"] for r in chans]
    max1 = [r["energy"]["max_1ms_dbfs"] for r in chans]
    n_of = [r.get("n_frames_ofdm", 0) for r in chans]
    n_ds = [r.get("n_frames_dsss", 0) for r in chans]
    base = doc["baseline_rms_dbfs"]
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13, 8), sharex=True)
    x = np.arange(len(chs))
    ax1.bar(x - 0.2, rms, width=0.4, label="RMS, dBFS", color="#4c72b0")
    ax1.bar(x + 0.2, max1, width=0.4, label="max 1-ms window, dBFS", color="#dd8452")
    ax1.axhline(base, color="gray", ls="--", lw=1, label=f"baseline RMS {base:.1f} dBFS")
    ax1.axhline(base + 6, color="red", ls=":", lw=1, label="baseline + 6 dB")
    ax1.set_ylabel("dBFS")
    lo = min(min(rms), min(max1), base) - 4.0
    hi = max(max(rms), max(max1)) + 6.0
    ax1.set_ylim(lo, hi)
    ax1.set_title("2.4 GHz Wi-Fi scan: energy per channel (20 MSPS, 1 ms windows)")
    ax1.legend(loc="lower right", fontsize=8)
    ax1.grid(axis="y", alpha=0.3)
    labels = []
    for r in chans:
        ss = []
        for n in doc["networks"]:
            if r["channel"] in n["channels"]:
                ss.append(n["ssids"][0] if n["ssids"] and n["ssids"][0] else "<hidden>")
        ss = list(dict.fromkeys(ss))
        n_pr = sum(1 for f in r.get("frames", []) if f.get("subtype") == "probe_req")
        if n_pr:
            ss.append(f"probe_req x{n_pr}")
        labels.append(", ".join(ss)[:46])
    ax2.bar(x - 0.2, n_of, width=0.4, label="OFDM FCS-ok frames", color="#55a868")
    ax2.bar(x + 0.2, n_ds, width=0.4, label="DSSS 1 Mbps FCS-ok frames", color="#c44e52")
    for i, r in enumerate(chans):
        ax2.text(i, max(n_of[i], n_ds[i]) + 0.6, labels[i], ha="center", va="bottom", fontsize=6.5, rotation=0)
    ax2.set_xticks(x)
    ax2.set_xticklabels([f"ch{c}\n{int(f)} MHz" for c, f in zip(chs, [r["center_mhz"] for r in chans])])
    ax2.set_ylabel("decoded frames (FCS ok)")
    ax2.set_title("Decoded frames per channel and SSIDs heard while tuned there")
    ax2.legend(loc="upper right", fontsize=8)
    ax2.grid(axis="y", alpha=0.3)
    ax2.set_ylim(0, max(1, max(n_of + n_ds)) * 1.3 + 1)
    fig.tight_layout()
    png_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png_path, dpi=130)
    plt.close(fig)
    return True


# --------------------------------------------------------------------------- SDR capture
def restore_sdr(iio_dir: Path, uri: str) -> dict:
    out = {}
    for chan, name, val in (("voltage0", "sampling_frequency", str(RESTORE_RATE_HZ)),
                            ("voltage0", "rf_bandwidth", str(RESTORE_BW_HZ)),
                            ("altvoltage0", "frequency", str(RESTORE_LO_HZ))):
        try:
            out[f"set {chan}/{name}={val}"] = _iio_attr(iio_dir, uri, chan, name, val)
        except Exception as exc:
            out[f"set {chan}/{name}={val}"] = f"ERROR {exc}"
    for chan, name in (("altvoltage0", "frequency"), ("voltage0", "sampling_frequency"), ("voltage0", "rf_bandwidth")):
        try:
            out[f"readback {chan}/{name}"] = _iio_attr(iio_dir, uri, chan, name)
        except Exception as exc:
            out[f"readback {chan}/{name}"] = f"ERROR {exc}"
    return out


def capture_all(args) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    outdir = Path(args.outdir) if args.outdir else ROOT / "recordings" / f"air_2g4_{stamp}"
    outdir.mkdir(parents=True, exist_ok=True)
    rate = 20e6
    rf_bw = 20e6
    seconds = float(args.seconds)
    nsamples = int(round(rate * seconds))
    expected = nsamples * 8  # cf32: 2 x float32
    wanted = [int(c) for c in args.channels.split(",") if c.strip()] if args.channels else [c for c, _ in CHANNELS_24]
    chans = [(c, f) for c, f in CHANNELS_24 if c in wanted]
    need = len(chans) * expected
    free = shutil.disk_usage(outdir).free
    print(f"[cap] outdir={outdir}  channels={[c for c, _ in chans]}  {seconds:g} s/ch  {nsamples} samples = {expected/1e6:.1f} MB each")
    print(f"[cap] free disk: {free/1e9:.1f} GB, needed: {need/1e9:.2f} GB")
    if free < need + (1 << 30):
        raise SystemExit("[cap] not enough free disk space")
    results = []
    t_all = time.time()
    try:
        for ch, freq in chans:
            path = outdir / f"ch{ch:02d}_{freq:.0f}MHz.cf32"
            ok = False
            size = 0
            dt = 0.0
            for attempt in (1, 2):
                if path.exists():
                    path.unlink()
                cmd = [sys.executable, "-X", "utf8", str(RECORDER), "--uri", args.uri,
                       "--center", str(int(round(freq * 1e6))), "--rate", str(int(rate)),
                       "--seconds", f"{seconds:g}", "--gain", f"{args.gain:g}",
                       "--rf-bw", str(int(rf_bw)), "--out", str(path)]
                t0 = time.time()
                try:
                    done = subprocess.run(cmd, capture_output=True, text=True, timeout=args.capture_timeout)
                except subprocess.TimeoutExpired:
                    done = None
                dt = time.time() - t0
                size = path.stat().st_size if path.exists() else 0
                ok = done is not None and done.returncode == 0 and size == expected
                tail = ""
                if done is not None and not ok:
                    tail = ((done.stderr or "") + (done.stdout or "")).strip().splitlines()[-1:] or [""]
                    tail = tail[0][-200:]
                elif done is None:
                    tail = "recorder timeout"
                print(f"[cap] ch{ch:02d} {freq:.0f} MHz attempt {attempt}: {'OK' if ok else 'FAIL'} "
                      f"size={size}/{expected} in {dt:.1f} s {tail}", flush=True)
                if ok:
                    break
            results.append({"channel": ch, "center_mhz": freq, "file": path.name, "ok": ok,
                            "bytes": size, "expected_bytes": expected, "samples": size // 8,
                            "capture_s": round(dt, 2)})
        if args.channels:
            # partial capture for testing: do not claim a full scan
            pass
    finally:
        rb = restore_sdr(Path(args.iio_dir), args.uri)
        print("[cap] SDR restore (56 MSPS / 56 MHz / LO 880 MHz):")
        for k, v in rb.items():
            print(f"       {k}: {v}")
    summary = {"created_utc": stamp, "uri": args.uri, "rate_hz": rate, "rf_bw_hz": rf_bw,
               "seconds": seconds, "gain_db": args.gain, "outdir": str(outdir),
               "channels": results, "restore_sdr": rb, "elapsed_s": round(time.time() - t_all, 1)}
    (outdir / "capture_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    n_ok = sum(1 for r in results if r["ok"])
    print(f"[cap] done: {n_ok}/{len(results)} channels ok in {time.time()-t_all:.1f} s -> {outdir}")
    if n_ok != len(results):
        print("[cap] WARNING: some captures failed; rerun those channels with --channels")
    return outdir


# --------------------------------------------------------------------------- offline analysis
def analyze_dir(dirpath: Path, out_json: Path, png_path: Path | None, channels_filter: str = "",
                do_ofdm: bool = True, do_dsss: bool = True) -> dict:
    files = find_channel_files(dirpath)
    if channels_filter:
        wanted = {int(c) for c in channels_filter.split(",") if c.strip()}
        files = [t for t in files if t[0] in wanted]
    if not files:
        raise SystemExit(f"[analyze] no ch*.cf32 files found in {dirpath}")
    print(f"[analyze] dir={dirpath} files={len(files)} ofdm={do_ofdm} dsss={do_dsss}", flush=True)
    ch_recs = []
    for ch, freq, path in files:
        print(f"[analyze] ch{ch:02d} {freq:.0f} MHz  {path.name} ({path.stat().st_size/1e6:.1f} MB) ...", flush=True)
        rec = analyze_channel(ch, freq, path, do_ofdm=do_ofdm, do_dsss=do_dsss)
        e = rec["energy"]
        of = rec.get("ofdm", {})
        ds = rec.get("dsss", {})
        print(f"          rms={e['rms_dbfs']:.1f} peak={e['peak_dbfs']:.1f} noise={e['noise_p10_dbfs']:.1f} "
              f"act={e['activity_db']:.1f} dB ev={e['burst_events']} | "
              f"OFDM stf={of.get('stats',{}).get('n_stf_candidates','-')} fcs={of.get('stats',{}).get('n_fcs_ok','-')} "
              f"({of.get('elapsed_s','-')} s) | DSSS bursts={ds.get('stats',{}).get('n_bursts','-')} "
              f"fcs={ds.get('stats',{}).get('n_fcs_ok','-')} ({ds.get('elapsed_s','-')} s) | frames={rec['n_frames']} "
              f"[{rec['elapsed_s']} s]", flush=True)
        ch_recs.append(rec)

    baseline = flag_activity(ch_recs)
    agg = aggregate(ch_recs)

    totals = {
        "frames_total": sum(r["n_frames"] for r in ch_recs),
        "frames_ofdm": sum(r["n_frames_ofdm"] for r in ch_recs),
        "frames_dsss": sum(r["n_frames_dsss"] for r in ch_recs),
        "ofdm_fcs_ok": sum(r.get("ofdm", {}).get("stats", {}).get("n_fcs_ok", 0) for r in ch_recs),
        "ofdm_stf_candidates": sum(r.get("ofdm", {}).get("stats", {}).get("n_stf_candidates", 0) for r in ch_recs),
        "ofdm_ltf_ok": sum(r.get("ofdm", {}).get("stats", {}).get("n_ltf_ok", 0) for r in ch_recs),
        "ofdm_signal_ok": sum(r.get("ofdm", {}).get("stats", {}).get("n_signal_ok", 0) for r in ch_recs),
        "ofdm_data_fail": sum(r.get("ofdm", {}).get("stats", {}).get("n_data_fail", 0) for r in ch_recs),
        "dsss_bursts": sum(r.get("dsss", {}).get("stats", {}).get("n_bursts", 0) for r in ch_recs),
        "dsss_fcs_ok": sum(r.get("dsss", {}).get("stats", {}).get("n_fcs_ok", 0) for r in ch_recs),
        "type_counts": _count([f.get("type_subtype", "?") for r in ch_recs for f in r["frames"]]),
        "ofdm_rate_hist": _count([f"{f['rate_mbps']:g}" for r in ch_recs for f in r["frames"] if f["phy"] == "ofdm"]),
        "dsss_rate_hist": _count([f"{f['rate_mbps']:g}" for r in ch_recs for f in r["frames"] if f["phy"] == "dsss"]),
        "ofdm_outcome_hist": _count([k for r in ch_recs for k, n in r.get("ofdm", {}).get("outcome_hist", {}).items() for _ in range(n)]),
        "n_networks": len(agg["networks"]),
        "n_ssids": len(agg["ssids"]),
    }
    labels = [f"ch{r['channel']}" for r in ch_recs if r.get("n_frames", 0) > 0 and r.get("frames")]
    doc = {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        "tool": "air_2g4_scan.py",
        "source_dir": str(dirpath),
        "rate_hz": 20e6, "channel_width_hz": 20e6,
        "baseline_rms_dbfs": baseline,
        "active_rule": "active_energy = rms > baseline+6 dB or (max_1ms > baseline+12 dB and burst_events >= 3); active = active_energy or any FCS-valid frame decoded",
        "channels": ch_recs,
        "totals": totals,
        **agg,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print_report(doc)
    print(f"\n[analyze] JSON: {out_json}")
    if png_path is not None:
        if make_plot(doc, png_path):
            print(f"[analyze] PNG:  {png_path}")
    return doc


def _default_out_json(dirpath: Path) -> Path:
    name = dirpath.name
    label = name[len("air_2g4_"):] if name.startswith("air_2g4_") else name
    if not label:
        label = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return ROOT / "out" / f"air_2g4_{label}.json"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--capture", action="store_true", help="capture all 2.4 GHz channels ch1..ch13 from the SDR")
    ap.add_argument("--analyze-dir", default="", help="directory with chNN_<MHz>MHz.cf32 snapshots (offline, no SDR)")
    ap.add_argument("--uri", default=DEFAULT_URI)
    ap.add_argument("--iio-dir", type=Path, default=DEFAULT_IIO_DIR)
    ap.add_argument("--seconds", type=float, default=1.0)
    ap.add_argument("--gain", type=float, default=40.0)
    ap.add_argument("--channels", default="", help="comma-separated subset of channels (default all 1..13)")
    ap.add_argument("--outdir", default="", help="capture directory (default recordings/air_2g4_<UTC>)")
    ap.add_argument("--out", default="", help="JSON output path (default out/air_2g4_<dir label>.json)")
    ap.add_argument("--png", default="", help="PNG output path (default next to JSON; 'none' disables)")
    ap.add_argument("--no-ofdm", action="store_true")
    ap.add_argument("--no-dsss", action="store_true")
    ap.add_argument("--capture-timeout", type=float, default=180.0)
    args = ap.parse_args()

    outdir = None
    if args.capture:
        outdir = capture_all(args)
    if args.analyze_dir:
        outdir = Path(args.analyze_dir)
    if not args.capture and not args.analyze_dir:
        ap.print_help()
        return 2
    if outdir is not None and args.analyze_dir:
        out_json = Path(args.out) if args.out else _default_out_json(outdir)
        if args.png.lower() == "none":
            png = None
        elif args.png:
            png = Path(args.png)
        else:
            png = out_json.with_suffix(".png")
        analyze_dir(outdir, out_json, png, channels_filter=args.channels,
                    do_ofdm=not args.no_ofdm, do_dsss=not args.no_dsss)
    elif args.capture and outdir is not None:
        print(f"\n[cap] analyze with: python -X utf8 air_2g4_scan.py --analyze-dir \"{outdir}\"")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
