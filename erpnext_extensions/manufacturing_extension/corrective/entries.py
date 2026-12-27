# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Checks on the Stock Entries of a corrective card: transfer, return and Manufacture."""

from __future__ import annotations

from collections import defaultdict

import frappe
from frappe.utils import cint, flt

from erpnext_extensions.manufacturing_extension.common import (
	TOLERANCE,
	TRANSFER,
	posting_datetime,
	same_qty,
)
from erpnext_extensions.manufacturing_extension.corrective.cards import (
	check_quantities,
	check_source,
	check_warehouses,
	check_work_order_open,
	is_usable,
	load_items,
	main_input,
	positive_qty,
)
from erpnext_extensions.manufacturing_extension.corrective.movements import (
	material_balance,
	posted_rows,
	split_batches,
)
from erpnext_extensions.manufacturing_extension.returns.standing import load_bundles


def set_header_qty(entry, card) -> None:
	"""ERPNext sums this field into the card's transferred quantity, so it counts the main input only."""
	if entry.purpose == TRANSFER:
		input_code = main_input(card)
		entry.fg_completed_qty = sum(
			flt(row.qty) * flt(row.conversion_factor or 1)
			for row in entry.items
			if row.item_code == input_code
		)
	elif entry.purpose == "Manufacture":
		entry.fg_completed_qty = flt(card.for_quantity)


def validate_entry(entry, card, submitting: bool) -> None:
	check_source(card)
	if entry.work_order != card.work_order or entry.company != card.company:
		frappe.throw("شرکت و ورک‌اردر سند باید با کارت اصلاحی یکسان باشند.")
	if entry.purpose not in ("Manufacture", TRANSFER):
		frappe.throw("این مسیر فقط انتقال مواد و Manufacture می‌پذیرد.")
	if not entry.items:
		frappe.throw("ردیف‌های سند خالی است.")

	items = load_items([card.finished_good, *(row.item_code for row in entry.items)])
	rows = _rows_with_batches(entry, items, submitting)
	inputs = [(row, batches) for row, batches in rows if row.s_warehouse]
	outputs = [(row, batches) for row, batches in rows if not row.s_warehouse]
	_check_inputs(entry, card, inputs)
	_check_outputs(entry, card, outputs)

	requested = defaultdict(float)
	for row, batches in inputs:
		for batch_no, qty in batches:
			requested[(row.job_card_item, row.item_code, batch_no)] += qty

	input_code = main_input(card)
	balance = material_balance(card, exclude=entry.name)
	if entry.purpose == "Manufacture":
		_check_manufacture(entry, card, input_code, balance, requested, outputs)
		_check_output_batches(card, input_code, items, requested, outputs)
	elif cint(entry.is_return):
		for key, qty in requested.items():
			if qty - balance.quantities.get(key, 0) > TOLERANCE:
				frappe.throw(f"برگشت از ماندهٔ همان ردیف/بچ بیشتر است: {key[1]}")
	else:
		_check_transfer(card, input_code, balance, requested)

	if submitting and balance.latest and posting_datetime(entry) < balance.latest:
		frappe.throw("تاریخ و ساعت سند نباید قبل از آخرین گردش مواد همین کارت باشد.")


def _rows_with_batches(entry, items: dict, submitting: bool) -> list:
	bundles = load_bundles(row.serial_and_batch_bundle for row in entry.items)
	rows = []
	for row in entry.items:
		item = items.get(row.item_code)
		if not is_usable(item):
			frappe.throw(f"کالای نامعتبر برای این مسیر: {row.item_code}")
		positive_qty(row.qty, item.stock_uom)
		if (
			row.uom != item.stock_uom
			or row.stock_uom != item.stock_uom
			or not same_qty(row.conversion_factor, 1)
			or not same_qty(row.qty, row.transfer_qty)
		):
			frappe.throw("ردیف‌های کورکتیو باید با Stock UOM و ضریب تبدیل ۱ باشند.")
		batches = split_batches(row, bundles)
		if submitting and item.has_batch_no and not all(batch_no for batch_no, _qty in batches):
			frappe.throw(f"بچ ردیف مشخص نیست: {row.item_code}")
		rows.append((row, batches))

	owners = _batch_items(batch_no for _row, batches in rows for batch_no, _qty in batches)
	for row, batches in rows:
		if any(batch_no and owners.get(batch_no) != row.item_code for batch_no, _qty in batches):
			frappe.throw("بچ باید متعلق به کالای همان ردیف باشد.")
	return rows


