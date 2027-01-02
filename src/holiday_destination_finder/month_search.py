"""Month search: cheapest dates AND departure airport for a return trip.

Answers: "I want to go to X for 10-14 days, leaving some time in April. Which
dates and which airport are cheapest?"

Prices come from SerpApi's Google Flights endpoints. Its calendar returns one
price per departure day for a route and trip length, so a whole month costs
one request instead of a page load per day. Requests are metered (250 a month
on the free plan), so the scan goes wide first and deep only where it matters:

1. Return-ticket calendar at the middle trip length, from home and every hub.
2. Return flight home<->hub, only for hubs without a bus/train that could win.
3. The other trip lengths, for home and the best hubs.
4. An exact-date search for the best few, because the calendar sometimes
   misses a cheaper fare.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import requests

from fli.models import Airport, FlightSearchFilters, FlightSegment, PassengerInfo, SeatType, SortBy, TripType

from .alt_origin import CURRENCY, GROUND, HUBS, _cheapest_tab_url

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logger = logging.getLogger(__name__)

_BASE = "https://serpapi.com"
_CACHE_TTL_S = int(os.environ.get("HDF_SERP_CACHE_TTL_S", str(12 * 3600)))
_CACHE_DIR = Path(os.environ.get("HDF_SERP_CACHE_DIR", Path.home() / ".cache" / "hdf" / "serp"))
_MAX_WORKERS = 4
MAX_LENGTHS = 5  # trip lengths priced per search; wider ranges are sampled
DEEP_HUBS = 2  # hubs (besides home) that get every trip length
EXACT_HUB_CHECKS = 4  # exact-date searches for hub options (home gets one more)
MAX_TRIP_DAYS = 60
NEAR_TIE = 0.02  # a much quicker flight this little dearer is shown as the main one


class SerpApiError(Exception):
    """SerpApi can't serve this search (key, quota or outage)."""


def _api_key() -> str:
    key = os.environ.get("SERPAPI_API_KEY")
    if not key:
        raise SerpApiError("SERPAPI_API_KEY is not set, so month search is unavailable")
    return key


def _http_get(path: str, params: dict) -> dict:
    """One SerpApi call. Error text never includes the URL: it holds the key."""
    try:
        resp = requests.get(f"{_BASE}/{path}", params={**params, "api_key": _api_key()}, timeout=90)
    except requests.RequestException as e:
        raise SerpApiError(f"SerpApi did not answer ({type(e).__name__})") from None
    try:
        data = resp.json()
    except ValueError:
        raise SerpApiError(f"SerpApi returned an unreadable answer (HTTP {resp.status_code})") from None
    err = data.get("error")
    if err and "hasn't returned any results" in err:
        return {}
    if err or resp.status_code != 200:
        raise SerpApiError(f"SerpApi: {err or f'HTTP {resp.status_code}'}")
    return data


def searches_left() -> int | None:
    """Searches left this month (this check itself is free)."""
    left = _http_get("account.json", {}).get("total_searches_left")
    return left if isinstance(left, int) else None


class _Session:
    """Counts and caches the requests of one month search."""

    def __init__(self) -> None:
        self.used = 0
        self.cached = 0
        self.failed: list[str] = []
        self._lock = threading.Lock()

    def get(self, label: str, params: dict, keep) -> object | None:
        """`keep(data)` for a request, from cache when fresh; None if it failed."""
        params = {"gl": "pl", "hl": "en", "currency": CURRENCY, **params}
        name = hashlib.sha1(json.dumps(params, sort_keys=True).encode()).hexdigest()[:20]
        path = _CACHE_DIR / f"{name}.json"
        try:
            if time.time() - path.stat().st_mtime < _CACHE_TTL_S:
                value = json.loads(path.read_text())
                with self._lock:
                    self.cached += 1
                return value
        except (OSError, ValueError):
            pass
        try:
            value = keep(_http_get("search.json", params))
        except SerpApiError as e:
            logger.warning(f"[month_search] {label}: {e}")
            with self._lock:
                self.failed.append(label)
            return None
        with self._lock:
            self.used += 1
        try:
            _CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(value))
            tmp.replace(path)
        except OSError as e:
            logger.debug(f"[month_search] cache write failed: {e}")
        return value


# --------------------------------------------------------------- requests

