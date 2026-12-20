# erpnext_extensions 5.8.28 — ERPNext 16.64.0 compatibility

## 1. Release overview

Release **5.8.28** adds verified compatibility for **ERPNext 16.64.0** /
**Frappe 16.67.1** while keeping the existing **ERPNext 16.60.0** allow-list
entries, fingerprints, and 16.60 manufacturing capability paths.

Application version: `erpnext_extensions.__version__ == "5.8.28"`.

This release is an implementation and validation release on the development
site only. It does not deploy, tag, or migrate production.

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

The 16.60.0 runtime was **not** reinstalled or retested on this bench. 16.60
support is preserved in code: prior allow-list minors stay listed, unknown
minors stay fail-closed, and manufacturing wrappers still install when Core
lacks the 16.62+ costing capabilities.

## 4. Corresponding Frappe and HRMS versions

| Target | Frappe | HRMS |
|---|---|---|
| ERPNext 16.64.0 (tested) | 16.67.1 | 16.60.3 |
| ERPNext 16.60.0 (preserved, not re-run) | previously validated 16.60.x | previously validated 16.60.x |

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

On live ERPNext 16.64.0 / Frappe 16.67.1:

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

## 8. Database migration results

```text
bench --site development.localhost migrate
```

**Result:** exit 0. DocType sync completed. Search index rebuild queued.
Unrelated `flow-server` socket `chmod` noise during `after_migrate` is an
environment issue, not an erpnext_extensions migration failure.

No new EE schema patches were introduced. No production site was migrated.

Development-site note: Server Script `Mandatory Manufacturing Reference` was
temporarily disabled while older RIV Manufacture fixtures were diagnosed, then
re-enabled (`disabled=0`) after validation.

## 9. Build results

```text
bench build --app erpnext_extensions
```

**Result:** exit 0. Assets linked. esbuild for `erpnext_extensions` completed
in **250.482 ms**. Translations compiled. Python imports succeeded:

```text
erpnext_extensions.__version__ == "5.8.28"
frappe 16.67.1 / erpnext 16.64.0 / hrms 16.60.3
```

## 10. Test results

Executed on **ERPNext 16.64.0 / Frappe 16.67.1**. Counts below are from the
final post-fix runs. Unexecuted suites are listed separately.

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

Job Card skip: live canary `PO-JOB10492` is Completed. N35 asserts the wrap
stays fail-closed on 16.64 digest `bd7ba317…`.

`bench --site development.localhost run-tests --module …test_depr_posting_guard_v5817`
did **not** execute the suite: ERPNext test-record preload inserts Supplier
and live Server Script `Similarity in Supplier2` rejects
`_Test Supplier`. That is an environment/script issue. The same 9 tests
passed when loaded directly without that preload.

### Not run

- ERPNext **16.60.0** runtime migrate/build/tests on this bench.
- Full HRMS payroll / leave suites.
- Full `erpnext_extensions` test discovery (hundreds of unrelated modules).
- Production migrate, deploy, tag, or push.

## 11. Dependency requirements

- Frappe 16.67.1 (allow-listed Frappe minors include 16.60–16.67 except the
  previously excluded gaps).
- ERPNext 16.64.0 (allow-listed; 16.60 remains listed).
- HRMS 16.60.3, whose declared Frappe/ERPNext ranges include this stack.
- No new Python or JS package dependencies.

## 12. Known limitations and unresolved risks

- **16.60.0 runtime not re-executed** on this bench. Compatibility is
  preserved by allow-lists, fingerprints, and capability detection, not by a
  second live 16.60 migrate.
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
- Deleted petty-management e2e traces in the working tree are unrelated and
  are not part of this release.

## 13. Upgrade instructions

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

Sites remaining on ERPNext 16.60.0 can take 5.8.28 without dropping 16.60
allow-list support. Validate that stack separately before production rollout.

## Implemented vs tested vs unverified

| Item | Status |
|---|---|
| Version 5.8.28 | Implemented and verified |
| ERPNext 16.64.0 / Frappe 16.67.1 runtime | Tested |
| ERPNext 16.60.0 code compatibility | Implemented; runtime **unverified** on this bench |
| RIV / UVR / GL `from_reversal` / RAL / LCV | Tested on 16.64.0 |
| IRR SR row restore after Core RIV ledger rewrite | Implemented and tested on 16.64.0 |
| Job Card wrap on 16.64 | Fail-closed by design; eligibility unit tests passed |
| HRMS payroll | Dependency bounds checked; payroll suites **not run** |
| Production | Not migrated, not deployed |