def _batch_items(batches) -> dict[str, str]:
	batches = sorted({batch_no for batch_no in batches if batch_no})
	if not batches:
		return {}
	return dict(
		frappe.get_all("Batch", filters={"name": ["in", batches]}, fields=["name", "item"], as_list=True)
	)


def _check_inputs(entry, card, inputs) -> None:
	materials = {row.name: row.item_code for row in card.items}
	sources = set()
	for row, _batches in inputs:
		if (
			materials.get(row.job_card_item) != row.item_code
			or cint(row.is_finished_item)
			or row.secondary_item_type
		):
			frappe.throw("مصرف/انتقال باید به ردیف هم‌کد مواد همین کارت متصل باشد.")
		if row.original_item and row.original_item != row.item_code:
			frappe.throw("مواد واقعی را مستقیماً در کارت ثبت کنید؛ جایگزینی در این مسیر فعال نیست.")
		if entry.purpose == "Manufacture":
			if row.s_warehouse != card.wip_warehouse or row.t_warehouse:
				frappe.throw("مصرف فقط باید از پایکار همین کارت باشد.")
		elif cint(entry.is_return):
			if row.s_warehouse != card.wip_warehouse or not row.t_warehouse:
				frappe.throw("برگشت باید از پایکار به انبار مقصد معتبر باشد.")
		else:
			if row.t_warehouse != card.wip_warehouse or row.s_warehouse == card.wip_warehouse:
				frappe.throw("مقصد انتقال باید پایکار کارت و مبدأ آن انبار دیگری از همان شرکت باشد.")
			sources.add(row.s_warehouse)
	if sources:
		check_warehouses(sources, card.company)


def _check_outputs(entry, card, outputs) -> None:
	for row, _batches in outputs:
		if entry.purpose != "Manufacture" or not row.t_warehouse or row.job_card_item:
			frappe.throw("ردیف خروجی نامعتبر است.")
		if cint(row.is_finished_item) and (
			row.item_code != card.finished_good
			or row.secondary_item_type
			or row.t_warehouse != card.target_warehouse
		):
			frappe.throw("کالا و انبار خروجی اصلی باید با کارت یکسان باشند.")
	if outputs:
		check_warehouses({row.t_warehouse for row, _batches in outputs}, card.company)


def _check_transfer(card, input_code, balance, requested) -> None:
	if card.docstatus != 0:
		frappe.throw("انتقال جدید مواد فقط پیش از سابمیت کارت اصلاحی مجاز است.")
	main_rows = {row.name: flt(row.required_qty) for row in card.items if row.item_code == input_code}
	moved = defaultdict(float)
	for quantities in (balance.quantities, requested):
		for (name, _item, _batch), qty in quantities.items():
			moved[name] += qty
	if any(moved[name] - required > TOLERANCE for name, required in main_rows.items()):
		frappe.throw("انتقال از نیاز ردیف ورودی اصلی کارت بیشتر است.")


def _check_manufacture(entry, card, input_code, balance, requested, outputs) -> None:
	if card.docstatus != 1 or cint(entry.is_return):
		frappe.throw("Manufacture باید غیرمرجوعی و متعلق به کارت اصلاحی سابمیت‌شده باشد.")
	others = frappe.get_all(
		"Stock Entry",
		filters={
			"job_card": card.name,
			"purpose": "Manufacture",
			"docstatus": ["!=", 2],
			"name": ["!=", entry.name or ""],
		},
		pluck="name",
	)
	if others:
		frappe.throw(f"یک Manufacture فعال برای این کارت وجود دارد: {', '.join(others)}")
	check_work_order_open(card)
	check_quantities(card, balance.of_item(input_code), input_code)

	good = sum(flt(row.transfer_qty) for row, _batches in outputs if cint(row.is_finished_item))
	if not same_qty(good, card.total_completed_qty):
		frappe.throw("خروجی اصلی باید برابر مقدار سالم ثبت‌شدهٔ کارت باشد.")
	if not same_qty(entry.process_loss_qty, card.process_loss_qty):
		frappe.throw("افت سند باید با افت کارت یکسان باشد.")
	if not same_qty(entry.fg_completed_qty, card.for_quantity):
		frappe.throw("مقدار سربرگ Manufacture باید برابر ورودی اصلاحی منهای مقدار معوق باشد.")
	_check_secondary_outputs(card, outputs)

	remaining = balance.remaining()
	if set(requested) != set(remaining):
		frappe.throw("سند باید تمام ماندهٔ مواد همین کارت را مصرف کند؛ مواد اضافی را ابتدا برگشت دهید.")
	for key, qty in requested.items():
		if not same_qty(qty, remaining[key]):
			frappe.throw(f"مصرف با ماندهٔ همان ردیف/بچ برابر نیست: {key[1]}")