def _calendar_prices(s: _Session, origin: str, dest: str, first: date, last: date, days: int) -> dict[date, float] | None:
    """{departure day: cheapest return-ticket price} for one route and trip length."""
    def keep(data: dict) -> dict:
        return {p["outbound_date"]: p["price"] for p in data.get("prices") or [] if p.get("price")}

    raw = s.get(f"{origin}-{dest} {days} days", {
        "engine": "google_flights_calendar", "type": "1", "departure_id": origin, "arrival_id": dest,
        "date_range_start": first.isoformat(), "date_range_end": last.isoformat(),
        "round_trip_days": str(days),
    }, keep)
    if raw is None:
        return None
    prices = {date.fromisoformat(d): float(p) for d, p in raw.items()}
    return {d: p for d, p in prices.items() if first <= d <= last}


def _exact_fares(s: _Session, origin: str, dest: str, depart: date, back: date) -> dict | None:
    """Outbound flights with return-ticket totals, cheapest first, for exact dates."""
    def keep(data: dict) -> dict:
        fares = []
        for f in (data.get("best_flights") or []) + (data.get("other_flights") or []):
            legs = f.get("flights") or []
            if not f.get("price") or not f.get("total_duration") or not legs:
                continue
            airlines = list(dict.fromkeys(leg.get("airline", "?") for leg in legs))
            fares.append({
                "price": float(f["price"]),
                "duration_min": f["total_duration"],
                "stops": len(legs) - 1,
                "route": "-".join([legs[0]["departure_airport"]["id"]] + [leg["arrival_airport"]["id"] for leg in legs]),
                "airlines": airlines,
                "depart": legs[0]["departure_airport"].get("time"),
                "arrive": legs[-1]["arrival_airport"].get("time"),
            })
        fares.sort(key=lambda f: (f["price"], f["duration_min"]))
        return {"fares": fares, "url": (data.get("search_metadata") or {}).get("google_flights_url")}

    return s.get(f"{origin}-{dest} {depart} to {back}", {
        "engine": "google_flights", "type": "1", "departure_id": origin, "arrival_id": dest,
        "outbound_date": depart.isoformat(), "return_date": back.isoformat(),
        "sort_by": "2", "deep_search": "true",
    }, keep)


def cheapest_tab_link(origin: str, dest: str, depart: date, back: date) -> str | None:
    """Google Flights link to the "Cheapest" tab, where separate-ticket fares show up."""
    try:
        a, b = Airport[origin], Airport[dest]
    except KeyError:
        return None
    return _cheapest_tab_url(FlightSearchFilters(
        trip_type=TripType.ROUND_TRIP,
        passenger_info=PassengerInfo(adults=1),
        flight_segments=[
            FlightSegment(departure_airport=[[x, 0]], arrival_airport=[[y, 0]], travel_date=d.isoformat())
            for x, y, d in ((a, b, depart), (b, a, back))
        ],
        seat_type=SeatType.ECONOMY,
        sort_by=SortBy.CHEAPEST,
    ))


# ------------------------------------------------------------------ dates

def month_bounds(month: str) -> tuple[date, date]:
    """First and last day of 'YYYY-MM'."""
    try:
        y, m = (int(x) for x in month.split("-"))
        return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])
    except (ValueError, calendar.IllegalMonthError):
        raise ValueError(f"Month must look like 2027-04, got '{month}'") from None


def sample_lengths(lo: int, hi: int, limit: int = MAX_LENGTHS) -> list[int]:
    """Every length in lo..hi, or `limit` evenly spread ones when there are more."""
    n = hi - lo + 1
    if n <= limit:
        return list(range(lo, hi + 1))
    return sorted({lo + round(i * (hi - lo) / (limit - 1)) for i in range(limit)})


def departure_window(month: str, return_month: str | None, days: int, today: date) -> tuple[date, date] | None:
    """Departure days in `month` whose return, `days` later, lands in `return_month`."""
    first, last = month_bounds(month)
    first = max(first, today + timedelta(days=1))
    if return_month:
        r_first, r_last = month_bounds(return_month)
        first = max(first, r_first - timedelta(days=days))
        last = min(last, r_last - timedelta(days=days))
    return (first, last) if first <= last else None


# ----------------------------------------------------------------- search

