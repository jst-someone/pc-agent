"""On-device iPhone-style Log-Mel + Subsequence DTW voiceprint & phonetic cadence scorer (numpy only)."""
from __future__ import annotations

import json
from pathlib import Path
import threading
from typing import Any

import numpy as np

DEFAULT_VOICEPRINT_PATH = Path.home() / ".remote_pc_wake_print.json"
SAMPLE_RATE = 16000
N_FFT = 512
WIN_LEN = 400  # 25 ms
HOP_LEN = 160  # 10 ms
N_MELS = 12


def _mel_filterbank(sample_rate: int = SAMPLE_RATE, n_fft: int = N_FFT, n_mels: int = N_MELS) -> np.ndarray:
    f_min = 200.0
    f_max = min(7200.0, sample_rate * 0.48)
    mel_min = 2595.0 * np.log10(1.0 + f_min / 700.0)
    mel_max = 2595.0 * np.log10(1.0 + f_max / 700.0)
    mels = np.linspace(mel_min, mel_max, n_mels + 2)
    hz = 700.0 * (10.0 ** (mels / 2595.0) - 1.0)
    bins = np.floor((n_fft + 1) * hz / sample_rate).astype(int)
    n_freqs = n_fft // 2 + 1
    fb = np.zeros((n_mels, n_freqs), dtype=np.float32)
    for m in range(1, n_mels + 1):
        left, center, right = int(bins[m - 1]), int(bins[m]), int(bins[m + 1])
        center = max(center, left + 1)
        right = max(right, center + 1)
        for k in range(max(0, left), min(n_freqs, center)):
            fb[m - 1, k] = (k - left) / float(center - left)
        for k in range(max(0, center), min(n_freqs, right)):
            fb[m - 1, k] = (right - k) / float(right - center)
    return fb


_FB_CACHE = _mel_filterbank()
_WIN_CACHE = np.hamming(WIN_LEN).astype(np.float32)


def extract_log_mel_features(pcm16: bytes, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Extracts trimmed, mean-normalized 12-band log-mel frames (T x 12 float32)."""
    if len(pcm16) < WIN_LEN * 2:
        return np.zeros((0, N_MELS), dtype=np.float32)
    sig = np.frombuffer(pcm16[: len(pcm16) - (len(pcm16) % 2)], dtype=np.int16).astype(np.float32)
    peak = float(np.max(np.abs(sig))) if sig.size else 0.0
    if peak < 120.0:
        return np.zeros((0, N_MELS), dtype=np.float32)
    sig = sig / max(peak, 1e-4)

    n_frames = 1 + (len(sig) - WIN_LEN) // HOP_LEN
    if n_frames <= 3:
        return np.zeros((0, N_MELS), dtype=np.float32)

    idx = np.arange(WIN_LEN)[None, :] + (np.arange(n_frames) * HOP_LEN)[:, None]
    frames = sig[idx] * _WIN_CACHE[None, :]
    frame_rms = np.sqrt(np.mean(frames * frames, axis=1))
    # Trim leading/trailing silence to isolate spoken word boundaries cleanly
    active = np.where(frame_rms >= max(0.04, 0.14 * float(np.max(frame_rms))))[0]
    if active.size < 6:
        return np.zeros((0, N_MELS), dtype=np.float32)
    frames = frames[int(active[0]) : int(active[-1]) + 1]

    spec = np.abs(np.fft.rfft(frames, n=N_FFT, axis=1)).astype(np.float32)
    power = (spec * spec) + 1e-8
    mel = np.log1p(power @ _FB_CACHE.T)
    mel = mel - np.mean(mel, axis=0, keepdims=True)
    norms = np.linalg.norm(mel, axis=1, keepdims=True) + 1e-6
    return (mel / norms).astype(np.float32)


def dtw_cosine_similarity(seq_a: np.ndarray, seq_b: np.ndarray) -> float:
    """Computes normalized DTW cosine similarity [0.0..1.0] between two (T x D) Mel sequences."""
    ta, tb = int(seq_a.shape[0]), int(seq_b.shape[0])
    if ta < 6 or tb < 6:
        return 0.0
    ratio = ta / float(tb)
    if ratio < 0.50 or ratio > 1.95:
        return 0.0
    sim_mat = np.clip(seq_a @ seq_b.T, -1.0, 1.0)
    cost = 1.0 - sim_mat
    dp = np.full((ta + 1, tb + 1), np.inf, dtype=np.float32)
    dp[0, 0] = 0.0
    for i in range(1, ta + 1):
        c_row = cost[i - 1]
        for j in range(1, tb + 1):
            dp[i, j] = c_row[j - 1] + min(dp[i - 1, j], dp[i, j - 1], dp[i - 1, j - 1])
    path_norm = float(ta + tb) * 0.58
    avg_cost = float(dp[ta, tb]) / max(1.0, path_norm)
    return float(max(0.0, min(1.0, 1.0 - avg_cost)))


class VoicePrintStore:
    """Persistent user-trained 'Hey Onyx' / 'Onyx' Log-Mel template store."""

    def __init__(self, path: Path | None = None, *, threshold: float = 0.72) -> None:
        self.path = path or DEFAULT_VOICEPRINT_PATH
        self.threshold = float(threshold)
        self._lock = threading.Lock()
        self._templates: list[np.ndarray] = []
        self.load()

    def count(self) -> int:
        with self._lock:
            return len(self._templates)

    def clear(self) -> None:
        with self._lock:
            self._templates.clear()
        if self.path.exists():
            try:
                self.path.unlink()
            except Exception:
                pass

    def load(self) -> int:
        loaded: list[np.ndarray] = []
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                for item in raw.get("templates", []):
                    arr = np.asarray(item, dtype=np.float32)
                    if arr.ndim == 2 and arr.shape[1] == N_MELS and arr.shape[0] >= 6:
                        loaded.append(arr)
            except Exception:
                loaded = []
        with self._lock:
            self._templates = loaded[-6:]
            return len(self._templates)

    def add_sample_pcm16(self, pcm16: bytes, sample_rate: int = SAMPLE_RATE) -> bool:
        feat = extract_log_mel_features(pcm16, sample_rate=sample_rate)
        if feat.shape[0] < 10:
            return False
        with self._lock:
            self._templates = (self._templates + [feat])[-6:]
            self._save_locked()
        return True

    def _save_locked(self) -> None:
        try:
            payload: dict[str, Any] = {
                "version": 1,
                "n_mels": N_MELS,
                "templates": [np.round(t, 4).tolist() for t in self._templates],
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(self.path)
        except Exception:
            pass

    def match(self, pcm16: bytes, sample_rate: int = SAMPLE_RATE) -> float:
        with self._lock:
            tmpls = list(self._templates)
        if not tmpls:
            return 0.0
        cand = extract_log_mel_features(pcm16, sample_rate=sample_rate)
        if cand.shape[0] < 8:
            return 0.0
        # Evaluate full window plus trailing ~0.9s slice so both "Hey Onyx" and "Hey Onyx <cmd>" match
        slices = [cand]
        if cand.shape[0] > 95:
            slices.append(cand[:95])
            slices.append(cand[-95:])
        best = 0.0
        for s in slices:
            for t in tmpls:
                sim = dtw_cosine_similarity(s, t)
                if sim > best:
                    best = sim
        return best
