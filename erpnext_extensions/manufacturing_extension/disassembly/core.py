# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Disassembly Job Cards: a corrective card that takes the output of a submitted card apart.

The card consumes that output (and any other listed material) from its WIP warehouse and makes one
recovered semi-finished good plus secondary outputs. This module holds the checks on the card and on
its Stock Entries; ``costing`` holds the cost allocation rules.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from math import isfinite

import frappe
from frappe.utils import cint, cstr, flt

from erpnext_extensions.manufacturing_extension.common import (
	TOLERANCE,
	TRANSFER,
	is_whole_number_uom,
	lock,
	posting_datetime,
	same_qty,
)

FLAG = "custom_disassembly_job_card"
MANUFACTURE = "Manufacture"
MAX_NUMBER = 1_000_000_000_000

# A balance is consumed with the dimensions it was issued with. Fields a site lacks are skipped.
ROW_DIMENSIONS = (
	"department",
	"cost_center",
	"project",
	"expense_account",
	"facility",
	"bank_dimension",
	"bank_account_dimension",
	"foreign_purchase_order",
)

# Fixed once material was requested or moved for the card.
FROZEN_FIELDS = (
	"work_order",
	"company",
	"for_job_card",
	"for_operation",
	"operation",
	"finished_good",
	"wip_warehouse",
	"target_warehouse",
	"source_warehouse",
	"workstation",
)


@dataclass
class Movements:
	"""Submitted movements of a card, in stock UOM. Balance keys: (card row, item, warehouse, batch)."""

	balance: dict[tuple, float] = field(default_factory=lambda: defaultdict(float))
	delivered: dict[str, float] = field(default_factory=lambda: defaultdict(float))
	dimensions: dict[tuple, dict] = field(default_factory=dict)
	transfers: list[str] = field(default_factory=list)
	latest: object = None


def number(value) -> float:
	result = flt(value)
	if not isfinite(result) or abs(result) > MAX_NUMBER:
		frappe.throw("مقدار عددی معتبر نیست.")
	return result


def is_submitting(doc) -> bool:
	return getattr(doc, "_action", None) == "submit"


def lock_card(work_order: str | None, job_card: str | None) -> None:
	"""Work Order first, everywhere, so two users cannot wait on each other."""
	lock("Work Order", work_order)
	lock("Job Card", job_card)


# --- Masters ----------------------------------------------------------------------------------


def load_items(codes) -> dict[str, frappe._dict]:
	"""Item details in one query. Every item must be an enabled stock item without serial numbers."""
	codes = list(dict.fromkeys(cstr(code) for code in codes))
	found = {
		item.name: item
		for item in frappe.get_all(
			"Item",
			filters={"name": ["in", codes]},
			fields=[
				"name",
				"item_name",
				"description",
				"item_group",
				"stock_uom",
				"disabled",
				"is_stock_item",
				"has_batch_no",
				"has_serial_no",
			],
		)
	}
	for code in codes:
		item = found.get(code)
		if not item or item.disabled or not item.is_stock_item:
			frappe.throw(f"کالای موجودی‌دار و فعال انتخاب کنید: {code}")
		if item.has_serial_no:
			frappe.throw(f"این نسخه برای کالای سریال‌دار طراحی نشده است: {code}")
	return found


def check_qty(value, uom: str, label: str) -> float:
	qty = number(value)
	if qty <= 0:
		frappe.throw(f"مقدار باید مثبت باشد: {label}")
	if qty != int(qty) and is_whole_number_uom(uom):
		frappe.throw(f"این واحد عدد صحیح می‌خواهد: {label}")
	return qty


def check_warehouses(names, company: str) -> None:
	names = list(dict.fromkeys(names))
	if not all(names):
		frappe.throw("انبار را مشخص کنید.")
	valid = set(
		frappe.get_all(
			"Warehouse",
			filters={"name": ["in", names], "company": company, "is_group": 0, "disabled": 0},
			pluck="name",
		)
	)
	for name in names:
		if name not in valid:
			frappe.throw(f"انبار معتبر متعلق به شرکت انتخاب کنید: {name}")


# --- Batches ----------------------------------------------------------------------------------


