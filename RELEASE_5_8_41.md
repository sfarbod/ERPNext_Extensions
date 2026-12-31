# erpnext_extensions 5.8.41 — Stock Entry transfer bundle rate hotfix

> Current policy correction: erpnext_extensions **5.9.6** supports ERPNext **16.64.2** only. The ERPNext 16.60.0 transfer-bundle hotfix described in this historical 5.8.41 note is not current support.

## 1. Release overview

Version **5.8.41** is an urgent hotfix for Material Transfer for Manufacture
submission on ERPNext **16.60.0** / Frappe **16.60.2**.

Submitting Stock Entry `MAT-STE-2026-48820` (Work Order `MFG-WO-2026-01132`)
failed with:

```text
AttributeError: 'SerialandBatchBundle' object has no attribute 'get_transfer_added_cost_per_unit'
```

The traceback ended in `erpnext_extensions/stock_extensions/transfer_bundle_draft_rate.py`
`get_transfer_rates()`, called from
`SerialandBatchBundle.set_incoming_rate_for_inward_transaction()`.

There is no schema change and no change to standard ERPNext valuation.

Application version: `erpnext_extensions.__version__ == "5.8.41"`.

Production was not migrated, deployed, tagged, or pushed.

## 2. Root cause

Release 5.8.36 wrapped `SerialandBatchBundle.get_transfer_rates` so a leftover
draft outward bundle cannot replace the submitted transfer rate.

When a Stock Entry row has both submitted and draft outward bundles, the wrapper
rebuilds the inward rates from the submitted bundles and adds the row's extra
cost per unit. That extra cost was read with:

```python
self.get_transfer_added_cost_per_unit()
```

That helper exists on ERPNext 16.63 / 16.64. ERPNext **16.60.0** has no such
method. Its `get_transfer_rates` still computes the same Stock Entry amount
inline as `additional_cost / transfer_qty`.

The 5.8.36 skip check only looks for `docstatus` in the Core method source.
ERPNext 16.60 does not filter drafts, so the wrap is installed. On submit of
`MAT-STE-2026-48820`, Core created a new outward bundle from the row batch and
left the earlier draft in place. The inward Serial and Batch Bundle then called
the wrapper, which raised `AttributeError` and blocked submission.

The existing unit tests stubbed a bundle that already had
`get_transfer_added_cost_per_unit`, so they did not catch the 16.60 runtime.

## 3. Fix

`get_transfer_added_cost_per_unit()` in the extension now:

1. Calls Core `SerialandBatchBundle.get_transfer_added_cost_per_unit` when that
   method exists, so later voucher types keep their own added-cost rules.
2. Otherwise uses the ERPNext 16.60 Stock Entry formula
   `additional_cost / transfer_qty` from the same Stock Entry Detail row.

The leftover-draft filter is unchanged. Submitted outward incoming rates plus
the row additional cost remain the inward transfer rates. A dummy method and a
hard-coded zero were not used.

On ERPNext 16.64.1 the wrap is still skipped because Core already filters draft
outward bundles.

## 4. Validation

Production backup
`20261226_112135-erp_espadpharmed_com-database.sql.gz` was restored to
`development.localhost` only. The previous development database and files were
preserved first. After restore, `development.localhost` was migrated on the
installed 16.64.1 / 16.68.0 bench and answered `/api/method/ping`.

The production dump is ERPNext 16.60.0 / Frappe 16.60.2. The reported
`AttributeError` was reproduced on an isolated 16.60.0 restore of the same
backup, site `hotfix1660.localhost`. After the fix, the original Stock Entry
submitted on that 16.60 restore.

| Check | Result |
|---|---|
| `test_transfer_bundle_draft_rate` on 16.64.1 | 10 passed |
| `test_transfer_bundle_draft_rate_live` on 16.64.1 after submit | 4 passed |
| `test_stock_entry_transfer_gl` on 16.64.1 | 3 passed |
| Direct loader of both transfer-bundle modules on 16.60.0 | 14 passed |

`bench run-tests` on the isolated 16.60 restore cannot import production apps
that are not on that bench (`persian_calendar`). The same modules were run with
the direct unittest loader.

### Original Stock Entry after the fix (ERPNext 16.60.0)

`MAT-STE-2026-48820` submitted. Work Order item `30200012` transferred qty is
**532**.

| Record | Value |
|---|---|
| Submitted outward bundle | batch `12566-30200012-5U50511`, qty **-532**, avg rate **3,196,693** |
| Submitted inward bundle | same batch, qty **532**, avg rate **3,196,693** |
| Leftover draft outward bundle | remains draft; avg rate **3,146,164**; not used for inward valuation |
| SLE outward | qty **-532**, outgoing rate **3,196,693**, value **-1,700,640,676** |
| SLE inward | qty **532**, incoming rate **3,196,693**, value **1,700,640,676** |
| GL | debit WIP **1,700,640,676** / credit semi-finished stock **1,700,640,676** |
| Additional cost on the row | **0** |

Two Stock Ledger Entries were created. None were cancelled. Inward quantity,
rate, and value match the submitted outward leg.

The same document also submitted on restored `development.localhost` after the
16.64.1 migrate, with the same quantities and rates. On that runtime the wrap
stays skipped.

## 5. Deployment

1. Deploy `erpnext_extensions` **5.8.41**.
2. Restart web and background workers so the Serial and Batch Bundle wrap
   reloads. This release itself needs no `bench migrate`.
3. Confirm `erpnext_extensions.__version__ == "5.8.41"`.
4. Retry Stock Entry `MAT-STE-2026-48820` on ERPNext 16.60.0.

Rollback: deploy 5.8.40 and restart workers.

## 6. Out of scope

Unrelated working-tree files were not included. Production was not accessed.
