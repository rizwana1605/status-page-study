import json
import unittest

from collectors import status
from collectors.common import parse_time
from tests.helpers import fixture


class ParseTimeTests(unittest.TestCase):
    def test_iso_with_z_and_millis(self):
        self.assertEqual(parse_time("2026-12-01T10:00:00.000Z"), 1796119200.0)

    def test_iso_with_offset(self):
        self.assertEqual(parse_time("2026-12-01T05:00:00.000-05:00"), 1796119200.0)

    def test_rfc2822(self):
        self.assertEqual(parse_time("Tue, 01 Dec 2026 10:00:00 GMT"), 1796119200.0)

    def test_named_zone(self):
        self.assertEqual(parse_time("Tue, 01 Dec 2026 02:00:00 PST"), 1796119200.0)

    def test_garbage_and_empty(self):
        self.assertIsNone(parse_time("not a date"))
        self.assertIsNone(parse_time(None))
        self.assertIsNone(parse_time(""))


class StatuspageTests(unittest.TestCase):
    def test_parse(self):
        items = status.parse_statuspage(json.loads(fixture("statuspage_incidents.json")))
        self.assertEqual([i["id"] for i in items], ["inc_new", "inc_old"])
        new = items[0]
        self.assertEqual(new["version"], "2026-12-01T10:05:00.000Z")
        self.assertEqual(new["event_ts"], 1796119200.0)
        self.assertEqual(new["payload"]["impact"], "major")
        self.assertEqual(new["payload"]["components"], ["API"])
        self.assertEqual(new["payload"]["updates"][0]["id"], "upd_1")
        self.assertIn("investigating", new["payload"]["updates"][0]["body"])

    def test_rejects_html_and_wrong_shape(self):
        with self.assertRaises(ValueError):
            status.parse_statuspage({"unexpected": True})

    def test_url(self):
        self.assertEqual(status.statuspage_url("https://x.example/"), "https://x.example/api/v2/incidents.json")


class FeedTests(unittest.TestCase):
    def test_rss(self):
        items = status.parse_feed(fixture("rss_feed.xml"))
        self.assertEqual(len(items), 2)
        self.assertTrue(items[0]["id"].endswith("compute_1_1796000000"))
        self.assertEqual(items[0]["event_ts"], 1796148000.0)  # 10:00 PST = 18:00 UTC
        self.assertEqual(items[0]["payload"]["title"], "Service degradation: Compute (us-east-1)")

    def test_atom(self):
        items = status.parse_feed(fixture("atom_feed.xml"))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], "tag:acme.example,2026:incident-7")
        self.assertEqual(items[0]["payload"]["link"], "https://status.acme.example/incidents/7")
        self.assertEqual(items[0]["event_ts"], parse_time("2026-12-01T09:30:00Z"))

    def test_refuses_entity_declarations(self):
        evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'
        with self.assertRaises(ValueError):
            status.parse_feed(evil)

    def test_not_xml(self):
        with self.assertRaises(Exception):
            status.parse_feed(b"<html><body>Not a feed")


class GcpTests(unittest.TestCase):
    def test_parse(self):
        items = status.parse_gcp(json.loads(fixture("gcp_incidents.json")))
        self.assertEqual(items[0]["id"], "gcp-inc-1")
        self.assertEqual(items[0]["version"], "2026-12-01T09:40:00+00:00")
        self.assertEqual(items[0]["payload"]["service_name"], "Cloud Storage")
        self.assertEqual(items[0]["payload"]["updates"][0]["body"], "We are investigating.")

    def test_wrong_shape(self):
        with self.assertRaises(ValueError):
            status.parse_gcp({"not": "a list"})


if __name__ == "__main__":
    unittest.main()
