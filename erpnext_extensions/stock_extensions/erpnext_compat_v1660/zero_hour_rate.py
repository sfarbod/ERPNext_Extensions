# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Temporary ERPNext #69519 / PR #69885 — cost Job Cards without a stored rate.

# TEMPORARY ERPNext COMPATIBILITY FIX
# Upstream issue: ERPNext #69519
# Upstream fix: PR #69885
# Target ERPNext version: 16.60.x (capability-safe on 16.62.x)
# REMOVE this compatibility code once the installed ERPNext release
# includes the official fix and regression tests confirm equivalent behavior.

Two upstream changes, adapted for ERPNext 16.60.0:

A. ``WorkOrder.get_job_card_operating_costs`` — when a Job Card has
   ``hour_rate = 0`` on the operation's own workstation, cost it at the
   Work Order operation rate; a zero rate on another workstation stays 0
   (falls back to that workstation's stored rate, which may also be 0).

B. ``bom.add_additional_cost`` — recalculate Work Order operating cost
   before booking additional costs when a Job Card is present (Record
   Output), so Job Cards submitted before this fix are costed too.

On ERPNext 16.62+, Core already ships (A) via PR #69885, and Job Card
Record Output already calls ``calculate_operating_cost()`` immediately
before ``add_additional_cost``. Capability detection therefore **skips**
both wrappers when Core's Work Order method already contains the
``legacy_rate`` Case expression — avoiding duplicate monkey-patches while
preserving 16.60 behaviour.
"""

from __future__ import annotations

import inspect

import frappe
from frappe.query_builder import Case
from frappe.query_builder.functions import IfNull, Sum
from frappe.utils import flt

_ATTR_FLAG_WO = "_ee_compat_69519_wo_patched"
_ATTR_ORIG_WO = "_ee_compat_69519_wo_orig"
_ATTR_SKIP_WO = "_ee_compat_69519_wo_skipped"
_ATTR_FLAG_AAC = "_ee_compat_69519_add_additional_cost_patched"
_ATTR_ORIG_AAC = "_ee_compat_69519_add_additional_cost_orig"
_ATTR_SKIP_AAC = "_ee_compat_69519_add_additional_cost_skipped"


def _callable_source(fn) -> str:
	try:
		return inspect.getsource(fn)
	except (OSError, TypeError):
		return ""


def core_wo_handles_zero_hour_rate(work_order_cls) -> bool:
	"""True when Core ``get_job_card_operating_costs`` already applies #69885.

	Detection looks for the upstream ``legacy_rate`` Case used when
	``job_card.hour_rate`` is null/zero (present on ERPNext 16.62.0+).
	"""
	fn = getattr(work_order_cls, _ATTR_ORIG_WO, None)
	if fn is None:
		fn = getattr(work_order_cls, "get_job_card_operating_costs", None)
	if not fn:
		return False
	src = _callable_source(fn)
	return "legacy_rate" in src and "hour_rate" in src and "IfNull" in src


def resolve_job_card_hour_rate(
	job_card_hour_rate,
	job_card_workstation,
	operation_workstation,
	operation_hour_rate,
	workstation_hour_rate,
) -> float:
	"""Pure-Python equivalent of the upstream PR #69885 hour_rate Case expression.

	# TEMPORARY ERPNext COMPATIBILITY FIX
	# Upstream issue: ERPNext #69519
	# Upstream fix: PR #69885
	# Target ERPNext version: 16.60.x
	# REMOVE this compatibility code once the installed ERPNext release
	# includes the official fix and regression tests confirm equivalent behavior.
	"""
	if flt(job_card_hour_rate) == 0:
		if job_card_workstation == operation_workstation:
			return flt(operation_hour_rate)
		return flt(workstation_hour_rate)
	return flt(job_card_hour_rate)


def get_job_card_operating_costs(self):
	"""Work Order method replacement with zero-rate Job Card fallback.

	# TEMPORARY ERPNext COMPATIBILITY FIX
	# Upstream issue: ERPNext #69519
	# Upstream fix: PR #69885
	# Target ERPNext version: 16.60.x
	# REMOVE this compatibility code once the installed ERPNext release
	# includes the official fix and regression tests confirm equivalent behavior.
	"""
	if self.docstatus != 1 or not self.get("operations"):
		return {}

	job_card = frappe.qb.DocType("Job Card")
	operation = frappe.qb.DocType("Work Order Operation")
	workstation = frappe.qb.DocType("Workstation")
	# Job Cards made before they stored a rate: the operation's rate on its
	# workstation, else their workstation's rate.
	legacy_rate = (
		Case()
		.when(job_card.workstation == operation.workstation, operation.hour_rate)
		.else_(IfNull(workstation.hour_rate, 0))
	)
	hour_rate = Case().when(IfNull(job_card.hour_rate, 0) == 0, legacy_rate).else_(job_card.hour_rate)
	rows = (
		frappe.qb.from_(job_card)
		.join(operation)
		.on(operation.name == job_card.operation_id)
		.left_join(workstation)
		.on(workstation.name == job_card.workstation)
		.select(
			job_card.operation_id,
			Sum(job_card.total_time_in_mins * hour_rate / 60.0).as_("cost"),
		)
		.where(
			(job_card.work_order == self.name)
			& (job_card.docstatus == 1)
			& (IfNull(job_card.is_corrective_job_card, 0) == 0)
		)
		.groupby(job_card.operation_id)
	).run(as_dict=True)
	return {row.operation_id: flt(row.cost) for row in rows}


def add_additional_cost(stock_entry, work_order, job_card=None):
	"""Recalculate WO operating cost before booking when Record Output runs.

	# TEMPORARY ERPNext COMPATIBILITY FIX
	# Upstream issue: ERPNext #69519
	# Upstream fix: PR #69885
	# Target ERPNext version: 16.60.x
	# REMOVE this compatibility code once the installed ERPNext release
	# includes the official fix and regression tests confirm equivalent behavior.
	"""
	import erpnext.manufacturing.doctype.bom.bom as bom_mod

	original = getattr(bom_mod, _ATTR_ORIG_AAC, None)
	if original is None:
		original = bom_mod.add_additional_cost

	if job_card and work_order:
		# the stored cost may predate the current costing
		work_order.calculate_operating_cost()

	return original(stock_entry, work_order, job_card)


def apply_patch() -> None:
	"""Idempotently install #69519 patches only when Core still needs them."""
	# TEMPORARY ERPNext COMPATIBILITY FIX
	# Upstream issue: ERPNext #69519
	# Upstream fix: PR #69885
	# Target ERPNext version: 16.60.x (capability-safe on 16.62.x)
	# REMOVE this compatibility code once the installed ERPNext release
	# includes the official fix and regression tests confirm equivalent behavior.
	from erpnext.manufacturing.doctype.work_order.work_order import WorkOrder

	import erpnext.manufacturing.doctype.bom.bom as bom_mod
	import erpnext.manufacturing.doctype.job_card.job_card as job_card_mod
	import erpnext.stock.doctype.stock_entry.stock_entry as stock_entry_mod

	if core_wo_handles_zero_hour_rate(WorkOrder):
		# 16.62+: Core already costs zero-rate Job Cards; Record Output also
		# recalculates before add_additional_cost. Skip both wrappers.
		setattr(WorkOrder, _ATTR_SKIP_WO, True)
		setattr(bom_mod, _ATTR_SKIP_AAC, True)
		# Undo a prior install (e.g. older extension revision in the same process).
		if getattr(WorkOrder, _ATTR_FLAG_WO, False):
			orig_wo = getattr(WorkOrder, _ATTR_ORIG_WO, None)
			if orig_wo is not None:
				WorkOrder.get_job_card_operating_costs = orig_wo
			for attr in (_ATTR_FLAG_WO, _ATTR_ORIG_WO):
				if hasattr(WorkOrder, attr):
					delattr(WorkOrder, attr)
		if getattr(bom_mod, _ATTR_FLAG_AAC, False):
			orig_aac = getattr(bom_mod, _ATTR_ORIG_AAC, None)
			if orig_aac is not None:
				bom_mod.add_additional_cost = orig_aac
				job_card_mod.add_additional_cost = orig_aac
				stock_entry_mod.add_additional_cost = orig_aac
			for attr in (_ATTR_FLAG_AAC, _ATTR_ORIG_AAC):
				if hasattr(bom_mod, attr):
					delattr(bom_mod, attr)
		return

	if not getattr(WorkOrder, _ATTR_FLAG_WO, False):
		setattr(WorkOrder, _ATTR_ORIG_WO, WorkOrder.get_job_card_operating_costs)
		setattr(WorkOrder, _ATTR_FLAG_WO, True)
	WorkOrder.get_job_card_operating_costs = get_job_card_operating_costs

	if not getattr(bom_mod, _ATTR_FLAG_AAC, False):
		setattr(bom_mod, _ATTR_ORIG_AAC, bom_mod.add_additional_cost)
		setattr(bom_mod, _ATTR_FLAG_AAC, True)
	bom_mod.add_additional_cost = add_additional_cost
	# job_card.py / stock_entry.py import the function by name at module load;
	# rebind those aliases so Record Output and Manufacture use the wrapper.
	job_card_mod.add_additional_cost = add_additional_cost
	stock_entry_mod.add_additional_cost = add_additional_cost