def _check_secondary_outputs(card, outputs) -> None:
	expected, actual = defaultdict(float), defaultdict(float)
	for row in card.secondary_items:
		expected[(row.item_code, row.secondary_item_type)] += flt(row.stock_qty)
	for row, _batches in outputs:
		if not cint(row.is_finished_item):
			actual[(row.item_code, row.secondary_item_type)] += flt(row.transfer_qty)
	if set(expected) != set(actual):
		frappe.throw("کالا و نوع خروجی‌های ثانویه باید با کارت یکسان باشند.")
	for key, qty in expected.items():
		if not same_qty(qty, actual[key]):
			frappe.throw(f"مقدار خروجی ثانویه باید با کارت یکسان باشد: {key[0]}")


def _check_output_batches(card, input_code, items, requested, outputs) -> None:
	"""Outputs stay in the batch they came from.

	When the card returns the same item, the good output may get a new batch and its scrap may carry
	either one. When the item code changes, the batch must be a real one of the source card's output.
	"""
	input_batches = list(dict.fromkeys(key[2] for key in requested if key[1] == input_code))
	finished_good = card.finished_good
	output_batch = find_output_batch(card, input_code, input_batches, items)
	if input_code == finished_good:
		if not items[finished_good].has_batch_no:
			return
		good_batches = {
			batch_no for row, batches in outputs if cint(row.is_finished_item) for batch_no, _qty in batches
		}
		if len(good_batches) != 1 or not all(good_batches):
			frappe.throw("خروجی سالم باید یک بچ مشخص و متعلق به همان کالا داشته باشد.")
		allowed = good_batches.union(input_batches)
		for row, batches in outputs:
			if row.item_code == finished_good and any(batch_no not in allowed for batch_no, _qty in batches):
				frappe.throw("بچ ضایعات باید یکی از بچ‌های واقعی ورودی یا خروجی سالم همین سند باشد.")
		return

	for row, batches in outputs:
		if row.item_code == finished_good:
			required = output_batch
		elif row.item_code == input_code and row.secondary_item_type == "Scrap":
			required = input_batches[0] if input_batches else None
		else:
			continue
		if required and any(batch_no != required for batch_no, _qty in batches):
			frappe.throw("بچ خروجی سالم یا ضایعات با مرجع واقعی همان کالا یکسان نیست.")


def find_output_batch(card, input_code: str, input_batches: list[str], items: dict) -> str | None:
	if items[input_code].has_batch_no:
		if len(input_batches) != 1 or not input_batches[0]:
			frappe.throw("ورودی اصلی کارت باید یک بچ مشخص داشته باشد.")
		if _batch_items(input_batches).get(input_batches[0]) != input_code:
			frappe.throw("بچ ورودی اصلی متعلق به کالای ورودی نیست.")
	if not items[card.finished_good].has_batch_no:
		return None
	if input_code == card.finished_good:
		return input_batches[0]

	# two items cannot share a batch, so take one the source card really produced
	rows = [
		row
		for row in posted_rows(card.for_job_card, purposes=("Manufacture",))
		if row.item_code == card.finished_good
		and row.t_warehouse
		and not row.s_warehouse
		and (cint(row.is_finished_item) or row.secondary_item_type == "Scrap")
	]
	bundles = load_bundles(row.serial_and_batch_bundle for row in rows)
	candidates = {batch_no for row in rows for batch_no, _qty in split_batches(row, bundles) if batch_no}
	owners = _batch_items(candidates)
	if any(owners.get(batch_no) != card.finished_good for batch_no in candidates):
		frappe.throw("بچ خروجی ثبت‌شدهٔ کارت مبدأ متعلق به محصول آن نیست.")
	if card.get("batch_no") in candidates:
		return card.batch_no
	if len(candidates) == 1:
		return candidates.pop()
	frappe.throw(
		"بچ خروجی باید از بچ‌های واقعی محصول کارت مبدأ مشخص شود؛ بچ ورودیِ کالای متفاوت قابل استفاده نیست."
	)
