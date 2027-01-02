"""Alternative-origin search.

Answers: "I know where I'm going. Is it cheaper to leave from a bigger hub
instead of my home airport, once I count getting to that hub?"

For a home airport, a destination and dates, it prices the direct option
from home and every hub in HUBS, adds the positioning leg (ground transport
or a separate flight to the hub), and ranks by total door-to-door cost.

All prices come from Google Flights via the `fli` library. A return trip is
priced as two one-ways (outbound + inbound), which is how separate tickets
from different hubs would be bought anyway.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import pickle
import threading
import time
from pathlib import Path
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timedelta

from fli.models import (
    Airport,
    FlightSearchFilters,
    FlightSegment,
    PassengerInfo,
    SeatType,
    SortBy,
    TripType,
)
from fli.search import SearchFlights
from fli.search._decoders import parse_flight_row
from fli.search._tfs import PAGE_URL, _VERIFICATION, _blocked_page_reason, build_tfs, extract_payload

logger = logging.getLogger(__name__)

CURRENCY = "PLN"

# Big European airports with strong long-haul / Asia service.
HUBS: dict[str, str] = {
    "WAW": "Warsaw",
    "PRG": "Prague",
    "VIE": "Vienna",
    "BUD": "Budapest",
    "BER": "Berlin",
    "FRA": "Frankfurt",
    "MUC": "Munich",
    "AMS": "Amsterdam",
    "CDG": "Paris",
    "LHR": "London",
    "ZRH": "Zurich",
    "CPH": "Copenhagen",
    "ARN": "Stockholm",
    "HEL": "Helsinki",
    "IST": "Istanbul",
}

# Ground options from a home airport to a hub: (mode, typical one-way price in
# PLN, door-to-door hours). Rough figures for a ticket bought a few weeks
# ahead (FlixBus / PKP / Leo Express / RegioJet); good enough to rank options,
# not a quote. Hubs missing here are reached by a positioning flight only.
GROUND: dict[str, dict[str, tuple[str, int, float]]] = {
    "WRO": {
        "PRG": ("bus", 90, 4.5),
        "BER": ("bus", 100, 5.0),
        "WAW": ("train", 110, 4.0),
        "VIE": ("bus", 150, 7.0),
        "BUD": ("bus", 180, 9.5),
        "MUC": ("bus", 200, 10.5),
    },
}

# Minimum time between arriving on a positioning leg and the long-haul
# departure (self-transfer, separate tickets, bags re-checked).
MIN_CONNECTION = timedelta(hours=4)
# Ground transport is assumed to get you there this long before departure.
GROUND_BUFFER = timedelta(hours=3)

_MAX_WORKERS = 3

# Low-cost carriers that don't sell through-tickets with other airlines: an
# itinerary that mixes one of these with another airline is almost always
# a Google "self-transfer" combination of separate tickets.
_LCC = {"FR", "RK", "W6", "W4", "W9", "U2", "EC", "TR", "G9", "3L", "PC", "VY", "DY", "D8",
        "6E", "IX", "AK", "D7", "FD", "3K", "VJ", "HV", "EW", "LS", "BY", "V7", "5O", "XQ", "ZB"}

# Google soft-blocks bursts (it starts answering with empty pages). Keep a
# global gap between requests and cache answers on disk, so a repeated or
# overlapping search costs nothing.
_MIN_GAP_S = float(os.environ.get("HDF_FLI_MIN_GAP_S", "1.2"))
_CACHE_TTL_S = int(os.environ.get("HDF_FLI_CACHE_TTL_S", str(6 * 3600)))
_CACHE_DIR = Path(os.environ.get("HDF_CACHE_DIR", Path.home() / ".cache" / "hdf" / "fli"))
_pace_lock = threading.Lock()
_last_call = 0.0


def _pace() -> None:
    global _last_call
    with _pace_lock:
        wait = _last_call + _MIN_GAP_S - time.time()
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()


def _cache_path(origin: str, destination: str, day: date) -> Path:
    key = f"{origin}-{destination}-{day.isoformat()}-{CURRENCY}-{_COUNTRY}-cheapest-v2"
    return _CACHE_DIR / (hashlib.sha1(key.encode()).hexdigest()[:16] + ".pkl")


def _cache_get(origin: str, destination: str, day: date):
    p = _cache_path(origin, destination, day)
    try:
        if time.time() - p.stat().st_mtime < _CACHE_TTL_S:
            with p.open("rb") as fh:
                return pickle.load(fh)
    except (OSError, pickle.PickleError, EOFError, AttributeError):
        pass
    return None


def _cache_put(origin: str, destination: str, day: date, value) -> None:
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _cache_path(origin, destination, day).with_suffix(".tmp")
        with tmp.open("wb") as fh:
            pickle.dump(value, fh)
        tmp.replace(_cache_path(origin, destination, day))
    except OSError as e:
        logger.debug(f"[alt_origin] cache write failed: {e}")


@dataclass
class Leg:
    kind: str  # "flight" | "bus" | "train"
    origin: str
    destination: str
    price: float
    depart: str | None = None  # ISO datetime, flights only
    arrive: str | None = None
    airlines: list[str] = field(default_factory=list)
    stops: int = 0
    duration_min: int | None = None
    route: str = ""  # e.g. "PRG-SHJ-BKK"
    booking_url: str | None = None
    estimate: bool = False  # ground prices are estimates
    self_transfer: bool = False  # likely separate tickets inside this fare
    return_ticket: bool = False  # price covers the way back too (times of that part not known)


@dataclass
class Option:
    origin: str  # departure airport of the long-haul ticket
    origin_city: str
    is_home: bool
    total: float
    savings_vs_home: float | None
    extra_hours_vs_home: float | None
    door_to_door_hours: float
    legs: list[Leg]
    warnings: list[str] = field(default_factory=list)
    # A quicker itinerary from the same airport when the cheapest one is
    # much slower than the fastest way to the destination.
    faster: "Option | None" = None
    # False when every fare found from this airport involves separate tickets.
    ordinary_tickets: bool = True
    # A cheaper fare from the same airport that needs separate tickets
    # (self-transfer). Shown apart so airports are compared like for like.
    self_transfer_deal: "Option | None" = None
    # Google Flights search for this airport, to see fares the scraper missed.
    google_url: str | None = None


# ---------------------------------------------------------------- flights

def _airport(code: str) -> Airport:
    try:
        return getattr(Airport, code.upper())
    except AttributeError as e:
        raise ValueError(f"Unknown airport code: {code}") from e


class SearchFailed(Exception):
    """Google Flights did not answer (blocked, rate-limited or changed)."""


def _search_one_way(origin: str, destination: str, day: date, top_n: int = 10, retries: int = 1):
    """Cheapest one-way flights as a list of fli FlightResult.

    Returns [] when Google answered with no flights; raises SearchFailed when
    every attempt errored, so callers can tell "no route" from "no answer".
    """
    filters = FlightSearchFilters(
        trip_type=TripType.ONE_WAY,
        passenger_info=PassengerInfo(adults=1),
        flight_segments=[
            FlightSegment(
                departure_airport=[[_airport(origin), 0]],
                arrival_airport=[[_airport(destination), 0]],
                travel_date=day.isoformat(),
            )
        ],
        seat_type=SeatType.ECONOMY,
        sort_by=SortBy.CHEAPEST,
    )
    cached = _cache_get(origin, destination, day)
    if cached is not None:
        return cached
    for attempt in range(retries + 1):
        _pace()
        try:
            res = _fetch_cheapest_tab(filters)
            if res is None:
                # No usable page after retries. No Best-tab fallback: it misses
                # the cheaper fares and retries bot checks silently.
                raise RuntimeError("Cheapest tab returned no usable page")
            res = [r for r in res if r.price is not None]
            if res:
                _cache_put(origin, destination, day, res)
                return res
            # An empty answer is often Google's bot check ("Verifying...")
            # parsed as zero flights, not a real "no route". Retry once, then
            # return it uncached so a later search asks again.
            if attempt >= 1:
                return res
            time.sleep(float(os.environ.get("HDF_HOME_RETRY_S", "5")))
            continue
        except BotCheck:
            raise SearchFailed(f"{origin}->{destination} {day}: bot check")
        except Exception as e:  # network, parse or 429
            logger.warning(f"[alt_origin] {origin}->{destination} {day} attempt {attempt + 1}: {e}")
            time.sleep(5 * (attempt + 1))
    raise SearchFailed(f"{origin}->{destination} {day}")


def _search_round_trip(origin: str, destination: str, day: date, back: date, retries: int = 1):
    """Round-trip fares: outbound legs, each priced as the whole return ticket.

    Google's first results page for a return search lists outbound flights
    with the round-trip total. The way-back flight is picked on Google's next
    page, so its times aren't known here.
    """
    filters = FlightSearchFilters(
        trip_type=TripType.ROUND_TRIP,
        passenger_info=PassengerInfo(adults=1),
        flight_segments=[
            FlightSegment(departure_airport=[[_airport(origin), 0]],
                          arrival_airport=[[_airport(destination), 0]], travel_date=day.isoformat()),
            FlightSegment(departure_airport=[[_airport(destination), 0]],
                          arrival_airport=[[_airport(origin), 0]], travel_date=back.isoformat()),
        ],
        seat_type=SeatType.ECONOMY,
        sort_by=SortBy.CHEAPEST,
    )
    ck = (origin, f"{destination}-RT-{back.isoformat()}")
    cached = _cache_get(ck[0], ck[1], day)
    if cached is not None:
        return cached
    for attempt in range(retries + 1):
        _pace()
        try:
            res = _fetch_cheapest_tab(filters)
            if res is None:
                raise RuntimeError("Cheapest tab returned no usable page")
            # keep outbound rows only (origin -> destination)
            res = [r for r in res if r.price is not None
                   and r.legs[0].departure_airport.name.lstrip("_") == origin
                   and r.legs[-1].arrival_airport.name.lstrip("_") == destination]
            if res:
                _cache_put(ck[0], ck[1], day, res)
            return res
        except BotCheck:
            raise SearchFailed(f"{origin}<->{destination} {day}/{back}: bot check")
        except Exception as e:
            logger.warning(f"[alt_origin] {origin}<->{destination} return attempt {attempt + 1}: {e}")
            time.sleep(5 * (attempt + 1))
    raise SearchFailed(f"{origin}<->{destination} {day}/{back}")


# Google Flights' "Cheapest" tab also lists self-transfer combinations
# (e.g. Ryanair + Scoot) that the default "Best" results leave out, and the
# Polish site (gl=PL) prices them in PLN. fli only requests the Best tab, so
# we build the Cheapest-tab URL ourselves and reuse fli's fetch and decoder.
class BotCheck(Exception):
    """Google answered with its 'Verifying...' bot-check page."""


_bot_check = threading.Event()
_blank_lock = threading.Lock()
_blank_streak = 0
_MAX_BLANK_STREAK = 3  # fetches in a row with no usable page => treat as blocked

_CHEAPEST_TAB_TFS_FIELD = bytes.fromhex("82010b08feffffffffffffffff01")
_CHEAPEST_TAB_TFU = "EgoIABAAGAAgAigB"
_COUNTRY = os.environ.get("HDF_GOOGLE_COUNTRY", "PL")


def _cheapest_tab_url(filters: FlightSearchFilters) -> str | None:
    tfs = build_tfs(filters)
    raw = base64.urlsafe_b64decode(tfs + "=" * (-len(tfs) % 4))
    tail = b"\x98\x01"
    i = raw.rfind(tail)
    if i < 0:
        return None
    raw = raw[:i] + _CHEAPEST_TAB_TFS_FIELD + raw[i:]
    tfs2 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{PAGE_URL}/search?tfs={tfs2}&tfu={_CHEAPEST_TAB_TFU}&hl=en&gl={_COUNTRY}&curr={CURRENCY}"


def _fetch_cheapest_tab(filters: FlightSearchFilters) -> list | None:
    """Rows from the Cheapest tab, or None when the page had no usable payload."""
    url = _cheapest_tab_url(filters)
    if not url:
        return None
    if _bot_check.is_set():
        raise BotCheck("Google asked for a bot check earlier in this search")
    sf = SearchFlights()
    inner = None
    for attempt in range(3):  # Google occasionally serves a blank page; retry those
        if attempt:
            time.sleep(2 * attempt)
        response = sf.client.get(url, impersonate="chrome", allow_redirects=True)
        response.raise_for_status()
        inner = extract_payload(response.text)
        if inner is not None:
            break
        if _blocked_page_reason(response) == _VERIFICATION:
            # Stop instead of pushing on: more requests make the block worse.
            _bot_check.set()
            logger.warning("[alt_origin] Google served a 'Verifying...' bot check; stopping this search")
            raise BotCheck("Google asked for a bot check")
    global _blank_streak
    with _blank_lock:
        _blank_streak = 0 if inner is not None else _blank_streak + 1
        if _blank_streak >= _MAX_BLANK_STREAK:
            _bot_check.set()
            logger.warning("[alt_origin] Google keeps returning blank pages; stopping this search")
    if inner is None:
        return None
    try:
        rows = [item for i in (2, 3) if isinstance(inner[i], list) for item in inner[i][0]]
    except (IndexError, TypeError):
        return None
    out = []
    for row in rows:
        try:
            out.append(parse_flight_row(row))
        except (AttributeError, KeyError, ValueError, TypeError):
            continue
    return out


def _booking_url(flight) -> str | None:
    try:
        return SearchFlights().build_flight_booking_url(flight, currency=CURRENCY)
    except Exception:
        return None


def _flight_leg_is_self_transfer(f) -> bool:
    carriers = {l.airline.name.lstrip("_") for l in f.legs}
    return len(carriers) > 1 and bool(carriers & _LCC)


def _flight_leg(f) -> Leg:
    codes = [f.legs[0].departure_airport.name.lstrip("_")] + [
        l.arrival_airport.name.lstrip("_") for l in f.legs
    ]
    airlines: list[str] = []
    for l in f.legs:
        a = l.airline.name.lstrip("_")
        if a not in airlines:
            airlines.append(a)
    self_transfer = _flight_leg_is_self_transfer(f)
    return Leg(
        kind="flight",
        self_transfer=self_transfer,
        origin=codes[0],
        destination=codes[-1],
        price=float(f.price),
        depart=f.legs[0].departure_datetime.isoformat(),
        arrive=f.legs[-1].arrival_datetime.isoformat(),
        airlines=airlines,
        stops=f.stops,
        duration_min=f.duration,
        route="-".join(codes),
        booking_url=_booking_url(f),
    )


# ------------------------------------------------------------ positioning

def _ground_leg(home: str, hub: str, reverse: bool = False) -> Leg | None:
    g = GROUND.get(home, {}).get(hub)
    if not g:
        return None
    mode, price, hours = g
    o, d = (hub, home) if reverse else (home, hub)
    return Leg(kind=mode, origin=o, destination=d, price=float(price),
               duration_min=int(hours * 60), route=f"{o}-{d}", estimate=True)


def _best_positioning_out(home: str, hub: str, longhaul_depart: datetime, cache) -> Leg | None:
    """Cheapest way to be at `hub` in time for `longhaul_depart`."""
    candidates: list[Leg] = []
    g = _ground_leg(home, hub)
    if g:
        candidates.append(g)
    if not candidates:  # no ground option: position by air
        latest_arrival = longhaul_depart - MIN_CONNECTION
        for day in (latest_arrival.date(), latest_arrival.date() - timedelta(days=1)):
            candidates += [_flight_leg(f) for f in cache(home, hub, day)
                           if f.legs[-1].arrival_datetime <= latest_arrival]
            if candidates:
                break
    return min(candidates, key=lambda l: (l.price, l.duration_min or 0)) if candidates else None


def _best_positioning_back(home: str, hub: str, longhaul_arrive: datetime, cache) -> Leg | None:
    """Cheapest way home from `hub` after landing at `longhaul_arrive`."""
    candidates: list[Leg] = []
    g = _ground_leg(home, hub, reverse=True)
    if g:
        candidates.append(g)
    if not candidates:
        earliest_dep = longhaul_arrive + MIN_CONNECTION
        for day in (earliest_dep.date(), earliest_dep.date() + timedelta(days=1)):
            candidates += [_flight_leg(f) for f in cache(hub, home, day)
                           if f.legs[0].departure_datetime >= earliest_dep]
            if candidates:
                break
    return min(candidates, key=lambda l: (l.price, l.duration_min or 0)) if candidates else None


# ----------------------------------------------------------------- search

def _hours_between(a: str, b: str) -> float:
    return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 3600


def _outbound_hours(pos: Leg | None, lh: Leg) -> float:
    lh_hours = (lh.duration_min or 0) / 60
    if pos is None:
        return lh_hours
    if pos.kind == "flight":
        return _hours_between(pos.depart, lh.arrive)
    # ground: travel time + buffer before departure, then the flight
    return (pos.duration_min or 0) / 60 + GROUND_BUFFER.total_seconds() / 3600 + lh_hours


def _inbound_hours(lh: Leg, pos: Leg | None) -> float:
    lh_hours = (lh.duration_min or 0) / 60
    if pos is None:
        return lh_hours
    if pos.kind == "flight":
        return _hours_between(lh.depart, pos.arrive)
    return lh_hours + GROUND_BUFFER.total_seconds() / 3600 + (pos.duration_min or 0) / 60


def search_alt_origins(
    home: str,
    destination: str,
    depart: date,
    return_date: date | None = None,
    hubs: list[str] | None = None,
    max_hours: float | None = None,
) -> dict:
    """Compare flying from `home` against flying from each hub.

    Returns a dict with `options` (sorted by total, cheapest first), the
    `home_option` (or None if no direct price was found) and search metadata.
    """
    home = home.upper()
    destination = destination.upper()
    _airport(home)
    _airport(destination)
    hub_list = [h.upper() for h in (hubs or list(HUBS))]
    hub_list = [h for h in hub_list if h not in (home, destination)]
    for h in hub_list:
        _airport(h)

    started = time.time()
    _bot_check.clear()
    global _blank_streak
    _blank_streak = 0
    _cache: dict[tuple[str, str, date], list] = {}

    failed: set[tuple[str, str, date]] = set()

    def fetch(o: str, d: str, day: date) -> list:
        try:
            return _search_one_way(o, d, day)
        except SearchFailed:
            failed.add((o, d, day))
            return []

    def cache(o: str, d: str, day: date):
        key = (o, d, day)
        if key not in _cache:
            _cache[key] = fetch(o, d, day)
        return _cache[key]

    # 1. Long-haul searches (home + every hub), both directions, in parallel.
    origins = [home] + hub_list
    jobs = [(o, destination, depart) for o in origins]
    if return_date:
        jobs += [(destination, o, return_date) for o in origins]
    with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as ex:
        for key, res in zip(jobs, ex.map(lambda j: fetch(*j), jobs)):
            _cache[key] = res
    # A long-haul page from a big hub with no fares at all is almost always a
    # bad Google answer, not a real "no flights": count it as failed.
    empty = {k for k in jobs if not _cache[k] and k not in failed}
    for k in empty:
        logger.warning(f"[alt_origin] Google returned no fares for {k[0]}-{k[1]} {k[2]}")
    failed |= empty

    limit = max_hours  # door-to-door, per direction, for every option alike
    reasons: dict[str, str] = {}
    _CANDIDATES = 10  # long-haul fares tried per origin/direction
    # "Reasonable" journey length: within this factor of the fastest
    # door-to-door time found for the route (per direction).
    _REASONABLE_FACTOR = 1.5

    def _ranked(flights: list, ordinary: bool = True) -> list:
        if ordinary:  # like-for-like: leave out fares built from separate tickets
            flights = [f for f in flights if not _flight_leg_is_self_transfer(f)]
        if limit is not None:  # a flight alone longer than the limit can't pass
            flights = [f for f in flights if f.duration / 60 <= limit]
        # cheapest first; on equal price, the shorter flight
        return sorted(flights, key=lambda f: (f.price, f.duration))[:_CANDIDATES]

    def candidates(origin: str, outbound: bool, ordinary: bool = True):
        """[(positioning leg or None, long-haul leg, hours)] within the limit, cheapest first."""
        is_home = origin == home
        flights = cache(origin, destination, depart) if outbound else cache(destination, origin, return_date)
        if not flights:
            return [], (f"no flight to {destination}" if outbound else f"no flight back from {destination}")
        found, no_position = [], False
        ranked = _ranked(flights, ordinary)
        if not ranked and ordinary and _ranked(flights, False):
            return [], "only separate-ticket fares found"
        for f in ranked:
            lh = _flight_leg(f)
            pos = None
            if not is_home:
                pos = (_best_positioning_out(home, origin, datetime.fromisoformat(lh.depart), cache) if outbound
                       else _best_positioning_back(home, origin, datetime.fromisoformat(lh.arrive), cache))
                if pos is None:
                    no_position = True
                    continue
            h = _outbound_hours(pos, lh) if outbound else _inbound_hours(lh, pos)
            if limit is None or h <= limit:
                found.append((pos, lh, h))
        if found:
            return sorted(found, key=lambda c: (c[0].price if c[0] else 0) + c[1].price), None
        if no_position:
            return [], (f"no way found to get from {home} to {origin} in time" if outbound
                        else f"no way found to get home from {origin}")
        where = f"to {destination}" if outbound else f"back from {destination}"
        return [], f"nothing {where} within {limit:g}h door to door"

    def _cost(c) -> float:
        return (c[0].price if c[0] else 0) + c[1].price

    def assemble(origin: str, out_c, back_c) -> Option:
        is_home = origin == home
        legs: list[Leg] = []
        warnings: list[str] = []
        pos_out, lh_out, hours = out_c
        if pos_out:
            legs.append(pos_out)
            if pos_out.kind == "flight" and \
                    datetime.fromisoformat(pos_out.arrive).date() < datetime.fromisoformat(lh_out.depart).date():
                warnings.append(f"Overnight in {HUBS.get(origin, origin)} before the flight")
        legs.append(lh_out)
        if back_c:
            pos_back, lh_back, h_back = back_c
            legs.append(lh_back)
            if pos_back:
                legs.append(pos_back)
                if pos_back.kind == "flight" and \
                        datetime.fromisoformat(pos_back.depart).date() > datetime.fromisoformat(lh_back.arrive).date():
                    warnings.append(f"Overnight in {HUBS.get(origin, origin)} on the way back")
            hours += h_back
        if not is_home:
            warnings.append("Separate tickets: a delay on one leg is not covered by the other")
        for l in legs:
            if l.self_transfer:
                warnings.append(f"{l.route} looks like a self-transfer (separate tickets, re-check bags)")
        if any(l.estimate for l in legs):
            warnings.append("Bus/train price is an estimate")
        return Option(
            origin=origin,
            origin_city=HUBS.get(origin, origin),
            is_home=is_home,
            total=round(sum(l.price for l in legs), 2),
            savings_vs_home=None,
            extra_hours_vs_home=None,
            door_to_door_hours=round(hours, 1),
            legs=legs,
            warnings=warnings,
        )

    def assemble_return_ticket(origin: str, rt) -> Option:
        pos_out, lh, h_out, pos_back, h_back = rt
        is_home = origin == home
        legs = [l for l in (pos_out, lh, pos_back) if l is not None]
        warnings: list[str] = []
        if pos_out and pos_out.kind == "flight" and \
                datetime.fromisoformat(pos_out.arrive).date() < datetime.fromisoformat(lh.depart).date():
            warnings.append(f"Overnight in {HUBS.get(origin, origin)} before the flight")
        warnings.append("Return flight times not shown: pick the way back on Google and check it connects")
        if not is_home:
            warnings.append("Separate tickets: a delay on one leg is not covered by the other")
        if lh.self_transfer:
            warnings.append(f"{lh.route} looks like a self-transfer (separate tickets, re-check bags)")
        if any(l.estimate for l in legs):
            warnings.append("Bus/train price is an estimate")
        return Option(origin=origin, origin_city=HUBS.get(origin, origin), is_home=is_home,
                      total=round(sum(l.price for l in legs), 2), savings_vs_home=None,
                      extra_hours_vs_home=None, door_to_door_hours=round(h_out + h_back, 1),
                      legs=legs, warnings=warnings)

    # 2. Positioning + candidate itineraries per origin (needs long-haul times first).
    def gather(origin: str, ordinary: bool = True):
        out, why = candidates(origin, True, ordinary)
        if not out:
            if ordinary:
                reasons[origin] = why
            return origin, None, None, None
        back = None
        rt = None
        if return_date:
            back, why = candidates(origin, False, ordinary)
            rt = return_ticket(origin, ordinary)
            if not back and not rt:
                if ordinary:
                    reasons[origin] = why
                return origin, None, None, None
        return origin, out, back, rt

    _rt_fares: dict[str, list | None] = {}

    def return_ticket(origin: str, ordinary: bool = True):
        """Cheapest return-ticket itinerary for this origin, or None."""
        is_home = origin == home
        if origin not in _rt_fares:
            try:
                _rt_fares[origin] = _search_round_trip(origin, destination, depart, return_date)
            except SearchFailed:
                failed.add((origin, f"{destination}-RT", depart))
                _rt_fares[origin] = None
        fares = _rt_fares[origin]
        if fares is None:
            return None
        for f in _ranked(fares, ordinary):
            lh = _flight_leg(f)
            lh.return_ticket = True
            lh.route = f"{lh.route} (return ticket, back {return_date.strftime('%d %b')})"
            pos_out = pos_back = None
            if not is_home:
                pos_out = _best_positioning_out(home, origin, datetime.fromisoformat(lh.depart), cache)
                if pos_out is None:
                    continue
                pos_back = _ground_leg(home, origin, reverse=True)
                if pos_back is None:  # no ground option: cheapest flight home that day or the next
                    legs_home = cache(origin, home, return_date) + cache(origin, home, return_date + timedelta(days=1))
                    if not legs_home:
                        continue
                    pos_back = _flight_leg(min(legs_home, key=lambda x: (x.price, x.duration)))
            h_out = _outbound_hours(pos_out, lh)
            if limit is not None and h_out > limit:
                continue
            # way back assumed as long as the way out (its times aren't known yet)
            return (pos_out, lh, h_out, pos_back, h_out)
        return None

    with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as ex:
        gathered = [g for g in ex.map(gather, origins) if g[1]]
        # Same again with separate-ticket fares allowed (no new Google pages:
        # these reuse the pages fetched above).
        gathered_st = {g[0]: g for g in ex.map(lambda o: gather(o, False), origins) if g[1]}

    # The home airport is the baseline for every saving: if its search failed
    # (not "no flights"), try it once more before giving up.
    home_failed = any(k[0] == home or k[1] == home for k in failed)
    if not any(g[0] == home for g in gathered) and home_failed and not _bot_check.is_set():
        logger.warning(f"[alt_origin] home search {home}->{destination} failed; retrying once")
        time.sleep(float(os.environ.get("HDF_HOME_RETRY_S", "5")))
        for k in [k for k in failed if k[0] == home or k[1] == home]:
            failed.discard(k)
            empty.discard(k)
            _cache.pop(k, None)
        g = gather(home)
        for k in [(home, destination, depart), (destination, home, return_date)]:
            if k in _cache and not _cache[k] and k not in failed:
                failed.add(k)
                empty.add(k)
        if g[1]:
            gathered.append(g)
        g = gather(home, False)
        if g[1]:
            gathered_st[home] = g

    fastest_out = min((c[2] for _, out, _, _ in gathered for c in out), default=None)
    fastest_back = min((c[2] for _, _, back, _ in gathered if back for c in back), default=None)

    def quickest_reasonable(cands, fastest):
        ok = [c for c in cands if fastest is not None and c[2] <= fastest * _REASONABLE_FACTOR]
        return min(ok, key=_cost) if ok else min(cands, key=lambda c: (c[2], _cost(c)))

    def cheapest(origin, out, back, rt) -> Option | None:
        cheap = assemble(origin, out[0], back[0] if back else None) if (not return_date or back) else None
        if rt:
            rt_opt = assemble_return_ticket(origin, rt)
            if cheap is None or rt_opt.total < cheap.total:
                if cheap is not None:
                    rt_opt.warnings.append(
                        f"Return ticket is {cheap.total - rt_opt.total:.0f} {CURRENCY} cheaper than two one-ways")
                cheap = rt_opt
        return cheap

    def google_url(origin: str) -> str:
        q = f"Flights from {origin} to {destination} on {depart.isoformat()}"
        q += f" returning {return_date.isoformat()}" if return_date else " one way"
        return ("https://www.google.com/travel/flights?hl=en&gl=PL&curr=" + CURRENCY
                + "&q=" + quote(q))

    options: list[Option] = []
    done = set()
    for origin, out, back, rt in gathered:
        done.add(origin)
        cheap = cheapest(origin, out, back, rt)
        if cheap is None:
            continue
        st = gathered_st.get(origin)
        st_opt = cheapest(*st) if st else None
        if st_opt and st_opt.total < cheap.total:
            cheap.self_transfer_deal = st_opt
        quick_out = quickest_reasonable(out, fastest_out)
        quick_back = quickest_reasonable(back, fastest_back) if back else None
        if return_date and not back:
            pass  # only a return ticket: no one-way alternative to offer
        elif quick_out is not out[0] or (back and quick_back is not back[0]):
            quick = assemble(origin, quick_out, quick_back)
            # only worth showing when it saves real time
            if quick.door_to_door_hours <= cheap.door_to_door_hours * 0.8:
                cheap.faster = quick
        options.append(cheap)

    # Airports where only separate-ticket fares were found: shown, but ranked
    # after every like-for-like option.
    for origin, g in gathered_st.items():
        if origin in done:
            continue
        opt = cheapest(*g)
        if opt is None:
            continue
        opt.ordinary_tickets = False
        opt.warnings.insert(0, "Only separate-ticket fares found from this airport")
        reasons.pop(origin, None)
        options.append(opt)

    for o in options:
        o.google_url = google_url(o.origin)

    # Drop a quicker option that another airport beats on both price and time.
    pool = [(x.total, x.door_to_door_hours, x.origin) for x in options] + \
           [(x.faster.total, x.faster.door_to_door_hours, x.origin) for x in options if x.faster]
    for o in options:
        q = o.faster
        if q and any(t <= q.total and h <= q.door_to_door_hours and org != o.origin
                     and (t < q.total or h < q.door_to_door_hours) for t, h, org in pool):
            o.faster = None

    home_opt = next((o for o in options if o.is_home), None)
    if home_opt:
        # Separate-ticket fares are compared with the best home fare of any kind.
        home_any = home_opt.self_transfer_deal or home_opt
        for o in options:
            base = home_opt if o.ordinary_tickets and home_opt.ordinary_tickets else home_any
            pairs = [(o, base), (o.faster, base), (o.self_transfer_deal, home_any)]
            for x, ref in pairs:
                if x:
                    x.savings_vs_home = round(ref.total - x.total, 2)
                    x.extra_hours_vs_home = round(x.door_to_door_hours - ref.door_to_door_hours, 1)
    # like-for-like tickets first, then cheapest
    options.sort(key=lambda o: (not o.ordinary_tickets, o.total))

    return {
        "home": home,
        "destination": destination,
        "depart": depart.isoformat(),
        "return_date": return_date.isoformat() if return_date else None,
        "currency": CURRENCY,
        "max_hours": max_hours,
        "home_option": asdict(home_opt) if home_opt else None,
        "options": [asdict(o) for o in options],
        "hubs_searched": hub_list,
        "searches": len(_cache),
        "bot_check": _bot_check.is_set(),
        "failed_searches": [f"{o}-{d} {day.isoformat()}" for o, d, day in sorted(failed)],
        "missing_origins": [o for o in origins if o not in {x.origin for x in options}],
        "missing_reasons": {
            o: ("Google returned no fares, this may be wrong" if any(k[0] == o or k[1] == o for k in empty)
                else "Google search failed" if any(k[0] == o or k[1] == o for k in failed)
                else reasons.get(o, "no result"))
            for o in origins if o not in {x.origin for x in options}
        },
        "elapsed_s": round(time.time() - started, 1),
    }


if __name__ == "__main__":
    import argparse
    import json

    p = argparse.ArgumentParser(description="Compare home airport vs big hubs for one destination")
    p.add_argument("home")
    p.add_argument("destination")
    p.add_argument("depart", type=date.fromisoformat)
    p.add_argument("return_date", nargs="?", type=date.fromisoformat)
    p.add_argument("--max-hours", type=float, help="Max door-to-door hours per direction (applies to every option)")
    p.add_argument("--json", action="store_true")
    a = p.parse_args()
    r = search_alt_origins(a.home, a.destination, a.depart, a.return_date, max_hours=a.max_hours)
    if a.json:
        print(json.dumps(r, indent=2))
    else:
        print(f"{r['home']} -> {r['destination']} {r['depart']} {r['return_date'] or '(one-way)'}  "
              f"[{r['searches']} searches, {r['elapsed_s']}s]")
        for o in r["options"]:
            s = o["savings_vs_home"]
            s = f"{s:+.0f}" if s is not None else "n/a"
            x = o["extra_hours_vs_home"]
            x = f"{x:+.1f}h" if x is not None else ""
            route = " | ".join(f"{l['kind']} {l['route']} {l['price']:.0f}" for l in o["legs"])
            print(f"  {o['origin']:4} {o['total']:7.0f} {r['currency']}  save {s:>6}  {x:>7}  {route}")
            for w in o["warnings"]:
                print(f"         ! {w}")
            if o.get("self_transfer_deal"):
                d = o["self_transfer_deal"]
                print(f"         separate tickets: {d['total']:.0f} {r['currency']} in {d['door_to_door_hours']:.1f}h  "
                      + " | ".join(f"{l['kind']} {l['route']} {l['price']:.0f}" for l in d["legs"]))
            if not o.get("ordinary_tickets", True):
                print("         (separate-ticket fares only)")
            if o.get("faster"):
                q = o["faster"]
                print(f"         faster: {q['total']:.0f} {r['currency']} in {q['door_to_door_hours']:.1f}h  "
                      + " | ".join(f"{l['kind']} {l['route']} {l['price']:.0f}" for l in q["legs"]))
                for w in q["warnings"]:
                    if "self-transfer" in w or "Overnight" in w:
                        print(f"           ! {w}")
        if r.get("bot_check"):
            print("  ! Google showed a bot check or blank pages, so the search stopped early. Try again later.")
        if r["missing_origins"]:
            for o, why in r["missing_reasons"].items():
                print(f"  no result for {o}: {why}")
        if r["failed_searches"]:
            print("  failed searches:", ", ".join(r["failed_searches"]))
