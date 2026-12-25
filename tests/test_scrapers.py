"""Scrapers against small HTML/JSON samples.

SWG, Vonovia, WGF, gewo and WBV samples are trimmed from the live sites
(December 2026). WiD, WGS, Aufbau and the WIR flat had nothing online, so their
samples are written from the selectors in scraper.py: they protect the parsing
logic, but don't prove that it matches the real sites.
"""
import asyncio
import json
from html import escape

import httpx
import pytest

import scraper


def scrape(function):
    return asyncio.run(function())


def test_swg(web):
    web.add("https://swg-dresden.de/wohnungsangebote/", """
        <article class="apartment-card">
          <img src="/wp-content/apartment/a.png">
          <h3 class="apartment-card-title"><a href="https://swg-dresden.de/apartment/herzen-40/">
            Alexander-Herzen-Straße 40 / EG </a></h3>
          <ul class="apartment-facts">
            <li><span>Zimmer:</span><span>1</span></li>
            <li><span>Fläche:</span><span>29.96 m²</span></li>
            <li><span>Gesamtmiete:</span><span>365.21 €</span></li>
          </ul>
        </article>""")
    web.add("https://swg-dresden.de/apartment/herzen-40/", """
        <h1>Klotzsche - Wohnquartier Heideblick - Wohnberechtigungsschein pMW erforderlich</h1>
        <p>Baujahr: 1987</p>
        <footer>Postanschrift: Fechnerstraße 15 · 01139 Dresden</footer>""")
    assert scrape(scraper.scrape_swg) == [{
        "titel": "Alexander-Herzen-Straße 40 / EG", "preis": 365, "zimmer": 1, "groesse": "29.96",
        "bezirk": "Klotzsche, Dresden", "wbs": True, "anbieter": "SWG", "baujahr": 1987,
        "plz": "",  # not the 01139 of SWG's office in the footer
        "url": "https://swg-dresden.de/apartment/herzen-40/",
        "bild": "https://swg-dresden.de/wp-content/apartment/a.png",
    }]


def test_swg_keeps_listing_when_detail_page_fails(web):
    web.add("https://swg-dresden.de/wohnungsangebote/", """
        <article class="apartment-card"><h3 class="apartment-card-title"><a href="/apartment/x/">X</a></h3></article>""")
    web.add("https://swg-dresden.de/apartment/x/", httpx.ReadTimeout("slow"))
    [listing] = scrape(scraper.scrape_swg)
    assert (listing["bezirk"], listing["plz"], listing["wbs"]) == ("Dresden", "", False)


def vonovia_detail(rent, warm):
    data = escape(json.dumps({"rent": rent, "warmRent": warm, "constructionYear": "1959"}))
    return f'<div class="estate-detail-page" data-vonovia-data="{data}"></div>'


def test_vonovia_paginates_and_uses_warmmiete(web):
    base = "https://www.vonovia.de"
    items = [
        {"titel": f"Wohnung {i}", "plz": "01067", "ort": "Dresden OT Innere Altstadt", "preis": 922.43,
         "groesse": 95.49, "anzahl_zimmer": 4, "preview_img_url": "https://cdn.vonovia.de/a.jpg", "slug": f"flat-{i}"}
        for i in range(17)
    ]

    def listing_page(request):
        assert request.headers["X-VON-Search-Token"] == "tok"
        assert request.url.params["perimeter"] == "25"
        offset, limit = int(request.url.params["offset"]), int(request.url.params["limit"])
        return {"paging": {"info": {"count": 17}}, "results": items[offset:offset + limit]}

    web.add(f"{base}/api/real-estate/search-token", {"token": "tok", "ttl": 60})
    web.add(f"{base}/api/real-estate/list", listing_page)
    for i in range(17):
        web.add(f"{base}/zuhause-finden/immobilien/flat-{i}", vonovia_detail(922.43, 1327.43))

    listings = scrape(scraper.scrape_vonovia)
    assert len({l["url"] for l in listings}) == 17
    assert listings[0] == {
        "titel": "Wohnung 0", "preis": 1327, "zimmer": 4, "groesse": "95.49",
        "bezirk": "Dresden OT Innere Altstadt", "plz": "01067", "wbs": False, "anbieter": "Vonovia", "baujahr": 1959,
        "url": f"{base}/zuhause-finden/immobilien/flat-0", "bild": "https://cdn.vonovia.de/a.jpg",
    }