def bundle_entries(names) -> dict[str, list]:
	entries = defaultdict(list)
	names = list({name for name in names if name})
	if names:
		for entry in frappe.get_all(
			"Serial and Batch Entry",
			filters={"parent": ["in", names]},
			fields=["parent", "batch_no", "serial_no", "qty"],
			order_by="parent, idx",
		):
			entries[entry.parent].append(entry)
	return entries


def batch_parts(rows) -> list[list[tuple[str, float]]]:
	"""(batch, qty) pairs of each row. A bundle is authoritative over the batch written on the row."""
	names = list({row.serial_and_batch_bundle for row in rows if row.serial_and_batch_bundle})
	bundles, entries = {}, {}
	if names:
		entries = bundle_entries(names)
		bundles = {
			bundle.name: bundle
			for bundle in frappe.get_all(
				"Serial and Batch Bundle",
				filters={"name": ["in", names]},
				fields=["name", "item_code", "is_cancelled"],
			)
		}

	result = []
	for row in rows:
		if row.serial_and_batch_bundle:
			parts = _bundle_parts(
				row, bundles.get(row.serial_and_batch_bundle), entries.get(row.serial_and_batch_bundle, ())
			)
		else:
			parts = [(row.batch_no or "", number(row.transfer_qty))]
		result.append(parts)

	batches = list({batch for parts in result for batch, _qty in parts if batch})
	item_of = {}
	if batches:
		item_of = dict(
			frappe.get_all("Batch", filters={"name": ["in", batches]}, fields=["name", "item"], as_list=True)
		)
	for row, parts in zip(rows, result, strict=True):
		if any(batch and item_of.get(batch) != row.item_code for batch, _qty in parts):
			frappe.throw("بچ انتخاب‌شده متعلق به کالای ردیف نیست.")
	return result


def _bundle_parts(row, bundle, entries) -> list[tuple[str, float]]:
	if not bundle or bundle.item_code != row.item_code or bundle.is_cancelled:
		frappe.throw("بستهٔ بچ معتبر متعلق به همان کالا نیست.")
	parts = []
	for entry in entries:
		if entry.serial_no:
			frappe.throw("این نسخه کالای سریال‌دار را پشتیبانی نمی‌کند.")
		qty = abs(number(entry.qty))
		if qty <= 0:
			frappe.throw("مقدار ردیف بستهٔ بچ معتبر نیست.")
		if row.batch_no and row.batch_no != entry.batch_no:
			frappe.throw("بچ ردیف با بستهٔ بچ یکسان نیست.")
		parts.append((entry.batch_no or "", qty))
	if not same_qty(sum(qty for _batch, qty in parts), row.transfer_qty):
		frappe.throw("مقدار بستهٔ بچ با مقدار ردیف یکسان نیست.")
	return parts


# --- Movements --------------------------------------------------------------------------------


