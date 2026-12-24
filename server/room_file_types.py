"""Room upload names and format checks. Never decode pixels or unpack files."""

import re
import unicodedata
from zlib import crc32

from server.room_records import Invalid

BLOCKED = frozenset(
    """
    action app applescript appimage application appref-ms appx appxbundle appinstaller
    apk aab ax bat bash bundle cgi chm class cmd com command cpl crx csh deb desktop
    dll dmg docm dotm drv dylib ear efi exe fish gadget hlp hta htc htm html inf
    inetloc ins ipa isp jar js jse ksh ko lnk lua mht mhtml mjs cjs mpkg msc msi
    msix msixbundle msp mst node ocx otm phtml phar php php3 php4 php5 php7 php8
    pif pkg pl pm potm ppam ppsm pptm ps1 ps1xml ps2 ps2xml psc1 psc2 psd1 psm1
    py pyc pyo pyw pyz pyzw r rb reg rpm rscript run safariextz scf scpt scptd
    scr sct sh shtm shtml sldm so svg svgz sys tcl tcsh url vba vbe vbs vsix vxd
    war wasm webarchive webloc website workflow wsc wsf wsh xht xhtml xla xlam
    xll xlm xlsb xlsm xltm xpi zsh awk jmod
    """.split()
)
EXECUTABLE = (
    b"MZ",
    b"PE\0\0",
    b"ITSF",
    b"\x7fELF",
    b"\0asm",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"\xca\xfe\xba\xbf",
    b"\xbe\xba\xfe\xca",
    b"\xbf\xba\xfe\xca",
)
ACTIVE = re.compile(
    rb"<\s*(?:!doctype\s+html|(?:\w+:)?svg|html|head|body|script|iframe|object|"
    rb"embed|applet|meta|link|style|img|video|audio|form|\?php)\b",
    re.I,
)
TEXT = frozenset(
    """txt md csv json log yaml yml toml xml css ts tsx jsx java go rs c h
    cpp sql""".split()
)
IMAGES = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "webp": "webp"}
MAX_PIXELS = 40_000_000


def safe_name(name: str) -> str:
    """Bound the basename, preserving its suffix. Never accept a path or stream."""
    name = unicodedata.normalize("NFKC", name).strip().rstrip(". ")
    if not name or re.search(r"[/\\:\x00-\x1f\x7f]", name):
        raise Invalid("Choose a file with a plain filename.", "invalid_file")
    if any(part.strip().lower() in BLOCKED for part in name.split(".")[1:]):
        raise Invalid(
            "Scripts, active files and executables are blocked.", "invalid_file"
        )
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name).lstrip(". ")
    if re.match(r"^(con|prn|aux|nul|com\d|lpt\d) *(\.|$)", name, re.I):
        name = "_" + name
    if len(name) > 120:
        stem, dot, suffix = name.rpartition(".")
        if dot and len(suffix) <= 16:
            name = stem[: 119 - len(suffix)].rstrip(". ") + dot + suffix
        else:
            name = name[:120].rstrip(". ")
    if not name or name.rpartition(".")[2].lower() in BLOCKED:
        raise Invalid("Choose a different file type.", "invalid_file")
    return name


def _dimensions(width: int, height: int) -> bool:
    return 0 < width * height <= MAX_PIXELS


def _png(data: bytearray) -> bool:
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


def _jpeg(data: bytearray) -> bool:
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


def _webp(data: bytearray) -> bool:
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


def media_type(name: str, claimed: str, data: bytearray) -> str:
    """The request can disqualify a file but cannot authorize an inline MIME."""
    suffix = name.rpartition(".")[2].lower()
    mime = claimed.partition(";")[0].strip().lower()
    # Markup and shebangs can also be UTF-16 or UTF-32 in either byte order.
    probe = data.replace(b"\0", b"") if b"\0" in data else data
    if (
        data.startswith(EXECUTABLE)
        or re.search(
            r"html|svg|script|executable|msdownload|x-sh\b|wasm|x-dosexec|macroenabled",
            mime,
        )
        or re.match(rb"^(?:\xef\xbb\xbf|\xff\xfe|\xfe\xff)?\s*#!", probe)
        or ACTIVE.search(probe)
    ):
        raise Invalid(
            "Scripts, active files and executables are blocked.", "invalid_file"
        )
    if suffix in IMAGES:
        kind = IMAGES[suffix]
        if not {"png": _png, "jpeg": _jpeg, "webp": _webp}[kind](data):
            raise Invalid(
                "Choose a valid still PNG, JPEG or WebP image.", "invalid_file"
            )
        return "image/" + kind
    if suffix == "pdf" and not data.startswith(b"%PDF-"):
        raise Invalid("Check the PDF file header.", "invalid_file")
    if suffix in TEXT:
        try:
            plain = data.decode()
        except UnicodeDecodeError:
            plain = None
        if plain is None or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", plain):
            raise Invalid("Use readable UTF-8 text for this file.", "invalid_file")
    return "application/octet-stream"
