#!/usr/bin/env python3
"""Render pictures for the Wi-Fi energy survey verification.

Reads the 30.72 MSPS verification captures and the channel survey JSON, writes:
  wifi_spectrogram_24_5.png  - waterfall (spectrogram) for 2.4 GHz and 5 GHz captures
                               + 1 ms in-band power envelopes (zoom 0..500 ms)
  wifi_channel_survey.png    - per-channel RMS bar charts (2.4 GHz ch 1-13, 5 GHz ch 36-165)

Run:
  python visualize_wifi_survey.py
"""

from __future__ import annotations

import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

HERE = os.path.dirname(os.path.abspath(__file__))
VERIFY_DIR = os.path.join(HERE, "recordings", "wifi_verify_20261228")
CAP_24 = os.path.join(VERIFY_DIR, "wifi_24_2437_30.72.cf32")
CAP_5 = os.path.join(VERIFY_DIR, "wifi_5_5785_30.72.cf32")
SURVEY_JSON = os.path.join(HERE, "recordings", "wifi_survey_20261228T093558Z", "survey_results.json")

FS = 30.72e6
plt.rcParams["axes.unicode_minus"] = False


def load_cf32(path):
    return np.memmap(path, dtype="<f4", mode="r").astype(np.float32).view(np.complex64)


def waterfall(x, fs, fc_mhz, nperseg=1024, hop=512, frames_per_col=80, block_cols=50):
    """Return (freq_mhz, time_s, power_db[freq, time])."""
    n = len(x)
    total_frames = (n - nperseg) // hop + 1
    total_cols = total_frames // frames_per_col
    w = np.hanning(nperseg).astype(np.float32)
    out = np.zeros((total_cols, nperseg), dtype=np.float32)
    for c0 in range(0, total_cols, block_cols):
        cw = min(block_cols, total_cols - c0)
        start = c0 * frames_per_col * hop
        nframes = cw * frames_per_col
        stop = start + (nframes - 1) * hop + nperseg
        seg = np.asarray(x[start:stop])
        frames = sliding_window_view(seg, nperseg)[::hop][:nframes]
        for j in range(cw):
            fr = frames[j * frames_per_col:(j + 1) * frames_per_col] * w
            S = np.fft.fftshift(np.fft.fft(fr, axis=1), axes=1)
            out[c0 + j] = np.mean(S.real.astype(np.float32) ** 2 + S.imag.astype(np.float32) ** 2, axis=0)
    f = np.fft.fftshift(np.fft.fftfreq(nperseg, 1.0 / fs)) / 1e6 + fc_mhz
    t = (np.arange(total_cols) + 0.5) * frames_per_col * hop / fs
    pdb = 10.0 * np.log10(out + 1e-30).T  # freq x time
    return f, t, pdb


def band_envelope(x, fs, f_band, f_tune, half_bw=10e6, win_ms=1.0, chunk_wins=48, margin_wins=4):
    """In-band power per 1 ms window (dBFS)."""
    nwin = int(round(fs * win_ms / 1000.0))
    chunk = chunk_wins * nwin
    margin = margin_wins * nwin
    N = chunk + 2 * margin
    f = np.fft.fftfreq(N, d=1.0 / fs)
    mask = np.abs(f - (f_band - f_tune)) <= half_bw
    nwins_total = len(x) // nwin
    pw = np.zeros(nwins_total, dtype=np.float64)
    for w0 in range(0, nwins_total, chunk_wins):
        cw = min(chunk_wins, nwins_total - w0)
        start = w0 * nwin - margin
        seg = np.zeros(N, dtype=np.complex128)
        a = max(start, 0)
        b = min(start + N, len(x))
        seg[a - start:b - start] = x[a:b]
        y = np.fft.ifft(np.fft.fft(seg) * mask)
        valid = y[margin:margin + cw * nwin]
        pw[w0:w0 + cw] = (valid.real ** 2 + valid.imag ** 2).reshape(cw, nwin).mean(axis=1)
    t = (np.arange(nwins_total) + 0.5) * win_ms
    return t, 10.0 * np.log10(pw + 1e-30)


