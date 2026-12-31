# erpnext_extensions 5.8.40 — ERPNext 16.64.1 compatibility

> Current policy correction: erpnext_extensions **5.9.6** supports ERPNext **16.64.2** only. The 16.60.0 support described in this historical 5.8.40 note is not current support.

## 1. Release overview

Release **5.8.40** adds verified compatibility for **ERPNext 16.64.1** /
**Frappe 16.68.0** and keeps **ERPNext 16.60.0** allow-list entries,
fingerprints, and 16.60 manufacturing / Job Card capability paths.

Application version: `erpnext_extensions.__version__ == "5.8.40"`.

This document records development implementation, migration, build, and
regression validation. Production was not migrated, deployed, tagged, or
pushed.

The live 16.64.1 site failed closed before this release because Frappe
**16.68** was missing from the RIV / UVR / GL allow-lists. Guarded ERPNext
method bodies on 16.64.1 are identical to 16.64.0. The version gate was the
blocker; fingerprints were not widened.

There is no `5.8.39` release of this app. The previous committed version on
this branch is **5.8.38**.

## 2. ERPNext 16.64.1 compatibility

Verified against tagged Core sources `v16.64.1` and the live development
runtime:

| Component | Version | Commit / tag |
|---|---|---|
| ERPNext | **16.64.1** | `3eb2a9435466` / `v16.64.1` |
| Frappe | **16.68.0** | `1e59ebb81219` / `v16.68.0` |
| HRMS | **16.60.3** | `5853ecbd9564` / `v16.60.3` |

ERPNext 16.64.1 is **264** commits after 16.64.0. Guarded methods used by this
app are AST-identical between those tags:

- RIV `update_rate_on_stock_entry` / `recalculate_amounts_in_stock_entry`
- UVR `update_valuation_rate` and the regional stub
- GL `make_entry` (keyword-only `from_reversal`) and `make_reverse_gl_entries`
- Stock Reconciliation `set_row_values_from_ledger` /
  `recalculate_difference_amount_from_ledger`
- Job Card `validate_work_order_status_for_return`
- Manufacturing costing helpers, additional-cost helper, and Work Order
  operating-cost helper
- RAL module `repost` and RIV `repost_sl_entries`

Non-guarded 16.64.1 Core changes were inspected and left to Core:

- serial/batch reconciliation and stale outgoing-rate handling in the stock
  ledger
- transfer-bundle draft filtering (`get_transfer_rates` now reads
  `docstatus`)
- Stock Reconciliation bundle validation and quantity rounding
- Stock Entry additional-cost account validation and future batch quantity
- Purchase Receipt / Purchase Invoice billing helpers
- Work Order / Job Card overproduction helpers
- RIV freeze-message wording
- reverse-depreciation flag scoped to the reverse Journal Entry submit

Frappe 16.67.1 → 16.68.0 is a large framework bump (**485** commits). The Iran
guards do not fingerprint Frappe method bodies; they require an explicit
Frappe major.minor. **16.68** was added only after live 16.68.0 bootstrap
and fingerprint checks passed. Frappe **16.69** remains blocked.

HRMS 16.60.3 declares `frappe >=16.60.0,<17.0.0` and
`erpnext >=16.50.0,<17.0.0`. The installed 16.64.1 stack is inside those
bounds. Full HRMS payroll suites were not re-run.

## 3. Continued ERPNext 16.60.0 support

ERPNext **16.60** remains on the RIV, UVR, and GL `make_entry` allow-lists.
Existing 16.60 fingerprints are unchanged.

Validation used the isolated bench
`/workspace/development/frappe-bench-1660` so the development site stayed
on ERPNext 16.64.1 / Frappe 16.68.0.

| Component | Isolated 16.60 runtime |
|---|---|
| ERPNext | **16.60.0** (`886ab6a` / `v16.60.0`) |
| Frappe | **16.60.2** (`2df0425` / `v16.60.2`) |
| HRMS | **16.60.0** (`1b2d7e034` / `v16.60.0`) |
| erpnext_extensions | **5.8.40** overlay of the release candidate |
| Site | `ee1660.localhost` |

HRMS **16.60.3** cannot install on ERPNext 16.60.0. The isolated runtime
therefore used HRMS **16.60.0**.

Live 16.60 fingerprints matched the declared 16.60 allow-list:

