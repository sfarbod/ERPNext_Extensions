# erpnext_extensions 5.9.6 — ERPNext 16.64.2 compatibility

## Current compatibility policy

**erpnext_extensions 5.9.6** supports **ERPNext 16.64.2 only**.

| Component | Supported version |
|---|---|
| erpnext_extensions | 5.9.6 |
| ERPNext | 16.64.2 |
| Frappe | 16.68.0 |
| HRMS | 16.60.3 |

ERPNext 16.60.0, 16.64.0, 16.64.1, 16.65.x, and every other ERPNext version are unsupported. Frappe 16.69.x is unsupported. Runtime guards use exact version strings. Minor matching is not used.

This note records source inspection, runtime fingerprints, development-site migrate/build, and the tests that were actually executed. It is not a push, tag, merge, or production deployment.

## Compatibility Policy Correction — ERPNext 16.64.2 Only

The original 5.9.6 release commit `f82c0311478005cc52ecf22d46b3ad820af8b4f9` claimed ERPNext 16.64.2 and ERPNext 16.60.0 support together. That dual-support policy is withdrawn. Extension version remains **5.9.6**. No 5.9.7 release was created.

### Policy

- The only supported ERPNext version is **16.64.2**.
- ERPNext **16.60.0** support is intentionally removed.
- The previous 16.60 compatibility tests are historical evidence only. They must not be interpreted as current support.
- Verified Frappe version: **16.68.0**.
- Verified HRMS version: **16.60.3**.
- If the runtime is not this verified stack, support is not claimed.

### Removed 16.60.0 compatibility paths

- Exact-version allow-lists replaced the previous major.minor sets that accepted 16.60.0 and every 16.64.x patch.
- Older RIV and UVR fingerprint alternates for pre-16.64.2 Core bodies were removed.
- The 16.60-only GL `make_entry` fingerprint alternate was removed. The 16.64.2 `from_reversal` fingerprint remains.
- The 16.60 Additional Cost shim and running-total fallback were removed. Missing `StockEntry.get_additional_cost_split` now fails closed.
- The 16.60 manufacturing process-loss and zero-hour wrappers are no longer installed. Leftover wrappers are restored to Core.
- The 16.60 Job Card evidence-based bypass is no longer installed. The historical 16.60 digest is no longer accepted.
- The 16.60 transfer-bundle wrap and `additional_cost / transfer_qty` fallback were removed. Missing Core helper fails closed.
- Bootstrap now calls `assert_supported_runtime_versions` before any compatibility path can install.

### Preserved 16.64.2 behavior

Verified ERPNext 16.64.2 functionality was kept:

- GL `from_reversal` forwarding
- RIV rate updates and amount recalculation
- UVR regional valuation
- RAL accounting behavior
- LCV amount preservation
- Stock Reconciliation accounting
- Repost determinism
- IRR rounding and residual classification
- Manufacturing process-loss and zero-hour behavior from Core
- Job Card Core validation
- Transfer-bundle draft filtering from Core
- Native Additional Cost split, including the existing negative Additional Cost policy
- Asset and depreciation guards
- Facility accounting integrations

Core ERPNext methods and the Core Repost engine were not rewritten.

### Positive compatibility results

Development site `development.localhost`:

- ERPNext 16.64.2 accepted
- Frappe 16.68.0 accepted
- HRMS 16.60.3 accepted
- All required 16.64.2 fingerprints matched
- GL reversal wrapper installed
- RIV and UVR wrappers installed
- Job Card used the 16.64.2 Core path (`bypass_enabled False`, wrap not installed, `core_allows_draft True`)
- Manufacturing wrappers skipped because Core already provides equivalent behavior
- Native Additional Cost split used
- `test_erpnext_16642_compat_v596`: 12/12 OK
- `test_gl_make_entry_from_reversal_v580`: 7/7 OK
- `test_uvr_regional_guard`: 30/30 OK
- `test_process_loss_qty_v5812`: 19/19 OK
- `test_zero_hour_rate_v5812`: 13/13 OK
- `test_transfer_bundle_draft_rate`: 10/10 OK
- `test_transfer_bundle_draft_rate_live`: 4/4 OK
- Job Card module: 20 ran, skipped 1, OK

