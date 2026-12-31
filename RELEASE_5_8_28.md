# erpnext_extensions 5.8.28 — ERPNext 16.64.0 compatibility

> Current policy correction: erpnext_extensions **5.9.6** supports ERPNext **16.64.2** only. The 16.60.0 support described in this historical 5.8.28 note is not current support.

## 1. Release overview

Release **5.8.28** adds verified compatibility for **ERPNext 16.64.0** /
**Frappe 16.67.1** and keeps **ERPNext 16.60.0** allow-list entries,
fingerprints, and 16.60 manufacturing capability paths.

Application version: `erpnext_extensions.__version__ == "5.8.28"`.

This document records the implementation validation and the later pre-push
audit. Neither step deploys, tags, pushes, or migrates production.

Release commit: `2fc6ae05d61b1987d20d8bbe0becf5297339ba1e`.
The audit updates only these notes.

## 2. ERPNext 16.64.0 compatibility

Verified against the live development runtime and tagged Core sources
`v16.64.0`:

| Component | Version | Commit / tag |
|---|---|---|
| ERPNext | **16.64.0** | `d22758970c` / `v16.64.0` |
| Frappe | **16.67.1** | `ecba56a120` / `v16.67.1` |
| HRMS | **16.60.3** | `5853ecbd9` / `v16.60.3` |

HRMS 16.60.3 declares `frappe >=16.60.0,<17.0.0` and `erpnext >=16.50.0,<17.0.0`.
The installed stack is inside those bounds. Full HRMS payroll suites were not
re-run on this release.

RIV / UVR / GL `make_entry` fingerprints on live 16.64.0 matched the existing
16.60.0 allow-listed digests. The version gate was the blocker; fingerprints
were not widened.

## 3. Continued ERPNext 16.60.0 support

ERPNext **16.60** remains on the RIV, UVR, and GL `make_entry` allow-lists.
Existing 16.60 fingerprints are unchanged.

The pre-push audit provisioned an isolated bench at
`/workspace/development/frappe-bench-1660` so the development site stayed on
ERPNext 16.64.0 / Frappe 16.67.1.

| Component | Isolated 16.60 runtime |
|---|---|
| ERPNext | **16.60.0** (`886ab6ae` / `v16.60.0`) |
| Frappe | **16.60.2** (`2df04255` / `v16.60.2`) |
| HRMS | **16.60.0** (`1b2d7e03` / `v16.60.0`) |
| erpnext_extensions | **5.8.28** (`2fc6ae05`) |
| Site | `ee1660.localhost` |

HRMS **16.60.3** cannot install on ERPNext 16.60.0: it imports
`get_mode_of_payment_account` from ERPNext 16.64 `sales_invoice`. The isolated
runtime therefore used HRMS **16.60.0**.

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
| SR `set_row_values_from_ledger` | `5b39ff7d…` | 16.60 body; differs from 16.64 only in `quantity_difference` precision |

16.60 runtime compatibility is claimed from this isolated migrate, fingerprint
comparison, patch-install check, and suite run. Allow-lists alone were not
treated as runtime proof.

## 4. Corresponding Frappe and HRMS versions

| Target | Frappe | HRMS |
|---|---|---|
| ERPNext 16.64.0 (tested) | 16.67.1 | 16.60.3 |
| ERPNext 16.60.0 (isolated runtime tested) | 16.60.2 | 16.60.0 |

Frappe **16.66** and **16.67** were added to the RIV/UVR Frappe allow-lists
after live 16.67.1 validation. Frappe 16.65 remains listed from the 16.63
release. Unsupported gaps (ERPNext 16.38–16.50, 16.56–16.59; Frappe 16.37,
16.51, 16.55–16.59) stay excluded. ERPNext **16.65** remains blocked.

## 5. Compatibility guard and fingerprint changes

Allow-list expansion was done only after live fingerprint comparison.

| Guard | ERPNext 16.64 | Frappe 16.66 / 16.67 | Fingerprints vs 16.60.0 |
|---|---|---|---|
| RIV `update_rate_on_stock_entry` | added `16.64` | added | `26fc3443…` identical |
| RIV `recalculate_amounts_in_stock_entry` | added `16.64` | added | `94a9334a…` identical |
| UVR `update_valuation_rate` | added `16.64` | added | `d7f82c31…` identical |
| UVR regional stub | added `16.64` | added | `0148e05e…` identical |
| GL `make_entry` | comments 16.60–16.64 | reuses RIV lists | `60cc26d9…` identical; keyword-only `from_reversal` |
| Job Card component-return wrap | **not** added | n/a | live digest `bd7ba317…` remains unsupported; wrap stays fail-closed |
| Manufacturing `erpnext_compat_v1660` | capability skip | n/a | 16.64 costing helpers identical to 16.62/16.63; CW/GQ/WO/AAC skip |

