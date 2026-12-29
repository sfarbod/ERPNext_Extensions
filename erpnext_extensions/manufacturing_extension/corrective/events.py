# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Document events of the corrective flow. Disassembly cards are left to their own feature."""

from __future__ import annotations

import frappe
from frappe.utils import cint

from erpnext_extensions.manufacturing_extension.common import TRANSFER, is_linked_corrective, job_card_header
from erpnext_extensions.manufacturing_extension.corrective.cards import (
	block_open_corrections,
	card_of_entry,
	check_quantities,
	check_source,
	clear_plan_links,
	is_corrective,
	keep_stored_counters,
	load_locked,
	lock_card,
	main_input,
	validate_card,
)
from erpnext_extensions.manufacturing_extension.corrective.costs import (
	limit_to_unbooked_cost,
	set_missing_hour_rate,
)
from erpnext_extensions.manufacturing_extension.corrective.entries import set_header_qty, validate_entry
from erpnext_extensions.manufacturing_extension.corrective.movements import material_balance
from erpnext_extensions.manufacturing_extension.corrective.required_items import apply_patch
from erpnext_extensions.manufacturing_extension.rules.job_card_flow import write_material_balance

ENTRY_PURPOSES = (TRANSFER, "Manufacture")


def job_card_before_validate(doc) -> None:
	stored = doc.get_doc_before_save()
	if stored and is_corrective(stored) and not is_corrective(doc):
		frappe.throw("نوع کورکتیو، محصول یا ارتباط مبدأ کارت موجود قابل حذف/تبدیل نیست.")
	if cint(doc.get("custom_disassembly_job_card")):
		return
	# workers that skipped the request and job hooks must not run core's unpatched methods
	apply_patch()
	_refuse_unmarked_correction(doc)
	set_missing_hour_rate(doc)
	if cint(doc.is_corrective_job_card) and doc.finished_good:
		lock_card(doc)
		validate_card(doc)
		keep_stored_counters(doc)
	elif doc.track_semi_finished_goods and doc.sequence_id and not doc.is_new():
		# the sequence check in validate reads what rework added; hold it still until the save is done
		lock_card(doc)


def _refuse_unmarked_correction(doc) -> None:
	"""A correction made as a normal card has no planned operation, so ERPNext gives it no overhead."""
	if not doc.is_new() or cint(doc.is_corrective_job_card) or doc.operation_id or not doc.work_order:
		return
	if not doc.track_semi_finished_goods or not frappe.get_cached_value(
		"Operation", doc.operation, "is_corrective_operation"
	):
		return
	if frappe.db.exists("Work Order Operation", {"parent": doc.work_order, "operation": doc.operation}):
		return
	frappe.throw(
		f"عملیات {doc.operation} اصلاحی است و در برنامهٔ این ورک‌اردر نیست؛ کارت عادی برای آن سربار نمی‌گیرد. "
		"کارت را از دکمهٔ «دیس‌اسمبل» یا «عملیات اصلاحی» در کارت مبدأ بسازید."
	)


def job_card_validate(doc) -> None:
	# core links the card to a planned operation when the Work Order has one of the same name
	if is_corrective(doc):
		clear_plan_links(doc)


def job_card_before_submit(doc) -> None:
	if not is_corrective(doc):
		return
	input_code = main_input(doc)
	check_quantities(doc, material_balance(doc).of_item(input_code), input_code)
	# the quality rule is set on the source card's operation
	doc.operation_id = frappe.db.get_value("Job Card", doc.for_job_card, "operation_id")
	try:
		doc.validate_inspection()
	finally:
		doc.operation_id = None


def job_card_on_submit(doc) -> None:
	"""Fill the balance of cards whose transfers were posted before the feature was turned on."""
	if is_corrective(doc):
		write_material_balance(doc.name)


def job_card_before_cancel(doc) -> None:
	if cint(doc.get("custom_disassembly_job_card")):
		return
	lock_card(doc)
	block_open_corrections(doc.name)
	if not is_corrective(doc):
		return
	linked = [
		*frappe.get_all("Stock Entry", filters={"job_card": doc.name, "docstatus": ["!=", 2]}, pluck="name"),
		*frappe.get_all("Material Request", filters={"job_card": doc.name, "docstatus": 1}, pluck="name"),
	]
	if linked:
		frappe.throw(f"ابتدا اسناد وابسته را کنسل/حذف کنید: {', '.join(linked)}")


def stock_entry_before_validate(doc) -> None:
	stored = doc.get_doc_before_save()
	if (
		stored
		and stored.job_card
		and stored.job_card != doc.job_card
		and is_corrective(job_card_header(stored))
	):
		frappe.throw("ارتباط سند موجود با کارت اصلاحی قابل تغییر نیست.")
	card = card_of_entry(doc)
	if not card:
		return
	check_source(card)
	set_header_qty(doc, card)
	if doc.purpose == "Manufacture":
		limit_to_unbooked_cost(doc)


def stock_entry_validate(doc) -> None:
	# on submit the full check runs in before_submit, with nothing changed in between
	if doc.docstatus == 0 and (card := card_of_entry(doc)):
		validate_entry(doc, card, submitting=False)


def stock_entry_before_submit(doc) -> None:
	if card := card_of_entry(doc):
		validate_entry(doc, card, submitting=True)


def stock_entry_on_submit(doc) -> None:
	_update_balance(doc)


def stock_entry_on_cancel(doc) -> None:
	_update_balance(doc)


def _update_balance(doc) -> None:
	"""ERPNext has just updated transferred, consumed and manufactured quantities; add what it lacks."""
	if doc.purpose in ENTRY_PURPOSES and is_corrective(job_card_header(doc)):
		write_material_balance(doc.job_card)


def stock_entry_before_cancel(doc) -> None:
	header = job_card_header(doc)
	if not header:
		return
	if is_corrective(header):
		card = load_locked(header.name)
		if doc.purpose != TRANSFER:
			return
		if not cint(doc.is_return) and frappe.db.exists(
			"Stock Entry", {"job_card": card.name, "purpose": "Manufacture", "docstatus": 1}
		):
			frappe.throw("ابتدا Manufacture کارت اصلاحی را کنسل کنید.")
		material_balance(card, exclude=doc.name)
	elif doc.purpose == "Manufacture" and not is_linked_corrective(header):
		load_locked(header.name)
		block_open_corrections(header.name)
