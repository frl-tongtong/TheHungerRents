"""The real Application from main.main(), with fake Telegram and Supabase servers."""
import asyncio
import json
from urllib.parse import parse_qs

import httpx
import pytest
from telegram import Update
from telegram.ext import Application

import main

API = "https://api.telegram.org/bot123:TEST"
CHAT = 1


class Bot:
    def __init__(self, web, monkeypatch):
        self.sent = []       # (method, parameters) for each Telegram call
        self.fail_photos = False
        self.fail = None     # function(method, params) returning an error response, exception or None
        self.errors = []
        self.update_id = 0
        web.add(f"{API}/getMe", {"ok": True, "result": {
            "id": 123, "is_bot": True, "first_name": "Bot", "username": "test_bot"}}, "POST")
        for method in ("sendMessage", "sendPhoto", "editMessageText", "answerCallbackQuery"):
            web.add(f"{API}/{method}", self._telegram, "POST")

        # One loop for the whole test, because the Application's queues are tied to it
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        built = []
        monkeypatch.setattr(Application, "run_polling", lambda app, **kwargs: built.append(app))
        main.main()
        self.app = built[0]

        async def on_error(update, context):
            self.errors.append(context.error)
        self.app.add_error_handler(on_error)

    def _telegram(self, request):
        method = request.url.path.rsplit("/", 1)[1]
        params = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        failure = self.fail and self.fail(method, params)
        if failure:
            return failure
        if method == "sendPhoto" and self.fail_photos:
            return httpx.Response(400, json={"ok": False, "error_code": 400, "description": "Bad Request: wrong photo"})
        self.sent.append((method, params))
        return {"ok": True, "result": True if method == "answerCallbackQuery" else self._message()}

    def _message(self, text="x"):
        return {"message_id": 1, "date": 0, "chat": {"id": CHAT, "type": "private"}, "text": text}

    def texts(self, chat=None):
        return [p.get("text") or p.get("caption") for m, p in self.sent
                if m != "answerCallbackQuery" and (chat is None or p["chat_id"] == str(chat))]

    def jobs(self, name):
        return [j for j in self.app.job_queue.jobs() if j.name == name]

    def talk(self, *steps):
        """Send user input: 'text', '/command' or a button as ('callback data',)."""
        async def go():
            await self.app.initialize()
            for step in steps:
                self.update_id += 1
                person = {"id": CHAT, "is_bot": False, "first_name": "Test"}
                if isinstance(step, tuple):
                    body = {"callback_query": {"id": "1", "from": person, "chat_instance": "1",
                                               "data": step[0], "message": self._message()}}
                else:
                    message = {**self._message(step), "from": person}
                    if step.startswith("/"):
                        message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(step)}]
                    body = {"message": message}
                await self.app.process_update(Update.de_json({"update_id": self.update_id, **body}, self.app.bot))
        self.loop.run_until_complete(go())
        assert not self.errors

    def run_job(self, name):
        async def go():
            await self.app.initialize()
            await self.jobs(name)[-1].run(self.app)
        self.loop.run_until_complete(go())
        assert not self.errors


@pytest.fixture
def bot(web, db, monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda seconds, *args: real_sleep(0))
    bot = Bot(web, monkeypatch)
    yield bot
    bot.loop.close()
    asyncio.set_event_loop(None)


def listing(n=1, **fields):
    return {"titel": f"Wohnung {n}", "preis": 800, "zimmer": 2, "groesse": "60", "bezirk": "Striesen, Dresden",
            "plz": "01309", "wbs": False, "url": f"https://swg-dresden.de/{n}", "bild": None,
            "anbieter": "SWG", **fields}


@pytest.fixture
def scraped(monkeypatch):
    """Set what the next scraper run finds: scraped(new, stats=..., online=...)."""
    def set_result(new=(), stats=(), online=None):
        async def fake(url, key):
            return list(new), [dict(s) for s in stats], list(new if online is None else online)
        monkeypatch.setattr(main, "run_scraper", fake)
    return set_result


# ── Setup conversation ───────────────────────────────────────

def test_start_saves_preferences(bot, db):
    bot.talk("/start", ("budget:1000",), ("zimmer:2+",), ("wbs:yes",), ("plattenbau:show",))
    saved = db.users["1"]
    assert (saved["budget"], saved["zimmer"], saved["wbs"], saved["active"]) == (1000, "2+", True, True)
    assert "Einstellungen gespeichert" in bot.texts()[-1]
    assert bot.jobs("send_current_matches")[0].data == {
        "user_id": "1", "budget": 1000, "zimmer": "2+", "wbs": True, "ohne_plattenbau": False}


