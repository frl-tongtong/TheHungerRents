import asyncio
import httpx
import json
import logging
import re
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"


def parse_preis(text):
    """Parse a price string into an int. Handles both German (1.100,50) and
    English-decimal (365.21 — seen on swg-dresden.de despite being a German
    site) formatting by the same heuristic as main.py's parse_budget."""
    if not text:
        return None
    cleaned = re.sub(r'[^\d.,]', '', text)
    if not cleaned:
        return None

    if ',' in cleaned and '.' in cleaned:
        if cleaned.rindex(',') > cleaned.rindex('.'):
            cleaned = cleaned.replace('.', '').replace(',', '.')
        else:
            cleaned = cleaned.replace(',', '')
    elif ',' in cleaned:
        parts = cleaned.split(',')
        if len(parts) == 2 and len(parts[1]) == 3:
            cleaned = cleaned.replace(',', '')
        else:
            cleaned = cleaned.replace(',', '.')
    elif '.' in cleaned:
        parts = cleaned.split('.')
        if len(parts) == 2 and len(parts[1]) == 3:
            cleaned = cleaned.replace('.', '')
        # else: leave as decimal point, e.g. "365.21"

    try:
        return int(float(cleaned))
    except (ValueError, OverflowError):
        return None


def parse_zimmer(text):
    if not text:
        return None
    match = re.search(r'(\d+)', text)
    if match:
        return int(match.group(1))
    return None


def parse_baujahr(text):
    """Find the construction year in a page's text ("Baujahr: 1987",
    "Baujahr des Gebäudes 1972"). None if it isn't given."""
    match = re.search(r'Baujahr(?: des Gebäudes)?\s*:?\s*((?:1[89]|20)\d{2})\b', text or "")
    return int(match.group(1)) if match else None


def extract_img(item, base_url):
    img = item.select_one("img")
    if not img:
        return None
    src = img.get("src") or img.get("data-src", "")
    if not src or src.startswith("data:"):
        return None
    if not src.startswith("http"):
        src = base_url + src
    return src


def resolve_url(href, domain):
    """Resolve a possibly-relative href against a Contao-style <base href="https://domain/">."""
    if not href:
        return ""
    if href.startswith("http"):
        return href
    if href.startswith("/"):
        return domain + href
    return domain + "/" + href


# ─── WiD Wohnen in Dresden ───────────────────────────────────
# https://www.wid-dresden.de/vermietung-mietangebote.html
# Static HTML (Contao module mod_WIDLetList). NOTE: price is not shown on
# this list page at all — "preis" is always None here. If this site is
# reachable again and the detail page (mietobjekt/N.html) turns out to show
# a rent figure, this scraper should be extended to fetch it per listing.

async def scrape_wid():
    listings = []
    domain = "https://www.wid-dresden.de"
    url = f"{domain}/vermietung-mietangebote.html"
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": UA}) as client:
            response = await client.get(url)
            if response.status_code != 200:
                logger.warning(f"wid: page returned HTTP {response.status_code}")
                return listings

            soup = BeautifulSoup(response.text, "html.parser")
            items = soup.select("div.mod_WIDLetList a.entry")
            logger.info(f"wid: found {len(items)} raw items")

            for item in items:
                try:
                    link = resolve_url(item.get("href", ""), domain)

                    title_el = item.select_one("div.col__title p")
                    title_lines = list(title_el.stripped_strings) if title_el else []
                    titel = title_lines[0] if title_lines else "WiD Wohnung"
                    adresse = title_lines[1] if len(title_lines) > 1 else ""
                    plz_match = re.search(r'\b(01\d{3})\b', adresse)
                    plz = plz_match.group(1) if plz_match else ""
                    bezirk = adresse or "Dresden"

                    info_ps = item.select("div.col__info p")
                    rooms_size = list(info_ps[0].stripped_strings) if info_ps else []
                    zimmer = parse_zimmer(rooms_size[0]) if rooms_size else None
                    groesse = rooms_size[1].replace("ca.", "").replace("m²", "").strip() if len(rooms_size) > 1 else "?"

                    wbs = item.select_one(".symbols .symbol-wbs") is not None

                    listing = {
                        "titel": titel,
                        "preis": None,
                        "zimmer": zimmer,
                        "groesse": groesse,
                        "bezirk": bezirk,
                        "plz": plz,
                        "wbs": wbs,
                        "url": link,
                        "bild": extract_img(item, domain),
                        "anbieter": "WiD",
                    }
                    listings.append(listing)
                    logger.info(f"wid parsed: {titel} | {zimmer} Zi | {groesse} | WBS:{wbs} | {plz} {bezirk}")
                except Exception as e:
                    logger.warning(f"Error parsing wid item: {e}")
    except Exception as e:
        logger.error(f"Error scraping wid: {e}")
    return listings


