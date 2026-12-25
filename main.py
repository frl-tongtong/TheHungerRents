import asyncio
import os
import re
import sys
import logging
from datetime import time, datetime, timezone, timedelta
from enum import Enum
import httpx
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, NetworkError, RetryAfter
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters,
    ContextTypes, ConversationHandler
)
from scraper import run_scraper, SCRAPER_NAMES
from filters import PLATTENBAU_YEARS, filter_listing

import sentry_sdk

# ─── Configure Sentry exception tracking ────────────────────────────────────────────────

sentry_sdk.init(
    dsn=os.environ.get("SENTRY_DSN"),
)

# ─── Logging ────────────────────────────────────────────────
_formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")

_stdout_handler = logging.StreamHandler(sys.stdout)
_stdout_handler.setLevel(logging.DEBUG)
_stdout_handler.addFilter(lambda r: r.levelno < logging.ERROR)
_stdout_handler.setFormatter(_formatter)

_stderr_handler = logging.StreamHandler(sys.stderr)
_stderr_handler.setLevel(logging.ERROR)
_stderr_handler.setFormatter(_formatter)

logging.basicConfig(level=logging.INFO, handlers=[_stdout_handler, _stderr_handler])
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# ─── Config ─────────────────────────────────────────────────
TOKEN = os.environ["TELEGRAM_TOKEN"]
SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]

HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json",
    "Prefer": "return=representation"
}

# ─── Conversation States ────────────────────────────────────
BUDGET, BUDGET_CUSTOM, ZIMMER, WBS, PLATTENBAU = range(5)

# ─── Constants ──────────────────────────────────────────────
ZIMMER_OPTIONS = ["1+", "2+", "3+", "egal"]
PLATTENBAU_QUESTION = (
    "🏢 Möchtest du auch Wohnungen im Plattenbau sehen?\n\n"
    f"Ich erkenne sie am Baujahr ({PLATTENBAU_YEARS[0]}–{PLATTENBAU_YEARS[1]}). "
    "Wohnungen ohne Baujahr zeige ich immer an."
)


# ─── Database Helpers ───────────────────────────────────────

def db_get(table, filters=None):
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    params = filters or {}
    try:
        r = httpx.get(url, headers=HEADERS, params=params)
        if r.status_code == 200:
            return r.json()
        logger.error(f"db_get {table} failed: {r.status_code} {r.text[:200]}")
        return None
    except Exception as e:
        logger.error(f"db_get {table} exception: {e}")
        return None


def db_upsert(table, data):
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    headers = {**HEADERS, "Prefer": "resolution=merge-duplicates,return=representation"}
    data["modified_at"] = datetime.now(timezone.utc).isoformat()
    try:
        r = httpx.post(url, headers=headers, json=data)
        if r.status_code in (200, 201):
            return True
        logger.error(f"db_upsert {table} failed: {r.status_code} {r.text[:200]}")
    except Exception as e:
        logger.error(f"db_upsert {table} exception: {e}")
    return False


def db_update(table, data, filters):
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    try:
        r = httpx.patch(url, headers=HEADERS, json=data, params=filters)
        if r.status_code in (200, 204):
            return True
        logger.error(f"db_update {table} failed: {r.status_code} {r.text[:200]}")
    except Exception as e:
        logger.error(f"db_update {table} exception: {e}")
    return False


# ─── Budget Parser ──────────────────────────────────────────

def parse_budget(text: str):
    """Parse user input into a budget integer. Returns None if invalid."""
    cleaned = re.sub(r'[^\d.,]', '', text.strip())
    if not cleaned:
        return None

    if ',' in cleaned and '.' in cleaned:
        if cleaned.rindex(',') > cleaned.rindex('.'):
            # German: 1.100,50
            cleaned = cleaned.replace('.', '').replace(',', '.')
        else:
            # English: 1,100.50
            cleaned = cleaned.replace(',', '')
    elif ',' in cleaned:
        parts = cleaned.split(',')
        if len(parts) == 2 and len(parts[1]) == 3:
            cleaned = cleaned.replace(',', '')   # 1,100 → 1100
        else:
            cleaned = cleaned.replace(',', '.')  # 850,50 → 850.5
    elif '.' in cleaned:
        parts = cleaned.split('.')
        if len(parts) == 2 and len(parts[1]) == 3:
            cleaned = cleaned.replace('.', '')   # 1.100 → 1100
        # else: 850.50 stays

    try:
        value = int(float(cleaned))
        if 200 <= value <= 5000:
            return value
        return None
    except (ValueError, OverflowError):
        return None


