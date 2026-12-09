# erpnext_extensions 5.8.14 — FG Cost Allocation Expense Pool improvements

## Summary

Improves Finished Goods Cost Allocation Expense Pool extraction and rebuild
behavior so monthly pools reflect Cost Center–aware dimensions, remaining debit
balances only, and optional exclusion of configured source vouchers.

## Changes

### Cost Center–aware Expense Pool grouping

Expense Pools are aggregated by concrete GL dimensions
`(account, department, cost_center)` after rule matching.

- Distinct Cost Centers under the same Account + Department remain separate
  Expense Pool rows (they are not collapsed into a blank rule Cost Center).
- Distinct Departments under the same Account + Cost Center remain separate.
- Credits offset debits only inside the same dimensional key.

### Remaining debit balance calculation

Within each dimensional group:

- `gross_debit = SUM(debit)`
- `gross_credit = SUM(credit)`
- `net_balance = gross_debit − gross_credit`
- `eligible_amount = MAX(net_balance, 0)`

Only groups with a positive eligible amount create Expense Pool rows. Zero or
negative nets do not create pools and do not produce negative pool amounts.

### Excluded source vouchers

Finished Goods Cost Allocation Settings gains an **Excluded Source Vouchers**
field (one voucher name per line). GL lines from those vouchers are omitted
from Expense Pool extraction. Source documents and GL Entries are not modified.

### Expense Pool persistence and rebuild

- Full Calculate / Recalculate passes excluded vouchers into pool extraction.
- `rebuild_expense_pools` regroups an existing revision’s matched MFG Cost GL
  Lines by Account × Department × Cost Center without recalculating production
  costing, batch/product allocations, or source accounting documents.
- Supporting clear/persist helpers keep Expense Pool and GL Line snapshots
  consistent with the dimensional grouping rules.

### Tests

Adds `test_expense_pool_cost_center_grouping` covering dimensional split,
within-dimension credit offsetting, remaining-debit-only eligibility, extract
contracts, and snapshot identity.

## Files

- `costing/doctype/finished_goods_cost_allocation_settings/finished_goods_cost_allocation_settings.json`
- `iran_accounting/fg_cost_allocation/gl_extract.py`
- `iran_accounting/fg_cost_allocation/engine.py`
- `iran_accounting/fg_cost_allocation/persist.py`
- `iran_accounting/tests/test_expense_pool_cost_center_grouping.py`
- `erpnext_extensions/__init__.py` — version `5.8.14`

Frappe/ERPNext core are untouched.
Unrelated untracked `desk_timeline_lazy/` remains out of scope for this release.