# ─── Sächsische Wohnungsgenossenschaft Dresden (SWG) ─────────
# https://swg-dresden.de/wohnungsangebote/
# Static HTML (WordPress + "wohnungshelden" plugin, server-rendered).
# District + WBS aren't on the list card, only on each listing's own detail
# page (h1 is e.g. "Klotzsche - Wohnquartier Heideblick - Wohnberechtigungsschein
# pMW erforderlich"), so this scraper does one extra request per listing.

async def scrape_swg():
    listings = []
    domain = "https://swg-dresden.de"
    url = f"{domain}/wohnungsangebote/"
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": UA}) as client:
            response = await client.get(url)
            if response.status_code != 200:
                logger.warning(f"swg: page returned HTTP {response.status_code}")
                return listings

            soup = BeautifulSoup(response.text, "html.parser")
            items = soup.select("article.apartment-card")
            logger.info(f"swg: found {len(items)} raw items")

            basics = []
            for item in items:
                try:
                    link_el = item.select_one("h3.apartment-card-title a")
                    if not link_el:
                        continue
                    detail_url = resolve_url(link_el["href"], domain)
                    titel = link_el.get_text(strip=True)

                    zimmer = groesse = preis = None
                    for li in item.select("ul.apartment-facts li"):
                        spans = li.select("span")
                        if len(spans) != 2:
                            continue
                        label, value = spans[0].get_text(strip=True), spans[1].get_text(strip=True)
                        if label == "Zimmer:":
                            zimmer = parse_zimmer(value)
                        elif label == "Fläche:":
                            groesse = value.replace("m²", "").strip()
                        elif label == "Gesamtmiete:":
                            preis = parse_preis(value)

                    basics.append({
                        "titel": titel,
                        "preis": preis,
                        "zimmer": zimmer,
                        "groesse": groesse or "?",
                        "url": detail_url,
                        "bild": extract_img(item, domain),
                        "anbieter": "SWG",
                    })
                except Exception as e:
                    logger.warning(f"Error parsing swg card: {e}")

            async def _enrich(l):
                try:
                    r = await client.get(l["url"])
                    s = BeautifulSoup(r.text, "html.parser")
                    h1 = s.select_one("h1")
                    h1_text = h1.get_text(strip=True) if h1 else ""
                    bezirk_name = h1_text.split(" - ")[0].strip() if h1_text else ""
                    l["bezirk"] = f"{bezirk_name}, Dresden" if bezirk_name else "Dresden"
                    l["wbs"] = "wohnberechtigungsschein" in h1_text.lower()
                    l["baujahr"] = parse_baujahr(s.get_text(" ", strip=True))
                    l["plz"] = ""  # the only PLZ on the page is SWG's own office address
                except Exception as e:
                    logger.warning(f"swg: detail fetch failed for {l['url']}: {e}")
                    l["bezirk"] = "Dresden"
                    l["wbs"] = False
                    l["plz"] = ""
                return l

            listings = list(await asyncio.gather(*[_enrich(l) for l in basics]))
            for l in listings:
                logger.info(f"swg parsed: {l['titel']} | {l['zimmer']} Zi | {l['groesse']} | {l['preis']}€ | WBS:{l['wbs']} | {l['plz']} {l['bezirk']}")
    except Exception as e:
        logger.error(f"Error scraping swg: {e}")
    return listings


# ─── WGS "Glückauf" Süd Dresden ───────────────────────────────
# https://www.wgs-dresden.de/objektsuche
# Static HTML (Contao MetaModels list, server-rendered). Currently shows
# 0 listings live; selectors below come from an April 2024 archived
# snapshot that had real entries, so verify once a real listing reappears.
# WBS is NOT reliably detectable on this site: their own listing copy uses
# "WBS 70" to mean a 1970s GDR building-type series, not the housing permit
# — keyword-scanning for "WBS" would false-positive on that, so "wbs" is
# always False here until a real WBS-required listing can confirm a signal.

