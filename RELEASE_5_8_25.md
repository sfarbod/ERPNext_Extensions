# erpnext_extensions 5.8.25

## PM Holder — Employee Party-Based Account GL Balance

### Environment

- Prior version: **5.8.24** → **5.8.25**
- Site: `development.localhost`
- Branch: `develop`

---

## Party data audit (account `111003 - تنخواه گردانها - E`)

| Finding | Result |
|---|---|
| Party Type on PM-related GL | Consistently `Employee` for holder employees |
| Party value | Employee ID (e.g. `HR-EMP-0023`) |
| Blank party rows | **0** (no unassigned activity on this account) |
| Other party types | `Customer` / `CUS-00029` = −950,000,000 |
| Cancelled GL | Excluded via `is_cancelled=0` (ERPNext `get_balance_on`) |
| `get_balance_on(..., party_type, party)` | Matches direct SQL debit−credit |

Reconciliation:

```
Account-level GL (6,749,262,339)
= Σ Employee Party balances (7,699,262,339)
+ Other parties (−950,000,000)
+ Unassigned (0)
```

Difference = **0**.

---

## Formula (v5.8.25)

```text
Account GL Balance =
  get_balance_on(
    account = PM Holder.petty_cash_account,
    company = PM Holder.company,
    party_type = 'Employee',
    party = PM Holder.employee,
    date = as_on
  )
```

Sign convention: ERPNext account balance (`Σ debit − Σ credit`, account currency when applicable).

Missing Employee → **0** (no fallback to shared account total).  
Blank / other-party GL → **not attributed** to any holder.

Shared service: `holder_service.get_employee_party_gl_balance` → used by
`get_holder_balances`, Holder Refresh, and PM Balance Report.

Diagnostics: `get_account_level_gl_balance`, `get_account_gl_party_reconciliation`.

---

## Target holder (`HR-EMP-0023-اسپاد فارمد دارو`)

| Metric | Value |
|---|---|
| Employee Party GL | **19,522,390** |
| Shared account-level GL | 6,749,262,339 |
| Total Available (operational, unchanged) | 58,558,531,517 |

Voucher mix for this party: Payment Entry (funding) + Journal Entry (settlement).

---

## Three-holder comparison (same account)

| Holder | Employee Party GL |
|---|---|
| HR-EMP-0023-… | 19,522,390 |
| HR-EMP-0012-… | 0 |
| HR-EMP-0019-… | 920,011,536 |

---

## Changes

- `holder_service.py` — party-aware GL; reconciliation helpers
- `report_service.py` — per-employee GL cache; remove Account-Level / Shared Account columns
- `pm_holder.json` / report JS — descriptions
- Tests + Playwright A–E

Operational balances (funded / opening / available / settled / pending / max balance) **unchanged**.

No historical GL / PE / JE / Clearance mutations.

---

## Tests

| Suite | Result |
|---|---|
| `test_pm_holder_employee_party_gl_v5825` (9) | OK |
| `test_pm_balance_report_holder_isolation_v5822` (4) | OK |
| Playwright `playwright_pm_holder_employee_party_gl_v5825.mjs` | OK |
| Eligibility v5632 / reservation v555 / return v5211 / allocation security | OK |

---

## Version

- `erpnext_extensions`: **5.8.25**