@pytest.mark.parametrize("answer, hidden, summary", [
    ("plattenbau:hide", True, "Plattenbau: ausblenden"), ("plattenbau:show", False, "Plattenbau: anzeigen"),
])
def test_plattenbau_choice_is_saved(bot, db, answer, hidden, summary):
    bot.talk("/start", ("budget:1000",), ("zimmer:2+",), ("wbs:no",))
    assert db.users == {}  # nothing is saved before the last question
    assert "1970–1990" in bot.texts()[-1]
    bot.talk((answer,))
    assert db.users["1"]["ohne_plattenbau"] is hidden
    assert summary in bot.texts()[-1]


def test_plattenbau_choice_can_be_changed(bot, db):
    db.add_user(ohne_plattenbau=True)
    bot.talk("/einstellungen", ("budget:1000",), ("zimmer:2+",), ("wbs:no",), ("plattenbau:show",))
    assert db.users["1"]["ohne_plattenbau"] is False


WRITE_FAILURES = pytest.mark.parametrize(
    "failure", [httpx.Response(500, text="down"), httpx.ConnectError("offline")], ids=["http500", "offline"])


@WRITE_FAILURES
def test_failed_save_is_reported_and_can_be_retried(bot, db, failure):
    db.fail_writes = failure
    bot.talk("/start", ("budget:1000",), ("zimmer:2+",), ("wbs:yes",), ("plattenbau:show",))
    assert db.users == {}
    assert "nicht gespeichert" in bot.texts()[-1]
    assert not any("Einstellungen gespeichert" in text for text in bot.texts())
    assert bot.jobs("send_current_matches") == []

    db.fail_writes = None
    bot.talk(("plattenbau:show",))
    saved = db.users["1"]
    assert (saved["budget"], saved["zimmer"], saved["wbs"]) == (1000, "2+", True)
    assert "Einstellungen gespeichert" in bot.texts()[-1]


@WRITE_FAILURES
def test_failed_pause_is_reported(bot, db, failure):
    db.add_user()
    db.fail_writes = failure
    bot.talk("/pause")
    assert db.users["1"]["active"] is True
    [text] = bot.texts()
    assert "Datenbankfehler" in text


def test_custom_budget_asks_again_until_valid(bot, db):
    bot.talk("/start", ("budget:custom",), "keine Ahnung", "50")
    assert bot.texts()[-1].startswith("🤔")
    bot.talk("1.100", ("zimmer:egal",), ("wbs:no",), ("plattenbau:show",))
    assert (db.users["1"]["budget"], db.users["1"]["zimmer"], db.users["1"]["wbs"]) == (1100, "egal", False)


def test_einstellungen_overwrites_preferences(bot, db):
    db.add_user(budget=500, zimmer="1+")
    bot.talk("/einstellungen", ("budget:99999",), ("zimmer:3+",), ("wbs:no",), ("plattenbau:show",))
    assert (db.users["1"]["budget"], db.users["1"]["zimmer"]) == (99999, "3+")


def test_start_restarts_an_unfinished_setup(bot, db):
    bot.talk("/start", ("budget:500",), "/start", ("budget:1500",), ("zimmer:1+",), ("wbs:no",), ("plattenbau:show",))
    assert db.users["1"]["budget"] == 1500


def test_pause_toggles(bot, db):
    db.add_user()
    bot.talk("/pause")
    assert db.users["1"]["active"] is False
    bot.talk("/pause")
    assert db.users["1"]["active"] is True


def test_pause_without_preferences(bot):
    bot.talk("/pause")
    assert "noch keine Einstellungen" in bot.texts()[-1]


def test_pause_when_database_is_down(bot, db):
    db.fail_users = True
    bot.talk("/pause")
    assert "Datenbankfehler" in bot.texts()[-1]


# ── New listings ─────────────────────────────────────────────

def test_new_listing_goes_only_to_matching_active_users(bot, db, scraped):
    db.add_user("1", budget=1000)
    db.add_user("2", budget=500)
    db.add_user("3", budget=1000, active=False)
    scraped([listing()])
    bot.run_job("scraper_job")
    [(method, message)] = bot.sent
    assert (method, message["chat_id"]) == ("sendMessage", "1")
    for part in ("Striesen, Dresden (01309)", "2 Zimmer", "800€ warm", "60 m²", "Kein WBS", "SWG",
                 "https://swg-dresden.de/1"):
        assert part in message["text"]


def test_new_plattenbau_goes_only_to_users_who_want_it(bot, db, scraped):
    db.add_user("1", ohne_plattenbau=True)
    db.add_user("2", ohne_plattenbau=False)
    db.add_user("3")  # saved before the option existed
    scraped([listing(1, baujahr=1978), listing(2, baujahr=1928), listing(3, baujahr=None)])
    bot.run_job("scraper_job")
    urls = {chat: [n for n in (1, 2, 3) if any(f"swg-dresden.de/{n}'" in t for t in bot.texts(chat))]
            for chat in (1, 2, 3)}
    assert urls == {1: [2, 3], 2: [1, 2, 3], 3: [1, 2, 3]}