def get_movements(card, exclude: str | None = None) -> Movements:
	"""What was delivered to the card's WIP warehouse and is still there, per card row and batch."""
	state = Movements()
	entries = {
		entry.name: entry
		for entry in frappe.get_all(
			"Stock Entry",
			filters={"job_card": card.name, "docstatus": 1, "purpose": ["in", [TRANSFER, MANUFACTURE]]},
			fields=["name", "purpose", "is_return", "posting_date", "posting_time"],
			order_by="posting_date, posting_time, creation, name",
		)
		if entry.name != exclude
	}
	if not entries:
		return state
	state.latest = max(posting_datetime(entry) for entry in entries.values())

	meta = frappe.get_meta("Stock Entry Detail")
	dimensions = [fieldname for fieldname in ROW_DIMENSIONS if meta.has_field(fieldname)]
	rows_of = defaultdict(list)
	rows = []
	for row in frappe.get_all(
		"Stock Entry Detail",
		filters={"parent": ["in", list(entries)], "s_warehouse": ["is", "set"]},
		fields=[
			"parent",
			"item_code",
			"s_warehouse",
			"t_warehouse",
			"transfer_qty",
			"batch_no",
			"serial_and_batch_bundle",
			"job_card_item",
			*dimensions,
		],
		order_by="parent, idx",
	):
		_check_moved_row(card, entries[row.parent], row)
		rows.append(row)
	if not rows:
		return state

	items = load_items(row.item_code for row in rows)
	planned = {row.name: row.item_code for row in card.items}
	for row, parts in zip(rows, batch_parts(rows), strict=True):
		if planned.get(row.job_card_item) != row.item_code:
			frappe.throw(f"ارجاع ردیف مواد در سند معتبر نیست: {row.parent}")
		if items[row.item_code].has_batch_no and not all(batch for batch, _qty in parts):
			frappe.throw(f"بچ ورودی مشخص نیست: {row.item_code}")
		rows_of[row.parent].append((row, parts))

	for name, entry in entries.items():
		is_transfer = entry.purpose == TRANSFER
		is_issue = is_transfer and not entry.is_return
		if is_issue:
			state.transfers.append(name)
		for row, parts in rows_of[name]:
			values = {fieldname: row.get(fieldname) for fieldname in dimensions}
			for batch, qty in parts:
				key = (row.job_card_item, row.item_code, card.wip_warehouse, batch)
				moved = qty if is_issue else -qty
				state.balance[key] += moved
				if is_transfer:
					state.delivered[row.job_card_item] += moved
				if is_issue and state.dimensions.setdefault(key, values) != values:
					frappe.throw("ابعاد حسابداری ورودی‌های یک ردیف/بچ یکسان نیست؛ کارت‌ها را جدا کنید.")

	for key, qty in state.balance.items():
		if qty < -TOLERANCE:
			frappe.throw(f"مصرف یا برگشت از مواد تحویل‌شدهٔ این کارت بیشتر است: {key[1]}")
	return state


def _check_moved_row(card, entry, row) -> None:
	if entry.purpose == MANUFACTURE:
		if row.t_warehouse or row.s_warehouse != card.wip_warehouse:
			frappe.throw(f"ردیف مصرف کارت معتبر نیست: {entry.name}")
	elif entry.is_return:
		if row.s_warehouse != card.wip_warehouse or not row.t_warehouse:
			frappe.throw(f"مبدأ برگشت باید پایکار همین کارت باشد: {entry.name}")
	elif row.t_warehouse != card.wip_warehouse:
		frappe.throw(f"مقصد انتقال مواد باید پایکار همین کارت باشد: {entry.name}")


def output_qty_covered(card, rows) -> float:
	"""The output quantity a transfer or return stands for; core adds these up as Transferred Qty.

	Each entry counts for its average share of the planned materials. The shares of all entries add
	up to For Quantity exactly when every material is delivered, in any order and after any
	cancellation. A share is never zero, which would send the entry through core's check against
	the Work Order's own materials, and a return never exceeds what its rows cover.
	"""
	required = {row.name: number(row.required_qty) for row in card.items if number(row.required_qty) > 0}
	if not required:
		return 0.0
	share = sum(
		number(row.transfer_qty) / required[row.job_card_item]
		for row in rows
		if row.job_card_item in required
	)
	return flt(share / len(required) * number(card.for_quantity), 9)


def restore_transferred_qty(card) -> None:
	"""Count transfers that were submitted while their finished quantity was forced to zero."""
	entries = frappe.get_all(
		"Stock Entry",
		filters={"job_card": card.name, "docstatus": 1, "purpose": TRANSFER, "fg_completed_qty": 0},
		pluck="name",
	)
	if entries:
		rows = defaultdict(list)
		for row in frappe.get_all(
			"Stock Entry Detail",
			filters={"parent": ["in", entries]},
			fields=["parent", "job_card_item", "transfer_qty"],
		):
			rows[row.parent].append(row)
		for name in entries:
			frappe.db.set_value(
				"Stock Entry",
				name,
				"fg_completed_qty",
				output_qty_covered(card, rows[name]),
				update_modified=False,
			)
		card.add_comment("Info", f"Finished quantity set on earlier transfers: {', '.join(entries)}")
	card.set_transferred_qty(update_status=True)


# --- Job Card ---------------------------------------------------------------------------------


