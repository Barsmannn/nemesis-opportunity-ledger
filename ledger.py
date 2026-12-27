#!/usr/bin/env python3
"""Local opportunity ledger. It records actions, and never submits applications."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

STATUSES = (
    "candidate", "drafted", "submitted_unverified", "confirmed_submission",
    "accepted", "rejected", "failed_delivery", "withdrawn",
)
# Confirmation records historical submission. Delivery failures invalidate it;
# accepted/rejected/withdrawn are outcomes that don't erase a valid submission.
COUNTABLE = ("confirmed_submission", "accepted", "rejected", "withdrawn")
TRACKING_KEYS = {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid"}
PROOF_KINDS = ("confirmation", "receipt")
SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL CHECK(length(title)>0),
    source TEXT COLLATE NOCASE NOT NULL CHECK(length(source)>0),
    reference TEXT NOT NULL DEFAULT '',
    canonical_url TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'candidate'
        CHECK(status IN ('candidate','drafted','submitted_unverified','confirmed_submission',
                         'accepted','rejected','failed_delivery','withdrawn')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS source_reference
ON opportunities(source, reference) WHERE reference <> '';
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY,
    opportunity_id INTEGER NOT NULL UNIQUE REFERENCES opportunities(id),
    kind TEXT NOT NULL CHECK(kind IN ('confirmation','receipt')),
    proof_ref TEXT NOT NULL UNIQUE CHECK(length(proof_ref)>0),
    recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY,
    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
    old_status TEXT,
    new_status TEXT NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
"""
TRANSITIONS = {
    "candidate": {"drafted", "submitted_unverified", "withdrawn"},
    "drafted": {"submitted_unverified", "withdrawn"},
    "submitted_unverified": {"failed_delivery", "withdrawn"},
    "confirmed_submission": {"accepted", "rejected", "failed_delivery", "withdrawn"},
    "accepted": set(),
    "rejected": set(),
    "failed_delivery": set(),
    "withdrawn": set(),
}

class LedgerError(ValueError):
    pass

def clean(value: object, name: str, limit: int = 300) -> str:
    if not isinstance(value, str):
        raise LedgerError(f"{name} must be text")
    value = value.strip()
    if not value or len(value) > limit or any(ord(c) < 32 for c in value):
        raise LedgerError(f"{name} must be nonempty text of at most {limit} characters; no control characters")
    return value

def canonicalize(url: str) -> str:
    """Normalize HTTP(S) identities and strip only established tracking parameters."""
    url = clean(url, "url", 4000)
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise LedgerError("url must use http or https and include a host")
        if parsed.username is not None or parsed.password is not None:
            raise LedgerError("URLs with embedded credentials are not allowed")
        host = parsed.hostname.lower()
        port = parsed.port
        if ":" in host:
            host = f"[{host}]"
        scheme = parsed.scheme.lower()
        netloc = host
        if port is not None and (scheme, port) not in {("http", 80), ("https", 443)}:
            netloc += f":{port}"
        # Preserve order of duplicate parameters, while normalizing unique-key order.
        pairs = [(k,v) for k,v in parse_qsl(parsed.query, keep_blank_values=True)
                 if not k.lower().startswith("utm_") and k.lower() not in TRACKING_KEYS]
        pairs.sort(key=lambda kv: kv[0])
        return urlunsplit((scheme, netloc, parsed.path or "/", urlencode(pairs), ""))
    except ValueError as exc:
        if isinstance(exc, LedgerError):
            raise
        raise LedgerError(f"invalid url: {exc}") from exc

