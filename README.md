# Nemesis Opportunity Ledger

An offline Python CLI for tracking job applications, independent projects or other opportunities. It prevents duplicate candidate records from inflating application totals, separates unverified submissions from receipt-backed ones, and preserves status history.

This is a standalone local utility, not the private Nemesis application. It does not scrape websites, sign in, send applications, collect credentials, or validate receipts against external services. Demo data is fictional.

## Requirements

Python 3.9+ and its standard library (SQLite). No packages, server, API key, or network access needed.

## Quick start

Run the following commands from the repository root. Start with a new database file.

```sh
python3 ledger.py --db demo.sqlite import-json synthetic_demo.json
python3 ledger.py --db demo.sqlite status 1 drafted
python3 ledger.py --db demo.sqlite status 1 submitted_unverified
python3 ledger.py --db demo.sqlite confirm 1 --kind confirmation --proof-ref fictional-receipt-001
python3 ledger.py --db demo.sqlite status 2 submitted_unverified
python3 ledger.py --db demo.sqlite report
```

Expected result: 3 unique opportunities, 1 receipt-backed submission, and 1 unverified submission. The supplied fourth input is a duplicate. The receipt identifier is synthetic and demonstrates the recording workflow only.

Use `list` to see candidate IDs and `history ID` to audit status changes. Add a real opportunity manually:

```sh
python3 ledger.py --db personal.sqlite add --title "Example workshop" --source example --reference workshop-2026 --url https://example.invalid/workshops/2026
```

## Identity and status rules

- URLs normalize host/scheme case, default ports, fragments, known marketing tracking parameters and unique query key order. Query values, duplicate parameter order, path, nondefault port and HTTP/HTTPS distinction are retained.
- A second identical canonical URL or identical source/reference pair resolves to the existing record. Contradictory identities raise an error. Source identifiers are case-insensitive; references are exact. URLs differing by trailing slashes, redirects or unrecognized tracking parameters may need manual review.
- `import-json` accepts an array with `title`, `source`, `url`, and optional `reference`. Any invalid entry rolls back the entire new import.
- Candidates, drafts and unverified submissions never count as confirmed submissions. Confirmation requires one unique reference to evidence that the operator has checked independently.
- An accepted, rejected or withdrawn opportunity remains countable if it has confirmed evidence of a prior submission. A delivery failure invalidates the confirmed count. Invalid state transitions are refused; terminal states cannot be reopened in this early release.
- Confirmation records a human assertion and opaque evidence locator. It does not prove that the referenced evidence exists or validate it externally.
- This database is deliberately local and unencrypted. Store only non-sensitive titles, canonical public application URLs, and opaque receipt IDs. Never store email content, personal records, passwords, tokens, proprietary customer details, or authenticated links. Do not publish the database.

## Tests

```sh
python3 -m unittest -v test_ledger
```

The test suite exercises normalization, duplicate resolution, atomic imports, proof uniqueness, state transitions, history and the real CLI. The demo is not production usage evidence.

## License

MIT. See LICENSE.
