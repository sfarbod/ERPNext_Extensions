# erpnext_extensions 5.9.5 — Negative Additional Cost validation and Material Transfer accounting

## 1. Release title and version

**erpnext_extensions 5.9.5**

Release candidate for ERPNext 16.64.1. This note records the prepared source, the approved Additional Cost policy, and the verification executed on the isolated ERPNext 16.64.1 site. It is not an approval, deployment, or migration record.

## 2. Release date

30 December 2026

## 3. Compatibility matrix

| Component | Version |
|---|---|
| ERPNext | 16.64.1 |
| Frappe | 16.68.0 |
| HRMS | 16.60.3 |
| erpnext_extensions | 5.9.5 |

ERPNext 16.64.1 is the compatibility target for this release. No extra backward-compatibility changes were added.

## 4. Summary of changes

- Reject a negative Additional Cost row on Stock Entry purpose `Material Transfer` or `Manufacture`, including mixed positive and negative rows.
- Keep the rejection scoped to those two purposes. Sales, Sales Return, Purchase, Purchase Return, and other Stock Entry purposes are outside the new rule.
- Keep the existing IRR Material Transfer accounting and General Ledger validation corrections: same-account transfers, different-account transfers, exact debit and credit comparison, and fractional moving-average repost.
- Set the application version to `5.9.5`.

## 5. Negative Additional Cost validation policy

### Scope

The new validation applies only when the Stock Entry `purpose` is:

1. `Material Transfer`
2. `Manufacture`

Required behavior:

- Any individual negative Additional Cost row is rejected.
- Mixed positive and negative rows are rejected when any individual row is negative, even if the rows add up to zero or a positive total.
- The error names the Stock Entry and the Additional Cost row, including the expense account and amount.
- The check runs during Stock Entry `validate`. Submit also re-enters `validate_stock_entry` from `before_submit`, so an invalid document cannot be saved or submitted.

Example message:

```text
Stock Entry MAT-STE-YYYY-NNNNN: Additional Cost row 1 (Freight) must not be negative (-50.0).
```

The rule is purpose-scoped. It is not a global negative-cost restriction across warehouse documents.

### Exclusions

The new restriction is not applied to:

- Sales
- Sales Return
- Purchase
- Purchase Return
- Other Stock Entry purposes, including `Material Receipt`, `Material Issue`, `Repack`, `Material Transfer for Manufacture`, and `Send to Subcontractor`

Existing behavior on excluded flows is unchanged.

### Existing transfer contract, separate from the new rule

On IRR companies, the submitted-transfer ledger contract already rejected a negative Additional Cost on the zero-value transfer purposes `Material Transfer`, `Material Transfer for Manufacture`, and `Send to Subcontractor`. That post-submit contract is unchanged. A draft `Material Transfer for Manufacture` with a negative Additional Cost can still be inserted; submit is still rejected by the existing contract. That submit rejection is existing transfer-contract behavior, not the new Material Transfer / Manufacture validation.

### Manufacture accounting

Valid positive Additional Cost on Manufacture remains accepted. Historical helpers that repair already-submitted Manufacture documents with a negative Additional Cost are unchanged. New Manufacture documents with a negative Additional Cost row are rejected before submission.

## 6. Additional Cost accounting and GL validation corrections

These corrections were already present in the uncommitted 16.64.1 change set and were re-verified for this release candidate.

- IRR transfers compare exact debit and credit for each account, cost center, project, and accounting dimension.
- Unexpected accounts, missing entries, excess entries, duplicate entries, and self-cancelling debit/credit pairs are rejected.
- Legitimate multiple GL rows are accepted when the aggregated debit, credit, and dimensions match.
- Net account balances alone are not used as the acceptance test.
- Non-IRR companies keep ERPNext Core GL behavior. The ledger contract returns `SKIP` for those companies.
- Same-account IRR transfers with no Additional Cost post no GL Entry. Copied or unexpected GL rows are rejected.

## 7. Same-account and different-account accounting examples

Verified on isolated company `EE Verify IRR`.

### Same stock account, no Additional Cost

Source basic value 3,500,000 IRR. No GL Entry is generated.

### Same stock account, with Additional Cost

- Source basic value: 3,500,000 IRR
- Additional Cost: 275,000 IRR
- Target value: 3,775,000 IRR

| Account | Debit | Credit |
|---|---:|---:|
| Stock Account | 275,000 | 0 |
| Additional Cost Account | 0 | 275,000 |

### Different stock accounts, with Additional Cost

- Source basic value: 4,800,000 IRR
- Additional Cost: 325,000 IRR
- Target value: 5,125,000 IRR

| Account | Debit | Credit |
|---|---:|---:|
| Target Stock Account | 5,125,000 | 0 |
| Source Stock Account | 0 | 4,800,000 |
| Additional Cost Account | 0 | 325,000 |

### Different stock accounts, no Additional Cost

Example value 6,200,000 IRR:

- Debit target stock account: 6,200,000
- Credit source stock account: 6,200,000

## 8. Fractional moving-average repost correction

