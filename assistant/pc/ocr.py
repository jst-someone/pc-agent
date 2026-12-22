"""Phase 8.3: Pluggable OCR interface (Windows.Media.Ocr + gated cloud vision fallback)."""
from __future__ import annotations

from abc import ABC, abstractmethod
import json
import subprocess
import sys
from typing import Callable, Sequence

from assistant.audit import redact_otp, sanitize_untrusted_text
from assistant.pc.observation import OcrBlock


class OcrEngine(ABC):
    """Abstract OCR interface returning screen/frame text blocks.

    Implementations MUST NOT persist raw frames or OCR text to disk by default.
    """

    name: str = "base"

    @abstractmethod
    def available_languages(self) -> tuple[str, ...]:
        """Returns installed/supported OCR language tags (e.g. ('en-US', 'en-GB'))."""

    @abstractmethod
    def recognize(
        self,
        frame_bytes: bytes,
        *,
        language: str = "en-US",
        origin: tuple[int, int] = (0, 0),
    ) -> list[OcrBlock]:
        """Recognizes text blocks from in-memory image bytes."""


def wrap_ocr_untrusted(blocks: Sequence[OcrBlock], *, source: str = "ocr", max_chars: int = 3500) -> str:
    """Formats OCR output as untrusted data under the prompt-injection rule."""
    joined = "\n".join(blk.text for blk in blocks if blk.text.strip())
    return sanitize_untrusted_text(joined, source=source, max_chars=max_chars, redact_otp_codes=True)


class FakeOcrEngine(OcrEngine):
    """Deterministic in-memory OCR engine for unit and scenario tests."""

    name = "fake"

    def __init__(
        self,
        blocks: Sequence[OcrBlock] = (),
        *,
        languages: Sequence[str] = ("en-US", "en-GB"),
    ) -> None:
        self._blocks = list(blocks)
        self._languages = tuple(languages)
        self.calls: int = 0
        self.last_language: str = ""

    def set_blocks(self, blocks: Sequence[OcrBlock]) -> None:
        self._blocks = list(blocks)

    def available_languages(self) -> tuple[str, ...]:
        return self._languages

    def recognize(
        self,
        frame_bytes: bytes,
        *,
        language: str = "en-US",
        origin: tuple[int, int] = (0, 0),
    ) -> list[OcrBlock]:
        self.calls += 1
        self.last_language = language
        if not frame_bytes:
            return []
        ox, oy = origin
        out: list[OcrBlock] = []
        for blk in self._blocks:
            l, t, r, b = blk.rect
            out.append(
                OcrBlock(
                    text=redact_otp(blk.text),
                    rect=(l + ox, t + oy, r + ox, b + oy),
                    confidence=blk.confidence,
                    language=language or blk.language,
                )
            )
        return out