class Ledger:
    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def _status(self, opp_id: int) -> str:
        row = self.db.execute("SELECT status FROM opportunities WHERE id=?", (opp_id,)).fetchone()
        if row is None:
            raise LedgerError(f"unknown opportunity {opp_id}")
        return row["status"]

    def _set_status(self, opp_id: int, old: str, new: str):
        self.db.execute("UPDATE opportunities SET status=?, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?", (new, opp_id))
        self.db.execute("INSERT INTO history(opportunity_id, old_status, new_status) VALUES (?,?,?)", (opp_id,old,new))

    def _add(self, *, title: str, source: str, url: str, reference: str = "") -> dict:
        title, source, url = clean(title,"title"), clean(source,"source").lower(), canonicalize(url)
        if not isinstance(reference, str):
            raise LedgerError("reference must be text")
        reference = clean(reference, "reference") if reference.strip() else ""
        by_url = self.db.execute("SELECT id,source,reference FROM opportunities WHERE canonical_url=?", (url,)).fetchone()
        by_ref = (self.db.execute("SELECT id FROM opportunities WHERE source=? AND reference=?", (source,reference)).fetchone() if reference else None)
        if by_url and by_ref and by_url["id"] != by_ref["id"]:
            raise LedgerError("identity conflict: URL and source/reference belong to different opportunities; review manually")
        if by_url and reference and by_url["source"] == source and by_url["reference"] and by_url["reference"] != reference:
            raise LedgerError("identity conflict: same URL has a different reference from this source")
        existing = by_url or by_ref
        if existing:
            return {"id": existing["id"], "created": False}
        cur = self.db.execute("INSERT INTO opportunities(title,source,reference,canonical_url) VALUES (?,?,?,?)", (title,source,reference,url))
        opp_id = cur.lastrowid
        self.db.execute("INSERT INTO history(opportunity_id,new_status) VALUES (?, 'candidate')", (opp_id,))
        return {"id": opp_id, "created": True}

    def add(self, **row):
        with self.db:
            return self._add(**row)

    def import_rows(self, rows: list[dict]) -> dict:
        if not isinstance(rows, list):
            raise LedgerError("input must be a JSON array")
        added = duplicate = 0
        with self.db:
            for number, row in enumerate(rows, 1):
                if not isinstance(row, dict) or set(row) - {"title","source","url","reference"} or not {"title","source","url"} <= set(row):
                    raise LedgerError(f"row {number}: expected title, source, url and optional reference")
                result = self._add(**row)
                added += int(result["created"])
                duplicate += int(not result["created"])
        return {"created": added, "duplicates": duplicate}

    def status(self, opp_id: int, new: str):
        with self.db:
            old = self._status(opp_id)
            if old == new:
                return {"id": opp_id, "status": old, "changed": False}
            if new not in TRANSITIONS[old]:
                raise LedgerError(f"cannot change {old} to {new}; use confirm for proof-backed submissions")
            self._set_status(opp_id,old,new)
        return {"id": opp_id, "status": new, "changed": True}

    def confirm(self, opp_id: int, kind: str, proof_ref: str):
        """Record an operator's independent, previously checked submission receipt."""
        if kind not in PROOF_KINDS:
            raise LedgerError("proof kind must be confirmation or receipt")
        proof_ref = clean(proof_ref, "proof_ref")
        with self.db:
            old = self._status(opp_id)
            existing = self.db.execute("SELECT kind,proof_ref FROM receipts WHERE opportunity_id=?", (opp_id,)).fetchone()
            if existing:
                if existing["kind"] == kind and existing["proof_ref"] == proof_ref and old in COUNTABLE:
                    return {"id": opp_id, "status": old, "changed": False}
                raise LedgerError("a different proof is already recorded, or this submission is no longer countable")
            if old not in {"candidate","drafted","submitted_unverified"}:
                raise LedgerError(f"cannot confirm opportunity in state {old}")
            if self.db.execute("SELECT 1 FROM receipts WHERE proof_ref=?", (proof_ref,)).fetchone():
                raise LedgerError("proof reference belongs to another opportunity")
            self.db.execute("INSERT INTO receipts(opportunity_id,kind,proof_ref) VALUES (?,?,?)", (opp_id,kind,proof_ref))
            self._set_status(opp_id,old,"confirmed_submission")
        return {"id": opp_id, "status": "confirmed_submission", "changed": True}

    def list(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("""SELECT o.id,o.title,o.source,o.reference,o.canonical_url,o.status,
            r.kind AS proof_kind,r.proof_ref FROM opportunities o LEFT JOIN receipts r ON r.opportunity_id=o.id ORDER BY o.id""")]

    def report(self) -> dict:
        states = dict.fromkeys(STATUSES,0)
        for r in self.db.execute("SELECT status,COUNT(*) AS n FROM opportunities GROUP BY status"):
            states[r["status"]] = r["n"]
        placeholders = ",".join("?" for _ in COUNTABLE)
        total = self.db.execute(f"""SELECT COUNT(*) FROM opportunities AS o JOIN receipts AS r ON o.id=r.opportunity_id
            WHERE o.status IN ({placeholders})""", COUNTABLE).fetchone()[0]
        return {"unique_opportunities": sum(states.values()), "confirmed_submissions": total, "by_status": states}

    def history(self, opp_id: int) -> list[dict]:
        self._status(opp_id)
        return [dict(r) for r in self.db.execute("SELECT old_status,new_status,recorded_at FROM history WHERE opportunity_id=? ORDER BY id", (opp_id,))]

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="opportunities.sqlite", help="SQLite database path (default: opportunities.sqlite)")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="add one opportunity")
    for name in ("title","source","url"):
        add.add_argument("--"+name, required=True)
    add.add_argument("--reference",default="")
    import_cmd = sub.add_parser("import-json", help="import candidates from a JSON file atomically")
    import_cmd.add_argument("file")
    status = sub.add_parser("status", help="record a status; cannot assert confirmation directly")
    status.add_argument("id",type=int)
    status.add_argument("new",choices=tuple(s for s in STATUSES if s!="confirmed_submission"))
    confirm = sub.add_parser("confirm", help="record an independently checked proof reference")
    confirm.add_argument("id",type=int)
    confirm.add_argument("--kind",choices=PROOF_KINDS,required=True)
    confirm.add_argument("--proof-ref",required=True, help="opaque local identifier, not a token or sensitive receipt contents")
    sub.add_parser("list", help="output all opportunity records as JSON")
    sub.add_parser("report", help="count distinct, confirmed and unverified submissions")
    history = sub.add_parser("history", help="show status change history for an opportunity")
    history.add_argument("id",type=int)
    args = parser.parse_args(argv)
    ledger = None
    try:
        ledger = Ledger(args.db)
        if args.command=="add":
            data=ledger.add(title=args.title,source=args.source,url=args.url,reference=args.reference)
        elif args.command=="import-json":
            data=ledger.import_rows(json.loads(Path(args.file).read_text(encoding="utf-8")))
        elif args.command=="status":
            data=ledger.status(args.id,args.new)
        elif args.command=="confirm":
            data=ledger.confirm(args.id,args.kind,args.proof_ref)
        elif args.command=="list":
            data=ledger.list()
        elif args.command=="history":
            data=ledger.history(args.id)
        else:
            data=ledger.report()
        print(json.dumps(data,indent=2,ensure_ascii=False))
        return 0
    except (LedgerError,sqlite3.Error,OSError,TypeError,json.JSONDecodeError) as exc:
        print(f"error: {exc}",file=sys.stderr)
        return 1
    finally:
        if ledger is not None:
            ledger.close()

if __name__=="__main__":
    raise SystemExit(main())