| Method | Live 16.60 digest | Matches declared |
|---|---|---|
| RIV `update_rate_on_stock_entry` | `26fc3443…` | yes |
| RIV `recalculate_amounts_in_stock_entry` | `94a9334a…` | yes |
| UVR `update_valuation_rate` | `d7f82c31…` | yes |
| UVR regional stub | `0148e05e…` | yes |
| GL `make_entry` | `60cc26d9…` | yes; keyword-only `from_reversal` |
| `make_reverse_gl_entries` | `d1027ce2…` | expected 16.60 body; not wrapped |
| Job Card `validate_work_order_status_for_return` | `9c50bb7b…` | yes; EE bypass enabled |
| SR `recalculate_difference_amount_from_ledger` | `ec4ed61f…` | identical to 16.64 |
| SR `set_row_values_from_ledger` | `5b39ff7d…` | 16.60 body |

After isolated migrate and bootstrap: Iran wrappers installed, manufacturing
wrappers installed, Job Card bypass **enabled**, transfer-bundle draft wrap
**enabled** because 16.60 Core does not yet filter draft bundles.

The isolated EE tree was restored to its pre-validation dirty checkout after
the suite run. Isolated source currently reports `__version__` `5.8.31`.
Isolated site metadata may still show `5.8.40` from the overlay migrate.
The development site was not downgraded.

## 4. Exact Frappe and HRMS versions

| Target | Frappe | HRMS |
|---|---|---|
| ERPNext 16.64.1 (tested) | 16.68.0 | 16.60.3 |
| ERPNext 16.60.0 (isolated runtime tested) | 16.60.2 | 16.60.0 |

Frappe **16.68** was added to the RIV/UVR Frappe allow-lists after live
16.68.0 validation. Frappe 16.60–16.67 remain listed except the previously
excluded gaps. ERPNext **16.65** remains blocked. Frappe **16.69** remains
blocked.

## 5. Compatibility guard and fingerprint changes

Allow-list expansion was done only after tagged-source comparison and live
fingerprint checks. ERPNext minor **16.64** already covered 16.64.1; the
missing gate was Frappe **16.68**.

| Guard | ERPNext 16.64 | Frappe 16.68 | Fingerprints vs 16.64.0 / 16.60.0 |
|---|---|---|---|
| RIV `update_rate_on_stock_entry` | already listed | added | `26fc3443…` identical |
| RIV `recalculate_amounts_in_stock_entry` | already listed | added | `94a9334a…` identical |
| UVR `update_valuation_rate` | already listed | added | `d7f82c31…` identical |
| UVR regional stub | already listed | added | `0148e05e…` identical |
| GL `make_entry` | reuses RIV lists | reuses RIV lists | `60cc26d9…` identical; keyword-only `from_reversal` |
| Pattern A precision-loss | reuses RIV lists | reuses RIV lists | `4ed33c31…` identical |
| Job Card component-return wrap | **not** added | n/a | live digest `bd7ba317…` remains unsupported; wrap stays fail-closed |
| Manufacturing `erpnext_compat_v1660` | capability skip | n/a | 16.64.1 costing bodies identical to 16.64.0; CW/GQ/WO/AAC skip |
| Transfer-bundle draft wrap | skip when Core source contains `docstatus` | n/a | 16.64.1 Core now filters drafts; wrap not applied |

`make_reverse_gl_entries` is called, not wrapped. Live 16.64.1 digest
`73502100…` is identical to 16.64.0 and differs from 16.60 `d1027ce2…`.
EE does not replace that Core method.

`monkey_patches.py` was not edited in this release. The GL wrap reuses the
RIV allow-lists, so adding Frappe 16.68 there is sufficient for bootstrap.

Unsupported versions remain fail-closed. Guard tests assert ERPNext 16.65
and Frappe 16.69 are blocked, and that 16.60 remains allowed.

Live audit guards after migrate and after the post-validation reconfirm:

- Development 16.64.1 / Frappe 16.68.0: RIV, UVR, `make_entry`, and
  precision-loss guards **pass**. Iran wrappers installed. Manufacturing
  wrappers **skipped** (CW/GQ/WO/AAC). JC bypass **disabled**. Transfer wrap
  **skipped**.
- Isolated 16.60.0: RIV, UVR, and `make_entry` guards **pass**. Iran
  wrappers installed. Manufacturing wrappers **installed**. JC bypass
  **enabled**. Transfer wrap **enabled**.

## 6. GL / RIV / UVR / RAL changes

v5.8.0 GL reversal work is unchanged in behaviour:

