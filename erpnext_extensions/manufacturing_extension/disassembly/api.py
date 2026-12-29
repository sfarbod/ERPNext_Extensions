# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Desk calls of the disassembly flow."""

from __future__ import annotations

import frappe
from frappe.utils import cstr, nowdate, nowtime

from erpnext_extensions.manufacturing_extension.common import TOLERANCE, lock
from erpnext_extensions.manufacturing_extension.corrective.costs import add_card_cost
from erpnext_extensions.manufacturing_extension.disassembly import core, costing
from erpnext_extensions.manufacturing_extension.disassembly.core import FLAG, MANUFACTURE
from erpnext_extensions.manufacturing_extension.registry import require
from erpnext_extensions.manufacturing_extension.rules.job_card_flow import write_material_balance

FEATURE = "disassembly"

# Copied from the card's transfers to the Manufacture header, where the site has the field.
HEADER_FIELDS = (
	"department",
	"cost_center",
	"facility",
	"custom_main_batch_number",
	"custom_receiver_employee",
	"bank_dimension",
	"bank_account_dimension",
	"foreign_purchase_order",
)


@frappe.whitelist(methods=["POST"])
def create_card(job_card: str, operation: str) -> dict:
	"""An unsaved, empty disassembly card for a submitted Job Card."""
	require(FEATURE)
	frappe.has_permission("Job Card", "create", throw=True)
	source = frappe.get_doc("Job Card", job_card)
	source.check_permission("read")
	if source.docstatus != 1 or source.is_corrective_job_card or source.get(FLAG) or not source.finished_good:
		frappe.throw("کارت مبدأ باید کارت عادی سابمیت‌شده با محصول مرحله باشد.")
	work_order = frappe.get_doc("Work Order", source.work_order)
	work_order.check_permission("read")
	if (
		work_order.docstatus != 1
		or work_order.status in ("Closed", "Stopped")
		or not work_order.track_semi_finished_goods
	):
		frappe.throw("ورک‌اردر باید باز و دارای رهگیری نیمه‌ساخته باشد.")
	if not frappe.get_cached_value("Operation", operation, "is_corrective_operation"):
		frappe.throw("عملیات اصلاحی معتبر انتخاب کنید.")

	card = frappe.new_doc("Job Card")
	card.update(
		{
			"company": source.company,
			"work_order": source.work_order,
			"bom_no": work_order.bom_no,
			"production_item": work_order.production_item,
			"is_corrective_job_card": 1,
			FLAG: 1,
			"for_job_card": source.name,
			"for_operation": source.operation,
			"operation": operation,
			"operation_id": None,
			"operation_row_id": 0,
			"sequence_id": 0,
			"track_semi_finished_goods": 1,
			"is_subcontracted": 0,
			"skip_material_transfer": 0,
			"backflush_from_wip_warehouse": 0,
			"for_quantity": 0,
			"source_warehouse": source.target_warehouse or work_order.fg_warehouse,
			"wip_warehouse": source.wip_warehouse or work_order.wip_warehouse,
			"remarks": f"Disassembly of Job Card {source.name}",
		}
	)
	card.set_sub_operations()
	return card.as_dict()


@frappe.whitelist(methods=["POST"])
def make_manufacture(job_card: str) -> dict:
	"""The card's Manufacture: the open one if there is one, else an unsaved draft.

	Saving and submitting the draft runs all costing, batch and accounting rules, so no rates are set
	here. The card's own time is its overhead, as on a corrective card; without it, the next finished
	good of the Work Order would carry it.
	"""
	require(FEATURE)
	frappe.has_permission("Stock Entry", "create", throw=True)
	card = _writable_card(job_card)
	if card.docstatus != 1:
		frappe.throw("ابتدا کارت دیس‌اسمبل را سابمیت کنید.")
	existing = frappe.db.get_value(
		"Stock Entry", {"job_card": card.name, "purpose": MANUFACTURE, "docstatus": ["!=", 2]}
	)
	if existing:
		frappe.has_permission("Stock Entry", "read", doc=existing, throw=True)
		return {"existing": existing}

	costing.check_secondary_rows(card, require_factors=True)
	state = core.get_movements(card)
	entry = _new_manufacture(card)
	_append_rows(entry, card, state)
	_append_card_cost(entry, card)
	entry.set_transfer_qty()
	core.check_entry(entry, card)
	return {"doc": entry.as_dict()}


