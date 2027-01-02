"""Month search logic, with SerpApi replaced by canned answers."""
from datetime import date, timedelta

import pytest

from holiday_destination_finder import month_search as ms

TODAY = date(2027, 1, 2)


@pytest.fixture
def serp(monkeypatch, tmp_path):
    """Fake SerpApi. prices[(origin, dest)] = f(day, trip days) or None for no results."""
    class Fake:
        prices: dict = {}
        exact: dict = {}
        fail: set = set()
        left = 250
        calls: list = []

    fake = Fake()
    fake.prices, fake.exact, fake.fail, fake.calls = {}, {}, set(), []

    def get(path, p):
        if path == "account.json":
            return {"total_searches_left": fake.left}
        fake.calls.append(p)
        o, d = p["departure_id"], p["arrival_id"]
        if (o, d) in fake.fail:
            raise ms.SerpApiError("boom")
        if p["engine"] == "google_flights_calendar":
            f = fake.prices.get((o, d))
            if not f:
                return {}
            day, end, n = date.fromisoformat(p["date_range_start"]), date.fromisoformat(p["date_range_end"]), int(p["round_trip_days"])
            out = []
            while day <= end:
                out.append({"outbound_date": day.isoformat(), "price": f(day, n)})
                day += timedelta(days=1)
            return {"prices": out}
        fares = fake.exact.get(o) or [(fake.prices[(o, d)](date.fromisoformat(p["outbound_date"]), 0), 900)]
        return {"search_metadata": {"google_flights_url": "https://g/"}, "best_flights": [
            {"price": pr, "total_duration": mins, "flights": [
                {"departure_airport": {"id": o, "time": "t"}, "arrival_airport": {"id": d, "time": "t"}, "airline": "LOT"}]}
            for pr, mins in fares]}

    monkeypatch.setattr(ms, "_http_get", get)
    monkeypatch.setattr(ms, "_CACHE_DIR", tmp_path)
    return fake


def run(hubs, **k):
    return ms.search_month("WRO", "NRT", k.pop("month", "2027-04"), hubs=hubs, today=TODAY, **k)


def test_transfer_cost_counts_and_exact_price_wins(serp):
    serp.prices = {("WRO", "NRT"): lambda d, n: 4430, ("MUC", "NRT"): lambda d, n: 3795 if d.day == 22 else 5000}
    serp.exact = {"MUC": [(3703, 1116), (3795, 1900)]}
    r = run(["MUC"])
    best = r["options"][0]
    assert (best["origin"], best["depart"], best["checked"]) == ("MUC", "2027-04-22", True)
    assert best["total"] == 3703 + 400 and best["calendar_price"] == 3795  # bus: 2 x 200
    assert best["savings_vs_home"] == 327
    assert r["home_option"]["total"] == 4430


def test_hub_without_ground_is_priced_by_flight_only_if_it_can_win(serp):
    serp.prices = {("WRO", "NRT"): lambda d, n: 4430, ("FRA", "NRT"): lambda d, n: 3573,
                   ("AMS", "NRT"): lambda d, n: 4500, ("WRO", "FRA"): lambda d, n: 900}
    r = run(["FRA", "AMS"])
    fra = next(o for o in r["options"] if o["origin"] == "FRA")
    assert fra["transfer_kind"] == "flight" and fra["savings_vs_home"] == 4430 - 4473
    assert "at least as much" in r["missing_reasons"]["AMS"]
    assert not any(c["arrival_id"] == "AMS" for c in serp.calls)


def test_quicker_fare_offered_when_cheapest_is_very_slow(serp):
    serp.prices = {("WRO", "NRT"): lambda d, n: 5000, ("MUC", "NRT"): lambda d, n: 3573}
    serp.exact = {"MUC": [(3573, 2532), (3984, 1134)]}
    o = run(["MUC"])["options"][0]
    assert o["outbound"]["duration_min"] == 2532
    assert o["quicker"]["total"] == 3984 + 400