def search_month(
    home: str,
    destination: str,
    month: str,
    min_days: int = 10,
    max_days: int = 14,
    return_month: str | None = None,
    hubs: list[str] | None = None,
    today: date | None = None,
) -> dict:
    """Cheapest dates and departure airports for a return trip leaving in `month`."""
    started = time.time()
    home, destination = home.upper(), destination.upper()
    today = today or date.today()
    if home == destination:
        raise ValueError("Home and destination are the same airport")
    if not 1 <= min_days <= max_days <= MAX_TRIP_DAYS:
        raise ValueError(f"Trip length must be between 1 and {MAX_TRIP_DAYS} days, shortest first")
    if month_bounds(month)[1] <= today:
        raise ValueError("That departure month is already over")

    windows = {n: w for n in range(min_days, max_days + 1)
               if (w := departure_window(month, return_month, n, today))}
    if not windows:
        raise ValueError(f"No {min_days}-{max_days} day trip leaves in {month} and returns in {return_month}. "
                         "Change the trip length or the return month.")
    lengths = [n for n in sample_lengths(min(windows), max(windows)) if n in windows]
    # The widest window prices the most days; on a tie, the middle length.
    middle = lengths[len(lengths) // 2]
    base = max(lengths, key=lambda n: ((windows[n][1] - windows[n][0]).days, -abs(n - middle)))

    hub_list = [h for h in dict.fromkeys(h.upper() for h in (list(HUBS) if hubs is None else hubs))
                if h not in (home, destination)]
    origins = [home] + hub_list
    ground = GROUND.get(home, {})

    # Worst case for a full search, so it never stops half way for lack of quota.
    no_ground = [h for h in hub_list if h not in ground]
    worst = (len(origins) + len(no_ground) + (1 + min(DEEP_HUBS, len(hub_list))) * (len(lengths) - 1)
             + 1 + min(EXACT_HUB_CHECKS, 2 * len(hub_list)))
    left = searches_left()
    if left is not None and left < worst:
        raise SerpApiError(f"This search can need up to {worst} SerpApi requests and only {left} are left this month. "
                           "Pick fewer airports or a narrower trip length.")

    s = _Session()
    reasons: dict[str, str] = {}
    grid: dict[tuple[str, int], dict[date, float]] = {}  # (origin, days) -> {day: ticket price}

    def scan(jobs: list[tuple[str, int]]) -> None:
        with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as ex:
            found = ex.map(lambda j: _calendar_prices(s, j[0], destination, *windows[j[1]], j[1]), jobs)
            for job, prices in zip(jobs, found):
                if prices:
                    grid[job] = prices
                elif job[1] == base:
                    reasons[job[0]] = "search failed" if prices is None else f"no return tickets to {destination}"

    # 1. Everyone at one length.
    scan([(o, base) for o in origins])
    if not grid and s.failed:
        raise SerpApiError("SerpApi answered none of the searches. Check the key and quota, then try again.")
    home_best = min(grid.get((home, base), {}).values(), default=None)

    # 2. Cost of reaching each hub, both ways.
    transfer: dict[str, dict[date, float] | float] = {home: 0.0}
    transfer_kind: dict[str, str | None] = {home: None}
    need_flight = []
    for h in hub_list:
        if (h, base) not in grid:
            continue
        if h in ground:
            transfer[h], transfer_kind[h] = 2.0 * ground[h][1], ground[h][0]
        elif home_best is not None and min(grid[(h, base)].values()) >= home_best:
            reasons[h] = f"the ticket alone costs at least as much as from {home}"
        else:
            need_flight.append(h)
    with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as ex:
        for h, prices in zip(need_flight, ex.map(
                lambda h: _calendar_prices(s, home, h, *windows[base], base), need_flight)):
            if prices:
                transfer[h], transfer_kind[h] = prices, "flight"
            else:
                reasons[h] = f"no price found for getting from {home} to {h}"

    def transfer_cost(origin: str, day: date) -> float | None:
        t = transfer.get(origin)
        if not isinstance(t, dict):
            return t
        # Priced at one trip length only, so other windows can fall just outside it.
        return t.get(day) or (min(t.values()) if day < min(t) or day > max(t) else None)

    def combos(origin: str) -> list[tuple[float, int, date]]:
        """(total, days, departure day), cheapest first; shorter trip on a tie."""
        out = []
        for (o, n), prices in grid.items():
            if o == origin:
                for d, p in prices.items():
                    t = transfer_cost(o, d)
                    if t is not None:
                        out.append((p + t, n, d))
        return sorted(out)

    # 3. Other trip lengths for home and the best hubs.
    ranked = sorted((h for h in hub_list if combos(h)), key=lambda h: combos(h)[0])
    deep = ([home] if (home, base) in grid else []) + ranked[:DEEP_HUBS]
    scan([(o, n) for o in deep for n in lengths if n != base])

    def option(origin: str, total: float, n: int, d: date) -> dict:
        t = transfer_cost(origin, d) or 0.0
        return {
            "origin": origin,
            "origin_city": HUBS.get(origin, origin),
            "is_home": origin == home,
            "depart": d.isoformat(),
            "return_date": (d + timedelta(days=n)).isoformat(),
            "days": n,
            "ticket_price": round(total - t, 2),
            "transfer_price": round(t, 2),
            "transfer_kind": transfer_kind.get(origin),
            "total": round(total, 2),
            "savings_vs_home": None,
            "checked": False,
            "calendar_price": round(total - t, 2),
            "outbound": None,
            "quicker": None,
            "slower": None,
            "url": None,
            "home_link": cheapest_tab_link(home, destination, d, d + timedelta(days=n)),
        }

    # 4. Exact-date check of the best few: home's best, plus at most two dates per hub.
    picks = [(home, *c) for c in combos(home)[:1]]
    hub_combos = sorted(((h, *c) for h in ranked for c in combos(h)[:2]), key=lambda c: c[1:])
    picks += hub_combos[:EXACT_HUB_CHECKS]

    def check(pick) -> dict:
        origin, total, n, d = pick
        o = option(origin, total, n, d)
        exact = _exact_fares(s, origin, destination, d, d + timedelta(days=n))
        if not exact or not exact["fares"]:
            return o
        fares = exact["fares"]
        main = cheapest = fares[0]

        def with_total(fare: dict) -> dict:
            return {**fare, "total": round(fare["price"] + o["transfer_price"], 2)}

        fastest = min(f["duration_min"] for f in fares)
        sane = next(f for f in fares if f["duration_min"] <= fastest * 1.5)  # fares are cheapest first
        if sane is not cheapest and sane["duration_min"] <= cheapest["duration_min"] * 0.8:
            if sane["price"] <= cheapest["price"] * (1 + NEAR_TIE):
                main, o["slower"] = sane, with_total(cheapest)
            else:
                o["quicker"] = with_total(sane)
        o.update(checked=True, outbound=main, url=exact["url"], ticket_price=main["price"],
                 total=with_total(main)["total"])
        return o

    with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as ex:
        options = list(ex.map(check, picks))
    # Airports that weren't checked still show their best calendar price.
    shown = {o["origin"] for o in options}
    options += [option(h, *combos(h)[0]) for h in ranked if h not in shown]

    home_opt = next((o for o in options if o["is_home"]), None)
    if home_opt:
        for o in options:
            o["savings_vs_home"] = round(home_opt["total"] - o["total"], 2)
    options.sort(key=lambda o: (o["total"], o["days"]))

    # Ask again rather than subtract: repeats SerpApi has cached aren't charged.
    if s.used:
        try:
            left = searches_left()
        except SerpApiError:
            left = None

    # Cheapest total for each departure day, whatever the airport.
    by_day: dict[date, tuple[float, int, str]] = {}
    for o in [home] + ranked:
        for total, n, d in combos(o):
            if d not in by_day or (total, n) < by_day[d][:2]:
                by_day[d] = (total, n, o)

    return {
        "home": home,
        "destination": destination,
        "month": month,
        "return_month": return_month,
        "min_days": min_days,
        "max_days": max_days,
        "lengths_checked": lengths,
        "base_length": base,
        "deep_origins": deep,
        "currency": CURRENCY,
        "home_option": home_opt,
        "options": options,
        "days": [{"depart": d.isoformat(), "total": round(t, 2), "days": n, "origin": o,
                  "return_date": (d + timedelta(days=n)).isoformat()}
                 for d, (t, n, o) in sorted(by_day.items())],
        "missing_reasons": {o: reasons.get(o, "no result") for o in origins if o not in {x["origin"] for x in options}},
        "failed_searches": s.failed,
        "requests_used": s.used,
        "requests_cached": s.cached,
        "requests_left": left,
        "elapsed_s": round(time.time() - started, 1),
    }


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Cheapest dates and airport for a return trip in a month")
    p.add_argument("home")
    p.add_argument("destination")
    p.add_argument("month", help="YYYY-MM")
    p.add_argument("--min-days", type=int, default=10)
    p.add_argument("--max-days", type=int, default=14)
    p.add_argument("--return-month", help="YYYY-MM")
    a = p.parse_args()
    print(json.dumps(search_month(a.home, a.destination, a.month, a.min_days, a.max_days, a.return_month), indent=1))