- Iran `general_ledger.make_entry` wrapper still forwards keyword-only
  `from_reversal`.
- `make_reverse_gl_entries` still runs through Core.
- RIV post-repost IRR pipeline still runs only after RIV status `Completed`.
- RAL post-repost IRR pipeline still wraps module-level `repost`.

The Stock Reconciliation ledger-row wrap from the 16.60–16.64 correction
remains installed on both runtimes. Core Repost is not rewritten.

Live 16.64.1 determinism after RIV of a fractional Stock Reconciliation
with prior stock restored integer IRR amounts **27062 / 20000 / 7062**,
GL debit/credit **7062/7062**, and SLE movement **7062**. The same
integers were restored on isolated 16.60.0.

## 7. Repost and accounting integrity validation

Authoritative 16.64.1 accounting counts below are the release-candidate
reconfirm with committed `monkey_patches.py` (user WIP left unrestored
during that reconfirm, then put back). The earlier full-suite run on the
dirty working tree produced the same GL / RIV / UVR / RAL / LCV results.

- `test_gl_make_entry_from_reversal_v580`: **7 passed**. Live Core
  fingerprint allow-listed; keyword-only `from_reversal` forwarded.
- `test_riv_rate_first_preserve`: **20 ran, 18 passed, 2 errors**.
  `test_lcv_amount_preserved_through_riv` passed.
- `test_uvr_regional_guard`: **30 passed**, including LCV integer valuation
  rate.
- `test_repost_accounting_ledger_compat`: **12 passed**.
- `test_pr_lcv_amount_preserving_vr_v5625`: **7 passed**.
- `test_irr_residual_classification`: **27 passed**.
- `test_repost_determinism`: **2 passed**.
- `test_sr_gl_and_avg_rate_determinism`: **3 passed, 1 skipped**.
- Live RIV / UVR / GL / precision-loss asserts and bootstrap: **pass**.

The two RIV errors are Server Script interference, not an EE regression:

- `test_manufacture_with_additional_cost_preserves`
- `test_mtfm_preserves_through_riv`

Both failed while executing live Server Script
`Mandatory Manufacturing Reference` (`SyntaxError: format is an unsafe
attribute`). The script was left enabled.

Isolated 16.60.0 accounting suites passed, with one official GL error
described in section 11. Independent reverse of a non-receivable pair was
not re-posted as a separate Journal Entry on this run; the official
`from_reversal` wrapper tests passed except for that chart-order fixture.

No cancelled-GL-without-replacement case appeared in the determinism or
SR GL suites. Debit and credit remained balanced. IRR integer amounts and
residuals remained correct.

## 8. Manufacturing and Job Card compatibility

On live 16.64.1:

- `test_process_loss_qty_v5812`: **19 passed**. Core already handles Job
  Card process loss; EE wrappers skipped.
- `test_zero_hour_rate_v5812`: **13 passed**. Core already applies the
  zero-hour / `legacy_rate` path; EE wrappers skipped.
- `test_corrective_cost_zerodiv_v586`: **9 passed**.
- Job Card `run_all`: **16 ran, 15 passed, 1 skipped**. `bypass_enabled`
  was `false`. Live Core digest is `bd7ba317…`.

Core 16.64.1 Job Card return behaviour, identical to 16.64.0 and different
from 16.60.0:

- Draft Job Card return while Work Order is In Process: **allowed by Core**.
- Submitted Job Card return while Work Order is In Process: **blocked by
  Core**.
- Submitted or draft Job Card return after Work Order Completed or Closed:
  **allowed by Core**.
- Return with no Job Card while Work Order is In Process: **blocked by
  Core**.

That is not equivalent to the EE 16.60 wrap. Enabling the wrap on 16.64.1
would re-impose EE eligibility checks on Core-legal draft Job Card returns.
The wrap therefore stays **fail-closed**. The 16.60 digest remains
allow-listed; isolated 16.60 Job Card tests passed with the bypass enabled.

Limitation on 16.64.1: returns against a submitted Job Card while the Work
Order is In Process still follow Core and stay blocked until the Work Order
is Completed or Closed.

## 9. Migration results

### Development site `development.localhost` (ERPNext 16.64.1)

```text
bench --site development.localhost migrate
```

**Result:** exit 0. DocType sync completed for installed apps, including
`erpnext_extensions`. Fixture, dashboard, customization, language, and
portal-menu sync completed. Installed Application rows refreshed to Frappe
16.68.0, ERPNext 16.64.1, HRMS 16.60.3, erpnext_extensions 5.8.40.

