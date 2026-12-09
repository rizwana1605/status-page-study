import json
import os
import tempfile
import unittest
from pathlib import Path

from collectors import run_all
from collectors.common import ConfigError, Store, load_config, read_jsonl, select_providers
from tests.helpers import FakeServer, fixture, provider

CONTACT = "researcher@example.org"


def write_config(path: Path, providers, contact="REPLACE_WITH_EMAIL"):
    path.write_text(json.dumps({"contact": contact, "providers": providers}), encoding="utf-8")


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        os.environ.pop("STUDY_CONTACT", None)

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("STUDY_CONTACT", None)

    def test_placeholder_contact_is_refused(self):
        write_config(self.dir / "p.json", [provider("http://127.0.0.1:1")])
        with self.assertRaises(ConfigError):
            load_config(self.dir / "p.json")

    def test_env_contact_is_used(self):
        write_config(self.dir / "p.json", [provider("http://127.0.0.1:1")])
        os.environ["STUDY_CONTACT"] = CONTACT
        self.assertEqual(load_config(self.dir / "p.json")["contact"], CONTACT)

    def test_validation_errors(self):
        os.environ["STUDY_CONTACT"] = CONTACT
        bad_type = provider("http://127.0.0.1:1")
        bad_type["status"]["type"] = "carrier-pigeon"
        write_config(self.dir / "a.json", [bad_type])
        with self.assertRaises(ConfigError):
            load_config(self.dir / "a.json")
        dupes = [provider("http://127.0.0.1:1"), provider("http://127.0.0.1:1")]
        write_config(self.dir / "b.json", dupes)
        with self.assertRaises(ConfigError):
            load_config(self.dir / "b.json")
        bad_url = provider("http://127.0.0.1:1")
        bad_url["probe_urls"] = ["file:///etc/passwd"]
        write_config(self.dir / "c.json", [bad_url])
        with self.assertRaises(ConfigError):
            load_config(self.dir / "c.json")

    def test_select_providers(self):
        os.environ["STUDY_CONTACT"] = CONTACT
        a, b = provider("http://127.0.0.1:1", key="a"), provider("http://127.0.0.1:1", key="b", verified=False)
        write_config(self.dir / "p.json", [a, b])
        cfg = load_config(self.dir / "p.json")
        self.assertEqual([p["key"] for p in select_providers(cfg)], ["a"])
        self.assertEqual([p["key"] for p in select_providers(cfg, include_unverified=True)], ["a", "b"])
        self.assertEqual([p["key"] for p in select_providers(cfg, include_unverified=True, only=["b"])], ["b"])
        with self.assertRaises(ConfigError):
            select_providers(cfg, only=["nope"])


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        os.environ["STUDY_CONTACT"] = CONTACT

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("STUDY_CONTACT", None)

    def test_two_runs_with_dedup_and_a_broken_feed(self):
        with FakeServer() as srv:
            doc = json.loads(fixture("statuspage_incidents.json"))
            srv.set("/good/api/v2/incidents.json", doc)
            srv.set("/rss.xml", fixture("rss_feed.xml"), ctype="application/rss+xml")
            srv.set("/ok", "ok", ctype="text/plain")
            srv.set("/err", "err", status=502, ctype="text/plain")
            providers = [
                provider(srv.url, key="good", status_path="/good", probe_paths=("/ok", "/err")),
                provider(srv.url, key="feed", kind="rss", status_path="/rss.xml", probe_paths=("/ok",)),
                provider(srv.url, key="broken", status_path="/missing", probe_paths=("/ok",)),
                provider(srv.url, key="unverified", status_path="/good", probe_paths=("/ok",), verified=False),
            ]
            cfg_path = Path(self.tmp.name) / "providers.json"
            write_config(cfg_path, providers)

            code1 = run_all.main(["--data-dir", str(self.data), "--config", str(cfg_path), "--crowd", "never"])
            code2 = run_all.main(["--data-dir", str(self.data), "--config", str(cfg_path), "--crowd", "never"])
            self.assertEqual((code1, code2), (0, 0))

            probes = list(read_jsonl(self.data, "probe"))
            self.assertEqual(len(probes), 2 * 4)                       # 4 probe URLs x 2 runs; unverified provider skipped
            self.assertEqual({p["p"] for p in probes}, {"good", "feed", "broken"})
            self.assertEqual(sum(1 for p in probes if p["s"] == 502), 2)

            statuses = list(read_jsonl(self.data, "status"))
            self.assertEqual([r["id"] for r in statuses if r["p"] == "good"], ["inc_new"])
            self.assertEqual(len([r for r in statuses if r["p"] == "good"]), 1)     # second run added nothing
            self.assertEqual(len([r for r in statuses if r["p"] == "feed"]), 2)

            runs = list(read_jsonl(self.data, "runs"))
            self.assertEqual(len(runs), 2)
            self.assertEqual(runs[0]["status_ok"], 2)
            self.assertEqual(runs[0]["status_err"], 1)
            self.assertEqual(runs[0]["status_errors"][0]["p"], "broken")
            self.assertEqual(runs[0]["crowd"], "skipped")
            self.assertLessEqual(runs[0]["t0"], runs[0]["t1"])

            # A server change shows up in the next run, with the right first-seen bookkeeping.
            doc["incidents"][0]["updated_at"] = "2026-12-01T10:30:00.000Z"
            doc["incidents"][0]["incident_updates"].insert(0, {"id": "upd_9", "status": "resolved", "body": "Fixed.",
                                                              "created_at": "2026-12-01T10:30:00.000Z"})
            srv.set("/good/api/v2/incidents.json", doc)      # the fake server serves a snapshot, so publish the change
            run_all.main(["--data-dir", str(self.data), "--config", str(cfg_path), "--crowd", "never"])
            changed = [r for r in read_jsonl(self.data, "status") if r["p"] == "good"]
            self.assertEqual(len(changed), 2)
            self.assertEqual(changed[1]["first_seen_at"], changed[0]["first_seen_at"])
            self.assertGreater(changed[1]["update_first_seen"]["upd_9"], changed[0]["first_seen_at"] - 1)

    def test_crowd_runs_when_forced_and_stores_only_ids_and_times(self):
        with FakeServer() as srv:
            srv.set("/good/api/v2/incidents.json", json.loads(fixture("statuspage_incidents.json")))
            srv.set("/ok", "ok", ctype="text/plain")
            srv.set("/search", {"hits": [{"objectID": "9", "created_at_i": 4102444800, "_tags": ["story"], "title": "x", "author": "y"}]})
            os.environ["HN_API_URL"] = srv.url + "/search"
            try:
                cfg_path = Path(self.tmp.name) / "providers.json"
                write_config(cfg_path, [provider(srv.url, key="good", status_path="/good", probe_paths=("/ok",))])
                run_all.main(["--data-dir", str(self.data), "--config", str(cfg_path), "--crowd", "always"])
            finally:
                del os.environ["HN_API_URL"]
            crowd_rows = list(read_jsonl(self.data, "crowd"))
            self.assertEqual(len(crowd_rows), 1)
            self.assertNotIn("author", crowd_rows[0])
            self.assertNotIn("title", crowd_rows[0])
            self.assertEqual(list(read_jsonl(self.data, "runs"))[0]["crowd"], "ran")

    def test_exit_codes(self):
        cfg_path = Path(self.tmp.name) / "providers.json"
        write_config(cfg_path, [provider("http://127.0.0.1:9", key="dead")])     # nothing listens on port 9
        self.assertEqual(run_all.main(["--data-dir", str(self.data), "--config", str(cfg_path), "--crowd", "never"]), 1)
        os.environ.pop("STUDY_CONTACT")
        self.assertEqual(run_all.main(["--data-dir", str(self.data), "--config", str(cfg_path)]), 2)
        os.environ["STUDY_CONTACT"] = CONTACT
        write_config(cfg_path, [provider("http://127.0.0.1:9", key="dead", verified=False)])
        self.assertEqual(run_all.main(["--data-dir", str(self.data), "--config", str(cfg_path)]), 2)   # nothing verified

    def test_idle_ok_turns_setup_problems_into_warnings(self):
        cfg_path = Path(self.tmp.name) / "providers.json"
        write_config(cfg_path, [provider("http://127.0.0.1:9", key="dead", verified=False)])   # nothing verified yet
        self.assertEqual(run_all.main(["--data-dir", str(self.data), "--config", str(cfg_path), "--idle-ok"]), 0)
        os.environ.pop("STUDY_CONTACT")
        self.assertEqual(run_all.main(["--data-dir", str(self.data), "--config", str(cfg_path), "--idle-ok"]), 0)
        self.assertFalse(self.data.exists())                      # and nothing was written

    def test_crowd_due_cadence(self):
        base = 300 * 3 * 1000
        self.assertTrue(run_all.crowd_due(base, "auto"))
        self.assertFalse(run_all.crowd_due(base + 300, "auto"))
        self.assertFalse(run_all.crowd_due(base + 600, "auto"))
        self.assertTrue(run_all.crowd_due(base + 900, "auto"))
        self.assertTrue(run_all.crowd_due(base + 300, "always"))
        self.assertFalse(run_all.crowd_due(base, "never"))

    def test_corrupt_state_does_not_stop_collection(self):
        store = Store(self.data)
        (self.data / "state").mkdir(parents=True)
        (self.data / "state" / "status.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(store.load_state("status"), {})


if __name__ == "__main__":
    unittest.main()
