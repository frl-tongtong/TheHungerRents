import pytest
from bs4 import BeautifulSoup

from main import _provider_from_url, format_budget, parse_budget
from scraper import NOT_A_FLAT, extract_img, mentions_wbs, parse_baujahr, parse_preis, parse_zimmer, resolve_url


@pytest.mark.parametrize("text, expected", [
    ("1.100,50 €", 1100), ("1,100.50", 1100),
    ("1.649,00 EUR", 1649), ("365.21 €", 365), ("647,29 €", 647),
    ("1.100", 1100), ("1,100", 1100), ("850", 850),
    ("auf Anfrage", None), ("", None), (None, None), (".", None),
])
def test_parse_preis(text, expected):
    assert parse_preis(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("1100", 1100), ("1.100€", 1100), ("1,100", 1100), ("850,50", 850), ("850.50", 850),
    ("1.100,50", 1100), ("1,100.50", 1100), ("bis 900 Euro", 900),
    ("200", 200), ("199", None), ("5000", 5000), ("5001", None),
    ("viel", None), ("", None), ("1.2.3", None),
])
def test_parse_budget(text, expected):
    assert parse_budget(text) == expected


@pytest.mark.parametrize("value, expected", [(500, "500€"), (1100, "1.100€"), (99999, "egal")])
def test_format_budget(value, expected):
    assert format_budget(value) == expected


@pytest.mark.parametrize("text, expected", [
    ("3", 3), ("2 Räume", 2), ("2,0 Zi.", 2), ("2,5", 2), ("Studio", None), (None, None),
])
def test_parse_zimmer(text, expected):
    assert parse_zimmer(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("Baujahr: 1987 Verfügbar ab: 16.01.2027", 1987), ("Baujahr des Gebäudes 1972", 1972), ("Baujahr 2021", 2021),
    ("Baujahr des Gebäudes k.A. letzte Modernisierung 2015", None), ("Baujahr None", None), ("", None), (None, None),
])
def test_parse_baujahr(text, expected):
    assert parse_baujahr(text) == expected


@pytest.mark.parametrize("href, expected", [
    ("https://b.de/x", "https://b.de/x"), ("/x", "https://a.de/x"), ("x", "https://a.de/x"), ("", ""),
])
def test_resolve_url(href, expected):
    assert resolve_url(href, "https://a.de") == expected


@pytest.mark.parametrize("html, expected", [
    ('<img src="/a.jpg">', "https://a.de/a.jpg"),
    ('<img src="https://cdn.de/a.jpg">', "https://cdn.de/a.jpg"),
    ('<img data-src="/lazy.jpg">', "https://a.de/lazy.jpg"),
    ('<img src="data:image/gif;base64,xx">', None),
    ("<p>no image</p>", None),
])
def test_extract_img(html, expected):
    assert extract_img(BeautifulSoup(html, "html.parser"), "https://a.de") == expected


def test_mentions_wbs():
    assert mentions_wbs("Wohnberechtigungsschein erforderlich")
    assert not mentions_wbs("Plattenbau WBS 70")  # a building type, not the permit


@pytest.mark.parametrize("art, skipped", [("Stellplatz", True), ("Garage", True), ("Etagenwohnung", False)])
def test_not_a_flat(art, skipped):
    assert bool(NOT_A_FLAT.search(art)) is skipped


@pytest.mark.parametrize("url, expected", [
    ("https://www.wid-dresden.de/x", "WiD"),
    ("https://swg-dresden.de/apartment/x", "SWG"),
    ("https://www.wgs-dresden.de/x", "WGS"),
    ("https://www.wgaufbau-dresden.de/x", "Aufbau"),
    ("https://www.vonovia.de/x", "Vonovia"),
    ("https://www.wgf-freital.de/x", "WGF Freital"),
    ("https://www.gewo-freital.de/x", "gewo Freital"),
    ("https://wbv-coswig.ivm-professional.de/make_pdf/make_pdf.php?flat_id=1", "WBV Coswig"),
    ("https://immo.fio.de/x", "WIR Radebeul"),
    ("announce:2026-12-25", "Sonstige"),
])
def test_provider_from_url(url, expected):
    assert _provider_from_url(url) == expected
