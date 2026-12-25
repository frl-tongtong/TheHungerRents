# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

TheHungerRents is a Telegram bot that scrapes nine landlords in Dresden (WiD, SWG, WGS, WG Aufbau, Vonovia) and nearby towns (WGF and gewo in Freital, WBV Coswig, WIR Radebeul) every 2 minutes and sends a message when a new listing matches the user's criteria. It started as a multi-user Berlin bot and now runs for a single user in Dresden; the code still loops over all active users. User-facing bot text is German.

## Environment Variables

Required:
- `TELEGRAM_TOKEN` — Telegram bot token from @BotFather
- `SUPABASE_URL` — Supabase project URL
- `SUPABASE_KEY` — Supabase service role key

Optional:
- `SENTRY_DSN` — enables Sentry error tracking
- `WEBHOOK_URL` — public base URL; if set, the bot runs as a webhook on `PORT` (default 8080), otherwise it uses polling

## Running Locally

Use Python 3.12, the same version as the `Dockerfile`.

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
TELEGRAM_TOKEN=... SUPABASE_URL=... SUPABASE_KEY=... python main.py
```

Use a separate test bot token and Supabase project. With the production token, local polling removes the deployed bot's webhook; with the production database, a local run marks listings as seen.

## Tests

Offline pytest suite in `tests/`; needs no network or credentials:

```bash
pip install -r requirements-dev.txt
pytest
```

All HTTP (scrapers, Supabase, Telegram) goes to the `FakeWeb` fixture in `tests/conftest.py`, and a request without a fake route fails the test. The WiD, WGS, Aufbau and WIR samples in `tests/test_scrapers.py` are written from the selectors, not from live pages; replace them once real listings are online.

Two scripts check against live services instead. They print warnings but don't fail on them:

```bash
python test_pipeline.py -v   # real scraping + fake users; no DB, no messages, no env vars needed
SUPABASE_URL=... SUPABASE_KEY=... python test_filter.py -v   # real user preferences against canary listings; sends nothing
```

Run `pytest` after any change, and also `test_pipeline.py` after a scraper change. WGS, Aufbau and WIR Radebeul may legitimately return 0 listings.

## Deployment

Railway deploys pushes to `main` using the `Dockerfile` (`python:3.12-slim`, configured in `railway.json`). Every image rebuild can do a fresh `pip install`, so keep versions in `requirements.txt` pinned.

GitHub Actions runs `pytest` on every PR and push to `main` (`.github/workflows/tests.yml`). Failing tests only stop a deploy if **Wait for CI** is enabled in the Railway service settings.

The Railway connector is available in Claude: use it to check production logs, deployments and settings instead of asking the user to copy them. Project, service and environment are `TheHungerRents`, `TheHungerRents` and `production`.

- Logs: `railql-query` with e.g. `logs{level=error}` or `logs{"db_upsert"}`. It covers the last hour unless `startDate` is set. Python warnings also show up as errors.
- Railway stages setting changes: a switch can look on in the dashboard but not be live until the change is deployed. `get-staged-changes` lists what is pending.
- Ask the user before changing anything in Railway (`accept-deploy`, `set-variables`, `redeploy`, `restart-service`), and don't read variable values with `list-variables` unless it's needed, because they contain secrets.

```bash
docker build -t thehungerrents .
docker run -e TELEGRAM_TOKEN=... -e SUPABASE_URL=... -e SUPABASE_KEY=... thehungerrents
```

## Architecture

### File Roles

- **`main.py`** — Entry point: onboarding conversation, Supabase helpers, scheduled jobs, notifications and admin alerts.
- **`scraper.py`** — One async function per landlord, plus `run_scraper()`, which runs them in parallel and returns `(new_listings, scraper_stats, current_listings)`. It does not filter by user.
- **`filters.py`** — `filter_listing(listing, user)` returns `(passes, reason)`. Shared by the bot, the resend script and the tests.
- **`resend_to_user.py`** — One-off script that sends all currently matching listings to the hardcoded `TARGET_USER_ID`, ignoring `seen_listings`. It sends real messages; check the ID first.

### Data Flow

```
scraper_job (every 120s) → run_scraper(): scrape all landlords in parallel
                         → drop URLs already in seen_listings
                         → fetch active users (on failure: abort, retry next run)
                         → per listing: filter_listing() per user → Telegram notification
                                        → mark as seen, unless a send should be retried