def test_near_tie_makes_the_quicker_flight_the_main_one(serp):
    serp.prices = {("WRO", "NRT"): lambda d, n: 3267, ("PRG", "NRT"): lambda d, n: 2344}
    serp.exact = {"PRG": [(2344, 1360), (2363, 900)], "WRO": [(3267, 1880), (3434, 1180)]}
    r = run(["PRG"])
    prg = r["options"][0]
    assert (prg["total"], prg["outbound"]["duration_min"], prg["savings_vs_home"]) == (2543, 900, 724)
    assert prg["slower"]["total"] == 2524 and prg["quicker"] is None
    # 5% dearer is a real choice, so home keeps its cheapest fare on top
    assert r["home_option"]["total"] == 3267 and r["home_option"]["quicker"]["total"] == 3434
    assert prg["home_link"].startswith("https://www.google.com/travel/flights/search?tfs=")


def test_all_lengths_priced_for_home_and_best_two_hubs(serp):
    serp.prices = {(o, "NRT"): (lambda p: lambda d, n: p - n)(p)
                   for o, p in {"WRO": 4000, "PRG": 3000, "BER": 3100, "VIE": 3200}.items()}
    r = run(["PRG", "BER", "VIE"])
    assert r["lengths_checked"] == [10, 11, 12, 13, 14] and r["deep_origins"] == ["WRO", "PRG", "BER"]
    assert r["options"][0]["origin"] == "PRG" and r["options"][0]["days"] == 14
    assert r["requests_used"] == len(serp.calls) == 4 + 3 * 4 + 5
    assert len(r["days"]) == 30


def test_request_budget_for_full_hub_list(serp):
    serp.prices = {(o, "NRT"): lambda d, n: 3000 for o in ms.HUBS}
    serp.prices[("WRO", "NRT")] = lambda d, n: 4000
    serp.prices.update({("WRO", h): lambda d, n: 300 for h in ms.HUBS})
    serp.left = 41
    with pytest.raises(ms.SerpApiError, match="up to 42"):
        run(None)
    assert not serp.calls
    serp.left = 42
    assert run(None)["requests_used"] == 42


def test_second_run_is_free(serp):
    serp.prices = {("WRO", "NRT"): lambda d, n: 4000}
    run([])
    n = len(serp.calls)
    r = run([])
    assert len(serp.calls) == n and r["requests_used"] == 0 and r["requests_cached"] == n


def test_failed_home_search_is_reported_not_called_no_flights(serp):
    serp.prices = {("PRG", "NRT"): lambda d, n: 3000}
    serp.fail = {("WRO", "NRT")}
    r = run(["PRG"])
    assert r["home_option"] is None and r["missing_reasons"]["WRO"] == "search failed"
    assert r["options"][0]["savings_vs_home"] is None
    serp.fail = {("WRO", "VIE"), ("WRO", "NRT"), ("VIE", "NRT")}
    with pytest.raises(ms.SerpApiError):
        run(["VIE"], month="2027-05")


def test_return_month_limits_departures(serp):
    serp.prices = {("WRO", "NRT"): lambda d, n: 4000 + d.day}
    r = run([], return_month="2027-05")
    assert all(d["return_date"].startswith("2027-05") for d in r["days"])
    assert r["days"][0]["depart"] == "2027-04-17"  # 14 days before 1 May
    with pytest.raises(ValueError, match="No 10-14 day trip"):
        run([], return_month="2027-07")


def test_dates_and_lengths():
    assert ms.departure_window("2027-01", None, 10, TODAY) == (date(2027, 1, 3), date(2027, 1, 31))
    assert ms.departure_window("2026-12", None, 10, TODAY) is None
    assert ms.sample_lengths(14, 21) == [14, 16, 18, 19, 21]
    with pytest.raises(ValueError):
        ms.month_bounds("2027-13")


def test_key_never_appears_in_errors(monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "sekret")

    def boom(*a, **k):
        raise ms.requests.ConnectionError("https://serpapi.com/search.json?api_key=sekret")
    monkeypatch.setattr(ms.requests, "get", boom)
    with pytest.raises(ms.SerpApiError) as e:
        ms._http_get("search.json", {})
    assert "sekret" not in str(e.value) and e.value.__suppress_context__