def format_budget(value):
    """Format budget integer for display: 1100 → '1.100€'"""
    if value >= 99999:
        return "egal"
    return f"{value:,}€".replace(",", ".")


# ─── Keyboards ──────────────────────────────────────────────

def budget_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("bis 500€", callback_data="budget:500")],
        [InlineKeyboardButton("bis 1.000€", callback_data="budget:1000")],
        [InlineKeyboardButton("bis 1.500€", callback_data="budget:1500")],
        [InlineKeyboardButton("egal", callback_data="budget:99999")],
        [InlineKeyboardButton("✏️ Eigenen Betrag", callback_data="budget:custom")],
    ])


def zimmer_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(z, callback_data=f"zimmer:{z}")]
        for z in ZIMMER_OPTIONS
    ])


def wbs_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Ja, ich habe einen WBS", callback_data="wbs:yes")],
        [InlineKeyboardButton("❌ Nein, kein WBS", callback_data="wbs:no")],
    ])


def plattenbau_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Ja, alle anzeigen", callback_data="plattenbau:show")],
        [InlineKeyboardButton("🚫 Nein, Plattenbau ausblenden", callback_data="plattenbau:hide")],
    ])


# ─── /start ─────────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    context.user_data.clear()

    await update.message.reply_text(
        f"🏠 Willkommen bei *TheHungerRents*, {user.first_name}!\n\n"
        "Ich durchsuche Hausverwaltungsseiten in Dresden und Umgebung nach neuen Wohnungen "
        "und schicke dir sofort eine Nachricht wenn etwas Passendes auftaucht.\n\n"
        "Lass uns kurz deine Suchpräferenzen einstellen!",
        parse_mode="Markdown"
    )
    await update.message.reply_text(
        "💶 Was ist dein maximales Budget (Warmmiete)?",
        reply_markup=budget_keyboard()
    )
    return BUDGET


# ─── /einstellungen ─────────────────────────────────────────

async def einstellungen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()

    await update.message.reply_text(
        "🔧 Einstellungen aktualisieren.\n\n"
        "💶 Was ist dein maximales Budget (Warmmiete)?",
        reply_markup=budget_keyboard()
    )
    return BUDGET


# ─── Budget Handlers ────────────────────────────────────────

async def budget_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    choice = query.data.split(":")[1]

    if choice == "custom":
        await query.edit_message_text(
            "💶 Schreib dein maximales Budget als Zahl, z.B. `1100`",
            parse_mode="Markdown"
        )
        return BUDGET_CUSTOM

    budget = int(choice)
    context.user_data["budget"] = budget
    await query.edit_message_text(f"💶 Budget: {format_budget(budget)}")
    await query.message.reply_text(
        "🚪 Wie viele Zimmer mindestens?",
        reply_markup=zimmer_keyboard()
    )
    return ZIMMER


async def budget_custom_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    value = parse_budget(update.message.text)

    if value is None:
        await update.message.reply_text(
            "🤔 Das hab ich nicht erkannt. "
            "Schreib einfach eine Zahl zwischen 200 und 5.000, z.B. `1100`",
            parse_mode="Markdown"
        )
        return BUDGET_CUSTOM

    context.user_data["budget"] = value
    await update.message.reply_text(f"💶 Budget: {format_budget(value)}")
    await update.message.reply_text(
        "🚪 Wie viele Zimmer mindestens?",
        reply_markup=zimmer_keyboard()
    )
    return ZIMMER


# ─── Zimmer Handler ─────────────────────────────────────────

async def zimmer_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    zimmer = query.data.split(":")[1]
    context.user_data["zimmer"] = zimmer
    await query.edit_message_text(f"🚪 Zimmer: {zimmer}")
    await query.message.reply_text(
        "📋 Hast du einen Wohnberechtigungsschein (WBS)?",
        reply_markup=wbs_keyboard()
    )
    return WBS


# ─── WBS Handler ────────────────────────────────────────────

async def wbs_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    wbs = query.data.split(":")[1] == "yes"
    context.user_data["wbs"] = wbs
    await query.edit_message_text(f"📋 WBS: {'ja' if wbs else 'nein'}")
    await query.message.reply_text(PLATTENBAU_QUESTION, reply_markup=plattenbau_keyboard())
    return PLATTENBAU


