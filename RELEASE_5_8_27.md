# erpnext_extensions 5.8.27

## Facility Balance & Facility Ledger — Receipt-Date Filtering and Period Alignment

### Environment

- Prior version: **5.8.26** → **5.8.27**
- Site: `development.localhost`
- ERPNext: 16.63.0
- Frappe: 16.65.0
- Scope: Development only. Read-only reporting. No Facility, Repayment, Journal Entry, or GL records were changed by report execution.

### Facility Balance improvements

Facility Balance remains a 14-column financial position report, now scoped to Facilities that were **actually received** in the selected reporting period.

When `from_date` and/or `to_date` is set, a Facility is included only when its confirmed receipt date is inside the inclusive window:

`receipt_date >= from_date AND receipt_date <= to_date`

Missing bounds are open-ended. The reported URL

`/desk/facility-management/query-report/Facility Balance?company=اسپاد فارمد دارو&to_date=2026-12-20`

now initializes Receipt To Date and lists confirmed receipts on or before 2026-12-20.

Financial columns still use repayment posting dates, not receipt dates:

- Opening Principal / Profit = contract amount − opening paid − submitted repayments posted **before** `from_date`
- Period paid = submitted repayments with `from_date <= posting_date <= to_date`
- Remaining = opening − period paid, as of `to_date`
- Last payment date = latest submitted repayment on or before `to_date`

`as_on_date` remains a hidden alias for `to_date`.

### Root cause of the receipt-date filtering issue

`from_date` / `to_date` already existed, but Facility Balance used them only to split repayment totals. The Facility query returned every company Facility, including Draft records with no receipt Journal Entry. Date filters did not include or exclude Facilities by receiving date.

### Authoritative receipt date

The confirmed receipt date is:

1. **Non-opening Facilities:** posting date of the submitted Facility Receipt Journal Entry (`Facility.receipt_journal_entry`). `Facility.receive_date` is the business input used when that Journal Entry is created (`facility_accounting.py` posts the receipt JE on `receive_date`). Confirmation requires the submitted JE. A Draft Facility with a typed `receive_date` and no submitted receipt JE is not treated as received.
2. **Opening / Migrated Facilities:** `Facility.receive_date`. These Facilities were received before ERP go-live and intentionally have no receipt JE.

The report does **not** fall back to `creation`, `modified`, `contract_date`, activation date, or `maturity_date`.

On Development data for company `اسپاد فارمد دارو`:

- 24 non-opening Active/Closed Facilities have a submitted receipt JE whose posting date equals `receive_date`
- 10 Opening Facilities have `receive_date` and no receipt JE
- Draft `FAC-2026-07065` has `receive_date = 2026-05-04` and no receipt JE

### Facility Ledger changes

Facility Ledger remains a selected-Facility movement report. Its dates filter **transaction posting dates**, not Facility receipt inclusion.

Changes in this release:

- Filter labels distinguish Transaction From / To Date from Balance receipt dates
- Running remaining balances now carry forward opening paid amounts and submitted repayments posted before `from_date`, so a period window remains reconcilable with Facility Balance
- Default window start uses the confirmed receipt date when the user does not supply `from_date`
- Company mismatch is still rejected

Intentional difference: a Facility received before the Balance period can still be opened in Ledger to trace in-period repayments. Those repayments do not cause the Facility to appear on Facility Balance for that receipt period.

Receipt Journal Entry rows are still omitted from Ledger, matching the existing Facility business rule. Ledger rows remain Opening Balance (when applicable) and submitted Facility Repayment.

### Financial calculation changes

The 14-column identities are unchanged:

- Remaining Principal = Opening Principal − Principal Paid During Period
- Remaining Profit = Opening Profit − Profit Paid During Period
- Remaining Total = Remaining Principal + Remaining Profit

Only submitted Facility Repayment rows contribute to paid amounts. Scheduled installments are not used as actual repayments. Aggregations remain grouped by Facility, so multiple repayment or schedule rows are not duplicated.

### Reconciliation and regression tests

Automated tests:

- `test_facility_balance_report_v5827.py`: 25 tests, OK
- `test_facility_balance_report_v5749.py`: 8 tests, OK

Live Development scenarios (`اسپاد فارمد دارو`):

| Scenario | Facility / window | Result |
|---|---|---|
| Received before period | `FAC-2026-13702` (2026-11-12) vs 2026-12-01..2026-12-20 | Excluded from Balance |
| Received on from_date | `FAC-2026-13986` (2026-12-01) | Included |
| Received inside period | `FAC-2026-13702` vs 2026-11-01..2026-12-20 | Included |
| Received on to_date | `FAC-2026-13986` vs 2026-11-01..2026-12-01 | Included |
| Received after to_date | `FAC-2026-13986` vs 2026-11-01..2026-11-30 | Excluded |
| No confirmed receipt | Draft `FAC-2026-07065` | Excluded whenever a period filter is set |
| Repayments during period | `FAC-2026-12211` | Opening − period paid = remaining |
| Received before period, repaid during period | `FAC-2026-06498` repaid 2026-12-12 | Excluded from Balance Dec receipt window; Ledger still shows the December repayment |
| Multiple repayments | `FAC-2026-06498` (8 submitted repayments) | Period principal equals SUM of submitted repayments |
| Early settlement / Closed | `FAC-2026-12955` | Included by receipt date; remaining total 0 |
| Opening Facility | `FAC-2026-07361` received 2026-01-12 | Included on that date via `receive_date` |
| Company isolation | `PM CrossCo Test B` | Empty Balance; Ledger rejects a Facility from another company |

Before/after for the reported URL (`to_date=2026-12-20`):

- Before: 35 rows, including Draft `FAC-2026-07065`
- After: 34 confirmed receipts, Draft excluded

Representative reconciliation:

- `FAC-2026-12211`, receipt 2026-10-14, window 2026-10-14..2026-12-20: remaining principal `339,497,963,709` on both Balance and the last Ledger row
- `FAC-2026-06498`, Ledger window 2026-12-01..2026-12-20: remaining principal `218,960,426,989` matches Balance remaining as of 2026-12-20

UI / export:

- Desk URL parameters initialize company and receipt/transaction dates (Jalali display)
- Changing Receipt From Date refreshes Balance (2026-12-01..2026-12-20 shows only `FAC-2026-13986`)
- English labels: Receipt From/To Date, Transaction From/To Date
- Persian labels: از تاریخ دریافت / تا تاریخ دریافت / از تاریخ تراکنش / تا تاریخ تراکنش
- Excel export of the December receipt window contains the 14 Balance columns and only `FAC-2026-13986`

### Known limitations

- If both receipt dates are cleared, Facility Balance does not apply receipt-date inclusion and can still list unconfirmed Draft Facilities. The Desk default Receipt To Date is today, so the normal report run applies the filter.
- Opening Facilities without `receive_date` have no confirmed receipt date and are excluded when a period filter is set. Current Development Opening Facilities all have `receive_date`.
- Facility Ledger still requires a Facility (or unique Facility Name). Opening Ledger with only company and `to_date` continues to raise “Facility or Facility Name is required.”
- Ledger does not show the receipt Journal Entry as a movement row.
- Some Facility Ledger column labels remain English in Persian Desk (`Principal Paid`, `Profit Paid`, `Penalty Paid`); this pre-existed 5.8.27.

### Safety

Report execution does not create, submit, cancel, or edit Facility, Facility Repayment, Journal Entry, or GL documents.