async def scrape_wgs():
    listings = []
    domain = "https://www.wgs-dresden.de"
    url = f"{domain}/objektsuche"
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": UA}) as client:
            response = await client.get(url)
            if response.status_code != 200:
                logger.warning(f"wgs: page returned HTTP {response.status_code}")
                return listings

            soup = BeautifulSoup(response.text, "html.parser")
            items = soup.select("div.object_list div.item")
            logger.info(f"wgs: found {len(items)} raw items")

            basics = []
            for item in items:
                try:
                    link_el = item.select_one("a.btn_green_outline") or item.select_one("a[href*='objektsuche/details/']")
                    if not link_el:
                        continue
                    detail_url = resolve_url(link_el["href"], domain)

                    title_el = item.select_one("h3")
                    titel = title_el.get_text(strip=True) if title_el else "WGS Wohnung"

                    zimmer = groesse = None
                    for row in item.select("table tr"):
                        cells = row.select("td")
                        if len(cells) != 2:
                            continue
                        label = cells[0].get_text(strip=True)
                        value = cells[1].get_text(strip=True)
                        if "Zimmeranzahl" in label:
                            zimmer = parse_zimmer(value)
                        elif "Wohnfläche" in label:
                            groesse = value.replace("m²", "").strip()

                    price_el = item.select_one(".price .big_price")
                    preis = parse_preis(price_el.get_text(strip=True)) if price_el else None

                    basics.append({
                        "titel": titel,
                        "preis": preis,
                        "zimmer": zimmer,
                        "groesse": groesse or "?",
                        "url": detail_url,
                        "bild": extract_img(item, domain),
                        "anbieter": "WGS",
                    })
                except Exception as e:
                    logger.warning(f"Error parsing wgs card: {e}")

            async def _enrich(l):
                try:
                    r = await client.get(l["url"])
                    l["baujahr"] = parse_baujahr(BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True))
                    addr_match = re.search(r'address\s*=\s*"([^"]+)"', r.text)
                    plz_match = re.search(r'\b(01\d{3})\b', addr_match.group(1)) if addr_match else None
                    l["plz"] = plz_match.group(1) if plz_match else ""
                    l["bezirk"] = "Dresden"
                    l["wbs"] = False  # not reliably detectable on this site, see module docstring above
                except Exception as e:
                    logger.warning(f"wgs: detail fetch failed for {l['url']}: {e}")
                    l["plz"] = ""
                    l["bezirk"] = "Dresden"
                    l["wbs"] = False
                return l

            listings = list(await asyncio.gather(*[_enrich(l) for l in basics]))
            for l in listings:
                logger.info(f"wgs parsed: {l['titel']} | {l['zimmer']} Zi | {l['groesse']} | {l['preis']}€ | {l['plz']}")
    except Exception as e:
        logger.error(f"Error scraping wgs: {e}")
    return listings


# ─── WG Aufbau Dresden eG ─────────────────────────────────────
# https://www.wgaufbau-dresden.de/objektsuche/wohnung/
# Static HTML, server-rendered. Currently shows 0 listings live; selectors
# below come from an April 2026 archived snapshot that had real entries.
# The list page's own price badge (a.immo-liste-preis) is Kaltmiete, NOT
# Warmmiete (confirmed by comparing a sample: 341,43€ listed vs 462,96€
# actual Warmmiete on the detail page) — so, like SWG, this fetches each
# listing's detail page for the real Warmmiete. No WBS signal found in any
# sample (list or detail page), so "wbs" is always False here.