def test_wgf(web):
    base = "https://www.wgf-freital.de"
    web.add(f"{base}/wohnung-finden/suche/", f"""
        <article class="twentyone-article">
          <a class="twentyone-article-link" href="{base}/wohnungen/non-stop-wohnen"></a>
          <h3>Non - Stop Wohnen!</h3>
          <table><tr><th>Adresse:</th><td>Deubener Straße 15, 01705 Freital</td></tr>
            <tr><th>Stadtteil:</th><td>Döhlen</td></tr>
            <tr><th>Kaltmiete:</th><td>441,29 €</td></tr></table>
          <div class="twentyone-chip"><span>60,45 m²</span></div>
          <div class="twentyone-chip"><span>2 Räume</span></div>
        </article>
        <article class="twentyone-article">
          <a class="twentyone-article-link" href="{base}/wohnungen/gaestewohnung-1"></a>
        </article>""")
    web.add(f"{base}/wohnungen/non-stop-wohnen", """
        <p><strong>441,29 €</strong><br/>Kaltmiete</p><p><strong>647,29 €</strong><br/>Warmmiete</p><p>Baujahr</p><p>1932</p>""")
    assert scrape(scraper.scrape_wgf) == [{
        "titel": "Non - Stop Wohnen!", "preis": 647, "zimmer": 2, "groesse": "60,45",
        "bezirk": "Döhlen, Freital", "plz": "01705", "wbs": False, "anbieter": "WGF Freital", "bild": None, "baujahr": 1932,
        "url": f"{base}/wohnungen/non-stop-wohnen#deubener-stra-e-15-01705-freital",
    }]


def gewo_card(slug, ort, art="Wohnung"):
    return f"""
        <article class="immo-card"><div class="card-body">
          <div class="small">{ort} <span>• {art}</span></div>
          <h3><a href="/detail/{slug}"> Titel {slug} </a></h3>
          <div><div>Kaltmiete</div><div>514,00 €</div></div></div>
          <div class="card-footer"><span>57,8 m²</span><span>2,0 Zi.</span></div>
        </article>"""


def test_gewo(web):
    base = "https://www.gewo-freital.de"
    web.add(f"{base}/mieten/wohnungen-suchen",
            gewo_card("a", "Freital<span> – Zauckerode</span>") + gewo_card("b", "Wilsdruff")
            + gewo_card("c", "Freital", art="Stellplatz"))
    detail = "<li><span>Gesamtmiete (Warm)</span> <span>707,00 €</span></li><li>Baujahr <span>1977</span></li>"
    web.add(f"{base}/detail/a", detail)
    web.add(f"{base}/detail/b", detail + "<p>Wohnberechtigungsschein erforderlich</p>")
    a, b = scrape(scraper.scrape_gewo)
    assert a == {
        "titel": "Titel a", "preis": 707, "zimmer": 2, "groesse": "57,8", "bezirk": "Zauckerode, Freital",
        "plz": "", "wbs": False, "url": f"{base}/detail/a", "bild": None, "anbieter": "gewo Freital", "baujahr": 1977,
    }
    assert (b["bezirk"], b["wbs"]) == ("Wilsdruff", True)


def test_gewo_warns_about_more_pages(web, caplog):
    web.add("https://www.gewo-freital.de/mieten/wohnungen-suchen", "<span>• Seite 1 von 2</span>")
    scrape(scraper.scrape_gewo)
    assert "2 result pages" in caplog.text


def test_wbv(web):
    pdf = "https://wbv-coswig.ivm-professional.de/make_pdf/make_pdf.php?flat_id=3338"
    web.add("https://www.wbv-coswig.de/mietwohnungen-suchen/", f"""
        <div class="immo_aktive"><img src="https://wbv-coswig.ivm-professional.de/a.jpg">
          <h2>große 5-Raum-Neubauwohnung im Grünen<a href="{pdf}">| Exposé</a></h2>
          <p>Moritzburger Str. 75a/b • 01640 Coswig</p><p>Wohngebiet: Spitzgrund</p><p>Objektzustand: Saniert</p>
          <div><h3>1.218,00 EUR</h3><span>Nettokaltmiete</span></div>
          <div><h3>1.649,00 EUR</h3><span>Gesamtmiete</span></div>
          <div><h3>123 m²</h3><span>Wohnfläche</span></div>
          <div><h3>5</h3><span>Zimmer</span></div>
        </div>
        <div class="immo_show"><p><strong>Baujahr des Gebäudes</strong><br>1972</p></div>""", method="POST")
    assert scrape(scraper.scrape_wbv) == [{
        "titel": "große 5-Raum-Neubauwohnung im Grünen", "preis": 1649, "zimmer": 5, "groesse": "123",
        "bezirk": "Spitzgrund, Coswig", "plz": "01640", "wbs": False, "url": pdf,
        "bild": "https://wbv-coswig.ivm-professional.de/a.jpg", "anbieter": "WBV Coswig", "baujahr": 1972,
    }]


