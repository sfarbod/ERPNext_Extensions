# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Whitelisted actions of the corrective flow."""

from __future__ import annotations

import frappe
from frappe.query_builder.functions import Sum
from frappe.utils import cint, flt

from erpnext_extensions.manufacturing_extension.common import TOLERANCE
from erpnext_extensions.manufacturing_extension.corrective.cards import (
	check_source,
	check_warehouses,
	clear_plan_links,
	load_items,
	load_locked,
	positive_qty,
)
from erpnext_extensions.manufacturing_extension.corrective.manufacture import make_manufacture
from erpnext_extensions.manufacturing_extension.corrective.movements import material_balance
from erpnext_extensions.manufacturing_extension.registry import require
from erpnext_extensions.manufacturing_extension.rules.job_card_flow import write_material_balance

FEATURE = "corrective"

# Progress of the source card that a new card must not inherit. Sites have only some of the custom ones.
RESET_TO_ZERO = (
	"is_subcontracted",
	"skip_material_transfer",
	"backflush_from_wip_warehouse",
	"custom_disassembly_job_card",
	"total_completed_qty",
	"manufactured_qty",
	"transferred_qty",
	"process_loss_qty",
	"pending_qty",
	"requested_qty",
	"total_time_in_mins",
	"is_paused",
	"custom_material_transferred",
	"custom_fg_deliverred",
	"custom_real_qty_to_manufacture",
)
RESET_TO_EMPTY = (
	"actual_start_date",
	"actual_end_date",
	"expected_start_date",
	"expected_end_date",
	"quality_inspection",
	"serial_and_batch_bundle",
	"serial_no",
	"amended_from",
	"ref_no_pr",
	"release_number",
	"shelf",
	"custom_rk_doc_nos",
	"custom_rk_atf_nos",
)
RESET_TABLES = ("time_logs", "scheduled_time_logs", "employee", "sub_operations", "secondary_items", "items")


@frappe.whitelist()
def get_rework_info(job_card: str) -> dict:
	"""Quantity, warehouse and batch to suggest for a rework of this card's output."""
	require(FEATURE)
	card = frappe.get_doc("Job Card", job_card)
	card.check_permission("read")
	quantity, batches = _source_output(card)
	return {
		"maximum": quantity,
		"warehouse": card.target_warehouse,
		"batch_no": batches[0] if len(batches) == 1 else None,
	}


@frappe.whitelist(methods=["POST"])
def create_corrective_card(
	job_card: str, operation: str, qty: float, warehouse: str | None = None, batch_no: str | None = None
) -> dict:
	require(FEATURE)
	frappe.has_permission("Job Card", "create", throw=True)
	source = load_locked(job_card)
	source.check_permission("read")
	maximum, _batches = _source_output(source)
	warehouse = warehouse or source.target_warehouse
	item = load_items([source.finished_good])[source.finished_good]
	qty = positive_qty(qty, item.stock_uom)
	if qty - maximum > TOLERANCE:
		frappe.throw(
			f"مقدار اصلاحی باید مثبت و حداکثر برابر جمع پاس و ریجکت ثبت‌شدهٔ کارت مبدأ باشد: {maximum}"
		)
	if not frappe.db.get_value("Operation", operation, "is_corrective_operation"):
		frappe.throw("عملیات اصلاحی معتبر انتخاب کنید.")
	check_warehouses([warehouse], source.company)
	if batch_no and frappe.db.get_value("Batch", batch_no, "item") != source.finished_good:
		frappe.throw("بچ انتخاب‌شده متعلق به محصول این کارت نیست.")
	if item.has_batch_no and not batch_no:
		frappe.throw("بچ همان پارت را انتخاب کنید.")

	card = _new_card(source, item, operation, qty, warehouse, batch_no)
	card.insert()
	card.add_comment(
		"Comment",
		f"کارت اصلاحی از {source.name} ساخته شد. ورودی می‌تواند از پاس یا ریجکت همان پارت تأمین شود.",
	)
	return {"job_card": card.name}


