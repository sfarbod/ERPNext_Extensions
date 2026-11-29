# erpnext_extensions 5.8.8

## MFG Cost absorption Journal Entry — Depreciation account_type exemption

### Problem

ERPNext core `Journal Entry.validate_depr_account_and_depr_entry_voucher_type`
rejects `voucher_type = "Journal Entry"` whenever any row uses an Account with
`account_type = Depreciation`. The check is based solely on `account_type`; it
does not require an Asset reference.

Farvardin 1405 cost absorption credits expense accounts (including six
Depreciation-typed expense accounts) and debits Labor/Overhead control accounts.
Those rows are Costing allocations, not Asset depreciation schedule postings.
Account Types must not be changed.

### Solution

Narrow `extend_doctype_class` mixin:

`erpnext_extensions.costing.journal_entry_cost_absorption.JournalEntryCostAbsorption`

Exempts the voucher-type guard **only** when all of the following hold:

1. `voucher_type == "Journal Entry"`
2. `cheque_no` or `bill_no` is an existing `Monthly FG Cost Calculation` (`MFGCC-*`)
3. No Journal Entry Account row references an Asset
4. Every distinct expense-pool `account_control` for that MFGCC appears as a Debit
   on the Journal Entry

Expense `root_type` for Depreciation-typed accounts is still enforced.
`update_asset_on_depreciation` remains gated on `Depreciation Entry`, so Asset
schedules are untouched.

Ordinary Journal Entries with Depreciation accounts still require
`Depreciation Entry`. Asset-linked rows never qualify for the exemption.

### Tests

- `erpnext_extensions.costing.tests.test_je_cost_absorption_depr_v588`

### Safety

- ERPNext core untouched
- Account master data unchanged
- No broad monkey patch
