import gzip
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from analysis import health_report
from collectors.common import Store, day_of, read_jsonl
from scripts import compact_data, verify_providers
from tests.helpers import FakeServer, fixture, provider

ROOT = Path(__file__).resolve().parent.parent
CONTACT = "researcher@example.org"


def sh(*args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, env={**os.environ, **(env or {})}, capture_output=True, text=True)


class VerifyTests(unittest.TestCase):
    def test_verify_marks_good_and_bad_providers(self):
        with FakeServer() as srv:
            srv.set("/good/api/v2/incidents.json", json.loads(fixture("statuspage_incidents.json")))
            srv.set("/ok", "ok", ctype="text/plain")
            srv.set("/blocked", "no", status=403, ctype="text/plain")
            srv.set("/err", "no", status=500, ctype="text/plain")
            good = provider(srv.url, key="good", status_path="/good", probe_paths=("/blocked", "/ok", "/err"), verified=False)
            nofeed = provider(srv.url, key="nofeed", status_path="/missing", probe_paths=("/ok",), verified=False)
            noprobe = provider(srv.url, key="noprobe", status_path="/good", probe_paths=("/err",), verified=False)
            results = {}
            for p in (good, nofeed, noprobe):
                results[p["key"]] = verify_providers.verify_provider(p, contact=CONTACT)
                verify_providers.apply_result(p, results[p["key"]], 1796119200.0)
        self.assertTrue(good["verified"])
        self.assertEqual(good["probe_urls"], [srv.url + "/ok"])               # failing URLs are pruned
        self.assertEqual(len(good["probe_urls_failed"]), 2)
        self.assertIn("2 items", good["verify_note"])
        self.assertFalse(nofeed["verified"])
        self.assertIn("feed FAILED", nofeed["verify_note"])
        self.assertFalse(noprobe["verified"])
        report = verify_providers.render_report([good, nofeed, noprobe], 1796119200.0)
        self.assertIn("1 of 3 providers verified", report)

    def test_write_updates_the_file_in_place_and_keeps_the_placeholder_contact(self):
        with tempfile.TemporaryDirectory() as tmp, FakeServer() as srv:
            srv.set("/good/api/v2/incidents.json", json.loads(fixture("statuspage_incidents.json")))
            srv.set("/ok", "ok", ctype="text/plain")
            cfg = Path(tmp) / "providers.json"
            cfg.write_text(json.dumps({"contact": "REPLACE_WITH_EMAIL", "providers": [
                provider(srv.url, key="good", status_path="/good", probe_paths=("/ok",), verified=False)]}))
            os.environ["STUDY_CONTACT"] = CONTACT
            try:
                code = verify_providers.main(["--config", str(cfg), "--write", "--report", str(Path(tmp) / "r" / "report.md")])
            finally:
                del os.environ["STUDY_CONTACT"]
            saved = json.loads(cfg.read_text())
            self.assertEqual(code, 0)
            self.assertTrue(saved["providers"][0]["verified"])
            self.assertEqual(saved["contact"], "REPLACE_WITH_EMAIL")           # the real address never lands in the repo file
            self.assertTrue((Path(tmp) / "r" / "report.md").read_text().startswith("# Provider verification"))

    def test_shipped_providers_file_is_valid(self):
        from collectors.common import load_config
        cfg = load_config(ROOT / "providers.json", require_contact=False)
        self.assertGreaterEqual(len(cfg["providers"]), 20)
        self.assertTrue(all(p["verified"] is False for p in cfg["providers"]))


class CompactAndHealthTests(unittest.TestCase):
    def make_runs(self, store, day_start_ts, n):
        for i in range(n):
            t0 = day_start_ts + i * 300
            store.append("runs", t0, [{"t0": t0, "t1": t0 + 20, "status_errors": [{"p": "alpha", "e": "boom"}] if i == 0 else []}])
            store.append("probe", t0, [{"p": "alpha", "i": 0, "t": t0, "s": 200, "ms": 100 + i, "e": None},
                                       {"p": "alpha", "i": 0, "t": t0 + 1, "s": 500, "ms": 50, "e": None}] if i == 1 else
                         [{"p": "alpha", "i": 0, "t": t0, "s": 200, "ms": 100 + i, "e": None}])

    def test_compact_keeps_today_and_gzips_older_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            store.append("probe", 1796119200.0, [{"a": 1}])              # 2026-12-01
            store.append("probe", 1796119200.0 + 86400, [{"a": 2}])      # 2026-12-02
            done = compact_data.compact(tmp, "2026-12-02")
            self.assertEqual(len(done), 1)
            self.assertFalse((Path(tmp) / "probe" / "2026-12-01.jsonl").exists())
            self.assertTrue((Path(tmp) / "probe" / "2026-12-02.jsonl").exists())
            with gzip.open(Path(tmp) / "probe" / "2026-12-01.jsonl.gz", "rt") as fh:
                self.assertEqual(json.loads(fh.readline()), {"a": 1})
            self.assertEqual([r["a"] for r in read_jsonl(tmp, "probe")], [1, 2])   # reader handles both kinds
            self.assertEqual(compact_data.compact(tmp, "2026-12-02"), [])           # idempotent

    def test_health_report_flags_missing_runs_after_compaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            day1 = 1796083200.0                       # 2026-12-01 00:00 UTC
            self.make_runs(store, day1, 288)          # full day
            self.make_runs(store, day1 + 86400, 100)  # 2026-12-02: only 100 of 288 runs
            compact_data.compact(tmp, "2026-12-03")
            now = day1 + 2 * 86400 + 4 * 3600         # 2026-12-03 04:00
            report, missing = health_report.build_report(tmp, days=2, ts=now)
            self.assertAlmostEqual(missing, 1 - 100 / 288, places=3)
            self.assertIn("| 2026-12-01 | 288 | 288 | 0% |", report)
            self.assertIn("| alpha |", report)
            self.assertIn("2 of 388 runs", report)
            self.assertIn("2026-12-02", report)
            self.assertIn("(today, partial) | 0 | - | - |", report)

    def test_health_report_exit_codes_and_no_judgement_on_first_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            day1 = 1796083200.0
            self.make_runs(store, day1, 20)           # collection began on 12-01 and only ran 20 times
            out = Path(tmp) / "reports" / "health.md"
            now = day1 + 86400 + 3600                 # 12-02 01:00: yesterday is the FIRST day of data
            _, missing = health_report.build_report(tmp, days=1, ts=now)
            self.assertIsNone(missing)                # a partial first day is not an alarm
            # main() uses the real clock. Months later, a data folder whose newest day is long past
            # means collection stopped, which must raise the alarm (exit code 3).
            self.assertEqual(health_report.main(["--data-dir", tmp, "--out", str(out), "--fail-if-missing-over", "0.1"]), 3)
            self.assertEqual(health_report.main(["--data-dir", tmp, "--out", str(out)]), 0)    # no threshold, no alarm
            self.assertTrue(out.exists())