@frappe.whitelist(methods=["POST"])
def make_manufacture_entry(job_card: str, submit: int | bool | None = 0) -> dict:
	"""Make the card's Manufacture entry, or return the one that already exists."""
	require(FEATURE)
	card = load_locked(job_card)
	card.check_permission("write")
	check_source(card)
	if card.docstatus != 1:
		frappe.throw("ابتدا کارت اصلاحی را سابمیت کنید.")
	existing = frappe.db.get_value(
		"Stock Entry", {"job_card": card.name, "purpose": "Manufacture", "docstatus": ["!=", 2]}, "name"
	)
	if existing:
		frappe.has_permission("Stock Entry", "read", doc=existing, throw=True)
		return {"name": existing, "existing": 1}

	frappe.has_permission("Stock Entry", "create", throw=True)
	if cint(submit):
		frappe.has_permission("Stock Entry", "submit", throw=True)
	return {"name": make_manufacture(card, submit=bool(cint(submit))).name, "existing": 0}


@frappe.whitelist(methods=["POST"])
def rebuild_quantities(job_card: str) -> dict:
	"""Recompute the card's movement counters from submitted entries. Reported work is not touched."""
	require(FEATURE)
	card = load_locked(job_card)
	card.check_permission("write")
	if card.docstatus == 2:
		frappe.throw("کارت کنسل‌شده قابل اصلاح نیست.")
	check_source(card)
	material_balance(card)

	clear_plan_links(card)
	frappe.db.set_value(
		"Job Card",
		card.name,
		{"operation_id": None, "operation_row_id": 0, "sequence_id": 0},
		update_modified=False,
	)
	# core recomputes per Stock Entry row, so give it one row for each material of the card
	entry = frappe.new_doc("Stock Entry")
	entry.job_card = card.name
	for row in card.items:
		entry.append("items", {"job_card_item": row.name, "item_code": row.item_code})
	card.set_transferred_qty()
	card.set_transferred_qty_in_job_card_item(entry)
	card.set_consumed_qty_in_job_card_item(entry)
	card.set_manufactured_qty()
	write_material_balance(card.name)
	card.add_comment(
		"Comment",
		"شمارنده‌های انتقال و تولید از اسناد سابمیت‌شده بازسازی شد؛ زمان و مقادیر گزارش تولید تغییر نکرد.",
	)
	return {"job_card": card.name}


def _source_output(card) -> tuple[float, list[str | None]]:
	"""Good and rejected units the card produced, and their batches."""
	if card.docstatus != 1 or cint(card.is_corrective_job_card) or not card.finished_good:
		frappe.throw("کارت مبدأ باید کارت عادیِ نیمه‌ساخته و سابمیت‌شده باشد.")
	if not card.track_semi_finished_goods:
		frappe.throw("این مسیر مخصوص رهگیری نیمه‌ساخته است.")
	entry, detail = frappe.qb.DocType("Stock Entry"), frappe.qb.DocType("Stock Entry Detail")
	rows = (
		frappe.qb.from_(detail)
		.join(entry)
		.on(entry.name == detail.parent)
		.select(detail.batch_no, Sum(detail.transfer_qty))
		.where(
			(entry.docstatus == 1)
			& (entry.job_card == card.name)
			& (entry.purpose == "Manufacture")
			& (detail.item_code == card.finished_good)
			& detail.t_warehouse.isnotnull()
			& ((detail.is_finished_item == 1) | (detail.secondary_item_type == "Scrap"))
		)
		.groupby(detail.batch_no)
	).run()
	quantity = card.manufactured_qty if card.is_subcontracted else sum(flt(qty) for _batch, qty in rows)
	return flt(quantity), [batch_no for batch_no, _qty in rows]


def _new_card(source, item, operation, qty, warehouse, batch_no):
	from erpnext.manufacturing.doctype.job_card.job_card import make_corrective_job_card

	card = make_corrective_job_card(source.name, operation=operation, for_operation=source.operation)
	card.update({fieldname: 0 for fieldname in RESET_TO_ZERO if card.meta.has_field(fieldname)})
	card.update({fieldname: None for fieldname in RESET_TO_EMPTY if card.meta.has_field(fieldname)})
	for fieldname in RESET_TABLES:
		if card.meta.has_field(fieldname):
			card.set(fieldname, [])
	clear_plan_links(card)
	card.status = "Open"
	card.for_quantity = qty
	card.source_warehouse = warehouse
	for fieldname in ("batch_no", "custom_batch_id"):
		if card.meta.has_field(fieldname):
			card.set(fieldname, batch_no)
	card.append(
		"items",
		{
			"item_code": item.name,
			"item_name": item.item_name,
			"description": item.description,
			"item_group": item.item_group,
			"uom": item.stock_uom,
			"stock_uom": item.stock_uom,
			"required_qty": qty,
			"source_warehouse": warehouse,
		},
	)
	card.set_sub_operations()
	return card
