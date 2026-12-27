# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Count rework in what the previous operations made available to the next one.

ERPNext leaves corrective cards out of that figure. Units taken from good stock for rework are no longer
available, and units the rework returned are. Rejects sent for rework were never counted as good.
"""

from __future__ import annotations

from collections import defaultdict

import frappe
from frappe.utils import cint, flt

from erpnext_extensions.manufacturing_extension.common import TRANSFER


def add_rework_output(card, operations: list) -> None:
	"""Correct ``manufactured_qty`` of ``JobCard.get_previous_operations`` rows in place."""
	reworked = net_rework_output(card.work_order, [row.name for row in operations])
	if not reworked:
		return
	rows = {row.name: row for row in operations}
	changes = [
		frappe._dict(name=name, output_qty=rows[name].output_qty, manufactured_qty=qty)
		for name, qty in reworked.items()
	]
	# operations of one order can count in different units
	card.convert_to_current_operation_qty(changes, ["manufactured_qty"])
	for change in changes:
		rows[change.name].manufactured_qty = flt(rows[change.name].manufactured_qty) + change.manufactured_qty


def net_rework_output(work_order: str, operation_ids: list[str]) -> dict[str, float]:
	"""Good units gained or lost through rework, per Work Order Operation, in its own unit."""
	reworks = _posted_reworks(work_order, operation_ids)
	if not reworks:
		return {}
	reject_warehouses = _reject_warehouses({row.source_card for row in reworks.values()})
	net = defaultdict(float)
	for row in _finished_good_rows(list(reworks)):
		rework = reworks[row.job_card]
		if row.item_code != rework.finished_good:
			continue
		if row.purpose == "Manufacture":
			if cint(row.is_finished_item):
				net[rework.operation_id] += flt(row.transfer_qty)
			continue
		origin = row.t_warehouse if cint(row.is_return) else row.s_warehouse
		if (rework.source_card, rework.finished_good, origin) not in reject_warehouses:
			net[rework.operation_id] += flt(row.transfer_qty) * (1 if cint(row.is_return) else -1)
	return dict(net)


def _posted_reworks(work_order: str, operation_ids: list[str]) -> dict:
	card, source = frappe.qb.DocType("Job Card"), frappe.qb.DocType("Job Card").as_("source")
	entry = frappe.qb.DocType("Stock Entry")
	rows = (
		frappe.qb.from_(card)
		.join(source)
		.on(source.name == card.for_job_card)
		.join(entry)
		.on(entry.job_card == card.name)
		.select(card.name, card.finished_good, source.operation_id, source.name.as_("source_card"))
		.distinct()
		.where(
			(card.work_order == work_order)
			& (card.docstatus == 1)
			& (card.is_corrective_job_card == 1)
			& (card.custom_disassembly_job_card == 0)
			& (card.finished_good == source.finished_good)
			& (source.docstatus == 1)
			& (source.is_corrective_job_card == 0)
			& source.operation_id.isin(operation_ids)
			& (entry.docstatus == 1)
			& (entry.purpose == "Manufacture")
		)
	).run(as_dict=True)
	return {row.name: row for row in rows}


def _reject_warehouses(source_cards: set[str]) -> set[tuple[str, str, str]]:
	entry, detail = frappe.qb.DocType("Stock Entry"), frappe.qb.DocType("Stock Entry Detail")
	return set(
		frappe.qb.from_(detail)
		.join(entry)
		.on(entry.name == detail.parent)
		.select(entry.job_card, detail.item_code, detail.t_warehouse)
		.distinct()
		.where(
			(entry.docstatus == 1)
			& (entry.purpose == "Manufacture")
			& entry.job_card.isin(sorted(source_cards))
			& (detail.secondary_item_type == "Scrap")
			& detail.t_warehouse.isnotnull()
		)
		.run()
	)


def _finished_good_rows(job_cards: list[str]) -> list:
	entry, detail = frappe.qb.DocType("Stock Entry"), frappe.qb.DocType("Stock Entry Detail")
	return (
		frappe.qb.from_(detail)
		.join(entry)
		.on(entry.name == detail.parent)
		.select(
			entry.job_card,
			entry.purpose,
			entry.is_return,
			detail.item_code,
			detail.transfer_qty,
			detail.s_warehouse,
			detail.t_warehouse,
			detail.is_finished_item,
		)
		.where(
			(entry.docstatus == 1)
			& entry.purpose.isin([TRANSFER, "Manufacture"])
			& entry.job_card.isin(job_cards)
		)
	).run(as_dict=True)