def check_source(card) -> frappe._dict:
	"""The submitted card being taken apart, and the Work Order state both cards need."""
	if not card.for_job_card:
		frappe.throw("کارت مبدأ دیس‌اسمبل مشخص نیست.")
	source = frappe.db.get_value(
		"Job Card",
		card.for_job_card,
		["docstatus", "is_corrective_job_card", FLAG, "work_order", "company", "finished_good", "operation"],
		as_dict=True,
	)
	if not source or source.docstatus != 1 or source.is_corrective_job_card or source[FLAG]:
		frappe.throw("کارت مبدأ باید عادی و سابمیت‌شده باشد.")
	if source.work_order != card.work_order or source.company != card.company:
		frappe.throw("شرکت و ورک‌اردر باید با کارت مبدأ یکسان باشند.")
	if not source.finished_good:
		frappe.throw("کارت مبدأ باید محصول مرحله داشته باشد.")
	work_order = frappe.db.get_value(
		"Work Order", card.work_order, ["docstatus", "status", "track_semi_finished_goods"], as_dict=True
	)
	if not work_order or work_order.docstatus != 1 or work_order.status in ("Closed", "Stopped"):
		frappe.throw("ورک‌اردر باید سابمیت‌شده و باز باشد.")
	if not work_order.track_semi_finished_goods:
		frappe.throw("این پکیج مخصوص ورک‌اردر دارای Track Semi-Finished Goods است.")
	if not card.is_corrective_job_card or not card.track_semi_finished_goods or card.is_subcontracted:
		frappe.throw("کارت دیس‌اسمبل باید Corrective داخلی با رهگیری نیمه‌ساخته باشد.")
	if card.skip_material_transfer or card.backflush_from_wip_warehouse:
		frappe.throw("ورودی این کارت باید با انتقال واقعی مواد تأمین شود.")
	if not frappe.get_cached_value("Operation", card.operation, "is_corrective_operation"):
		frappe.throw("عملیات دارای Is Corrective Operation انتخاب کنید.")
	if card.for_operation != source.operation:
		frappe.throw("For Operation باید عملیات کارت مبدأ باشد.")
	return source


def check_card(card) -> frappe._dict:
	"""Check the whole card and fill in what follows from its items. Returns the source card."""
	source = check_source(card)
	if not card.finished_good:
		frappe.throw("محصول خروجی همین جاب‌کارد (Item to Manufacture) مشخص نیست.")
	if card.finished_good == source.finished_good:
		frappe.throw("خروجی دیس‌اسمبل باید نیمه‌ساختهٔ برگشتی باشد، متفاوت از کالای مبدأ.")
	if not card.items:
		frappe.throw("مواد اولیهٔ کارت دیس‌اسمبل را وارد کنید.")

	items = load_items(
		[
			card.finished_good,
			*(row.item_code for row in card.items),
			*(r.item_code for r in card.secondary_items),
		]
	)
	card.stock_uom = items[card.finished_good].stock_uom
	check_qty(card.for_quantity, card.stock_uom, "خروجی برنامه‌ریزی‌شده")
	if number(card.pending_qty):
		frappe.throw("در دیسپک Pending Qty باید صفر باشد؛ هر کارت برای یک نوبت واقعی است.")
	_check_materials(card, items, source)
	_check_outputs(card, items)
	_check_frozen(card)
	return source


def _check_materials(card, items, source) -> None:
	codes = set()
	for row in card.items:
		item = items[row.item_code]
		if row.item_code in codes:
			frappe.throw("برای هر کالا فقط یک ردیف مواد اولیه ثبت کنید؛ بچ‌ها در انتقال تفکیک می‌شوند.")
		codes.add(row.item_code)
		if any(uom and uom != item.stock_uom for uom in (row.uom, row.stock_uom)):
			frappe.throw("واحد ردیف مواد باید Stock UOM همان کالا باشد.")
		check_qty(row.required_qty, item.stock_uom, row.item_code)
		row.uom = row.stock_uom = item.stock_uom
		row.item_name = item.item_name
		row.description = item.description
		row.item_group = item.item_group
		row.allow_alternative_item = 0
		row.source_warehouse = row.source_warehouse or card.source_warehouse
		if row.source_warehouse and row.source_warehouse == card.wip_warehouse:
			frappe.throw("مبدأ مواد نباید همان پایکار باشد.")
	check_warehouses(
		[card.wip_warehouse, card.target_warehouse, *(row.source_warehouse for row in card.items)],
		card.company,
	)
	if source.finished_good not in codes:
		frappe.throw("کالای خروجی کارت مبدأ باید در مواد اولیهٔ دیس‌اسمبل وجود داشته باشد.")
	if card.finished_good in codes:
		frappe.throw("خروجی اصلی و کالای مصرفی نباید یک کد داشته باشند.")


