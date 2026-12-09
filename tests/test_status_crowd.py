import copy
import json
import os
import unittest
import urllib.error

from collectors import crowd, status
from tests.helpers import FakeServer, fixture, provider

CONTACT = "researcher@example.org"
T0 = 1796119200.0 + 300          # 2026-12-01 10:05 UTC, a few minutes after the fixture incident
DAY = 86400


class StatuspagePollTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads(fixture("statuspage_incidents.json"))

    def poll(self, srv, state, ts):
        srv.set("/api/v2/incidents.json", self.doc)
        return status.poll_status(provider(srv.url, status_path=""), state, ts, contact=CONTACT)

    def test_first_poll_stores_recent_and_skips_old_items(self):
        with FakeServer() as srv:
            records, state = self.poll(srv, None, T0)
        self.assertEqual([r["id"] for r in records], ["inc_new"])          # inc_old is from January: skipped
        rec = records[0]
        self.assertTrue(rec["backfill"])
        self.assertTrue(rec["is_new"])
        self.assertEqual(rec["first_seen_at"], T0)
        self.assertEqual(rec["update_first_seen"], {"upd_1": T0})
        self.assertEqual(rec["item"]["created_at"], "2026-12-01T10:00:00.000Z")
        self.assertIn("inc_old", state["items"])                            # remembered so it never re-appears
        self.assertIsNone(state["items"]["inc_old"]["first_seen"])

    def test_unchanged_feed_adds_nothing(self):
        with FakeServer() as srv:
            _, state = self.poll(srv, None, T0)
            records, state2 = self.poll(srv, state, T0 + 300)
        self.assertEqual(records, [])
        self.assertEqual(state2["items"]["inc_new"]["first_seen"], T0)

    def test_new_update_keeps_original_first_seen_and_times_the_update(self):
        with FakeServer() as srv:
            _, state = self.poll(srv, None, T0)
            inc = self.doc["incidents"][0]
            inc["updated_at"] = "2026-12-01T10:20:00.000Z"
            inc["status"] = "identified"
            inc["incident_updates"].insert(0, {"id": "upd_2", "status": "identified", "body": "Cause identified.",
                                               "created_at": "2026-12-01T10:20:00.000Z",
                                               "display_at": "2026-12-01T10:20:00.000Z"})
            records, state2 = self.poll(srv, state, T0 + 900)
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertFalse(rec["is_new"])
        self.assertFalse(rec["backfill"])
        self.assertEqual(rec["first_seen_at"], T0)
        self.assertEqual(rec["update_first_seen"], {"upd_1": T0, "upd_2": T0 + 900})
        self.assertEqual(state2["items"]["inc_new"]["version"], "2026-12-01T10:20:00.000Z")

    def test_brand_new_incident_after_first_poll_is_live(self):
        with FakeServer() as srv:
            _, state = self.poll(srv, None, T0)
            extra = copy.deepcopy(self.doc["incidents"][0])
            extra["id"] = "inc_second"
            extra["incident_updates"][0]["id"] = "upd_s1"
            self.doc["incidents"].append(extra)
            records, _ = self.poll(srv, state, T0 + 600)
        self.assertEqual([(r["id"], r["is_new"], r["backfill"]) for r in records], [("inc_second", True, False)])

    def test_http_error_raises_and_leaves_state_to_caller(self):
        with FakeServer() as srv:
            srv.set("/api/v2/incidents.json", "down", status=503, ctype="text/plain")
            with self.assertRaises(urllib.error.HTTPError):
                status.poll_status(provider(srv.url), None, T0, contact=CONTACT)

    def test_html_instead_of_json_raises(self):
        with FakeServer() as srv:
            srv.set("/api/v2/incidents.json", "<html>maintenance</html>", ctype="text/html")
            with self.assertRaises(ValueError):
                status.poll_status(provider(srv.url), None, T0, contact=CONTACT)

    def test_state_pruning_of_old_items_that_left_the_feed(self):
        with FakeServer() as srv:
            _, state = self.poll(srv, None, T0)
            self.doc["incidents"] = [self.doc["incidents"][0]]               # inc_old left the feed
            _, state2 = self.poll(srv, state, T0 + 200 * DAY)
        self.assertNotIn("inc_old", state2["items"])


class FeedPollTests(unittest.TestCase):
    def test_rss_items_are_immutable_and_deduplicated(self):
        with FakeServer() as srv:
            srv.set("/feed.xml", fixture("rss_feed.xml"), ctype="application/rss+xml")
            prov = provider(srv.url, kind="rss", status_path="/feed.xml")
            ts = 1796148000.0 + 600
            records, state = status.poll_status(prov, None, ts, contact=CONTACT)
            again, _ = status.poll_status(prov, state, ts + 300, contact=CONTACT)
        self.assertEqual(len(records), 2)
        self.assertEqual(again, [])
        self.assertEqual(records[0]["item"]["title"], "Service degradation: Compute (us-east-1)")

    def test_gcp_poll(self):
        with FakeServer() as srv:
            srv.set("/incidents.json", fixture("gcp_incidents.json"))
            prov = provider(srv.url, kind="gcp", status_path="/incidents.json")
            records, _ = status.poll_status(prov, None, 1796119200.0 + 3600, contact=CONTACT)
        self.assertEqual([r["id"] for r in records], ["gcp-inc-1"])


class CrowdTests(unittest.TestCase):
    def hn_response(self, hits):
        return {"hits": hits}

    def test_dedupe_and_no_text_or_usernames_stored(self):
        hits = [
            {"objectID": "100", "created_at_i": 1796119000, "_tags": ["story", "author_alice"], "title": "Acme is down", "author": "alice"},
            {"objectID": "101", "created_at_i": 1796119100, "_tags": ["comment", "author_bob"], "comment_text": "same here", "author": "bob"},
        ]
        with FakeServer() as srv:
            srv.set("/search", self.hn_response(hits))
            os.environ["HN_API_URL"] = srv.url + "/search"
            try:
                prov = provider(srv.url)
                records, state = crowd.poll_crowd(prov, None, 1796119200.0, contact=CONTACT)
                again, state2 = crowd.poll_crowd(prov, state, 1796119500.0, contact=CONTACT)
            finally:
                del os.environ["HN_API_URL"]
        self.assertEqual([(r["id"], r["kind"], r["t"]) for r in records], [("100", "story", 1796119000), ("101", "comment", 1796119100)])
        for r in records:
            self.assertEqual(set(r), {"seen_at", "p", "src", "id", "t", "kind"})   # nothing else: no text, no author
        self.assertEqual(again, [])
        self.assertEqual(state2["last_ts"], 1796119100)

    def test_same_second_post_is_not_lost_or_duplicated(self):
        first = [{"objectID": "1", "created_at_i": 1796119100, "_tags": ["story"]}]
        both = first + [{"objectID": "2", "created_at_i": 1796119100, "_tags": ["story"]}]
        with FakeServer() as srv:
            os.environ["HN_API_URL"] = srv.url + "/search"
            try:
                prov = provider(srv.url)
                srv.set("/search", self.hn_response(first))
                r1, st = crowd.poll_crowd(prov, None, 1796119200.0, contact=CONTACT)
                srv.set("/search", self.hn_response(both))
                r2, _ = crowd.poll_crowd(prov, st, 1796119500.0, contact=CONTACT)
            finally:
                del os.environ["HN_API_URL"]
        self.assertEqual([r["id"] for r in r1], ["1"])
        self.assertEqual([r["id"] for r in r2], ["2"])


if __name__ == "__main__":
    unittest.main()
