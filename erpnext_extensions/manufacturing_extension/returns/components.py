# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Create > Return Components: one row per Job Card row, item and batch still standing in WIP.

ERPNext builds the entry and picks the warehouses. It adds the same item up over all rows, and points a
substitute at the row of the item it replaced. The rows are therefore made again from the submitted
transfers of the card, less what submitted returns and Manufactures took.
"""

from __future__ import annotations

from collections import defaultdict

import frappe
from frappe.utils import cint, escape_html, flt

from erpnext_extensions.manufacturing_extension.common import TOLERANCE, TRANSFER, lock
from erpnext_extensions.manufacturing_extension.registry import is_enabled
from erpnext_extensions.manufacturing_extension.returns.header import set_return_header
from erpnext_extensions.manufacturing_extension.returns.standing import (
	Standing,
	batch_quantities,
	load_bundles,
	standing_in_wip,
)

FEATURE = "job_card_returns"
COPIED_FIELDS = ("item_code", "item_name", "description", "item_group", "expense_account", "cost_center")


@frappe.whitelist()
def make_stock_return_entry(job_card: str):
	"""Override of ERPNext's method of the same name, which the Job Card form calls."""
	from erpnext.manufacturing.doctype.job_card.job_card import make_stock_return_entry as make_entry

	entry = make_entry(job_card)
	if not is_enabled(FEATURE):
		return entry

	standings = standing_in_wip([job_card])
	serial_items = _serial_items(row.item_code for row in entry.items)
	picks = [(standing, standing.qty) for standing in standings if standing.item_code not in serial_items]
	kept = [row for row in entry.items if row.item_code in serial_items]
	known = {standing.item_code for standing in standings}
	if unlinked := sorted({r.item_code for r in entry.items} - known - serial_items):
		frappe.throw(
			f"The transfers of {', '.join(unlinked)} name no row of Job Card {job_card}, so what is left of "
			"them cannot be worked out. Run the quantity sync of the Job Card first."
		)
	fill_rows(entry, picks)
	for row in kept:
		entry.append("items", row)
	if not entry.items:
		frappe.throw(f"Nothing is left in WIP for Job Card {job_card}: all of it was used or returned.")
	_link_rows(entry, standings)
	set_return_header(entry)
	return entry


def fill_rows(entry, picks: list[tuple[Standing, float]], target_warehouse: str | None = None) -> None:
	"""Replace ERPNext's rows by the picked ones; without a target its own warehouses stay."""
	offered = {}
	for row in entry.items:
		for key in ((row.item_code, row.s_warehouse, row.original_item), (row.item_code, row.s_warehouse)):
			offered.setdefault(key, row)
		offered.setdefault(row.item_code, row)
	picked_items = {standing.item_code for standing, _qty in picks}
	bundles = {
		row.serial_and_batch_bundle
		for row in entry.items
		if row.serial_and_batch_bundle and row.item_code in picked_items
	}
	has_department = frappe.get_meta("Stock Entry Detail").has_field("department")

	entry.set("items", [])
	for standing, qty in picks:
		source = (
			offered.get((standing.item_code, standing.warehouse, standing.original_item))
			or offered.get((standing.item_code, standing.warehouse))
			or offered.get(standing.item_code)
		)
		if not source:
			frappe.throw(
				f"ERPNext has nothing of {standing.item_code} to return for Job Card {entry.job_card}."
			)
		qty = flt(qty, frappe.get_precision("Stock Entry Detail", "transfer_qty"))
		row = entry.append("items", {field: source.get(field) for field in COPIED_FIELDS})
		row.update(
			{
				"original_item": standing.original_item,
				"allow_alternative_item": source.allow_alternative_item,
				"qty": qty,
				"transfer_qty": qty,
				"uom": standing.stock_uom,
				"stock_uom": standing.stock_uom,
				"conversion_factor": 1,
				"s_warehouse": standing.warehouse,
				"t_warehouse": target_warehouse or source.t_warehouse,
				"job_card_item": standing.job_card_item,
			}
		)
		if has_department and standing.department:
			row.department = standing.department
		if standing.batch_no:
			row.use_serial_batch_fields = 1
			row.batch_no = standing.batch_no

	# drafts ERPNext made for the full quantities; the new rows name their batch instead
	for bundle in bundles:
		if frappe.db.exists("Serial and Batch Bundle", bundle):
			frappe.delete_doc("Serial and Batch Bundle", bundle, ignore_permissions=True, force=True)


