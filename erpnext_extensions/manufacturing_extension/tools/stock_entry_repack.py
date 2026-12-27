# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Draft Repack that moves stock into the batches whose shortage blocks cancelling a Stock Entry."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt, get_datetime

from erpnext_extensions.manufacturing_extension.registry import require


@frappe.whitelist(methods=["POST"])
def create_repack(stock_entry: str, posting_datetime: str, department: str, rows: str | list) -> str:
	require("stock_entry_tools")
	# Repack entries are limited to this role.
	frappe.only_for("System Manager", message=True)
	source = frappe.get_doc("Stock Entry", stock_entry)
	source.check_permission("read")

	posting = get_datetime(posting_datetime)
	repack = frappe.new_doc("Stock Entry")
	repack.update(
		{
			"purpose": "Repack",
			"stock_entry_type": "Repack",
			"company": source.company,
			"set_posting_time": 1,
			"posting_date": str(posting.date()),
			"posting_time": str(posting.time()),
			"remarks": f"Batch reclassification so that {source.name} can be cancelled "
			"(created from the Repack to Unblock Cancel button).",
		}
	)
	for index, row in enumerate(frappe.parse_json(rows), start=1):
		add_rows(repack, frappe._dict(row), department, index)
	if not repack.items:
		frappe.throw(_("No batch to repack"))
	if len({row.item_code for row in repack.items}) > 1:
		set_manual_rates(repack)
	return repack.insert().name


def add_rows(repack, row, department, index) -> None:
	qty = flt(row.qty)
	if qty <= 0 or not row.from_batch:
		frappe.throw(_("Blocked batch {0}: pick a source batch and a positive qty").format(index))
	if row.from_batch == row.to_batch:
		frappe.throw(_("Source batch must differ from the blocked batch"))
	stock_uom = frappe.get_cached_value("Item", row.item_code, "stock_uom")
	common = {
		"item_code": row.item_code,
		"qty": qty,
		"transfer_qty": qty,
		"uom": stock_uom,
		"stock_uom": stock_uom,
		"conversion_factor": 1,
		"use_serial_batch_fields": 1,
		"department": department,
	}
	repack.append("items", {**common, "s_warehouse": row.warehouse, "batch_no": row.from_batch})
	repack.append(
		"items", {**common, "t_warehouse": row.warehouse, "batch_no": row.to_batch, "is_finished_item": 1}
	)


def set_manual_rates(repack) -> None:
	"""Core requires manual rates when a Repack has several finished items: keep each item's own rate."""
	from erpnext.stock.utils import get_incoming_rate

	for outgoing, incoming in zip(repack.items[::2], repack.items[1::2], strict=True):
		incoming.basic_rate = flt(get_incoming_rate(repack.get_args_for_incoming_rate(outgoing)))
		incoming.set_basic_rate_manually = 1
