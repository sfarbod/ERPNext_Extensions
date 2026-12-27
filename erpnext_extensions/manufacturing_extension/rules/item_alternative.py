# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Limit an Item Alternative to the finished products listed on it.

A pair stays unrestricted when no alternative record covers it, or when any record that covers it has
an empty list.
"""

from __future__ import annotations

import frappe

ALLOWED_DOCTYPE = "Item Alternative Allowed Product"


def get_restrictions(pairs: set[tuple[str, str]]) -> dict[tuple[str, str], set[str]]:
	"""Finished products allowed per (original, substitute), for restricted pairs only."""
	if not pairs or not frappe.db.exists("DocType", ALLOWED_DOCTYPE):
		return {}
	items = sorted({item for pair in pairs for item in pair})
	records = frappe.get_all(
		"Item Alternative",
		filters={"item_code": ["in", items], "alternative_item_code": ["in", items]},
		fields=["name", "item_code", "alternative_item_code", "two_way"],
	)
	covering: dict[tuple[str, str], list[str]] = {}
	for record in records:
		pair = (record.item_code, record.alternative_item_code)
		for direction in (pair, pair[::-1]) if record.two_way else (pair,):
			if direction in pairs:
				covering.setdefault(direction, []).append(record.name)
	if not covering:
		return {}

	allowed: dict[str, set[str]] = {}
	for row in frappe.get_all(
		ALLOWED_DOCTYPE,
		filters={
			"parenttype": "Item Alternative",
			"parent": ["in", sorted({name for names in covering.values() for name in names})],
			"finished_product": ["is", "set"],
		},
		fields=["parent", "finished_product"],
	):
		allowed.setdefault(row.parent, set()).add(row.finished_product)
	return {
		pair: set().union(*(allowed[name] for name in names))
		for pair, names in covering.items()
		if all(name in allowed for name in names)
	}


def validate_stock_entry(doc) -> None:
	rows = [r for r in doc.items if r.original_item and r.item_code and r.original_item != r.item_code]
	restrictions = get_restrictions({(row.original_item, row.item_code) for row in rows})
	if not restrictions:
		return
	products = {row.item_code for row in doc.items if row.is_finished_item and row.item_code}
	products.add(doc.work_order and frappe.db.get_value("Work Order", doc.work_order, "production_item"))
	products.add(doc.bom_no and frappe.db.get_value("BOM", doc.bom_no, "item"))
	products -= {None, ""}

	for row in rows:
		allowed = restrictions.get((row.original_item, row.item_code))
		if not allowed:
			continue
		made = {row.subcontracted_item} if row.subcontracted_item else products
		if not made:
			frappe.throw(
				f"Row #{row.idx}: <b>{row.item_code}</b> is a restricted alternative of "
				f"<b>{row.original_item}</b> and may only be used on a Stock Entry linked to a Work Order or "
				"a BOM.<br><br>No finished product could be determined for this entry, so the substitution "
				"cannot be verified."
			)
		if not made & allowed:
			_throw(row.idx, row.original_item, row.item_code, made, allowed)


def validate_work_order(doc) -> None:
	"""The Work Order dialog overwrites the item without keeping the original, so compare with the BOM."""
	if not doc.bom_no or not doc.production_item:
		return
	bom_items = {
		item
		for doctype in ("BOM Item", "BOM Explosion Item")
		for item in frappe.get_all(
			doctype, filters={"parent": doc.bom_no, "parenttype": "BOM"}, pluck="item_code"
		)
		if item
	}
	rows = [
		row
		for row in doc.required_items
		if row.item_code and row.item_code not in bom_items and not row.get("is_additional_item")
	]
	restrictions = get_restrictions({(item, row.item_code) for row in rows for item in bom_items})
	for row in rows:
		for item in sorted(bom_items):
			allowed = restrictions.get((item, row.item_code))
			if allowed and doc.production_item not in allowed:
				_throw(row.idx, item, row.item_code, {doc.production_item}, allowed)


def _throw(idx, original, substitute, made, allowed) -> None:
	frappe.throw(
		f"Row #{idx}: item <b>{original}</b> may not be substituted with <b>{substitute}</b> for finished "
		f"product <b>{', '.join(sorted(made))}</b>.<br><br>This alternative is only permitted for: "
		f"<b>{', '.join(sorted(allowed))}</b>."
	)
