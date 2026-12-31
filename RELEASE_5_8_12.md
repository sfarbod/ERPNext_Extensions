# erpnext_extensions 5.8.12

> Current policy correction: erpnext_extensions **5.9.6** supports ERPNext **16.64.2** only. The temporary ERPNext 16.60 compatibility described in this historical 5.8.12 note is not current support.

## Temporary ERPNext 16.60 compatibility — Issues #70027 and #69519

Extension-only temporary backports of official manufacturing fixes that are
merged on ERPNext `version-16-hotfix` but **not** included in installed
ERPNext **16.60.0** / **16.61.0**. Frappe and ERPNext core are untouched.

---

## Issue 1 — Process loss in operating-cost qty (ERPNext #70027 / PR #70192)

### Root cause (16.60.0)

Job Card Record Output books operating cost through
`add_operating_cost_component_wise`, which uses `fg_completed_qty` (includes
process loss) for amount and qty. Operation `completed_qty` counts good units
only, so later entries can see negative remaining qty and fail with
*Landed Cost Taxes and Charges … Value cannot be negative for Qty*.

### Temporary fix

- Module: `stock_extensions/erpnext_compat_v1660/process_loss_qty.py`
- Patches **both** `add_operating_cost_component_wise` and
  `_get_operation_cost_and_qty` (16.60 component-wise does not call the latter).
- Job Card entries: operating-cost qty = `fg_completed_qty − process_loss_qty`.
- Classic Work Order entries (no `job_card`): unchanged.
- Skips append when remaining qty ≤ 0 (avoids negative qty on historically
  over-consumed Work Orders).

### Removal

Remove when installed ERPNext includes PR [#70192](https://github.com/frappe/erpnext/pull/70192)
(`1f939f40…`) **and** component-wise routes through `_get_operation_cost_and_qty`.

---

## Issue 2 — Zero Job Card hour rate (ERPNext #69519 / PR #69885)

### Root cause (16.60.0)

`WorkOrder.get_job_card_operating_costs` multiplies raw `Job Card.hour_rate`.
Pre-upgrade cards with `hour_rate = 0` understate actual cost vs already-booked
Manufacture operating cost, so the next Record Output can book a large
**negative** additional cost.

### Temporary fix

- Module: `stock_extensions/erpnext_compat_v1660/zero_hour_rate.py`
- Patches `WorkOrder.get_job_card_operating_costs` with the upstream rate
  fallback (same workstation → operation rate; else workstation rate).
- Wraps `bom.add_additional_cost` to call `calculate_operating_cost()` when a
  Job Card is present, and rebinds the import aliases in `job_card.py` and
  `stock_entry.py`.

### Removal

Remove when installed ERPNext includes PR [#69885](https://github.com/frappe/erpnext/pull/69885)
(`40ed81fb…`).

---

## Registration

Both patches are installed idempotently from
`iran_accounting.integration.monkey_patches._patch_erpnext_compat_v1660`
alongside the permanent #68700 corrective-cost patch. Corrective-cost behaviour
is unchanged.

## Tests

```bash
bench --site development.localhost run-tests --module \
  erpnext_extensions.stock_extensions.erpnext_compat_v1660.tests.test_process_loss_qty_v5812

bench --site development.localhost run-tests --module \
  erpnext_extensions.stock_extensions.erpnext_compat_v1660.tests.test_zero_hour_rate_v5812

bench --site development.localhost run-tests --module \
  erpnext_extensions.stock_extensions.bom_operations_cost.tests.test_corrective_cost_zerodiv_v586
```

## Safety

- ERPNext / Frappe core untouched.
- No schema / migrations / document corrections.
- Each temporary fix is independently removable.
- Every temporary block carries the mandatory
  `TEMPORARY ERPNext COMPATIBILITY FIX` comment with upstream issue/PR refs.
