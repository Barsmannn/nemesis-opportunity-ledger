import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
from ledger import Ledger, LedgerError, canonicalize

class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.ledger=Ledger(":memory:")

    def tearDown(self):
        self.ledger.close()

    def add(self, n=1, **overrides):
        row=dict(title=f"Fictional {n}",source="Demo",reference=f"id-{n}",
                 url=f"https://example.invalid/jobs/{n}")
        row.update(overrides)
        return self.ledger.add(**row)

    def test_url_canonicalization(self):
        url="HTTPS://EXAMPLE.INVALID:443/jobs?z=2&utm_term=fiction&a=1&a=0#top"
        self.assertEqual(canonicalize(url),"https://example.invalid/jobs?a=1&a=0&z=2")
        self.assertEqual(canonicalize("https://example.invalid"),"https://example.invalid/")
        self.assertNotEqual(canonicalize("https://example.invalid/a?job=1"),
                            canonicalize("https://example.invalid/a?job=2"))
        self.assertNotEqual(canonicalize("http://example.invalid/a"),
                            canonicalize("https://example.invalid/a"))
        self.assertEqual(canonicalize("http://[::1]:8080/a"),"http://[::1]:8080/a")

    def test_bad_urls_rejected(self):
        for url in ("", "javascript:alert(1)", "https://a:b@example.invalid", "https://example.invalid:NaN", "https:///a", "https://example.invalid/\nfoo"):
            with self.subTest(url=url), self.assertRaises(LedgerError):
                canonicalize(url)

    def test_duplicates_and_sources(self):
        first=self.add()
        self.assertEqual(self.add(url="https://EXAMPLE.INVALID/jobs/1?utm_source=x"),{"id":first["id"],"created":False})
        self.assertEqual(self.add(url="https://example.invalid/alias",source="DEMO"),{"id":first["id"],"created":False})
        self.assertTrue(self.add(2)["created"])
        self.assertEqual(self.ledger.report()["unique_opportunities"],2)

    def test_identity_conflict(self):
        self.add()
        self.add(2)
        with self.assertRaises(LedgerError):
            self.add(1,url="https://example.invalid/jobs/2")
        with self.assertRaises(LedgerError):
            self.add(5,url="https://example.invalid/jobs/1")

    def test_import_atomic(self):
        with self.assertRaises(LedgerError):
            self.ledger.import_rows([dict(title="a",source="demo",url="https://example.invalid/a"),{"title":"invalid"}])
        self.assertEqual(self.ledger.report()["unique_opportunities"],0)
        rows=json.loads((ROOT/"synthetic_demo.json").read_text())
        self.assertEqual(self.ledger.import_rows(rows),{"created":3,"duplicates":1})
        self.assertEqual(self.ledger.import_rows(rows),{"created":0,"duplicates":4})

    def test_no_unverified_count(self):
        n=self.add()["id"]
        self.ledger.status(n,"drafted")
        self.ledger.status(n,"submitted_unverified")
        self.assertEqual(self.ledger.report()["confirmed_submissions"],0)
        with self.assertRaises(LedgerError):
            self.ledger.status(n,"confirmed_submission")

    def test_confirmation_and_outcome(self):
        n=self.add()["id"]
        self.ledger.confirm(n,"receipt","fictional-ref-1")
        self.assertEqual(self.ledger.report()["confirmed_submissions"],1)
        self.assertFalse(self.ledger.confirm(n,"receipt","fictional-ref-1")["changed"])
        self.ledger.status(n,"rejected")
        self.assertEqual(self.ledger.report()["confirmed_submissions"],1)
        self.assertEqual([r["new_status"] for r in self.ledger.history(n)],
                         ["candidate","confirmed_submission","rejected"])

    def test_delivery_failure_invalidates_count(self):
        n=self.add()["id"]
        self.ledger.confirm(n,"receipt","fictional-ref-1")
        self.ledger.status(n,"failed_delivery")
        self.assertEqual(self.ledger.report()["confirmed_submissions"],0)
        with self.assertRaises(LedgerError):
            self.ledger.confirm(n,"receipt","fictional-ref-1")

    def test_proof_cannot_be_reused(self):
        a=self.add(1)["id"]
        b=self.add(2)["id"]
        self.ledger.confirm(a,"confirmation","fictional-ref")
        with self.assertRaises(LedgerError):
            self.ledger.confirm(b,"receipt","fictional-ref")
        self.assertEqual(self.ledger.report()["by_status"]["candidate"],1)

    def test_withdrawn_candidate_not_counted(self):
        n=self.add()["id"]
        self.ledger.status(n,"withdrawn")
        self.assertEqual(self.ledger.report()["confirmed_submissions"],0)

    def test_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Path(directory)/"test.sqlite"
            def cmd(*args):
                return subprocess.run([sys.executable,str(ROOT/"ledger.py"),"--db",str(db),*args],
                                      capture_output=True,text=True)
            result=cmd("import-json",str(ROOT/"synthetic_demo.json"))
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(result.stdout),{"created":3,"duplicates":1})
            self.assertEqual(cmd("status","1","submitted_unverified").returncode,0)
            self.assertEqual(cmd("confirm","1","--kind","receipt","--proof-ref","fictional-proof-1").returncode,0)
            self.assertEqual(cmd("status","2","submitted_unverified").returncode,0)
            summary=json.loads(cmd("report").stdout)
            self.assertEqual(summary["unique_opportunities"],3)
            self.assertEqual(summary["confirmed_submissions"],1)
            self.assertEqual(summary["by_status"]["submitted_unverified"],1)
            self.assertNotEqual(cmd("confirm","2","--kind","receipt","--proof-ref","fictional-proof-1").returncode,0)
            self.assertEqual(len(json.loads(cmd("history","1").stdout)),3)
            self.assertEqual(len(json.loads(cmd("list").stdout)),3)
            with sqlite3.connect(db) as check:
                self.assertEqual(check.execute("PRAGMA integrity_check").fetchone()[0],"ok")

if __name__=="__main__":
    unittest.main()
