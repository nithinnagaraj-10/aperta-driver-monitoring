"""
rest.py - Smart rest recommendations and (optional) nearby places to stop.

RestAdvisor (offline, every second) combines:
    driving time             breaks every ~2 h are standard advice; suggest earlier
    time of day              circadian low points 02:00-06:00 and 14:00-16:00
    fatigue trend            score / rising trend / minutes-to-drowsy (predict.py)
    recent events            microsleep (prolonged eye closure), drowsiness warning
into four tiers, each with a concrete kind of break:

    none       -
    suggest    "Plan a break in the next 30 minutes"            stretch / walk 10 min
    recommend  "Take a break within 15 minutes"                 15 min break, water, fresh air
    urgent     "Stop as soon as it is safe"                      20 min nap (+ caffeine), or stop driving

A tier is announced once when it is reached (and again only if it rises or
after `repeat_s`), so it never nags.

find_nearby() asks OpenStreetMap's Overpass API for rest areas, fuel
stations, cafes and restaurants near the driver. It is ONLY called when the
driver presses "Find a place to stop" (it sends the position, rounded to
~100 m, to a public server) and needs GPS + internet. Public Overpass servers
are often busy, so several mirrors are queried in parallel and the first good
answer wins; results are cached per area for 10 minutes.
"""
from __future__ import annotations

import json
import logging
import math
import time
import urllib.parse
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

TIERS = ("none", "suggest", "recommend", "urgent")
BREAKS = {
    "suggest": "Plan a short break: stretch and walk for 10 minutes.",
    "recommend": "Take a 15-minute break: get out of the car, drink water, get fresh air.",
    "urgent": "A 20-minute nap (coffee just before it) is the most effective fix; if you still feel sleepy "
              "afterwards, do not continue driving.",
}
HEADLINES = {"suggest": "Plan a break in the next 30 minutes", "recommend": "Take a break within 15 minutes",
             "urgent": "Stop as soon as it is safe"}

OVERPASS_MIRRORS = ("https://overpass.private.coffee/api/interpreter",
                    "https://overpass-api.de/api/interpreter",
                    "https://maps.mail.ru/osm/tools/overpass/api/interpreter")


@dataclass
class RestAdvice:
    tier: str = "none"
    headline: str = ""
    advice: str = ""
    reasons: List[str] = field(default_factory=list)
    announce: bool = False              # true once when a tier is (re)reached - triggers voice/banner
    drive_min: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


def circadian_low(hour: int) -> bool:
    return 2 <= hour < 6 or 14 <= hour < 16


class RestAdvisor:
    def __init__(self, suggest_after_min: float = 105.0, recommend_after_min: float = 120.0, repeat_s: float = 900.0):
        self.suggest_after = suggest_after_min
        self.recommend_after = recommend_after_min
        self.repeat_s = repeat_s
        self.reset()

    def reset(self) -> None:
        self.advice = RestAdvice()
        self._announced_tier = "none"
        self._announced_t: Optional[float] = None
        self._last_t: Optional[float] = None
        self._microsleep_t: Optional[float] = None

    def note_microsleep(self, t: float) -> None:
        self._microsleep_t = t

    def update(self, t: float, drive_s: float, wall: float, trend=None, drowsy_warning: bool = False,
               fatigue_predicted: bool = False, emergency: bool = False) -> RestAdvice:
        if self._last_t is not None and t - self._last_t < 1.0:
            self.advice.announce = False
            return self.advice
        self._last_t = t
        drive_min = drive_s / 60.0
        hour = datetime.fromtimestamp(wall).hour
        tier, reasons = "none", []

        def raise_to(new: str, why: str):
            nonlocal tier
            reasons.append(why)
            if TIERS.index(new) > TIERS.index(tier):
                tier = new

        if self._microsleep_t is not None and t - self._microsleep_t <= 900:
            raise_to("urgent", "Your eyes closed for several seconds in the last 15 minutes (possible microsleep)")
        if emergency:
            raise_to("urgent", "You did not respond to alarms")
        if trend is not None and getattr(trend, "ready", False):
            if trend.score >= 70:
                raise_to("urgent", f"Fatigue level is high ({trend.score:.0f}/100)")
            elif trend.state == "rising" and trend.minutes_to_drowsy is not None and trend.minutes_to_drowsy <= 15 \
                    and trend.confidence >= 0.35:
                raise_to("recommend", f"Fatigue is rising - drowsy in about {max(1, round(trend.minutes_to_drowsy))} "
                                      "min at this rate")
            elif trend.score >= 35:
                raise_to("suggest", f"Fatigue is above your normal ({trend.score:.0f}/100)")
        if drowsy_warning:
            raise_to("recommend", "Signs of drowsiness (slow blinks, eye closure, yawning)")
        if fatigue_predicted:
            raise_to("recommend", "Your blinking pattern is drifting from normal")
        if drive_min >= self.recommend_after:
            raise_to("recommend", f"You have been driving for {drive_min:.0f} minutes")
        elif drive_min >= self.suggest_after:
            raise_to("suggest", f"You have been driving for {drive_min:.0f} minutes")
        if circadian_low(hour) and drive_min >= 30:
            raise_to("suggest", "It is one of the body's natural low-alertness times of day")

        announce = False
        if tier != "none":
            rose = TIERS.index(tier) > TIERS.index(self._announced_tier)
            stale = self._announced_t is not None and t - self._announced_t >= self.repeat_s and tier != "suggest"
            if rose or stale:
                announce, self._announced_tier, self._announced_t = True, tier, t
        elif self._announced_tier != "none":
            self._announced_tier = "none"
        self.advice = RestAdvice(tier=tier, headline=HEADLINES.get(tier, ""), advice=BREAKS.get(tier, ""),
                                 reasons=reasons, announce=announce, drive_min=round(drive_min, 1))
        return self.advice


