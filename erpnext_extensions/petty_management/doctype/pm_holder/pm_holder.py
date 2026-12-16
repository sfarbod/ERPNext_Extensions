# Copyright (c) 2026, Farbod Siyahpoosh and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from erpnext_extensions.petty_management.services.holder_service import (
	persist_holder_balance_fields,
	validate_holder,
)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def pm_holder_query(doctype, txt, searchfield, start, page_len, filters):
	from erpnext_extensions.petty_management.services.holder_display import pm_holder_query as _query

	return _query(doctype, txt, searchfield, start, page_len, filters)


@frappe.whitelist()
def refresh_pm_holder_balances(name: str) -> dict:
	"""Recalculate and persist live balance fields (Account GL / Available / Pending / Settled)."""
	frappe.has_permission("PM Holder", "write", throw=True)
	if not name or not frappe.db.exists("PM Holder", name):
		frappe.throw(_("PM Holder {0} not found").format(name))
	return persist_holder_balance_fields(name)


class PMHolder(Document):
	def autoname(self):
		if not self.employee or not self.company:
			frappe.throw(_("Employee and Company are required before naming"))
		base = f"{self.employee}-{self.company}"
		if len(base) > 120:
			base = base[:120]
		self.name = base

	def get_title(self):
		from erpnext_extensions.petty_management.services.holder_display import format_pm_holder_title

		return format_pm_holder_title(self.employee_name, self.employee, self.name)

	def validate(self):
		validate_holder(self)