@frappe.whitelist(methods=["POST"])
def sync_material_movements(job_card: str) -> dict:
	"""Recalculate the card's quantities from its submitted entries, with core's own methods."""
	require(FEATURE)
	card = _writable_card(job_card)
	core.check_source(card)
	core.get_movements(card)

	rows = frappe.new_doc("Stock Entry")
	rows.job_card = card.name
	for row in card.items:
		rows.append("items", {"item_code": row.item_code, "job_card_item": row.name})
	card.set_transferred_qty_in_job_card_item(rows)
	card.set_consumed_qty_in_job_card_item(rows)
	core.restore_transferred_qty(card)
	card.set_manufactured_qty()
	write_material_balance(card.name)
	return {"job_card": card.name}


@frappe.whitelist(methods=["POST"])
def propose_factors(
	job_card: str, reference_choices: dict | str | None = None, input_choices: dict | str | None = None
) -> dict:
	"""Proposed cost factors with a fingerprint of everything they were calculated from."""
	require(FEATURE)
	card = _proposal_card(job_card)
	return costing.build_proposal(card, _as_dict(reference_choices), _as_dict(input_choices))


@frappe.whitelist(methods=["POST"])
def apply_factors(
	job_card: str,
	modified: str,
	fingerprint: str,
	reference_choices: dict | str | None = None,
	input_choices: dict | str | None = None,
) -> dict:
	"""Write the factors the user approved, only if a fresh calculation gives the same result."""
	require(FEATURE)
	lock("Job Card", job_card)
	card = _proposal_card(job_card)
	if cstr(card.modified) != modified:
		frappe.throw("جاب‌کارد تغییر کرده است؛ پیشنهاد را دوباره دریافت کنید.")
	proposal = costing.build_proposal(card, _as_dict(reference_choices), _as_dict(input_choices))
	if not proposal["can_apply"]:
		frappe.throw(f"اعمال مجاز نیست: {' / '.join(proposal['errors'] or proposal['warnings'])}")
	if proposal["fingerprint"] != fingerprint:
		frappe.throw("منابع، مقادیر یا نرخ‌ها بعد از پیش‌نمایش تغییر کرده‌اند؛ محاسبه و تأیید را تکرار کنید.")
	costing.apply_proposal(card, proposal)
	return {"job_card": card.name, "modified": cstr(card.modified)}


def _writable_card(name: str):
	card = frappe.get_doc("Job Card", name)
	card.check_permission("write")
	if not card.get(FLAG):
		frappe.throw("این API مخصوص کارت دیس‌اسمبل است.")
	core.lock_card(card.work_order, card.name)
	card.reload()
	if card.docstatus == 2:
		frappe.throw("کارت کنسل‌شده قابل استفاده نیست.")
	return card


def _proposal_card(name: str):
	card = frappe.get_doc("Job Card", name)
	card.check_permission("read")
	card.check_permission("write")
	costing.check_proposal_card(card)
	return card


def _as_dict(value) -> dict:
	value = frappe.parse_json(value) if value else {}
	if not isinstance(value, dict):
		frappe.throw("ساختار انتخاب منابع باید JSON object باشد.")
	return value