class WindowsMediaOcrEngine(OcrEngine):
    """Windows 11 built-in OCR (`Windows.Media.Ocr`) via lazy PowerShell WinRT bridge.

    No bundled ML models and zero disk writes: image bytes are piped over stdin as base64
    into a `MemoryStream` -> `BitmapDecoder` -> `OcrEngine`.
    """

    name = "windows_media_ocr"

    def __init__(self, *, timeout_s: float = 10.0) -> None:
        self._timeout_s = max(1.0, float(timeout_s))
        self._cached_langs: tuple[str, ...] | None = None

    def available_languages(self) -> tuple[str, ...]:
        if self._cached_langs is not None:
            return self._cached_langs
        if sys.platform != "win32":
            self._cached_langs = ()
            return ()
        script = (
            "[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null; "
            "$langs = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag }); "
            "$langs | ConvertTo-Json -Compress"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=self._timeout_s,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                self._cached_langs = ()
                return ()
            parsed = json.loads(proc.stdout.strip())
            if isinstance(parsed, str):
                self._cached_langs = (parsed,)
            elif isinstance(parsed, list):
                self._cached_langs = tuple(str(x) for x in parsed if x)
            else:
                self._cached_langs = ()
        except Exception:
            self._cached_langs = ()
        return self._cached_langs

    def recognize(
        self,
        frame_bytes: bytes,
        *,
        language: str = "en-US",
        origin: tuple[int, int] = (0, 0),
    ) -> list[OcrBlock]:
        if sys.platform != "win32" or not frame_bytes:
            return []
        import base64

        b64 = base64.b64encode(frame_bytes).decode("ascii")
        safe_lang = "".join(ch for ch in (language or "en-US") if ch.isalnum() or ch == "-")
        script = f"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Storage.Streams.DataWriter, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}})[0]
function Await($WinRtTask, $ResultType) {{
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}}

$b64 = [Console]::In.ReadToEnd().Trim()
$bytes = [Convert]::FromBase64String($b64)
$stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
$writer = New-Object Windows.Storage.Streams.DataWriter($stream)
$writer.WriteBytes($bytes)
$null = $writer.StoreAsync()
$stream.Seek(0)

$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$lang = New-Object Windows.Globalization.Language('{safe_lang}')
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if (-not $engine) {{ $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }}
if (-not $engine) {{ '[]'; exit 0 }}
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$items = @()
foreach ($line in $result.Lines) {{
    $minX = [double]::MaxValue; $minY = [double]::MaxValue; $maxX = 0.0; $maxY = 0.0
    foreach ($w in $line.Words) {{
        $r = $w.BoundingRect
        if ($r.X -lt $minX) {{ $minX = $r.X }}
        if ($r.Y -lt $minY) {{ $minY = $r.Y }}
        if (($r.X + $r.Width) -gt $maxX) {{ $maxX = $r.X + $r.Width }}
        if (($r.Y + $r.Height) -gt $maxY) {{ $maxY = $r.Y + $r.Height }}
    }}
    if ($minX -eq [double]::MaxValue) {{ continue }}
    $items += [PSCustomObject]@{{
        text = $line.Text
        l = [int][Math]::Floor($minX)
        t = [int][Math]::Floor($minY)
        r = [int][Math]::Ceiling($maxX)
        b = [int][Math]::Ceiling($maxY)
    }}
}}
$items | ConvertTo-Json -Compress
"""
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            input=b64,
            capture_output=True,
            text=True,
            timeout=self._timeout_s,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        try:
            raw = json.loads(proc.stdout.strip())
        except json.JSONDecodeError:
            return []
        rows = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
        ox, oy = origin
        out: list[OcrBlock] = []
        for row in rows:
            txt = redact_otp(str(row.get("text", "")))
            if not txt.strip():
                continue
            out.append(
                OcrBlock(
                    text=txt,
                    rect=(
                        int(row.get("l", 0)) + ox,
                        int(row.get("t", 0)) + oy,
                        int(row.get("r", 0)) + ox,
                        int(row.get("b", 0)) + oy,
                    ),
                    confidence=1.0,
                    language=safe_lang,
                )
            )
        return out


class CloudVisionOcrEngine(OcrEngine):
    """Fallback OCR delegating to a cloud vision model ONLY when `cloud_allowed=True`."""

    name = "cloud_vision_ocr"

    def __init__(
        self,
        vision_fn: Callable[[bytes, str], Sequence[OcrBlock]],
        *,
        cloud_allowed: bool = False,
    ) -> None:
        self._vision_fn = vision_fn
        self.cloud_allowed = bool(cloud_allowed)
        self.calls: int = 0

    def available_languages(self) -> tuple[str, ...]:
        return ("en-US", "hi-IN") if self.cloud_allowed else ()

    def recognize(
        self,
        frame_bytes: bytes,
        *,
        language: str = "en-US",
        origin: tuple[int, int] = (0, 0),
    ) -> list[OcrBlock]:
        if not self.cloud_allowed:
            raise PermissionError("cloud_ocr_disallowed")
        if not frame_bytes:
            return []
        self.calls += 1
        ox, oy = origin
        out: list[OcrBlock] = []
        for blk in self._vision_fn(frame_bytes, language):
            l, t, r, b = blk.rect
            out.append(
                OcrBlock(
                    text=redact_otp(blk.text),
                    rect=(l + ox, t + oy, r + ox, b + oy),
                    confidence=blk.confidence,
                    language=language or blk.language,
                )
            )
        return out
