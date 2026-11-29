# erpnext_extensions 5.8.10

## Fixed

- Fixed Cost Absorption Journal Entry validation exemption by correcting the DocType existence check in `_control_accounts_for_source`.
- Ensured control-account discovery works for existing Monthly FG Cost Expense Pool records.
- Restored the intended narrowly scoped ability to submit Costing absorption documents as standard Journal Entries when all required source and control-account conditions are satisfied.
- Preserved standard ERPNext depreciation validation for ordinary Journal Entries and Asset-linked transactions.
- Preserved Depreciation account root_type validation and existing accounting safeguards.

## Technical notes

- Correct check: `frappe.db.exists("DocType", "MFG Cost Expense Pool")`.
- The incorrect one-arg `frappe.db.exists("MFG Cost Expense Pool")` caused empty control discovery and silently disabled the exemption (shipped in v5.8.8 / addressed as v5.8.9 locally, released as **v5.8.10**).
- Exemption still requires: `voucher_type = "Journal Entry"`, existing `MFGCC-*` Monthly FG Cost Calculation on `cheque_no`/`bill_no`, no Asset row references, and all source expense-pool `account_control` accounts as Debits.
- Includes fix commit lineage `f176ff0` (retargeted release version 5.8.10).

## Tests

- Added/updated regression coverage for Costing absorption Journal Entry validation (`test_je_cost_absorption_depr_v588`).
- Verified ordinary Journal Entries and Asset-related depreciation validations remain protected.

## Safety

- ERPNext core untouched.
- Account Types unchanged.
- No broad monkey patch.
- Unrelated workspace changes left untouched.