def _check_outputs(card, items) -> None:
	seen = set()
	for row in card.secondary_items:
		item = items[row.item_code]
		check_qty(row.stock_qty, item.stock_uom, row.item_code)
		key = (row.item_code, row.secondary_item_type)
		if key in seen:
			frappe.throw("ردیف خروجی ثانویه با کالا و نوع یکسان تکرار شده است.")
		seen.add(key)
		row.stock_uom = item.stock_uom
		row.item_name = item.item_name
		row.description = item.description


def _check_frozen(card) -> None:
	"""Material that was requested or moved must keep the plan it was requested for."""
	old = card.get_doc_before_save()
	if not old:
		return
	if not old.get(FLAG):
		frappe.throw("کارت عادی موجود را نمی‌توان به دیس‌اسمبل تبدیل کرد؛ از دکمه کارت مبدأ بسازید.")
	changed = [f for f in FROZEN_FIELDS if cstr(old.get(f)) != cstr(card.get(f))]
	if not same_qty(old.for_quantity, card.for_quantity):
		changed.append("for_quantity")
	rows_changed = _material_plan(old) != _material_plan(card)
	if not (changed or rows_changed):
		return
	if not any(
		frappe.db.exists(doctype, {"job_card": card.name, "docstatus": 1})
		for doctype in ("Stock Entry", "Material Request")
	):
		return
	if changed:
		frappe.throw(f"پس از درخواست/انتقال، این مشخصات قابل تغییر نیست: {changed[0]}")
	frappe.throw("پس از درخواست/انتقال، ردیف‌های مواد کارت قابل تغییر نیستند.")


def _material_plan(card) -> list[tuple]:
	return [
		(row.name, row.item_code, flt(row.required_qty, 6), row.uom, row.source_warehouse)
		for row in card.items
	]


def check_not_planned_operation(card) -> None:
	"""Core links a card to the Work Order's operation row when the operation is planned there."""
	if card.operation_id or cint(card.operation_row_id) or cint(card.sequence_id):
		frappe.throw("کارت دیس‌اسمبل نباید به ردیف عملیات برنامه‌ریزی‌شده وصل باشد.")


def check_completed(card, source, state: Movements) -> None:
	"""The reported output must account for the plan, with all planned material really delivered."""
	if number(card.pending_qty):
		frappe.throw("برای این گردش، Pending Qty باید صفر باشد؛ مقدار هر کارت را برای همان نوبت تعیین کنید.")
	good, loss = number(card.total_completed_qty), number(card.process_loss_qty)
	if loss < 0:
		frappe.throw("افت نمی‌تواند منفی باشد.")
	check_qty(good, card.stock_uom, "مقدار واقعی خروجی اصلی")
	check_qty(good + loss, card.stock_uom, "جمع خروجی و افت")
	if not same_qty(card.for_quantity, good + loss):
		frappe.throw("مقدار تکمیل‌شده و افت باید برابر مقدار برنامه‌ریزی‌شدهٔ خروجی باشد.")
	if not any(qty > TOLERANCE for qty in state.balance.values()):
		frappe.throw("ابتدا انتقال واقعی مواد این کارت را سابمیت کنید.")
	for row in card.items:
		if not same_qty(state.delivered.get(row.name), row.required_qty):
			frappe.throw(
				"تمام مقدار برنامه‌ریزی‌شدهٔ هر ردیف مواد باید واقعاً به این کارت تحویل شده باشد: "
				f"{row.item_code}"
			)
	if sum(qty for key, qty in state.balance.items() if key[1] == source.finished_good) <= 0:
		frappe.throw("کالای دیس‌اسمبل‌شونده هنوز به پایکار این کارت تحویل نشده است.")