async def scrape_aufbau():
    listings = []
    domain = "https://www.wgaufbau-dresden.de"
    list_url = f"{domain}/objektsuche/wohnung/"
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": UA}) as client:
            response = await client.get(list_url)
            if response.status_code != 200:
                logger.warning(f"aufbau: page returned HTTP {response.status_code}")
                return listings

            soup = BeautifulSoup(response.text, "html.parser")
            items = soup.select("section.immo")
            logger.info(f"aufbau: found {len(items)} raw items")

            basics = []
            for item in items:
                try:
                    link_el = item.select_one("div.immo-button a[href]")
                    if not link_el:
                        continue
                    href = link_el["href"]
                    if href.startswith("http"):
                        detail_url = href
                    elif href.startswith("/"):
                        detail_url = domain + href
                    else:
                        detail_url = list_url + href

                    h3 = item.select_one("div.immo-headline h3")
                    lines = list(h3.stripped_strings) if h3 else []
                    head_line = lines[0] if lines else ""
                    titel = lines[1] if len(lines) > 1 else (head_line or "Aufbau Wohnung")

                    zimmer = parse_zimmer(head_line)
                    bezirk_part = head_line.split(" - ", 1)[1].strip() if " - " in head_line else ""
                    bezirk = f"{bezirk_part}, Dresden" if bezirk_part else "Dresden"

                    info_el = item.select_one("div.immo-info")
                    info_text = info_el.get_text(" ", strip=True) if info_el else ""
                    groesse_match = re.search(r'([\d,]+)\s*m²', info_text)
                    groesse = groesse_match.group(1) if groesse_match else "?"

                    basics.append({
                        "titel": titel,
                        "preis": None,
                        "zimmer": zimmer,
                        "groesse": groesse,
                        "bezirk": bezirk,
                        "url": detail_url,
                        "bild": extract_img(item, domain),
                        "anbieter": "Aufbau",
                    })
                except Exception as e:
                    logger.warning(f"Error parsing aufbau card: {e}")

            async def _enrich(l):
                try:
                    r = await client.get(l["url"])
                    s = BeautifulSoup(r.text, "html.parser")

                    preis = None
                    for row in s.select("table.preis-info-tabelle tr"):
                        label_el = row.select_one("td.preis-info-tabelle-left")
                        value_el = row.select_one("td.preis-info-tabelle-right")
                        if label_el and value_el and "Warmmiete" in label_el.get_text(strip=True):
                            preis = parse_preis(value_el.get_text(strip=True))
                            break
                    l["preis"] = preis
                    l["baujahr"] = parse_baujahr(s.get_text(" ", strip=True))

                    plz = ""
                    for row in s.select("div.immo-details-table-row"):
                        left = row.select_one(".cell-left")
                        right = row.select_one(".cell-right")
                        if left and right and left.get_text(strip=True) == "Adresse":
                            m = re.search(r'\b(01\d{3})\b', right.get_text(strip=True))
                            plz = m.group(1) if m else ""
                            break
                    l["plz"] = plz
                    l["wbs"] = False  # not reliably detectable on this site, see module docstring above
                except Exception as e:
                    logger.warning(f"aufbau: detail fetch failed for {l['url']}: {e}")
                    l["plz"] = ""
                    l["wbs"] = False
                return l

            listings = list(await asyncio.gather(*[_enrich(l) for l in basics]))
            for l in listings:
                logger.info(f"aufbau parsed: {l['titel']} | {l['zimmer']} Zi | {l['groesse']} | {l['preis']}€ | {l['plz']} {l['bezirk']}")
    except Exception as e:
        logger.error(f"Error scraping aufbau: {e}")
    return listings


# ─── Vonovia ───────────────────────────────────────────────────
# https://www.vonovia.de/zuhause-finden/immobilien?city=Dresden
# By far the biggest landlord in Dresden (~41,000 apartments), but a
# nationwide corporate site with a JS-rendered shell. The listings grid
# itself is fed by a plain JSON API, found by reading their own shipped JS
# bundle (app_js_vonovia_relaunch.js) rather than guessing:
#   1. GET /api/real-estate/search-token (public) -> {"token", "ttl"}
#   2. GET /api/real-estate/list?...&limit=15&offset=N
#      with header X-VON-Search-Token: <token>
# Two things confirmed by comparing to the detail page before trusting them:
#   - the list API's "preis" field is Kaltmiete, NOT Warmmiete (630€ vs
#     865€ in the sample checked) — so this fetches each detail page and
#     reads the real "warmRent" out of its embedded data-vonovia-data JSON.
#   - their own "subsidizedHousingPermit" (WBS) search param is a no-op for
#     Dresden right now (same result count regardless of value), and no WBS
#     field appears anywhere in the payload, so "wbs" is always False here.

# Searches a radius instead of city=Dresden, so nearby towns are included.
# The API ignores "perimeter" unless coordinates are sent too.

VONOVIA_AREA = {"latitude": 51.0504, "longitude": 13.7373, "perimeter": 25, "geoLocation": 1}