Executed framework patches during this migrate:

- `frappe.patches.v17_0.convert_user_restrict_ip_to_cidr`
- `frappe.patches.v17_0.set_owner_of_contacts_linked_to_users`
- `frappe.patches.v16_0.seed_naming_rule_series`
- `frappe.patches.v17_0.add_reference_index_to_integration_request`
- `erpnext.patches.v16_0.recalculate_purchase_receipt_billing_without_receipt_neutral_debit_notes`

No new erpnext_extensions schema patch was introduced. Unrelated
`flow-server` socket `chmod` noise during `after_migrate` is an environment
issue. Search-index rebuild was queued. No production site was migrated.

### Isolated site `ee1660.localhost` (ERPNext 16.60.0)

```text
bench --site ee1660.localhost migrate
```

**Result:** exit 0. Same unrelated `flow-server` socket noise. Installed
Application rows at validation time: Frappe 16.60.2, ERPNext 16.60.0,
HRMS 16.60.0, erpnext_extensions 5.8.40.

## 10. Build results

```text
bench build --app erpnext_extensions
```

**Development result:** exit 0. Assets linked. esbuild for
`erpnext_extensions` completed in **271.154 ms**. Translations compiled.
Python imports succeeded:

```text
erpnext_extensions.__version__ == "5.8.40"
frappe 16.68.0 / erpnext 16.64.1 / hrms 16.60.3
```

Hooks loaded (`doc_events` present, scheduler present, bootstrap on
`before_request` / `after_migrate`). Cache cleared.

**Isolated 16.60 result:** exit 0. esbuild completed in **125.964 ms**.
Imports succeeded on Frappe 16.60.2 / ERPNext 16.60.0 / HRMS 16.60.0.

## 11. Regression test results

Assertions were not weakened. Live Server Scripts were not disabled.
Business rules were not changed to obtain passes.

### 11.1 Development ERPNext 16.64.1 / Frappe 16.68.0

| Suite | Ran | Passed | Failed | Errors | Skipped |
|---|---:|---:|---:|---:|---:|
| `test_gl_make_entry_from_reversal_v580` | 7 | 7 | 0 | 0 | 0 |
| `test_riv_rate_first_preserve` | 20 | 18 | 0 | 2 | 0 |
| `test_uvr_regional_guard` | 30 | 30 | 0 | 0 | 0 |
| `test_repost_accounting_ledger_compat` | 12 | 12 | 0 | 0 | 0 |
| `test_pr_lcv_amount_preserving_vr_v5625` | 7 | 7 | 0 | 0 | 0 |
| `test_irr_residual_classification` | 27 | 27 | 0 | 0 | 0 |
| `test_repost_determinism` | 2 | 2 | 0 | 0 | 0 |
| `test_sr_gl_and_avg_rate_determinism` | 4 | 3 | 0 | 0 | 1 |
| `test_sr_header_hard_patch` | 5 | 5 | 0 | 0 | 0 |
| `test_pr_legacy_uvr_float_v5528` | 11 | 11 | 0 | 0 | 0 |
| `test_transfer_bundle_draft_rate` | 5 | 5 | 0 | 0 | 0 |
| `test_runtime_bootstrap_threads` | 2 | 2 | 0 | 0 | 0 |
| `test_batch_pool_posting_date` | 7 | 7 | 0 | 0 | 0 |
| `test_batch_qty_aggregation_v5829` | 26 | 26 | 0 | 0 | 0 |
| `test_process_loss_qty_v5812` | 19 | 19 | 0 | 0 | 0 |
| `test_zero_hour_rate_v5812` | 13 | 13 | 0 | 0 | 0 |
| `test_corrective_cost_zerodiv_v586` | 9 | 9 | 0 | 0 | 0 |
| Job Card component return `run_all` | 16 | 15 | 0 | 0 | 1 |
| `test_depr_posting_guard_v5817` (direct loader) | 9 | 9 | 0 | 0 | 0 |
| `test_ads_integrity_monitor` | 17 | 17 | 0 | 0 | 0 |
| `test_ads_integrity_v5834` | 16 | 16 | 0 | 0 | 0 |
| `test_ads_duplicate_rows_v5833` | 14 | 14 | 0 | 0 | 0 |
| `test_fixed_asset_reconciliation_v5826` | 25 | 23 | 2 | 0 | 0 |
| `test_fixed_asset_reconciliation_actions_v5826` | 19 | 19 | 0 | 0 | 0 |
| `test_facility_balance_report_v5827` | 25 | 24 | 0 | 0 | 1 |
| `test_pm_balance_report_redesign_v5825` | 11 | 11 | 0 | 0 | 0 |
| `test_leave_application_overlap_v5823` | 10 | 10 | 0 | 0 | 0 |
| **Unittest total executed** | **368** | **361** | **2** | **2** | **3** |