IRR transfer repost restores each transfer row from the outgoing Stock Ledger Entry basic value, then redistributes Additional Cost on those restored amounts.

Verified behavior:

- Outgoing SLE-based basic values are preserved. Quantity 2 at a moving-average rate that does not divide evenly stays 2,001 rather than the recalculated 2,002.
- A second repost leaves row values, header totals, SLE, and GL unchanged.
- Additional Cost is redistributed after the basic amounts are restored. No second capitalization was observed.
- A backdated receipt remains aligned after repost.

## 9. Regression tests and results

Site: `ee16641-verify.localhost`  
ERPNext 16.64.1 / Frappe 16.68.0 / HRMS 16.60.3

| Suite | Ran | Result |
|---|---:|---|
| `test_transfer_additional_cost` | 18 | OK |
| `test_transfer_no_cost_gl_and_fractional_repost` | 6 | OK |
| `test_material_transfer_same_stock_account` | 8 | OK |
| `test_stock_entry_gl_delegation` | 8 | OK |
| ERPNext Core `test_stock_entry` | 182 | OK |
| `test_repost_determinism` | 2 | OK |
| `test_riv_valuation_integrity` | 33 | OK |
| `test_mfg_neg_addl_component_scrap_v571` | 26 | OK |
| `test_native_transfer_gl_sync_v5546` | 10 | OK |
| `test_i4_material_transfer_lifecycle` | 10 | OK |
| `test_negative_additional_cost_policy` | 12 | OK |
| `test_manufacture_expense_account_v5712` | 21 | 16 passed, 5 failed |

No suite in this run reported skips.

A final rerun after the redundant `before_submit` negative-cost call was removed reproduced the same passing results for every suite in the table except `test_manufacture_expense_account_v5712`, which was rerun separately and again failed the same five isolated-site tests.

Policy results from `test_negative_additional_cost_policy`:

| Scenario | Result |
|---|---|
| Material Transfer, negative cost | Rejected |
| Material Transfer, mixed positive/negative rows | Rejected |
| Material Transfer, zero cost | Submitted; existing zero-cost behavior preserved |
| Material Transfer, positive cost | Accepted |
| Manufacture, negative cost | Rejected |
| Manufacture, mixed positive/negative rows | Rejected |
| Manufacture, positive cost | Accepted |
| Sales / Sales Return | Draft save succeeded; validator does not apply |
| Purchase / Purchase Return | Draft save succeeded; validator does not apply |
| Other Stock Entry purposes | New restriction did not fire |

### Pre-existing / environment failures

`test_manufacture_expense_account_v5712` failed 5 tests on the isolated site:

- `test_collapse_nets_debit_and_credit_sa`
- `test_normalized_builder_single_sa_credit_residual`
- `test_collapse_idempotent_no_duplicate_sa`
- `test_credit_residual_one_credit_row`
- `test_debit_residual_one_debit_row`

Those tests hard-code company `اسپاد فارمد دارو`. That company is not installed on `ee16641-verify.localhost`, so `stock_adjustment_account` resolves to `None` and the residual assertions read `0`. The Manufacture negative Additional Cost case in the same module, `test_negative_additional_costs`, passed. These five failures are unrelated to the new validation rule. Unrelated Manufacture residual logic was not changed to make them pass.

The first GL delegation run failed one test with `FiscalYearError` because the IRR suites had linked every Fiscal Year to `EE Verify IRR` only. After those verification links were removed, restoring the isolated site to the pre-run Fiscal Year Company count of 0, the suite passed 8/8. Core Stock Entry then passed 182/182.

## 10. Known limitations and outstanding risks

- Already-submitted documents with a negative Additional Cost are not repaired by this release. Protected examples `MAT-STE-2026-40690` and `MAT-STE-2026-00378` were left unchanged.
- Historical Manufacture repair helpers still understand previously submitted negative Additional Cost. New Manufacture submissions are rejected.
- The existing IRR transfer ledger contract still rejects negative Additional Cost on submit for `Material Transfer for Manufacture` and `Send to Subcontractor`. That is prior behavior.
- Installed-app metadata on the isolated site still reports `5.9.4` because migration was not run. The Python package source reports `5.9.5`.
- Isolated-site test runs left additional Stock Entry, GL Entry, and Stock Ledger Entry rows. Those rows were not cleaned up.
- `test_manufacture_expense_account_v5712` remains site-dependent on the Development company named above.

## 11. Upgrade and deployment notes

- Update the app source and confirm `erpnext_extensions.__version__ == "5.9.5"`.
- After a later authorized migrate, confirm installed-app metadata matches `5.9.5`.
- New Material Transfer and Manufacture documents with a negative Additional Cost row will fail validation.
- Do not repost or repair operational vouchers as part of installing this release candidate.
- This preparation did not migrate, restart, deploy, or push any environment.

## 12. Production data

No production data was modified during this release preparation.

Development voucher `MAT-STE-2026-40690` and isolated voucher `MAT-STE-2026-00378` were read only and were not changed.
