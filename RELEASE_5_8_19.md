# erpnext_extensions v5.8.19 – PAM Recovery Hotfix

## Overview

Release **5.8.19** hotfixes Party Account Migration recovery after an orphaned
Production run (`PAM-00001`) caused by an Nginx 504 during synchronous execute
and a Migration Log **Data(140)** overflow on multi-line Journal Entry
`previous_source_value` values.

Application version: `erpnext_extensions.__version__ = "5.8.19"`.

**Installing this release does not change any historical accounting document**
and does not resume Production migration automatically.

## Root cause (Production PAM-00001)

1. **Orphaned run:** `execute()` ran synchronously in the HTTP worker. Nginx
   returned **504** (~120s) while the server continued. After RAL
   `l5a1cj7iim` eventually Completed (~3h), the migration worker never marked
   logs Reposted / advanced counters. Run stayed `Running` with stale
   `last_ral=l0q7011eh2`.
2. **Audit field length:** For Journal Entries, `_update_source_fields` returns
   `";".join(prev_vals)` into `previous_source_value`. That field was **Data**
   (VARCHAR 140). Multi-line JE parties (e.g. `SUP-01546`) exceeded 140
   characters → `_validate_length` → log insert failed → item logged as
   **Failed** even though source accounts were already updated.

## Added

- API `reconcile_ral(migration_id, ral_name, confirm=RECONCILE_COMPLETED_RAL)`
  - Reconciles an already-**Completed** RAL into Migration Logs as **Reposted**
  - Does **not** create or execute any new Repost Accounting Ledger
  - Validates plan batch match, source accounts, hashes, item success
  - Idempotent; preserves historical `error_message`
- Default **async** `execute(run_async=1)` via Frappe RQ `long` queue
- `status()` reports `pending_vouchers`, `unique_status_counts`, `background_job_id`

## Fixed

- `previous_source_value` / `updated_source_value` / `error_message` → **Text**
- New `reconciliation_note` Text field on Migration Log
- `background_job_id` on Migration Run
- Resume skips vouchers already **Reposted** / **Verified** (including
  reconcile_ral results); does **not** treat Source Updated as Reposted
- Cancelled mapping rows no longer block resume of an existing run
- Authoritative completed/failed counters derived from unique voucher logs

## Scope restrictions (unchanged)

- Supplier Party Account masters remain out of scope (`update_party_masters` forced off)
- Install / migrate does not run accounting migration

## Compatibility (locally tested lineage)

| App | Version |
|---|---|
| Frappe | 16.60.2 (Production) / 16.65.0 (local lineage) |
| ERPNext | 16.60.0 (Production) / 16.63.0 (local lineage) |
| erpnext_extensions | 5.8.18 → **5.8.19** |

## Production recovery

See `RECOVERY_RUNBOOK_PAM_00001.md` for the exact reconcile → resume → verify
sequence. Do not deploy or call Production APIs without authorization.