### Negative compatibility results

On the live 16.64.2 development runtime, guards rejected:

- ERPNext 16.60.0, 16.64.0, 16.64.1, 16.65.0, 16.65.1, and unknown versions
- Frappe 16.69.0 and 16.69.1
- HRMS 16.60.0
- A mismatched RIV fingerprint

On the isolated ERPNext 16.60.0 runtime (`ee1660.localhost`, Frappe 16.60.2, HRMS 16.60.0), the corrected 5.9.6 guards were loaded without overlaying or migrating the isolated tree. Live bootstrap and RIV/UVR guards rejected ERPNext 16.60.0. No 16.60 compatibility path was installed. The isolated tree was left in its previous dirty state.

### ERPNext 16.64.2 regression results after the correction

| Suite | Ran | Passed | Failed | Errors | Skipped | Result |
|---|---:|---:|---:|---:|---:|---|
| `test_erpnext_16642_compat_v596` | 12 | 12 | 0 | 0 | 0 | OK |
| `test_gl_make_entry_from_reversal_v580` | 7 | 7 | 0 | 0 | 0 | OK |
| `test_riv_rate_first_preserve` | 20 | 18 | 0 | 2 | 0 | manufacturing-reference Server Script |
| `test_uvr_regional_guard` | 30 | 30 | 0 | 0 | 0 | OK |
| `test_repost_accounting_ledger_compat` | 12 | 12 | 0 | 0 | 0 | OK |
| `test_pr_lcv_amount_preserving_vr_v5625` | 7 | 7 | 0 | 0 | 0 | OK |
| `test_irr_residual_classification` | 27 | 27 | 0 | 0 | 0 | OK |
| `test_repost_determinism` | 2 | 2 | 0 | 0 | 0 | OK |
| `test_sr_gl_and_avg_rate_determinism` | 4 | 3 | 0 | 0 | 1 | known voucher skip |
| `test_sr_header_hard_patch` | 5 | 5 | 0 | 0 | 0 | OK |
| `test_pr_legacy_uvr_float_v5528` | 11 | 11 | 0 | 0 | 0 | OK |
| `test_transfer_bundle_draft_rate` | 10 | 10 | 0 | 0 | 0 | OK |
| `test_transfer_bundle_draft_rate_live` | 4 | 4 | 0 | 0 | 0 | OK |
| `test_negative_additional_cost_policy` | 12 | 10 | 0 | 1 | 1 | manufacturing-reference Server Script; fixture skip |
| `test_transfer_additional_cost` | 18 | 16 | 1 | 0 | 1 | Moving Average vs FIFO fixture; non-IRR skip |
| `test_stock_entry_gl_delegation` | 8 | 7 | 0 | 1 | 0 | UOM Conversion Factor duplicate |
| `test_riv_valuation_integrity` | 33 | 24 | 0 | 9 | 0 | manufacturing-reference Server Script |
| Job Card module | 20 | 19 | 0 | 0 | 1 | canary `PO-JOB10492` is Completed |
| `test_process_loss_qty_v5812` | 19 | 19 | 0 | 0 | 0 | OK; wrappers skipped |
| `test_zero_hour_rate_v5812` | 13 | 13 | 0 | 0 | 0 | OK; wrappers skipped |
| `test_transfer_no_cost_gl_and_fractional_repost` | 6 | 6 | 0 | 0 | 0 | OK |
| `test_material_transfer_same_stock_account` | 8 | 8 | 0 | 0 | 0 | OK |
| `test_mfg_neg_addl_component_scrap_v571` | 26 | 26 | 0 | 0 | 0 | OK |
| `test_native_transfer_gl_sync_v5546` | 10 | 10 | 0 | 0 | 0 | OK |
| `test_i4_material_transfer_lifecycle` | 10 | 9 | 0 | 1 | 0 | manufacturing-reference Server Script |
| `test_manufacture_expense_account_v5712` | 21 | 21 | 0 | 0 | 0 | OK |
| `test_runtime_bootstrap_threads` | 2 | 2 | 0 | 0 | 0 | OK |
| `test_batch_pool_posting_date` | 7 | 7 | 0 | 0 | 0 | OK |
| `test_batch_qty_aggregation_v5829` | 26 | 25 | 1 | 0 | 0 | live bundle already aggregated |
| `test_corrective_cost_zerodiv_v586` | 9 | 9 | 0 | 0 | 0 | OK |
| `test_irr_err_je_rounding_v5842` | 10 | 9 | 0 | 0 | 1 | live class skipped: no IRR company or missing EUR/IRR/gain accounts |
| `test_depr_posting_guard_v5817` direct loader | 9 | 9 | 0 | 0 | 0 | OK; `run-tests` hit UOM duplicate during ERPNext record preload |
| `test_ads_integrity_monitor` | 17 | 17 | 0 | 0 | 0 | OK |
| `test_ads_integrity_v5834` | 16 | 16 | 0 | 0 | 0 | OK |
| `test_ads_duplicate_rows_v5833` | 14 | 14 | 0 | 0 | 0 | OK |
| `test_fixed_asset_reconciliation_v5826` | 25 | 22 | 3 | 0 | 0 | live site data no longer matches hardcoded Refrigerator / Asset 3667 / furniture difference |
| `test_fixed_asset_reconciliation_actions_v5826` | 19 | 19 | 0 | 0 | 0 | OK |
| `test_facility_balance_report_v5827` | 25 | 24 | 0 | 0 | 1 | second company missing |
| `test_pm_balance_report_redesign_v5825` | 11 | 11 | 0 | 0 | 0 | OK |
| `test_leave_application_overlap_v5823` | 10 | 10 | 0 | 0 | 0 | OK |

