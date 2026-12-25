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
                    plz_match = re.search(r'\b(01\d{3})\b', r.text)
                    l["plz"] = plz_match.group(1) if plz_match else ""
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
                        "city": "Dresden", "limit": limit, "offset": offset,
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
                except Exception as e:
                    logger.warning(f"vonovia: detail fetch failed for {l['url']}: {e}")
                return l

            listings = list(await asyncio.gather(*[_enrich(l) for l in basics]))
            for l in listings:
                logger.info(f"vonovia parsed: {l['titel'][:50]} | {l['zimmer']} Zi | {l['groesse']} | {l['preis']}€ | {l['plz']} {l['bezirk']}")
    except Exception as e:
        logger.error(f"Error scraping vonovia: {e}")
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


SCRAPER_NAMES = ["WiD", "SWG", "WGS", "Aufbau", "Vonovia"]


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
