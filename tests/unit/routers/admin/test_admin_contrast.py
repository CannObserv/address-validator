"""Text on every admin page meets 4.5:1, in both themes and hovered (#509).

There is no browser here, so this reads Tailwind's class names off the rendered
page and looks their colours up in the built CSS. What it can't see: placeholder
text, borders, focus rings, SVG, ``sr-only`` and ``aria-hidden`` text, a colour set
any way but by class, and states the mocked data doesn't reach. It treats every
element as hovered at once, which is stricter than a mouse.
"""

import math
import re
from collections.abc import Iterator
from functools import cache
from html.parser import HTMLParser
from itertools import product
from pathlib import Path
from typing import NamedTuple
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.exc import IntegrityError
from starlette.testclient import TestClient

from address_validator import main
from tests.unit.routers.admin._admin_pages import admin_data, admin_urls

MINIMUM = 4.5

_CSS = (Path(main.__file__).parent / "static/admin/css/tailwind.css").read_text()
_VARS = dict(re.findall(r"(--[\w-]+):\s*([^;}]+)", _CSS))
_VOID = {"meta", "link", "input", "br", "img", "hr"}
_UNSEEN = {"script", "style", "head", "svg"}
# Text classes that set a size or an alignment, not a colour, don't end like this.
_COLOUR_CLASS = re.compile(r"-(\d+(/\d+)?|white|black|co-(purple|green)[\w-]*)$")

Colour = tuple[float, float, float]


class Text(NamedTuple):
    ratio: float
    colour: str
    background: str
    text: str


def _oklch(lightness: float, chroma: float, hue: float) -> Colour:
    a, b = chroma * math.cos(math.radians(hue)), chroma * math.sin(math.radians(hue))
    l_ = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3
    linear = (
        4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
        -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
        -0.0041960863 * l_ - 0.7034186147 * m_ + 1.707614701 * s_,
    )
    r, g, bl = (
        255
        * min(1, max(0, 12.92 * x if x <= 0.0031308 else 1.055 * max(x, 0) ** (1 / 2.4) - 0.055))
        for x in linear
    )
    return r, g, bl


def _parse_colour(value: str) -> Colour | None:
    value = value.strip()
    if m := re.match(r"var\((--[\w-]+)", value):
        return _parse_colour(_VARS[m[1]]) if m[1] in _VARS else None
    if m := re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", value):
        digits = m[1] if len(m[1]) == 6 else "".join(c * 2 for c in m[1])
        return int(digits[:2], 16), int(digits[2:4], 16), int(digits[4:], 16)
    if m := re.match(r"rgba?\((\d+)[ ,]+(\d+)[ ,]+(\d+)", value):
        return int(m[1]), int(m[2]), int(m[3])
    if m := re.match(r"oklch\(([\d.]+)(%?) ([\d.]+) ([\d.]+)", value):
        return _oklch(float(m[1]) / (100 if m[2] else 1), float(m[3]), float(m[4]))
    return {"white": (255, 255, 255), "black": (0, 0, 0)}.get(value)


@cache
def _colour_of(cls: str, prop: str) -> Colour | None:
    """Look up what *cls* sets *prop* to in the built CSS."""
    selector = "." + re.sub(r"([^\w-])", r"\\\1", cls)
    for m in re.finditer(re.escape(selector) + r"(?=[{:, ])[^{}]*\{([^}]*)\}", _CSS):
        if found := re.search(rf"(?:^|;){prop}:([^;]+)", m[1]):
            return _parse_colour(found[1])
    return None


