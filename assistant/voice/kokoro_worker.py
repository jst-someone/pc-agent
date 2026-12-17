"""Resident Kokoro-82M TTS subprocess worker (runs inside the Kokoro Python 3.10-3.12 venv).

Reads JSON-line commands from stdin and emits JSON-line status events on stdout:
- {"cmd": "warmup", "lang_code": "a"}
- {"cmd": "speak", "id": "...", "text": "...", "voice": "af_heart", "lang_code": "a", "speed": 1.0}
- {"cmd": "synthesize_pcm", "id": "...", "text": "...", "voice": "af_heart", "lang_code": "a", "speed": 1.0}
- {"cmd": "stop"}
- {"cmd": "quit"}
"""
from __future__ import annotations

import base64
import json
import os
import queue
import sys
import threading

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

SAMPLE_RATE = 24000
REPO_ID = "hexgrad/Kokoro-82M"

_CMD_QUEUE: queue.Queue[dict] = queue.Queue()
_STOP_EVENT = threading.Event()
_MODEL_LOCK = threading.Lock()
_SHARED_MODEL = None
_PIPELINES: dict[str, object] = {}


def _emit(payload: dict) -> None:
    try:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def _get_pipeline(lang_code: str):
    global _SHARED_MODEL
    import torch
    from kokoro import KModel, KPipeline

    with _MODEL_LOCK:
        if _SHARED_MODEL is None:
            device = "cuda" if torch.cuda.is_available() else "cpu"
            _SHARED_MODEL = KModel(repo_id=REPO_ID).to(device).eval()
        if lang_code not in _PIPELINES:
            _PIPELINES[lang_code] = KPipeline(
                lang_code=lang_code,
                repo_id=REPO_ID,
                model=_SHARED_MODEL,
            )
        return _PIPELINES[lang_code]


def _synth_audio(text: str, *, voice: str, lang_code: str, speed: float):
    import numpy as np

    pipe = _get_pipeline(lang_code)
    chunks = []
    for result in pipe(text, voice=voice, speed=speed):
        if _STOP_EVENT.is_set():
            return None
        if getattr(result, "audio", None) is not None:
            chunks.append(result.audio.detach().cpu().numpy())
    if not chunks:
        return None
    return np.concatenate(chunks).astype(np.float32, copy=False)


def _play_audio(audio) -> None:
    import sounddevice as sd

    block = 2400  # 100 ms blocks for fast barge-in stop
    idx = 0
    with sd.OutputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32") as stream:
        while idx < len(audio) and not _STOP_EVENT.is_set():
            end = min(len(audio), idx + block)
            stream.write(audio[idx:end].reshape(-1, 1))
            idx = end


def _stdin_reader() -> None:
    while True:
        raw_line = sys.stdin.readline()
        if not raw_line:
            break
        line = raw_line.strip()
        if not line:
            continue
        try:
            cmd = json.loads(line)
        except Exception:
            continue
        op = cmd.get("cmd")
        if op == "stop":
            _STOP_EVENT.set()
            try:
                import sounddevice as sd
                sd.stop()
            except Exception:
                pass
            _emit({"event": "stopped", "id": cmd.get("id", "")})
            continue
        if op == "speak":
            # Newer speak supersedes pending ones cleanly
            _STOP_EVENT.set()
            try:
                import sounddevice as sd
                sd.stop()
            except Exception:
                pass
        _CMD_QUEUE.put(cmd)
        if op == "quit":
            break
    _CMD_QUEUE.put({"cmd": "quit"})


def main() -> int:
    # Pre-import PyTorch / Kokoro / SoundDevice on the main thread BEFORE starting
    # the stdin reader thread to prevent Windows CRT/import lock deadlocks while
    # sys.stdin.readline() blocks on an open pipe.
    import numpy as _np  # noqa: F401
    import sounddevice as _sd  # noqa: F401
    import torch as _torch  # noqa: F401
    from kokoro import KModel as _KModel, KPipeline as _KPipeline  # noqa: F401

    threading.Thread(target=_stdin_reader, daemon=True).start()
    _emit({"event": "booted"})
    while True:
        cmd = _CMD_QUEUE.get()
        op = cmd.get("cmd")
        if op == "quit":
            break
        req_id = str(cmd.get("id") or "")
        try:
            if op == "warmup":
                _STOP_EVENT.clear()
                _get_pipeline(str(cmd.get("lang_code") or "a"))
                _emit({"event": "ready", "id": req_id})
            elif op == "speak":
                _STOP_EVENT.clear()
                audio = _synth_audio(
                    str(cmd.get("text") or ""),
                    voice=str(cmd.get("voice") or "af_heart"),
                    lang_code=str(cmd.get("lang_code") or "a"),
                    speed=float(cmd.get("speed") or 1.0),
                )
                if audio is not None and not _STOP_EVENT.is_set():
                    _play_audio(audio)
                _emit({"event": "done", "id": req_id, "stopped": _STOP_EVENT.is_set()})
            elif op == "synthesize_pcm":
                _STOP_EVENT.clear()
                import numpy as np

                audio = _synth_audio(
                    str(cmd.get("text") or ""),
                    voice=str(cmd.get("voice") or "af_heart"),
                    lang_code=str(cmd.get("lang_code") or "a"),
                    speed=float(cmd.get("speed") or 1.0),
                )
                if audio is None or len(audio) == 0:
                    _emit({"event": "pcm_error", "id": req_id, "error": "empty_audio"})
                else:
                    pcm16 = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                    _emit({
                        "event": "pcm",
                        "id": req_id,
                        "sample_rate": SAMPLE_RATE,
                        "pcm_b64": base64.b64encode(pcm16).decode("ascii"),
                    })
        except Exception as exc:
            _emit({"event": "error", "id": req_id, "error": str(exc)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