Additional executed checks that are not Frappe `run-tests` modules:

| Check | Result |
|---|---|
| `pytest test_other_paid_leave_payment_days.py` | **10 passed** |
| MCA `run_accounting_suite` | **11 ran, 6 passed, 5 failed** |

Release-candidate reconfirm of the compatibility-critical suites, with
committed `monkey_patches.py`: **157 ran, 153 passed, 0 failed, 2 errors,
2 skipped**. Same two RIV Server Script errors.

Skips:

- SR GL `test_known_voucher_has_gl_if_present`: live voucher not used.
- Job Card canary `PO-JOB10492` is Completed.
- Facility `test_company_isolation`: second company `PM CrossCo Test B` is
  missing.

FAR failures are mutable live-site data, not 5.8.40 code changes:

- `test_08_asset_cost_without_gl_posting`: account `121002` difference is
  now `0`.
- `test_summary_and_furniture_gap`: furniture difference is now
  `-10526105025` versus the hardcoded `24860194975`.

MCA failures used `_company()`, which selected `_AUD IRR Company` with
`enable_perpetual_inventory = 0`. Material Receipt posted SLE `500000` and
no GL, so the IRR ledger contract failed closed. That is an isolated
fixture/company-selection issue, not a missing GL on the perpetual Espad
company used by the determinism suites.

`bench run-tests` for `test_depr_posting_guard_v5817` did not execute the
nine tests: ERPNext test-record preload hit
`Duplicate entry 'MAT-UOM-CNV-00238'`. The same nine tests passed with the
direct unittest loader.

### 11.2 Isolated ERPNext 16.60.0 runtime

| Suite | Ran | Passed | Failed | Errors | Skipped |
|---|---:|---:|---:|---:|---:|
| `test_riv_rate_first_preserve` | 20 | 20 | 0 | 0 | 0 |
| `test_uvr_regional_guard` (after isolated supplier fixture) | 30 | 30 | 0 | 0 | 0 |
| `test_gl_make_entry_from_reversal_v580` | 7 | 6 | 0 | 1 | 0 |
| `test_repost_accounting_ledger_compat` | 12 | 12 | 0 | 0 | 0 |
| `test_pr_lcv_amount_preserving_vr_v5625` | 7 | 7 | 0 | 0 | 0 |
| `test_irr_residual_classification` | 27 | 27 | 0 | 0 | 0 |
| `test_repost_determinism` | 2 | 2 | 0 | 0 | 0 |
| `test_sr_gl_and_avg_rate_determinism` | 4 | 3 | 0 | 0 | 1 |
| `test_sr_header_hard_patch` | 5 | 5 | 0 | 0 | 0 |
| `test_pr_legacy_uvr_float_v5528` | 11 | 11 | 0 | 0 | 0 |
| `test_process_loss_qty_v5812` | 19 | 19 | 0 | 0 | 0 |
| `test_zero_hour_rate_v5812` | 13 | 13 | 0 | 0 | 0 |
| Job Card component return `run_all` | 16 | 15 | 0 | 0 | 1 |
| **Total executed** | **173** | **170** | **0** | **1** | **2** |

16.60 notes:

- First UVR run: **30 ran, 29 passed, 1 error**.
  `test_pi_update_stock_integerizes` selected internal supplier
  `_Test Internal Supplier 2`, which was allowed only for
  `_Test Company with perpetual inventory`. After adding
  `EE 1660 Test Co` to that isolated supplier, the suite rerun was
  **30 passed**. Development-site data was not changed.
- GL `test_make_reverse_gl_entries_accepts_from_reversal_path` selects the
  first two Asset accounts. On the isolated Standard chart those accounts
  include `Debtors - E16`, which requires Party Type and Party. This is a
  fixture/chart-order limitation, not a `from_reversal` TypeError.
- SR GL skip: `MAT-RECO-2026-00262` is not on the isolated site.
- Job Card canary `PO-JOB10492` is missing. N35 passed with
  `bypass_enabled: true`.

### Not run