# ---------------------------------------------------------------- nearby places
_cache: Dict[Tuple[float, float], Tuple[float, List[dict]]] = {}
CACHE_S = 600.0
KINDS = {"rest_area": "Rest area", "services": "Service area", "fuel": "Fuel station", "cafe": "Cafe",
         "restaurant": "Restaurant", "fast_food": "Fast food", "parking": "Parking"}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def overpass_query(lat: float, lon: float, radius_m: int) -> str:
    # Exact tags only, small radius: public Overpass servers are slow and time
    # out on regex / nwr queries in dense cities (measured: 16 s vs. > 25 s).
    a = f"(around:{radius_m},{lat},{lon})"
    parts = [f"node[amenity={k}]{a};" for k in ("fuel", "cafe", "restaurant")]
    parts += [f"way[highway={k}]{a};" for k in ("rest_area", "services")] + [f"node[highway=rest_area]{a};"]
    return "[out:json][timeout:15];(" + "".join(parts) + ");out center 30;"


def map_search_links(lat: float, lon: float) -> List[dict]:
    """Always-available fallback: open a map search around the driver (no data sent by us)."""
    return [{"label": label, "url": f"https://www.google.com/maps/search/{q}/@{lat:.4f},{lon:.4f},14z"}
            for label, q in (("Rest areas", "rest+area"), ("Fuel stations", "fuel+station"), ("Cafes", "cafe"))]


def parse_places(data: dict, lat: float, lon: float, limit: int = 8) -> List[dict]:
    places = []
    for el in data.get("elements", []):
        tags = el.get("tags", {})
        plat = el.get("lat", (el.get("center") or {}).get("lat"))
        plon = el.get("lon", (el.get("center") or {}).get("lon"))
        if plat is None or plon is None:
            continue
        kind = tags.get("highway") if tags.get("highway") in ("rest_area", "services") else tags.get("amenity", "")
        dist = haversine_km(lat, lon, plat, plon)
        places.append({"name": tags.get("name") or KINDS.get(kind, "Place to stop"), "kind": KINDS.get(kind, kind),
                       "distance_km": round(dist, 2), "lat": plat, "lon": plon,
                       "open_24h": tags.get("opening_hours") == "24/7",
                       "maps_url": f"https://www.google.com/maps/dir/?api=1&destination={plat},{plon}",
                       # rest areas first, then by distance
                       "_rank": (0 if kind in ("rest_area", "services") else 1, dist)})
    places.sort(key=lambda p: p["_rank"])
    for p in places:
        p.pop("_rank")
    return places[:limit]


def _fetch(url: str, query: str, timeout: float) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": query}).encode(),
                                 headers={"User-Agent": "Aperta/1.0 (driver-safety student project)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def find_nearby(lat: float, lon: float, radius_m: int = 2500, timeout: float = 20.0, fetch=None) -> dict:
    """Nearby places to stop. Returns {"ok", "places", "source", "error"}; never raises."""
    lat, lon = round(lat, 3), round(lon, 3)            # ~100 m: enough for nearby search, less identifying
    key = (lat, lon)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_S:
        return {"ok": True, "places": hit[1], "source": "cache", "error": "", "links": map_search_links(lat, lon)}
    fetch = fetch or _fetch
    query = overpass_query(lat, lon, radius_m)
    errors = []
    pool = ThreadPoolExecutor(max_workers=len(OVERPASS_MIRRORS))
    try:
        futures = {pool.submit(fetch, u, query, timeout - 1): u for u in OVERPASS_MIRRORS}
        deadline = time.monotonic() + timeout
        pending = set(futures)
        while pending and time.monotonic() < deadline:
            done, pending = wait(pending, timeout=max(0.0, deadline - time.monotonic()), return_when=FIRST_COMPLETED)
            for f in done:
                try:
                    data = f.result()
                except Exception as exc:
                    errors.append(f"{urllib.parse.urlparse(futures[f]).netloc}: {exc}")
                    continue
                places = parse_places(data, lat, lon)
                _cache[key] = (time.time(), places)
                return {"ok": True, "places": places, "source": urllib.parse.urlparse(futures[f]).netloc, "error": "",
                        "links": map_search_links(lat, lon)}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return {"ok": False, "places": [], "source": "", "links": map_search_links(lat, lon),
            "error": "Map service unavailable or offline" + (f" ({'; '.join(errors)[:200]})" if errors else " (timed out)")}