Server Scripts were not disabled. Assertions were not weakened. ERPNext 16.60.0 was not used as a supported regression target.

### Migration and build after the correction

Development site only:

- `bench --site development.localhost migrate` completed. DocType, fixture, dashboard, and customization sync ran. Installed extension version after migrate is `5.9.6`.
- Unrelated infrastructure noise: `flow-server` socket `chmod` traceback during `after_migrate`.
- `bench build --app erpnext_extensions` completed (`esbuild` 226.528 ms).
- Production was not migrated.

### Remaining risks and known test limitations

- Development RIV manufacture / MTFM cases remain blocked by the live manufacturing-reference Server Script.
- Fixture, Server Script, and live-data failures listed above remain classified separately from compatibility guards.
- Historical 16.60 helper bodies remain in manufacturing modules for unit tests of the removed formulas. `apply_patch()` never installs them.
- Job Card eligibility helpers remain for historical unit tests. Runtime bypass stays off.
- Negative version tests on the development site mock `__version__` because the development ERPNext cannot be switched. Isolated ERPNext 16.60.0 was used only as a live negative rejection check.
- Full ERPNext Core Stock Entry suite was not rerun for this correction.
- Production was not migrated, and this correction was not pushed, tagged, merged, or deployed.

## Original 5.9.6 release record

The sections below are the original 5.9.6 release record from commit `f82c031`. They describe what that first 5.9.6 commit claimed and tested, including ERPNext 16.60.0. They are historical evidence only. The current policy is the single-version matrix at the top of this note.

### 1. Release title and version

**erpnext_extensions 5.9.6**

Compatibility release for ERPNext **16.64.2**, with existing ERPNext **16.60.0** support preserved and regression-tested.

This note records source inspection, runtime fingerprints, development-site migrate/build, and the tests that were actually executed. It is not a push, tag, merge, or production deployment.

### 2. Release date

