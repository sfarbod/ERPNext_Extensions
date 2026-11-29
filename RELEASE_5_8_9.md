# erpnext_extensions 5.8.9

## Fix: MFG Cost absorption JE exemption never activated

### Bug

In v5.8.8, `_control_accounts_for_source` used:

```python
frappe.db.exists("MFG Cost Expense Pool")
```

With a single argument, Frappe treats that as `exists(dt, dn=None)` and does **not**
confirm DocType presence. The guard returned empty controls, so
`is_mfg_cost_expense_absorption_je` always failed and Production still raised:

`Journal Entry type should be set as Depreciation Entry for asset depreciation`

### Fix

Use:

```python
frappe.db.exists("DocType", "MFG Cost Expense Pool")
```

### Tests

- Added regression in `test_je_cost_absorption_depr_v588`

### Safety

- Same narrow exemption scope as v5.8.8
- Account Types unchanged