async def scrape_vonovia():
    listings = []
    domain = "https://www.vonovia.de"
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": UA}) as client:
            token_resp = await client.get(f"{domain}/api/real-estate/search-token")
            if token_resp.status_code != 200:
                logger.warning(f"vonovia: token request returned HTTP {token_resp.status_code}")
                return listings
            token = token_resp.json().get("token", "")
            if not token:
                logger.warning("vonovia: no token in search-token response")
                return listings

            api_headers = {"X-VON-Search-Token": token, "Accept": "application/json"}
            basics = []
            offset = 0
            limit = 15
            total = None
            while total is None or offset < total:
                r = await client.get(
                    f"{domain}/api/real-estate/list",
                    headers=api_headers,
                    params={
                        "rentType": "miete", "immoType": "wohnung",
                        **VONOVIA_AREA, "limit": limit, "offset": offset,
                    },
                )
                if r.status_code != 200:
                    logger.warning(f"vonovia: list request returned HTTP {r.status_code} at offset {offset}")
                    break
                data = r.json()
                total = data.get("paging", {}).get("info", {}).get("count", 0)
                results = data.get("results", [])
                if not results:
                    break
                for item in results:
                    slug = item.get("slug", "")
                    detail_url = f"{domain}/zuhause-finden/immobilien/{slug}" if slug else ""
                    basics.append({
                        "titel": (item.get("titel") or "Vonovia Wohnung").strip(),
                        "preis": None,
                        "zimmer": item.get("anzahl_zimmer"),
                        "groesse": str(item.get("groesse", "?")),
                        "bezirk": item.get("ort") or "Dresden",
                        "plz": item.get("plz", ""),
                        "wbs": False,  # subsidizedHousingPermit filter is a no-op for Dresden, see module docstring above
                        "url": detail_url,
                        "bild": item.get("preview_img_url"),
                        "anbieter": "Vonovia",
                    })
                offset += limit
            logger.info(f"vonovia: found {len(basics)} raw items")

            async def _enrich(l):
                if not l["url"]:
                    return l
                try:
                    r = await client.get(l["url"])
                    s = BeautifulSoup(r.text, "html.parser")
                    data_el = s.select_one("div.estate-detail-page[data-vonovia-data]")
                    if data_el:
                        detail = json.loads(data_el["data-vonovia-data"])
                        warm_rent = detail.get("warmRent")
                        l["preis"] = int(warm_rent) if warm_rent is not None else None
                        l["baujahr"] = parse_baujahr(f"Baujahr {detail.get('constructionYear')}")
                except Exception as e:
                    logger.warning(f"vonovia: detail fetch failed for {l['url']}: {e}")
                return l

            listings = list(await asyncio.gather(*[_enrich(l) for l in basics]))
            for l in listings:
                logger.info(f"vonovia parsed: {l['titel'][:50]} | {l['zimmer']} Zi | {l['groesse']} | {l['preis']}€ | {l['plz']} {l['bezirk']}")
    except Exception as e:
        logger.error(f"Error scraping vonovia: {e}")
    return listings


# ─── Umland: shared helper ─────────────────────────────────────

def mentions_wbs(text):
    return "wohnberechtigungsschein" in text.lower()


# ─── WGF Wohnungsgesellschaft Freital ─────────────────────────
# https://www.wgf-freital.de/wohnung-finden/suche/
# Static HTML (WordPress). The list shows Kaltmiete only; Warmmiete comes
# from each detail page. Detail URLs are just the ad title as a slug
# ("perfekte-single-wohnung"), which could be reused for a different flat,
# so the address is appended as a #fragment to keep seen_listings correct.

async def scrape_wgf():
    listings = []
    domain = "https://www.wgf-freital.de"
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": UA}) as client:
            response = await client.get(f"{domain}/wohnung-finden/suche/")
            if response.status_code != 200:
                logger.warning(f"wgf: page returned HTTP {response.status_code}")
                return listings

            soup = BeautifulSoup(response.text, "html.parser")
            basics = []
            for item in soup.select("article.twentyone-article"):
                try:
                    link_el = item.select_one("a.twentyone-article-link[href*='/wohnungen/']")
                    if not link_el or "gaestewohnung" in link_el["href"]:
                        continue
                    rows = {
                        tr.th.get_text(strip=True).rstrip(":"): tr.td.get_text(strip=True)
                        for tr in item.select("table tr") if tr.th and tr.td
                    }
                    adresse = rows.get("Adresse", "")
                    stadtteil = rows.get("Stadtteil", "")
                    plz_match = re.search(r'\b(\d{5})\b', adresse)
                    chips = [c.get_text(strip=True) for c in item.select(".twentyone-chip")]
                    title_el = item.select_one("h3")

                    basics.append({
                        "titel": title_el.get_text(strip=True) if title_el else "WGF Wohnung",
                        "preis": None,
                        "zimmer": next((parse_zimmer(c) for c in chips if "Raum" in c or "Räume" in c), None),
                        "groesse": next((c.replace("m²", "").strip() for c in chips if "m²" in c), "?"),
                        "bezirk": f"{stadtteil}, Freital" if stadtteil else "Freital",
                        "plz": plz_match.group(1) if plz_match else "",
                        "wbs": False,
                        "url": f"{resolve_url(link_el['href'], domain)}#{re.sub(r'[^a-z0-9]+', '-', adresse.lower()).strip('-')}",
                        "bild": extract_img(item, domain),
                        "anbieter": "WGF Freital",
                    })
                except Exception as e:
                    logger.warning(f"Error parsing wgf card: {e}")
            logger.info(f"wgf: found {len(basics)} raw items")

            async def _enrich(l):
                try:
                    r = await client.get(l["url"])
                    text = BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True)
                    m = re.search(r'([\d.,]+)\s*€\s*Warmmiete', text)
                    l["preis"] = parse_preis(m.group(1)) if m else None
                    l["wbs"] = mentions_wbs(text)
                    l["baujahr"] = parse_baujahr(text)
                except Exception as e:
                    logger.warning(f"wgf: detail fetch failed for {l['url']}: {e}")
                return l

            listings = list(await asyncio.gather(*[_enrich(l) for l in basics]))
            for l in listings:
                logger.info(f"wgf parsed: {l['titel']} | {l['zimmer']} Zi | {l['groesse']} | {l['preis']}€ | {l['plz']} {l['bezirk']}")
    except Exception as e:
        logger.error(f"Error scraping wgf: {e}")
    return listings