31 December 2026

### 3. Compatibility matrix

| Component | Development verification | Isolated 16.60 verification |
|---|---|---|
| erpnext_extensions | 5.9.6 | 5.9.6 overlay on the isolated tree; isolated installed-app metadata remained 5.8.40 because isolated migrate was not run |
| ERPNext | 16.64.2 (`v16.64.2`, `0ff50b0e62`) | 16.60.0 (`v16.60.0`) |
| Frappe | 16.68.0 (`v16.68.0`) | 16.60.2 |
| HRMS | 16.60.3 | 16.60.0 |

`erpnext_extensions.__version__` reports `5.9.6`. After development migrate, `bench --site development.localhost list-apps` reports `erpnext_extensions 5.9.6`.

The corresponding Frappe minor for this ERPNext 16.64.x verification is **16.68**. Frappe **16.69** remains fail-closed. ERPNext **16.65** remains fail-closed. Allow-lists stay explicit major.minor values. No wildcard matching was added.

The development bench was found on Frappe 16.69.1 at the start of this release work. Iran accounting bootstrap refused that Frappe version. The development Frappe app was checked out to tagged `v16.68.0` so 16.64.2 verification could run on the already allow-listed Frappe minor. Frappe 16.69 was not added to any allow-list.

### 4. ERPNext 16.64.2 source audit

ERPNext 16.64.2 was compared with the previously verified 16.64.1 sources and with the live 16.64.2 runtime.

Tagged 16.64.2 is three commits after 16.64.1. Those commits change:

- `erpnext/__init__.py`
- Work Order reservation methods
- Stock Entry `on_submit`, which now calls `restore_work_order_reservation()` after WIP/FG reserve and before GL
- Work Order tests

`erpnext_extensions` hooks Stock Entry `on_submit`. It does not replace Core `on_submit`. Live 16.64.2 `StockEntry.on_submit` contains `restore_work_order_reservation()` in that order.

Every guarded accounting, costing, and Job Card method inspected for this release was AST/source-identical to 16.64.1. Fingerprints were remeasured on tagged and live 16.64.2. Allow-list membership was not inferred from the version string alone.

Live 16.64.2 guarded fingerprints:

| Method | SHA-256 | Wrapper / decision |
|---|---|---|
| `update_rate_on_stock_entry` | `26fc34437cf03df8d4d224966e0ac2b26987022b8a3038461d00c9ce392baabd` | RIV wrap remains compatible |
| `recalculate_amounts_in_stock_entry` | `94a9334aa95c733351a31d3366b3f5fbe17e0509369655165eb88f28e6b38bb2` | RIV wrap remains compatible |
| `BuyingController.update_valuation_rate` | `d7f82c31e181a4bf62068a8ac76e1f8f6715acce4b3ab15c8a6f878c8f4ff88a` | UVR wrap remains compatible |
| `update_regional_item_valuation_rate` | `0148e05ecb21260fd810be4fd884e83947cc1df9899ced741c6b979acac065e4` | UVR wrap remains compatible |
| GL `make_entry` | `60cc26d9e2b3905c368fdbc438ae420f4767a0442251ab7efa8e5a92714e078b` | keyword-only `from_reversal` preserved and forwarded |
| `make_reverse_gl_entries` | `73502100f3b3cfa54a06027009fc9345ddba21d90784e0e5d7ee433fe561068e` | inspected; not wrapped |
| Stock Reconciliation `set_row_values_from_ledger` | `119522b367c4a061d6e932336c7ca58e3da862696b683a28b31f0e401c24aa87` | existing wrap remains compatible |
| Stock Reconciliation `recalculate_difference_amount_from_ledger` | `ec4ed61f278861b8e0976c12d96b4802cb10595b4549ab75ad9d791b603b0c02` | existing wrap remains compatible |
| Job Card `validate_work_order_status_for_return` | `bd7ba317ef0fcee0bcbeee28cd0813b59b667a3b0dd7a464ff111948b09e9a33` | 16.64 digest unchanged |
| SABB `get_transfer_rates` | `3575611ed400ccdd73ac19bd23e0d1da90ef2d08ade646e47b79b2e19187c0d1` | wrap skipped because Core source contains `docstatus` |
| RAL | `630e3bc1…` | inspected; existing behavior retained |
| LCV | `3722843a…` | inspected; existing behavior retained |
| Depreciation posting | `f99d8c75…` | inspected; existing behavior retained |
| Pattern A precision-loss original | `4ed33c31…` | inspected; existing behavior retained |

