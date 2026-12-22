# erpnext_extensions 5.8.34 — Asset Depreciation Schedule integrity and whole-IRR reconciliation

## 1. Release overview

Version **5.8.34** permanently separates and corrects two Asset Depreciation
Schedule integrity defects:

1. Confirmed invalid duplicate child rows on submitted schedules.
2. Unique posted schedule rows whose IRR amount differs from the submitted
   Journal Entry by a fractional amount.

Submitted Journal Entries, GL entries, Asset Value Adjustments, and historical
accounting amounts are not changed. Unique posted rows are never deleted to
resolve a fractional difference.

This document records development investigation, Development correction, and
test validation. It does not deploy, tag, push, merge, or migrate production.

## 2. Root causes

### 2.1 Duplicate schedule rows

On ERPNext **≤16.53**, fully booked depreciation schedule regeneration could
restart at row zero. Legacy `DepreciationScheduleController.clear()` retained
booked rows but did not advance `first_non_depreciated_row_idx`.

Asset Value Adjustment processing could then append another set of schedule
rows for the same dates. A later depreciation posting process could link an
already submitted Journal Entry to the duplicate row.

Version **5.8.33** prevention remains in place and is still correct:

- `ads_fully_booked_guard.py` sets the fully booked index to the kept row count.
- `depr_posting_guard.resolve_existing_je_for_row` refuses to attach a Journal
  Entry that another row on the same schedule already references.
- `je_link` returns immediately when the submitted Depreciation Entry is
  already linked on the schedule.

Development ERPNext **16.64.0** already sets the fully booked index natively.
The v5.8.33 guard remains required because this app still allow-lists older
ERPNext versions. The 14 v5.8.33 duplicate-prevention tests still pass.

### 2.2 Fractional IRR schedule amounts

The fractional defect is not cosmetic. ERPNext Core and Persian Calendar
calculate daily-prorata depreciation at Asset currency precision **2**, then
store that fractional amount on the schedule. Iran Accounting later posts the
Journal Entry at IRR precision **0** using Decimal `ROUND_HALF_UP`. The
submitted schedule row was never rewritten to the posted whole-IRR amount.

The exact calculation for Asset `1207` / `ACC-ADS-2026-09824` is:

- Existing asset opening accumulated depreciation: `56,175,344`
- Remaining depreciable value at original generation: `31,824,656`
- Daily prorata using total days: `total_pending_days = 761`
- Daily amount: `31,824,656 / 761 = 41,819.521681997...`
- 31-day installment: `(31,824,656 / 761) * 31 = 1,296,405.17214...`
- ERPNext/Persian `flt(..., Asset precision 2)` stores **`1,296,405.17`**
- Iran Accounting whole-IRR posting stores **`1,296,405.00`**

The same path produces:

| Period days | Core/Persian amount | Posted Journal Entry |
|---:|---:|---:|
| 31 | 1,296,405.17 | 1,296,405 |
| 30 | 1,254,585.65 | 1,254,586 |
| 29 | 1,212,766.13 | 1,212,766 |

Answers to the required investigation questions:

1. Fractional amounts are introduced during schedule generation, at
   `flt(daily_depr_amount * days, Asset precision 2)`.
2. The fractional values originate from ERPNext Core / Persian Calendar
   generation. Custom Iran Accounting later rounds the Journal Entry.
3. The same whole-IRR policy was **not** applied consistently to posted
   schedule amounts. Journal Entries were whole; historical schedule rows
   remained fractional. Newly generated IRR schedules were already normalized
   on submit by this app, but submitted historical schedules could not be
   rewritten through the standard Document API.
4. Rounding to Asset precision 2 occurs per installment during generation.
   Accumulated depreciation is the running sum of those fractional
   installments. Whole-IRR rounding happens later, only on the Journal Entry.
5. The discrepancy is caused by rounding each installment independently at
   precision 2, then posting a different precision-0 Journal Entry. Later
   rows inherit the fractional accumulated total.
6. Daily-prorata Straight Line and other methods that keep Asset precision 2
   can produce the same class of mismatch. Finance Books are scheduled
   independently and are classified independently.
7. AVA schedule regeneration previously preserved posted fractional amounts
   and could reintroduce fractional unposted amounts before normalization.
   v5.8.34 now aligns posted rows to the submitted Journal Entry and
   normalizes the unposted tail.
