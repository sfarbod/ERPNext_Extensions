# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Corrective Job Cards that rework a semi-finished good: what a valid card looks like.

A rework takes the output of an operation back in as its main input, so its materials are its own and
not a share of the Work Order. Disassembly cards look the same to ERPNext but have their own flow.
"""

from __future__ import annotations

import frappe
from frappe.utils import cint, flt

from erpnext_extensions.manufacturing_extension.common import (
	TOLERANCE,
	is_linked_corrective,
	is_whole_number_uom,
	job_card_header,
	lock,
	same_qty,
)

MAX_QTY = 1_000_000_000_000
# Kept by ERPNext and by ``write_material_balance`` straight in the database.
STORED_CARD_FIELDS = ("transferred_qty", "manufactured_qty")
STORED_ROW_FIELDS = (
	"transferred_qty",
	"consumed_qty",
	"custom_issued_qty",
	"custom_returned_qty",
	"custom_returnable_qty",
)
LOCKED_CARD_FIELDS = (
	"work_order",
	"company",
	"for_job_card",
	"for_operation",
	"operation",
	"finished_good",
	"for_quantity",
	"source_warehouse",
	"wip_warehouse",
	"target_warehouse",
)


def is_corrective(card) -> bool:
	return is_linked_corrective(card) and not cint(card.get("custom_disassembly_job_card"))


def lock_card(card) -> None:
	"""Work Order first, as every other Job Card flow locks them."""
	lock("Work Order", card.work_order)
	if not card.is_new():
		lock("Job Card", card.name)


def load_locked(name: str):
	work_order = frappe.db.get_value("Job Card", name, "work_order")
	lock("Work Order", work_order)
	return frappe.get_doc("Job Card", name, for_update=True)


def card_of_entry(entry):
	"""The entry's Job Card, locked, or None when another flow owns the entry."""
	header = job_card_header(entry)
	return load_locked(header.name) if header and is_corrective(header) else None


def load_items(codes) -> dict[str, dict]:
	codes = sorted({code for code in codes if code})
	if not codes:
		return {}
	return {
		row.name: row
		for row in frappe.get_all(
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
				"has_serial_no",
				"has_batch_no",
			],
		)
	}


def is_usable(item) -> bool:
	return bool(item and not item.disabled and item.is_stock_item and not item.has_serial_no)


def positive_qty(value, uom: str | None) -> float:
	qty = flt(value)
	if qty <= 0:
		frappe.throw("مقدار باید مثبت باشد.")
	if not qty <= MAX_QTY:  # also catches NaN
		frappe.throw("مقدار عددی نامعتبر است.")
	if is_whole_number_uom(uom) and qty != int(qty):
		frappe.throw(f"واحد {uom} به مقدار صحیح نیاز دارد.")
	return qty


def check_warehouses(names, company: str) -> None:
	names = set(names)
	if not all(names):
		frappe.throw("انبار مبدأ، پایکار و مقصد را مشخص کنید.")
	usable = frappe.get_all(
		"Warehouse",
		filters={"name": ["in", sorted(names)], "company": company, "is_group": 0, "disabled": 0},
		pluck="name",
	)
	if wrong := sorted(names.difference(usable)):
		frappe.throw(f"انبار فعال و غیرگروهی متعلق به شرکت انتخاب کنید: {', '.join(wrong)}")


def operation_outputs(work_order: str) -> set[str]:
	return set(
		frappe.get_all(
			"Work Order Operation",
			filters={"parent": work_order, "parenttype": "Work Order", "finished_good": ["is", "set"]},
			pluck="finished_good",
		)
	)


def main_input(card) -> str:
	"""The one material that is itself the output of an operation of this Work Order."""
	candidates = {row.item_code for row in card.items} & operation_outputs(card.work_order)
	if not candidates:
		frappe.throw("ورودی اصلی اصلاحی باید یکی از کالاهای خروجی جدول Operations همین ورک‌اردر باشد.")
	if len(candidates) != 1:
		frappe.throw(
			"برای هر کارت اصلاحی یک کد کالای ورودی اصلی از خروجی‌های عملیات انتخاب کنید؛ اقلام کمکی جدا "
			"مجازند."
		)
	return candidates.pop()