Live 16.64.2 runtime after bootstrap:

- GL `from_reversal` wrap installed
- Stock Reconciliation wrap installed
- Job Card wrap enabled; Core allows draft returns (`core_allows_draft True`). This is the existing 16.64 Core path, not the 16.60 evidence-based bypass
- Transfer-bundle wrap skipped because Core already filters draft bundles
- Manufacturing process-loss and zero-hour wrappers skipped because Core already implements the 16.62–16.64.2 costing behavior
- Core natively provides `StockEntry.get_additional_cost_split`

### 5. Guard changes and fail-closed behavior

Allow-list sets were not widened. ERPNext minor `16.64` and Frappe minor `16.68` were already present.

Files updated:

- `riv_rate_guard.py` — comments record 16.64.2 / 16.68.0 fingerprint equivalence with 16.64.1; Frappe 16.69 remains blocked
- `uvr_regional_guard.py` — same 16.64.2 / 16.68.0 comment update; Frappe 16.69 remains blocked
- `monkey_patches.py` — GL comments now cover 16.54.0–16.64.2; fingerprint `60cc26d9…` unchanged. Additional Cost wrap now installs a 16.60 shim when Core has no `get_additional_cost_split`
- `job_card_component_return/patch.py` — 16.64.2 revalidation comment; minors remain `16.62` / `16.63` / `16.64`
- `erpnext_compat_v1660/__init__.py` — costing skip comment now names 16.62.0–16.64.2

Fail-closed checks retained:

- ERPNext 16.65.x is not allow-listed
- Frappe 16.69.x is not allow-listed
- Fingerprint mismatch still blocks the wrap
- Unknown Job Card digests keep Core's own check
- Unsupported versions do not fall back silently to an unguarded Core path for the guarded methods

### 6. ERPNext 16.60.0 Additional Cost compatibility

Overlaying 5.9.x onto isolated ERPNext 16.60.0 exposed a real API gap. ERPNext 16.60.0 has `get_additional_cost_allocation` and does not have `get_additional_cost_split` or `split_by_weights`. The 5.9 transfer contract called `doc.get_additional_cost_split()`, so Material Transfer submit failed with `AttributeError`.

5.9.6 therefore:

- installs a 16.60 shim that rebuilds `(row, account, amount, base_amount)` from Core allocation
- uses Core `split_by_weights` when present, otherwise a running-total fallback
- applies the 16.64 exact document/SLE/GL Additional Cost contract only when Core source itself defines `get_additional_cost_split`

ERPNext 16.60 Core still posts proportional Additional Cost GL and can round a 205 cost to 206 on row totals. That Core posting is preserved. The 16.64 exact-split assertions are not forced onto 16.60.

The 16.60 manufacturing wrappers remain installed on isolated 16.60 (`skip_process_loss False`, `skip_zero_hour False`). The 16.60 Job Card evidence-based bypass remains enabled (`bypass_enabled True`, `core_allows_draft False`).

### 7. Preserved accounting behavior

- GL reversal still accepts and forwards keyword-only `from_reversal`
- RIV, UVR, RAL, LCV, and Core Repost behavior were not rewritten
- IRR rounding and deterministic repost were re-verified
- Known reconciliation scenario: reconciled `27062`, original `20000`, difference `7062`, GL debit/credit `7062 / 7062`, SLE `7062`
  - development voucher `MAT-RECO-2026-03030`
  - isolated voucher `MAT-RECO-2026-00019`