8. Subsequent rows are affected because accumulated depreciation was the
   running sum of fractional installments, for example Asset 1207 row 1
   accumulated `57,471,749.17`.

## 3. Whole-IRR rounding policy

For IRR companies:

- Currency precision is zero.
- Depreciation Journal Entry amounts must be whole IRR.
- A submitted schedule row linked to a posted Journal Entry must equal the
  actual posted depreciation debit.
- Comparisons use Decimal arithmetic and `to_depr_amount` /
  `round_currency(..., 0)` (`ROUND_HALF_UP`). Floating-point equality is not
  used.

Generation and regeneration policy:

1. Round installments `1..N-1` independently with Decimal `ROUND_HALF_UP`.
2. Allocate the residual to the life-final row so the schedule sums to the
   intended whole-IRR depreciable total.
3. If independent rounding overshoots and the life-final residual would be
   negative, absorb the deficit backward from the last non-final row. This
   is deterministic and preserves the total.
4. Posted rows keep the submitted Journal Entry debit. They are not
   independently re-rounded.
5. The unposted tail is then balanced to remaining depreciable value
   (`value_after_depreciation - expected_value_after_useful_life`).
6. Accumulated depreciation is recomputed as a running whole-IRR sum from
   opening accumulated depreciation.

Fully booked historical schedules can retain a 1–2 IRR Asset carrying
residual after posted rows are aligned to Journal Entries. There is no
unposted row that can absorb that residual without changing a submitted
Journal Entry. The correction therefore aligns posted amounts, recomputes
accumulated depreciation, and leaves the submitted accounting residual on
the Asset rather than inventing a schedule row or editing the Journal Entry.

This is a documentation and enforcement of the existing Iran Accounting
whole-IRR posting policy. It does not change historical Journal Entry or GL
amounts.

## 4. Classification

Duplicate rows and fractional discrepancies are classified separately.

| Class | Meaning | Action |
|---|---|---|
| A. Confirmed Duplicate | Two rows share a submitted Journal Entry and only one amount matches the posted debit; or an unposted row duplicates a posted date with an inconsistent amount | Retain the matching row and delete only the proven duplicate |
| B. Unique Posted Fractional / Amount Mismatch | The unique posted row amount differs from the submitted Journal Entry debit | Preserve the row and Journal Entry; correct the schedule amount and dependent accumulated values |
| C. Valid Same-Date Rows | Separate Finance Books, legitimate components, or rows linked to distinct valid Journal Entries | Preserve |
| D. Manual Review | Ambiguous evidence | Do not modify |

A repeated schedule date is never treated as an error by itself.

## 5. Correction API

Dedicated module:
`erpnext_extensions.asset_usage_depreciation.services.ads_duplicate_rows`

Whitelisted methods:

- `audit_ads_integrity` — dry-run classification
- `correct_duplicate_rows` — delete only reconfirmed duplicate child rows
- `reconcile_fractional_amounts` — align unique posted rows to the Journal Entry and rebuild dependent schedule values
- `verify_ads_integrity` — post-correction verification

Security:

- Requires Administrator or System Manager.
- Limited to submitted `Asset Depreciation Schedule` documents and owned
  child rows.
- Revalidates every proposed change server-side, including stale `modified`
  snapshots.
- Uses an internal `ads_integrity_correction` flag only after validation.
  This is not a generic Update After Submit bypass.
- Records user, timestamp, and correction details on the schedule.
- Does not accept arbitrary SQL, DocTypes, or field updates.

Duplicate deletion independently verifies parent ownership, submitted Journal
Entry state, a retained matching row, and that the deletion row is proven
invalid.

Fractional correction reads the submitted Journal Entry debit for the Asset,
sets the unique posted row to that whole-IRR amount, recomputes accumulated
depreciation, balances any unposted tail, and rolls back the schedule if
validation fails. Journal Entries and GL entries are not modified.

## 6. Prevention

Newly generated and rescheduled IRR schedules now:

- Align posted rows to submitted Journal Entry amounts.
- Round and balance unposted amounts with the whole-IRR residual policy.
- Recompute accumulated depreciation as a whole-IRR running total.
- Keep fully booked AVA reschedules from appending duplicate dates.
- Refuse duplicate Journal Entry linking.
- Preserve valid same-date rows on separate Finance Books.