# --- Stock Entry ------------------------------------------------------------------------------


def check_entry(entry, card, submitting: bool = False) -> None:
	"""The one check of a transfer, return or Manufacture of the card, on save and again on submit."""
	source = check_source(card)
	if entry.work_order != card.work_order or entry.company != card.company:
		frappe.throw("شرکت و ورک‌اردر سند باید با کارت دیس‌اسمبل یکسان باشند.")
	if entry.purpose not in (TRANSFER, MANUFACTURE):
		frappe.throw("این کارت فقط انتقال مواد و Manufacture می‌پذیرد.")
	if entry.from_bom or entry.bom_no:
		frappe.throw("سند دیس‌اسمبل باید از مواد دستی همین کارت ساخته شود، بدون From BOM/BOM.")
	if not entry.items:
		frappe.throw("ردیف‌های سند خالی است.")

	items = load_items(row.item_code for row in entry.items)
	for row in entry.items:
		_check_entry_qty(row, items[row.item_code])
	moved = defaultdict(float)
	for row, parts in zip(entry.items, batch_parts(entry.items), strict=True):
		if submitting and items[row.item_code].has_batch_no and not all(batch for batch, _qty in parts):
			frappe.throw(f"{'بچ ورودی' if row.s_warehouse else 'بچ خروجی'} را مشخص کنید: {row.item_code}")
		if row.s_warehouse:
			for batch, qty in parts:
				moved[(row.job_card_item, row.item_code, card.wip_warehouse, batch)] += qty
	_check_material_rows(entry, card)

	state = get_movements(card, entry.name)
	if entry.purpose == MANUFACTURE:
		_check_manufacture(entry, card, source, state, moved)
	elif entry.is_return:
		for key, qty in moved.items():
			if qty - state.balance.get(key, 0) > TOLERANCE:
				frappe.throw(f"برگشت از ماندهٔ همان ردیف/بچ بیشتر است: {key[1]}")
	else:
		_check_transfer(card, state, moved)

	if submitting and state.latest and posting_datetime(entry) < state.latest:
		frappe.throw("تاریخ/ساعت سند نباید پیش از آخرین گردش مواد همین کارت باشد.")


def _check_entry_qty(row, item) -> None:
	check_qty(row.qty, item.stock_uom, row.item_code)
	if row.uom != item.stock_uom or row.stock_uom != item.stock_uom or not same_qty(row.conversion_factor, 1):
		frappe.throw("تمام ردیف‌های این گردش باید با Stock UOM و ضریب ۱ باشند.")
	if not same_qty(row.transfer_qty, row.qty):
		frappe.throw("Qty و Stock Qty یکسان نیستند.")
	if row.original_item and row.original_item != row.item_code:
		frappe.throw("برای این کارت، مواد واقعی را مستقیماً در Raw Materials ثبت کنید؛ جایگزینی فعال نیست.")


def _check_material_rows(entry, card) -> None:
	planned = {row.name: row for row in card.items}
	for row in entry.items:
		if not row.s_warehouse:
			if entry.purpose != MANUFACTURE or row.job_card_item or not row.t_warehouse:
				frappe.throw("ردیف خروجی سند معتبر نیست.")
			continue
		plan = planned.get(row.job_card_item)
		if not plan or plan.item_code != row.item_code or row.is_finished_item or row.secondary_item_type:
			frappe.throw("ردیف مصرف/انتقال باید به ردیف هم‌کد مواد همین کارت وصل باشد.")
		if entry.purpose == MANUFACTURE:
			if row.t_warehouse or row.s_warehouse != card.wip_warehouse:
				frappe.throw("مصرف فقط باید از پایکار همین کارت باشد.")
		elif entry.is_return:
			if row.s_warehouse != card.wip_warehouse or not row.t_warehouse:
				frappe.throw("برگشت باید از پایکار همین کارت باشد.")
		elif row.t_warehouse != card.wip_warehouse or row.s_warehouse != plan.source_warehouse:
			frappe.throw("مبدأ انتقال باید انبار ردیف مواد و مقصد آن پایکار کارت باشد.")