### 8. Development ERPNext 16.64.2 test results

Site: `development.localhost`  
ERPNext 16.64.2 / Frappe 16.68.0 / HRMS 16.60.3 / erpnext_extensions 5.9.6

Command form:

`bench --site development.localhost run-tests --module <module> --skip-before-tests`

| Suite | Ran | Passed | Failed | Errors | Skipped | Result |
|---|---:|---:|---:|---:|---:|---|
| `test_erpnext_16642_compat_v596` | 6 | 6 | 0 | 0 | 0 | OK |
| `test_gl_make_entry_from_reversal_v580` | 7 | 7 | 0 | 0 | 0 | OK |
| `test_riv_rate_first_preserve` | 20 | 18 | 0 | 2 | 0 | manufacturing-reference Server Script |
| `test_uvr_regional_guard` | 30 | 28 | 0 | 1 | 1 | Item series collision; no non-IRR company |
| `test_repost_accounting_ledger_compat` | 12 | 12 | 0 | 0 | 0 | OK |
| `test_pr_lcv_amount_preserving_vr_v5625` | 7 | 7 | 0 | 0 | 0 | OK |
| `test_irr_residual_classification` | 27 | 27 | 0 | 0 | 0 | OK |
| `test_repost_determinism` | 2 | 2 | 0 | 0 | 0 | OK; 27062 / 20000 / 7062 and GL 7062/7062 |
| `test_sr_gl_and_avg_rate_determinism` | 4 | 3 | 0 | 0 | 1 | `MAT-RECO-2026-00262` not on site |
| `test_sr_header_hard_patch` | 5 | 5 | 0 | 0 | 0 | OK |
| `test_pr_legacy_uvr_float_v5528` | 11 | 11 | 0 | 0 | 0 | OK |
| `test_transfer_bundle_draft_rate` | 10 | 10 | 0 | 0 | 0 | OK |
| `test_negative_additional_cost_policy` | 12 | 10 | 0 | 1 | 1 | manufacture positive-cost blocked by manufacturing-reference rule; ERPNext test company/item skip |
| `test_transfer_additional_cost` | 18 | 16 | 1 | 0 | 1 | Stock Settings valuation method is Moving Average, test expected FIFO; non-IRR company skip |
| `test_stock_entry_gl_delegation` | 8 | 7 | 0 | 1 | 0 | UOM Conversion Factor duplicate `MAT-UOM-CNV-00236` |
| `test_riv_valuation_integrity` | 33 | 24 | 0 | 9 | 0 | manufacturing-reference Server Script |
| Job Card `run_all` | 20 | 19 | 0 | 0 | 1 | canary `PO-JOB10492` is Completed |
| `test_process_loss_qty_v5812` | 19 | 19 | 0 | 0 | 0 | OK; wrappers skipped |
| `test_zero_hour_rate_v5812` | 13 | 13 | 0 | 0 | 0 | OK; wrappers skipped |
| `test_transfer_no_cost_gl_and_fractional_repost` | 6 | 6 | 0 | 0 | 0 | OK after Additional Cost scoping |
| `test_material_transfer_same_stock_account` | 8 | 8 | 0 | 0 | 0 | OK |
| `test_mfg_neg_addl_component_scrap_v571` | 26 | 26 | 0 | 0 | 0 | OK |
| `test_native_transfer_gl_sync_v5546` | 10 | 10 | 0 | 0 | 0 | OK |
| `test_i4_material_transfer_lifecycle` | 10 | 9 | 0 | 1 | 0 | manufacturing-reference Server Script |
| `test_manufacture_expense_account_v5712` | 21 | 21 | 0 | 0 | 0 | OK |
| `test_runtime_bootstrap_threads` | 2 | 2 | 0 | 0 | 0 | OK |
| `test_batch_pool_posting_date` | 7 | 7 | 0 | 0 | 0 | OK |
| `test_batch_qty_aggregation_v5829` | 26 | 25 | 1 | 0 | 0 | live bundle already aggregated `[-1976.0]` vs expected `[-793.0, -1183.0]` |
| `test_corrective_cost_zerodiv_v586` | 9 | 9 | 0 | 0 | 0 | OK on the correct module path |
| `test_irr_err_je_rounding_v5842` | 19 | 19 | 0 | 0 | 0 | OK |
| `test_depr_posting_guard_v5817` direct loader | 9 | 9 | 0 | 0 | 0 | OK; first `run-tests` hit UOM duplicate during ERPNext record preload |
| `test_ads_integrity_monitor` | 17 | 17 | 0 | 0 | 0 | OK |
| `test_ads_integrity_v5834` | 16 | 16 | 0 | 0 | 0 | OK |
| `test_ads_duplicate_rows_v5833` | 14 | 14 | 0 | 0 | 0 | OK |
| `test_fixed_asset_reconciliation_v5826` | 25 | 22 | 3 | 0 | 0 | live site data no longer matches hardcoded Refrigerator / Asset 3667 / furniture difference |
| `test_fixed_asset_reconciliation_actions_v5826` | 19 | 19 | 0 | 0 | 0 | OK |
| `test_facility_balance_report_v5827` | 25 | 24 | 0 | 0 | 1 | second company missing |
| `test_pm_balance_report_redesign_v5825` | 11 | 11 | 0 | 0 | 0 | OK |
| `test_leave_application_overlap_v5823` | 10 | 10 | 0 | 0 | 0 | OK |