def check_source(card) -> None:
	if not is_corrective(card):
		frappe.throw("این مسیر فقط مخصوص کورکتیو عادی نیمه‌ساخته است؛ برای دیسپک از مسیر خودش استفاده کنید.")
	source = frappe.db.get_value(
		"Job Card",
		card.for_job_card,
		[
			"docstatus",
			"is_corrective_job_card",
			"custom_disassembly_job_card",
			"work_order",
			"company",
			"finished_good",
			"operation",
		],
		as_dict=True,
	)
	if (
		not source
		or source.docstatus != 1
		or source.is_corrective_job_card
		or source.custom_disassembly_job_card
	):
		frappe.throw("کارت مبدأ باید عادی و سابمیت‌شده باشد.")
	if any(source.get(field) != card.get(field) for field in ("work_order", "company", "finished_good")):
		frappe.throw("شرکت، ورک‌اردر و محصول کورکتیو باید با کارت مبدأ یکسان باشند.")
	if card.is_subcontracted or not card.track_semi_finished_goods:
		frappe.throw("کارت اصلاحی باید داخلی و دارای رهگیری نیمه‌ساخته باشد.")
	if card.skip_material_transfer or card.backflush_from_wip_warehouse:
		frappe.throw("کورکتیو این مسیر به انتقال واقعی مواد به پایکار نیاز دارد.")
	if not frappe.db.get_value("Operation", card.operation, "is_corrective_operation"):
		frappe.throw("عملیات دارای Is Corrective Operation انتخاب کنید.")
	if card.for_operation != source.operation:
		frappe.throw("For Operation باید با عملیات کارت مبدأ یکسان باشد.")


def check_work_order_open(card) -> None:
	work_order = frappe.db.get_value("Work Order", card.work_order, ["docstatus", "status"], as_dict=True)
	if not work_order or work_order.docstatus != 1 or work_order.status in ("Closed", "Stopped"):
		frappe.throw("ورک‌اردر باید سابمیت‌شده و باز باشد.")


def clear_plan_links(card) -> None:
	"""A rework is not another planned operation; ``for_job_card`` is its only link to the plan."""
	card.operation_id = None
	card.operation_row_id = 0
	card.sequence_id = 0


def keep_stored_counters(card) -> None:
	"""A form opened before the last Stock Entry must not write its old counters back."""
	stored = card.get_doc_before_save()
	for fieldname in STORED_CARD_FIELDS:
		card.set(fieldname, flt(stored.get(fieldname)) if stored else 0)
	stored_rows = {row.name: row for row in stored.items} if stored else {}
	for row in card.items:
		before = stored_rows.get(row.name)
		for fieldname in STORED_ROW_FIELDS:
			if row.meta.has_field(fieldname):
				row.set(fieldname, flt(before.get(fieldname)) if before else 0)


def validate_card(card) -> None:
	"""Check the card and fill what follows from its items. Runs once per save, before the controller."""
	check_source(card)
	check_work_order_open(card)
	items = load_items(
		[card.finished_good, *(r.item_code for r in card.items), *(r.item_code for r in card.secondary_items)]
	)
	finished_good = items.get(card.finished_good)
	if not is_usable(finished_good):
		frappe.throw("محصول کارت باید موجودی‌دار، فعال و بدون سریال باشد.")
	positive_qty(card.for_quantity, finished_good.stock_uom)
	_check_no_pending_qty(card)

	stored = card.get_doc_before_save()
	if stored and not is_corrective(stored):
		frappe.throw("کارت موجود را به کورکتیو تبدیل نکنید؛ از کارت مبدأ بسازید.")
	has_movement = bool(stored) and _has_movement(card)
	source_completed = has_movement and _complete_source_warehouse(card, stored)
	input_code = main_input(card)
	_validate_materials(card, items, input_code)
	_validate_secondary_items(card, items)
	clear_plan_links(card)
	card.stock_uom = finished_good.stock_uom
	if has_movement:
		_check_unchanged(card, stored, ignore=("source_warehouse",) if source_completed else ())


def _check_no_pending_qty(card) -> None:
	if flt(card.pending_qty):
		frappe.throw("در این مسیر Pending Qty باید صفر باشد؛ هر کارت برای یک نوبت واقعی اصلاح ساخته شود.")


def _validate_materials(card, items: dict, input_code: str) -> None:
	for row in card.items:
		row.source_warehouse = row.source_warehouse or card.source_warehouse
	check_warehouses(
		[
			card.source_warehouse,
			card.wip_warehouse,
			card.target_warehouse,
			*(row.source_warehouse for row in card.items),
		],
		card.company,
	)
	if card.source_warehouse == card.wip_warehouse:
		frappe.throw("انبار مبدأ مواد و پایکار باید متفاوت باشند.")

	seen = set()
	for row in card.items:
		item = items.get(row.item_code)
		if not is_usable(item):
			frappe.throw(f"مواد باید موجودی‌دار، فعال و بدون سریال باشند: {row.item_code}")
		if row.item_code in seen:
			frappe.throw("برای هر کالا یک ردیف مواد ثبت کنید؛ بچ‌ها در انتقال تفکیک شوند.")
		seen.add(row.item_code)
		if {row.uom or item.stock_uom, row.stock_uom or item.stock_uom} != {item.stock_uom}:
			frappe.throw("واحد مواد باید Stock UOM همان کالا باشد.")
		positive_qty(row.required_qty, item.stock_uom)
		row.uom = row.stock_uom = item.stock_uom
		row.item_name = item.item_name
		row.description = item.description
		row.item_group = item.item_group
		row.allow_alternative_item = 0
		if row.source_warehouse == card.wip_warehouse:
			frappe.throw("مبدأ ردیف مواد نباید همان پایکار باشد.")
		if row.item_code == input_code and not same_qty(row.required_qty, card.for_quantity):
			frappe.throw("مقدار نیاز ورودی اصلی عملیات باید برابر مقدار ورودی اصلاحی کارت باشد.")


