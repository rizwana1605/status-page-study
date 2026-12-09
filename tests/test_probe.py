import socket
import ssl
import unittest

from collectors import probe
from tests.helpers import FakeServer, free_port

CONTACT = "researcher@example.org"


class ClassifyTests(unittest.TestCase):
    def test_classes(self):
        import urllib.error
        self.assertEqual(probe.classify_exception(urllib.error.URLError(socket.gaierror(-2, "nodename"))), "dns")
        self.assertEqual(probe.classify_exception(urllib.error.URLError(ssl.SSLError("bad"))), "tls")
        self.assertEqual(probe.classify_exception(TimeoutError()), "timeout")
        self.assertEqual(probe.classify_exception(urllib.error.URLError(socket.timeout())), "timeout")
        self.assertEqual(probe.classify_exception(urllib.error.URLError(ConnectionRefusedError())), "refused")
        self.assertEqual(probe.classify_exception(ConnectionResetError()), "reset")
        self.assertEqual(probe.classify_exception(ValueError("odd")), "other")


class ProbeTests(unittest.TestCase):
    def test_ok_404_and_500_are_statuses_not_errors(self):
        with FakeServer() as srv:
            srv.set("/ok", "hello", ctype="text/plain")
            srv.set("/boom", "oops", status=500, ctype="text/plain")
            ok = probe.probe_once(srv.url + "/ok", timeout=3, contact=CONTACT)
            missing = probe.probe_once(srv.url + "/nothing", timeout=3, contact=CONTACT)
            boom = probe.probe_once(srv.url + "/boom", timeout=3, contact=CONTACT)
        self.assertEqual((ok["s"], ok["e"]), (200, None))
        self.assertEqual((missing["s"], missing["e"]), (404, None))
        self.assertEqual((boom["s"], boom["e"]), (500, None))
        self.assertFalse(probe.is_bad(ok))
        self.assertFalse(probe.is_bad(missing))
        self.assertTrue(probe.is_bad(boom))
        self.assertGreaterEqual(ok["ms"], 0)

    def test_timeout(self):
        with FakeServer() as srv:
            srv.set("/slow", "late", ctype="text/plain", delay=1.5)
            rec = probe.probe_once(srv.url + "/slow", timeout=0.3, contact=CONTACT)
        self.assertEqual(rec["e"], "timeout")
        self.assertIsNone(rec["s"])
        self.assertTrue(probe.is_bad(rec))

    def test_connection_refused(self):
        rec = probe.probe_once(f"http://127.0.0.1:{free_port()}/", timeout=2, contact=CONTACT)
        self.assertEqual(rec["e"], "refused")

    def test_user_agent_carries_contact(self):
        with FakeServer() as srv:
            srv.set("/", "x", ctype="text/plain")
            probe.probe_once(srv.url + "/", timeout=3, contact=CONTACT)
            agents = [ua for _, ua in srv.hits]
        self.assertIn(CONTACT, agents[0])
        self.assertIn("status-page-study", agents[0])

    def test_probe_all_labels_and_counts(self):
        with FakeServer() as srv:
            srv.set("/a", "x", ctype="text/plain")
            srv.set("/b", "x", status=503, ctype="text/plain")
            providers = [
                {"key": "p1", "probe_urls": [srv.url + "/a", srv.url + "/b"]},
                {"key": "p2", "probe_urls": [srv.url + "/a"]},
            ]
            recs = probe.probe_all(providers, contact=CONTACT, timeout=3)
        self.assertEqual([(r["p"], r["i"], r["s"]) for r in recs], [("p1", 0, 200), ("p1", 1, 503), ("p2", 0, 200)])


if __name__ == "__main__":
    unittest.main()