# ─── Plattenbau Handler ─────────────────────────────────────

async def plattenbau_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    prefs = {
        "user_id": str(query.from_user.id),
        "budget": context.user_data.get("budget", 99999),
        "zimmer": context.user_data.get("zimmer", "egal"),
        "wbs": context.user_data.get("wbs", False),
        "ohne_plattenbau": query.data.split(":")[1] == "hide",
    }

    if not db_upsert("user_preferences", {**prefs, "active": True}):
        # Stay in this step, so tapping an answer again retries the save
        await query.message.reply_text(
            "⚠️ Deine Einstellungen konnten nicht gespeichert werden. "
            "Bitte warte kurz und tippe deine Antwort noch einmal an:\n\n"
            f"{PLATTENBAU_QUESTION}",
            reply_markup=plattenbau_keyboard()
        )
        return PLATTENBAU

    await query.edit_message_text(
        f"✅ *Einstellungen gespeichert!*\n\n"
        f"💶 Budget: {format_budget(prefs['budget'])}\n"
        f"🚪 Zimmer: {prefs['zimmer']}\n"
        f"📋 WBS: {'ja' if prefs['wbs'] else 'nein'}\n"
        f"🏢 Plattenbau: {'ausblenden' if prefs['ohne_plattenbau'] else 'anzeigen'}\n\n"
        "Ich melde mich sobald etwas passt! 🏹\n\n"
        "/einstellungen – Präferenzen ändern\n"
        "/pause – Benachrichtigungen pausieren",
        parse_mode="Markdown"
    )
    # As a job, so sending many messages doesn't block other updates
    context.job_queue.run_once(
        send_current_matches, when=0,
        data=prefs,
        job_kwargs={"misfire_grace_time": None},  # run late rather than not at all
    )
    return ConversationHandler.END


# ─── /pause ─────────────────────────────────────────────────