`make_reverse_gl_entries` is called, not wrapped. Live 16.64 digest
`73502100…` differs from 16.60 `d1027ce2…`; EE does not replace that Core
method.

Unsupported versions remain fail-closed. Guard tests assert ERPNext 16.65 is
blocked and that 16.60 remains allowed.

Live audit guards:

- Development 16.64.0: RIV, UVR, and `make_entry` guards **pass**. Iran
  wrappers installed. Manufacturing wrappers **skipped**. JC bypass **disabled**.
- Isolated 16.60.0: RIV, UVR, and `make_entry` guards **pass**. Iran wrappers
  installed. Manufacturing wrappers **installed**. JC bypass **enabled**.

## 6. GL / RIV / UVR / RAL changes

v5.8.0 GL reversal work is unchanged in behaviour:

- Iran `general_ledger.make_entry` wrapper still forwards keyword-only
  `from_reversal`.
- `make_reverse_gl_entries` still runs through Core.
- RIV post-repost IRR pipeline still runs only after RIV status `Completed`.
- RAL post-repost IRR pipeline still wraps module-level `repost`.

**Targeted 16.60–16.64 correction:** ERPNext RIV calls
`update_rate_on_stock_reconciliation` →
`recalculate_difference_amount_from_ledger` →
`set_row_values_from_ledger` **before** GL rebuild. Core writes
`amount = flt(qty * rate, row.precision("amount"))` and anchors
`amount_difference` to SLE `stock_value_difference`. On IRR companies that
float rewrite made the residual classifier treat `amount_difference` as
qty×rate and fail closed (Class B) during GL rebuild, before the post-repost
pipeline could restore integer row truth.

EE now wraps those two Core methods, calls the original implementation, then
re-applies Iran qty×rate integer row amounts and persists them. The Core
Repost engine is not rewritten.

`recalculate_difference_amount_from_ledger` is identical on 16.60.0 and
16.64.0. `set_row_values_from_ledger` differs only in `quantity_difference`
precision (`flt(flt(qty) - current_qty, precision)` on 16.64). The wrap
invokes whichever Core body is installed.

## 7. Repost and accounting integrity validation

### 7.1 Live ERPNext 16.64.0 / Frappe 16.67.1 — implementation baseline

These counts are the original post-fix implementation run. Two Manufacture
RIV fixtures later became unreproducible after Server Script
`Mandatory Manufacturing Reference` was re-enabled. The audit did not disable
that script.

- `test_repost_determinism`: **2 passed**. After RIV of a fractional Stock
  Reconciliation with prior stock, row amount **27062**, current amount
  **20000**, amount difference **7062**, GL debit/credit **7062/7062**, SLE
  movement **7062**.
- `test_sr_gl_and_avg_rate_determinism`: **3 passed**, **1 skipped**
  (`MAT-RECO-2026-00262` not submitted / not used).
- `test_gl_make_entry_from_reversal_v580`: **7 passed**.
- `test_repost_accounting_ledger_compat`: **12 passed**.
- `test_riv_rate_first_preserve`: **20 passed** (includes LCV amount preserved
  through RIV).
- `test_uvr_regional_guard`: **30 passed** (includes LCV integer valuation
  rate).
- `test_irr_residual_classification`: **27 passed**.
- Live `assert_erpnext_riv_rate_patch_supported`,
  `assert_erpnext_uvr_regional_patch_supported`, and
  `assert_make_entry_patch_supported`: **pass**.

Before the SR ledger-row wrap, the prior-stock determinism case failed Class B
(`amount_difference` 7060 vs expected qty×rate 27062) and left at least one
test voucher without GL. After the wrap, RIV completed with matching GL/SLE
and integer IRR amounts.

### 7.2 Isolated ERPNext 16.60.0 runtime

The isolated site needed two setup steps that are not application-code
changes: Facility accounting-dimension fields were created synchronously
because the isolated bench had no long-queue worker, and a test Supplier /
Customer was created because the fresh site had none.

After that setup:

