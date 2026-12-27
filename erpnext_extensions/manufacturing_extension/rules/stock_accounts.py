# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Difference accounts and header department. Accounts come from Company, Item Group and settings."""

from __future__ import annotations

import frappe

from erpnext_extensions.manufacturing_extension.registry import setting


def set_header_department(doc) -> None:
	"""Take an empty header department from the first row, before posting instead of a job at night."""
	if doc.meta.has_field("department") and not doc.get("department") and doc.get("items"):
		if department := doc.items[0].get("department"):
			doc.department = department


def set_stock_entry_accounts(doc) -> None:
	if doc.docstatus == 2:
		return
	if doc.stock_entry_type == "Manufacture":
		_set_all(doc, frappe.get_cached_value("Company", doc.company, "stock_adjustment_account"))
	elif doc.stock_entry_type == "Material Issue":
		_set_department_accounts(doc)
	else:
		_set_all(doc, _account_for_type(doc.stock_entry_type, doc.company))


def _account_for_type(stock_entry_type, company) -> str | None:
	for rule in setting("stock_entry_accounts") or ():
		if rule.stock_entry_type == stock_entry_type and rule.company == company:
			return rule.account
	return None


def _set_all(doc, account) -> None:
	if account:
		for row in doc.items:
			if row.item_code:
				row.expense_account = account


def _set_department_accounts(doc) -> None:
	"""Item Group default of the row's department, else the group's default without a department."""
	if not frappe.get_meta("Item Default").has_field("department"):
		return
	items = list({row.item_code for row in doc.items if row.item_code})
	if not items:
		return
	groups = dict(
		frappe.get_all("Item", filters={"name": ["in", items]}, fields=["name", "item_group"], as_list=True)
	)
	accounts = {}
	for row in frappe.get_all(
		"Item Default",
		filters={
			"parenttype": "Item Group",
			"parent": ["in", list(set(groups.values()))],
			"company": doc.company,
			"expense_account": ["is", "set"],
		},
		fields=["parent", "department", "expense_account"],
		order_by="idx",
	):
		accounts.setdefault((row.parent, row.department or None), row.expense_account)
	for row in doc.items:
		group = groups.get(row.item_code)
		account = accounts.get((group, row.get("department") or None)) or accounts.get((group, None))
		if account:
			row.expense_account = account


def validate_manufacture_account(doc) -> None:
	if doc.stock_entry_type != "Manufacture":
		return
	account = frappe.get_cached_value("Company", doc.company, "stock_adjustment_account")
	wrong = [str(row.idx) for row in doc.items if account and row.expense_account != account]
	if wrong:
		frappe.throw(
			"<b>خطا در اعتبارسنجی حساب‌ها:</b><br>"
			f"تمامی دیفرنس اکانت‌ها باید دقیقاً برابر با «{account}» باشند.<br><br>"
			f"لطفاً حساب را در <b>ردیف(های) {'، '.join(wrong)}</b> از جدول آیتم‌ها اصلاح کنید."
		)


def set_receipt_accounts(doc) -> None:
	"""Clearing and service accounts of a Subcontracting Receipt, from settings."""
	rule = next((r for r in setting("subcontracting_accounts") or () if r.company == doc.company), None)
	if not rule:
		return
	for row in doc.get("items") or ():
		if rule.clearing_account:
			row.expense_account = rule.clearing_account
		if rule.service_account:
			row.service_expense_account = rule.service_account
	for row in doc.get("supplied_items") or ():
		if rule.clearing_account:
			row.expense_account = rule.clearing_account
