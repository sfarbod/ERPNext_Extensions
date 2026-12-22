# erpnext_extensions 5.8.33 — Duplicate Asset Depreciation Schedule rows

## 1. Release overview

Version **5.8.33** prevents Asset Value Adjustment reschedules from appending a
second set of depreciation rows for dates that are already fully booked, and
stops the depreciation posting guard from attaching an already-used Journal
Entry to a second schedule row.

This document records development investigation, Development data cleanup, and
test validation. It does not deploy, tag, push, merge, or migrate production.

## 2. Root cause

On **2026-11-14**, submitted Asset Value Adjustments rebuilt depreciation
schedules through ERPNext `reschedule_depreciation`.

ERPNext **≤16.53** `DepreciationScheduleController.clear()` keeps every row that
already has a Journal Entry. When every row is booked, the loop never finds an
unposted row, so `first_non_depreciated_row_idx` stays **0**. `create()` then
starts again at row 0 and **appends** new rows for the same schedule dates,
with amounts rebuilt from the post-revaluation carrying value.

Evidence on Asset `1733` / `ACC-ADS-2026-17361`:

- All 8 child rows were created together at `2026-11-14 21:47:31` by AVA
  `ua7p62e6c9`.
- Rows 1–4 kept the original posted amounts and Journal Entries.
- Rows 5–8 repeated the same four dates with revalued amounts and **no**
  Journal Entry at creation.
- Rows 5–8 were later modified at `2026-11-15 00:21:02`. That timestamp matches
  the daily depreciation scheduler. `depr_posting_guard.resolve_existing_je_for_row`
  found the already submitted Depreciation Entry for Asset + date and linked
  the duplicate row to the same Journal Entry.

A local reproduction that forces the ≤16.53 fully booked index of 0 recreates
the exact Asset 1733 row set:

| idx | date | amount | Journal Entry |
|---|---|---:|---|
| 1–4 | 2026-04-20 … 2026-07-22 | 174098 / 174098 / 174098 / 168480 | ACC-JV-1405-168447 … 168450 |
| 5–8 | same dates | 748626.16 × 3 + 724476.92 | none at generation |

ERPNext **≥16.54** already sets `first_non_depreciated_row_idx = len(rows)` when
the schedule is fully booked. Current Development ERPNext is **16.64.0**, so
the append no longer reproduces on this bench unless the legacy index is forced.
`erpnext_extensions` still allow-lists ERPNext 16.51–16.53, so the compatibility
guard is required.

## 3. Detection rules

A repeated schedule date is not an error by itself. A row is deleted only when:

1. Two or more rows on the same submitted schedule reference the same
   **submitted** Journal Entry, exactly one of those rows matches the posted
   depreciation debit for that Asset, and the other row amounts do not match; or
2. An unposted row shares a date with a posted row whose amount matches its
   submitted Journal Entry, and the unposted amount does not match that posted
   depreciation.

Rows that share a date but each have their own matching submitted Journal Entry
are kept. Ambiguous cases are left for Finance review.

## 4. Development audit (dry run, restored Production backup)

Site: `development.localhost`

| Metric | Count |
|---|---:|
| Submitted Assets scanned | 4,014 |
| Submitted Depreciation Schedules scanned | 3,114 |
| Schedule rows scanned | 163,335 |
| Assets / schedules with repeated dates | 40 / 40 |
| Confirmed invalid duplicate rows | 88 |
| Valid candidate rows kept | 88 |
| Manual review | 0 |
| Rows linked to submitted Journal Entries | 26,347 |
| Rows linked to cancelled or draft Journal Entries | 0 |

All 40 affected schedules were created by Asset Value Adjustment on 2026-11-14.

## 5. Development cleanup

Cleanup used the Frappe Document API (`Asset Depreciation Schedule.save` with
`ignore_validate_update_after_submit`). No SQL DELETE/UPDATE was used. Submitted
Journal Entries were not cancelled, amended, or deleted.

- Schedules changed: **40**
- Child rows deleted: **88**
- Asset `1733` retained rows 1–4 only; rows 5–8 (`uaeuur6c86`, `uaeaik05jc`,
  `uaei3g9nvc`, `uaei06mfbu`) were removed.

Post-cleanup verification:

- Confirmed invalid duplicate rows remaining: **0**
- Repeated-date schedules remaining: **0**
- GL debit/credit totals unchanged
- Submitted Journal Entry count unchanged
- Asset 1733 status, VAD, purchase amount, and opening accumulated depreciation unchanged
- Linked Journal Entries and their GL lines unchanged
- Every retained Asset 1733 row amount matches its Journal Entry debit