`ads_replace` now persists whole amounts and no longer skips normalization of
replacement schedules that still contain posted rows.

## 7. Tests

```text
bench --site development.localhost run-tests \
  --module erpnext_extensions.asset_usage_depreciation.tests.test_ads_integrity_v5834 \
  --skip-before-tests
```

**16/16 passed.** Coverage includes fully booked regeneration, duplicate
Journal Entry linking prevention, unique fractional posted rows, whole-IRR
normalization, cumulative residual allocation, fully booked carrying
residual, AVA rescheduling, multiple Finance Books, legitimate same-date
rows, duplicate deletion, fractional reconciliation, accumulated
depreciation, remaining depreciable value, unauthorized access, stale data,
rollback, and idempotent re-execution.

Related suites on `development.localhost`:

| Suite | Ran | Passed |
|---|---:|---:|
| `test_ads_integrity_v5834` | 16 | 16 |
| `test_ads_duplicate_rows_v5833` | 14 | 14 |
| `test_ads_amount_normalize` | 7 | 7 |
| `test_accounting_amounts` | 5 | 5 |

Tests use isolated companies and assets. Existing restored Development
accounting records were not modified by the test run. Asset `1733` and
Asset `1207` snapshots were unchanged by the tests.

## 8. Development validation

Site: `development.localhost`, restored Production backup, after isolated
test leftovers are excluded.

### Before correction

The restored backup had already lost the original 88 Production duplicate
rows after the earlier 5.8.33 Development cleanup. The v5.8.34 Development
baseline therefore contained leftover isolated-test duplicates plus the
fractional IRR defect:

| Metric | Count |
|---|---:|
| Submitted Assets scanned | 4,146 |
| Submitted Depreciation Schedules scanned | 3,249 |
| Schedule rows scanned | 163,975 |
| Confirmed invalid duplicate rows | 4 |
| Unique posted fractional rows | 5,220 |
| Schedules with unique posted fractional rows | 1,052 |
| Unposted fractional rows | 42,677 |
| Manual review | 0 |

### After correction

| Check | Result |
|---|---|
| Confirmed invalid duplicate rows on restored data | 0 |
| Unique posted fractional rows on restored data | 0 |
| Restored posted rows checked against submitted Journal Entries | 26,253 |
| Posted amount mismatches | 0 |
| Manual review | 0 |
| Asset `1733` retained rows | 4 matching whole-IRR Journal Entries |
| Asset `1207` first posted amount | `1,296,405` matching `ACC-JV-1405-160161` |
| Asset `1207` remaining depreciable / unposted total | `20,282,468` / `20,282,468` |
| Asset `1207` accumulated depreciation | running whole-IRR total through `88,000,000` |
| Submitted Journal Entries and GL entries for 1733/1207 | unchanged |
| Asset Value Adjustments for 1733/1207 | unchanged |
| Repeated reconciliation | skipped as already reconciled |

Representative AVA assets `3873`, `1777`, `2563`, `1778`, `1048`, `3874`,
`2564`, and `1779` had zero posted mismatches after correction.

Thirty fully booked schedules initially failed because remaining depreciable
value was `±1` or `±2` and no unposted row existed. After the fully booked
residual handling, those schedules aligned to their Journal Entries.
Examples: `ACC-ADS-2026-16918` remaining `1`; `ACC-ADS-2026-17479` remaining
`-2`. Posted amounts match. Submitted accounting was not changed.

## 9. Upgrade instructions

1. Deploy `erpnext_extensions` 5.8.34.
2. Run `bench --site <site> migrate`.
3. Confirm the installed app version is `5.8.34`.
4. Do not reuse Development child-row names on Production.
5. After installation, run a new live Production dry run through the
   authorized Web Service:
   - `erpnext_extensions.asset_usage_depreciation.services.ads_duplicate_rows.audit_ads_integrity`
6. Present separate duplicate and fractional reports.
7. Apply Production corrections only after explicit authorization, then
   revalidate each schedule immediately before modification.

## 10. Production status for this release work

This release work did not access Production. Push, server update, and the
live Production dry run wait for explicit user confirmation that v5.8.34 is
installed. Production correction remains a later authorized Web Service
operation against live data.
