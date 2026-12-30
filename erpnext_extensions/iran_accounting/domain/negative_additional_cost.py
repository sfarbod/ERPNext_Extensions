# Copyright (c) 2026, ERPNext Extensions contributors
"""Reject negative Additional Cost rows on Material Transfer and Manufacture.

The rule is scoped to those two Stock Entry purposes. Other purposes, and
Sales, Purchase, and return documents, keep their existing Additional Cost
behavior. Mixed rows are rejected when any individual cost row is negative,
even if the rows add up to zero or a positive total.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt

NEGATIVE_ADDITIONAL_COST_REJECT_PURPOSES = frozenset({"Material Transfer", "Manufacture"})


def additional_cost_row_is_negative(cost) -> bool:
	"""True when the cost row amount or its company-currency amount is negative."""
	return flt(cost.get("amount")) < 0 or flt(cost.get("base_amount")) < 0


def _row_amount(cost) -> float:
	base = cost.get("base_amount")
	if base is not None and flt(base):
		return flt(base)
	return flt(cost.get("amount"))


def assert_no_negative_additional_cost(doc) -> None:
	"""Throw before save or submit when a scoped Stock Entry has a negative cost row."""
	if getattr(doc, "doctype", None) != "Stock Entry":
		return
	if doc.get("purpose") not in NEGATIVE_ADDITIONAL_COST_REJECT_PURPOSES:
		return

	label = f"{doc.doctype} {doc.get('name') or _('(new)')}"
	for cost in doc.get("additional_costs") or []:
		if not additional_cost_row_is_negative(cost):
			continue
		account = cost.get("expense_account") or _("(no expense account)")
		frappe.throw(
			_("{0}: Additional Cost row {1} ({2}) must not be negative ({3}).").format(
				label, cost.get("idx") or "?", account, _row_amount(cost)
			),
			title=_("Negative Additional Cost"),
		)