- RIV / UVR / LCV / RAL / IRR / determinism / SR GL / manufacturing suites
  passed. Determinism restored integer amounts **27062 / 20000 / 7062**.
- SR GL rows matched GL debit/credit and SLE movement.
- Independent `make_reverse_gl_entries` on a Cash/Earnest Money Journal Entry
  cancelled the active GL pair (`net 0`).
- The official GL suite ran **7** tests: **6 passed**, **1 error**.
  `test_make_reverse_gl_entries_accepts_from_reversal_path` selects the first
  two Asset accounts. On the isolated Standard chart those accounts include
  `Debtors - E16`, which requires Party Type and Party. The same test passed
  on development because the first Asset accounts are Cash. This is a
  fixture/chart-order limitation, not a `from_reversal` TypeError.

## 8. Database migration results

### Development site `development.localhost` (ERPNext 16.64.0)

```text
bench --site development.localhost migrate
```

**Audit result:** exit 0. DocType sync completed. Search index rebuild queued.
Unrelated `flow-server` socket `chmod` noise during `after_migrate` is an
environment issue, not an erpnext_extensions migration failure.

No new EE schema patches were introduced. No production site was migrated.

Development-site note: Server Script `Mandatory Manufacturing Reference`
remained enabled (`disabled=0`) during the audit reconfirm.

### Isolated site `ee1660.localhost` (ERPNext 16.60.0)

```text
bench --site ee1660.localhost migrate
```

**Audit result:** exit 0. Same unrelated `flow-server` socket noise. The
development site was not downgraded.

## 9. Build results

```text
bench build --app erpnext_extensions
```

**Development audit result:** exit 0. Assets linked. esbuild for
`erpnext_extensions` completed in **100.485 ms**. Translations compiled.
Python imports succeeded:

```text
erpnext_extensions.__version__ == "5.8.28"
frappe 16.67.1 / erpnext 16.64.0 / hrms 16.60.3
```

Iran RIV / GL wrappers and the SR ledger-row wrap were installed after
bootstrap. Job Card bypass remained disabled. Cache cleared.

**Isolated 16.60 audit result:** exit 0. esbuild completed in **169.019 ms**.
Imports succeeded on Frappe 16.60.2 / ERPNext 16.60.0 / HRMS 16.60.0.
Job Card bypass enabled.

## 10. Test results

### 10.1 Historical implementation baseline — ERPNext 16.64.0

These counts are from the original post-fix runs, including a temporary
disable of Server Script `Mandatory Manufacturing Reference`.

| Suite | Ran | Passed | Failed | Errors | Skipped |
|---|---:|---:|---:|---:|---:|
| `test_riv_rate_first_preserve` | 20 | 20 | 0 | 0 | 0 |
| `test_uvr_regional_guard` | 30 | 30 | 0 | 0 | 0 |
| `test_gl_make_entry_from_reversal_v580` | 7 | 7 | 0 | 0 | 0 |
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
| `test_depr_posting_guard_v5817` (direct unittest loader) | 9 | 9 | 0 | 0 | 0 |
| `test_facility_balance_report_v5827` | 25 | 25 | 0 | 0 | 0 |
| `test_pm_balance_report_redesign_v5825` | 11 | 11 | 0 | 0 | 0 |
| `test_fixed_asset_reconciliation_v5826` | 25 | 25 | 0 | 0 | 0 |
| `test_fixed_asset_reconciliation_actions_v5826` | 19 | 19 | 0 | 0 | 0 |
| **Total executed** | **262** | **260** | **0** | **0** | **2** |

### 10.2 Audit reconfirm — ERPNext 16.64.0

Re-run on the same development site with Server Scripts left enabled.
Assertions were not weakened. Business data was not modified to obtain passes.

| Suite | Ran | Passed | Failed | Errors | Skipped |
|---|---:|---:|---:|---:|---:|
| `test_riv_rate_first_preserve` | 20 | 18 | 0 | 2 | 0 |
| `test_uvr_regional_guard` | 30 | 30 | 0 | 0 | 0 |
| `test_gl_make_entry_from_reversal_v580` | 7 | 7 | 0 | 0 | 0 |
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
| `test_depr_posting_guard_v5817` (direct unittest loader) | 9 | 9 | 0 | 0 | 0 |
| `test_facility_balance_report_v5827` | 25 | 25 | 0 | 0 | 0 |
| `test_pm_balance_report_redesign_v5825` | 11 | 11 | 0 | 0 | 0 |
| `test_fixed_asset_reconciliation_v5826` | 25 | 25 | 0 | 0 | 0 |
| `test_fixed_asset_reconciliation_actions_v5826` | 19 | 19 | 0 | 0 | 0 |
| **Total executed** | **262** | **258** | **0** | **2** | **2** |