# ─── gewo Freitaler Wohnungsgenossenschaft ────────────────────
# https://www.gewo-freital.de/mieten/wohnungen-suchen
# Static HTML (TYPO3). Also covers Wilsdruff, Bannewitz, Rabenau and
# Dresden. The list shows Kaltmiete only; Warmmiete comes from each detail
# page. Only the first result page is read ("Seite 1 von 1" when built).

async def scrape_gewo():
    listings = []
    domain = "https://www.gewo-freital.de"
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": UA}) as client:
            response = await client.get(f"{domain}/mieten/wohnungen-suchen")
            if response.status_code != 200:
                logger.warning(f"gewo: page returned HTTP {response.status_code}")
                return listings

            soup = BeautifulSoup(response.text, "html.parser")
            pages = re.search(r'Seite\s+1\s+von\s+(\d+)', soup.get_text(" ", strip=True))
            if pages and int(pages.group(1)) > 1:
                logger.warning(f"gewo: {pages.group(1)} result pages, only the first is scraped")

            basics = []
            for item in soup.select("article.immo-card"):
                try:
                    link_el = item.select_one("h3 a[href]")
                    if not link_el:
                        continue
                    # "Freital – Zauckerode • Wohnung" or "Wilsdruff • Wohnung"
                    loc_el = item.select_one(".card-body > div")
                    loc = " ".join(loc_el.get_text(" ", strip=True).split()) if loc_el else ""
                    ort, _, art = loc.partition("•")
                    if art.strip() and "wohnung" not in art.lower():
                        continue
                    stadt, _, teil = ort.partition("–")
                    stadt, teil = stadt.strip() or "Freital", teil.strip()
                    footer = [s.get_text(" ", strip=True) for s in item.select(".card-footer span")]

                    basics.append({
                        "titel": link_el.get_text(strip=True),
                        "preis": None,
                        "zimmer": next((parse_zimmer(f) for f in footer if "Zi" in f), None),
                        "groesse": next((f.replace("m²", "").strip() for f in footer if "m²" in f), "?"),
                        "bezirk": f"{teil}, {stadt}" if teil else stadt,
                        "plz": "",
                        "wbs": False,
                        "url": resolve_url(link_el["href"], domain),
                        "bild": extract_img(item, domain),
                        "anbieter": "gewo Freital",
                    })
                except Exception as e:
                    logger.warning(f"Error parsing gewo card: {e}")
            logger.info(f"gewo: found {len(basics)} raw items")

            async def _enrich(l):
                try:
                    r = await client.get(l["url"])
                    text = BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True)
                    m = re.search(r'Gesamtmiete \(Warm\)\s*([\d.,]+)\s*€', text)
                    l["preis"] = parse_preis(m.group(1)) if m else None
                    l["wbs"] = mentions_wbs(text)
                    l["baujahr"] = parse_baujahr(text)
                except Exception as e:
                    logger.warning(f"gewo: detail fetch failed for {l['url']}: {e}")
                return l

            listings = list(await asyncio.gather(*[_enrich(l) for l in basics]))
            for l in listings:
                logger.info(f"gewo parsed: {l['titel']} | {l['zimmer']} Zi | {l['groesse']} | {l['preis']}€ | {l['bezirk']}")
    except Exception as e:
        logger.error(f"Error scraping gewo: {e}")
    return listings


# ─── WBV Coswig ───────────────────────────────────────────────
# https://www.wbv-coswig.de/mietwohnungen-suchen/
# Static HTML, everything (incl. Gesamtmiete) on one page. It shows 5 per
# page, but the paging form accepts a higher limit. There are no detail
# pages, so "url" is each flat's Exposé PDF, which has a stable flat_id.