def test_baujahr_is_shown_only_when_known(bot, db, scraped):
    db.add_user()
    scraped([listing(1, baujahr=1928), listing(2)])
    bot.run_job("scraper_job")
    assert "Baujahr 1928" in bot.texts()[0] and "Baujahr" not in bot.texts()[1]


def test_unknown_values_and_missing_plz_in_message(bot, db, scraped):
    db.add_user()
    scraped([listing(preis=None, plz="", groesse=None)])
    bot.run_job("scraper_job")
    text = bot.texts()[0]
    assert "?€ warm" in text and "? m²" in text and "📍 Striesen, Dresden\n" in text


def test_all_new_listings_are_marked_seen_even_without_a_match(bot, db, scraped):
    db.add_user(budget=500)
    scraped([listing(1), listing(2)])
    bot.run_job("scraper_job")
    assert set(db.seen) == {"https://swg-dresden.de/1", "https://swg-dresden.de/2"}
    assert bot.sent == []


def test_listings_are_retried_when_users_cannot_be_loaded(bot, db, scraped):
    db.add_user()
    scraped([listing()])
    db.fail_users = True
    bot.run_job("scraper_job")
    assert db.seen == {} and bot.sent == []
    db.fail_users = False
    bot.run_job("scraper_job")
    assert len(bot.sent) == 1


def test_listing_is_sent_once(bot, db, scraped):
    db.add_user()
    scraped([listing()])
    bot.run_job("scraper_job")
    bot.run_job("scraper_job")
    assert len(bot.sent) == 1


def test_photo_is_used_and_falls_back_to_text(bot, db, scraped):
    db.add_user()
    scraped([listing(1, bild="https://swg-dresden.de/a.jpg")])
    bot.run_job("scraper_job")
    bot.fail_photos = True
    scraped([listing(2, bild="https://swg-dresden.de/b.jpg")])
    bot.run_job("scraper_job")
    assert [method for method, _ in bot.sent] == ["sendPhoto", "sendMessage"]


# ── Retrying failed messages ─────────────────────────────────

def telegram_error(code, description, **parameters):
    return httpx.Response(code, json={
        "ok": False, "error_code": code, "description": description, "parameters": parameters})


TOO_MANY = telegram_error(429, "Too Many Requests: retry after 30", retry_after=30)


@pytest.mark.parametrize("bild", [None, "https://swg-dresden.de/a.jpg"], ids=["text", "photo"])
@pytest.mark.parametrize("failure", [
    httpx.ReadTimeout("slow"), httpx.ConnectError("offline"), telegram_error(502, "Bad Gateway"), TOO_MANY,
], ids=["timeout", "offline", "http502", "rate_limit"])
def test_temporary_failure_is_retried_in_the_next_run(bot, db, scraped, failure, bild):
    db.add_user()
    scraped([listing(bild=bild)])
    bot.fail = lambda method, params: failure
    bot.run_job("scraper_job")
    assert db.seen == {} and bot.sent == []

    bot.fail = None
    bot.run_job("scraper_job")
    assert len(bot.sent) == 1
    assert list(db.seen) == ["https://swg-dresden.de/1"]


@pytest.mark.parametrize("failure", [
    telegram_error(403, "Forbidden: bot was blocked by the user"), telegram_error(400, "Bad Request: chat not found"),
], ids=["blocked", "bad_request"])
def test_permanent_failure_is_not_retried(bot, db, scraped, failure):
    db.add_user()
    scraped([listing()])
    bot.fail = lambda method, params: failure
    bot.run_job("scraper_job")
    assert list(db.seen) == ["https://swg-dresden.de/1"]
    assert main.sent_listings == set()


def test_rate_limit_stops_sending_to_that_user_only(bot, db, scraped):
    db.add_user("1")
    db.add_user("2")
    scraped([listing(1), listing(2), listing(3, preis=5000)])
    attempts = []

    def fail(method, params):
        attempts.append(params["chat_id"])
        return TOO_MANY if params["chat_id"] == "1" else None
    bot.fail = fail
    bot.run_job("scraper_job")
    assert attempts == ["1", "2", "2"]
    assert list(db.seen) == ["https://swg-dresden.de/3"]  # matches nobody, so nothing to retry


def test_rate_limited_photo_is_not_followed_by_a_text(bot, db, scraped):
    db.add_user()
    scraped([listing(bild="https://swg-dresden.de/a.jpg")])
    attempts = []

    def fail(method, params):
        attempts.append(method)
        return TOO_MANY
    bot.fail = fail
    bot.run_job("scraper_job")
    assert attempts == ["sendPhoto"]