#### Classification of development failures

None of the development failures above were introduced as ERPNext 16.64.2 incompatibilities.

1. Live Server Script / manufacturing configuration: `ثبت سند از نوع Manufacture/Material Transfer for Manufacture بدون مرجع تولید مجاز نیست` from `manufacturing_extension.rules.job_card_flow.require_manufacturing_reference`. Server Scripts were left enabled.
2. Environment / fixture limitations: Item series `STO-ITEM-2026-00011`, UOM Conversion Factor duplicates, missing non-IRR company, missing known SR voucher, Job Card canary Completed, facility second company missing.
3. Live site configuration: Stock Settings `valuation_method` is Moving Average.
4. Live site data: batch bundle already aggregated; Fixed Asset Reconciliation hardcoded expectations no longer match current assets.

Server Scripts were not disabled. Assertions were not weakened. Accounting fixtures were not rewritten to obtain passes.

### 9. Isolated ERPNext 16.60.0 regression results

Bench: `/workspace/development/frappe-bench-1660`  
Site: `ee1660.localhost`  
ERPNext 16.60.0 / Frappe 16.60.2 / HRMS 16.60.0

The isolated EE tree was backed up, overlaid with 5.9.6, tested, then restored to the previous dirty 5.8.40 tree. HRMS remained 16.60.0.

Command form:

`bench --site ee1660.localhost run-tests --module <module> --skip-before-tests`

