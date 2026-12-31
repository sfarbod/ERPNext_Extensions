# erpnext_extensions 5.9.7: ERPNext 16.64.2 with Frappe 16.69.1 and HRMS 16.62.0

The official ERPNext 16.64.2 container image contains Frappe 16.69.1, which 5.9.6 refuses. This release moves the supported
versions. There is no functional change.

| Component | 5.9.6 | 5.9.7 |
|---|---|---|
| ERPNext | 16.64.2 | 16.64.2 |
| Frappe | 16.68.0 | **16.69.1** |
| HRMS | 16.60.3 | **16.62.0** |

The policy of 5.9.6 stays: exact versions only. Frappe 16.68.0 and HRMS 16.60.3 are now refused, so upgrade them together with
this app.

## Checked

* ERPNext is unchanged, so the RIV, UVR and `make_entry` fingerprints are too. They match on the new versions.
* Of the 128 Frappe and HRMS symbols this app imports, one changed: `PayrollEntry`. None of the methods overridden here changed.
  New in HRMS: permission checks, and a bank entry now needs a payment account.
* Clean install and migrate on the new versions.
* All 677 test modules, on 5.9.6 with the old versions and on 5.9.7 with the new ones: the same result for every single test.
  448 modules pass. 229 fail in the same way on both, because the empty test site lacks data or setup they expect.

Not checked: the forms in a browser, and an upgrade of a site with real data.

## Know before upgrading

Frappe 16.69 stores the API secrets of users as a hash (`frappe.patches.v17_0.hash_user_api_secrets`). Existing keys keep working,
but a secret can no longer be read back from the site.
