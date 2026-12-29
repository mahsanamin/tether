"""Bounded input for one complete owner note, before any persistent writes."""

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass

from fastapi import Request
from python_multipart import MultipartParser
from python_multipart.multipart import parse_options_header

from server import photos
from server import room_members as members
from server.room_file_types import InvalidFile, media_type, safe_name
from server.room_records import Invalid

MIB = 1024 * 1024


def limits(max_bytes: int) -> dict[str, int]:
    limit = min(photos.MAX_INPUT, max_bytes)
    return dict(files=5, file_bytes=limit, post_bytes=limit, days=14)


@dataclass(frozen=True)
class Upload:
    filename: str
    media_type: str
    data: bytes | bytearray
    source_digest: str

    @property
    def stored_name(self) -> str:
        if not self.media_type.startswith("image/"):
            return self.filename
        stem = self.filename.rpartition(".")[0] or self.filename
        suffix = ".png" if self.media_type == "image/png" else ".jpg"
        return stem[:116].rstrip(". ") + suffix


async def bounded_body(request: Request, maximum: int) -> AsyncIterator[bytes]:
    if (
        len(request.headers.getlist("content-length")) > 1
        or len(request.headers.getlist("content-type")) != 1
        or "content-encoding" in request.headers
    ):
        raise Invalid("Use one unencoded request body.")
    length = request.headers.get("content-length")
    if length is not None and not re.fullmatch("[0-9]{1,18}", length):
        raise Invalid("Invalid request length.")
    if length and int(length) > maximum:
        raise Invalid("The request is too large.", "limit")
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > maximum:
            raise Invalid("The request is too large.", "limit")
        if chunk:
            yield chunk
    if length and size != int(length):
        raise Invalid("The transfer was interrupted. Retry the same request.")


def _request_id(value: object) -> str:
    if not members.uuid_string(value):
        raise Invalid("Use a lowercase UUID for request_id.")
    return str(value)


async def confirmation(request: Request) -> str:
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "application/json"
    ):
        raise Invalid("Confirm removal with JSON.")
    raw = bytearray()
    async for chunk in bounded_body(request, 1024):
        raw.extend(chunk)

    def unique(pairs: list[tuple[str, object]]) -> dict:
        if len(pairs) != len(dict(pairs)):
            raise Invalid("Send each confirmation field once.")
        return dict(pairs)

    body = json.loads(raw, object_pairs_hook=unique)
    if (
        not isinstance(body, dict)
        or body.keys() != {"request_id", "confirmed"}
        or body["confirmed"] is not True
    ):
        raise Invalid("Confirm file removal first.")
    return _request_id(body["request_id"])


