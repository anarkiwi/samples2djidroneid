#!/usr/bin/env python3
"""Real-time web dashboard for the Wi-Fi energy survey (ANTSDR Rev.C, libiio).

What it does
------------
* Serves a single-page dashboard (wifi_live.html) on http://127.0.0.1:8787/
* On "Start" (or ?autostart=1) configures the ANTSDR for the selected Wi-Fi
  channel (15.36 MSPS, RF BW 20 MHz, manual gain 40 dB by default) and starts
  streaming IQ through iio_readdev.exe
* Every 50 ms computes:
    - averaged spectrum (1024-pt FFT, 256 bins, dBFS/bin)
    - 1 ms in-band power envelope (50 values), rolling 2 s statistics:
      noise floor (10th pct), max 1 ms, activity, burst count, ACTIVE/quiet
  and broadcasts the frame over WebSocket to all connected browsers
* WebSocket commands: {"cmd":"start","channel_mhz":2437}, {"cmd":"stop"},
  {"cmd":"set_channel","channel_mhz":5785}, {"cmd":"status"}
* Shared-SDR guard: before touching the ANTSDR it waits until there are no
  iio_readdev/iio_attr processes and no fresh *.raw/*.sigmf-data files from the
  neighbouring project (..\\cellscope-pluto) for --idle-gap seconds.

Testing without the SDR:
  python wifi_live_web.py --source file --file recordings\\wifi_verify_20261228\\wifi_24_2437_30.72.cf32 --center-mhz 2437 --rate 30.72e6
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from record_antsdr_cf32 import DEFAULT_IIO_DIR, configure, iio_attr  # noqa: E402
from scan_droneid_channels import DEFAULT_NEIGHBOR, wait_for_idle  # noqa: E402
from survey_wifi_channels import CHANNELS_24, CHANNELS_5  # noqa: E402
import air_2g4_scan as a24  # noqa: E402

ALL_CHANNELS = (
    [{"band": "2.4", "ch": ch, "mhz": f} for ch, f in CHANNELS_24]
    + [{"band": "5", "ch": ch, "mhz": f} for ch, f in CHANNELS_5]
)

FRAME_S = 0.050          # one WebSocket frame every 50 ms
WIN_MS = 1.0             # envelope window
NFFT = 1024
SPEC_BINS = 256
ROLLING_WINDOWS = 2000   # 2 s of 1 ms windows
IIO_READDEV = "iio_readdev.exe"


def get_args():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--source", choices=["antsdr", "file"], default="antsdr")
    ap.add_argument("--file", default="", help="cf32 file for --source file")
    ap.add_argument("--uri", default="ip:192.168.1.11")
    ap.add_argument("--center-mhz", type=float, default=2437.0, help="default/initial channel, used by --source file")
    ap.add_argument("--rate", type=float, default=15.36e6, choices=[15.36e6, 30.72e6])
    ap.add_argument("--gain", type=float, default=40.0)
    ap.add_argument("--rf-bw", type=float, default=20e6)
    ap.add_argument("--iio-dir", default=str(DEFAULT_IIO_DIR))
    ap.add_argument("--neighbor-root", default=DEFAULT_NEIGHBOR)
    ap.add_argument("--idle-gap", type=float, default=8.0)
    ap.add_argument("--guard-max-wait", type=float, default=6.0)
    ap.add_argument("--no-guard", action="store_true")
    ap.add_argument("--bands", default="2.4,5",
                    help="bands for the channel selector / survey: 2.4, 5 (default both)")
    ap.add_argument("--snapshot-decode", action="store_true",
                    help="survey mode captures 1-s snapshots and decodes DSSS/OFDM (SSID/кадры в таблице)")
    ap.add_argument("--snapshot-seconds", type=float, default=1.0,
                    help="snapshot duration for --snapshot-decode (default 1.0 s)")
    ap.add_argument("--survey-dwell", type=float, default=0.6,
                    help="seconds spent on each Wi-Fi channel in 'survey all channels' mode (default 0.6)")
    return ap.parse_args()


def _read_cf32_block(fd: int, proc: subprocess.Popen, chunk_bytes: int,
                     stop_evt: threading.Event) -> np.ndarray | None:
    """Read exactly chunk_bytes int16 I/Q pairs from an iio_readdev pipe.

    Returns complex64 samples, or None on stop/EOF.
    """
    buf = bytearray()
    while len(buf) < chunk_bytes:
        if stop_evt.is_set() or proc.poll() is not None:
            return None
        try:
            part = os.read(fd, min(1 << 20, chunk_bytes - len(buf)))
        except OSError:
            part = b""
        if not part:
            return None
        buf.extend(part)
    a = np.frombuffer(buf, dtype="<i2").astype(np.float32) * (1.0 / 32768.0)
    return (a[0::2] + 1j * a[1::2]).astype(np.complex64)


class LiveEngine:
    def __init__(self, args):
        self.args = args
        self.loop: asyncio.AbstractEventLoop | None = None
        self.clients: dict[WebSocket, asyncio.Queue] = {}
        self.stream_lock = asyncio.Lock()
        self.thread: threading.Thread | None = None
        self.stop_event: threading.Event | None = None
        self.proc: subprocess.Popen | None = None
        self.state = "stopped"
        self.mode: str | None = None          # "single" | "survey" | None
        self.survey_idx = 0
        self.survey_sweep = 0
        self.center_hz = float(args.center_mhz) * 1e6
        self.rate = float(args.rate)
        self.last_error = ""
        self.survey_results_path = os.path.join(HERE, "out", "live_survey_latest.json")
        self._survey_results: dict[str, dict] = {}
        self._survey_meta: dict = {}
        self._survey_lock = threading.Lock()
        self._load_survey_results()
        if args.source == "file":
            self.state = "stopped"  # starts on demand, no SDR needed

    # ---------------------------------------------------------------- survey persistence
    def _load_survey_results(self):
        try:
            with open(self.survey_results_path, encoding="utf-8") as f:
                data = json.load(f)
            allowed = {f"{c['band']}:{c['ch']}" for c in ALL_CHANNELS}
            self._survey_results = {
                f"{c['band']}:{c['ch']}": c
                for c in data.get("channels", [])
                if "band" in c and "ch" in c and f"{c['band']}:{c['ch']}" in allowed
            }
            self._survey_meta = {k: v for k, v in data.items() if k != "channels"}
        except (OSError, ValueError, KeyError, TypeError):
            self._survey_results = {}
            self._survey_meta = {}

    def survey_state(self) -> dict:
        with self._survey_lock:
            chans = sorted(self._survey_results.values(), key=lambda c: (0 if c.get("band") == "2.4" else 1, c.get("ch", 0)))
            out = dict(self._survey_meta)
            out["channels"] = chans
            out["source_path"] = self.survey_results_path
            return out

    def remember_channel(self, msg: dict):
        key = f"{msg['band']}:{msg['ch']}"
        with self._survey_lock:
            self._survey_results[key] = dict(msg)
            self._survey_meta = {
                "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "rate_hz": self.rate,
                "dwell_s": msg.get("dwell_s"),
                "sweep": msg.get("sweep"),
                "source": self.args.source,
            }
            data = {**self._survey_meta, "channels": sorted(self._survey_results.values(), key=lambda c: (0 if c.get("band") == "2.4" else 1, c.get("ch", 0)))}
            try:
                os.makedirs(os.path.dirname(self.survey_results_path), exist_ok=True)
                tmp = self.survey_results_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, self.survey_results_path)
            except OSError:
                pass

    # ---------------------------------------------------------------- messaging
    def broadcast(self, msg: dict):
        for q in list(self.clients.values()):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass

    def emit_threadsafe(self, msg: dict):
        loop = self.loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self.broadcast, msg)
        except RuntimeError:
            pass

    def status_msg(self) -> dict:
        d = {
            "type": "status",
            "state": self.state,
            "source": self.args.source,
            "center_mhz": round(self.center_hz / 1e6, 3),
            "rate_hz": self.rate,
            "span_mhz": round(self.rate / 1e6, 3),
            "gain_db": self.args.gain,
            "error": self.last_error,
            "mode": self.mode,
        }
        if self.mode == "survey":
            d["survey"] = {
                "index": self.survey_idx,
                "total": len(ALL_CHANNELS),
                "sweep": self.survey_sweep,
                "dwell_s": self.args.snapshot_seconds if self.args.snapshot_decode else self.args.survey_dwell,
                "snapshot_decode": bool(self.args.snapshot_decode),
            }
        if self.args.source == "file":
            d["file"] = os.path.basename(self.args.file)
            d["file_center_mhz"] = self.args.center_mhz
            d["file_rate_hz"] = self.args.rate
        return d

    # ---------------------------------------------------------------- lifecycle
    async def start(self, channel_mhz: float | None):
        async with self.stream_lock:
            await self._stop_locked()
            self.last_error = ""
            self.mode = "single"
            if self.args.source == "file":
                if not os.path.isfile(self.args.file):
                    self.last_error = f"file not found: {self.args.file}"
                    self.state = "error"
                    self.broadcast(self.status_msg())
                    return
                self.center_hz = float(self.args.center_mhz) * 1e6
                self.rate = float(self.args.rate)
                self._launch(file_mode=True, mode="single")
                self.state = "running"
                self.broadcast(self.status_msg())
                return

            if channel_mhz is None:
                channel_mhz = self.args.center_mhz
            center_hz = float(channel_mhz) * 1e6
            if not self.args.no_guard:
                idle, why = await asyncio.to_thread(
                    wait_for_idle, self.args.neighbor_root, self.args.idle_gap, self.args.guard_max_wait
                )
                self.broadcast({"type": "status", "state": "checking", "message": why,
                                "center_mhz": round(center_hz / 1e6, 3), "source": self.args.source,
                                "rate_hz": self.rate, "span_mhz": round(self.rate / 1e6, 3),
                                "gain_db": self.args.gain})
                if not idle:
                    self.last_error = f"SDR занят: {why}"
                    self.state = "busy"
                    self.broadcast(self.status_msg())
                    return
            try:
                await asyncio.to_thread(
                    configure, Path(self.args.iio_dir),
                    self.args.uri, center_hz, self.rate, self.args.gain, self.args.rf_bw,
                )
            except Exception as exc:  # pragma: no cover - hardware errors
                self.last_error = f"configure failed: {exc}"
                self.state = "error"
                self.broadcast(self.status_msg())
                return
            self.center_hz = center_hz
            self._launch(file_mode=False, mode="single")
            self.state = "running"
            self.broadcast(self.status_msg())

    async def start_survey(self):
        """Cycle through all Wi-Fi channels (2.4 GHz 1-13, 5 GHz 36-165), dwelling --survey-dwell s on each."""
        async with self.stream_lock:
            await self._stop_locked()
            self.last_error = ""
            if self.args.source == "file":
                self.last_error = "режим обзора всех каналов требует источник antsdr"
                self.state = "error"
                self.mode = None
                self.broadcast(self.status_msg())
                return
            if not self.args.no_guard:
                idle, why = await asyncio.to_thread(
                    wait_for_idle, self.args.neighbor_root, self.args.idle_gap, self.args.guard_max_wait
                )
                self.broadcast({"type": "status", "state": "checking", "message": why,
                                "center_mhz": round(self.center_hz / 1e6, 3), "source": self.args.source,
                                "rate_hz": self.rate, "span_mhz": round(self.rate / 1e6, 3),
                                "gain_db": self.args.gain})
                if not idle:
                    self.last_error = f"SDR занят: {why}"
                    self.state = "busy"
                    self.broadcast(self.status_msg())
                    return
            first_hz = ALL_CHANNELS[0]["mhz"] * 1e6
            if not self.args.snapshot_decode:
                try:
                    await asyncio.to_thread(
                        configure, Path(self.args.iio_dir), self.args.uri, first_hz, self.rate,
                        self.args.gain, self.args.rf_bw,
                    )
                except Exception as exc:  # pragma: no cover
                    self.last_error = f"configure failed: {exc}"
                    self.state = "error"
                    self.broadcast(self.status_msg())
                    return
            self.mode = "survey"
            self.survey_idx = 0
            self.survey_sweep = 1
            self.center_hz = first_hz
            self._launch(file_mode=False, mode="survey_snap" if self.args.snapshot_decode else "survey")
            self.state = "running"
            self.broadcast(self.status_msg())

    async def stop(self, notify: bool = True):
        async with self.stream_lock:
            await self._stop_locked()
            self.mode = None
            if notify:
                self.state = "stopped"
                self.broadcast(self.status_msg())

    async def _stop_locked(self):
        ev = self.stop_event
        proc = self.proc
        th = self.thread
        self.stop_event = None
        self.thread = None
        self.proc = None
        if ev is not None:
            ev.set()
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        if th is not None and th.is_alive():
            await asyncio.to_thread(th.join, 4.0)
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        if th is not None and th.is_alive():
            pass  # daemon thread; should not happen normally

    def _launch(self, file_mode: bool, mode: str = "single"):
        self.stop_event = threading.Event()
        self.thread = threading.Thread(
            target=self._acq_loop,
            args=(self.center_hz, self.rate, self.stop_event, file_mode, mode),
            daemon=True,
            name="wifi-live-acq",
        )
        self.thread.start()

    # ---------------------------------------------------------------- acquisition
    def _acq_loop(self, center_hz: float, rate: float, stop_evt: threading.Event, file_mode: bool, mode: str = "single"):
        try:
            if file_mode:
                self._acq_file(center_hz, rate, stop_evt)
            elif mode == "survey_snap":
                self._acq_snapshot_survey(rate, stop_evt)
            elif mode == "survey":
                self._acq_antsdr_survey(rate, stop_evt)
            else:
                self._acq_antsdr(center_hz, rate, stop_evt)
        except Exception as exc:  # pragma: no cover - runtime safety
            if not stop_evt.is_set():
                self.last_error = f"acquisition error: {exc}"
                self.state = "error"
                self.emit_threadsafe(self.status_msg())
            return
        if not stop_evt.is_set():
            # stream ended unexpectedly
            self.last_error = self.last_error or "stream ended unexpectedly"
            self.state = "error"
            self.emit_threadsafe(self.status_msg())

    def _acq_file(self, center_hz: float, rate: float, stop_evt: threading.Event):
        x = np.memmap(self.args.file, dtype="<f4", mode="r").astype(np.float32).view(np.complex64)
        chunk = int(round(rate * FRAME_S))
        pos = 0
        rolling = collections.deque(maxlen=ROLLING_WINDOWS)
        next_t = time.monotonic()
        while not stop_evt.is_set():
            if pos + chunk > len(x):
                pos = 0
            seg = np.asarray(x[pos:pos + chunk])
            pos += chunk
            if len(seg) < chunk:
                continue
            msg = self._frame_message(seg, center_hz, rate, rolling)
            self.emit_threadsafe(msg)
            next_t += FRAME_S
            sleep = next_t - time.monotonic()
            if sleep > 0:
                stop_evt.wait(sleep)
            else:
                next_t = time.monotonic()

    def _acq_antsdr(self, center_hz: float, rate: float, stop_evt: threading.Event):
        chunk = int(round(rate * FRAME_S))
        chunk_bytes = chunk * 4
        iio = os.path.join(self.args.iio_dir, IIO_READDEV)
        cmd = [
            iio, "-u", self.args.uri, "-T", "15000", "-b", "262144",
            "cf-ad9361-lpc", "voltage0", "voltage1",
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        self.proc = proc
        rolling = collections.deque(maxlen=ROLLING_WINDOWS)
        fd = proc.stdout.fileno()
        try:
            while not stop_evt.is_set():
                seg = _read_cf32_block(fd, proc, chunk_bytes, stop_evt)
                if seg is None:
                    if stop_evt.is_set():
                        break
                    err = b""
                    try:
                        if proc.stderr is not None:
                            err = proc.stderr.read() or b""
                    except Exception:
                        pass
                    self.last_error = f"iio_readdev stopped (rc={proc.poll()}): {err.decode('utf-8', 'replace')[-200:]}"
                    break
                msg = self._frame_message(seg, center_hz, rate, rolling)
                self.emit_threadsafe(msg)
        finally:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.stdout.close()
                proc.stderr.close()
            except Exception:
                pass
            if self.proc is proc:
                self.proc = None

    def _acq_snapshot_survey(self, rate: float, stop_evt: threading.Event):
        """Snapshot-decode survey: 1-s capture -> OFDM+DSSS decode -> live channel_info."""
        outdir = os.path.join(HERE, "recordings", "live_snapshots")
        os.makedirs(outdir, exist_ok=True)
        live_path = os.path.join(HERE, "out", "live_channel_info.json")
        os.makedirs(os.path.dirname(live_path), exist_ok=True)
        snap_s = float(getattr(self.args, "snapshot_seconds", 1.0))
        rec_script = os.path.join(HERE, "record_antsdr_cf32.py")
        latest: dict[int, dict] = {}
        sweep = 0
        while not stop_evt.is_set():
            sweep += 1
            self.survey_sweep = sweep
            for idx, chd in enumerate(list(ALL_CHANNELS)):
                if stop_evt.is_set():
                    break
                ch = int(chd["ch"])
                mhz = float(chd["mhz"])
                center_hz = mhz * 1e6
                self.survey_idx = idx
                self.center_hz = center_hz
                cf32 = os.path.join(outdir, f"live_{chd['band']}_{ch:02d}.cf32")
                self.emit_threadsafe({"type": "decode_status", "state": "capturing", "ch": ch,
                                      "band": chd["band"], "mhz": mhz, "index": idx,
                                      "total": len(ALL_CHANNELS), "sweep": sweep, "seconds": snap_s})
                cmd = [
                    sys.executable, "-X", "utf8", rec_script,
                    "--uri", self.args.uri, "--center", str(int(round(center_hz))),
                    "--rate", "20000000", "--seconds", f"{snap_s:g}",
                    "--gain", f"{self.args.gain:g}", "--rf-bw", "20000000", "--out", cf32,
                ]
                ok = False
                err = ""
                try:
                    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    self.proc = proc
                    try:
                        out, errout = proc.communicate(timeout=30 + snap_s)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        out, errout = proc.communicate()
                        errout = (errout or "") + " timeout"
                    ok = proc.returncode == 0 and os.path.isfile(cf32)
                    if not ok:
                        lines = ((errout or "") + "\n" + (out or "")).strip().splitlines()
                        err = (lines[-1] if lines else "recorder failed")[:200]
                except Exception as exc:
                    err = f"{type(exc).__name__}: {exc}"
                finally:
                    self.proc = None
                rec = None
                if ok and not stop_evt.is_set():
                    self.emit_threadsafe({"type": "decode_status", "state": "decoding", "ch": ch,
                                          "band": chd["band"], "mhz": mhz, "index": idx,
                                          "total": len(ALL_CHANNELS), "sweep": sweep})
                    try:
                        rec = a24.analyze_channel(ch, mhz, Path(cf32), do_ofdm=True, do_dsss=True)
                    except Exception as exc:
                        err = f"decode: {type(exc).__name__}: {exc}"
                for pth in (cf32, os.path.splitext(cf32)[0] + ".json"):
                    try:
                        if os.path.isfile(pth):
                            os.remove(pth)
                    except OSError:
                        pass
                if stop_evt.is_set():
                    break
                if rec is None:
                    err_msg = {
                        "type": "channel", "band": chd["band"], "ch": ch, "mhz": mhz,
                        "center_mhz": round(center_hz / 1e6, 3),
                        "rms_dbfs": None, "noise_dbfs": None, "max1ms_dbfs": None,
                        "activity_db": None, "events": 0, "frac_above": 0.0,
                        "active": False, "index": idx, "total": len(ALL_CHANNELS),
                        "sweep": sweep, "dwell_s": snap_s, "snapshot": True, "error": err,
                    }
                    self.remember_channel(err_msg)
                    self.emit_threadsafe(err_msg)
                    continue
                en = rec.get("energy") or {}
                rms = en.get("rms_dbfs")
                noise = en.get("noise_p10_dbfs")
                max1 = en.get("max_1ms_dbfs")
                events = int(en.get("burst_events") or 0)
                frac = float(en.get("frac_above_6db") or 0.0)
                act_db = en.get("activity_db")
                active = bool((rms is not None and noise is not None and rms > noise + 6.0)
                              or (max1 is not None and noise is not None and max1 > noise + 12.0 and events >= 3))
                rec["active"] = active
                rec["active_energy"] = active
                latest[ch] = rec
                ch_msg = {
                    "type": "channel", "band": chd["band"], "ch": ch, "mhz": mhz,
                    "center_mhz": round(center_hz / 1e6, 3),
                    "rms_dbfs": round(rms, 2) if rms is not None else None,
                    "noise_dbfs": round(noise, 2) if noise is not None else None,
                    "max1ms_dbfs": round(max1, 2) if max1 is not None else None,
                    "activity_db": round(act_db, 2) if act_db is not None else None,
                    "events": events, "frac_above": round(frac, 4),
                    "active": active, "index": idx, "total": len(ALL_CHANNELS),
                    "sweep": sweep, "dwell_s": snap_s, "snapshot": True,
                    "decode_s": rec.get("elapsed_s"),
                    "frames": rec.get("n_frames", 0),
                    "frames_dsss": rec.get("n_frames_dsss", 0),
                    "frames_ofdm": rec.get("n_frames_ofdm", 0),
                }
                self.remember_channel(ch_msg)
                self.emit_threadsafe(ch_msg)
                recs = [latest[k] for k in sorted(latest)]
                agg = a24.aggregate(recs)
                doc = {
                    "generated_utc": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                    "tool": "wifi_live_web snapshot-decode", "source_dir": outdir,
                    "rate_hz": 20e6, "channel_width_hz": 20e6,
                    "live": {"uri": self.args.uri, "seconds": snap_s, "sweep": sweep,
                             "channels_done": len(latest), "total": len(ALL_CHANNELS)},
                    "channels": recs, **agg,
                }
                try:
                    tmp = live_path + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(doc, f, ensure_ascii=False, indent=1)
                    os.replace(tmp, live_path)
                except OSError as exc:
                    self.last_error = f"live_channel_info write: {exc}"
                self.emit_threadsafe({"type": "channel_info", "data": channel_info_state(),
                                      "decode_status": "ok", "ch": ch, "sweep": sweep})

    def _acq_antsdr_survey(self, rate: float, stop_evt: threading.Event):
        """Continuous iio_readdev stream; retune LO per channel and dwell --survey-dwell s."""
        chunk = int(round(rate * FRAME_S))
        chunk_bytes = chunk * 4
        iio = os.path.join(self.args.iio_dir, IIO_READDEV)
        cmd = [
            iio, "-u", self.args.uri, "-T", "15000", "-b", "262144",
            "cf-ad9361-lpc", "voltage0", "voltage1",
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        self.proc = proc
        fd = proc.stdout.fileno()

        iio_dir = Path(self.args.iio_dir)
        dwell_blocks = max(1, int(round(self.args.survey_dwell / FRAME_S)))
        settle_blocks = max(1, int(round(0.10 / FRAME_S)))
        try:
            sweep = 0
            while not stop_evt.is_set():
                sweep += 1
                self.survey_sweep = sweep
                aborted = False
                for idx, chd in enumerate(ALL_CHANNELS):
                    if stop_evt.is_set():
                        aborted = True
                        break
                    self.survey_idx = idx
                    center_hz = chd["mhz"] * 1e6
                    self.center_hz = center_hz
                    try:
                        iio_attr(iio_dir, self.args.uri, "altvoltage0", "frequency", str(int(center_hz)))
                    except Exception as exc:
                        self.last_error = f"retune failed: {exc}"
                        aborted = True
                        break
                    for _ in range(settle_blocks):
                        if _read_cf32_block(fd, proc, chunk_bytes, stop_evt) is None:
                            aborted = True
                            break
                    if aborted:
                        break
                    rolling = collections.deque(maxlen=ROLLING_WINDOWS)
                    for _ in range(dwell_blocks):
                        seg = _read_cf32_block(fd, proc, chunk_bytes, stop_evt)
                        if seg is None:
                            aborted = True
                            break
                        self.emit_threadsafe(self._frame_message(seg, center_hz, rate, rolling))
                    if aborted:
                        break
                    rr = np.fromiter(rolling, dtype=np.float64, count=len(rolling))
                    noise_db = float(np.percentile(rr, 10))
                    max_db = float(rr.max())
                    rms_db = float(10.0 * np.log10(np.mean(10.0 ** (rr / 10.0)) + 1e-30))
                    above = rr > (noise_db + 6.0)
                    edges = np.diff(np.concatenate(([0], above.astype(np.int8), [0])))
                    events = int(np.sum(edges == 1))
                    frac = float(np.mean(above))
                    active = bool(rms_db > noise_db + 6.0 or (max_db > noise_db + 12.0 and events >= 3))
                    ch_msg = {
                        "type": "channel",
                        "band": chd["band"], "ch": chd["ch"], "mhz": chd["mhz"],
                        "center_mhz": round(center_hz / 1e6, 3),
                        "rms_dbfs": round(rms_db, 2),
                        "noise_dbfs": round(noise_db, 2),
                        "max1ms_dbfs": round(max_db, 2),
                        "activity_db": round(max_db - noise_db, 2),
                        "events": events, "frac_above": round(frac, 4),
                        "active": active,
                        "index": idx, "total": len(ALL_CHANNELS), "sweep": sweep,
                        "dwell_s": self.args.survey_dwell,
                    }
                    self.remember_channel(ch_msg)
                    self.emit_threadsafe(ch_msg)
                if aborted or stop_evt.is_set():
                    if not stop_evt.is_set():
                        self.last_error = self.last_error or "survey stream stopped unexpectedly"
                    break
        finally:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.stdout.close()
                proc.stderr.close()
            except Exception:
                pass
            if self.proc is proc:
                self.proc = None

    def _frame_message(self, x: np.ndarray, center_hz: float, rate: float, rolling: deque) -> dict:
        rate = float(int(rate)) if abs(rate - round(rate)) < 1 else rate
        chunk = len(x)
        nwin = int(round(rate * WIN_MS / 1000.0))
        # 1 ms windows
        nw = chunk // nwin
        xw = x[: nw * nwin].reshape(nw, nwin)
        p_win = (xw.real.astype(np.float32) ** 2 + xw.imag.astype(np.float32) ** 2).mean(axis=1)
        env_db = 10.0 * np.log10(p_win.astype(np.float64) + 1e-30)
        rolling.extend(float(v) for v in env_db)

        # average spectrum: 1024-pt FFT, 4 bins summed -> 256 bins, dBFS/bin
        nfr = chunk // NFFT
        xf = x[: nfr * NFFT].reshape(nfr, NFFT)
        w = np.hanning(NFFT).astype(np.float32)
        F = np.fft.fft(xf * w, axis=1)
        P = F.real.astype(np.float32) ** 2 + F.imag.astype(np.float32) ** 2
        P = np.fft.fftshift(P, axes=1).mean(axis=0)
        p256 = (P.reshape(SPEC_BINS, NFFT // SPEC_BINS).sum(axis=1) / (float(np.sum(w.astype(np.float64) ** 2)) * NFFT))
        spec_db = 10.0 * np.log10(p256.astype(np.float64) + 1e-30)

        rr = np.fromiter(rolling, dtype=np.float64, count=len(rolling))
        noise_db = float(np.percentile(rr, 10))
        max_db = float(rr.max())
        rms_db = float(10.0 * np.log10(np.mean(10.0 ** (rr / 10.0)) + 1e-30))
        above = rr > (noise_db + 6.0)
        edges = np.diff(np.concatenate(([0], above.astype(np.int8), [0])))
        events = int(np.sum(edges == 1))
        frac = float(np.mean(above))
        active = bool(rms_db > noise_db + 6.0 or (max_db > noise_db + 12.0 and events >= 3))
        return {
            "type": "frame",
            "t": round(time.time(), 3),
            "center_mhz": round(center_hz / 1e6, 3),
            "span_mhz": round(rate / 1e6, 3),
            "rms_dbfs": round(rms_db, 2),
            "noise_dbfs": round(noise_db, 2),
            "max1ms_dbfs": round(max_db, 2),
            "activity_db": round(max_db - noise_db, 2),
            "events": events,
            "frac_above": round(frac, 4),
            "rolling_s": round(len(rolling) * WIN_MS / 1000.0, 2),
            "active": active,
            "nfft_bins": SPEC_BINS,
            "spectrum_db": [round(float(v), 1) for v in spec_db],
            "envelope_db": [round(float(v), 1) for v in env_db],
        }


def ble_identifiers_state() -> dict | None:
    """Latest BLE Remote ID scan result (out/identifiers_ble.json), if any."""
    p = Path(HERE, "out", "identifiers_ble.json")
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def channel_info_state() -> dict:
    """Compact summary of the latest decoded-channel report (live snapshot or air_2g4 file)."""
    outdir = Path(HERE, "out")
    live = outdir / "live_channel_info.json"
    files = sorted(outdir.glob("air_2g4_*.json"))
    chosen = None
    if live.exists() and (not files or live.stat().st_mtime >= files[-1].stat().st_mtime):
        chosen = live
    elif files:
        chosen = files[-1]
    if chosen is None:
        return {"available": False, "note": "нет out/live_channel_info.json или out/air_2g4_*.json"}
    path = chosen
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"available": False, "error": f"{path.name}: {exc}"}
    is_live = path.name == "live_channel_info.json"
    live_meta = data.get("live") or {}
    channels = []
    for ch in data.get("channels", []):
        ssids: set[str] = set()
        bssids: set[str] = set()
        probes: set[str] = set()
        hidden = 0
        for fr in ch.get("frames", []):
            ts = fr.get("type_subtype")
            if ts in ("mgmt/beacon", "mgmt/probe_resp"):
                ss = fr.get("ssid")
                if ss:
                    ssids.add(ss)
                else:
                    hidden += 1
                b = fr.get("bssid") or fr.get("addr3") or fr.get("addr2")
                if b:
                    bssids.add(b)
            elif ts == "mgmt/probe_req" and fr.get("addr2"):
                probes.add(fr["addr2"])
        ofdm = ch.get("ofdm") or {}
        ofs = ofdm.get("stats") or {}
        dsss = ch.get("dsss") or {}
        dss = dsss.get("stats") or {}
        energy = ch.get("energy") or {}
        channels.append({
            "ch": ch.get("channel"), "mhz": ch.get("center_mhz"),
            "active": bool(ch.get("active")), "active_energy": bool(ch.get("active_energy")),
            "rms_dbfs": energy.get("rms_dbfs"), "activity_db": energy.get("activity_db"),
            "frames": ch.get("n_frames", 0), "frames_ofdm": ch.get("n_frames_ofdm", 0),
            "frames_dsss": ch.get("n_frames_dsss", 0),
            "ofdm_stf": ofs.get("n_stf_candidates", 0), "ofdm_fcs_ok": ofs.get("n_fcs_ok", 0),
            "dsss_bursts": dss.get("n_bursts", 0), "dsss_fcs_ok": dss.get("n_fcs_ok", 0),
            "type_counts": ch.get("type_counts") or {},
            "ssids": sorted(ssids), "bssids": sorted(bssids),
            "hidden_beacons": hidden, "probe_clients": sorted(probes),
            "narrowband": ch.get("narrowband") or {},
            "wideband": ch.get("wideband") or {},
        })
    networks = []
    for n in data.get("networks", []):
        rsn = n.get("rsn") or {}
        akm = rsn.get("akm_suites") or []
        networks.append({
            "bssid": n.get("bssid"), "ssids": n.get("ssids") or [],
            "ds_channels": n.get("ds_channels") or [], "channels": n.get("channels") or [],
            "count": n.get("count", 0), "beacon_count": n.get("beacon_count", 0),
            "probe_resp_count": n.get("probe_resp_count", 0),
            "best_preamble_dbfs": n.get("best_preamble_dbfs"),
            "akm": akm, "wpa": n.get("wpa"), "wmm": bool(n.get("wmm")),
            "ht": bool(n.get("ht")), "vht": bool(n.get("vht")),
            "privacy": bool(n.get("privacy")),
            "beacon_interval_tu": n.get("beacon_interval_tu"),
            "phy": n.get("phy"),
        })
    probes = []
    for p in data.get("probe_requests", []):
        probes.append({"sa": p.get("sa"), "ssids": p.get("ssids") or [],
                       "channels": p.get("channels") or [], "count": p.get("count", 0)})
    remote_ids = []
    for r in (data.get("remote_ids") or []):
        if isinstance(r, dict):
            r = dict(r)
            r.setdefault("transport", "wifi")
            r.setdefault("source", "wifi_beacon_ie")
        remote_ids.append(r)
    ble_doc = ble_identifiers_state()
    ble_summary = None
    if ble_doc:
        for r in (ble_doc.get("remote_ids") or []):
            if isinstance(r, dict):
                r = dict(r)
                r["transport"] = "ble"
                r.setdefault("source", "ble_remoteid")
                remote_ids.append(r)
        ble_summary = {
            "generated_utc": ble_doc.get("generated_utc"),
            "captured": ble_doc.get("captured"),
            "channels": [
                {"channel_index": c.get("channel_index"), "center_mhz": c.get("center_mhz"),
                 "rms_dbfs": c.get("rms_dbfs"),
                 "packets": len(c.get("packets") or []),
                 "n_crc_ok": (c.get("stats") or {}).get("n_crc_ok")}
                for c in (ble_doc.get("channels") or [])
            ],
            "caveats": ble_doc.get("caveats") or [],
        }
    return {
        "available": True, "source_file": path.name, "live": is_live,
        "generated_utc": data.get("generated_utc"),
        "live_meta": live_meta if is_live else None,
        "source_dir": data.get("source_dir"),
        "channels": channels, "networks": networks, "probes": probes,
        "remote_ids": remote_ids,
        "ble": ble_summary,
        "totals": data.get("totals") or {},
    }


def main():
    args = get_args()
    wanted = {b.strip() for b in str(args.bands).split(",") if b.strip()}
    if wanted and wanted != {"2.4", "5"}:
        global ALL_CHANNELS
        ALL_CHANNELS = [c for c in ALL_CHANNELS if c["band"] in wanted]
    engine = LiveEngine(args)
    app = FastAPI(title="Wi-Fi energy survey (live)")

    @app.on_event("startup")
    async def _startup():
        engine.loop = asyncio.get_running_loop()

    @app.on_event("shutdown")
    async def _shutdown():
        try:
            await engine.stop(notify=False)
        except Exception:
            pass

    @app.get("/")
    async def index():
        return FileResponse(os.path.join(HERE, "wifi_live.html"), media_type="text/html")

    @app.get("/api/channels")
    async def api_channels():
        return JSONResponse({"channels": ALL_CHANNELS, "default_mhz": args.center_mhz,
                             "source": args.source})

    @app.get("/api/survey")
    async def api_survey():
        return JSONResponse(engine.survey_state())

    @app.get("/api/channel_info")
    async def api_channel_info():
        return JSONResponse(channel_info_state())

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        await ws.accept()
        q: asyncio.Queue = asyncio.Queue(maxsize=300)
        engine.clients[ws] = q
        await ws.send_json(engine.status_msg())

        async def sender():
            try:
                while True:
                    msg = await q.get()
                    await ws.send_json(msg)
            except Exception:
                pass

        send_task = asyncio.create_task(sender())
        try:
            while True:
                cmd = await ws.receive_json()
                c = (cmd or {}).get("cmd")
                if c == "start":
                    ch = cmd.get("channel_mhz")
                    await engine.start(float(ch) if ch is not None else None)
                elif c == "survey":
                    await engine.start_survey()
                elif c == "stop":
                    await engine.stop()
                elif c == "set_channel":
                    ch = cmd.get("channel_mhz")
                    if ch is not None:
                        await engine.start(float(ch))
                elif c == "status":
                    await ws.send_json(engine.status_msg())
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            send_task.cancel()
            engine.clients.pop(ws, None)

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
