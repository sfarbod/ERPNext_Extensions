# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Component returns from Job Cards, one card at a time or for rows picked in a report."""

from __future__ import annotations

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, cstr, flt, get_datetime

from erpnext_extensions.manufacturing_extension.common import TOLERANCE, TRANSFER, lock
from erpnext_extensions.manufacturing_extension.registry import is_enabled, require
from erpnext_extensions.manufacturing_extension.returns.header import returned_fg_qty
from erpnext_extensions.manufacturing_extension.returns.standing import (
	Standing,
	cards_supplied_from,
	standing_in_wip,
)

FEATURE = "job_card_returns"


@frappe.whitelist()
def make_component_return(job_card: str) -> dict:
	"""Unsaved return of everything still in WIP. The user picks the destination warehouses."""
	require(FEATURE)
	frappe.has_permission("Stock Entry", "create", throw=True)
	card = frappe.get_doc("Job Card", job_card)
	card.check_permission("read")
	_check_card(card)

	picks = [(standing, standing.qty) for standing in standing_in_wip([card.name])]
	if not picks:
		reason = "already been returned"
		if any(flt(row.consumed_qty) > 0 for row in card.items):
			reason = "either been consumed by the Manufacture or already returned"
		frappe.throw(
			f"Nothing is left in WIP for Job Card {card.name} — every transferred quantity has {reason}."
		)
	entry = _build_return(card, picks)
	entry.remarks = f"Healthy material return from Job Card {card.name}"
	return entry.as_dict()


@frappe.whitelist(methods=["POST"])
def return_selected(
	rows: str | list,
	target_warehouse: str,
	submit: int | str | bool | None = 0,
	posting_mode: str | None = "job_card",
	posting_datetime: str | None = None,
) -> dict:
	"""Make one return per Job Card for the picked rows. Row quantities are in the stock UOM.

	A card can return no more than the physical balance allocated to it, latest issue first: what an
	earlier card left over and a later card then used is gone.
	"""
	require(FEATURE)
	frappe.has_permission("Stock Entry", "create", throw=True)
	if cint(submit):
		frappe.has_permission("Stock Entry", "submit", throw=True)
	if posting_mode == "manual" and not posting_datetime:
		frappe.throw("Posting Date & Time is required when entering it manually.")

	wanted = _wanted_quantities(rows)
	_check_target(target_warehouse)
	cards = _lock_cards({key[0] for key in wanted})
	stock_keys = {key[2:] for key in wanted}
	standings = standing_in_wip({*cards, *cards_supplied_from(stock_keys)})
	available, physical = _allocate_physical_stock(standings, stock_keys)
	by_key = {standing.key: standing for standing in standings}

	picks = defaultdict(list)
	for key, qty in wanted.items():
		if qty <= 0:
			continue
		standing = by_key.get(key)
		_check_available(key, qty, standing, available, physical)
		if standing.warehouse == target_warehouse:
			frappe.throw(f"Return to Warehouse must differ from the WIP warehouse {standing.warehouse}.")
		picks[key[0]].append((standing, qty))

	entries = []
	for name, card_picks in picks.items():
		entry = _build_return(cards[name], card_picks, target_warehouse)
		entry.remarks = f"Return of material still standing in WIP for Job Card {name} to {target_warehouse}"
		posted_on = _posting_time(cards[name], card_picks, posting_mode, posting_datetime)
		entry.set_posting_time = 1
		entry.posting_date = str(posted_on.date())
		entry.posting_time = str(posted_on.time())
		entry.insert()
		if cint(submit):
			entry.submit()
		entries.append(
			{
				"name": entry.name,
				"job_card": name,
				"rows": len(card_picks),
				"docstatus": cint(entry.docstatus),
				"posting_datetime": f"{entry.posting_date} {entry.posting_time}",
			}
		)
	return {"entries": entries}


@frappe.whitelist()
def wip_return_selected(
	rows: str | list | None = None,
	target_warehouse: str | None = None,
	submit: int | str | bool | None = 0,
	posting_mode: str | None = None,
	posting_datetime: str | None = None,
):
	"""Override of the API method of the same name, which an existing report still calls."""
	if not is_enabled(FEATURE):
		return run_site_api("wip_return_selected")
	if not rows:
		frappe.throw("No rows selected.")
	return return_selected(
		rows=rows,
		target_warehouse=target_warehouse,
		submit=submit,
		posting_mode=posting_mode or "job_card",
		posting_datetime=posting_datetime,
	)


def run_site_api(method: str):
	"""Run the site's API Server Script as ``frappe.handler.execute_cmd`` does.

	An override replaces the method name before Frappe looks for a Server Script, so it would
	otherwise never be found.
	"""
	from frappe.core.doctype.server_script.server_script_utils import get_server_script_map
	from frappe.handler import run_server_script

	script = get_server_script_map().get("_api", {}).get(method)
	if not script:
		frappe.throw(_("Failed to get method for command {0} with {1}").format(method, _("Not Found")))
	return run_server_script(script)


def _wanted_quantities(rows) -> dict[tuple, float]:
	"""Quantity per ``Standing.key``."""
	rows = frappe.parse_json(rows)
	if not rows:
		frappe.throw("No rows selected.")
	wanted = defaultdict(float)
	for row in rows:
		if not row.get("job_card") or not row.get("job_card_item"):
			frappe.throw(
				"Every selected row must belong to a Job Card (rows without a Job Card cannot be returned "
				"here)."
			)
		fields = ("job_card", "job_card_item", "item_code", "batch_no", "warehouse")
		# the same row sent twice is one request for the sum
		wanted[tuple(cstr(row.get(f)) for f in fields)] += max(flt(row.get("qty")), 0.0)
	return wanted