class _Parts:
    """Keep only the bounded fields and files. No provisional handles or paths."""

    def __init__(self, policy: dict[str, int], *, linked: bool = False) -> None:
        self.linked = linked
        self.policy = policy
        self.total = 0
        self.complete = False
        self.fields: dict[str, str] = {}
        self.files: list[tuple[str, str, bytearray]] = []
        self.headers: dict[bytes, bytes] = {}
        self.key = bytearray()
        self.value = bytearray()

    def header_field(self, data: bytes, start: int, end: int) -> None:
        self.key.extend(data[start:end])

    def header_value(self, data: bytes, start: int, end: int) -> None:
        self.value.extend(data[start:end])

    def header_end(self) -> None:
        key = bytes(self.key).lower()
        if key in self.headers or key not in (b"content-disposition", b"content-type"):
            raise Invalid("Unexpected upload header.")
        self.headers[key] = bytes(self.value)
        self.key.clear()
        self.value.clear()

    def headers_finished(self) -> None:
        kind, options = parse_options_header(self.headers.get(b"content-disposition"))
        self.field = options.get(b"name", b"").decode()
        self.part = bytearray()
        if kind != b"form-data":
            raise Invalid("Use multipart form data.")
        if self.field == "files" and b"filename" in options:
            if len(self.files) >= self.policy["files"]:
                raise Invalid("Attach up to five files.", "limit")
            self.files.append(
                (
                    options[b"filename"].decode(),
                    self.headers.get(b"content-type", b"").decode("ascii"),
                    self.part,
                )
            )
        elif (
            self.field not in ("request_id", "source_url" if self.linked else "text")
            or self.field in self.fields
            or b"filename" in options
        ):
            raise Invalid(
                "Send one request_id, source_url and file."
                if self.linked
                else "Send one request_id, optional text and files."
            )
        self.headers.clear()

    def part_data(self, data: bytes, start: int, end: int) -> None:
        size = len(self.part) + end - start
        if self.field == "files":
            self.total += end - start
            if (
                size > self.policy["file_bytes"]
                or self.total > self.policy["post_bytes"]
            ):
                raise Invalid(
                    "Reduce the file size or the total attachment size.", "limit"
                )
        elif size > (36 if self.field == "request_id" else 4 * 32768):
            raise Invalid("The request ID or caption is too long.")
        self.part.extend(memoryview(data)[start:end])

    def part_end(self) -> None:
        if self.field != "files":
            self.fields[self.field] = self.part.decode()
        elif not self.part:
            raise Invalid("Choose nonempty files.", "invalid_file")

    def end(self) -> None:
        self.complete = True

    def validate(self) -> list[Upload]:
        uploads: list[Upload] = []
        stored = 0
        for raw, claimed, data in self.files:
            try:
                if self.linked and raw.lower().endswith(".apk"):
                    # Only an explicitly linked Android build may use this suffix.
                    # Never open the package. It is always download only.
                    if not re.fullmatch(
                        r"[A-Za-z0-9][A-Za-z0-9._-]{0,115}\.apk", raw, re.I | re.ASCII
                    ) or not data.startswith(b"PK\x03\x04"):
                        raise InvalidFile(
                            "Choose an Android package with a plain name."
                        )
                    if safe_name(raw, linked_apk=True) != raw:
                        raise InvalidFile("Choose a plain filename for the package.")
                    name, mime = raw, "application/octet-stream"
                else:
                    name = safe_name(raw)
                    mime = media_type(name, claimed, data)
            except InvalidFile as exc:
                raise Invalid(str(exc), "invalid_file") from exc
            digest = hashlib.sha256(data).hexdigest()
            if any(u.filename == name and u.source_digest == digest for u in uploads):
                raise Invalid("Remove the duplicate attachment.", "duplicate_file")
            if mime.startswith("image/"):
                try:
                    photo = photos.convert(data)
                except ValueError as exc:
                    raise Invalid(photos.INVALID, "invalid_file") from exc
                data.clear()
                mime, data = photo.mime, photo.data
            stored += len(data)
            if (
                len(data) > self.policy["file_bytes"]
                or stored > self.policy["post_bytes"]
            ):
                raise Invalid("The processed images exceed the file limits.", "limit")
            uploads.append(Upload(name, mime, data, digest))
        return uploads


async def note(
    request: Request, policy: dict[str, int]
) -> tuple[str, str, list[Upload]]:
    mime, options = parse_options_header(request.headers.get("content-type"))
    boundary = options.get(b"boundary", b"")
    if mime != b"multipart/form-data" or not re.fullmatch(rb"[!-~]{1,70}", boundary):
        raise Invalid("Send files using multipart form data.")
    linked = "message_id" in request.path_params
    parts = _Parts(policy, linked=linked)
    parser = MultipartParser(
        boundary,
        {
            "on_header_field": parts.header_field,
            "on_header_value": parts.header_value,
            "on_header_end": parts.header_end,
            "on_headers_finished": parts.headers_finished,
            "on_part_data": parts.part_data,
            "on_part_end": parts.part_end,
            "on_end": parts.end,
        },
    )
    # Leave space for a UTF-8 caption, MIME headers and form boundaries.
    async for chunk in bounded_body(request, policy["post_bytes"] + 256 * 1024):
        parser.write(chunk)
    parser.finalize()
    # finalize() alone can silently accept a truncated final part.
    if not parts.complete or not parts.files:
        raise Invalid("Send at least one file and finish the upload.")
    rid = _request_id(parts.fields.get("request_id"))
    if linked:
        source = parts.fields.get("source_url", "")
        if len(parts.files) != 1 or not source or len(source) > 2048:
            raise Invalid("Send one source_url and one matching file.")
        return rid, source, await asyncio.to_thread(parts.validate)
    text = parts.fields.get("text", "")
    if text:
        members.plain_text(text)
    return rid, text, await asyncio.to_thread(parts.validate)
