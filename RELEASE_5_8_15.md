# erpnext_extensions 5.8.15 — ERPNext 16.60 / 16.62 Job Card Record Output compatibility

> Current policy correction: erpnext_extensions **5.9.6** supports ERPNext **16.64.2** only. The 16.60.x manufacturing compatibility described in this historical 5.8.15 note is not current support.

## Overview

Release **5.8.15** fixes a production-blocking compatibility failure when recording
output from a Job Card on **ERPNext 16.62.0**, while preserving the temporary
manufacturing compatibility behaviour that already worked on **ERPNext 16.60.x**
(introduced in v5.8.12).

Supported ERPNext versions:

- ERPNext **16.60.x** — legacy wrappers installed via capability detection
- ERPNext **16.62.x** — native Core costing paths preserved (wrappers skipped)

Application version: `erpnext_extensions.__version__ = "5.8.15"`.

Frappe / ERPNext Core are untouched. Permanent extension patch
`bom_operations_cost` (#68700 corrective-cost path) continues to apply
independently and is compatible with these temporary wrappers.

## Root Cause

On ERPNext 16.60, `erpnext_compat_v1660.process_loss_qty` **unconditionally**
replaced Core `bom.add_operating_cost_component_wise` with a 16.60-style body
that called `bom.get_component_operating_cost`.

ERPNext 16.62 removed that helper as part of a Core rewrite of component-wise
operating cost. The still-installed 16.60 monkey-patch therefore failed during
Job Card Record Output:

```text
Job Card → make_stock_entry_for_semi_fg_item
        → add_additional_cost
        → add_operations_cost
        → add_operating_cost_component_wise  (EE 16.60 body)
        → bom.get_component_operating_cost   ← AttributeError
```

```text
AttributeError: module 'erpnext.manufacturing.doctype.bom.bom'
has no attribute 'get_component_operating_cost'
```

The failure was not a missing business rule; it was an outdated assumption that
Core still exported the 16.60 component-cost helper.

## ERPNext Core Changes

Relevant upstream changes present on ERPNext **16.62.0** (absent or different on
16.60.0):

| Topic | ERPNext 16.60.x | ERPNext 16.62.0 |
|---|---|---|
| `get_component_operating_cost` | Present | **Removed** |
| Component-wise costing | Inline qty / amount math calling that helper | Routes through `_get_operation_cost_and_qty` + `_split_by_component_rate` (PR **#67807**) |
| Job Card process loss in `_get_operation_cost_and_qty` | Not subtracted | Subtracts `process_loss_qty` when `stock_entry.job_card` is set (PR **#70192**) |
| Zero-hour-rate Job Cards | `hour_rate` used as stored (0 stays 0) | `legacy_rate` Case in `WorkOrder.get_job_card_operating_costs` (PR **#69885**) |
| Record Output recalc | Often relied on EE AAC wrapper | Core Job Card calls `calculate_operating_cost()` immediately before `add_additional_cost` |

## Compatibility Implementation

Detection is **capability-based** (callable source inspection), not a hard-coded
ERPNext minor version string.

### process_loss_qty (`#70027` / `#70192` + `#67807`)

| Capability check | 16.60.x | 16.62.x |
|---|---|---|
| Core CW already calls `_get_operation_cost_and_qty` | No → install EE good-qty CW | Yes → **skip CW** (`_ee_compat_70027_component_wise_skipped`) |
| Core `_get_operation_cost_and_qty` already handles Job Card process loss | No → install EE GQ helper | Yes → **skip GQ** (`_ee_compat_70027_get_qty_skipped`) |
| `get_component_operating_cost` | Prefer Core symbol | Local 16.60 formula adapter for the EE CW body / unit tests |

### zero_hour_rate (`#69519` / `#69885`)

| Capability check | 16.60.x | 16.62.x |
|---|---|---|
| Core `WorkOrder.get_job_card_operating_costs` contains `legacy_rate` Case | No → install WO + AAC wrappers | Yes → **skip WO and AAC** |

On skip, any wrappers previously installed in the same process (older revision)
are **restored** to the saved Core originals before returning.

### Registration

`erpnext_compat_v1660.apply_all()` is invoked from
`iran_accounting.integration.monkey_patches` alongside
`bom_operations_cost.apply_patch()`. Order preserves permanent corrective-cost
behaviour on both supported ERPNext versions.

## Business Logic Preservation

The release does **not** disable operating costs, skip BOM operation costs, or
bypass process-loss handling.

| Behaviour | 16.60.x | 16.62.x |
|---|---|---|
| Job Card good qty for operating cost | EE wrappers (subtract process loss) | Core `_get_operation_cost_and_qty` |
| Component-wise allocation | EE CW + Core/local `get_component_operating_cost` | Core CW + `_split_by_component_rate` |
| Zero hour_rate Job Cards | EE WO costing + AAC recalc | Native Core `#69885` |
| Semi-FG corrective / additional ops cost | `bom_operations_cost` unchanged | `bom_operations_cost` unchanged |
| Classic WO Manufacture (no job_card) | `fg_completed_qty` unchanged | Same |

Process loss is subtracted **once** on the 16.62 skip path (Core only). EE does
not layer a second subtraction when Core already handles it.

## Tests

### Unit tests (automated)

```bash
bench --site development.localhost run-tests --module \
  erpnext_extensions.stock_extensions.erpnext_compat_v1660.tests.test_process_loss_qty_v5812

bench --site development.localhost run-tests --module \
  erpnext_extensions.stock_extensions.erpnext_compat_v1660.tests.test_zero_hour_rate_v5812
```

| Suite | Result | Notes |
|---|---|---|
| `test_process_loss_qty_v5812` | **19 passed** | Capability detection, live 16.62 skip, forced 16.60 install, local adapter, good-qty math |
| `test_zero_hour_rate_v5812` | **13 passed** | `legacy_rate` detection, live 16.62 skip, forced 16.60 WO/AAC install, hour-rate pure helpers |
| Live `apply_all()` on ERPNext 16.62.0 | CW / GQ / WO / AAC all **skipped** | Core methods retained |

ERPNext 16.60 full runtime was **not** available on the validation bench.
16.60 coverage on this bench is via **forced-legacy** `apply_patch` unit tests
plus unchanged good-qty / component-wise unit calculations (same formulas as
v5.8.12).

### Integration dry-run (ERPNext 16.62 site — read-only)

No Stock Entry was saved or submitted. No UI Desk click was performed.

| Case | Result |
|---|---|
| `PO-JOB13514` (FG `30100023`, BOM `BOM-20100043-023` family) | `add_additional_cost` OK — no AttributeError |
| `PO-JOB13882` (process loss 1431 → good qty **4999**) | Component-wise costs booked at good qty; loss subtracted once |
| `PO-JOB13991` (process loss 0 / hour_rate 0) | OK |
| `PO-JOB13840` (small process loss) | OK |
| Controlled mock: FG 1500, loss 100 → good qty **1400** | Pass (not 1300; rules out double-subtract) |

### UI / Stage tests

**Not executed.** The user will perform Stage functional validation independently.

## Known Limitations

- Original Job Card **`PO-JOB14009`** / Work Order **`MFG-WO-2026-01112`** were
  **not** available on the development validation bench.
- Actual **Stage Record Output** has **NOT** been executed by this release work.
- ERPNext **16.60** full runtime integration testing was **not** available on
  this bench (forced-legacy unit coverage only).
- Stock Entry **valuation** and **GL** impact were **not** submitted or verified
  (read-only costing dry-runs only).
- The user will perform Stage functional validation independently before release
  approval.

Do not treat these limitations as resolved.

## Files

- `erpnext_extensions/stock_extensions/erpnext_compat_v1660/process_loss_qty.py`
- `erpnext_extensions/stock_extensions/erpnext_compat_v1660/zero_hour_rate.py`
- `erpnext_extensions/stock_extensions/erpnext_compat_v1660/__init__.py`
- `erpnext_extensions/stock_extensions/erpnext_compat_v1660/tests/test_process_loss_qty_v5812.py`
- `erpnext_extensions/stock_extensions/erpnext_compat_v1660/tests/test_zero_hour_rate_v5812.py`
- `erpnext_extensions/__init__.py` — `__version__ = "5.8.15"`
- `RELEASE_5_8_15.md`

Unrelated untracked `desk_timeline_lazy/` remains out of scope for this release.