def _check_transfer(card, state: Movements, moved) -> None:
	if card.docstatus != 0:
		frappe.throw("انتقال جدید مواد باید پیش از سابمیت کارت انجام شود.")
	if frappe.db.exists("Stock Entry", {"job_card": card.name, "purpose": MANUFACTURE, "docstatus": 1}):
		frappe.throw("پس از Manufacture انتقال جدید مجاز نیست.")
	by_row = defaultdict(float)
	for key, qty in moved.items():
		by_row[key[0]] += qty
	for row in card.items:
		if by_row[row.name] and (
			state.delivered.get(row.name, 0) + by_row[row.name] - number(row.required_qty) > TOLERANCE
		):
			frappe.throw("انتقال از مقدار درخواست‌شدهٔ مواد کارت بیشتر است.")


def _check_manufacture(entry, card, source, state: Movements, consumed) -> None:
	if card.docstatus != 1:
		frappe.throw("ابتدا کارت دیس‌اسمبل را سابمیت کنید.")
	if entry.is_return:
		frappe.throw("Manufacture دیس‌اسمبل سند مرجوعی نیست.")
	check_completed(card, source, state)
	_check_output_rows(entry, card)

	good, loss = number(card.total_completed_qty), number(card.process_loss_qty)
	if not same_qty(entry.process_loss_qty, loss) or not same_qty(entry.fg_completed_qty, good + loss):
		frappe.throw("مقادیر سربرگ Manufacture با گزارش کارت یکسان نیستند.")
	others = frappe.get_all(
		"Stock Entry",
		filters={
			"job_card": card.name,
			"purpose": MANUFACTURE,
			"docstatus": ["!=", 2],
			"name": ["!=", entry.name or ""],
		},
		pluck="name",
	)
	if others:
		frappe.throw(f"برای این کارت یک Manufacture فعال وجود دارد: {', '.join(others)}")

	if set(consumed) != {key for key, qty in state.balance.items() if qty > TOLERANCE}:
		frappe.throw("مصرف سند باید تمام ماندهٔ واقعی مواد همین کارت را پوشش دهد.")
	for key, qty in consumed.items():
		if not same_qty(qty, state.balance[key]):
			frappe.throw(f"مصرف باید برابر ماندهٔ تحویل‌شدهٔ همان ردیف/بچ باشد: {key[1]}")


def _check_output_rows(entry, card) -> None:
	outputs = [row for row in entry.items if not row.s_warehouse]
	check_warehouses([card.target_warehouse, *(row.t_warehouse for row in outputs)], card.company)
	finished = [row for row in outputs if row.is_finished_item]
	secondary = defaultdict(float)
	for row in outputs:
		if row.is_finished_item:
			if row.item_code != card.finished_good or row.secondary_item_type:
				frappe.throw("کالای خروجی اصلی با کارت دیس‌اسمبل یکسان نیست.")
			if row.t_warehouse != card.target_warehouse:
				frappe.throw("مقصد خروجی اصلی باید انبار مقصد کارت باشد.")
			continue
		if not row.secondary_item_type:
			frappe.throw("نوع خروجی ثانویه مشخص نیست.")
		secondary[(row.item_code, row.secondary_item_type)] += number(row.transfer_qty)
	if len(finished) != 1:
		frappe.throw("دقیقاً یک خروجی اصلی مطابق محصول همین جاب‌کارد لازم است.")
	if not same_qty(finished[0].transfer_qty, card.total_completed_qty):
		frappe.throw("خروجی اصلی باید دقیقاً مقدار تکمیل‌شدهٔ کارت باشد.")

	expected = {(r.item_code, r.secondary_item_type): number(r.stock_qty) for r in card.secondary_items}
	if expected.keys() != secondary.keys() or any(
		not same_qty(qty, secondary[key]) for key, qty in expected.items()
	):
		frappe.throw("نوع و مقدار خروجی‌های ثانویه باید با کارت یکسان باشند.")
