# TheHungerRents

A Telegram bot that watches landlord websites in Dresden and nearby towns and messages you when a flat matching your criteria appears. The bot speaks German.

## Landlords

The bot checks these nine landlords every 2 minutes:

| Landlord | Area |
|---|---|
| WiD Wohnen in Dresden | Dresden |
| Sächsische Wohnungsgenossenschaft Dresden (SWG) | Dresden |
| WGS "Glückauf" Süd Dresden | Dresden |
| WG Aufbau Dresden | Dresden |
| Vonovia | Dresden and 25 km around it |
| WGF Wohnungsgesellschaft Freital | Freital |
| gewo Freitaler Wohnungsgenossenschaft | Freital, Wilsdruff, Bannewitz, Rabenau, Dresden |
| WBV Coswig | Coswig |
| WIR Wohnen in Radebeul | Radebeul |

## Using the bot

Send `/start` and answer four questions:

1. **Budget**: maximum Warmmiete
2. **Rooms**: minimum number of rooms
3. **WBS**: whether you have a Wohnberechtigungsschein. Without one, flats that require it are skipped.
4. **Plattenbau**: show or hide them. Landlords don't label them, so hiding skips all buildings from 1960–1990.

The bot first sends up to 10 matching flats that are already online, then new ones as they appear. If a landlord doesn't give the rent, number of rooms or construction year, the flat is sent anyway.

| Command | What it does |
|---|---|
| `/start` | Set up your search |
| `/einstellungen` | Change your search, or see more flats that are already online |
| `/pause` | Turn notifications off or on again |

You can't filter by location: everyone gets flats from the whole area.

## Setup

You need Python 3.12, a bot token from [@BotFather](https://t.me/BotFather) and a [Supabase](https://supabase.com) project.

1. Run [`schema.sql`](schema.sql) in the Supabase SQL editor.
2. In `main.py`, set `ADMIN_USER_ID` to your own Telegram user ID. That account gets the daily report and the scraper alerts.
3. Install the dependencies and start the bot:

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
TELEGRAM_TOKEN=... SUPABASE_URL=... SUPABASE_KEY=... python main.py
```

Don't use the production token or database locally. It would disconnect the deployed bot and mark flats as seen before they are sent.

### Environment variables

| Variable | Required | Description |
|---|---|---|
| `TELEGRAM_TOKEN` | yes | Bot token from @BotFather |
| `SUPABASE_URL` | yes | Supabase project URL |
| `SUPABASE_KEY` | yes | Supabase service role key |
| `WEBHOOK_URL` | no | Public base URL. If set, the bot uses a webhook instead of polling. |
| `PORT` | no | Webhook port, 8080 by default |
| `SENTRY_DSN` | no | Turns on Sentry error tracking |

## Tests

The tests run offline and need no credentials:

```bash
pip install -r requirements-dev.txt
pytest
```

To check the scrapers against the real websites, run `python test_pipeline.py -v`. It sends no messages.

## Deployment

Railway builds the `Dockerfile` and deploys every push to `main`. GitHub Actions runs the tests on every pull request and push to `main`. For failing tests to stop a deploy, **Wait for CI** must be turned on in the Railway service settings.

If a change adds a database column, run the updated `schema.sql` in production before deploying.

## How it works

- `main.py`: the bot, scheduled jobs and notifications
- `scraper.py`: one scraper per landlord, using httpx and BeautifulSoup
- `filters.py`: decides whether a flat matches a user's search

See [CLAUDE.md](CLAUDE.md) for the architecture, the quirks of each landlord's website and how to add a landlord.
