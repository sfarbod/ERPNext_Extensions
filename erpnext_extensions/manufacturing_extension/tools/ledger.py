# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Shared parts of the tools that correct posted stock: roles, freezes, balance check and repost."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt, formatdate, get_datetime, getdate

ALLOWED_ROLES = ["System Manager", "Stock Manager"]
REPOST = "Repost Item Valuation"
PRECISION = 6


def user_has(role: str | None) -> bool:
	return frappe.session.user == "Administrator" or bool(role and role in frappe.get_roles())


def check_freeze(company: str, dates, voucher_types) -> None:
	"""Refuse to touch a frozen or closed period. Core checks only the repost's own start date."""
	from erpnext.accounts.general_ledger import validate_accounting_period
	from erpnext.stock.doctype.stock_ledger_entry.stock_ledger_entry import check_stock_frozen_date

	dates = sorted({getdate(date) for date in dates})
	check_stock_frozen_date(dates[0])

	frozen_till, role = frappe.db.get_value(
		"Company", company, ["accounts_frozen_till_date", "role_allowed_for_frozen_entries"]
	)
	if frozen_till and dates[0] <= getdate(frozen_till) and not user_has(role):
		frappe.throw(_("Accounts are frozen up to {0}").format(formatdate(frozen_till)))

	for voucher_type in sorted(set(voucher_types)):
		for date in dates:
			validate_accounting_period(
				[frappe._dict(posting_date=date, company=company, voucher_type=voucher_type)]
			)


def check_no_pending_repost(vouchers, item_warehouses) -> None:
	"""Wait for reposts of these vouchers, and for one that is walking the same ledger right now."""
	pending = frappe.get_all(
		REPOST,
		filters={
			"voucher_no": ("in", list(vouchers)),
			"docstatus": 1,
			"status": ("in", ["Queued", "In Progress"]),
		},
		pluck="voucher_no",
	)
	pairs = set(item_warehouses)
	running = frappe.get_all(
		REPOST,
		filters={
			"based_on": "Item and Warehouse",
			"item_code": ("in", sorted({item for item, _warehouse in pairs})),
			"docstatus": 1,
			"status": "In Progress",
		},
		fields=["item_code", "warehouse"],
	)
	pending += [
		f"{row.item_code} @ {row.warehouse}" for row in running if (row.item_code, row.warehouse) in pairs
	]
	if pending:
		frappe.throw(
			_("A Repost Item Valuation is still queued / in progress for {0}. Wait for it to finish.").format(
				", ".join(sorted(set(pending)))
			)
		)


def find_shortfall(rows, opening=0):
	"""First row, in ledger order, after which the running balance is negative."""
	balance = flt(opening)
	for row in sorted(rows, key=lambda row: (get_datetime(row.posting_datetime), get_datetime(row.creation))):
		balance += flt(row.qty)
		if flt(balance, PRECISION) < 0:
			return frappe._dict(
				balance=flt(balance, PRECISION),
				posting_datetime=row.posting_datetime,
				voucher_no=row.voucher_no,
			)
	return None


def queue_reposts(starts: dict, company: str) -> list[str]:
	"""One repost per (item, warehouse), each from its own first affected datetime."""
	names = []
	for (item_code, warehouse), start in sorted(starts.items()):
		start = get_datetime(start)
		repost = frappe.new_doc(REPOST)
		repost.update(
			{
				"based_on": "Item and Warehouse",
				"item_code": item_code,
				"warehouse": warehouse,
				"posting_date": str(start.date()),
				"posting_time": str(start.time()),
				"company": company,
				"allow_negative_stock": 1,
				"allow_zero_rate": 0,
			}
		)
		repost.flags.ignore_permissions = True
		repost.submit()
		names.append(repost.name)

	# The worker must see the committed entries.
	frappe.db.after_commit.add(start_reposting)
	return names


def start_reposting() -> None:
	from erpnext.stock.doctype.repost_item_valuation.repost_item_valuation import (
		execute_repost_item_valuation,
	)

	try:
		execute_repost_item_valuation()
	except Exception:
		# The change is committed and the hourly scheduler picks the reposts up anyway.
		frappe.logger("manufacturing_extension").warning("Could not start reposting now", exc_info=True)


def add_audit_comment(doctype: str, name: str, content: str, comment_type: str = "Info") -> str:
	comment = frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": comment_type,
			"reference_doctype": doctype,
			"reference_name": name,
			"content": content,
		}
	).insert(ignore_permissions=True)
	return comment.name
