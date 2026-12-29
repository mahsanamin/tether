"""Shared upload names and format checks. Never unpack archives."""

import re
import unicodedata

from server import photos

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


class InvalidFile(ValueError):
    """A file refused by the shared policy, with a public explanation."""


def safe_name(name: str, *, linked_apk: bool = False) -> str:
    """Bound the basename, preserving its suffix. Never accept a path or stream."""
    name = unicodedata.normalize("NFKC", name).strip().rstrip(". ")
    if not name or re.search(r"[/\\:\x00-\x1f\x7f]", name):
        raise InvalidFile("Choose a file with a plain filename.")
    parts = name.split(".")[1:]
    if linked_apk and name.lower().endswith(".apk"):
        parts = parts[:-1]
    if any(part.strip().lower() in BLOCKED for part in parts):
        raise InvalidFile("Scripts, active files and executables are blocked.")
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name).lstrip(". ")
    if re.match(r"^(con|prn|aux|nul|com\d|lpt\d) *(\.|$)", name, re.I):
        name = "_" + name
    if len(name) > 120:
        stem, dot, suffix = name.rpartition(".")
        if dot and len(suffix) <= 16:
            name = stem[: 119 - len(suffix)].rstrip(". ") + dot + suffix
        else:
            name = name[:120].rstrip(". ")
    suffix = name.rpartition(".")[2].lower()
    if not name or (suffix in BLOCKED and not (linked_apk and suffix == "apk")):
        raise InvalidFile("Choose a different file type.")
    return name


def media_type(name: str, claimed: str, data: bytes | bytearray) -> str:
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
        raise InvalidFile("Scripts, active files and executables are blocked.")
    actual = photos.detect(data)
    expected = photos.FORMATS.get(suffix)
    if suffix in photos.UNSUPPORTED or (expected and actual != expected):
        raise InvalidFile(photos.INVALID)
    if (suffix == "pdf" or mime == "application/pdf") and not data.startswith(b"%PDF-"):
        raise InvalidFile("Check the PDF file header.")
    if suffix in TEXT:
        try:
            plain = data.decode()
        except UnicodeDecodeError:
            plain = None
        if plain is None or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", plain):
            raise InvalidFile("Use readable UTF-8 text for this file.")
    if actual:
        return "image/" + actual
    return "application/octet-stream"


def file_extension(name: str) -> str:
    """Only a short suffix from a checked name may reach a generated path."""
    stem, _, suffix = name.lower().rpartition(".")
    return suffix if stem and re.fullmatch("[a-z0-9]{1,16}", suffix) else "bin"


def document(name: str, mime: str, data: bytes | bytearray) -> str:
    """Never let a raster bypass conversion through a terminal file request."""
    name = safe_name(name)
    if media_type(name, mime, data).startswith("image/") or mime.lower().startswith(
        "image/"
    ):
        raise InvalidFile(photos.INVALID)
    return file_extension(name)