async def scrape_wbv():
    listings = []
    domain = "https://www.wbv-coswig.de"
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": UA}) as client:
            response = await client.post(f"{domain}/mietwohnungen-suchen/", data={
                "vorwaerts": "1", "start": "0", "limit": "100",
                "my_region": "x", "my_zimmer": "x", "my_mietpreis": "x", "my_wohnflaeche": "x",
            })
            if response.status_code != 200:
                logger.warning(f"wbv: page returned HTTP {response.status_code}")
                return listings

            soup = BeautifulSoup(response.text, "html.parser")
            items = soup.select("div.immo_aktive")
            logger.info(f"wbv: found {len(items)} raw items")

            for item in items:
                try:
                    h2 = item.select_one("h2")
                    pdf = h2.select_one("a[href*='flat_id=']") if h2 else None
                    if not pdf:
                        continue
                    facts = {}
                    for h3 in item.select("h3"):
                        label = h3.find_next_sibling("span")
                        if label:
                            facts[label.get_text(strip=True)] = h3.get_text(strip=True)
                    text = item.get_text(" ", strip=True)
                    plz_match = re.search(r'\b(01\d{3})\s+Coswig', text)
                    gebiet = re.search(r'Wohngebiet:\s*(.+?)\s+Objektzustand', text)
                    titel = h2.get_text(" ", strip=True).split("|")[0].strip()
                    more = item.find_next("div", class_="immo_show")  # fold-out below each flat

                    listing = {
                        "titel": titel or "WBV Wohnung",
                        "preis": parse_preis(facts.get("Gesamtmiete")),
                        "zimmer": parse_zimmer(facts.get("Zimmer")),
                        "groesse": facts.get("Wohnfläche", "?").replace("m²", "").strip(),
                        "bezirk": f"{gebiet.group(1)}, Coswig" if gebiet else "Coswig",
                        "plz": plz_match.group(1) if plz_match else "",
                        "wbs": mentions_wbs(text),
                        "baujahr": parse_baujahr(more.get_text(" ", strip=True)) if more else None,
                        "url": pdf["href"],
                        "bild": extract_img(item, domain),
                        "anbieter": "WBV Coswig",
                    }
                    listings.append(listing)
                    logger.info(f"wbv parsed: {titel} | {listing['zimmer']} Zi | {listing['groesse']} | {listing['preis']}€ | {listing['bezirk']}")
                except Exception as e:
                    logger.warning(f"Error parsing wbv item: {e}")
    except Exception as e:
        logger.error(f"Error scraping wbv: {e}")
    return listings


# ─── WIR Wohnen in Radebeul ───────────────────────────────────
# https://wir-radebeul.de/fuer-interessenten/ embeds a FIO portal iframe,
# which is server-rendered and read directly here. When this was built it
# held only parking spaces (skipped), so list and exposé structure are real
# but the rent/room labels of an actual flat are NOT verified. Check them
# once a flat is online. If only a Kaltmiete is shown, "preis" stays None.

FIO_RADEBEUL = "https://immo.fio.de/dffe0728-f6a3-4d3a-a975-4983fbd4a3bd/a02ddf02-a12c-4747-8be2-7df1ae024590/list/1"
NOT_A_FLAT = re.compile(r'stellplatz|garage|carport|gewerbe|büro|laden|lager|praxis|grundstück|garten$', re.I)


async def scrape_wir():
    listings = []
    domain = "https://immo.fio.de"
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": UA}) as client:
            response = await client.get(FIO_RADEBEUL)
            if response.status_code != 200:
                logger.warning(f"wir: page returned HTTP {response.status_code}")
                return listings

            soup = BeautifulSoup(response.text, "html.parser")
            items = soup.select("li.fio-estate-list-tile")
            basics = []
            for item in items:
                try:
                    link_el = item.select_one("a.fio-estate-link[href]")
                    if not link_el:
                        continue
                    loc_el = item.select_one("[data-testid=estateLocation]")
                    ort, _, art = (loc_el.get_text(strip=True) if loc_el else "").partition(",")
                    badge = item.select_one("[data-testid=priceBadge]")
                    if NOT_A_FLAT.search(art) or (badge and "miete" not in badge.get_text().lower()):
                        continue
                    title_el = item.select_one(".fio-estate-title")
                    basics.append({
                        "titel": title_el.get_text(strip=True) if title_el else "WIR Wohnung",
                        "preis": None,
                        "zimmer": None,
                        "groesse": "?",
                        "bezirk": ort.strip() or "Radebeul",
                        "plz": "",
                        "wbs": False,
                        "url": resolve_url(link_el["href"], domain),
                        "bild": extract_img(item, domain),
                        "anbieter": "WIR Radebeul",
                    })
                except Exception as e:
                    logger.warning(f"Error parsing wir item: {e}")
            logger.info(f"wir: found {len(items)} raw items, {len(basics)} flats")

            async def _enrich(l):
                try:
                    r = await client.get(l["url"])
                    s = BeautifulSoup(r.text, "html.parser")
                    facts = {}
                    for dt in s.select("dt"):
                        dd = dt.find_next_sibling("dd")
                        if dd:
                            facts.setdefault(dt.get_text(strip=True).lower(), dd.get_text(" ", strip=True))

                    def fact(*names):
                        return next((v for n in names for k, v in facts.items() if n in k), None)

                    l["preis"] = parse_preis(fact("warmmiete", "gesamtmiete"))
                    l["zimmer"] = parse_zimmer(fact("zimmer"))
                    l["groesse"] = (fact("wohnfläche") or "?").replace("ca.", "").replace("m²", "").strip()
                    plz_el = s.select_one("[property='schema:postalCode']")
                    l["plz"] = plz_el.get_text(strip=True) if plz_el else ""
                    l["wbs"] = mentions_wbs(s.get_text(" ", strip=True))
                    l["baujahr"] = parse_baujahr(s.get_text(" ", strip=True))
                except Exception as e:
                    logger.warning(f"wir: detail fetch failed for {l['url']}: {e}")
                return l

            listings = list(await asyncio.gather(*[_enrich(l) for l in basics]))
            for l in listings:
                logger.info(f"wir parsed: {l['titel']} | {l['zimmer']} Zi | {l['groesse']} | {l['preis']}€ | {l['plz']} {l['bezirk']}")
    except Exception as e:
        logger.error(f"Error scraping wir: {e}")
    return listings