- Full HRMS payroll suites.
- Full `erpnext_extensions` test discovery.
- Facility / Petty / Fixed Asset / depreciation suites on the isolated
  16.60 site. Those suites depend on development-site business data.
- Dedicated live LCV submit/cancel cycle. LCV coverage in this release is
  the UVR integer-rate test, the LCV amount-preserving suite, and LCV
  amount preserved through RIV.
- Production migrate, deploy, tag, or push.

## 12. Known limitations

- Two RIV Manufacture fixtures remain blocked by live Server Script
  `Mandatory Manufacturing Reference`.
- Isolated 16.60 GL suite is 6/7 because the official reverse test picks
  `Debtors` on a Standard chart.
- Job Card EE bypass remains **disabled** on 16.62–16.64.1. Submitted Job
  Card returns while the Work Order is In Process stay blocked by Core.
- Committed `get_accounting_ledger_preview` still calls
  `stock_controller.get_columns` without `masked_fields`. Live 16.60.0 and
  16.64.1 Core require that argument, so preview currently raises
  `TypeError`. This signature already existed on 16.60.0 and 16.64.0; it is
  not introduced by 16.64.1. Unrelated working-tree WIP addresses preview
  and is not part of this release.
- FAR assertions that hardcode live Espad balances fail when those
  balances change.
- MCA accounting suite selects the first IRR company; `_AUD IRR Company`
  currently has perpetual inventory disabled.
- Transfer-bundle draft wrap is correctly skipped on 16.64.1 because Core
  now filters draft outward bundles. 16.60 still needs the wrap.
- Full HRMS payroll was not re-run.
- User working-tree files listed in section 13 remain unstaged.

## 13. Upgrade instructions and prerequisites

1. Back up the site.
2. For ERPNext **16.64.1**, use Frappe **16.68.0** (this validation) and
   HRMS **16.60.3**. ERPNext declares `frappe >=16.60.0,<17.0.0`.
3. Sites remaining on ERPNext **16.60.0** should use Frappe **16.60.x** and
   HRMS **16.60.0**. HRMS 16.60.3 is not compatible with ERPNext 16.60.0.
4. Update `erpnext_extensions` to **5.8.40**.
5. On a non-production site: `bench --site <site> migrate`.
6. `bench build --app erpnext_extensions`.
7. Clear cache and restart workers so Iran monkey patches, including the
   SR ledger-row wrap, reload.
8. Confirm `erpnext_extensions.__version__ == "5.8.40"`.
9. Confirm RIV / UVR / GL bootstrap succeeds on the target Frappe minor.
   Frappe 16.68 is now allow-listed; Frappe 16.69 is not.
10. Do **not** migrate or deploy production from this development commit
    without a separate authorization.

Unstaged working-tree files that are **not** part of this release:

- `erpnext_extensions/desktop_icon/petty_management.json`
- `erpnext_extensions/iran_accounting/domain/standalone_return_valuation.py`
- `erpnext_extensions/iran_accounting/integration/monkey_patches.py`
- `erpnext_extensions/iran_accounting/tests/test_stock_entry_gl_delegation.py`
- untracked FY1405 / Production ADS reports, `RELEASE_5_8_29.md`,
  `desk_timeline_lazy`, sold-out batch test, and production JSON dumps

## Implemented vs tested vs unverified

| Item | Status |
|---|---|
| Version 5.8.40 | Implemented and verified |
| ERPNext 16.64.1 / Frappe 16.68.0 runtime | Tested; unittest total 368 ran, 361 passed, 2 failed, 2 errors, 3 skipped |
| ERPNext 16.60.0 runtime | Isolated bench tested; 173 ran, 170 passed, 1 error, 2 skipped |
| RIV / UVR / GL `from_reversal` / RAL / LCV amount suites | Tested on 16.64.1 and isolated 16.60.0 |
| Live LCV submit/cancel cycle | **Unverified** as a dedicated voucher cycle |
| Job Card wrap on 16.60 | Enabled; isolated tests passed |
| Job Card wrap on 16.64.1 | Fail-closed by design; Core draft-JC early-return is not EE-equivalent |
| Manufacturing 16.60 wrappers | Installed on isolated 16.60; skipped on 16.64.1 because Core already contains the fixes |
| Accounting ledger preview `masked_fields` | Pre-existing committed limitation; **not fixed** in this release |
| HRMS payroll | Dependency bounds checked; payroll suites **not run** |
| Production | Not migrated, not deployed |