def test_wid(web):
    web.add("https://www.wid-dresden.de/vermietung-mietangebote.html", """
        <div class="mod_WIDLetList"><a class="entry" href="mietobjekt/1.html">
          <div class="col__title"><p>Schöne Wohnung<br>Musterweg 1, 01169 Dresden</p></div>
          <div class="col__info"><p>3 Zimmer<br>ca. 70,5 m²</p></div>
          <div class="symbols"><i class="symbol-wbs"></i></div></a></div>""")
    assert scrape(scraper.scrape_wid) == [{
        "titel": "Schöne Wohnung", "preis": None, "zimmer": 3, "groesse": "70,5",
        "bezirk": "Musterweg 1, 01169 Dresden", "plz": "01169", "wbs": True,
        "url": "https://www.wid-dresden.de/mietobjekt/1.html", "bild": None, "anbieter": "WiD",
    }]


def test_wgs_building_type_is_not_wbs(web):
    base = "https://www.wgs-dresden.de"
    web.add(f"{base}/objektsuche", """
        <div class="object_list"><div class="item"><h3>Wohnung im WBS 70</h3>
          <table><tr><td>Zimmeranzahl</td><td>3</td></tr><tr><td>Wohnfläche</td><td>58 m²</td></tr></table>
          <div class="price"><span class="big_price">612,00 €</span></div>
          <a href="/objektsuche/details/1">Details</a></div></div>""")
    web.add(f"{base}/objektsuche/details/1", '<script>var address = "Musterweg 1, 01219 Dresden";</script>')
    [listing] = scrape(scraper.scrape_wgs)
    assert (listing["preis"], listing["zimmer"], listing["groesse"]) == (612, 3, "58")
    assert (listing["plz"], listing["wbs"]) == ("01219", False)


def test_aufbau_uses_warmmiete_from_detail_page(web):
    base = "https://www.wgaufbau-dresden.de/objektsuche/wohnung/"
    web.add(base, """
        <section class="immo"><div class="immo-headline"><h3>2 Zimmer - Striesen<br>Helle Wohnung</h3></div>
          <a class="immo-liste-preis">341,43 €</a><div class="immo-info">Größe 50,1 m²</div>
          <div class="immo-button"><a href="expose-1/">Exposé</a></div></section>""")
    web.add(f"{base}expose-1/", """
        <table class="preis-info-tabelle">
          <tr><td class="preis-info-tabelle-left">Kaltmiete</td><td class="preis-info-tabelle-right">341,43 €</td></tr>
          <tr><td class="preis-info-tabelle-left">Warmmiete</td><td class="preis-info-tabelle-right">462,96 €</td></tr>
        </table>
        <div class="immo-details-table-row"><div class="cell-left">Adresse</div>
          <div class="cell-right">Musterweg 1, 01309 Dresden</div></div>""")
    [listing] = scrape(scraper.scrape_aufbau)
    assert (listing["titel"], listing["preis"], listing["zimmer"]) == ("Helle Wohnung", 462, 2)
    assert (listing["groesse"], listing["bezirk"], listing["plz"]) == ("50,1", "Striesen, Dresden", "01309")


def wir_tile(expose, art):
    return f"""<li class="fio-estate-list-tile"><span data-testid="estateLocation">Radebeul, {art}</span>
        <a class="fio-estate-link" href="/expose/{expose}"><span class="fio-estate-title">Titel</span></a>
        <span data-testid="priceBadge">Miete</span></li>"""


