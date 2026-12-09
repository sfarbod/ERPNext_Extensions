# erpnext_extensions 5.8.15 — ERPNext 16.62 Job Card Record Output compatibility

## Summary

Fixes a production-blocking `AttributeError` on ERPNext **16.62.0** when
recording output from a Job Card (`PO-JOB14009` class of failure), while
preserving the existing ERPNext **16.60.x** process-loss / good-qty costing
behaviour introduced in v5.8.12.

## Root cause

On ERPNext 16.60, `erpnext_compat_v1660.process_loss_qty` replaced Core
`bom.add_operating_cost_component_wise` with a 16.60-style body that calls
`bom.get_component_operating_cost`.

ERPNext 16.62 (PR **#67807**) rewrote component-wise costing to use
`_get_operation_cost_and_qty` + `_split_by_component_rate` and **removed**
`get_component_operating_cost`. The same release already includes PR **#70192**
(Job Card process-loss subtraction inside `_get_operation_cost_and_qty`).

The unconditional 16.60 monkey-patch therefore called a missing symbol on
16.62 during Job Card → `add_additional_cost` → `add_operations_cost` →
component-wise allocation:

```text
AttributeError: module 'erpnext.manufacturing.doctype.bom.bom'
has no attribute 'get_component_operating_cost'
```

## Compatibility changes

`process_loss_qty.apply_patch()` now uses **capability detection** (callable
source inspection), not a hard-coded ERPNext minor version:

| Capability | ERPNext 16.60.x | ERPNext 16.62.0 |
|---|---|---|
| Core component-wise uses `_get_operation_cost_and_qty` | No → install EE good-qty component-wise | Yes → **skip** CW replace |
| Core `_get_operation_cost_and_qty` subtracts Job Card `process_loss_qty` | No → install EE qty helper | Yes → **skip** GQ replace |
| `get_component_operating_cost` | Use Core symbol | Local 16.60 adapter kept for the EE CW body / tests |

Business logic preserved:

- BOM operation costing and component-wise allocation
- Process-loss good-qty on Job Card entries (16.60 via EE; 16.62 via Core)
- Zero-hour-rate temporary wrapper (unchanged; Core 16.62 already has #69885)
- Semi-FG / `bom_operations_cost` corrective-cost path unchanged

## Tests

Module:
`erpnext_extensions.stock_extensions.erpnext_compat_v1660.tests.test_process_loss_qty_v5812`

Coverage added/updated:

- Local `get_component_operating_cost` adapter
- Component-wise path without Core helper (16.62 regression)
- Capability detection for 16.60 vs 16.62 layouts
- Live `apply_patch` skip/install behaviour
- Simulated 16.60 forced-install path + restore
- Record Output import / call-chain smoke

Also re-run:
`erpnext_extensions.stock_extensions.erpnext_compat_v1660.tests.test_zero_hour_rate_v5812`

### Results (this bench — ERPNext 16.62.0 / Frappe 16.63.1)

| Suite | Result |
|---|---|
| `test_process_loss_qty_v5812` | **19 passed** (incl. legacy-path + live 16.62 skip) |
| `test_zero_hour_rate_v5812` | **10 passed** |
| Live `apply_all()` on 16.62 | CW skipped, GQ skipped, Core CW retained |

ERPNext 16.60 is covered by the forced-legacy `apply_patch` unit test plus
unchanged good-qty / component-wise unit calculations (same formulas as
v5.8.12). Stage 16.60 remains the functional regression target for Record
Output with process loss.

## Files

- `erpnext_extensions/stock_extensions/erpnext_compat_v1660/process_loss_qty.py`
- `erpnext_extensions/stock_extensions/erpnext_compat_v1660/__init__.py`
- `erpnext_extensions/stock_extensions/erpnext_compat_v1660/tests/test_process_loss_qty_v5812.py`
- `erpnext_extensions/__init__.py` — version `5.8.15`

## Limitations

- Zero-hour-rate (`#69519` / `#69885`) wrapper is still installed on 16.62 even
  though Core already contains the fix; behaviour is equivalent, not removed.
- Full UI Job Card Record Output against production document `PO-JOB14009` is
  not executed in this automated suite (site data dependent); the failing
  call chain and capability branches are covered in unit/smoke tests.
- Unrelated untracked `desk_timeline_lazy/` remains out of scope.

Frappe/ERPNext core are untouched.