def _ratio(a: Colour, b: Colour) -> float:
    def luminance(colour: Colour) -> float:
        r, g, bl = (
            x / 255 / 12.92 if x / 255 <= 0.04045 else ((x / 255 + 0.055) / 1.055) ** 2.4
            for x in colour
        )
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl

    light, dark = sorted((luminance(a), luminance(b)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


class _Reader(HTMLParser):
    """Collects each piece of text with the colour and background it inherits."""

    def __init__(self, *, dark: bool, hover: bool) -> None:
        super().__init__()
        self.variants = ["", *["hover:"] * hover, *["dark:"] * dark]
        self.variants += ["dark:hover:"] * (dark and hover)
        self.stack = [((0.0, 0.0, 0.0), (255.0, 255.0, 255.0), "", "", False)]
        self.tags: list[str] = []
        self.found: list[Text] = []
        self.unresolved: set[str] = set()

    def _pick(
        self, classes: list[str], prefix: str, prop: str, inherited: tuple[Colour, str]
    ) -> tuple[Colour, str]:
        colour, name = inherited
        under = colour
        for variant, cls in product(self.variants, classes):
            bare = cls.removeprefix(variant)
            if not cls.startswith(variant + prefix) or ":" in bare:
                continue
            if value := _colour_of(cls, prop):
                colour, name = value, cls
            elif _COLOUR_CLASS.search(bare):
                self.unresolved.add(cls)
        if m := re.search(r"/(\d+)$", name if name != inherited[1] else ""):
            alpha = int(m[1]) / 100
            r, g, b = (alpha * x + (1 - alpha) * y for x, y in zip(colour, under, strict=True))
            colour = (r, g, b)
        return colour, name

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID:
            return
        given = dict(attrs)
        classes = (given.get("class") or "").split()
        colour, background, colour_name, background_name, unseen = self.stack[-1]
        background, background_name = self._pick(
            classes, "bg-", "background-color", (background, background_name)
        )
        colour, colour_name = self._pick(classes, "text-", "color", (colour, colour_name))
        unseen = (
            unseen or tag in _UNSEEN or "sr-only" in classes or given.get("aria-hidden") == "true"
        )
        self.tags.append(tag)
        self.stack.append((colour, background, colour_name, background_name, unseen))

    def handle_endtag(self, tag: str) -> None:
        while tag in self.tags:
            self.stack.pop()
            if self.tags.pop() == tag:
                break

    def handle_data(self, data: str) -> None:
        colour, background, colour_name, background_name, unseen = self.stack[-1]
        if data.strip() and not unseen:
            ratio = round(_ratio(colour, background), 2)
            self.found.append(Text(ratio, colour_name, background_name, data.strip()[:40]))


def _read(html: str, *, dark: bool, hover: bool) -> _Reader:
    reader = _Reader(dark=dark, hover=hover)
    reader.feed(html)
    return reader


@pytest.fixture(scope="module")
def pages(client: TestClient) -> Iterator[dict[str, str]]:
    """Every admin page: full, empty, and failed, with the status line both ways."""
    headers = {"X-ExeDev-UserID": "1", "X-ExeDev-Email": "admin@test.example.com"}
    found: dict[str, str] = {}
    for empty in (False, True):
        with admin_data(client, empty=empty):
            for url in admin_urls():
                found[f"{url} empty={empty}"] = client.get(url, headers=headers).text
    with admin_data(client):
        found["not found"] = client.get("/admin/nope", headers=headers).text
        with patch(
            "address_validator.routers.admin.batches.create_batch",
            AsyncMock(side_effect=IntegrityError("", {}, Exception())),
        ):
            for name, form in (("blank", {}), ("taken", {"slug": "a", "description": "b"})):
                response = client.post("/admin/batches/", data=form, headers=headers)
                found[f"create form, {name}"] = response.text
        announced = client.get("/admin/audit/", headers={**headers, "HX-Request": "true"}).text
    original, client.app.state.engine = client.app.state.engine, None
    try:
        found["database down"] = client.get("/admin/", headers=headers).text
    finally:
        client.app.state.engine = original
    # The messages as they appear, inside the page: a success from a swap, a failure
    # from the template that status.js copies.
    found["announced"] = announced[announced.index('<p id="page-status"') :]
    assert "results, page 1 of 3" in found["announced"]
    assert '<template id="page-status-failed">' in found["not found"]
    yield found


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
@pytest.mark.parametrize("hover", [False, True], ids=["still", "hovered"])
def test_text_stands_out(pages: dict[str, str], dark: bool, hover: bool) -> None:
    too_low: dict[tuple, str] = {}
    unresolved: set[str] = set()
    checked = 0
    for name, html in pages.items():
        reader = _read(html, dark=dark, hover=hover)
        unresolved |= reader.unresolved
        checked += len(reader.found)
        for item in reader.found:
            if item.ratio < MINIMUM:
                too_low.setdefault(item[:3], f"{name}: {item.text!r}")
    assert checked >= 2400, "the sweep read less than it should"
    assert unresolved == set(), "no colour for these in the built CSS"
    assert too_low == {}


@pytest.mark.parametrize(
    ("dark", "background", "text"),
    [
        (False, "bg-white", "text-gray-400"),
        (False, "bg-white", "text-yellow-600"),
        (False, "bg-white", "text-amber-600"),
        (False, "bg-white", "text-green-600"),
        (True, "dark:bg-gray-800", "dark:text-gray-500"),
        (True, "dark:bg-gray-800", "dark:text-gray-600"),
    ],
)
def test_the_colours_500_replaced_would_fail(dark: bool, background: str, text: str) -> None:
    """Either too low, or gone from the built CSS, which test_text_stands_out also refuses."""
    html = f'<div class="{background}"><p class="{text}">x</p></div>'
    reader = _read(html, dark=dark, hover=False)
    assert reader.unresolved == {text} or reader.found[0].ratio < MINIMUM


def test_known_ratios() -> None:
    html = '<p class="bg-white text-red-700">x</p><p class="bg-white">y</p>'
    red, black = _read(html, dark=False, hover=False).found
    assert red.ratio == pytest.approx(6.47, abs=0.05)
    assert black.ratio == 21
