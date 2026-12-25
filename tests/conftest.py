"""Shared setup for the offline tests.

Every HTTP request (scrapers, Supabase, Telegram) goes to FakeWeb instead of
the network. A request nobody registered a route for fails the test.
"""
import json
import os

# Overwrite rather than setdefault, so real credentials in the shell are never used.
os.environ["TELEGRAM_TOKEN"] = "123:TEST"
os.environ["SUPABASE_URL"] = "https://db.test"
os.environ["SUPABASE_KEY"] = "test-key"
os.environ.pop("SENTRY_DSN", None)
os.environ.pop("WEBHOOK_URL", None)

import httpx
import pytest

import main


class FakeWeb:
    def __init__(self):
        self.routes = {}      # (method, url without query) -> response or function(request)
        self.requests = []
        self.unexpected = []

    def add(self, url, response, method="GET"):
        """response: HTML string, JSON-able dict/list, httpx.Response, exception or function(request)."""
        self.routes[(method, url)] = response

    def handle(self, request):
        self.requests.append(request)
        url = str(request.url.copy_with(query=None, fragment=None))
        key = (request.method, url)
        if key not in self.routes:
            self.unexpected.append(key)
            raise httpx.ConnectError(f"no fake route for {key}", request=request)
        response = self.routes[key]
        if callable(response):
            response = response(request)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, httpx.Response):
            return response
        if isinstance(response, str):
            return httpx.Response(200, html=response)
        return httpx.Response(200, json=response)


@pytest.fixture(autouse=True)
def web(monkeypatch):
    fake = FakeWeb()

    async def handle_async(self, request):
        await request.aread()
        return fake.handle(request)

    def handle_sync(self, request):
        request.read()
        return fake.handle(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle_sync)
    yield fake
    # Scrapers swallow exceptions, so check here instead of relying on the raise above
    assert not fake.unexpected, f"requests without a fake route: {fake.unexpected}"


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    """main.py keeps state in module globals; start every test clean."""
    monkeypatch.setattr(main, "consecutive_zeros", {})
    monkeypatch.setattr(main, "last_scraper_stats", [])
    monkeypatch.setattr(main, "current_listings", [])
    monkeypatch.setattr(main, "sent_listings", set())


class FakeDB:
    """The parts of Supabase's REST API that the bot uses."""

    def __init__(self, web):
        self.users = {}
        self.seen = {}
        self.fail_users = False   # reading preferences fails
        self.fail_writes = None   # set to a response or exception to make saving fail
        base = "https://db.test/rest/v1"
        web.add(f"{base}/user_preferences", self._get_users)
        web.add(f"{base}/user_preferences", self._upsert_user, "POST")
        web.add(f"{base}/user_preferences", self._update_user, "PATCH")
        web.add(f"{base}/seen_listings", self._get_seen)
        web.add(f"{base}/seen_listings", self._add_seen, "POST")

    def add_user(self, user_id="1", **prefs):
        self.users[user_id] = {
            "user_id": user_id, "budget": 1000, "zimmer": "2+", "wbs": False, "active": True, **prefs,
        }

    def _get_users(self, request):
        if self.fail_users:
            return httpx.Response(500, text="down")
        params = request.url.params
        rows = list(self.users.values())
        if "user_id" in params:
            rows = [u for u in rows if f"eq.{u['user_id']}" == params["user_id"]]
        if params.get("active") == "eq.true":
            rows = [u for u in rows if u["active"]]
        return rows

    def _upsert_user(self, request):
        if self.fail_writes is not None:
            return self.fail_writes
        row = json.loads(request.content)
        self.users.setdefault(row["user_id"], {}).update(row)
        return httpx.Response(201, json=[row])

    def _update_user(self, request):
        if self.fail_writes is not None:
            return self.fail_writes
        user_id = request.url.params["user_id"][len("eq."):]
        self.users[user_id].update(json.loads(request.content))
        return httpx.Response(204)

    def _get_seen(self, request):
        rows = list(self.seen.values())
        if "url" in request.url.params:
            rows = [r for r in rows if f"eq.{r['url']}" == request.url.params["url"]]
        return rows

    def _add_seen(self, request):
        row = json.loads(request.content)
        self.seen[row["url"]] = row
        return httpx.Response(201)


@pytest.fixture
def db(web):
    return FakeDB(web)
