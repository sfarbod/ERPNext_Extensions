# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Feature switches are read-only here: ``cutover`` flips them together with the scripts they replace."""

from __future__ import annotations

import frappe
from frappe.model.document import Document


class ManufacturingExtensionSettings(Document):
	def validate(self):
		for row in self.stock_entry_accounts:
			self.validate_account(row, "account")
		for row in self.subcontracting_accounts:
			self.validate_account(row, "clearing_account")
			self.validate_account(row, "service_account")

	def validate_account(self, row, fieldname: str) -> None:
		name = row.get(fieldname)
		if not name:
			return
		account = frappe.db.get_value("Account", name, ["company", "is_group", "disabled"], as_dict=True)
		if account.company != row.company or account.is_group or account.disabled:
			frappe.throw(
				frappe._("Row #{0}: {1} must be an active ledger account of {2}.").format(
					row.idx, frappe.bold(name), frappe.bold(row.company)
				)
			)

	def on_update(self):
		frappe.clear_cache()  # boot data carries the switches