# ─── Wohnungsgenossenschaft Johannstadt (wgj.de) ──────────────
# NOT IMPLEMENTED. wgj.de/wohnungen.html currently shows 0 listings, and the
# only real sample found (an August 2024 archive snapshot) only exposed
# title, Stadtteil and Wohnfläche — no price, no WBS flag, and critically no
# plain link to a detail page (the card uses a JS click handler, not an
# <a href>). Without a link, run_scraper's de-dup-by-url step would drop
# these listings anyway, so a scraper here would be dead code. Revisit once
# a real listing is live on the site — inspect it (including network
# requests) to find how the exposé is actually loaded.


SCRAPER_NAMES = [
    "WiD", "SWG", "WGS", "Aufbau", "Vonovia",
    "WGF Freital", "gewo Freital", "WBV Coswig", "WIR Radebeul",
]


async def run_scraper(supabase_url, supabase_key):
    """Scrape all landlords. Returns (new_listings, scraper_stats, current_listings),
    where current_listings is everything online right now, seen before or not."""
    headers = {
        "apikey": supabase_key,
        "Authorization": f"Bearer {supabase_key}",
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }

    results = await asyncio.gather(
        scrape_wid(),
        scrape_swg(),
        scrape_wgs(),
        scrape_aufbau(),
        scrape_vonovia(),
        scrape_wgf(),
        scrape_gewo(),
        scrape_wbv(),
        scrape_wir(),
        return_exceptions=True,
    )

    scraper_stats = []
    all_listings = []
    for name, r in zip(SCRAPER_NAMES, results):
        if isinstance(r, list):
            scraper_stats.append({"name": name, "count": len(r), "error": None})
            all_listings += r
        else:
            scraper_stats.append({"name": name, "count": 0, "error": str(r)})
            logger.error(f"Scraper error ({name}): {r}")
    logger.info(f"Found {len(all_listings)} total listings")

    # Deduplicate by URL before checking
    seen_in_batch: set[str] = set()
    listings_with_url = []
    for l in all_listings:
        url = l.get("url")
        if url and url not in seen_in_batch:
            seen_in_batch.add(url)
            listings_with_url.append(l)

    new_listings = []
    if listings_with_url:
        sem = asyncio.Semaphore(10)

        async def _is_new(client: httpx.AsyncClient, url: str) -> bool:
            async with sem:
                try:
                    r = await client.get(
                        f"{supabase_url}/rest/v1/seen_listings",
                        headers=headers,
                        params={"url": f"eq.{url}", "select": "url", "limit": "1"},
                    )
                    return r.status_code == 200 and len(r.json()) == 0
                except Exception as e:
                    logger.error(f"DB error checking {url}: {e}")
                    return False

        async with httpx.AsyncClient(timeout=10) as client:
            results = await asyncio.gather(
                *[_is_new(client, l["url"]) for l in listings_with_url]
            )
        new_listings = [l for l, is_new in zip(listings_with_url, results) if is_new]

    logger.info(f"Found {len(new_listings)} NEW listings")

    # Count new listings per scraper (normalise name for matching)
    new_by_anbieter: dict[str, int] = {}
    for listing in new_listings:
        key = listing.get("anbieter", "").lower().replace(" ", "")
        new_by_anbieter[key] = new_by_anbieter.get(key, 0) + 1
    for stat in scraper_stats:
        key = stat["name"].lower().replace(" ", "")
        stat["new_count"] = new_by_anbieter.get(key, 0)

    return new_listings, scraper_stats, listings_with_url
