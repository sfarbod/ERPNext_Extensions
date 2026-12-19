"""Idempotent: expose the read-only historical manual exception report.

Does not change Payment Entries, Journal Entries, GL Entries, PM Requests,
PM Clearances, balances, or workflow state.
"""

from __future__ import annotations

import frappe


REPORT_NAME = "PM Historical Manual Exception Report"
REPORT_ROLES = ("System Manager", "Petty Management Accountant")


def execute():
	_ensure_report_roles()
	from erpnext_extensions.patches.post_model_sync.add_petty_management_workspace import (
		execute as sync_petty_management_workspace,
	)

	sync_petty_management_workspace()


def _ensure_report_roles():
	if not frappe.db.exists("Report", REPORT_NAME):
		return
	existing = {
		r.role
		for r in frappe.get_all("Has Role", filters={"parent": REPORT_NAME, "parenttype": "Report"}, fields=["role"])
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
