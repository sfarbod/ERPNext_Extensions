# Copyright (c) 2026, ERPNext Extensions contributors
"""Prep for v5.8.25 Employee Party Account GL Balance Desk E2E."""

from __future__ import annotations

import frappe
from frappe.utils.password import update_password

from erpnext_extensions.petty_management.services.holder_service import (
	get_account_gl_party_reconciliation,
	get_account_level_gl_balance,
	get_holder_balances,
	persist_holder_balance_fields,
)
from erpnext_extensions.petty_management.services.report_service import get_pm_balance_report_data
from erpnext_extensions.petty_management.tests import test_pm_clearance as tpm

TARGET_HOLDER = "HR-EMP-0023-اسپاد فارمد دارو"
E2E_ADMIN_PASSWORD = "pm_admin_e2e_v5825"


@frappe.whitelist()
def prepare_party_gl_fixtures() -> dict:
	frappe.set_user("Administrator")
	tpm._ensure_company_context()
	update_password("Administrator", E2E_ADMIN_PASSWORD)
	company = tpm.COMPANY
	holder = TARGET_HOLDER if frappe.db.exists("PM Holder", TARGET_HOLDER) else None
	if not holder:
		row = frappe.db.sql(
			"""
			select name from `tabPM Holder`
			where company=%s and ifnull(petty_cash_account,'')!=''
			order by modified desc limit 1
			""",
			(company,),
			as_dict=True,
		)
		holder = row[0].name if row else None
	if not holder:
		frappe.throw("No PM Holder for v5.8.25 E2E")

	row = frappe.db.get_value(
		"PM Holder", holder, ["employee", "company", "petty_cash_account"], as_dict=True
	)
	# Second holder on same account
	other = frappe.db.sql(
		"""
		select name, employee from `tabPM Holder`
		where company=%s and petty_cash_account=%s and name!=%s
		order by name limit 1
		""",
		(row.company, row.petty_cash_account, holder),
		as_dict=True,
	)
	other_holder = other[0].name if other else None

	persist_holder_balance_fields(holder)
	if other_holder:
		persist_holder_balance_fields(other_holder)
	frappe.db.commit()

	live = get_holder_balances(holder)
	other_live = get_holder_balances(other_holder) if other_holder else None
	account_level = get_account_level_gl_balance(row.petty_cash_account, row.company)
	recon = get_account_gl_party_reconciliation(row.petty_cash_account, row.company)

	_cols, data = get_pm_balance_report_data({"company": company})
	report_row = next((r for r in data if r.get("name") == holder), None)
	other_report = next((r for r in data if r.get("name") == other_holder), None) if other_holder else None

	return {
		"password": E2E_ADMIN_PASSWORD,
		"user": {"email": "Administrator", "password": E2E_ADMIN_PASSWORD},
		"company": company,
		"holder": holder,
		"employee": row.employee,
		"petty_cash_account": row.petty_cash_account,
		"other_holder": other_holder,
		"live": {
			"account_gl_balance": live.account_gl_balance,
			"available_amount": live.available_amount,
		},
		"other_live": {
			"account_gl_balance": other_live.account_gl_balance if other_live else None,
			"available_amount": other_live.available_amount if other_live else None,
		},
		"account_level_gl": account_level,
		"reconciliation": {
			"employee_party_total": recon["employee_party_total"],
			"other_party_total": recon["other_party_total"],
			"unassigned_total": recon["unassigned_total"],
			"difference": recon["difference"],
		},
		"report_gl": report_row.get("account_gl_balance") if report_row else None,
		"other_report_gl": other_report.get("account_gl_balance") if other_report else None,
		"party_differs_from_account_level": abs(float(live.account_gl_balance) - float(account_level))
		> 0.01,
	}