def _check_target(warehouse: str | None) -> None:
	if not warehouse:
		frappe.throw("Return to Warehouse is required.")
	target = frappe.db.get_value("Warehouse", warehouse, ["is_group", "disabled"], as_dict=True)
	if not target:
		frappe.throw(_("{0} {1} not found").format(_("Warehouse"), warehouse), frappe.DoesNotExistError)
	if target.is_group:
		frappe.throw(f"Warehouse {warehouse} is a group; choose a leaf warehouse.")
	if target.disabled:
		frappe.throw(f"Warehouse {warehouse} is disabled.")


def _lock_cards(names) -> dict:
	"""Lock Work Orders before Job Cards, sorted, as the other Job Card tools do."""
	names = sorted(names)
	work_orders = frappe.get_all("Job Card", filters={"name": ["in", names]}, pluck="work_order")
	for work_order in sorted({name for name in work_orders if name}):
		lock("Work Order", work_order)
	cards = {}
	for name in names:
		lock("Job Card", name)
		card = frappe.get_doc("Job Card", name)
		card.check_permission("read")
		_check_card(card)
		cards[name] = card
	return cards


def _check_card(card) -> None:
	if card.docstatus == 2:
		frappe.throw(f"Job Card {card.name} is cancelled.")
	status = card.work_order and frappe.db.get_value("Work Order", card.work_order, "status")
	# a Closed order accepts returns; a Stopped one accepts nothing
	if status in ("Stopped", "Cancelled"):
		frappe.throw(
			f"Job Card {card.name} belongs to Work Order {card.work_order}, which is {status}: ERPNext "
			"allows no transaction against it. Re-open the Work Order first (or return the material with a "
			"plain Material Transfer without Job Card link)."
		)


def _allocate_physical_stock(standings: list[Standing], stock_keys) -> tuple[dict, dict]:
	groups = defaultdict(list)
	for standing in standings:
		groups[standing.stock_key].append(standing)
	available, physical = {}, {}
	for stock_key in stock_keys:
		left = physical[stock_key] = _physical_qty(*stock_key)
		for standing in sorted(
			groups[stock_key], key=lambda s: (s.issued_on, s.job_card, s.job_card_item), reverse=True
		):
			available[standing.key] = max(min(standing.qty, left), 0.0)
			left -= available[standing.key]
	return available, physical


def _physical_qty(item_code: str, batch_no: str, warehouse: str) -> float:
	if not batch_no:
		return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty"))
	from erpnext.stock.doctype.batch.batch import get_batch_qty

	return flt(get_batch_qty(batch_no=batch_no, warehouse=warehouse))


def _check_available(key, qty, standing, available, physical) -> None:
	job_card, _row, item_code, batch_no, warehouse = key
	label = f"{item_code} batch {batch_no or '-'}"
	if not standing:
		frappe.throw(f"Nothing of {label} is still standing in WIP for Job Card {job_card}.")
	in_wip = flt(physical.get(standing.stock_key), 6)
	booked, free = flt(standing.qty, 6), flt(available.get(key), 6)
	if free <= TOLERANCE:
		frappe.throw(
			f"Job Card {job_card}, {label}: {booked} is still booked to this card, but the physical balance "
			f"in {warehouse} ({in_wip}) was used by later Job Cards — nothing is returnable from this card."
		)
	if qty > free + TOLERANCE:
		frappe.throw(
			f"Job Card {job_card}, {label}: only {free} is returnable ({booked} booked to the card, physical "
			f"in WIP {in_wip}), cannot return {qty}."
		)


def _posting_time(card, picks, mode, manual):
	"""The card's own end, else its start, else the issue; never before the material was issued."""
	issued_on = max(standing.issued_on for standing, _qty in picks)
	if mode != "manual":
		return max(get_datetime(card.actual_end_date or card.actual_start_date or issued_on), issued_on)
	posted_on = get_datetime(manual)
	if posted_on < issued_on:
		frappe.throw(
			f"Job Card {card.name}: posting date-time {posted_on} is before the material was issued to WIP "
			f"({issued_on})."
		)
	return posted_on


def _build_return(card, picks: list[tuple[Standing, float]], target_warehouse: str | None = None):
	entry = frappe.new_doc("Stock Entry")
	entry.company = card.company
	entry.purpose = TRANSFER
	entry.set_stock_entry_type()
	entry.is_return = 1
	entry.work_order = card.work_order
	entry.job_card = card.name
	entry.from_bom = 0

	returned = defaultdict(float)
	for standing, qty in picks:
		returned[standing.job_card_item] += qty
		row = entry.append(
			"items",
			{
				"item_code": standing.item_code,
				"original_item": standing.original_item,
				"qty": qty,
				"transfer_qty": qty,
				"uom": standing.stock_uom,
				"stock_uom": standing.stock_uom,
				"conversion_factor": 1,
				"s_warehouse": standing.warehouse,
				"t_warehouse": target_warehouse,
				"job_card_item": standing.job_card_item,
			},
		)
		if standing.department:
			row.department = standing.department
		if standing.batch_no:
			row.use_serial_batch_fields = 1
			row.batch_no = standing.batch_no
	entry.fg_completed_qty = returned_fg_qty(card, returned)
	return entry