## 6. Implementation

- `ads_fully_booked_guard.py` wraps Core `clear()`. If every remaining row has a
  Journal Entry, `first_non_depreciated_row_idx` is set to the kept row count.
  On ERPNext ≥16.54 this is a no-op.
- The guard is installed from request/job bootstrap and `after_migrate`.
- `depr_posting_guard.resolve_existing_je_for_row` no longer links a Journal
  Entry that another row on the same schedule already references.
- `je_link` returns immediately when the submitted Depreciation Entry is
  already linked on the schedule, including the amount-match path and the
  date-unique fallback.
- `ads_duplicate_rows.py` implements the dry-run audit and Document API cleanup.
- Test fixture `replan_fixtures.py` no longer inserts the first company into
  an unrestricted Fiscal Year. Doing so would restrict that year to the test
  company and block restored site companies.

No ERPNext Core file was edited. No uniqueness constraint was added on schedule
date.

## 7. Tests

```text
bench --site development.localhost run-tests \
  --module erpnext_extensions.asset_usage_depreciation.tests.test_ads_duplicate_rows_v5833 \
  --skip-before-tests
```

**14/14 passed.** Coverage includes initial generation, repeated generation,
fully booked AVA, legacy 1733 append reproduction, guard blocking that append,
repeated AVA/reschedule, distinct same-date Journal Entries, cancelled and
submitted Journal Entries, multiple Finance Books, posting-guard refusal to
reuse a Journal Entry, and `je_link` refusal to attach a Journal Entry already
used on the schedule.

Related regression suites on `development.localhost` after the restored
Production backup:

| Suite | Ran | Passed | Failed | Errors | Skipped |
|---|---:|---:|---:|---:|---:|
| `test_ads_duplicate_rows_v5833` | 14 | 14 | 0 | 0 | 0 |
| `test_depr_posting_guard_v5817` signature, isolated | 7 | 7 | 0 | 0 | 0 |
| `test_depr_posting_guard_v5817` live posting, isolated | 2 | 2 | 0 | 0 | 0 |
| `test_ads_amount_normalize` | 6 | 6 | 0 | 0 | 0 |
| `test_accounting_amounts` | 5 | 5 | 0 | 0 | 0 |
| `test_ava_life_final_reval_v5740` | 16 | 14 | 1 | 0 | 1 |
| `test_asset_value_adjustment_non_depreciating_v5740` | 8 | 8 | 0 | 0 | 0 |
| `test_scrap_restore_vad_v5553` | 9 | 1 | 0 | 8 | 0 |
| `test_scrap_restore_hardening_v5553` | 9 | 7 | 0 | 2 | 0 |
| `test_scrap_restore_rpc_boundary` | 5 | 5 | 0 | 0 | 0 |
| `test_scrap_sub_precision_vad_v5746` | 9 | 9 | 0 | 0 | 0 |
| `test_disposal_revalued_gross_v5746` | 6 | 5 | 1 | 0 | 0 |

`bench run-tests` for `test_depr_posting_guard_v5817` did not start: Frappe
test-record bootstrap failed with duplicate `UOM Conversion Factor`
`MAT-UOM-CNV-00237`. The same 9 posting-guard tests passed when executed
without that bootstrap.

Remaining failures are restored-site canaries, not the duplicate-row fix:

- Asset `3997` is Cancelled, so the canary found no Active schedule.
- Asset `3455` has status Scrapped but `journal_entry_for_scrap` is empty, so
  Core restore refuses it.
- Asset `2061` was restored by the scrap-restore canary from Scrapped to Fully
  Depreciated; the later disposal canary expected status Submitted.

## 8. Compatibility

The guard is compatible with ERPNext 16.51–16.53 (legacy fully booked index)
and 16.54+ (already fixed in Core). Persian Calendar ADS inherits Core `clear()`
and therefore receives the same protection.

## 9. Deployment

1. Deploy `erpnext_extensions` 5.8.33.
2. Run `bench --site <site> migrate` so bootstrap/`after_migrate` install the guard.
3. Re-audit live Production through the authorized Web Service before any data
   correction. Do not reuse Development child-row names.
4. Delete only rows reconfirmed by the Production dry run, through a supported
   document update path.

## 10. Production status for this release work

Phase 1 of this release work did not access Production. Push, server update,
and Production audit wait for explicit user confirmation that v5.8.33 is
installed. Production correction remains a later Web Service dry-run against
live data; Development child-row names must not be reused.