```

`send_listing()` returns a `SendResult`. After a temporary Telegram error (timeout, outage, rate limit) the listing stays unseen, so the next run tries again; after a rate limit, that user gets nothing more in the current run. Permanent errors (bot blocked, message rejected) are not retried. A listing can arrive twice if Telegram delivers it but the reply times out, or if the bot restarts before marking it as seen.

Listings that match nobody are marked as seen too. `scraper_job` therefore never sends listings that were already online when a user registers or changes their criteria.

`send_current_matches` covers that case: finishing `/start` or `/einstellungen` sends up to `MAX_CURRENT_MATCHES` (10) matching listings from the last scraper run, cheapest first. Going through setup again sends the next ones. `sent_listings` prevents repeats, but both it and `current_listings` are in memory only and reset on restart.

### Scheduled Jobs

- `scraper_job` — every 120 seconds
- `daily_message` — 08:00 UTC, sends scraper health and the last 24h of listings to `ADMIN_USER_ID`
- `announce_new_version` — on startup, tells all users the bot restarted, at most once per day (stored as an `announce:<date>` row in `seen_listings`)

`scraper_job` also alerts `ADMIN_USER_ID` when a scraper raises an error, returns 0 listings 3 runs in a row, or recovers. Scrapers catch most of their own exceptions and return an empty list, so failures usually show up as 0 listings.

### Supabase Schema (REST API, no ORM)

`schema.sql` creates both tables; run it once in the SQL editor of a new Supabase project. It was written from the code, not exported from production, so the live tables may differ. Keep it up to date when adding columns, and run the matching `alter table` in production before deploying: saving preferences fails if a column is missing.

**`user_preferences`:**
```python
{ "user_id": str, "budget": int,  # Warmmiete; 99999 = egal
  "zimmer": "1+|2+|3+|egal", "wbs": bool, "ohne_plattenbau": bool, "active": bool, "modified_at": str }
```

**`seen_listings`:** `url`, `titel`, `created_at`

**Listing (scraped, in-memory):**
```python
{ "titel": str, "preis": int | None, "zimmer": int | None, "groesse": str,
  "bezirk": str, "plz": str, "wbs": bool, "url": str,
  "bild": str | None, "anbieter": str,
  "baujahr": int | None }  # may be missing; WiD never has it
```

Database helpers in `main.py`: `db_get()` (returns `None` on failure, `[]` if empty), `db_upsert()` and `db_update()` (return `False` on failure; tell the user when a save fails).

### Conversation State Machine

```
/start or /einstellungen → BUDGET (→ BUDGET_CUSTOM) → ZIMMER → WBS → PLATTENBAU → save & END → send_current_matches
```

Callback data looks like `budget:1000`, `zimmer:2+`, `wbs:yes`, `plattenbau:hide`. `/pause` toggles notifications.

### Filtering

- Skips listings above budget or below the minimum number of rooms.
- Skips WBS listings unless the user has a WBS.
- Skips Plattenbauten only if the user chose that in the setup (`ohne_plattenbau`). They are approximated as construction years 1970–1990 (`PLATTENBAU_YEARS` in `filters.py`); the 1960s are left out because conventional buildings were still common.
- Unknown price, room count or construction year passes the filter.
- There is no location filter: every user gets Dresden and the nearby towns.

## Scraper Details

All scrapers use `httpx`, with BeautifulSoup for HTML; no headless browser is needed. `preis` must be the **Warmmiete**. Several sites show the Kaltmiete in their list view, so check against a detail page.

- **WiD** — Static HTML. No price on the list page, so `preis` is always `None`.
- **SWG** — Static HTML. District and WBS come from each detail page. `plz` is always empty: the only PLZ on the page is SWG's own office address.
- **WGS** — Static HTML. Selectors come from an archived 2024 page and still need checking against a live listing. `wbs` is always `False`: "WBS 70" on this site is a building type, not the permit.
- **WG Aufbau** — Static HTML. Selectors come from an archived April 2026 page and still need checking against a live listing. Warmmiete comes from the detail page; `wbs` is always `False`.
- **Vonovia** — JSON API with a token from `/api/real-estate/search-token`, paginated by 15. Searches 25 km around Dresden (`VONOVIA_AREA`). Warmmiete comes from the detail page; `wbs` is always `False`.
- **WGF Freital** — Static HTML. Warmmiete comes from the detail page. The address is added to the URL as a fragment because the slugs could be reused.
- **gewo Freital** — Static HTML; also covers Wilsdruff, Bannewitz, Rabenau and Dresden. Warmmiete comes from the detail page. Only the first result page is read; more pages log a warning.
- **WBV Coswig** — Static HTML via one POST. There are no detail pages, so `url` is the Exposé PDF.
- **WIR Radebeul** — Server-rendered FIO portal (`immo.fio.de`). Parking spaces are skipped. No flat was online when it was built, so price and room labels still need checking against a live listing.
- **WGJ (wgj.de)** — Deliberately not implemented; see the comment in `scraper.py`.

### Adding a Landlord

1. Add the `scrape_*` function in `scraper.py`, then add it to `SCRAPER_NAMES` and the `gather()` call in `run_scraper()`, in the same order.
2. Set `anbieter` to the same name as in `SCRAPER_NAMES`; new-listing counts are matched on it.
3. In `main.py`, update `_provider_from_url()`.
4. Add it to `resend_to_user.py` and `test_pipeline.py`.
5. Add a sample page to `tests/test_scrapers.py`, its entry page to `ENTRY_PAGES`, and its URL to `test_provider_from_url`.