def test_retry_does_not_repeat_messages_that_arrived(bot, db, scraped):
    db.add_user("1")
    db.add_user("2")
    scraped([listing(1), listing(2)])
    bot.fail = lambda method, params: (
        httpx.ReadTimeout("slow") if params["chat_id"] == "2" and "dresden.de/1" in params["text"] else None)
    bot.run_job("scraper_job")
    assert list(db.seen) == ["https://swg-dresden.de/2"]
    bot.fail = None
    scraped([listing(1)])
    bot.run_job("scraper_job")
    assert len(bot.texts("1")) == 2 and len(bot.texts("2")) == 2
    assert len(db.seen) == 2


def test_listing_is_not_sent_again_when_marking_it_seen_failed(bot, db, web, scraped):
    db.add_user()
    scraped([listing()])
    url = "https://db.test/rest/v1/seen_listings"
    working = web.routes[("POST", url)]
    web.add(url, httpx.Response(500, text="down"), "POST")
    bot.run_job("scraper_job")
    assert db.seen == {}
    web.add(url, working, "POST")
    bot.run_job("scraper_job")
    assert len(bot.sent) == 1 and len(db.seen) == 1


# ── Listings already online after setup ──────────────────────

def test_current_matches_cheapest_first_in_batches(bot, db):
    main.current_listings = (
        [listing(99, preis=None)] + [listing(n, preis=900 - n) for n in range(11)] + [listing(50, preis=5000)]
    )
    bot.talk("/start", ("budget:1000",), ("zimmer:2+",), ("wbs:no",), ("plattenbau:show",))
    bot.sent.clear()
    bot.run_job("send_current_matches")
    texts = bot.texts()
    assert "schon online" in texts[0]
    assert [f"{890 + i}€ warm" in text for i, text in enumerate(texts[1:11])] == [True] * 10
    assert "noch 2 weitere" in texts[11] and len(texts) == 12

    bot.sent.clear()
    bot.run_job("send_current_matches")
    assert len(bot.sent) == 3  # intro, the last known price, the unknown price
    assert "900€ warm" in bot.texts()[1] and "?€ warm" in bot.texts()[2]


def test_current_matches_respect_the_plattenbau_choice(bot, db):
    main.current_listings = [listing(1, baujahr=1978), listing(2, baujahr=1928), listing(3, baujahr=None)]
    bot.talk("/start", ("budget:1000",), ("zimmer:2+",), ("wbs:no",), ("plattenbau:hide",))
    bot.sent.clear()
    bot.run_job("send_current_matches")
    assert len(bot.texts()) == 3 and not any("Baujahr 1978" in text for text in bot.texts())  # intro + 2


def test_current_matches_wait_for_the_first_scraper_run(bot, db):
    bot.talk("/start", ("budget:1000",), ("zimmer:2+",), ("wbs:no",), ("plattenbau:show",))
    bot.sent.clear()
    bot.run_job("send_current_matches")
    assert bot.sent == []
    assert bot.jobs("send_current_matches")[-1].data["retries"] == 1


# ── Admin alerts and reports ─────────────────────────────────

def stat(count=0, error=None):
    return [{"name": "SWG", "count": count, "error": error, "new_count": 0}]


def test_alert_after_three_empty_runs_then_recovery(bot, scraped):
    scraped(stats=stat(0))
    for expected in (0, 0, 1, 1):  # alert once on the third run, not again on the fourth
        bot.run_job("scraper_job")
        assert len(bot.sent) == expected
    assert "0 listings" in bot.texts()[0]
    scraped(stats=stat(5))
    bot.run_job("scraper_job")
    bot.run_job("scraper_job")
    assert len(bot.sent) == 2 and "recovered" in bot.texts()[1]
    assert {p["chat_id"] for _, p in bot.sent} == {str(main.ADMIN_USER_ID)}


def test_alert_on_scraper_error(bot, scraped):
    scraped(stats=stat(error="boom"))
    bot.run_job("scraper_job")
    assert "boom" in bot.texts(main.ADMIN_USER_ID)[0]


def test_daily_message(bot, db):
    main.last_scraper_stats = stat(4)
    db.seen["x"] = {"url": "https://swg-dresden.de/1", "titel": "Neue Wohnung"}
    bot.run_job("daily_message")
    [text] = bot.texts(main.ADMIN_USER_ID)
    assert "SWG: 4 found, 0 new" in text
    assert "✅ SWG: 1\n  • Neue Wohnung" in text
    assert "⚠️ WiD: 0 neue" in text


def test_restart_announcement_only_once_a_day(bot, db):
    db.add_user("1")
    db.add_user("2")
    bot.run_job("announce_new_version")
    bot.run_job("announce_new_version")
    assert [p["chat_id"] for _, p in bot.sent] == ["1", "2"]