def _serial_items(codes) -> set[str]:
	codes = sorted(set(codes))
	return set(
		codes and frappe.get_all("Item", filters={"name": ["in", codes], "has_serial_no": 1}, pluck="name")
	)


# --- Stock Entry ------------------------------------------------------------------------------


def _is_card_return(doc) -> bool:
	return doc.purpose == TRANSFER and bool(cint(doc.is_return)) and bool(doc.job_card)


def link_return_rows(doc) -> None:
	"""before_validate: a return made any other way gets the Job Card row its material was issued to."""
	if _is_card_return(doc):
		_link_rows(doc, standing_in_wip([doc.job_card]))


def _link_rows(doc, standings: list[Standing]) -> None:
	issued = defaultdict(list)
	for standing in standings:
		issued[(standing.item_code, standing.warehouse)].append(standing)
	for row in doc.items:
		options = issued[(row.item_code, row.s_warehouse)]
		if row.batch_no:
			options = [standing for standing in options if standing.batch_no == row.batch_no]
		names = {standing.job_card_item for standing in options}
		# more than one row fits: the user has to say which, and the balance check asks
		if len(names) == 1 and row.job_card_item not in names:
			row.job_card_item = names.pop()


def check_return_balance(doc) -> None:
	"""validate and before_submit: no row returns more than is left of its own row and batch."""
	if not _is_card_return(doc):
		return
	if doc.docstatus == 1:
		# two returns of the same material must not both see it
		lock("Work Order", doc.work_order)
		lock("Job Card", doc.job_card)

	left, left_of_row = defaultdict(float), defaultdict(float)
	for standing in standing_in_wip([doc.job_card]):
		key = (standing.job_card_item, standing.item_code, standing.warehouse)
		left[(*key, standing.batch_no)] += standing.qty
		left_of_row[key] += standing.qty

	bundles = load_bundles(row.serial_and_batch_bundle for row in doc.items if not row.batch_no)
	wanted, wanted_of_row = defaultdict(float), defaultdict(float)
	for row in doc.items:
		key = (row.job_card_item, row.item_code, row.s_warehouse)
		posted = frappe._dict(
			batch_no=row.batch_no,
			serial_and_batch_bundle=row.serial_and_batch_bundle,
			transfer_qty=flt(row.qty) * flt(row.conversion_factor or 1),
		)
		for batch_no, qty in batch_quantities(posted, bundles):
			wanted_of_row[key] += qty
			if batch_no:
				wanted[(*key, batch_no)] += qty

	problems = [
		_excess(key[1], key[3], qty, left[key]) for key, qty in wanted.items() if qty - left[key] > TOLERANCE
	] or [
		_excess(key[1], None, qty, left_of_row[key])
		for key, qty in wanted_of_row.items()
		if qty - left_of_row[key] > TOLERANCE
	]
	if problems:
		frappe.throw(
			f"Job Card {escape_html(doc.job_card)} has less than this left in WIP:<ul>"
			+ "".join(f"<li>{escape_html(problem)}</li>" for problem in problems)
			+ "</ul>Submitted returns and Manufactures are already taken off. Quantities are kept apart per "
			"Job Card row and batch.",
			title="Return is more than the WIP balance",
		)


def _excess(item_code, batch_no, qty, left) -> str:
	batch = f", batch {batch_no}" if batch_no else ""
	return f"{item_code}{batch}: {flt(qty, 6)} to return, {flt(left, 6)} left on its Job Card row"
