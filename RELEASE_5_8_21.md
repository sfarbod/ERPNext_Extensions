# erpnext_extensions v5.8.21 – Final Finance Book Reference Cleanup

## Overview

Release **5.8.21** completes the controlled Finance Book `مالی` reference cleanup for
remaining Asset DocTypes after **5.8.20** Finance Book Migration.

Application version: `erpnext_extensions.__version__ = "5.8.21"`.

**Installing this release does not mutate Production accounting.** Production
execution of cleanup APIs and any Finance Book master deletion require separately
approved rollouts.

## Features

- **Asset Usage Period Replan Log cleanup** — clears `finance_book` on child
  `Asset Usage Replan Log` audit rows (parent AUP has no `finance_book` field).
- **Asset Category Finance Book child-row cleanup** — clears `finance_books.finance_book`
  while preserving depreciation method / periods / frequency.
- **Asset Capitalization Finance Book cleanup** — clears header `finance_book` on
  Draft, Submitted, and Cancelled documents without cancel/recreate.
- **Unified final reference cleanup API** — inventories Category AFB + Asset
  Capitalization in one plan with hash validation, audit logs, and recovery.

Local validation (development.localhost): 61 AUP replan rows + 2 Category AFB +
9 Asset Capitalization cleared; operational Link scan → **0**; GL / JE / ADS /
asset values / Trial Balance unchanged. Finance Book master was **not** deleted.

See:

- `LOCAL_ASSET_USAGE_PERIOD_FINANCE_BOOK_CLEANUP_REPORT.md`
- `LOCAL_FINAL_FINANCE_BOOK_REFERENCE_CLEANUP_REPORT.md`

## API

### Asset Usage Period cleanup

Module: `erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup.api`

| Endpoint | Purpose |
|----------|---------|
| `dry_run` | Inventory replan-log rows; plan hash; no mutations |
| `execute` | Clear child `finance_book` only (`confirm=EXECUTE_AUP_FINANCE_BOOK_CLEANUP`) |
| `status` | Run progress / counts |
| `verify` | Remaining refs + protected amount/ADS fields |
| `recovery` | Guidance or restore (`confirm=RESTORE_AUP_FINANCE_BOOK`) |
| `capabilities` | API metadata |

Audit DocTypes: `AUP Finance Book Cleanup Run` / `AUP Finance Book Cleanup Log`.

### Final Finance Book reference cleanup

Module: `erpnext_extensions.iran_accounting.final_finance_book_reference_cleanup.api`

| Endpoint | Purpose |
|----------|---------|
| `dry_run` | Inventory Category AFB + Asset Capitalization; plan hash |
| `execute` | Clear FB refs only (`confirm=EXECUTE_FINAL_FINANCE_BOOK_CLEANUP`) |
| `status` | Run progress / counts |
| `verify` | Scope empty + protected fields |
| `recovery` | Guidance or restore (`confirm=RESTORE_FINAL_FINANCE_BOOK`) |
| `capabilities` | API metadata |

Audit DocTypes: `Final FB Cleanup Run` / `Final FB Cleanup Log`.

## Safety and Audit

- Privileged roles only (Administrator / System Manager / Accounts Manager)
- Confirm tokens + idempotency keys + deterministic plan hash
- Stale-plan rejection when inventory or protected fields change
- Before-images on cleanup logs; optional recovery restore of FB stamps only
- Restricted field mutation: only `finance_book` (no generic DocType/field API)
- Protected: AUP header, replan amounts/ADS links, Category depreciation params,
  Capitalization amounts/dates/target asset/docstatus, GL / JE / ADS / asset values
- Submitted AUP replan children: `db_set` (read_only audit stamp; parent submitted)
- Submitted/Cancelled Asset Capitalization: `db_set` (`allow_on_submit=0`; GL already
  empty FB)
- Draft Asset Capitalization: `save()` then `db_set` fallback if unrelated validate blocks
- Asset Category: parent `save()` after clearing child FB (not submittable)
- Does **not** delete AUP / Category / Capitalization / Assets / GL / RAL / FBM audits
- Does **not** delete Finance Book master

## Validation

On Local (`development.localhost`):

- Regression suite: **30/30 PASS** (includes prior 28 AUP+FFBC checks)
- Operational Finance Book Link references to `مالی`: **0**
- `check_if_doc_is_linked` / dynamic link: no blockers (master not deleted)
- No changes to GL, JE, asset values, depreciation schedules, or Trial Balance
- Prior FBM `capabilities` still works; `AUPFB-00002` remains Verified

## Production Deployment Notes

This release ships **APIs + schema only**. It does **not** automatically:

- Execute cleanup on Production
- Delete the Finance Book master
- Delete historical GL or RAL records
- Modify Production Asset or accounting documents on install

### Safe deployment sequence

1. Install `erpnext_extensions` **5.8.21**
2. Run `bench migrate` (creates AUPFB / FFBC audit DocTypes)
3. Call `capabilities` on both cleanup APIs
4. Run `dry_run` for AUP cleanup (if Production still has replan-log refs)
5. Review plan hash, counts, and dependencies
6. `execute` → `verify` with approved confirm token + idempotency key
7. Run `dry_run` for final (Category + Capitalization) cleanup
8. Review → `execute` → `verify`
9. Re-scan operational Link references and accounting integrity
10. Check Finance Book master deletion eligibility **separately**; delete only under
    explicit later authorization

Production execution remains a separate, explicitly authorized operation via the
existing web-service install path.
