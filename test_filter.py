#!/usr/bin/env python3
"""
Filter sanity check.

Loads real user preferences from Supabase, then runs them against a set
of canary listings that cover every filter dimension. Nothing is sent.

Usage:
    SUPABASE_URL=... SUPABASE_KEY=... python test_filter.py

Add -v / --verbose to also print every rejection reason.
"""
import os
import sys
import httpx

sys.path.insert(0, os.path.dirname(__file__))
from filters import filter_listing

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]

VERBOSE = "-v" in sys.argv or "--verbose" in sys.argv


def db_get(table, params=None):
    r = httpx.get(
        f"{SUPABASE_URL}/rest/v1/{table}",
        headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
        params=params or {},
    )
    return r.json() if r.status_code == 200 else []


# ── Canary listings ─────────────────────────────────────────────────────────
# Each entry covers a specific filter dimension (budget / zimmer / WBS / Baujahr).

CANARY = [
    {
        "_id": "L1", "_label": "2 Zi | 900€ | kein WBS (Striesen)",
        "titel": "Schöne 2-Zi in Striesen", "plz": "01219", "bezirk": "Striesen, Dresden",
        "preis": 900, "zimmer": 2, "groesse": "60", "wbs": False,
        "anbieter": "Test", "url": "https://example.com/L1", "bild": None,
    },
    {
        "_id": "L2", "_label": "1 Zi | 600€ | kein WBS (Neustadt)",
        "titel": "Studio Neustadt", "plz": "01097", "bezirk": "Äußere Neustadt, Dresden",
        "preis": 600, "zimmer": 1, "groesse": "35", "wbs": False,
        "anbieter": "Test", "url": "https://example.com/L2", "bild": None,
    },
    {
        "_id": "L3", "_label": "3 Zi | 1500€ | kein WBS (Blasewitz)",
        "titel": "Familienwhg Blasewitz", "plz": "01309", "bezirk": "Blasewitz, Dresden",
        "preis": 1500, "zimmer": 3, "groesse": "85", "wbs": False,
        "anbieter": "Test", "url": "https://example.com/L3", "bild": None,
    },
    # ── Budget boundary
    {
        "_id": "B1", "_label": "2 Zi | 1000€ | kein WBS  ← Grenzfall Preis",
        "titel": "Wohnung genau am Budget", "plz": "01219", "bezirk": "Striesen, Dresden",
        "preis": 1000, "zimmer": 2, "groesse": "58", "wbs": False,
        "anbieter": "Test", "url": "https://example.com/B1", "bild": None,
    },
    {
        "_id": "B2", "_label": "2 Zi | 1001€ | kein WBS  ← 1€ über Grenze",
        "titel": "Wohnung 1€ über Budget", "plz": "01219", "bezirk": "Striesen, Dresden",
        "preis": 1001, "zimmer": 2, "groesse": "58", "wbs": False,
        "anbieter": "Test", "url": "https://example.com/B2", "bild": None,
    },
    # ── WBS
    {
        "_id": "W1", "_label": "2 Zi | 750€ | WBS erforderlich",
        "titel": "WBS-Wohnung Gorbitz", "plz": "01169", "bezirk": "Gorbitz, Dresden",
        "preis": 750, "zimmer": 2, "groesse": "55", "wbs": True,
        "anbieter": "Test", "url": "https://example.com/W1", "bild": None,
    },
    # ── Keine PLZ (soll trotzdem durchkommen)
    {
        "_id": "N1", "_label": "2 Zi | 800€ | kein WBS | PLZ unbekannt",
        "titel": "Wohnung ohne PLZ", "plz": "", "bezirk": "Dresden",
        "preis": 800, "zimmer": 2, "groesse": "60", "wbs": False,
        "anbieter": "Test", "url": "https://example.com/N1", "bild": None,
    },
    # ── Plattenbau (nur ohne "Plattenbau ausblenden")
    {
        "_id": "P1", "_label": "2 Zi | 600€ | Baujahr 1978  ← Plattenbau",
        "titel": "Wohnung Prohlis", "plz": "01239", "bezirk": "Prohlis, Dresden",
        "preis": 600, "zimmer": 2, "groesse": "55", "wbs": False, "baujahr": 1978,
        "anbieter": "Test", "url": "https://example.com/P1", "bild": None,
    },
]


def user_summary(user):
    budget = user.get("budget", "∞")
    zimmer = user.get("zimmer", "egal")
    wbs_str = "WBS" if user.get("wbs") else "kein WBS"
    uid = user["user_id"]
    platte = "ohne Plattenbau" if user.get("ohne_plattenbau") else "mit Plattenbau"
    return f"User {uid}  [Budget {budget}€ | {zimmer} | {wbs_str} | {platte}]"


def main():
    users = db_get("user_preferences", {"active": "eq.true"})
    if not users:
        print("Keine aktiven Nutzer gefunden (oder Supabase-Verbindung fehlgeschlagen).")
        sys.exit(1)

    print(f"Geladene Nutzer: {len(users)}  |  Canary-Listings: {len(CANARY)}\n")
    print("=" * 72)

    total_issues = 0

    for user in users:
        print(user_summary(user))

        hits = []
        misses = []
        for listing in CANARY:
            ok, reason = filter_listing(listing, user)
            if ok:
                hits.append(listing)
            else:
                misses.append((listing, reason))

        if hits:
            for l in hits:
                print(f"  ✅  {l['_id']}  {l['_label']}")
        else:
            print("  ⚠️  keine Treffer bei keinem Canary-Listing")
            total_issues += 1

        if VERBOSE:
            for l, reason in misses:
                print(f"  ❌  {l['_id']}  {l['_label']}")
                print(f"       → {reason}")

        print()

    print("=" * 72)
    if total_issues:
        print(f"⚠️  {total_issues} Nutzer ohne Treffer — Einstellungen prüfen!")
    else:
        print("✅  Alle Nutzer haben mindestens einen Treffer.")

    # Quick sanity: B1 and B2 differ by 1€ — check they're treated differently
    # for any user with budget=1000
    budget_1000_users = [u for u in users if u.get("budget") == 1000]
    if budget_1000_users:
        print()
        for u in budget_1000_users:
            b1_ok, _ = filter_listing(CANARY[3], u)  # B1: 1000€
            b2_ok, _ = filter_listing(CANARY[4], u)  # B2: 1001€
            status = "✅ korrekt" if b1_ok and not b2_ok else "❌ Budget-Grenze falsch!"
            print(f"  Budget-Grenztest für {u['user_id']}: B1(1000€)={b1_ok} B2(1001€)={b2_ok} → {status}")


if __name__ == "__main__":
    main()
