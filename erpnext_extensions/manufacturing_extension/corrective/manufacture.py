# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Build the Manufacture entry of a corrective card.

ERPNext's own builder is not used: it charges the operations of the whole Work Order to a card that has
no planned operation, and it does not keep one row per material row and batch.
"""

from __future__ import annotations

import frappe
from frappe.utils import flt, nowdate, nowtime

from erpnext_extensions.manufacturing_extension.corrective.cards import (
	check_quantities,
	check_source,
	check_work_order_open,
	load_items,
	main_input,
)
from erpnext_extensions.manufacturing_extension.corrective.costs import add_card_cost
from erpnext_extensions.manufacturing_extension.corrective.entries import find_output_batch
from erpnext_extensions.manufacturing_extension.corrective.movements import material_balance

# Copied from the last transfer when the site has these fields, next to its accounting dimensions.
DIMENSIONS = (
	"department",
	"cost_center",
	"facility",
	"bank_dimension",
	"bank_account_dimension",
	"foreign_purchase_order",
)
HEADER_FIELDS = ("custom_receiver_employee", "custom_main_batch_number")


def make_manufacture(card, submit: bool = False):
	"""``card`` must be locked by the caller."""
	check_source(card)
	check_work_order_open(card)
	input_code = main_input(card)
	balance = material_balance(card)
	if not balance.sources:
		frappe.throw("ابتدا ورودی واقعی کارت اصلاحی را به انبار پایکار منتقل کنید.")
	check_quantities(card, balance.of_item(input_code), input_code)

	remaining = balance.remaining()
	items = load_items([card.finished_good, *(key[1] for key in remaining)])
	last_transfer = max(
		balance.sources.values(), key=lambda row: (row.posting_date, row.posting_time, row.stock_entry)
	).stock_entry

	entry = _new_entry(card)
	dimensions = _dimension_fields()
	header = _copy_header(entry, last_transfer, dimensions)
	defaults = _add_inputs(entry, card, remaining, balance.sources, items, dimensions)

	input_batches = list(dict.fromkeys(key[2] for key in remaining if key[1] == input_code))
	output_batch = find_output_batch(card, input_code, input_batches, items)
	_add_outputs(entry, card, items, input_code, input_batches, output_batch, defaults)
	if entry.meta.has_field("custom_main_batch_no"):
		entry.custom_main_batch_no = output_batch

	add_card_cost(entry, card)
	for row in entry.additional_costs:
		for fieldname in dimensions:
			if row.meta.has_field(fieldname):
				value = entry.get(fieldname) or header.get(fieldname) or defaults.get(fieldname)
				if value:
					row.set(fieldname, value)

	entry.set_transfer_qty()
	entry.insert()
	if submit:
		entry.submit()
	return entry


def _new_entry(card):
	work_order = frappe.get_doc("Work Order", card.work_order)
	entry = frappe.new_doc("Stock Entry")
	entry.update(
		{
			"purpose": "Manufacture",
			"company": card.company,
			"work_order": card.work_order,
			"job_card": card.name,
			"from_bom": 1,
			"bom_no": card.semi_fg_bom or card.bom_no,
			"fg_completed_qty": flt(card.for_quantity),
			"process_loss_qty": flt(card.process_loss_qty),
			"project": work_order.project,
			"set_posting_time": 1,
			"posting_date": nowdate(),
			"posting_time": nowtime(),
		}
	)
	entry.set_stock_entry_type()
	entry.pro_doc = work_order
	if entry.meta.has_field("custom_operation"):
		entry.custom_operation = card.operation
	return entry


def _dimension_fields() -> list[str]:
	from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions

	return list(dict.fromkeys([*DIMENSIONS, *get_accounting_dimensions()]))


def _copy_header(entry, transfer: str, dimensions: list[str]) -> dict:
	fields = [f for f in (*dimensions, *HEADER_FIELDS) if entry.meta.has_field(f)]
	if not fields:
		return {}
	values = frappe.db.get_value("Stock Entry", transfer, fields, as_dict=True)
	entry.update({fieldname: value for fieldname, value in values.items() if value})
	return values


def _add_inputs(entry, card, remaining, sources, items, dimensions) -> dict:
	"""Consume all that is left in WIP. Returns the first department and cost center found."""
	meta = frappe.get_meta("Stock Entry Detail")
	fields = [f for f in (*dimensions, "project", "expense_account") if meta.has_field(f)]
	details = {
		row.name: row
		for row in frappe.get_all(
			"Stock Entry Detail",
			filters={"name": ["in", [sources[key].name for key in remaining]]},
			fields=["name", *fields],
		)
	}
	defaults = {}
	for key, qty in remaining.items():
		job_card_item, item_code, batch_no = key
		item = items[item_code]
		if item.has_batch_no and not batch_no:
			frappe.throw(f"بچ ورودی انتقال مشخص نیست: {item_code}")
		row = entry.append(
			"items",
			{
				**_item_values(item, qty),
				"s_warehouse": card.wip_warehouse,
				"job_card_item": job_card_item,
				"batch_no": batch_no or None,
				"use_serial_batch_fields": 1 if batch_no else 0,
			},
		)
		detail = details.get(sources[key].name) or {}
		row.update({fieldname: detail[fieldname] for fieldname in fields if detail.get(fieldname)})
		for fieldname in ("department", "cost_center"):
			if not defaults.get(fieldname) and row.get(fieldname):
				defaults[fieldname] = row.get(fieldname)
	company_cost_center = frappe.get_cached_value("Company", card.company, "cost_center")
	defaults.setdefault("cost_center", company_cost_center)
	return defaults


def _item_values(item, qty: float) -> dict:
	return {
		"item_code": item.name,
		"item_name": item.item_name,
		"description": item.description,
		"uom": item.stock_uom,
		"stock_uom": item.stock_uom,
		"conversion_factor": 1,
		"qty": qty,
		"transfer_qty": qty,
	}


def _add_outputs(entry, card, items, input_code, input_batches, output_batch, defaults) -> None:
	finished_good = items[card.finished_good]
	entry.append(
		"items",
		{
			**_item_values(finished_good, flt(card.total_completed_qty)),
			"is_finished_item": 1,
			"t_warehouse": card.target_warehouse,
		},
	)
	# core's mapping keeps the BOM valuation references of the secondary rows
	entry.set_secondary_items_from_job_card()

	scrap_warehouses = _scrap_warehouses(card.for_job_card)
	default_scrap_warehouse = entry.pro_doc.scrap_warehouse or frappe.get_cached_value(
		"Company", card.company, "default_scrap_warehouse"
	)
	has_department = frappe.get_meta("Stock Entry Detail").has_field("department")
	for row in entry.items:
		if row.s_warehouse:
			continue
		is_scrap = row.secondary_item_type == "Scrap"
		if is_scrap:
			row.t_warehouse = scrap_warehouses.get(row.item_code) or default_scrap_warehouse
		elif not row.t_warehouse:
			row.t_warehouse = card.target_warehouse
		if row.item_code == card.finished_good and finished_good.has_batch_no:
			row.use_serial_batch_fields, row.batch_no = 1, output_batch
		elif row.item_code == input_code and is_scrap and input_batches and input_batches[0]:
			row.use_serial_batch_fields, row.batch_no = 1, input_batches[0]
		if has_department and not row.department:
			row.department = defaults.get("department")
		row.cost_center = row.cost_center or defaults.get("cost_center")


def _scrap_warehouses(source_card: str) -> dict[str, str]:
	"""Where the source card put its rejects; the rework's rejects go to the same place."""
	entry, detail = frappe.qb.DocType("Stock Entry"), frappe.qb.DocType("Stock Entry Detail")
	return dict(
		frappe.qb.from_(detail)
		.join(entry)
		.on(entry.name == detail.parent)
		.select(detail.item_code, detail.t_warehouse)
		.where(
			(entry.job_card == source_card)
			& (entry.purpose == "Manufacture")
			& (entry.docstatus == 1)
			& (detail.secondary_item_type == "Scrap")
			& detail.t_warehouse.isnotnull()
		)
		.run()
	)
