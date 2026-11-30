"""Smart rest recommendations and the nearby-places client (network mocked)."""
import time
import unittest
from datetime import datetime

import rest
from predict import FatigueTrend
from rest import RestAdvisor, find_nearby, haversine_km, parse_places

NOON = datetime(2026, 11, 30, 11, 0).timestamp()
NIGHT = datetime(2026, 11, 30, 3, 0).timestamp()


class TestRestAdvisor(unittest.TestCase):
    def test_tiers(self):
        a = RestAdvisor()
        self.assertEqual(a.update(0, 20 * 60, NOON).tier, "none")
        self.assertEqual(a.update(2, 110 * 60, NOON).tier, "suggest")
        self.assertEqual(a.update(4, 125 * 60, NOON).tier, "recommend")
        self.assertEqual(RestAdvisor().update(0, 40 * 60, NIGHT).tier, "suggest", "circadian low point")
        rising = FatigueTrend(ready=True, score=45, state="rising", minutes_to_drowsy=8, confidence=0.6)
        self.assertEqual(RestAdvisor().update(0, 600, NOON, trend=rising).tier, "recommend")
        b = RestAdvisor()
        b.note_microsleep(0)
        adv = b.update(1, 600, NOON)
        self.assertEqual(adv.tier, "urgent")
        self.assertIn("nap", adv.advice)

    def test_announce_once_then_on_rise(self):
        a = RestAdvisor(repeat_s=900)
        anns = [a.update(t, 110 * 60, NOON).announce for t in range(0, 30)]
        self.assertEqual(sum(anns), 1)
        self.assertTrue(a.update(31, 125 * 60, NOON).announce, "rising to recommend announces again")
        self.assertFalse(a.update(40, 125 * 60, NOON).announce)
        self.assertTrue(a.update(31 + 901, 125 * 60, NOON).announce, "reminded after repeat_s")


class TestNearby(unittest.TestCase):
    DATA = {"elements": [
        {"type": "node", "lat": 12.98, "lon": 77.60, "tags": {"amenity": "cafe", "name": "Corner Cafe"}},
        {"type": "way", "center": {"lat": 13.0, "lon": 77.62}, "tags": {"highway": "rest_area"}},
        {"type": "node", "lat": 12.972, "lon": 77.595, "tags": {"amenity": "fuel", "opening_hours": "24/7"}},
        {"type": "node", "tags": {"amenity": "cafe"}},                       # no coordinates -> skipped
    ]}

    def setUp(self):
        rest._cache.clear()

    def test_parse_orders_rest_areas_first(self):
        p = parse_places(self.DATA, 12.9716, 77.5946)
        self.assertEqual(len(p), 3)
        self.assertEqual(p[0]["kind"], "Rest area")
        self.assertEqual(p[1]["kind"], "Fuel station")
        self.assertTrue(p[1]["open_24h"])
        self.assertIn("destination=", p[0]["maps_url"])

    def test_first_good_mirror_wins_and_cache(self):
        calls = []

        def fetch(url, q, timeout):
            calls.append(url)
            if "private.coffee" in url:
                raise OSError("busy")
            if "mail.ru" in url:
                time.sleep(0.3)
            return self.DATA
        r = find_nearby(12.97163, 77.59461, fetch=fetch, timeout=3)
        self.assertTrue(r["ok"])
        self.assertEqual(r["source"], "overpass-api.de")
        self.assertEqual(len(calls), 3)
        self.assertEqual(find_nearby(12.9716, 77.5946, fetch=fetch)["source"], "cache")

    def test_all_fail_is_reported(self):
        def fetch(url, q, timeout):
            raise OSError("offline")
        r = find_nearby(1.0, 2.0, fetch=fetch, timeout=2)
        self.assertFalse(r["ok"])
        self.assertIn("unavailable", r["error"])

    def test_haversine(self):
        self.assertAlmostEqual(haversine_km(0, 0, 0, 1), 111.19, delta=0.1)


if __name__ == "__main__":
    unittest.main()
