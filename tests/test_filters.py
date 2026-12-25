import pytest

from filters import filter_listing


def passes(listing=None, **user):
    listing = {"preis": 900, "zimmer": 2, "wbs": False, **(listing or {})}
    return filter_listing(listing, {"budget": 1000, "zimmer": "2+", "wbs": False, **user})[0]


@pytest.mark.parametrize("preis, expected", [(999, True), (1000, True), (1001, False), (None, True)])
def test_budget(preis, expected):
    assert passes({"preis": preis}) is expected


def test_budget_egal_accepts_any_price():
    assert passes({"preis": 9000}, budget=99999)


def test_budget_stored_as_string():
    assert passes({"preis": 1000}, budget="1000")
    assert not passes({"preis": 1001}, budget="1000")


@pytest.mark.parametrize("wanted, zimmer, expected", [
    ("1+", 1, True),
    ("2+", 1, False), ("2+", 2, True), ("2+", 3, True),
    ("3+", 2, False), ("3+", 3, True),
    ("egal", 1, True),
    ("3+", None, True),
])
def test_zimmer(wanted, zimmer, expected):
    assert passes({"zimmer": zimmer}, zimmer=wanted) is expected


@pytest.mark.parametrize("required, has_wbs, expected", [
    (True, False, False), (True, True, True), (False, False, True), (False, True, True),
])
def test_wbs(required, has_wbs, expected):
    assert passes({"wbs": required}, wbs=has_wbs) is expected


@pytest.mark.parametrize("baujahr, expected", [
    (1910, True), (1963, True), (1969, True), (1970, False), (1978, False), (1990, False), (1991, True), (None, True),
])
def test_plattenbau_is_hidden_only_when_chosen(baujahr, expected):
    assert passes({"baujahr": baujahr}, ohne_plattenbau=True) is expected
    assert passes({"baujahr": baujahr}, ohne_plattenbau=False)
    assert passes({"baujahr": baujahr})  # users saved before the option existed


def test_listing_without_baujahr_field_passes():
    assert passes(ohne_plattenbau=True)


def test_reason_names_the_failed_criterion():
    user = {"budget": 1000, "zimmer": "2+", "wbs": False}
    assert filter_listing({"preis": 1200, "zimmer": 2}, user) == (False, "Preis 1200€ > Budget 1000€")
    assert filter_listing({"preis": 900, "zimmer": 1}, user) == (False, "1 Zi < Minimum 2 Zi")
    assert filter_listing({"preis": 900, "zimmer": 2}, user) == (True, "")