RIV errors:

- `test_manufacture_with_additional_cost_preserves`
- `test_mtfm_preserves_through_riv`

Both failed with Server Script `Mandatory Manufacturing Reference`, which
rejects Manufacture / Material Transfer for Manufacture without a Work Order
or Job Card. The other 18 RIV tests passed, including LCV amount preserved
through RIV.

Job Card skip: live canary `PO-JOB10492` is Completed. N35 asserts the wrap
stays fail-closed on 16.64 digest `bd7ba317…`. `bypass_enabled` was `false`.

`bench --site development.localhost run-tests --module …test_depr_posting_guard_v5817`
was not used for the original 9-pass result: ERPNext test-record preload
inserts Supplier and live Server Script `Similarity in Supplier2` rejects
`_Test Supplier`. The audit reconfirmed the same 9 tests with the direct
loader.

### 10.3 Isolated ERPNext 16.60.0 runtime suites

| Suite | Ran | Passed | Failed | Errors | Skipped |
|---|---:|---:|---:|---:|---:|
| `test_riv_rate_first_preserve` | 20 | 20 | 0 | 0 | 0 |
| `test_uvr_regional_guard` | 30 | 29 | 0 | 0 | 1 |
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
| **Total executed** | **173** | **169** | **0** | **1** | **3** |

16.60 skips:

- UVR `test_non_irr_passthrough`: no non-IRR company on the isolated site.
- SR GL `test_known_voucher_has_gl_if_present`: `MAT-RECO-2026-00262` is not
  on the isolated site.
- Job Card canary `PO-JOB10492` is missing. N35 passed with
  `bypass_enabled: true`.

### Not run

- Full HRMS payroll / leave suites.
- Full `erpnext_extensions` test discovery (hundreds of unrelated modules).
- Facility / Petty / Fixed Asset / depreciation suites on the isolated 16.60
  site. Those suites depend on development-site business data.
- Production migrate, deploy, tag, or push.

## 11. Job Card compatibility decision

ERPNext 16.60 Core throws unless the Work Order is Completed or Closed.
The EE wrap is allow-listed only for digest `9c50bb7b…` and remains
**enabled** on live 16.60.0. Isolated 16.60 Job Card tests passed with the
bypass enabled, so the 16.60 evidence-based submitted-Job-Card return path
is preserved.

ERPNext 16.62–16.64 Core digest `bd7ba317…` is different:

- Core now early-returns when the linked Job Card is **draft**
  (`docstatus == 0`), even if the Work Order is still In Process.
- Core still throws for a **submitted** Job Card while the Work Order is
  not Completed or Closed.

That is not equivalent to the EE 16.60 wrap. The EE wrap requires a
submitted Job Card and extra evidence. Enabling it on 16.64 would re-impose
those checks on Core-legal draft Job Card returns. The wrap therefore stays
**fail-closed** on 16.64. The audit did not open the guard.

Limitation on 16.64: returns against a submitted Job Card while the Work
Order is In Process still follow Core and are blocked until the Work Order
is Completed or Closed. Draft Job Card returns are allowed by Core itself.

## 12. Dependency requirements

- Frappe 16.67.1 for the tested 16.64 stack (allow-listed Frappe minors
  include 16.60–16.67 except the previously excluded gaps).
- ERPNext 16.64.0 (allow-listed; 16.60 remains listed).
- HRMS 16.60.3 on ERPNext 16.64.0.
- ERPNext 16.60.0 sites should use Frappe 16.60.x and HRMS **16.60.0**.
  HRMS 16.60.3 is not compatible with ERPNext 16.60.0.
- No new Python or JS package dependencies.

## 13. Known limitations and unresolved risks

- Audit reconfirm on 16.64 did **not** reproduce the historical RIV 20/20.
  Two Manufacture fixtures are blocked by live Server Script
  `Mandatory Manufacturing Reference`.
- Isolated 16.60 GL suite is 6/7 because the official reverse test picks
  `Debtors` on a Standard chart. Independent reverse of a non-receivable
  Journal Entry succeeded.
- Isolated 16.60 validation used a fresh IRR company and needed Facility
  dimension fields plus a test Supplier. That is isolated-site setup, not a
  development-site change.
