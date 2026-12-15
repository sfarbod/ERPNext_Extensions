# erpnext_extensions v5.8.20 – Finance Book Migration (Fixed Assets)

## Overview

Release **5.8.20** adds a controlled **Finance Book Migration** web service to remove
Finance Book `مالی` from fixed-asset accounting configuration and historical Journal
Entry / Depreciation Entry documents, regenerating GL via **Repost Accounting Ledger**.

Application version: `erpnext_extensions.__version__ = "5.8.20"`.

**Installing this release does not mutate Production accounting.** Production
execution requires a separately approved rollout using the new API.

## Problem

Company `اسپاد فارمد دارو` had Fixed Asset depreciation and revaluation Journal
Entries posted with `finance_book = مالی`. With `Company.default_finance_book`
empty, Account Explorer’s Finance Book filter only includes empty/NULL GL rows,
so those movements were invisible in AE (see `ACCOUNT_EXPLORER_V5820_ROOT_CAUSE_REPORT.md`).

## Solution

Module: `erpnext_extensions/iran_accounting/finance_book_migration/`

Mirrors Party Account Migration patterns:

| Endpoint | Purpose |
|----------|---------|
| `dry_run` | Inventory + plan (no mutations) |
| `execute` | Clear FB on AFB/ADS/AVA + JE, then RAL batches |
| `status` | Run progress |
| `verify` | Independent SQL / document checks |
| `recovery` | Guidance (no automatic rollback) |
| `capabilities` | API metadata |

Lifecycle (supported, amount-preserving):

1. `db_set` `Asset Finance Book` / `Asset Depreciation Schedule` / `Asset Value Adjustment` `.finance_book` → empty  
2. `db_set` `Journal Entry.finance_book` → empty  
3. `Repost Accounting Ledger` for submitted JEs (max 50/batch) — regenerates active GL without `مالی`

## Safety

- Privileged roles only (Administrator / System Manager / Accounts Manager)
- Confirm tokens: `EXECUTE_FINANCE_BOOK_MIGRATION` / `EXECUTE_FINANCE_BOOK_CONFIG_ONLY`
- Requires prior `plan_hash` from dry_run; idempotency key; company + source FB scope
- Default `run_async=1` (RQ `long` queue)
- No direct `GL Entry` updates
- Target Finance Book must be empty
- Finance Book master is **not** deleted by this release

## Development validation

On `development.localhost` (restored Production backup): cleared **175** JEs,
**109** AFB, **110** ADS, **1** AVA; active GL on `مالی` → **0**; sample vouchers
`ACC-JV-1405-182340` / `ACC-JV-1405-147807` amounts preserved and visible in AE.

See `FINANCE_BOOK_MIGRATION_V5820_REPORT.md`.
