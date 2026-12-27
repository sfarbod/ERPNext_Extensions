# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Rows of a submitted issue that can still be returned to their source warehouse."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cstr, flt

from erpnext_extensions.manufacturing_extension.common import TOLERANCE
from erpnext_extensions.manufacturing_extension.registry import require

# Everything that is not descriptive: links to other documents, and amounts the return works out itself.
NOT_COPIED = {
	"s_warehouse",
	"t_warehouse",
	"basic_amount",
	"additional_cost",
	"amount",
	"valuation_rate",
	"retain_sample",
	"sample_quantity",
	"has_item_scanned",
	"bom_no",
	"is_finished_item",
	"secondary_item_type",
	"bom_secondary_item",
	"valuation_type",
	"subcontracted_item",
	"reference_purchase_receipt",
	"scio_detail",
	"custom_original_receipt_qty",
	"custom_original_receipt_rate",
	"custom_previously_returned_qty",
	"custom_remaining_returnable_qty",
	"custom_output_equivalent_factor",
}
NOT_COPIED_PREFIXES = ("custom_consignment_", "custom_material_loan_")


@frappe.whitelist()
def get_returnable_rows(reference: str, stock_entry: str | None = None) -> list[dict]:
	"""``stock_entry`` is the return being filled; it does not count as already returned."""
	require("stock_entry_tools")
	doc = frappe.get_doc("Stock Entry", reference)
	doc.check_permission("read")
	if doc.docstatus != 1:
		frappe.throw(_("Stock Entry {0} is not submitted").format(reference))

	issued = [row for row in doc.items if row.s_warehouse]
	batches = get_bundle_batches(issued)
	returned = get_returned_qty(reference, stock_entry)
	fields = get_copied_fields()

	rows = []
	for row in issued:
		for batch_no, stock_qty in split_by_batch(row, batches):
			key = (row.item_code, cstr(batch_no))
			used = min(flt(returned.get(key)), stock_qty)
			returned[key] = flt(returned.get(key)) - used
			remaining = stock_qty - used
			if remaining <= TOLERANCE:
				continue
			values = {field: row.get(field) for field in fields}
			conversion_factor = flt(row.conversion_factor) or 1
			values.update(
				{
					"batch_no": batch_no,
					"qty": flt(remaining / conversion_factor, row.precision("qty")),
					"transfer_qty": flt(remaining, row.precision("transfer_qty")),
					"t_warehouse": row.s_warehouse,
				}
			)
			# After a partial return only the user knows which serial numbers are left.
			if row.serial_no and not used and stock_qty == flt(row.transfer_qty):
				values["serial_no"] = row.serial_no
			rows.append(values)
	return rows


def get_copied_fields() -> list[str]:
	from frappe.model import no_value_fields

	return [
		field.fieldname
		for field in frappe.get_meta("Stock Entry Detail").fields
		if field.fieldtype not in no_value_fields
		and not field.no_copy
		and field.fieldname not in NOT_COPIED
		and not field.fieldname.startswith(NOT_COPIED_PREFIXES)
	]


def get_bundle_batches(rows) -> dict:
	"""(batch, qty) of each bundle, for rows that do not name their batch."""
	bundles = [
		row.serial_and_batch_bundle for row in rows if row.serial_and_batch_bundle and not row.batch_no
	]
	batches = {}
	if bundles:
		for part in frappe.get_all(
			"Serial and Batch Entry",
			filters={
				"parent": ("in", bundles),
				"parenttype": "Serial and Batch Bundle",
				"batch_no": ("is", "set"),
			},
			fields=["parent", "batch_no", "qty"],
			order_by="parent, idx",
		):
			totals = batches.setdefault(part.parent, {})
			totals[part.batch_no] = totals.get(part.batch_no, 0) + abs(flt(part.qty))
	return batches


def split_by_batch(row, batches) -> list[tuple]:
	if not row.batch_no and (parts := batches.get(row.serial_and_batch_bundle)):
		return list(parts.items())
	return [(row.batch_no, flt(row.transfer_qty))]


def get_returned_qty(reference, stock_entry=None) -> dict:
	"""Stock qty per (item, batch) in submitted returns of this issue. The rows hold no link to it."""
	entries = frappe.get_all(
		"Stock Entry",
		filters={
			"custom_is_returned": 1,
			"custom_reference_no": reference,
			"docstatus": 1,
			"name": ("!=", stock_entry or ""),
		},
		pluck="name",
	)
	if not entries:
		return {}
	rows = frappe.get_all(
		"Stock Entry Detail",
		filters={"parent": ("in", entries), "t_warehouse": ("is", "set")},
		fields=["item_code", "batch_no", "serial_and_batch_bundle", "transfer_qty"],
	)
	batches = get_bundle_batches(rows)
	returned = {}
	for row in rows:
		for batch_no, qty in split_by_batch(row, batches):
			key = (row.item_code, cstr(batch_no))
			returned[key] = returned.get(key, 0) + qty
	return returned
