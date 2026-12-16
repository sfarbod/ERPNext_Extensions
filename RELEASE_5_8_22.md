# erpnext_extensions 5.8.22

## Petty Management — Balance Report semantics, Holder refresh, Request/Holder audit

### Environment

- Site: `development.localhost`
- Branch: `develop`
- Prior version: **5.8.21** → **5.8.22**
- Frappe 16 / ERPNext 16

---

## A. Dependency map (financial balances)

```
PM Holder (config: max_balance, petty_cash_account)
    │
    ├─► PM Request (funding request) ──submit PE──► Payment Entry (GL debit petty)
    │         │
    │         └─► PM Clearance Request Allocation (reservation)
    │                   │
    │                   └─► PM Clearance ──settle──► Journal Entry (credit petty / debit PI)
    │
    ├─► PM Opening Advance (cutover remaining − opening allocations)
    │
    └─► Account GL Balance = GL Entry Σ(debit−credit) for Company + Petty Cash Account
        (NOT partitioned by holder unless an accounting dimension is used;
         this site has no reliable holder-only GL allocation policy —
         party stamps exist but are not used as operational balances)
```

Shared calculation service: `holder_service.get_holder_balances` (used by Holder form, Balance Report, Clearance/Request sync).

---

## B. PM Balance Report — root cause and fix

### Root cause (confirmed)

For company `اسپاد فارمد دارو`, **all 8 PM Holders share one Petty Cash Account**
(`111003 - تنخواه گردانها - E`).

`Account GL Balance` is computed as:

```text
get_balance_on(account=petty_cash_account, company=company)
```

Therefore every holder row correctly shows the **same** account-level GL value.
This is not cross-holder contamination of operational balances.

Operational columns (Funded / Opening / Total Available / Settled / Pending /
Funded Reserved) remain **holder-specific** via PM Request / Opening / Clearance SQL.

No reliable holder-level GL attribution policy is adopted (party-filtered GL exists
on some entries but is **not** equivalent to operational funding and must not be
presented as “holder GL balance”).

### Fix (presentation + clarity)

1. Relabel column to **Account GL Balance (Account-Level)**.
2. Add **Holders on Account** and **Shared Account** columns.
3. Cache GL once per `(company, account)` in the report loop.
4. Desk report onload message explaining shared vs operational balances.
5. Same account-level labeling on Pending Clearance report.

### Files

- `petty_management/services/report_service.py`
- `petty_management/report/pm_balance_report/pm_balance_report.js`

---

## C. PM Request rules (audit — no policy change)

### Lifecycle (actual)

Draft → Pending Manager Approval → Pending Finance Review → Approved (submit)
→ Payment Entry(s) → payment_status `Not Paid` / `Partially Paid` / `Paid`
→ business `status` includes `Waiting for Payment` / `Paid` / `Closed` / …
→ Clearance allocation (eligibility below) → settlement JE → Closed.

### Max Balance (unchanged)

- Configured on **PM Holder.max_balance**
- On PM Request validate:

```text
projected = previous_balance + total_requested_amount
previous_balance = holder Total Available (funded available + opening available)
reject if projected > max_balance (unless PM Settings.allow_negative_balance)
```

- Does **not** double-count the current request’s funding (previous_balance is
  current availability before this request’s cash is paid).
- Pending unpaid sibling requests are **not** included in previous_balance
  (availability is funded-based). This matches existing implementation; not changed.

### Clearance eligibility (v5.6.32 — reconfirmed)

```text
(payment_status IN ('Paid', 'Partially Paid'))
AND (status IN ('Closed', 'Paid'))
```

Enforced in `pm_request_query_for_pm_clearance` and
`pm_request_passes_clearance_filters`. Unpaid portion never becomes available
(`available = submitted PE − active reservations`).

### Availability report alignment

`PM Request Availability Report` filter widened from `Paid` only to
`Paid | Partially Paid` so funded residual on partial payments is visible
(still filtered by available amount when `only_available`).

---

## D. PM Holder financial fields

| Field | fieldname | Scope | Formula / source |
|---|---|---|---|
| Max Balance | `max_balance` | Holder config | Stored |
| Account GL Balance | `account_gl_balance` | **Account-level** | `get_balance_on(account, company)` |
| Total Available | `current_balance` | Holder | funded_available + opening_available |
| Funded available | (computed) | Holder | Σ submitted PE on holder’s Requests − funded reservations |
| Opening available | (computed) | Holder | Σ opening remaining − opening allocations |
| Funded Reserved | (report) | Holder | active Clearance allocations on holder’s Requests |
| Pending Settlement | `pending_clearance_amount` | Holder | Clearances awaiting submitted JE |
| Settled Amount | `consumed_amount` | Holder | Clearances with submitted JE |

### Target holder reconciliation (`HR-EMP-0023-اسپاد فارمد دارو`)

Observed screenshot values were **stale stored fields** (Refresh did not recalculate).

Live `get_holder_balances` (audit run):

| Metric | Live value (approx) |
|---|---|
| Account GL (shared account) | 6,749,262,339 |
| Total funded (paid) | 123,765,761,817 |
| Funded reserved | 65,321,134,146 |
| Funded available | 58,444,627,671 |
| Opening available | 113,903,846 |
| Total Available | 58,558,531,517 |
| Settled | 59,021,790,323 |
| Pending | 5,999,343,823 |
| Max Balance | 50,000,000,000 |
| Remaining limit | negative (available &gt; max) |

Screenshot Account GL 12.8B / Available 64.7B / Settled 51.7B ≠ live — explained by
broken Refresh (reload without recalculate).

### Fix

- `refresh_pm_holder_balances` whitelist → `persist_holder_balance_fields`
- Desk button calls the API then reloads
- Stronger field descriptions on PM Holder

---

## E. Tests

| Suite | Result |
|---|---|
| `test_pm_balance_report_holder_isolation_v5822` (4) | OK |
| Playwright `playwright_pm_balance_report_v5822.mjs` | OK — report Account-Level column; Holder Refresh matches live GL/Available |
| `test_pm_clearance_request_eligibility_v5632` (20) | OK |
| `test_pm_clearance_active_reservation_v555` (18) | OK |
| `test_pm_clearance_return_funding_availability_v5211` (7) | OK |
| `test_pm_request_allocation_security` (5) | OK |

---

## Version

- `erpnext_extensions`: **5.8.22**
