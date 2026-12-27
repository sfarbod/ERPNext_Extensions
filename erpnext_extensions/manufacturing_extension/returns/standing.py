# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Material that submitted Stock Entries moved to a Job Card and that still stands in WIP.

All quantities are in the stock UOM.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

import frappe
from frappe.utils import cint, flt

from erpnext_extensions.manufacturing_extension.common import TOLERANCE, TRANSFER, posting_datetime

OUTFLOW_PURPOSES = ("Manufacture", "Material Consumption for Manufacture", "Material Issue")
ENTRY_FIELDS = ("job_card", "purpose", "is_return", "posting_date", "posting_time")
ROW_FIELDS = (
	"job_card_item",
	"item_code",
	"original_item",
	"transfer_qty",
	"stock_uom",
	"s_warehouse",
	"t_warehouse",
	"batch_no",
	"serial_and_batch_bundle",
)


@dataclass
class Standing:
	job_card: str
	job_card_item: str
	item_code: str
	batch_no: str
	warehouse: str
	stock_uom: str | None = None
	original_item: str | None = None
	department: str | None = None
	qty: float = 0.0
	issued_on: datetime | None = None

	@property
	def key(self) -> tuple[str, str, str, str, str]:
		return (self.job_card, self.job_card_item, self.item_code, self.batch_no, self.warehouse)

	@property
	def stock_key(self) -> tuple[str, str, str]:
		return (self.item_code, self.batch_no, self.warehouse)


def load_bundles(names) -> dict[str, dict]:
	"""Serial and Batch Bundles with their entries, in two queries."""
	names = sorted({name for name in names if name})
	if not names:
		return {}
	bundles = {}
	for bundle in frappe.get_all(
		"Serial and Batch Bundle",
		filters={"name": ["in", names]},
		fields=["name", "item_code", "is_cancelled"],
	):
		bundle["rows"] = []
		bundles[bundle.name] = bundle
	for entry in frappe.get_all(
		"Serial and Batch Entry",
		filters={"parent": ["in", names]},
		fields=["parent", "batch_no", "serial_no", "qty"],
		order_by="parent, idx",
	):
		if entry.parent in bundles:
			bundles[entry.parent]["rows"].append(entry)
	return bundles


def batch_quantities(row, bundles: dict) -> list[tuple[str, float]]:
	"""Stock quantity per batch of a posted row; the bundle counts only when the row names no batch."""
	qty = flt(row.transfer_qty)
	if row.batch_no:
		return [(row.batch_no, qty)]
	quantities = defaultdict(float)
	for entry in (bundles.get(row.serial_and_batch_bundle) or {}).get("rows", ()):
		if entry.batch_no:
			quantities[entry.batch_no] += abs(flt(entry.qty))
	return list(quantities.items()) or [("", qty)]


def standing_in_wip(job_cards) -> list[Standing]:
	"""What is left of each issued row, batch and warehouse, in issue order. Used-up rows are left out."""
	rows = _posted_rows(job_cards)
	bundles = load_bundles(row.serial_and_batch_bundle for row in rows if not row.batch_no)
	found: dict[tuple, Standing] = {}
	outflows = []
	for row in rows:
		is_transfer = row.purpose == TRANSFER
		if is_transfer and not cint(row.is_return):
			if not row.t_warehouse or not row.job_card_item:
				continue
			for batch_no, qty in batch_quantities(row, bundles):
				standing = Standing(
					job_card=row.job_card,
					job_card_item=row.job_card_item,
					item_code=row.item_code,
					batch_no=batch_no,
					warehouse=row.t_warehouse,
					stock_uom=row.stock_uom,
					original_item=row.original_item,
					department=row.get("department"),
				)
				standing = found.setdefault(standing.key, standing)
				standing.qty += qty
				issued_on = posting_datetime(row)
				standing.issued_on = max(standing.issued_on or issued_on, issued_on)
		elif row.s_warehouse and (is_transfer or not row.t_warehouse):
			outflows += [(row, batch_no, qty) for batch_no, qty in batch_quantities(row, bundles)]

	_take_outflows(found, outflows)
	return [standing for standing in found.values() if standing.qty > TOLERANCE]


def _take_outflows(found: dict, outflows: list) -> None:
	"""Take each outflow from its own row and batch first, then from the same batch, then the same item."""
	by_item = defaultdict(list)
	for standing in found.values():
		by_item[(standing.job_card, standing.item_code)].append(standing)

	pending = []
	for row, batch_no, qty in outflows:
		own = found.get((row.job_card, row.job_card_item, row.item_code, batch_no, row.s_warehouse))
		pending.append((row, batch_no, _take([own] if own else [], qty)))
	for same_batch in (True, False):
		pending = [
			(
				row,
				batch_no,
				_take(
					[
						s
						for s in by_item[(row.job_card, row.item_code)]
						if not same_batch or s.batch_no == batch_no
					],
					qty,
				),
			)
			for row, batch_no, qty in pending
			if qty > TOLERANCE
		]


def _take(standings: list[Standing], qty: float) -> float:
	"""Reduce the standings by ``qty``; return what they could not cover."""
	for standing in standings:
		taken = min(max(standing.qty, 0.0), qty)
		standing.qty -= taken
		qty -= taken
	return qty


def _posted_rows(job_cards) -> list:
	job_cards = sorted({name for name in job_cards if name})
	if not job_cards:
		return []
	entry, detail = frappe.qb.DocType("Stock Entry"), frappe.qb.DocType("Stock Entry Detail")
	query = (
		frappe.qb.from_(detail)
		.join(entry)
		.on(entry.name == detail.parent)
		.select(
			*(entry[fieldname] for fieldname in ENTRY_FIELDS),
			*(detail[fieldname] for fieldname in ROW_FIELDS),
		)
		.where(
			(entry.docstatus == 1)
			& entry.job_card.isin(job_cards)
			& entry.purpose.isin([TRANSFER, *OUTFLOW_PURPOSES])
		)
		.orderby(entry.creation)
		.orderby(detail.idx)
	)
	if frappe.get_meta("Stock Entry Detail").has_field("department"):
		query = query.select(detail.department)
	return query.run(as_dict=True)


def cards_supplied_from(stock_keys) -> set[str]:
	"""Job Cards that received any of these (item, batch, warehouse) groups."""
	items, batches, warehouses = (sorted({key[i] for key in stock_keys}) for i in range(3))
	if not items:
		return set()
	rows = frappe.db.sql(
		"""
		select distinct se.job_card
		from `tabStock Entry Detail` sed
		join `tabStock Entry` se on se.name = sed.parent
		where se.docstatus = 1 and se.purpose = %(purpose)s and se.is_return = 0
			and ifnull(se.job_card, '') != '' and ifnull(sed.job_card_item, '') != ''
			and sed.item_code in %(items)s and sed.t_warehouse in %(warehouses)s
			and (
				ifnull(sed.batch_no, '') in %(batches)s
				or sed.serial_and_batch_bundle in (
					select parent from `tabSerial and Batch Entry` where batch_no in %(batches)s
				)
			)
		""",
		{"purpose": TRANSFER, "items": items, "batches": batches, "warehouses": warehouses},
	)
	return {row[0] for row in rows}