def make_spectrogram_figure():
    f24, t24, p24 = waterfall(load_cf32(CAP_24), FS, 2437.0)
    f5, t5, p5 = waterfall(load_cf32(CAP_5), FS, 5785.0)

    # 1 ms envelopes (recompute on the same captures)
    x24 = load_cf32(CAP_24)
    t_e, e24 = band_envelope(x24, FS, 2437e6, 2437e6)
    del x24
    x5 = load_cf32(CAP_5)
    t_e5, e5 = band_envelope(x5, FS, 5785e6, 5785e6)
    del x5

    fig = plt.figure(figsize=(16, 12), constrained_layout=True)
    gs = fig.add_gridspec(3, 2, height_ratios=[1.15, 1.15, 1.0])

    cmap = "magma"
    ax = fig.add_subplot(gs[0, :])
    vmin, vmax = np.percentile(p24, 15), np.percentile(p24, 99.7)
    im = ax.imshow(p24, origin="lower", aspect="auto", extent=[f24[0], f24[-1], t24[0], t24[-1]],
                   cmap=cmap, vmin=vmin, vmax=vmax)
    ax.set_title("2.4 ГГц: водопад 2421.6–2452.4 МГц (центр 2437 МГц, 30.72 MSPS, 2 с) — видны перекрывающиеся Wi‑Fi сети")
    ax.set_ylabel("Время, с")
    cb = fig.colorbar(im, ax=ax, pad=0.01)
    cb.set_label("Мощность (дБ, отн.)")
    for ch, fch in [(3, 2422), (4, 2427), (5, 2432), (6, 2437), (7, 2442), (8, 2447), (9, 2452)]:
        ax.axvline(fch, color="white", ls=":", lw=0.8, alpha=0.55)
        ax.text(fch, t24[-1] * 0.985, f"к.{ch}", color="white", ha="center", va="top", fontsize=8,
                bbox=dict(facecolor="black", alpha=0.45, edgecolor="none", pad=1.5))

    ax = fig.add_subplot(gs[1, :])
    vmin, vmax = np.percentile(p5, 15), np.percentile(p5, 99.8)
    im = ax.imshow(p5, origin="lower", aspect="auto", extent=[f5[0], f5[-1], t5[0], t5[-1]],
                   cmap=cmap, vmin=vmin, vmax=vmax)
    ax.set_title("5 ГГц: водопад 5769.6–5800.4 МГц (центр 5785 МГц, 30.72 MSPS, 2 с) — редкие всплески Wi‑Fi на канале 157")
    ax.set_ylabel("Время, с")
    ax.set_xlabel("Частота, МГц")
    cb = fig.colorbar(im, ax=ax, pad=0.01)
    cb.set_label("Мощность (дБ, отн.)")
    ax.axvspan(5775, 5795, color="cyan", alpha=0.10)
    ax.axvline(5775, color="cyan", ls="--", lw=1.0)
    ax.axvline(5795, color="cyan", ls="--", lw=1.0)
    ax.axvline(5785, color="cyan", ls=":", lw=1.0)
    ax.text(5785, t5[-1] * 0.97, "Wi‑Fi канал 157: 5775–5795 МГц (центр 5785)", color="cyan", ha="center", va="top", fontsize=9,
            bbox=dict(facecolor="black", alpha=0.55, edgecolor="none", pad=2))

    # envelopes zoom 0..500 ms
    for ax, t, e, title, color in [
        (fig.add_subplot(gs[2, 0]), t_e, e24, "2.4 ГГц, канал 6 (2437 МГц ±10 МГц): мощность в 1‑мс окнах", "#f08c00"),
        (fig.add_subplot(gs[2, 1]), t_e5, e5, "5 ГГц, канал 157 (5785 МГц ±10 МГц): мощность в 1‑мс окнах", "#22b8cf"),
    ]:
        sel = t <= 500
        noise = np.percentile(e, 10)
        ax.plot(t[sel], e[sel], color=color, lw=1.4)
        ax.axhline(noise + 6.0, color="red", ls="--", lw=1.0, label="порог шум + 6 дБ")
        ax.set_xlim(0, 500)
        ax.set_xlabel("Время, мс")
        ax.set_ylabel("Мощность, dBFS")
        ax.set_title(title, fontsize=10)
        ax.grid(alpha=0.25)
        ax.legend(loc="upper right", fontsize=8)

    out = os.path.join(VERIFY_DIR, "wifi_spectrogram_24_5.png")
    fig.savefig(out, dpi=140)
    plt.close(fig)
    print("saved", out)


def make_survey_figure():
    d = json.load(open(SURVEY_JSON, encoding="utf-8"))
    res = [r for r in d["results"] if r.get("ok")]

    fig, axes = plt.subplots(2, 1, figsize=(15, 8.5), gridspec_kw={"height_ratios": [1.0, 1.15]})
    for ax, band, title in [
        (axes[0], "2.4", "2.4 ГГц: RMS по 20‑МГц каналам 1–13 (шумовая база −73.3 dBFS)"),
        (axes[1], "5", "5 ГГц: RMS по 20‑МГц каналам 36–165 (шумовая база −74.9 dBFS)"),
    ]:
        rows = sorted([r for r in res if r["band"] == band], key=lambda r: r["channel"])
        vals = [r["rms_dbfs"] for r in rows]
        base = float(np.percentile(vals, 10))
        labels = [f"{r['channel']}\n{r['center_mhz']:.0f}" for r in rows]
        colors = ["#e8590c" if r.get("active") else "#adb5bd" for r in rows]
        x = np.arange(len(rows))
        bars = ax.bar(x, [v - (-84.0) for v in vals], bottom=-84.0, color=colors, edgecolor="black", linewidth=0.4)
        ax.set_xticks(x, labels, fontsize=7.5 if band == "5" else 8.5)
        ax.set_ylabel("RMS, dBFS")
        ax.set_ylim(-84, -56 if band == "2.4" else -68)
        ax.axhline(base, color="green", ls="--", lw=1.0, label=f"шумовая база {base:.1f} dBFS")
        ax.axhline(base + 6.0, color="red", ls=":", lw=1.0, label=f"порог +6 дБ = {base+6.0:.1f} dBFS")
        ax.set_title(title)
        ax.grid(axis="y", alpha=0.3)
        ax.legend(loc="lower right", fontsize=8)
        for i, r in enumerate(rows):
            if r.get("active") or (band == "5" and r["channel"] in (149, 153, 157, 161)):
                ax.text(x[i], r["rms_dbfs"] + 0.25, f"{r['rms_dbfs']:.1f}", ha="center", va="bottom", fontsize=7.5,
                        color="#c92a2a" if r.get("active") else "#495057", fontweight="bold" if r.get("active") else "normal")
    axes[1].set_xlabel("Wi‑Fi канал / центр, МГц")
    fig.suptitle("Пассивный энергетический обзор Wi‑Fi каналов (ANTSDR Rev.C, 0.5 с/канал, 15.36 MSPS, gain 40 дБ, 28.12.2026 09:35 UTC)", fontsize=11)
    fig.tight_layout(rect=[0, 0, 1, 0.96])
    out = os.path.join(VERIFY_DIR, "wifi_channel_survey.png")
    fig.savefig(out, dpi=140)
    plt.close(fig)
    print("saved", out)


if __name__ == "__main__":
    make_spectrogram_figure()
    make_survey_figure()
