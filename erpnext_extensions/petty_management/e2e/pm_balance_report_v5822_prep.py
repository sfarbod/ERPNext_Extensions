# Copyright (c) 2026, ERPNext Extensions contributors
"""Prep for v5.8.22 PM Balance Report / Holder refresh Desk E2E."""

from __future__ import annotations

import frappe
from frappe.utils.password import update_password

from erpnext_extensions.petty_management.services.holder_service import (
	get_holder_balances,
	persist_holder_balance_fields,
)
from erpnext_extensions.petty_management.services.report_service import get_pm_balance_report_data
from erpnext_extensions.petty_management.tests import test_pm_clearance as tpm

TARGET_HOLDER = "HR-EMP-0023-اسپاد فارمد دارو"
E2E_ADMIN_PASSWORD = "pm_admin_e2e_v5822"


@frappe.whitelist()
def prepare_balance_audit_fixtures() -> dict:
	frappe.set_user("Administrator")
	tpm._ensure_company_context()
	company = tpm.COMPANY
	# Ensure known Desk password for Playwright (site restores often rotate Admin pwd).
	update_password("Administrator", E2E_ADMIN_PASSWORD)
	holder = TARGET_HOLDER if frappe.db.exists("PM Holder", TARGET_HOLDER) else None
	if not holder:
		row = frappe.db.sql(
			"""
			select h.name from `tabPM Holder` h
			inner join `tabEmployee` e on e.name = h.employee
			where h.company = %s and ifnull(h.petty_cash_account,'') != ''
			order by h.modified desc limit 1
			""",
			(company,),
			as_dict=True,
		)
		holder = row[0].name if row else None
	if not holder:
		frappe.throw("No PM Holder for v5.8.22 E2E")

	# Stamp stale values then refresh
	frappe.db.set_value(
		"PM Holder",
		holder,
		{"current_balance": 1.0, "account_gl_balance": 1.0},
		update_modified=False,
	)
	frappe.db.commit()
	live_before = get_holder_balances(holder)
	refreshed = persist_holder_balance_fields(holder)
	frappe.db.commit()

	_cols, data = get_pm_balance_report_data({"company": company})
	gl_values = {round(float(r.get("account_gl_balance") or 0), 2) for r in data}
	shared_rows = [r for r in data if int(r.get("holders_sharing_account") or 0) > 1]
	return {
		"password": E2E_ADMIN_PASSWORD,
		"user": {"email": "Administrator", "password": E2E_ADMIN_PASSWORD},
		"company": company,
		"holder": holder,
		"live": {
			"account_gl_balance": live_before.account_gl_balance,
			"available_amount": live_before.available_amount,
			"holders_sharing_account": live_before.holders_sharing_account,
			"account_is_shared": live_before.account_is_shared,
		},
		"refreshed": refreshed,
		"report": {
			"row_count": len(data),
			"unique_gl_values": sorted(gl_values),
			"shared_row_count": len(shared_rows),
			"account_level_column": any(
				"Account-Level" in (c.get("label") or "") for c in _cols
			),
			"party_gl_column": any(
				"Closing Employee Party GL Outstanding" in (c.get("label") or "")
				or "Employee Party GL Outstanding" in (c.get("label") or "")
				or "Reconciliation Difference" in (c.get("label") or "")
				for c in _cols
			),
			"column_fieldnames": [c.get("fieldname") for c in _cols],
		},
	}
