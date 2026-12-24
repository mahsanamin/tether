"""Bounded, metadata-free still images for all three upload paths.

Call from a worker thread. Only one full-resolution decode per process can
run at a time, including when a client disconnects during the conversion.
"""

import threading
from dataclasses import dataclass
from io import BytesIO
from zlib import crc32

from PIL import Image, ImageOps

MAX_PIXELS = 40_000_000
MAX_EDGE = 2048
MAX_INPUT = 25 * 1024 * 1024
MAX_OUTPUT = 8 * 1024 * 1024
FORMATS = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "webp": "webp", "gif": "gif"}
UNSUPPORTED = {"avif", "bmp", "heic", "heif", "tif", "tiff", "apng", "jxl"}
INVALID = "Choose a valid still PNG, JPEG, WebP or GIF image up to 40 megapixels."
_decode = threading.Lock()


@dataclass(frozen=True)
class Photo:
    data: bytes
    mime: str

    @property
    def extension(self) -> str:
        return "png" if self.mime == "image/png" else "jpg"


def detect(data: bytes | bytearray) -> str | None:
    """Recognize raster uploads even when named or labelled as generic files."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"avif", b"mif1"):
        return "unsupported"
    if data.startswith((b"II*\0", b"MM\0*", b"BM")) and len(data) >= 14:
        if not data.startswith(b"BM") or int.from_bytes(data[2:6], "little") == len(
            data
        ):
            return "unsupported"
    return None


def _dimensions(width: int, height: int) -> bool:
    return 0 < width * height <= MAX_PIXELS


def _png(data: bytes | bytearray) -> bool:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    pos = 8
    pixels = False
    while pos + 12 <= len(data):
        size = int.from_bytes(data[pos : pos + 4])
        tag = data[pos + 4 : pos + 8]
        end = pos + size + 8
        if end + 4 > len(data) or crc32(
            memoryview(data)[pos + 4 : end]
        ) != int.from_bytes(data[end : end + 4]):
            return False
        if pos == 8:
            if (
                tag != b"IHDR"
                or size != 13
                or not _dimensions(
                    int.from_bytes(data[16:20]), int.from_bytes(data[20:24])
                )
            ):
                return False
            if (
                data[24] not in (1, 2, 4, 8, 16)
                or data[25] not in (0, 2, 3, 4, 6)
                or data[26:28] != b"\0\0"
                or data[28] > 1
            ):
                return False
        elif tag in (b"IHDR", b"acTL"):
            return False
        elif tag == b"IDAT" and size:
            pixels = True
        elif tag == b"IEND":
            return pixels and size == 0 and end + 4 == len(data)
        pos = end + 4
    return False


def _jpeg(data: bytes | bytearray) -> bool:
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        return False
    pos = 2
    frame = False
    while pos + 4 < len(data) and data[pos] == 255:
        marker = data[pos + 1]
        if marker == 255:
            pos += 1
            continue
        length = int.from_bytes(data[pos + 2 : pos + 4])
        end = pos + 2 + length
        if length < 2 or end > len(data) - 2:
            return False
        if marker in (192, 193, 194):
            if length < 11 or length != 8 + 3 * data[pos + 9]:
                return False
            frame = _dimensions(
                int.from_bytes(data[pos + 5 : pos + 7]),
                int.from_bytes(data[pos + 7 : pos + 9]),
            )
        if marker == 218:
            return (
                frame
                and length >= 8
                and length == 6 + 2 * data[pos + 4]
                and end < len(data) - 2
            )
        pos = end
    return False


def _webp(data: bytes | bytearray) -> bool:
    if (
        not data.startswith(b"RIFF")
        or data[8:12] != b"WEBP"
        or int.from_bytes(data[4:8], "little") != len(data) - 8
    ):
        return False
    pos = 12
    frame = False
    while pos + 8 <= len(data):
        tag = data[pos : pos + 4]
        size = int.from_bytes(data[pos + 4 : pos + 8], "little")
        pos += 8
        if pos + size > len(data) or tag in (b"ANIM", b"ANMF"):
            return False
        if tag == b"VP8X":
            if (
                size != 10
                or data[pos] & 2
                or not _dimensions(
                    1 + int.from_bytes(data[pos + 4 : pos + 7], "little"),
                    1 + int.from_bytes(data[pos + 7 : pos + 10], "little"),
                )
            ):
                return False
        if tag == b"VP8 ":
            if frame or size <= 10 or data[pos + 3 : pos + 6] != b"\x9d\x01\x2a":
                return False
            frame = _dimensions(
                int.from_bytes(data[pos + 6 : pos + 8], "little") & 0x3FFF,
                int.from_bytes(data[pos + 8 : pos + 10], "little") & 0x3FFF,
            )
        if tag == b"VP8L":
            if frame or size <= 5 or data[pos] != 47:
                return False
            bits = int.from_bytes(data[pos + 1 : pos + 5], "little")
            frame = _dimensions((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
        pos += size + size % 2
    return frame and pos == len(data)


def _open(data: bytes | bytearray, kind: str, max_edge: int) -> Image.Image:
    valid = {"png": _png, "jpeg": _jpeg, "webp": _webp}
    if kind == "gif":
        if not data.endswith(b";"):
            raise ValueError(INVALID)
    elif kind not in valid or not valid[kind](data):
        raise ValueError(INVALID)
    image = Image.open(BytesIO(data), formats=(kind.upper(),))
    if (
        not _dimensions(*image.size)
        or max(image.size) > max_edge
        or getattr(image, "is_animated", False)
    ):
        image.close()
        raise ValueError(INVALID)
    image.load()
    return image


def _encode(rgb: Image.Image) -> Photo:
    # Start with a fresh RGB surface. Even PNG text chunks, ICC profiles,
    # camera coordinates and embedded thumbnails stay out of both encodings.
    rgb.info.clear()
    jpg = BytesIO()
    rgb.save(jpg, "JPEG", quality=60, subsampling=0, optimize=True)
    png = BytesIO()
    rgb.save(png, "PNG")
    if png.tell() < jpg.tell():
        return Photo(png.getvalue(), "image/png")
    return Photo(jpg.getvalue(), "image/jpeg")


def convert(data: bytes | bytearray) -> Photo:
    kind = detect(data)
    if not kind or len(data) > MAX_INPUT:
        raise ValueError(INVALID)
    try:
        with _decode, _open(data, kind, 32768) as image:
            ImageOps.exif_transpose(image, in_place=True)
            if image.mode in ("P", "1"):
                image = image.convert("RGBA")
            image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
            if image.has_transparency_data:
                alpha = image.convert("RGBA")
                rgb = Image.new("RGB", image.size, "white")
                rgb.paste(alpha, mask=alpha.getchannel("A"))
            else:
                rgb = image.convert("RGB")
            result = _encode(rgb)
            if len(result.data) > MAX_OUTPUT:
                raise ValueError(INVALID)
            return result
    except Exception as exc:
        # Invalid raster data and EXIF can raise several decoder-specific errors.
        raise ValueError(INVALID) from exc


def verify(data: bytes | bytearray, extension: str) -> None:
    """The connector validates the processed pixels without encoding again."""
    if extension not in ("png", "jpg") or not 0 < len(data) <= MAX_OUTPUT:
        raise ValueError(INVALID)
    try:
        with _decode, _open(data, FORMATS[extension], MAX_EDGE) as image:
            if image.mode != "RGB" or image.has_transparency_data:
                raise ValueError(INVALID)
    except Exception as exc:
        raise ValueError(INVALID) from exc
