# erpnext_extensions 5.8.16 — ERPNext 16.60 / 16.63 compatibility

> Current policy correction: erpnext_extensions **5.9.6** supports ERPNext **16.64.2** only. The 16.60.0 support described in this historical 5.8.16 note is not current support.

## Overview

Release **5.8.16** extends the Iran accounting upgrade-guard allow-lists so Desk
bootstrap and `bench migrate` work on **ERPNext 16.63.0** / **Frappe 16.65.0**,
while preserving full support for **ERPNext 16.60.0**.

Manufacturing costing compatibility from **v5.8.15** (capability-based
`erpnext_compat_v1660` skip/install for process-loss and zero-hour-rate) is
**preserved unchanged in behaviour**. ERPNext 16.63.0 Core costing helpers are
byte-identical to 16.62.0 for the patched symbols, so the same capability
detection correctly prefers native Core on 16.63.

Application version: `erpnext_extensions.__version__ = "5.8.16"`.

## Supported ERPNext versions

Explicit major.minor allow-list policy (unknown versions remain **rejected**):

| Product | Supported minors (this release) |
|---|---|
| ERPNext | …existing… + **16.60**, 16.61, 16.62, **16.63** |
| Frappe | …existing… + 16.60–16.63 + **16.64**, **16.65** |

Unsupported gaps (e.g. ERPNext 16.38–16.50, 16.56–16.59; Frappe 16.37, 16.51,
16.55–16.59) stay excluded. This is **not** an open-ended future-version wildcard.

## Version guard changes

| Module | Change |
|---|---|
| `iran_accounting/domain/riv_rate_guard.py` | Add ERPNext `16.63`; Frappe `16.64`, `16.65` |
| `iran_accounting/domain/uvr_regional_guard.py` | Same |
| Guard unit tests | Assert new minors; keep blocked minors |
| `stock_extensions/job_card_component_return/patch.py` | Document live 16.63 digest = 16.62 (`bd7ba317…`); **still not** allow-listed |

`assert_make_entry_patch_supported` reuses the RIV allow-lists; no separate
version table.

## ERPNext 16.63 Core API differences (manufacturing costing)

Compared tagged sources `v16.60.0`, `v16.62.0`, `v16.63.0`:

| Symbol | 16.60 | 16.62 | 16.63 |
|---|---|---|---|
| `get_component_operating_cost` | Present | **Removed** | **Removed** |
| `add_operating_cost_component_wise` | Legacy inline | Uses `_get_operation_cost_and_qty` + `_split_by_component_rate` | **Identical to 16.62** |
| `_get_operation_cost_and_qty` | No Job Card process-loss subtract | Subtracts `process_loss_qty` when `job_card` set | **Identical to 16.62** |
| `_split_by_component_rate` | Absent | Present | **Identical to 16.62** |
| `add_additional_cost` | Present | Present | **Identical to 16.62** |
| `WorkOrder.get_job_card_operating_costs` | Raw `hour_rate` | `#69885` `legacy_rate` Case | Present (same `#69885` behaviour) |

Conclusion: no new costing-wrapper changes were required beyond the v5.8.15
capability detectors. On 16.63, CW / GQ / WO / AAC temporary wrappers remain
**skipped**.

RIV / UVR / GL `make_entry` method fingerprints on live 16.63.0 matched the
existing 16.60/16.62 allow-listed digests (version gate was the only blocker).

## Compatibility implementation

- **16.60.0:** legacy `erpnext_compat_v1660` wrappers still install when Core
  lacks `#70192` / `#67807` / `#69885` capabilities.
- **16.63.0:** native Core preserved via the same capability detection as 16.62.
- Permanent `bom_operations_cost` (#68700) unchanged and remains installed.
- Job Card component-return wrap stays fail-closed on 16.62/16.63 (semantic
  Core change vs 16.60; version-only allow-listing rejected).

## Migration

Environment: `development.localhost` — ERPNext **16.63.0**, Frappe **16.65.0**.

```text
bench --site development.localhost migrate
```

**Result:** Success (exit 0). Schema sync / fixtures / dashboards completed.
Unrelated `flow-server` socket chmod noise during `after_migrate` is an
environment issue, not an erpnext_extensions migration failure. No EE schema
exceptions. No intentional data mutations from this release.

## Build

```text
bench build --app erpnext_extensions
```

**Result:** Success. Assets linked; esbuild for `erpnext_extensions` completed
(~142 ms). Translations compiled. No missing-asset errors for this app.

## Tests

### Unit / guard (this bench — ERPNext 16.63.0 / Frappe 16.65.0)

| Suite | Result |
|---|---|
| `test_process_loss_qty_v5812` | **19 passed** (CW/GQ skipped on 16.63) |
| `test_zero_hour_rate_v5812` | **13 passed** (WO/AAC skipped on 16.63) |
| `test_riv_rate_first_preserve` | **20 passed** |
| `test_uvr_regional_guard` | **30 passed** (1 skipped) |
| Live `assert_erpnext_riv_rate_patch_supported` | **Pass** |
| Live `assert_erpnext_uvr_regional_patch_supported` | **Pass** |
| Live `assert_make_entry_patch_supported` | **Pass** |
| Live `apply_all()` capability skips | CW/GQ/WO/AAC all **skipped** |

### Not executed on this release work

- Full ERPNext **16.60.0** runtime migrate/build (bench is on 16.63).
- Stage Job Card Record Output UI.
- Submitted Stock Entry valuation / GL verification.

16.60 compatibility is preserved by leaving legacy capability paths and prior
allow-list entries intact; Stage should confirm Record Output on 16.60 after deploy.

## Backward compatibility

- ERPNext 16.60.0 remain on `_SUPPORTED_ERPNEXT_MINOR`.
- No removal of v5.8.15 manufacturing adapters.
- No intentional DocType / fixture / schema changes in this release.

## Known limitations

- Validation bench is ERPNext **16.63.0** only; 16.60 migrate/build not re-run here.
- Stage functional Record Output validation is owned by the user.
- Job Card component-return EE bypass remains disabled on 16.62/16.63 by design.
- Unrelated untracked `desk_timeline_lazy/` is out of scope.

## Files

- `erpnext_extensions/__init__.py` — version `5.8.16`
- `iran_accounting/domain/riv_rate_guard.py`
- `iran_accounting/domain/uvr_regional_guard.py`
- `iran_accounting/tests/test_riv_rate_first_preserve.py`
- `iran_accounting/tests/test_uvr_regional_guard.py`
- `stock_extensions/job_card_component_return/patch.py`
- `stock_extensions/erpnext_compat_v1660/__init__.py` — docs only
- `RELEASE_5_8_16.md`

Frappe/ERPNext core are untouched.
