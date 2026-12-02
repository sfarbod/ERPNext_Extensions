# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Temporary ERPNext #70027 / PR #70192 — good qty for Job Card operating cost.

# TEMPORARY ERPNext COMPATIBILITY FIX
# Upstream issue: ERPNext #70027
# Upstream fix: PR #70192
# Target ERPNext version: 16.60.x
# REMOVE this compatibility code once the installed ERPNext release
# includes the official fix and regression tests confirm equivalent behavior.

On ERPNext 16.60.0 the Record Output path books operating cost through
``add_operating_cost_component_wise``, which uses ``fg_completed_qty``
(includes process loss) for both amount and qty. Official PR #70192 only
patches ``_get_operation_cost_and_qty``; that is sufficient on current
``version-16-hotfix`` because component-wise already calls it, but on
16.60.0 component-wise still has inline qty math. This module therefore
patches **both**:

1. ``bom.add_operating_cost_component_wise`` — primary Record Output path
2. ``bom._get_operation_cost_and_qty`` — non-component / fallback path

Classic Work Order entries (no ``job_card``) keep ``fg_completed_qty``.
"""

from __future__ import annotations

import frappe
from frappe.utils import flt

_ATTR_FLAG_CW = "_ee_compat_70027_component_wise_patched"
_ATTR_ORIG_CW = "_ee_compat_70027_component_wise_orig"
_ATTR_FLAG_GQ = "_ee_compat_70027_get_qty_patched"
_ATTR_ORIG_GQ = "_ee_compat_70027_get_qty_orig"


def good_qty_for_operating_cost(stock_entry) -> float:
	"""Qty used to allocate operating cost: good units when a Job Card entry."""
	qty = flt(stock_entry.fg_completed_qty)
	# TEMPORARY ERPNext COMPATIBILITY FIX
	# Upstream issue: ERPNext #70027
	# Upstream fix: PR #70192
	# Target ERPNext version: 16.60.x
	# REMOVE this compatibility code once the installed ERPNext release
	# includes the official fix and regression tests confirm equivalent behavior.
	if stock_entry.get("job_card"):
		precision = None
		if hasattr(stock_entry, "precision"):
			try:
				precision = stock_entry.precision("fg_completed_qty")
			except Exception:
				precision = None
		qty = flt(qty - flt(stock_entry.get("process_loss_qty")), precision)
	return qty


def _get_operation_cost_and_qty(stock_entry, work_order, operation):
	# TEMPORARY ERPNext COMPATIBILITY FIX
	# Upstream issue: ERPNext #70027
	# Upstream fix: PR #70192
	# Target ERPNext version: 16.60.x
	# REMOVE this compatibility code once the installed ERPNext release
	# includes the official fix and regression tests confirm equivalent behavior.
	from erpnext.stock.doctype.stock_entry.stock_entry import get_consumed_operating_cost

	qty = good_qty_for_operating_cost(stock_entry)
	if not flt(operation.completed_qty):
		cost_per_unit = (
			flt(operation.planned_operating_cost) / flt(work_order.qty) if work_order.qty else 0
		)
		return cost_per_unit * qty, qty

	consumed = get_consumed_operating_cost(work_order.name, stock_entry.bom_no, operation.name)
	remaining_cost = flt(operation.actual_operating_cost) - sum(flt(row.consumed_cost) for row in consumed)
	remaining_qty = flt(operation.completed_qty) - max((flt(row.consumed_qty) for row in consumed), default=0)
	if remaining_qty <= 0:
		return 0, 0

	qty = min(remaining_qty, qty)
	return remaining_cost / remaining_qty * qty, qty


def add_operating_cost_component_wise(
	stock_entry, work_order=None, op_expense_account=None, job_card=None
):
	"""16.60 component-wise path with Job Card good-qty cap (PR #70192 intent).

	# TEMPORARY ERPNext COMPATIBILITY FIX
	# Upstream issue: ERPNext #70027
	# Upstream fix: PR #70192
	# Target ERPNext version: 16.60.x
	# REMOVE this compatibility code once the installed ERPNext release
	# includes the official fix and regression tests confirm equivalent behavior.
	"""
	import erpnext.manufacturing.doctype.bom.bom as bom_mod
	from erpnext.stock.doctype.stock_entry.stock_entry import get_consumed_operating_cost

	if not work_order:
		return False

	cost_added = False
	entry_qty = good_qty_for_operating_cost(stock_entry)

	for row in work_order.operations:
		if job_card and job_card.operation_id != row.name:
			continue

		if not row.actual_operation_time:
			continue

		workstation_cost = frappe.get_all(
			"Workstation Cost",
			fields=["operating_component", "operating_cost"],
			filters={
				"parent": row.workstation,
				"parenttype": "Workstation",
			},
		)

		consumed_operating_cost = (
			get_consumed_operating_cost(work_order.name, stock_entry.bom_no, row.name) or []
		)
		total_component_rate = sum(flt(wc.operating_cost) for wc in workstation_cost)
		for wc in workstation_cost:
			expense_account = (
				bom_mod.get_component_account(wc.operating_component, stock_entry.company)
				or op_expense_account
			)
			consumed_op_cost = next(
				(
					cost
					for cost in consumed_operating_cost
					if cost.get("operating_component") == wc.operating_component
				),
				{},
			)
			actual_cp_operating_cost = bom_mod.get_component_operating_cost(
				wc, row, consumed_op_cost, total_component_rate
			)

			remaining_qty = flt(row.completed_qty) - flt(consumed_op_cost.get("consumed_qty", 0))
			# Mirror upstream ``_get_operation_cost_and_qty``: exhausted / over-consumed
			# remaining qty must not produce a negative Landed Cost Taxes qty.
			if remaining_qty <= 0:
				continue

			per_unit_cost = actual_cp_operating_cost / remaining_qty
			operating_cost = per_unit_cost * entry_qty
			row_qty = min(remaining_qty, entry_qty)
			if row_qty <= 0:
				continue

			if actual_cp_operating_cost:
				stock_entry.append(
					"additional_costs",
					{
						"expense_account": expense_account,
						"description": frappe._("{0} Operating Cost for operation {1}").format(
							wc.operating_component, row.operation
						),
						"amount": flt(
							min(operating_cost, actual_cp_operating_cost),
							frappe.get_precision("Landed Cost Taxes and Charges", "amount"),
						),
						"has_operating_cost": 1,
						"operation_id": row.name,
						"operating_component": wc.operating_component,
						"qty": row_qty,
					},
				)
				cost_added = True

	return cost_added


def apply_patch() -> None:
	"""Idempotently install the #70027 temporary compatibility patches."""
	# TEMPORARY ERPNext COMPATIBILITY FIX
	# Upstream issue: ERPNext #70027
	# Upstream fix: PR #70192
	# Target ERPNext version: 16.60.x
	# REMOVE this compatibility code once the installed ERPNext release
	# includes the official fix and regression tests confirm equivalent behavior.
	import erpnext.manufacturing.doctype.bom.bom as bom_mod

	if not getattr(bom_mod, _ATTR_FLAG_GQ, False):
		setattr(bom_mod, _ATTR_ORIG_GQ, bom_mod._get_operation_cost_and_qty)
		setattr(bom_mod, _ATTR_FLAG_GQ, True)
	bom_mod._get_operation_cost_and_qty = _get_operation_cost_and_qty

	if not getattr(bom_mod, _ATTR_FLAG_CW, False):
		setattr(bom_mod, _ATTR_ORIG_CW, bom_mod.add_operating_cost_component_wise)
		setattr(bom_mod, _ATTR_FLAG_CW, True)
	bom_mod.add_operating_cost_component_wise = add_operating_cost_component_wise
