# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Temporary ERPNext #70027 / PR #70192 — good qty for Job Card operating cost.

# TEMPORARY ERPNext COMPATIBILITY FIX
# Upstream issue: ERPNext #70027
# Upstream fix: PR #70192 (qty) + PR #67807 (component-wise rewrite)
# Target ERPNext version: 16.60.x (and capability-safe on 16.62.x)
# REMOVE this compatibility code once the installed ERPNext release
# includes the official fix and regression tests confirm equivalent behavior.

Capability matrix
-----------------
ERPNext 16.60.x
  - ``add_operating_cost_component_wise`` uses inline qty math and
    ``get_component_operating_cost`` (does **not** call
    ``_get_operation_cost_and_qty``).
  - ``_get_operation_cost_and_qty`` does **not** subtract Job Card process loss.
  - This module therefore patches **both** helpers.

ERPNext 16.62.x (after #67807 / #70192)
  - Component-wise already routes through ``_get_operation_cost_and_qty`` and
    ``_split_by_component_rate``; ``get_component_operating_cost`` was removed.
  - ``_get_operation_cost_and_qty`` already subtracts Job Card ``process_loss_qty``.
  - Replacing component-wise with the 16.60-style body would call the removed
    symbol and raise ``AttributeError`` on Record Output. Detection therefore
    **skips** both replacements when Core already provides the good-qty path.

Detection is source/capability based (not a hard-coded minor version).
"""

from __future__ import annotations

import inspect

import frappe
from frappe.utils import flt

_ATTR_FLAG_CW = "_ee_compat_70027_component_wise_patched"
_ATTR_ORIG_CW = "_ee_compat_70027_component_wise_orig"
_ATTR_SKIP_CW = "_ee_compat_70027_component_wise_skipped"
_ATTR_FLAG_GQ = "_ee_compat_70027_get_qty_patched"
_ATTR_ORIG_GQ = "_ee_compat_70027_get_qty_orig"
_ATTR_SKIP_GQ = "_ee_compat_70027_get_qty_skipped"


def _callable_source(fn) -> str:
	try:
		return inspect.getsource(fn)
	except (OSError, TypeError):
		return ""


def _unpatched(bom_mod, attr_name: str, orig_attr: str):
	"""Return Core's original callable when we already wrapped it."""
	orig = getattr(bom_mod, orig_attr, None)
	if orig is not None:
		return orig
	return getattr(bom_mod, attr_name, None)


def core_component_wise_uses_get_qty(bom_mod) -> bool:
	"""True when Core component-wise already calls ``_get_operation_cost_and_qty``.

	That is the post-#67807 / ERPNext 16.62 layout. On that path the process-loss
	fix belongs only in ``_get_operation_cost_and_qty``; replacing component-wise
	with the 16.60 body would require the removed ``get_component_operating_cost``.
	"""
	fn = _unpatched(bom_mod, "add_operating_cost_component_wise", _ATTR_ORIG_CW)
	if not fn:
		return False
	src = _callable_source(fn)
	return "_get_operation_cost_and_qty" in src


def core_get_qty_handles_job_card_process_loss(bom_mod) -> bool:
	"""True when Core ``_get_operation_cost_and_qty`` already subtracts process loss."""
	fn = _unpatched(bom_mod, "_get_operation_cost_and_qty", _ATTR_ORIG_GQ)
	if not fn:
		return False
	src = _callable_source(fn)
	return "process_loss_qty" in src and "job_card" in src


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


def get_component_operating_cost(wc, row, consumed_op_cost, total_component_rate):
	"""16.60 formula for remaining component cost (Core symbol removed in 16.62).

	Kept as a local adapter so the 16.60-style component-wise path remains
	callable even when Core no longer exports the helper.
	"""
	if flt(row.actual_operating_cost) and total_component_rate:
		cost = flt(row.actual_operating_cost) * flt(wc.operating_cost) / total_component_rate
	else:
		cost = flt(wc.operating_cost) * flt(flt(row.actual_operation_time) / 60.0)

	precision = None
	if hasattr(row, "precision"):
		try:
			precision = row.precision("actual_operating_cost")
		except Exception:
			precision = None
	return flt(cost - flt(consumed_op_cost.get("consumed_cost")), precision)


def _resolve_component_operating_cost(bom_mod):
	"""Prefer Core helper when present; otherwise use the local 16.60 adapter."""
	return getattr(bom_mod, "get_component_operating_cost", None) or get_component_operating_cost


def add_operating_cost_component_wise(
	stock_entry, work_order=None, op_expense_account=None, job_card=None
):
	"""16.60 component-wise path with Job Card good-qty cap (PR #70192 intent).

	Installed only when Core component-wise does **not** already route through
	``_get_operation_cost_and_qty``. On ERPNext 16.62+ this function remains
	available for unit tests / adapters but is not monkey-patched onto Core.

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
	resolve_cost = _resolve_component_operating_cost(bom_mod)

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
			actual_cp_operating_cost = resolve_cost(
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
	"""Idempotently install #70027 patches only when Core still needs them."""
	# TEMPORARY ERPNext COMPATIBILITY FIX
	# Upstream issue: ERPNext #70027
	# Upstream fix: PR #70192 + PR #67807
	# Target ERPNext version: 16.60.x (capability-safe on 16.62.x)
	# REMOVE this compatibility code once the installed ERPNext release
	# includes the official fix and regression tests confirm equivalent behavior.
	import erpnext.manufacturing.doctype.bom.bom as bom_mod

	if core_get_qty_handles_job_card_process_loss(bom_mod):
		setattr(bom_mod, _ATTR_SKIP_GQ, True)
	else:
		if not getattr(bom_mod, _ATTR_FLAG_GQ, False):
			setattr(bom_mod, _ATTR_ORIG_GQ, bom_mod._get_operation_cost_and_qty)
			setattr(bom_mod, _ATTR_FLAG_GQ, True)
		bom_mod._get_operation_cost_and_qty = _get_operation_cost_and_qty

	if core_component_wise_uses_get_qty(bom_mod):
		# 16.62+: keep Core component-wise (uses _get_operation_cost_and_qty +
		# _split_by_component_rate). Do not install the 16.60 body that calls
		# get_component_operating_cost.
		setattr(bom_mod, _ATTR_SKIP_CW, True)
	else:
		if not getattr(bom_mod, _ATTR_FLAG_CW, False):
			setattr(bom_mod, _ATTR_ORIG_CW, bom_mod.add_operating_cost_component_wise)
			setattr(bom_mod, _ATTR_FLAG_CW, True)
		bom_mod.add_operating_cost_component_wise = add_operating_cost_component_wise
		# Ensure the helper exists for the 16.60-style path (and any Core remnant).
		if not hasattr(bom_mod, "get_component_operating_cost"):
			bom_mod.get_component_operating_cost = get_component_operating_cost