class GitFlowTests(unittest.TestCase):
    """The same shell scripts the workflows run, against a local bare repository."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.bare = t / "origin.git"
        sh("git", "init", "--bare", "-b", "main", str(self.bare))
        self.env = {"REPO_URL": f"file://{self.bare}", "DATA_DIR": str(t / "data-branch")}
        self.dir = t / "data-branch"

    def tearDown(self):
        self.tmp.cleanup()

    def script(self, name):
        r = sh("bash", str(ROOT / "scripts" / name), env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def remote_log(self):
        return sh("git", "--git-dir", str(self.bare), "log", "--format=%s", "data").stdout.split("\n")

    def test_first_run_creates_branch_and_later_runs_append(self):
        self.script("prepare_data_branch.sh")                      # branch does not exist yet
        Store(self.dir).append("probe", 1796119200.0, [{"n": 1}])
        self.script("push_data.sh")
        self.assertEqual(len([l for l in self.remote_log() if l]), 1)

        self.script("prepare_data_branch.sh")                      # branch exists now: clone it
        self.assertTrue((self.dir / "probe" / "2026-12-01.jsonl").exists())
        Store(self.dir).append("probe", 1796119200.0, [{"n": 2}])
        self.script("push_data.sh")
        self.assertEqual(len([l for l in self.remote_log() if l]), 2)

        self.script("prepare_data_branch.sh")
        rows = list(read_jsonl(self.dir, "probe"))
        self.assertEqual([r["n"] for r in rows], [1, 2])

    def test_push_with_nothing_new_is_a_no_op(self):
        self.script("prepare_data_branch.sh")
        Store(self.dir).append("probe", 1796119200.0, [{"n": 1}])
        self.script("push_data.sh")
        self.script("prepare_data_branch.sh")
        r = self.script("push_data.sh")
        self.assertIn("nothing to commit", r.stdout)
        self.assertEqual(len([l for l in self.remote_log() if l]), 1)

    def test_push_recovers_when_another_run_pushed_first(self):
        self.script("prepare_data_branch.sh")
        Store(self.dir).append("probe", 1796119200.0, [{"n": 1}])
        self.script("push_data.sh")

        self.script("prepare_data_branch.sh")                      # run A clones...
        other = Path(self.tmp.name) / "other"
        sh("git", "clone", "--quiet", "--branch", "data", f"file://{self.bare}", str(other))
        sh("git", "-C", str(other), "config", "user.email", "o@example.org")
        sh("git", "-C", str(other), "config", "user.name", "o")
        (other / "runs").mkdir()
        (other / "runs" / "2026-12-01.jsonl").write_text('{"other":true}\n')
        sh("git", "-C", str(other), "add", "-A")
        sh("git", "-C", str(other), "commit", "--quiet", "-m", "run B")
        sh("git", "-C", str(other), "push", "--quiet", "origin", "data")   # ...run B pushes first

        Store(self.dir).append("probe", 1796119200.0, [{"n": 2}])           # run A now pushes: rejected, then rebased
        self.script("push_data.sh")
        subjects = [l for l in self.remote_log() if l]
        self.assertEqual(len(subjects), 3)
        check = Path(self.tmp.name) / "check"
        sh("git", "clone", "--quiet", "--branch", "data", f"file://{self.bare}", str(check))
        self.assertTrue((check / "runs" / "2026-12-01.jsonl").exists())
        self.assertEqual([r["n"] for r in read_jsonl(check, "probe")], [1, 2])


if __name__ == "__main__":
    unittest.main()