def _new_manufacture(card):
	entry = frappe.new_doc("Stock Entry")
	entry.update(
		{
			"company": card.company,
			"work_order": card.work_order,
			"job_card": card.name,
			"purpose": MANUFACTURE,
			"from_bom": 0,
			"bom_no": None,
			"fg_completed_qty": core.number(card.total_completed_qty) + core.number(card.process_loss_qty),
			"process_loss_qty": core.number(card.process_loss_qty),
			"project": frappe.db.get_value("Work Order", card.work_order, "project"),
			"set_posting_time": 1,
			"posting_date": nowdate(),
			"posting_time": nowtime(),
			"remarks": f"Disassembly {card.name} | Source Job Card: {card.for_job_card}",
		}
	)
	entry.set_stock_entry_type()
	for fieldname, value in (("custom_operation", card.operation), ("custom_operation_row_id", 0)):
		if entry.meta.has_field(fieldname):
			entry.set(fieldname, value)
	return entry


def _append_rows(entry, card, state: core.Movements) -> None:
	items = core.load_items(
		[card.finished_good, *(r.item_code for r in card.items), *(r.item_code for r in card.secondary_items)]
	)

	def append(item_code, qty, **values):
		item = items[item_code]
		entry.append(
			"items",
			{
				"item_code": item_code,
				"item_name": item.item_name,
				"description": item.description,
				"uom": item.stock_uom,
				"stock_uom": item.stock_uom,
				"qty": qty,
				"transfer_qty": qty,
				"conversion_factor": 1,
				**values,
			},
		)

	output_dimensions = None
	for key, qty in state.balance.items():
		if qty <= TOLERANCE:
			continue
		row_name, item_code, warehouse, batch = key
		dimensions = {f: value for f, value in state.dimensions[key].items() if value}
		if output_dimensions is None:
			output_dimensions = {f: v for f, v in dimensions.items() if f != "expense_account"}
		append(
			item_code,
			qty,
			s_warehouse=warehouse,
			job_card_item=row_name,
			batch_no=batch or None,
			use_serial_batch_fields=1 if batch else 0,
			**dimensions,
		)

	output_dimensions = output_dimensions or {}
	append(
		card.finished_good,
		card.total_completed_qty,
		t_warehouse=card.target_warehouse,
		is_finished_item=1,
		**output_dimensions,
	)
	for row in card.secondary_items:
		is_scrap = row.secondary_item_type == costing.SCRAP
		append(
			row.item_code,
			row.stock_qty,
			t_warehouse=_scrap_warehouse(card) if is_scrap else card.target_warehouse,
			secondary_item_type=row.secondary_item_type,
			**output_dimensions,
		)
	_copy_header_fields(entry, state)


def _append_card_cost(entry, card) -> None:
	add_card_cost(entry, card)
	dimensions = next((row for row in entry.items if row.s_warehouse), None)
	for row in entry.additional_costs:
		for fieldname in ("department", "cost_center"):
			value = entry.get(fieldname) or (dimensions and dimensions.get(fieldname))
			if value and row.meta.has_field(fieldname) and not row.get(fieldname):
				row.set(fieldname, value)


def _scrap_warehouse(card) -> str:
	warehouse = frappe.db.get_value(
		"Work Order", card.work_order, "scrap_warehouse"
	) or frappe.get_cached_value("Company", card.company, "default_scrap_warehouse")
	if not warehouse:
		frappe.throw("انبار ضایعات را در ورک‌اردر یا شرکت مشخص کنید.")
	return warehouse


def _copy_header_fields(entry, state: core.Movements) -> None:
	fields = [fieldname for fieldname in HEADER_FIELDS if entry.meta.has_field(fieldname)]
	if not fields or not state.transfers:
		return
	transfers = {
		transfer.name: transfer
		for transfer in frappe.get_all(
			"Stock Entry", filters={"name": ["in", state.transfers]}, fields=["name", *fields]
		)
	}
	for fieldname in fields:
		value = next((transfers[n][fieldname] for n in state.transfers if transfers[n][fieldname]), None)
		if value and not entry.get(fieldname):
			entry.set(fieldname, value)
