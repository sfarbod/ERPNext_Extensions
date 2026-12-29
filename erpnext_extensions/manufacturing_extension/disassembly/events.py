# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Document events of disassembly Job Cards and their Stock Entries.

Each document is checked once on save and once on submit. Before core validates, only what core needs
is filled in.
"""

from __future__ import annotations

import frappe
from frappe.utils import cint, flt

from erpnext_extensions.manufacturing_extension.common import TRANSFER, job_card_header, lock, same_qty
from erpnext_extensions.manufacturing_extension.corrective.costs import (
	limit_to_unbooked_cost,
	set_missing_hour_rate,
)
from erpnext_extensions.manufacturing_extension.disassembly import core, costing
from erpnext_extensions.manufacturing_extension.disassembly.core import FLAG, MANUFACTURE
from erpnext_extensions.manufacturing_extension.rules.job_card_flow import write_material_balance

# --- Job Card ---------------------------------------------------------------------------------


def job_card_before_validate(doc) -> None:
	"""Checked before core, which would fill an empty material table from the Work Order."""
	if not doc.get(FLAG):
		old = doc.get_doc_before_save()
		if old and old.get(FLAG):
			frappe.throw("علامت دیس‌اسمبل کارت قابل حذف نیست.")
		return
	set_missing_hour_rate(doc)
	if core.is_submitting(doc):
		return
	_lock_job_card(doc)
	core.check_card(doc)
	costing.check_secondary_rows(doc)


def job_card_validate(doc) -> None:
	if doc.get(FLAG):
		core.check_not_planned_operation(doc)


def job_card_before_submit(doc) -> None:
	if not doc.get(FLAG):
		return
	_lock_job_card(doc)
	source = core.check_card(doc)
	costing.check_secondary_rows(doc, require_factors=True)
	core.check_completed(doc, source, core.get_movements(doc))
	costing.check_rejects_within_loss(doc)


def job_card_on_submit(doc) -> None:
	"""Core has just added up the finished quantity of the card's transfers.

	All material is delivered by now, so a lower total means transfers from before this feature,
	which were submitted without one.
	"""
	if doc.get(FLAG) and not same_qty(doc.transferred_qty, doc.for_quantity):
		core.restore_transferred_qty(doc)


def job_card_before_cancel(doc) -> None:
	if not doc.work_order:
		return
	core.lock_card(doc.work_order, doc.name)
	children = _open_disassembly_cards(doc.name)
	if children:
		frappe.throw(f"ابتدا کارت‌های دیس‌اسمبل وابسته را تعیین تکلیف کنید: {', '.join(children)}")
	if not doc.get(FLAG):
		return
	linked = [
		*frappe.get_all("Stock Entry", filters={"job_card": doc.name, "docstatus": ["!=", 2]}, pluck="name"),
		*frappe.get_all("Material Request", filters={"job_card": doc.name, "docstatus": 1}, pluck="name"),
	]
	if linked:
		frappe.throw(f"ابتدا اسناد وابسته را کنسل/حذف کنید: {', '.join(linked)}")


def job_card_before_update_after_submit(doc) -> None:
	costing.guard_submitted_factors(doc)


def _lock_job_card(doc) -> None:
	core.lock_card(doc.work_order, None if doc.is_new() else doc.name)


def _open_disassembly_cards(source: str) -> list[str]:
	return frappe.get_all(
		"Job Card", filters={"for_job_card": source, FLAG: 1, "docstatus": ["!=", 2]}, pluck="name"
	)


# --- Stock Entry ------------------------------------------------------------------------------


def stock_entry_before_validate(doc) -> None:
	old = doc.get_doc_before_save()
	if old and old.job_card and old.job_card != doc.job_card:
		if frappe.db.get_value("Job Card", old.job_card, FLAG):
			frappe.throw("ارتباط سند ذخیره‌شده با کارت دیس‌اسمبل قابل حذف یا تعویض نیست.")
	card = _load_card(doc)
	if not card:
		return

	doc.from_bom = 0
	doc.bom_no = None
	doc.set_transfer_qty()
	if doc.purpose == TRANSFER:
		qty = core.output_qty_covered(card, doc.items)
		# transfers from before this feature may count for less than they delivered
		doc.fg_completed_qty = min(qty, flt(card.transferred_qty)) if cint(doc.is_return) else qty
	elif doc.purpose == MANUFACTURE:
		if card.docstatus != 1:
			frappe.throw("ابتدا کارت دیس‌اسمبل را سابمیت کنید.")
		doc.fg_completed_qty = core.number(doc.fg_completed_qty) or (
			core.number(card.total_completed_qty) + core.number(card.process_loss_qty)
		)
		costing.check_secondary_rows(card, require_factors=True)
		costing.copy_factors(doc, card)
		limit_to_unbooked_cost(doc)


def stock_entry_validate(doc) -> None:
	if core.is_submitting(doc) or not _is_disassembly(doc):
		return
	core.check_entry(doc, doc.flags.disassembly_card)


def stock_entry_before_submit(doc) -> None:
	if not _is_disassembly(doc):
		return
	card = doc.flags.disassembly_card
	core.check_entry(doc, card, submitting=True)
	if doc.purpose == MANUFACTURE:
		costing.check_costing(doc, card)
		costing.check_rejects_within_loss(card)


def stock_entry_on_submit(doc) -> None:
	"""Core keeps transferred, consumed and manufactured quantity; the site's own three follow here."""
	if _is_disassembly(doc):
		write_material_balance(doc.job_card)


def stock_entry_on_cancel(doc) -> None:
	stock_entry_on_submit(doc)


def stock_entry_before_cancel(doc) -> None:
	header = job_card_header(doc)
	if not header:
		return
	if not header.get(FLAG):
		if doc.purpose == MANUFACTURE:
			core.lock_card(header.work_order, header.name)
			children = _open_disassembly_cards(header.name)
			if children:
				frappe.throw(
					f"کارت مبدأ دیس‌اسمبل وابسته دارد؛ ابتدا آن‌ها را تعیین تکلیف کنید: {', '.join(children)}"
				)
		return
	core.lock_card(header.work_order, header.name)
	if doc.purpose != TRANSFER:
		return
	if frappe.db.exists("Stock Entry", {"job_card": header.name, "purpose": MANUFACTURE, "docstatus": 1}):
		frappe.throw("ابتدا Manufacture همین کارت را کنسل کنید.")
	core.get_movements(frappe.get_doc("Job Card", header.name), exclude=doc.name)


def _is_disassembly(doc) -> bool:
	header = job_card_header(doc)
	return bool(header and header.get(FLAG))


def _load_card(doc):
	"""Lock and load the entry's card. The later events of the same save use this copy."""
	doc.flags.disassembly_card = None
	if _is_disassembly(doc):
		header = job_card_header(doc)
		core.lock_card(header.work_order, header.name)
		doc.flags.disassembly_card = frappe.get_doc("Job Card", header.name)
	return doc.flags.disassembly_card