async def pause(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = str(update.effective_user.id)
    result = db_get("user_preferences", {"user_id": f"eq.{user_id}"})
    if result is None:
        await update.message.reply_text("⚠️ Datenbankfehler — bitte kurz warten und erneut versuchen.")
        return
    if result:
        current = result[0]["active"]
        new_state = not current
        if not db_update("user_preferences", {"active": new_state}, {"user_id": f"eq.{user_id}"}):
            await update.message.reply_text("⚠️ Datenbankfehler — bitte kurz warten und erneut versuchen.")
            return
        if new_state:
            await update.message.reply_text("▶️ Benachrichtigungen wieder aktiv!")
        else:
            await update.message.reply_text(
                "⏸️ Benachrichtigungen pausiert. Mit /pause wieder aktivieren."
            )
    else:
        await update.message.reply_text(
            "Du hast noch keine Einstellungen. Starte mit /start!"
        )


# ─── Startup Announcement ───────────────────────────────────

async def announce_new_version(context: ContextTypes.DEFAULT_TYPE):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    marker = f"announce:{today}"
    already_sent = db_get("seen_listings", {"url": f"eq.{marker}"})
    if already_sent:
        logger.info("announce_new_version: already sent today, skipping")
        return

    httpx.post(
        f"{SUPABASE_URL}/rest/v1/seen_listings",
        headers=HEADERS,
        json={"url": marker, "titel": "deployment announcement"},
    )

    users = db_get("user_preferences") or []
    total = len(users)
    for user in users:
        try:
            await context.bot.send_message(
                chat_id=user["user_id"],
                text=(
                    f"🔄 *Bot neu gestartet!*\n\n"
                    f"Der Bot wurde kurz aktualisiert und läuft wieder — "
                    f"du musst nichts tun, alle deine Einstellungen bleiben erhalten.\n\n"
                    f"👥 Aktuell {total} Nutzer registriert."
                ),
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Could not announce to {user['user_id']}: {e}")


# ─── Daily Message ──────────────────────────────────────────

def _provider_from_url(url: str) -> str:
    url = url.lower()
    if "wid-dresden.de" in url: return "WiD"
    if "swg-dresden.de" in url: return "SWG"
    if "wgs-dresden.de" in url: return "WGS"
    if "wgaufbau-dresden.de" in url: return "Aufbau"
    if "vonovia.de" in url: return "Vonovia"
    if "wgf-freital.de" in url: return "WGF Freital"
    if "gewo-freital.de" in url: return "gewo Freital"
    if "wbv-coswig" in url: return "WBV Coswig"
    if "immo.fio.de" in url: return "WIR Radebeul"
    return "Sonstige"


async def daily_message(context: ContextTypes.DEFAULT_TYPE):
    try:
        # ── Scraper health (last known run) ──────────────────
        health_lines = []
        for stat in last_scraper_stats:
            if stat["error"]:
                icon = "❌"
                detail = "error"
            elif stat["count"] == 0:
                zeros = consecutive_zeros.get(stat["name"], 0)
                icon = "⚠️" if zeros >= ZERO_ALERT_THRESHOLD else "🟡"
                detail = f"0 listings found on site ({zeros}x in a row)"
            else:
                new = stat.get("new_count", 0)
                icon = "✅"
                detail = f"{stat['count']} found, {new} new"
            health_lines.append(f"{icon} {stat['name']}: {detail}")

        health_text = "\n\n*Scraper Health:*\n" + "\n".join(health_lines) if health_lines else ""

        # ── New listings in last 24h (from seen_listings) ────
        listings_text = ""
        try:
            since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
            recent = db_get("seen_listings", {
                "created_at": f"gt.{since}",
                "order": "created_at.desc",
                "limit": "200",
            })
            if recent is not None:
                by_provider: dict[str, list[str]] = {}
                for item in recent:
                    p = _provider_from_url(item.get("url", ""))
                    by_provider.setdefault(p, []).append(item.get("titel", "?"))

                lines = [f"*Neue Listings letzte 24h: {len(recent)}*"]
                for p in SCRAPER_NAMES:
                    titles = by_provider.get(p, [])
                    if titles:
                        lines.append(f"✅ {p}: {len(titles)}")
                        for t in titles[:2]:
                            lines.append(f"  • {t[:60]}")
                        if len(titles) > 2:
                            lines.append(f"  … +{len(titles) - 2} weitere")
                    else:
                        lines.append(f"⚠️ {p}: 0 neue")
                listings_text = "\n\n" + "\n".join(lines)
        except Exception as e:
            listings_text = f"\n\n⚠️ Listings-Abfrage fehlgeschlagen: {e}"

        await context.bot.send_message(
            chat_id=ADMIN_USER_ID,
            text=f"Good morning! This is your reminder that Maik loves you dearly! ❤️🥰💖{health_text}{listings_text}",
            parse_mode="Markdown",
        )
    except Exception as e:
        logger.warning(f"Could not send daily message to test user: {e}")


# ─── Scraper Health Tracking ────────────────────────────────
ADMIN_USER_ID = 446162891
consecutive_zeros: dict[str, int] = {}
last_scraper_stats: list[dict] = []

ZERO_ALERT_THRESHOLD = 3  # alert after this many consecutive zero-result runs


# ─── Listing Notifications ──────────────────────────────────
MAX_CURRENT_MATCHES = 10  # cap on already-online listings sent after setup

current_listings: list[dict] = []  # everything online as of the last scraper run
sent_listings: set[tuple[str, str]] = set()  # (user_id, url), since the last restart


class SendResult(Enum):
    SENT = "sent"
    ALREADY_SENT = "already sent"
    RETRY = "retry"                # temporary problem, e.g. a timeout
    RATE_LIMITED = "rate limited"  # too many messages, stop sending for now
    FAILED = "failed"              # permanent, e.g. the user blocked the bot


async def send_listing(bot, user_id, listing) -> SendResult:
    """Send one listing, unless this user already got it."""
    key = (str(user_id), listing.get("url", ""))
    if key in sent_listings:
        return SendResult.ALREADY_SENT
    sent_listings.add(key)

    # ── Build WBS line for notification ──
    wbs_line = "📋 WBS erforderlich\n" if listing.get("wbs") else "📋 Kein WBS erforderlich\n"

    baujahr_line = f"🏗️ Baujahr {listing['baujahr']}\n" if listing.get("baujahr") else ""

    # ── Send notification ──
    plz = listing.get("plz", "")
    location = f"{listing.get('bezirk', '?')} ({plz})" if plz else listing.get('bezirk', '?')
    url = listing.get('url', '')
    msg = (
        f"🏠 <b>Neue Wohnung gefunden!</b>\n\n"
        f"📍 {location}\n"
        f"🚪 {listing.get('zimmer', '?')} Zimmer\n"
        f"💶 {listing['preis'] if listing.get('preis') is not None else '?'}€ warm\n"
        f"📐 {listing.get('groesse') or '?'} m²\n"
        f"{baujahr_line}"
        f"{wbs_line}"
        f"🏢 {listing.get('anbieter', '?')}\n\n"
        f"🔗 <a href='{url}'>Zur Wohnung</a>"
    )
    bild = listing.get("bild")
    try:
        if bild:
            try:
                await bot.send_photo(
                    chat_id=user_id, photo=bild, caption=msg,
                    parse_mode="HTML"
                )
                return SendResult.SENT
            except RetryAfter:
                raise
            except Exception as e:
                logger.warning(f"Could not send photo to {user_id}, sending text instead: {e}")
        await bot.send_message(
            chat_id=user_id, text=msg,
            parse_mode="HTML", disable_web_page_preview=False
        )
        return SendResult.SENT
    except Exception as e:
        logger.error(f"Could not send to {user_id}: {e}")
        sent_listings.discard(key)
        if isinstance(e, RetryAfter):
            return SendResult.RATE_LIMITED
        # BadRequest is a NetworkError too, but trying again won't fix it
        if isinstance(e, NetworkError) and not isinstance(e, BadRequest):
            return SendResult.RETRY
        return SendResult.FAILED


async def send_current_matches(context: ContextTypes.DEFAULT_TYPE):
    """After setup: send matching listings that are already online. scraper_job
    never would, because they are already marked as seen."""
    user = context.job.data
    user_id = user["user_id"]

    if not current_listings:
        # Only right after a restart; scraper_job covers new listings from here on
        logger.info("send_current_matches: no scraper run yet, retrying in 30s")
        if user.get("retries", 0) < 10:
            context.job_queue.run_once(
                send_current_matches, when=30,
                data={**user, "retries": user.get("retries", 0) + 1},
                job_kwargs={"misfire_grace_time": None},
            )
        return

    matches = [
        l for l in current_listings
        if filter_listing(l, user)[0] and (user_id, l["url"]) not in sent_listings
    ]
    # Cheapest first, unknown prices last
    matches.sort(key=lambda l: (not l.get("preis"), l.get("preis") or 0))
    batch = matches[:MAX_CURRENT_MATCHES]
    remaining = len(matches) - len(batch)
    logger.info(f"send_current_matches: {len(matches)} matches, sending {len(batch)}")
    if not batch:
        return

    try:
        await context.bot.send_message(
            chat_id=user_id,
            text="🔎 Diese passenden Wohnungen sind gerade schon online:",
        )
    except Exception as e:
        logger.error(f"Could not send to {user_id}: {e}")
        return

    for listing in batch:
        await send_listing(context.bot, user_id, listing)
        await asyncio.sleep(1)  # Telegram allows about 1 message/s per chat

    if remaining:
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=(
                    f"➕ Es gibt noch {remaining} weitere passende Wohnungen. "
                    "Geh noch einmal durch /einstellungen, um die nächsten zu sehen."
                ),
            )
        except Exception as e:
            logger.error(f"Could not send to {user_id}: {e}")


# ─── Scraper Job ────────────────────────────────────────────

async def scraper_job(context: ContextTypes.DEFAULT_TYPE):
    global last_scraper_stats, current_listings
    logger.info("Running scraper...")
    try:
        new_listings, scraper_stats, online = await asyncio.wait_for(
            run_scraper(SUPABASE_URL, SUPABASE_KEY), timeout=200
        )
    except asyncio.TimeoutError:
        logger.error("scraper_job timed out after 200s")
        return
    last_scraper_stats = scraper_stats
    current_listings = online

    for stat in scraper_stats:
        name = stat["name"]
        if stat["error"]:
            consecutive_zeros[name] = consecutive_zeros.get(name, 0) + 1
            try:
                await context.bot.send_message(
                    chat_id=ADMIN_USER_ID,
                    text=f"⚠️ Scraper error: *{name}*\n`{stat['error']}`",
                    parse_mode="Markdown",
                )
            except Exception as e:
                logger.warning(f"Could not send scraper alert: {e}")
        elif stat["count"] == 0:
            consecutive_zeros[name] = consecutive_zeros.get(name, 0) + 1
            if consecutive_zeros[name] == ZERO_ALERT_THRESHOLD:
                try:
                    await context.bot.send_message(
                        chat_id=ADMIN_USER_ID,
                        text=f"⚠️ *{name}* found 0 listings on the website for {ZERO_ALERT_THRESHOLD} consecutive runs. Scraper may be broken.",
                        parse_mode="Markdown",
                    )
                except Exception as e:
                    logger.warning(f"Could not send scraper alert: {e}")
        else:
            was_alerting = consecutive_zeros.get(name, 0) >= ZERO_ALERT_THRESHOLD
            consecutive_zeros[name] = 0
            if was_alerting:
                try:
                    await context.bot.send_message(
                        chat_id=ADMIN_USER_ID,
                        text=f"✅ *{name}* recovered — found {stat['count']} listings again.",
                        parse_mode="Markdown",
                    )
                except Exception as e:
                    logger.warning(f"Could not send recovery alert: {e}")

    if not new_listings:
        logger.info("No new listings found.")
        return

    # If the user fetch fails, skip everything: nothing is marked as seen yet,
    # so the next run finds the same listings again.
    users = db_get("user_preferences", {"active": "eq.true"})
    if users is None:
        logger.error("scraper_job: could not fetch users — skipping mark-as-seen and notifications (will retry next run)")
        return

    # Mark a listing as seen only after sending it. If Telegram fails, it stays
    # unseen and the next run tries again; sent_listings keeps users who already
    # got it from getting it twice.
    rate_limited = set()  # user IDs that get nothing more in this run
    retry_count = 0
    async with httpx.AsyncClient(timeout=10) as client:
        for listing in new_listings:
            retry = False
            for user in users:
                user_id = user["user_id"]
                if not filter_listing(listing, user)[0]:
                    continue
                if user_id in rate_limited:
                    retry = True
                    continue
                result = await send_listing(context.bot, user_id, listing)
                if result is SendResult.RATE_LIMITED:
                    rate_limited.add(user_id)
                    retry = True
                elif result is SendResult.RETRY:
                    retry = True
                elif result is SendResult.SENT:
                    await asyncio.sleep(1)  # Telegram allows about 1 message/s per chat

            if retry:
                retry_count += 1
            else:
                await mark_seen(client, listing)

    if retry_count:
        logger.warning(f"{retry_count} listings could not be sent, retrying next run")


async def mark_seen(client, listing):
    try:
        r = await client.post(
            f"{SUPABASE_URL}/rest/v1/seen_listings",
            headers=HEADERS,
            json={"url": listing["url"], "titel": listing.get("titel", "")},
        )
        if r.status_code not in (200, 201, 409):  # 409: already marked
            logger.error(f"Could not mark as seen: {r.status_code} {r.text[:200]}")
    except Exception as e:
        logger.error(f"DB error marking seen: {e}")


# ─── Main ───────────────────────────────────────────────────

def main():
    app = Application.builder().token(TOKEN).build()

    conv = ConversationHandler(
        entry_points=[
            CommandHandler("start", start),
            CommandHandler("einstellungen", einstellungen),
        ],
        states={
            BUDGET: [
                CallbackQueryHandler(budget_callback, pattern="^budget:")
            ],
            BUDGET_CUSTOM: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, budget_custom_handler)
            ],
            ZIMMER: [
                CallbackQueryHandler(zimmer_callback, pattern="^zimmer:")
            ],
            WBS: [
                CallbackQueryHandler(wbs_callback, pattern="^wbs:")
            ],
            PLATTENBAU: [
                CallbackQueryHandler(plattenbau_callback, pattern="^plattenbau:")
            ],
        },
        fallbacks=[CommandHandler("start", start)],
    )

    app.add_handler(conv)
    app.add_handler(CommandHandler("pause", pause))
    app.job_queue.run_once(announce_new_version, when=3)
    app.job_queue.run_daily(daily_message, time=time(8, 0))
    app.job_queue.run_repeating(scraper_job, interval=120, first=10, job_kwargs={"max_instances": 1})

    logger.info("TheHungerRents is running 🏹")
    webhook_url = os.environ.get("WEBHOOK_URL")
    if webhook_url:
        app.run_webhook(
            listen="0.0.0.0",
            port=int(os.environ.get("PORT", 8080)),
            url_path=TOKEN,
            webhook_url=f"{webhook_url}/{TOKEN}",
            drop_pending_updates=True,
        )
    else:
        app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
