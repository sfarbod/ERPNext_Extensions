# erpnext_extensions v5.8.18 – Party Account Migration

## Overview

Release **5.8.18** adds a production-ready **Party Account Migration** Web Service
for correcting historical submitted accounting documents and regenerating their
ledgers through ERPNext **Repost Accounting Ledger**.

Application version: `erpnext_extensions.__version__ = "5.8.18"`.

**Installing this release does not change any historical accounting document.**
Accounting migration runs only through an authenticated API call after an
explicit dry-run and confirmation token.

## Added

- Dedicated module: `erpnext_extensions.iran_accounting.party_account_migration`
- Whitelisted APIs:
  - `dry_run` — read-only mapping validation
  - `execute` — controlled source update + RAL (requires confirm + idempotency key)
  - `status` — progress / resume visibility
  - `verify` — GL / PLE / Trial Balance checks
  - `rollback` — reverse document mapping + RAL (document scope only)
  - `capabilities` — version and scope metadata
- DocTypes:
  - `Party Account Migration Run`
  - `Party Account Migration Log`
- Automated standalone validation tests

## Accounting Features

| DocType | Field corrected |
|---|---|
| Purchase Invoice | `credit_to` |
| Payment Entry | `paid_to` (party payable side for Pay) |
| Journal Entry Account | `account` (matched party + old account lines) |

- GL regeneration exclusively via **Repost Accounting Ledger**
- Payment Ledger regeneration via the same RAL / `make_gl_entries` path
- Max **50** unique vouchers per RAL document
- Multi-line / multi-party Journal Entry handling (one RAL entry per voucher)
- Idempotent execution and safe resume after interruption
- Foreground RAL completion for deterministic operator feedback

## Safety and Audit

- Dry-run before execution (no mutations)
- Explicit confirmation: `EXECUTE_PARTY_ACCOUNT_MIGRATION`
- Rollback confirmation: `ROLLBACK_PARTY_ACCOUNT_MIGRATION`
- Token-authenticated Frappe REST (`Authorization: token <key>:<secret>`)
- Privileged roles only: Administrator / System Manager / Accounts Manager
- Concurrent lock per idempotency key
- Per-voucher Migration Log (before/after source values, RAL refs, errors)
- Verify: mapped GL/PLE, outstanding, Trial Balance

## Scope Restrictions

**Included**

- Historical PI / PE / JE source account correction
- GL + PLE regeneration through RAL
- Iran accounting RAL post-repost pipeline (unchanged; not bypassed)

**Excluded**

- Supplier Party Account **master** default updates (`update_party_masters` forced off)
- Company-wide chart or unrelated voucher rewrites
- Direct SQL updates to `tabGL Entry` / `tabPayment Ledger Entry`
- Automatic migration on install / migrate / after_migrate

## Local Validation Summary (development.localhost)

| Item | Result |
|---|---|
| Mapping rows | 1,067 VALID |
| Unique vouchers | 1,059 |
| RAL batches | 22 |
| Full run | `PAM-00004` Completed — 1059 / 0 failed |
| Verify | 1067 / 0; Trial Balance balanced |
| Pilot + rollback | Proven on document scope |

Reference figures only — Production must re-dry-run against live data.

### Incidental note (local only)

An earlier local execution updated 47 Supplier Party Account rows before masters
were removed from scope. Those rows were **not reversed**. They are **not** part
of this release’s acceptance or Production procedure.

## Compatibility (locally tested)

| App | Version |
|---|---|
| Frappe | 16.65.0 |
| ERPNext | 16.63.0 |
| HRMS | 16.60.3 |
| erpnext_extensions | 5.8.17 → **5.8.18** |
| Persian Calendar | 2.1.5 |

These are locally tested versions, not an unconditional guarantee for every
ERPNext 16 site.

## Tests

Environment: restored Production-shaped `development.localhost`.

- Standalone runner:
  `erpnext_extensions/iran_accounting/party_account_migration/tests/run_standalone_tests.py`
- `bench run-tests` + `FrappeTestCase` may fail on this site due to unrelated
  ERPNext UOM Conversion Factor bootstrap conflicts — environmental limitation.

## Changed Files

- `erpnext_extensions/__init__.py` — version → 5.8.18
- `erpnext_extensions/iran_accounting/party_account_migration/**`
- `erpnext_extensions/erpnext_extensions/doctype/party_account_migration_run/**`
- `erpnext_extensions/erpnext_extensions/doctype/party_account_migration_log/**`
- `RELEASE_5_8_18.md`

## Production Installation (application only)

```bash
# 1) Pre-install backup
bench --site <production-site> backup

# 2) Update erpnext_extensions to develop tip containing 5.8.18
cd apps/erpnext_extensions
git fetch origin
git checkout develop
git pull --ff-only origin develop
# confirm version
python -c "from erpnext_extensions import __version__; print(__version__)"  # expect 5.8.18

# 3) Migrate metadata (DocTypes) — does NOT run accounting migration
cd ../..
bench --site <production-site> migrate
bench --site <production-site> clear-cache
# restart web/workers if required by your deploy process
```

Verify:

```bash
bench --site <production-site> list-apps | grep erpnext_extensions
bench --site <production-site> execute erpnext_extensions.iran_accounting.party_account_migration.api.capabilities
```

## Production Accounting Migration Workflow (separate)

### A. Capabilities

`POST /api/method/erpnext_extensions.iran_accounting.party_account_migration.api.capabilities`

### B. Dry-run (read-only)

Place approved `changeaccount.xlsx` on the site (e.g. `private/changeaccount.xlsx`)
or pass `mapping_json`.

```http
POST /api/method/erpnext_extensions.iran_accounting.party_account_migration.api.dry_run
Authorization: token <API_KEY>:<API_SECRET>
Content-Type: application/json

{"excel_path": "private/changeaccount.xlsx", "persist": 1}
```

Stop on any hard gap. Compare totals to investigation references (1067 / 1059 / 22)
but **trust Production dry-run numbers**.

### C. Explicit approval

Require written approval plus:

- Successful dry-run
- Approved `plan_hash` / `mapping_hash`
- `confirm = EXECUTE_PARTY_ACCOUNT_MIGRATION`
- Unique `idempotency_key`

### D. Execute

```http
POST /api/method/erpnext_extensions.iran_accounting.party_account_migration.api.execute
Authorization: token <API_KEY>:<API_SECRET>
Content-Type: application/json

{
  "confirm": "EXECUTE_PARTY_ACCOUNT_MIGRATION",
  "idempotency_key": "prod-2026-....",
  "plan_hash": "<from dry_run>",
  "migration_id": "<from dry_run>",
  "excel_path": "private/changeaccount.xlsx",
  "update_party_masters": 0
}
```

### E. Monitor & verify

```http
POST .../api.status  {"migration_id": "PAM-...."}
POST .../api.verify  {"migration_id": "PAM-....", "excel_path": "private/changeaccount.xlsx"}
```

### Rollback (document scope only)

```http
POST .../api.rollback
{"confirm": "ROLLBACK_PARTY_ACCOUNT_MIGRATION", "migration_id": "PAM-...."}
```

Ultimate recovery: pre-migration database backup. Never manual GL/PLE SQL patches.

## Known Limitations

1. Production dry-run may differ from local investigation if live data changed.
2. RAL retains cancelled GL rows (standard ERPNext behavior).
3. Scheduler-inactive sites rely on this release’s in-process RAL execution path.
4. FrappeTestCase suite may not run cleanly on restored Production DBs.

## Release Policy Note

Push / tag only when explicitly authorized. Installation ≠ accounting execution.
