"""Check the home screen icons through the same links a browser uses."""

from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from PIL import Image

from server.main import app


class IconLinks(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.links: dict[str, dict[str, str]] = {}
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "link":
            link = {key: value for key, value in attrs if value is not None}
            rel = link.get("rel", "")
            if rel in ("apple-touch-icon", "icon", "manifest"):
                assert rel not in self.links
                self.links[rel] = link


def check_png(client: TestClient, url: str, size: int) -> None:
    response = client.get(url)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "no-cache, must-revalidate"
    with Image.open(BytesIO(response.content)) as image:
        assert image.format == "PNG"
        assert image.size == (size, size)
        image.verify()
    with Image.open(BytesIO(response.content)) as image:
        image.load()
        # The green tools cross in the middle of the dark, rounded square.
        rgba = image.convert("RGBA")
        assert rgba.getpixel((size // 2, size // 2)) == (0, 255, 102, 255)
        assert rgba.getpixel((size // 2, size // 8)) == (2, 10, 6, 255)
        assert rgba.getpixel((0, 0))[3] == 0


def test_apple_touch_icon_and_svg_favicon() -> None:
    with TestClient(app) as client:
        links = IconLinks(client.get("/").text).links
        favicon = links["icon"]
        assert favicon["type"] == "image/svg+xml"
        assert urlsplit(favicon["href"]).path == "/icon.svg"
        assert client.get(favicon["href"]).headers["content-type"] == "image/svg+xml"
        apple = links["apple-touch-icon"]
        assert apple["sizes"] == "180x180"
        assert apple["type"] == "image/png"
        check_png(client, apple["href"], 180)


def test_manifest_icons() -> None:
    with TestClient(app) as client:
        links = IconLinks(client.get("/").text).links
        response = client.get(links["manifest"]["href"])
        assert response.headers["content-type"] == "application/manifest+json"
        icons = {icon["sizes"]: icon for icon in response.json()["icons"]}
        assert icons["any"]["src"] == "/icon.svg"
        assert icons["any"]["type"] == "image/svg+xml"
        for size in (192, 512):
            icon = icons[f"{size}x{size}"]
            assert icon["type"] == "image/png"
            check_png(client, icon["src"], size)