| Suite | Ran | Passed | Failed | Errors | Skipped | Result |
|---|---:|---:|---:|---:|---:|---|
| `test_erpnext_16642_compat_v596` | 6 | 4 | 0 | 0 | 2 | OK; 16.64.2-only live fingerprint and reservation tests skipped |
| `test_gl_make_entry_from_reversal_v580` | 7 | 6 | 0 | 1 | 0 | first Asset account `Debtors - E16` requires Party Type and Party |
| `test_riv_rate_first_preserve` | 20 | 20 | 0 | 0 | 0 | OK after the 16.60 Additional Cost shim |
| `test_uvr_regional_guard` | 30 | 30 | 0 | 0 | 0 | OK |
| `test_repost_accounting_ledger_compat` | 12 | 12 | 0 | 0 | 0 | OK |
| `test_pr_lcv_amount_preserving_vr_v5625` | 7 | 7 | 0 | 0 | 0 | OK |
| `test_irr_residual_classification` | 27 | 27 | 0 | 0 | 0 | OK |
| `test_repost_determinism` | 2 | 2 | 0 | 0 | 0 | OK; 27062 / 20000 / 7062 and GL 7062/7062 |
| `test_sr_gl_and_avg_rate_determinism` | 4 | 3 | 0 | 0 | 1 | known voucher skip, same as first isolated run |
| `test_sr_header_hard_patch` | 5 | 5 | 0 | 0 | 0 | OK |
| `test_pr_legacy_uvr_float_v5528` | 11 | 11 | 0 | 0 | 0 | OK |
| `test_transfer_bundle_draft_rate` | 10 | 10 | 0 | 0 | 0 | OK; wrap installed because 16.60 Core lacks `docstatus` |
| `test_process_loss_qty_v5812` | 19 | 19 | 0 | 0 | 0 | OK; 16.60 wrappers installed |
| `test_zero_hour_rate_v5812` | 13 | 13 | 0 | 0 | 0 | OK; 16.60 wrappers installed |
| Job Card `run_all` | 20 | 19 | 0 | 0 | 1 | `PO-JOB10492` missing; `bypass_enabled true` |
| `test_material_transfer_same_stock_account` | 8 | 7 | 0 | 0 | 1 | OK |
| `test_transfer_no_cost_gl_and_fractional_repost` | 6 | 5 | 1 | 0 | 0 | 16.64 assertion expects row Additional Cost sum 205; 16.60 Core allocates 206 |
| `test_transfer_additional_cost` | 18 | 2 | 15 | 1 | 0 | 16.64 exact-split tamper/GL assertions; non-IRR `Standard Buying` duplicate during ERPNext test bootstrap |

The first isolated RIV run, before the 16.60 shim, reported 20 ran / 16 passed / 4 errors, all `AttributeError: get_additional_cost_split`. After the shim, RIV passed 20/20.

`test_transfer_additional_cost` and the Additional Cost case in `test_transfer_no_cost_gl_and_fractional_repost` are 16.64 contract tests. They are not in the isolated 16.60 minimum list. After the 16.60 contract was scoped to Core-native split, those 16.64 assertions fail on 16.60 Core proportional rounding. 16.60 transfer submit no longer raises `AttributeError`.

### 10. Migration and build

Development site only:

- `bench --site development.localhost migrate` completed. DocType, fixture, dashboard, and customization sync ran. Installed extension version after migrate is `5.9.6`.
- Unrelated infrastructure noise: `flow-server` socket `chmod` traceback during `after_migrate`; orphaned DocType warnings belong to other installed apps.
- `bench build --app erpnext_extensions` completed. A later rebuild after the Additional Cost shim also completed (`esbuild` 131.791 ms).
- Desk `/desk` redirected to login with HTTP 200 on `/login`. Extension JS/CSS assets used by Desk returned HTTP 200.
- Production was not migrated.

Isolated 16.60 migrate/build was not required for the Python overlay used in regression. Isolated installed-app metadata therefore still reports 5.8.40 after the tree was restored.

### 11. Known limitations and outstanding risks

- Development RIV manufacture / MTFM cases remain blocked by the live manufacturing-reference Server Script.
- Isolated GL reversal has one fixture limitation: `Debtors - E16` requires Party Type and Party.
- Isolated 16.64 Additional Cost contract tests do not pass on ERPNext 16.60 Core proportional rounding. 16.60 Core posting is preserved on purpose.
- Development Frappe 16.69.1 is not a verified corresponding Frappe for this release. Verification used Frappe 16.68.0.
- Isolated 16.60 regression used a source overlay. Isolated migrate was not run.
- Isolated test vouchers remain on `ee1660.localhost`.
- Full ERPNext Core Stock Entry suite was not rerun for this 16.64.2 release.
- Production was not migrated, and this release was not pushed, tagged, merged, or deployed.

### 12. Production data

No production site was migrated. No production data was modified during this release preparation.
