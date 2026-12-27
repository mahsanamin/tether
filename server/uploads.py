"""Media helpers: classify uploads and (optionally) transcribe voice notes.

Still photos are processed before storage. Transcription is a media transform (audio
to text), never interpretation, and is off by default in favour of client-side
Web Speech. Server-side Whisper is enabled with `voice = whisper` and requires
the optional extra: `uv sync --extra whisper`.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import Request
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartParser

from server import photos
from server.room_file_types import InvalidFile, file_extension, media_type, safe_name
from server.room_file_upload import bounded_body
from server.room_records import Invalid

_whisper_model = None


async def receive(request: Request, maximum: int) -> tuple[bytes, str, str, str]:
    """Cap the multipart stream before it can fill memory or temporary disk."""
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise ValueError

    async def stream() -> AsyncIterator[bytes]:
        try:
            async for chunk in bounded_body(request, maximum + 65536):
                yield chunk
        except Invalid as exc:
            if exc.code == "limit":
                raise OverflowError from exc
            raise

    parser = MultiPartParser(request.headers, stream(), max_files=1, max_fields=1)
    parser.spool_max_size = min(maximum, photos.MAX_INPUT) + 65536
    form = await parser.parse()
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise ValueError
        data = await file.read(maximum + 1)
        if len(data) > maximum:
            raise OverflowError
        return (
            data,
            file.filename or "",
            file.content_type or "",
            str(form.get("kind", "")),
        )
    finally:
        await form.close()


# MIME types safe to serve inline (the browser renders them as media, not code).
# Anything else (HTML, SVG, scripts, unknown) is served as a download instead, to
# avoid stored XSS on tether's own origin.
INLINE_MIMES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "audio/webm",
    "audio/ogg",
    "audio/mpeg",
    "audio/wav",
    "audio/mp4",
    "audio/x-m4a",
}


def safe_mime(mime: str) -> str:
    """Keep known-inline-safe types; downgrade everything else to a download.

    Strips any `;codecs=...` parameter, since MediaRecorder sends e.g.
    `audio/webm;codecs=opus`.
    """
    base = (mime or "").split(";")[0].strip().lower()
    return base if base in INLINE_MIMES else "application/octet-stream"


def classify(data: bytes, name: str, mime: str, requested: str) -> tuple[str, str, str]:
    """Only a voice recording can opt into audio playback and transcription."""
    if not data:
        raise InvalidFile("Choose a nonempty file.")
    base = mime.partition(";")[0].strip().lower()
    # Older clients uploaded SVG without a kind. Keep that opaque download
    # contract without retaining an active filename or using an image preview.
    if (
        not requested
        and base == "image/svg+xml"
        and name.lower().endswith(".svg")
        and data.lstrip().lower().startswith(b"<svg")
    ):
        safe_name(name[:-4] + ".bin")
        return "file", "download.bin", "application/octet-stream"
    name = safe_name(name)
    actual = media_type(name, mime, data)
    if actual.startswith("image/") or requested == "image" or base.startswith("image/"):
        return "image", name, actual
    if requested in ("", "audio") and safe_mime(mime).startswith("audio/"):
        return "audio", name, safe_mime(mime)
    return "file", name, actual


def save_audio(root: Path, name: str, data: bytes) -> Path:
    path = root / f"{uuid.uuid4().hex}.{file_extension(name)}"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
    return path


def transcribe_audio(path: str) -> str | None:
    """Return a transcript for an audio file, or None if disabled/unavailable.

    Synchronous and potentially slow; call it via asyncio.to_thread.
    """
    global _whisper_model
    if os.environ.get("TETHER_VOICE", "browser") != "whisper":
        return None
    try:
        from faster_whisper import WhisperModel
    except Exception:
        return None
    if _whisper_model is None:
        _whisper_model = WhisperModel(os.environ.get("TETHER_WHISPER_MODEL", "base"))
    segments, _ = _whisper_model.transcribe(path)
    text = " ".join(s.text for s in segments).strip()
    return text or None
