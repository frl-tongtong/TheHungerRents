_ZIMMER_MAP = {"1+": 1, "2+": 2, "3+": 3, "egal": 0}


def filter_listing(listing: dict, user: dict) -> tuple[bool, str]:
    """Return (True, '') if listing matches user criteria, else (False, human-readable reason)."""
    max_budget = user.get("budget", 99999)
    if isinstance(max_budget, str):
        max_budget = int(max_budget) if str(max_budget).isdigit() else 99999

    min_zimmer = _ZIMMER_MAP.get(user.get("zimmer", "egal"), 0)
    user_wbs = bool(user.get("wbs"))

    # ── Budget ──
    if listing.get("preis") and listing["preis"] > max_budget:
        return False, f"Preis {listing['preis']}€ > Budget {max_budget}€"

    # ── Zimmer ──
    if listing.get("zimmer") and min_zimmer > 0 and listing["zimmer"] < min_zimmer:
        return False, f"{listing['zimmer']} Zi < Minimum {min_zimmer} Zi"

    # ── WBS ──
    if listing.get("wbs") and not user_wbs:
        return False, "WBS erforderlich, Nutzer hat keinen WBS"

    return True, ""
