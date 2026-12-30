"""Shared synthetic-IQ helpers for tests (AWGN, QPSK source)."""
from __future__ import annotations

import numpy as np


def add_awgn(sig: np.ndarray, snr_db: float, rng, p_sig_ref: float | None = None) -> np.ndarray:
    """Add complex AWGN; snr_db = signal power / total noise power (ref: p_sig_ref)."""
    p_sig = float(np.mean(np.abs(sig) ** 2)) if p_sig_ref is None else float(p_sig_ref)
    sigma = np.sqrt(p_sig / (10.0 ** (snr_db / 10.0)) / 2.0)
    noise = (rng.standard_normal(len(sig)) + 1j * rng.standard_normal(len(sig))) * sigma
    return (sig + noise).astype(np.complex64)


def qpsk_source(rate_sps: int, n: int, rng) -> np.ndarray:
    """Random QPSK symbols upsampled by rate_sps (unit-ish power)."""
    nsym = n // rate_sps + 2
    sym = (rng.integers(0, 2, nsym) * 2 - 1) + 1j * (rng.integers(0, 2, nsym) * 2 - 1)
    up = np.zeros(nsym * rate_sps, dtype=np.complex128)
    up[::rate_sps] = sym
    return up[:n]


def awgn_noise(n: int, rng, sigma2: float = 1e-6) -> np.ndarray:
    """Complex white Gaussian noise with total power sigma2."""
    return (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * np.sqrt(sigma2 / 2)
