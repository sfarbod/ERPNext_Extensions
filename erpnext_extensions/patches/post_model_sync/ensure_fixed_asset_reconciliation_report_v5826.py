"""Idempotent: expose the read-only Fixed Asset Reconciliation report.

Does not change Assets, Asset Categories, Journal Entries, GL Entries,
Purchase Receipts, Purchase Invoices, or depreciation schedules.
"""

from __future__ import annotations

import frappe

REPORT_NAME = "Fixed Asset Reconciliation"
REPORT_ROLES = ("System Manager", "Accounts Manager", "Accounts User", "Asset Manager")


def execute():
	if not frappe.db.exists("Report", REPORT_NAME):
		return
	existing = {
		r.role
		for r in frappe.get_all(
			"Has Role", filters={"parent": REPORT_NAME, "parenttype": "Report"}, fields=["role"]
		)
	}
	report = frappe.get_doc("Report", REPORT_NAME)
	changed = False
	for role in REPORT_ROLES:
		if role in existing:
			continue
		report.append("roles", {"role": role})
		changed = True
	if changed:
		report.save(ignore_permissions=True)
	# Keep this Finance report live. Generation exceeds Frappe's 15s prepared-report threshold.
	frappe.db.set_value(
		"Report",
		REPORT_NAME,
		{"prepared_report": 0, "disable_prepared_report_automation": 1},
		update_modified=False,
	)