- Job Card component-return EE bypass remains **disabled** on 16.62–16.64.
- Live development Server Scripts (manufacturing reference, supplier
  similarity, mandatory Department) can block generic ERPNext test preload
  and some Manufacture fixtures. Those scripts are site data, not EE code.
- Company `cost_center` is empty on `اسپاد فارمد دارو`; test bootstrap now
  falls back to a leaf Cost Center and Department. That is fixture support,
  not a production accounting change.
- Historical failed RIV test vouchers created before the SR wrap may still
  show rewritten float amounts; they are development test documents.
- `desk_timeline_lazy/` and FY1405 report artifacts remain untracked and are
  out of scope.
- Deleted petty-management e2e traces and the local debug script in the
  working tree are unrelated and are not part of this release.
- Full HRMS payroll suites were not run.

## 14. Working-tree files left untouched by this audit

| Path | Classification | Decision |
|---|---|---|
| `erpnext_extensions/petty_management/e2e/playwright_pm_clearance_search_link_network_debug.mjs` | Local debug utility; depends on `/tmp/e2e-npm`; currently deleted in the working tree | Leave deleted in the working tree. Do not restore. Do not commit the deletion. |
| `erpnext_extensions/petty_management/e2e/trace/pm_multi_pe/pm_multi_pe_trace.zip` | Generated Playwright trace; gitignored pattern, still tracked | Leave working-tree deletion. Do not restore. Do not commit. |
| `erpnext_extensions/petty_management/e2e/trace/pm_multi_pe/pm_multi_pe_trace_failure.zip` | Generated Playwright trace | Same as above. |
| `erpnext_extensions/petty_management/e2e/traces/pm_pe_list_e2e.zip` | Generated Playwright trace | Same as above. |
| `FIXED_ASSET_FINANCE_ACTION_REPORT_FY1405.xlsx` | Generated FY1405 investigation workbook | Leave untracked. Do not commit. |
| `FIXED_ASSET_FINANCE_ACTION_REPORT_FY1405_README.md` | Generated FY1405 investigation note | Leave untracked. Do not commit. |
| `FIXED_ASSET_RECONCILIATION_FY1405.md` | Generated FY1405 investigation report | Leave untracked. Do not commit. |
| `erpnext_extensions/desk_timeline_lazy/` | Unfinished feature; not wired in `hooks.py` | Leave untracked. Do not commit. |
| `erpnext_extensions/public/js/desk_timeline_lazy.js` | Client half of the same unfinished feature; not in `app_include_js` | Leave untracked. Do not commit. |

## 15. Upgrade instructions

1. Back up the site.
2. Install / update ERPNext to **16.64.0** with Frappe **16.66.x or 16.67.x**
   (this validation used 16.67.1) and a compatible HRMS.
3. Update `erpnext_extensions` to **5.8.28**.
4. On the target site: `bench --site <site> migrate`.
5. `bench build --app erpnext_extensions`.
6. Clear cache and restart workers so Iran monkey patches, including the SR
   ledger-row wrap, reload.
7. Confirm `erpnext_extensions.__version__ == "5.8.28"`.
8. Do **not** migrate or deploy production from this development commit
   without a separate authorization.

Sites remaining on ERPNext 16.60.0 can take 5.8.28. Use Frappe 16.60.x and
HRMS 16.60.0. Confirm Facility accounting-dimension fields exist after
migrate if background workers are not running. Validate that stack on the
target site before production rollout.

## Implemented vs tested vs unverified

| Item | Status |
|---|---|
| Version 5.8.28 | Implemented and verified |
| ERPNext 16.64.0 / Frappe 16.67.1 runtime | Tested; audit reconfirm 262 ran, 258 passed, 2 errors, 2 skipped |
| ERPNext 16.60.0 runtime | Isolated bench tested; 173 ran, 169 passed, 1 error, 3 skipped |
| RIV / UVR / GL `from_reversal` / RAL / LCV | Tested on 16.64.0 and isolated 16.60.0 |
| IRR SR row restore after Core RIV ledger rewrite | Implemented and tested on both runtimes |
| Job Card wrap on 16.60 | Enabled; isolated tests passed |
| Job Card wrap on 16.64 | Fail-closed by design; Core draft-JC early-return is not EE-equivalent |
| HRMS payroll | Dependency bounds checked; payroll suites **not run** |
| Production | Not migrated, not deployed |