def test_wir_skips_parking(web):
    web.add(scraper.FIO_RADEBEUL, wir_tile("p1", "Stellplatz") + wir_tile("w1", "Etagenwohnung"))
    web.add("https://immo.fio.de/expose/w1", """
        <dl><dt>Kaltmiete</dt><dd>500 €</dd><dt>Warmmiete</dt><dd>700 €</dd>
        <dt>Zimmer</dt><dd>3</dd><dt>Wohnfläche</dt><dd>ca. 65 m²</dd></dl>
        <span property="schema:postalCode">01445</span>""")
    [listing] = scrape(scraper.scrape_wir)
    assert listing["url"] == "https://immo.fio.de/expose/w1"
    assert (listing["preis"], listing["zimmer"], listing["groesse"], listing["plz"]) == (700, 3, "65", "01445")


ENTRY_PAGES = {
    "scrape_wid": ("GET", "https://www.wid-dresden.de/vermietung-mietangebote.html"),
    "scrape_swg": ("GET", "https://swg-dresden.de/wohnungsangebote/"),
    "scrape_wgs": ("GET", "https://www.wgs-dresden.de/objektsuche"),
    "scrape_aufbau": ("GET", "https://www.wgaufbau-dresden.de/objektsuche/wohnung/"),
    "scrape_vonovia": ("GET", "https://www.vonovia.de/api/real-estate/search-token"),
    "scrape_wgf": ("GET", "https://www.wgf-freital.de/wohnung-finden/suche/"),
    "scrape_gewo": ("GET", "https://www.gewo-freital.de/mieten/wohnungen-suchen"),
    "scrape_wbv": ("POST", "https://www.wbv-coswig.de/mietwohnungen-suchen/"),
    "scrape_wir": ("GET", scraper.FIO_RADEBEUL),
}


@pytest.mark.parametrize("failure", [httpx.Response(500), httpx.ConnectError("down")], ids=["http500", "offline"])
@pytest.mark.parametrize("name", ENTRY_PAGES)
def test_unreachable_site_gives_empty_list(web, name, failure):
    method, url = ENTRY_PAGES[name]
    web.add(url, failure, method)
    assert scrape(getattr(scraper, name)) == []


# ── run_scraper ──────────────────────────────────────────────

@pytest.fixture
def landlords(monkeypatch):
    """Replace all scrapers; set landlords[name] to a list or an exception."""
    results = {}
    for name in ENTRY_PAGES:
        async def fake(name=name):
            result = results.get(name, [])
            if isinstance(result, Exception):
                raise result
            return result
        monkeypatch.setattr(scraper, name, fake)
    return results


def run():
    return asyncio.run(scraper.run_scraper("https://db.test", "test-key"))


def test_run_scraper_separates_new_from_seen(landlords, db):
    old = {"url": "https://swg/1", "anbieter": "SWG"}
    new = {"url": "https://wgf/1", "anbieter": "WGF Freital"}
    db.seen[old["url"]] = old
    landlords["scrape_swg"] = [old]
    landlords["scrape_wgf"] = [new, dict(new), {"url": "", "anbieter": "WGF Freital"}]

    new_listings, stats, current = run()
    assert new_listings == [new]
    assert current == [old, new]
    stats = {s["name"]: s for s in stats}
    assert list(stats) == scraper.SCRAPER_NAMES
    assert (stats["SWG"]["count"], stats["SWG"]["new_count"]) == (1, 0)
    assert (stats["WGF Freital"]["count"], stats["WGF Freital"]["new_count"]) == (3, 1)


def test_run_scraper_survives_a_crashing_scraper(landlords, db):
    landlords["scrape_wid"] = RuntimeError("boom")
    landlords["scrape_wir"] = [{"url": "https://wir/1", "anbieter": "WIR Radebeul"}]
    new_listings, stats, _ = run()
    assert len(new_listings) == 1
    assert stats[0]["error"] == "boom"
    assert stats[-1] == {"name": "WIR Radebeul", "count": 1, "error": None, "new_count": 1}


def test_run_scraper_treats_listings_as_seen_when_db_is_down(landlords, web):
    """Otherwise a database outage would resend everything every two minutes."""
    web.add("https://db.test/rest/v1/seen_listings", httpx.Response(500))
    landlords["scrape_swg"] = [{"url": "https://swg/1", "anbieter": "SWG"}]
    new_listings, _, current = run()
    assert new_listings == []
    assert len(current) == 1
