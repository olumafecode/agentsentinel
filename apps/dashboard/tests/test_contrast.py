"""The dashboard's colours meet WCAG AA contrast (US-22.4, NFR-12).

Each colour is checked on every background the pages draw it on. Text needs at least
4.5:1, the ratio for normal-sized text (WCAG 1.4.3); the focus outline and the field
borders need at least 3:1 (WCAG 1.4.11). The colours are read from the stylesheet,
so changing one there checks it again, and every colour the stylesheet names must be
listed here, so a new one cannot go unchecked.
"""

import re
from importlib.resources import files

import pytest

STYLESHEET = files("dashboard").joinpath("static/style.css").read_text(encoding="utf-8")
ROOT = re.search(r":root\s*\{(.*?)\}", STYLESHEET, flags=re.DOTALL)
VARIABLES = dict(re.findall(r"--([a-z-]+):\s*(#[0-9a-fA-F]{3,6})\s*;", ROOT.group(1)))
OUTSIDE_ROOT = STYLESHEET.replace(ROOT.group(0), "")
WHITE = "#fff"
"""The one colour written in the stylesheet itself: the page and the button labels."""

TEXT = [
    ("body text", "ink", "white"),
    ("text in the top bar, table headers and code blocks", "ink", "panel"),
    ("text inside a notice", "ink", "good-bg"),
    ("text inside a problem or the incident notice", "ink", "bad-bg"),
    ("hints, times and empty lists", "muted", "white"),
    ("the signed-in member's role in the top bar", "muted", "panel"),
    ("hints inside a notice", "muted", "good-bg"),
    ("hints inside a problem", "muted", "bad-bg"),
    ("links", "link", "white"),
    ("links in the menu", "link", "panel"),
    ("links inside a notice", "link", "good-bg"),
    ("links inside a problem", "link", "bad-bg"),
    ("button labels", "white", "link"),
    ("quiet button labels", "link", "white"),
    ("notices", "good-ink", "good-bg"),
    ("problems, the incident notice and its links", "bad-ink", "bad-bg"),
]
NON_TEXT = [
    ("the focus outline on a page", "focus", "white"),
    ("the focus outline in the top bar", "focus", "panel"),
    ("the focus outline next to a notice", "focus", "good-bg"),
    ("the focus outline next to a problem", "focus", "bad-bg"),
    ("field borders", "muted", "white"),
]
DECORATIVE = {"line"}
"""Rules between rows and around groups: nothing needs them to be seen or used, so
WCAG 1.4.11 does not ask for a ratio."""


def colour(name: str) -> str:
    return WHITE if name == "white" else VARIABLES[name]


def luminance(hex_colour: str) -> float:
    """Relative luminance, as WCAG 2.2 defines it."""
    digits = hex_colour.lstrip("#")
    if len(digits) == 3:
        digits = "".join(digit * 2 for digit in digits)
    channels = [int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first: str, second: str) -> float:
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_the_contrast_formula_matches_wcag():
    assert contrast("#000", "#fff") == pytest.approx(21)
    assert contrast("#777", "#777") == pytest.approx(1)
    assert contrast("#767676", "#fff") == pytest.approx(4.54, abs=0.01)


@pytest.mark.parametrize(("what", "foreground", "background"), TEXT)
def test_text_meets_aa(what, foreground, background):
    ratio = contrast(colour(foreground), colour(background))

    assert ratio >= 4.5, f"{what}: {ratio:.2f}:1"


@pytest.mark.parametrize(("what", "foreground", "background"), NON_TEXT)
def test_the_focus_outline_and_field_borders_meet_aa(what, foreground, background):
    ratio = contrast(colour(foreground), colour(background))

    assert ratio >= 3, f"{what}: {ratio:.2f}:1"


def test_every_colour_in_the_stylesheet_is_checked():
    checked = {
        name for pairs in (TEXT, NON_TEXT) for _, *pair in pairs for name in pair
    }

    assert set(VARIABLES) == (checked - {"white"}) | DECORATIVE
    for used in re.findall(r"var\(--([a-z-]+)\)", STYLESHEET):
        assert used in VARIABLES, f"--{used} is used but not defined"


def test_no_colour_is_written_outside_the_variables_but_white():
    written = {
        value.lower() for value in re.findall(r"#[0-9a-fA-F]{3,6}\b", OUTSIDE_ROOT)
    }

    assert written == {WHITE}
    assert not re.search(r"\brgba?\(|\bhsla?\(", STYLESHEET)
