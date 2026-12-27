# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Split an untouched draft Job Card: it keeps ``qty`` and a new card takes the remainder."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt

from erpnext_extensions.manufacturing_extension.common import lock
from erpnext_extensions.manufacturing_extension.registry import require


@frappe.whitelist(methods=["POST"])
def split(job_card: str, qty: float) -> dict:
	require("job_card_tools")
	lock("Work Order", frappe.db.get_value("Job Card", job_card, "work_order"))
	doc = frappe.get_doc("Job Card", job_card, for_update=True)
	doc.check_permission("write")
	frappe.has_permission("Job Card", "create", throw=True)
	check_untouched(doc)

	precision = doc.precision("for_quantity")
	original = flt(doc.for_quantity, precision)
	qty = flt(qty, precision)
	if qty <= 0:
		frappe.throw(_("Qty must be greater than zero."))
	if qty > original:
		frappe.throw(
			_("Qty cannot be greater than the Job Card's Qty To Manufacture ({0}).").format(original)
		)

	remaining = flt(original - qty, precision)
	if remaining <= 0:
		frappe.msgprint(_("Qty equals the Job Card's Qty To Manufacture; nothing to split."), alert=True)
		return {"job_card": doc.name, "new_job_card": None, "qty": qty, "remaining": 0}

	# Taken before the first save, which books this card's share.
	new_doc = frappe.copy_doc(doc)
	time_required = flt(doc.time_required)

	set_quantity(doc, qty, time_required * qty / original)
	doc.save()  # core rescales the raw materials to the new quantity

	reset_progress(new_doc)
	set_quantity(new_doc, remaining, time_required * remaining / original)
	new_doc.insert()  # core fills the raw materials with what the first card left

	return {"job_card": doc.name, "new_job_card": new_doc.name, "qty": qty, "remaining": remaining}


def check_untouched(doc) -> None:
	name = doc.name
	if doc.docstatus != 0:
		frappe.throw(_("Job Card {0} is not a draft.").format(name))
	if doc.is_corrective_job_card or doc.is_subcontracted:
		frappe.throw(
			_("Job Card {0} is a corrective or subcontracted card and cannot be split.").format(name)
		)
	if doc.time_logs:
		frappe.throw(_("Job Card {0} already has time logs; the job was started.").format(name))
	if any(
		flt(doc.get(field))
		for field in ("transferred_qty", "total_completed_qty", "manufactured_qty", "process_loss_qty")
	):
		frappe.throw(_("Job Card {0} already has transferred or completed quantity.").format(name))
	if doc.has_stock_entry():
		frappe.throw(_("A Stock Entry already exists against Job Card {0}.").format(name))
	if flt(doc.requested_qty) or frappe.db.exists(
		"Material Request", {"job_card": name, "docstatus": ("!=", 2)}
	):
		# The request points at this card's rows, for the whole quantity.
		frappe.throw(
			_("Material was already requested for Job Card {0}. Cancel its Material Requests first.").format(
				name
			)
		)


def set_quantity(doc, qty, time_required) -> None:
	doc.for_quantity = qty
	doc.time_required = flt(time_required, 6)
	doc.set("secondary_items", [])
	doc.set_secondary_items()


def reset_progress(doc) -> None:
	doc.status = "Open"
	doc.requested_qty = 0
	doc.pending_qty = 0
	doc.quality_inspection = None
	doc.serial_and_batch_bundle = None
	for table in ("items", "time_logs", "scheduled_time_logs"):
		doc.set(table, [])