def _validate_secondary_items(card, items: dict) -> None:
	own_items = {card.finished_good, *(row.item_code for row in card.items)}
	seen = set()
	for row in card.secondary_items:
		item = items.get(row.item_code)
		if not is_usable(item):
			frappe.throw("خروجی ثانویه باید موجودی‌دار، فعال و بدون سریال باشد.")
		positive_qty(row.stock_qty, item.stock_uom)
		allowed = ("Scrap",) if row.item_code in own_items else ("Co-Product", "By-Product")
		if row.secondary_item_type not in allowed:
			frappe.throw("نوع خروجی ثانویه مجاز نیست؛ کالای ورودی فقط با نوع Scrap مجاز است.")
		key = (row.item_code, row.secondary_item_type)
		if key in seen:
			frappe.throw("خروجی ثانویه با کالا و نوع یکسان تکرار شده است.")
		seen.add(key)
		row.stock_uom = item.stock_uom
		row.item_name = item.item_name
		row.description = item.description


def _has_movement(card) -> bool:
	filters = {"job_card": card.name, "docstatus": 1}
	return bool(frappe.db.exists("Stock Entry", filters) or frappe.db.exists("Material Request", filters))


def _complete_source_warehouse(card, stored) -> bool:
	"""Cards made before the header warehouse existed take it from their saved main input row.

	It is planning data only: the operator picks the real source on each Stock Entry row.
	"""
	if stored.docstatus != 0 or card.docstatus != 0 or stored.source_warehouse:
		return False
	input_code = main_input(stored)
	rows = [row for row in stored.items if row.item_code == input_code]
	if len(rows) != 1 or not rows[0].source_warehouse:
		frappe.throw("برای تکمیل انبار مبدأ قدیمی، انبار ردیف ذخیره‌شدهٔ ورودی اصلی باید مشخص باشد.")
	expected = rows[0].source_warehouse
	if card.source_warehouse and card.source_warehouse != expected:
		frappe.throw(
			f"انبار مبدأ خالیِ هدر کارت قدیمی از انبار پیشنهادی ردیف ذخیره‌شده تکمیل می‌شود: {expected}"
		)
	card.source_warehouse = expected
	return True


def _check_unchanged(card, stored, ignore=()) -> None:
	for fieldname in LOCKED_CARD_FIELDS:
		before, after = stored.get(fieldname), card.get(fieldname)
		same = same_qty(before, after) if fieldname == "for_quantity" else (before or "") == (after or "")
		if not same and fieldname not in ignore:
			frappe.throw(f"پس از درخواست/گردش مواد، این مشخصات قابل تغییر نیست: {fieldname}")

	def rows(doc):
		return [(r.name, r.item_code, flt(r.required_qty), r.source_warehouse) for r in doc.items]

	if rows(stored) != rows(card):
		frappe.throw("پس از درخواست/گردش مواد، ردیف‌های مواد قابل تغییر نیستند.")


def check_quantities(card, received: float, input_code: str) -> None:
	"""The card's output report must match what actually reached WIP."""
	_check_no_pending_qty(card)
	planned, good, loss = flt(card.for_quantity), flt(card.total_completed_qty), flt(card.process_loss_qty)
	if good <= 0 or loss < 0:
		frappe.throw("خروجی سالم باید مثبت و افت و مقدار معوق غیرمنفی باشند.")
	if not same_qty(good + loss, planned):
		frappe.throw("جمع خروجی سالم، افت و مقدار معوق باید برابر ورودی برنامه‌ریزی‌شده باشد.")
	if not same_qty(received, planned):
		frappe.throw("ورودی خالص محصول در پایکار باید برابر مقدار کارت منهای مقدار معوق باشد.")
	rejected = sum(
		flt(row.stock_qty)
		for row in card.secondary_items
		if row.secondary_item_type == "Scrap" and row.item_code in (input_code, card.finished_good)
	)
	if good + rejected - planned > TOLERANCE:
		frappe.throw("جمع سالم، ریجکت همان محصول و مقدار معوق از ورودی بیشتر است.")


def open_corrections(job_card: str) -> list[str]:
	return frappe.get_all(
		"Job Card",
		filters={
			"for_job_card": job_card,
			"is_corrective_job_card": 1,
			"custom_disassembly_job_card": 0,
			"docstatus": ["!=", 2],
		},
		pluck="name",
	)


def block_open_corrections(job_card: str) -> None:
	if names := open_corrections(job_card):
		frappe.throw(f"ابتدا کارت‌های اصلاحی وابسته را تعیین تکلیف کنید: {', '.join(names)}")
