# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Work Order materials taken from the BOM's batch data instead of being scaled from the BOM.

The batch tables (``BOM Batch Data``, ``BOM Batch Items``) are site DocTypes. Without them this does
nothing.
"""

from __future__ import annotations

from math import ceil

import frappe
from frappe.utils import flt

from erpnext_extensions.manufacturing_extension.common import TOLERANCE, is_whole_number_uom


def round_required_qty(doc) -> None:
	"""Round up materials counted in whole units. ERPNext rejects the fraction instead of rounding it."""
	for row in doc.required_items:
		qty = flt(row.required_qty, 6)
		if qty != int(qty) and is_whole_number_uom(row.stock_uom):
			row.required_qty = ceil(qty)


def apply_batch_components(doc) -> None:
	if doc.docstatus != 0 or not doc.bom_no or not frappe.db.exists("DocType", "BOM Batch Data"):
		return
	batch_size = flt(doc.get("custom_batch_size"))
	source_bom = find_batch_bom(doc.bom_no, doc.production_item)
	if not batch_size:
		if source_bom:
			frappe.throw(
				"برای این آیتم دیتای بچ (Batch Data) فعال تعریف شده است. لطفاً فیلد Batch Size را انتخاب "
				"کنید. بدون آن، Required Items به‌صورت خطی از BOM محاسبه می‌شود و با فرمولاسیون همان بچ "
				"مطابقت ندارد."
			)
		return
	if abs(flt(doc.qty) - batch_size) > TOLERANCE:
		frappe.throw(
			f"مقدار تولید ({doc.qty}) با بچ سایز انتخاب‌شده ({doc.custom_batch_size}) یکسان نیست. یا بچ "
			"سایز را دوباره انتخاب کنید یا آن را خالی بگذارید."
		)
	if not source_bom:
		frappe.throw(
			f"هیچ BOM دارای دیتای بچ (Batch Data) برای آیتم {doc.production_item} پیدا نشد. جدول BOM Batch "
			"Selection را در Base BOM پر کنید."
		)
	if not frappe.db.exists(
		"BOM Batch Data",
		{"parent": source_bom, "parenttype": "BOM", "batch_size": batch_size, "active_batch": 1},
	):
		frappe.throw(
			f"بچ سایز {doc.custom_batch_size} در جدول BOM Batch Selection سند {source_bom} غیرفعال است "
			"(تیک Active ندارد) و در Work Order قابل استفاده نیست."
		)
	components = frappe.get_all(
		"BOM Batch Items",
		filters={"parent": source_bom, "parenttype": "BOM", "batch_size": batch_size},
		fields=[
			"item_code",
			"item_name",
			"description",
			"qty",
			"stock_qty",
			"stock_uom",
			"uom",
			"rate",
			"source_warehouse",
			"allow_alternative_item",
			"include_item_in_manufacturing",
			"operation",
			"operation_row_id",
		],
		order_by="idx",
	)
	if not components:
		frappe.throw(
			f"برای بچ سایز {doc.custom_batch_size} هیچ ردیفی در Batch Components سند {source_bom} وجود "
			"ندارد. ابتدا در BOM دکمهٔ Calculate Items را بزنید."
		)
	_replace_required_items(doc, source_bom, components)


def find_batch_bom(bom_no: str, item_code: str | None) -> str | None:
	"""The BOM itself if it has active batch data, else the item's latest submitted base BOM that does."""
	active = {"parenttype": "BOM", "active_batch": 1}
	if frappe.db.exists("BOM Batch Data", {"parent": bom_no, **active}):
		return bom_no
	if not item_code or not frappe.get_meta("BOM").has_field("custom_base_bom"):
		return None
	candidates = frappe.get_all(
		"BOM",
		filters={"item": item_code, "custom_base_bom": 1, "is_active": 1, "docstatus": 1},
		order_by="modified desc",
		pluck="name",
	)
	if not candidates:
		return None
	with_data = set(
		frappe.get_all("BOM Batch Data", filters={"parent": ["in", candidates], **active}, pluck="parent")
	)
	return next((name for name in candidates if name in with_data), None)


def _replace_required_items(doc, source_bom: str, components: list) -> None:
	# ERPNext's own rows carry the operation as this Work Order knows it
	operations = {}
	for row in doc.required_items:
		operations.setdefault(row.item_code, (row.operation, row.operation_row_id))
	operation_by_idx = {row.idx: row.operation for row in doc.operations}

	wip = None if doc.skip_transfer else doc.wip_warehouse
	stock = _stock_by_warehouse(components, doc.source_warehouse, wip)
	doc.custom_batch_source_bom = source_bom
	doc.set("required_items", [])
	for row in components:
		operation, operation_row_id = operations.get(row.item_code, (None, None))
		operation_row_id = operation_row_id or row.operation_row_id
		warehouse = row.source_warehouse or doc.source_warehouse
		qty = flt(row.stock_qty) or flt(row.qty)
		doc.append(
			"required_items",
			{
				"item_code": row.item_code,
				"item_name": row.item_name,
				"description": row.description,
				"operation": operation or row.operation or operation_by_idx.get(operation_row_id),
				"operation_row_id": operation_row_id,
				"source_warehouse": warehouse,
				"allow_alternative_item": row.allow_alternative_item,
				"include_item_in_manufacturing": row.include_item_in_manufacturing,
				"required_qty": qty,
				"stock_uom": row.stock_uom or row.uom,
				"rate": flt(row.rate),
				"amount": flt(row.rate) * qty,
				"available_qty_at_source_warehouse": stock.get((row.item_code, warehouse), 0),
				"available_qty_at_wip_warehouse": stock.get((row.item_code, wip), 0),
			},
		)


def _stock_by_warehouse(components: list, *warehouses) -> dict[tuple[str, str], float]:
	names = {name for name in (*warehouses, *(row.source_warehouse for row in components)) if name}
	if not names:
		return {}
	bins = frappe.get_all(
		"Bin",
		filters={
			"item_code": ["in", list({row.item_code for row in components})],
			"warehouse": ["in", list(names)],
		},
		fields=["item_code", "warehouse", "actual_qty"],
	)
	return {(row.item_code, row.warehouse): flt(row.actual_qty) for row in bins}
