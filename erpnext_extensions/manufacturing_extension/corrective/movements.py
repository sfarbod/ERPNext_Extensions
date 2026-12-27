# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""What submitted Stock Entries moved to and from a corrective card, per material row and batch."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

import frappe
from frappe.utils import cint, flt

from erpnext_extensions.manufacturing_extension.common import (
	TOLERANCE,
	TRANSFER,
	posting_datetime,
	same_qty,
)
from erpnext_extensions.manufacturing_extension.corrective.cards import positive_qty
from erpnext_extensions.manufacturing_extension.returns.standing import load_bundles

ENTRY_FIELDS = ("purpose", "is_return", "posting_date", "posting_time")
ROW_FIELDS = (
	"name",
	"job_card_item",
	"item_code",
	"transfer_qty",
	"stock_uom",
	"s_warehouse",
	"t_warehouse",
	"batch_no",
	"serial_and_batch_bundle",
	"is_finished_item",
	"secondary_item_type",
)


@dataclass
class Balance:
	# (Job Card Item, item, batch) -> stock quantity left in WIP
	quantities: dict[tuple[str, str, str], float] = field(default_factory=lambda: defaultdict(float))
	# the same key -> the last transfer row that brought it in
	sources: dict[tuple[str, str, str], dict] = field(default_factory=dict)
	latest: datetime | None = None

	def of_item(self, item_code: str) -> float:
		return sum(qty for key, qty in self.quantities.items() if key[1] == item_code)

	def remaining(self) -> dict[tuple[str, str, str], float]:
		return {key: qty for key, qty in self.quantities.items() if qty > TOLERANCE}


def posted_rows(job_card: str, purposes=(TRANSFER, "Manufacture"), exclude: str | None = None) -> list:
	entry, detail = frappe.qb.DocType("Stock Entry"), frappe.qb.DocType("Stock Entry Detail")
	query = (
		frappe.qb.from_(detail)
		.join(entry)
		.on(entry.name == detail.parent)
		.select(
			entry.name.as_("stock_entry"),
			*(entry[fieldname] for fieldname in ENTRY_FIELDS),
			*(detail[fieldname] for fieldname in ROW_FIELDS),
		)
		.where((entry.docstatus == 1) & (entry.job_card == job_card) & entry.purpose.isin(list(purposes)))
		.orderby(entry.posting_date)
		.orderby(entry.posting_time)
		.orderby(entry.creation)
		.orderby(detail.idx)
	)
	if exclude:
		query = query.where(entry.name != exclude)
	return query.run(as_dict=True)


def split_batches(row, bundles: dict) -> list[tuple[str, float]]:
	"""Stock quantity per batch of a row, checking its bundle against the row."""
	qty = positive_qty(row.transfer_qty, row.stock_uom)
	if not row.get("serial_and_batch_bundle"):
		return [(row.get("batch_no") or "", qty)]

	bundle = bundles.get(row.serial_and_batch_bundle)
	if not bundle or bundle.item_code != row.item_code or bundle.is_cancelled:
		frappe.throw("بستهٔ بچ باید فعال و متعلق به کالای ردیف باشد.")
	quantities = []
	for entry in bundle["rows"]:
		if entry.serial_no:
			frappe.throw("این مسیر کورکتیو از کالای سریال‌دار پشتیبانی نمی‌کند.")
		if not flt(entry.qty):
			frappe.throw("مقدار بستهٔ بچ نامعتبر است.")
		if row.get("batch_no") and row.batch_no != entry.batch_no:
			frappe.throw("بچ ردیف و بستهٔ بچ یکسان نیستند.")
		quantities.append((entry.batch_no or "", abs(flt(entry.qty))))
	if not same_qty(sum(part for _batch, part in quantities), qty):
		frappe.throw("مقدار بستهٔ بچ با مقدار ردیف یکسان نیست.")
	return quantities


def material_balance(card, exclude: str | None = None) -> Balance:
	"""Net the card's transfers, returns and consumption; refuse rows that do not belong to it."""
	materials = {row.name: row.item_code for row in card.items}
	balance = Balance()
	rows = posted_rows(card.name, exclude=exclude)
	inputs = [row for row in rows if row.purpose == TRANSFER or row.s_warehouse]
	bundles = load_bundles(row.serial_and_batch_bundle for row in inputs)
	if rows:
		balance.latest = max(posting_datetime(row) for row in rows)
	for row in inputs:
		sign = _direction(row, card.wip_warehouse)
		if materials.get(row.job_card_item) != row.item_code:
			frappe.throw(f"ردیف سند باید به ردیف هم‌کد مواد همین کارت متصل باشد: {row.stock_entry}")
		for batch_no, qty in split_batches(row, bundles):
			key = (row.job_card_item, row.item_code, batch_no)
			balance.quantities[key] += sign * qty
			if sign > 0:
				balance.sources[key] = row
	for (_name, item_code, _batch), qty in balance.quantities.items():
		if qty < -TOLERANCE:
			frappe.throw(f"مصرف یا برگشت بیشتر از مواد تحویل‌شدهٔ کارت است: {item_code}")
	return balance


def _direction(row, wip_warehouse: str) -> int:
	"""+1 into the card's WIP, -1 out of it."""
	if row.purpose == "Manufacture":
		if row.t_warehouse or row.s_warehouse != wip_warehouse:
			frappe.throw(f"مصرف باید فقط از پایکار همین کارت باشد: {row.stock_entry}")
		return -1
	if cint(row.is_return):
		if row.s_warehouse != wip_warehouse or not row.t_warehouse:
			frappe.throw(f"مبدأ برگشت مواد باید پایکار همین کارت باشد: {row.stock_entry}")
		return -1
	if row.t_warehouse != wip_warehouse or not row.s_warehouse:
		frappe.throw(f"مقصد انتقال مواد باید پایکار همین کارت باشد: {row.stock_entry}")
	return 1
