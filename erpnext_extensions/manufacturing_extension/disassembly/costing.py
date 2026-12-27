# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Cost allocation of a disassembly: one method for every output, chosen before the first save.

The consumed value is split over the main output, its rejects and the by-products by equivalent
quantity (``iran_accounting.manufacture_stage_costing``). Rejects and the main output weigh 1; each
by-product carries a factor from reference rates of the same Work Order. ERPNext would instead value
a secondary row by its BOM row, or at its own valuation rate, so the entry never carries those.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict

import frappe
from frappe.utils import cstr, flt, rounded

from erpnext_extensions.iran_accounting.manufacture_stage_costing import (
	COMMON_UOM_FIELD,
	EQUIV_FACTOR_FIELD,
	EQUIV_QTY_FIELD,
	OUTPUT_CLASS_FIELD,
	PHYSICAL_CONV_FIELD,
	physical_conversion_to_common,
	resolve_common_uom,
)
from erpnext_extensions.iran_accounting.rounding import is_irr_company
from erpnext_extensions.iran_accounting.scrap_costing import CLASS_MAIN_PRODUCT_REJECT
from erpnext_extensions.manufacturing_extension.common import (
	TOLERANCE,
	TRANSFER,
	posting_datetime,
	same_qty,
)
from erpnext_extensions.manufacturing_extension.disassembly.core import (
	FLAG,
	MANUFACTURE,
	bundle_entries,
	load_items,
	number,
)

SCRAP, BY_PRODUCT = "Scrap", "By-Product"
FACTOR_TOLERANCE = 0.00000000001
MAX_FACTOR = 1_000_000_000_000_000
MAX_ENTRIES = 1000
NO_BATCH, ALL_BATCHES = "NO_BATCH", "ALL_BATCHES"


def is_valid_factor(value) -> bool:
	return 0 < flt(value) <= MAX_FACTOR  # false for NaN too


def _same_factor(first, second) -> bool:
	return abs(flt(first) - flt(second)) <= FACTOR_TOLERANCE


# --- Job Card ---------------------------------------------------------------------------------


def check_secondary_rows(card, require_factors: bool = False) -> None:
	"""By-products, and rejects of the card's own output. The same rule from first save to posting."""
	materials = {row.item_code for row in card.items}
	missing = []
	for row in card.secondary_items:
		if not row.item_code:
			frappe.throw(f"ردیف {row.idx}: کد خروجی ثانویه خالی است.")
		factor = row.get(EQUIV_FACTOR_FIELD)
		if row.secondary_item_type == SCRAP:
			if row.item_code != card.finished_good:
				frappe.throw(
					f"ردیف {row.idx}: در دیسپک، Scrap فقط برای محصول خروجی همین جاب‌کارد مجاز است: "
					f"{card.finished_good}. کد واردشده: {row.item_code}."
				)
			if flt(factor) and not _same_factor(factor, 1):
				frappe.throw(
					f"ردیف {row.idx}: ضریب Scrap محصول خروجی باید خالی یا ۱ باشد؛ ضریب مؤثر سند تولید "
					"همیشه ۱ است."
				)
		elif row.secondary_item_type == BY_PRODUCT:
			if row.item_code == card.finished_good:
				frappe.throw(
					f"ردیف {row.idx}: محصول خروجی همین کارت در Secondary Items فقط با نوع Scrap مجاز است."
				)
			if row.item_code in materials:
				frappe.throw(f"ردیف {row.idx}: کالای مصرفی همین کارت نمی‌تواند By-Product باشد.")
			if require_factors and not is_valid_factor(factor):
				missing.append(f"ردیف {row.idx} / {row.item_code}")
		else:
			frappe.throw(
				f"ردیف {row.idx}: این بسته فقط By-Product و Scrap همان محصول خروجی کارت را پشتیبانی "
				"می‌کند؛ نوع ردیف خودکار تغییر نمی‌کند."
			)
	if missing:
		frappe.throw(
			f"ضریب تسهیم By-Productها باید مثبت و معتبر باشد: {'، '.join(missing)} . "
			"ابتدا پیشنهاد ضرایب تسهیم را تأیید کنید."
		)


def check_rejects_within_loss(card) -> None:
	rejects = sum(flt(row.stock_qty) for row in card.secondary_items if row.secondary_item_type == SCRAP)
	if rejects > flt(card.process_loss_qty) + TOLERANCE:
		frappe.throw("جمع Scrap محصول خروجی نمی‌تواند از Process Loss همین کارت بیشتر باشد.")


def guard_submitted_factors(card) -> None:
	"""After submit, only a disassembly card's factors may change, and only before its Manufacture."""
	previous = card.get_doc_before_save()
	if not previous or not card.secondary_items:
		return
	is_disassembly = card.get(FLAG) and previous.get(FLAG)
	old_rows = {row.name: row for row in previous.secondary_items}
	changed = False
	for row in card.secondary_items:
		old = old_rows.get(row.name)
		if not old:
			if card.get(FLAG):
				frappe.throw("این ابزار اجازه افزودن ردیف به جاب‌کارد سابمیت‌شده را نمی‌دهد.")
			continue
		if _same_factor(row.get(EQUIV_FACTOR_FIELD), old.get(EQUIV_FACTOR_FIELD)):
			continue
		changed = True
		if flt(row.stock_qty) > 0 and not is_valid_factor(row.get(EQUIV_FACTOR_FIELD)):
			frappe.throw(f"ضریب ردیف {row.idx} باید مثبت و معتبر باشد.")
	if not changed:
		return
	if not is_disassembly or not card.is_corrective_job_card:
		frappe.throw("تغییر ضریب پس از سابمیت با این بسته فقط برای جاب‌کارد دیسپک اصلاحی مجاز است.")
	if frappe.db.exists("Stock Entry", {"job_card": card.name, "purpose": MANUFACTURE, "docstatus": 1}):
		frappe.throw(
			"Manufacture سابمیت‌شده به این جاب‌کارد مرتبط است؛ ضرایب آن در این ابزار تغییر نمی‌کنند. "
			"ابتدا مسیر استاندارد اصلاح اسناد مرتبط را انجام دهید."
		)


# --- Stock Entry ------------------------------------------------------------------------------


def copy_factors(entry, card) -> None:
	"""Give the Manufacture outputs the card's approved factors and nothing else to be valued by."""
	factors = {
		(row.secondary_item_type, row.item_code): flt(row.get(EQUIV_FACTOR_FIELD))
		for row in card.secondary_items
		if row.secondary_item_type == BY_PRODUCT
	}
	factors[(SCRAP, card.finished_good)] = 1.0
	for row in entry.items:
		if row.s_warehouse or not row.t_warehouse:
			continue
		if row.is_finished_item:
			factor = 1.0
		else:
			factor = factors.get((row.secondary_item_type, row.item_code))
			if factor is None:
				frappe.throw(f"ردیف {row.idx}: خروجی خارج از اقلام تأییدشده جاب‌کارد در این بسته مجاز نیست.")
			_drop_bom_valuation(row)
			if row.valuation_type or row.set_basic_rate_manually:
				frappe.throw(
					f"ردیف {row.idx}: قیمت‌گذاری مستقل خروجی ثانویه با تسهیم دیسپک سازگار نیست؛ "
					"سیاست قیمت‌گذاری را بررسی کنید."
				)
		row.set(EQUIV_FACTOR_FIELD, factor)
		# derived again by the stage costing
		row.set(PHYSICAL_CONV_FIELD, 0)
		row.set(COMMON_UOM_FIELD, "")
		row.set(EQUIV_QTY_FIELD, 0)


def _drop_bom_valuation(row) -> None:
	"""Undo the valuation a row inherited from the Work Order's BOM.

	Core links a card's secondary row to the BOM row of the same item and type on every save, and
	copies that row's valuation to the Manufacture. That BOM describes assembly, and the stage
	costing leaves out rows that carry a valuation type, so the link must not reach the entry. A
	valuation type on a row without a link was chosen by the user and is refused instead.
	"""
	if row.bom_secondary_item:
		row.bom_secondary_item = None
		row.valuation_type = None
		row.set_basic_rate_manually = 0


def check_costing(entry, card) -> None:
	"""Before posting: every output was valued by the stage costing with the card's current factors.

	Quantities are checked by ``core.check_entry``.
	"""
	factors = {
		(row.secondary_item_type, row.item_code): flt(row.get(EQUIV_FACTOR_FIELD))
		for row in card.secondary_items
		if row.secondary_item_type == BY_PRODUCT
	}
	for row in entry.items:
		if row.s_warehouse:
			continue
		factor = factors.get((row.secondary_item_type, row.item_code), 1.0)
		if not _same_factor(row.get(EQUIV_FACTOR_FIELD), factor):
			frappe.throw(
				f"ردیف {row.idx}: ضریب سند تولید با مبنای جاب‌کارد برابر نیست؛ پیش‌نویس را ذخیره/بازخوانی کنید."
			)
		if row.is_finished_item:
			continue
		if row.bom_secondary_item or row.valuation_type or row.set_basic_rate_manually:
			frappe.throw(f"ردیف {row.idx}: قیمت‌گذاری مستقل خروجی ثانویه با تسهیم این بسته سازگار نیست.")
		if row.secondary_item_type != SCRAP:
			continue
		if row.get(OUTPUT_CLASS_FIELD) != CLASS_MAIN_PRODUCT_REJECT:
			frappe.throw(
				f"ردیف {row.idx}: اکستنشن باید Scrap را MAIN_PRODUCT_REJECT تشخیص دهد؛ طبقه‌بندی خروجی را "
				"بررسی کنید."
			)
		if not (flt(row.basic_rate) > 0 and flt(row.basic_amount) > 0):
			frappe.throw(f"ردیف {row.idx}: Scrap محصول خروجی هنوز قیمت‌گذاری معتبر نشده است.")


# --- Factor proposal --------------------------------------------------------------------------


def check_proposal_card(card) -> None:
	if card.docstatus not in (0, 1) or not card.get(FLAG) or not card.is_corrective_job_card:
		frappe.throw("این ابزار فقط برای جاب‌کارد دیسپک اصلاحی، پیش‌نویس یا سابمیت‌شده است.")
	if not card.finished_good or not card.work_order or not card.wip_warehouse:
		frappe.throw("کالا، دستورکار و انبار پایکار جاب‌کارد باید مشخص باشند.")
	if card.is_subcontracted:
		frappe.throw("خود جاب‌کارد دیسپک نباید پیمانکاری باشد؛ مصرف نیمه‌ساخته حاصل از پیمانکاری مانعی ندارد.")
	if not is_irr_company(card.company):
		frappe.throw("این نسخه فقط برای شرکت با ارز IRR است.")


def build_proposal(card, reference_choices: dict, input_choices: dict) -> dict:
	"""Propose a factor per by-product: its reference rate over the main output's.

	The factors only set relative weights. The value really consumed decides the resulting rates.
	"""
	check_secondary_rows(card)
	outputs = [row for row in card.secondary_items if row.secondary_item_type == BY_PRODUCT]
	rejects = [row for row in card.secondary_items if row.secondary_item_type == SCRAP]
	_check_planned_quantities(card, outputs, rejects)

	warnings, errors = [], []
	codes = sorted({row.item_code for row in outputs})
	items = load_items([card.finished_good, *codes, *(row.item_code for row in card.items)])
	conversions = _conversions(card, items, outputs, rejects)
	if not conversions["common_uom"]:
		warnings.append(
			"واحد فیزیکی مشترک وجود ندارد. حالت اقتصادی، ضرایب را از نسبت ارزش هر واحد کالا می‌سازد؛ "
			"ادعای تبدیل فیزیکی ۱:۱ نمی‌کند."
		)

	entries, rows = _submitted_rows(card, items)
	batch_of = _batch_reader(rows, items)
	inputs, cutoff = _delivered_inputs(card, entries, rows, batch_of, input_choices)
	if not all(record["selected"] for record in inputs):
		errors.append(
			"برای هر ورودی، بچ ارسال دارای مقدار کافی را انتخاب کنید؛ اگر سند ارسال ندارید ابتدا انتقال "
			"را ثبت کنید."
		)
	options = _reference_options(card, codes, entries, rows, batch_of, cutoff)
	rates = {}
	for code in (card.finished_good, *codes):
		label = f"{code} / {items[code].item_name or code}"
		chosen, error = _choose_reference(options[code], reference_choices.get(code), label)
		if chosen:
			rates[code] = chosen
		else:
			errors.append(error)

	proposed = []
	for row in outputs:
		factor = None
		if not errors:
			main_weight = rates[card.finished_good]["rate"] / conversions["physical"][card.finished_good]
			factor = rounded(
				rates[row.item_code]["rate"] / conversions["physical"][row.item_code] / main_weight,
				9,
				rounding_method="Commercial Rounding",
			)
		proposed.append(
			{
				"row_name": row.name,
				"idx": row.idx,
				"item_code": row.item_code,
				"item_name": row.item_name,
				"qty": flt(row.stock_qty),
				"stock_uom": row.stock_uom,
				"current_factor": flt(row.get(EQUIV_FACTOR_FIELD)),
				"suggested_factor": factor,
			}
		)
	errors += [
		f"ضریب قلم {row['item_code']} پس از گردکردن صفر شده است؛ مقیاس محاسبه باید بازطراحی شود."
		for row in proposed
		if row["suggested_factor"] is not None and not is_valid_factor(row["suggested_factor"])
	]

	posted = [
		entry.name
		for entry in entries.values()
		if entry.purpose == MANUFACTURE and entry.job_card == card.name
	]
	if posted:
		warnings.append(
			"Manufacture سابمیت‌شده مرتبط وجود دارد؛ مشاهده مجاز است ولی اعمال ضریب جدید بسته است."
		)
	proposal = {
		"job_card": card.name,
		"docstatus": card.docstatus,
		"modified": cstr(card.modified),
		"rows": proposed,
		"reject_rows": [
			{"idx": r.idx, "item_code": r.item_code, "qty": flt(r.stock_qty), "stock_uom": r.stock_uom}
			for r in rejects
		],
		"inputs": inputs,
		"input_choices": {record["row_name"]: record["selected"] for record in inputs},
		"reference_options": options,
		"reference_choices": {code: chosen["key"] for code, chosen in rates.items()},
		"conversions": conversions,
	}
	proposal["fingerprint"] = hashlib.sha256(
		json.dumps(proposal, sort_keys=True, default=str).encode()
	).hexdigest()
	proposal.update(
		can_apply=not errors and not posted, warnings=warnings, errors=errors, posted_manufacture=posted
	)
	return proposal


def _check_planned_quantities(card, outputs, rejects) -> None:
	for row in (*outputs, *rejects):
		if number(row.stock_qty) <= 0:
			frappe.throw(f"ردیف {row.idx}: مقدار خروجی ثانویه باید مثبت باشد.")
	if not outputs:
		frappe.throw(
			"حداقل یک By-Product با مقدار مثبت برای پیشنهاد ضریب لازم است؛ کارت بدون By-Product در دامنه "
			"این ابزار نیست."
		)
	loss, pending = number(card.process_loss_qty), number(card.pending_qty)
	good = number(card.total_completed_qty) or number(card.for_quantity) - pending - loss
	if good <= 0 or loss < 0 or pending:
		frappe.throw("این نسخه خروجی اصلی مثبت، افت نامنفی و Pending Qty صفر می‌خواهد.")
	if not same_qty(card.for_quantity, good + loss):
		frappe.throw(
			"مقدار سالم و افت باید برابر مقدار برنامه‌ریزی‌شده همین نوبت دیسپک باشند؛ تولید جزئی "
			"پشتیبانی نمی‌شود."
		)
	check_rejects_within_loss(card)


def _conversions(card, items, outputs, rejects) -> dict:
	"""Physical conversion of each output exactly as the posting will derive it."""
	stage = [
		frappe._dict(item_code=code, stock_uom=items[code].stock_uom, is_finished_item=is_finished)
		for code, is_finished in (
			(card.finished_good, 1),
			*((row.item_code, 0) for row in (*rejects, *outputs)),
		)
	]
	common_uom = resolve_common_uom(stage)
	physical = {}
	for row in stage:
		conversion = physical_conversion_to_common(row, common_uom) if common_uom else 1.0
		if not conversion:
			frappe.throw(f"تبدیل فیزیکی {row.item_code} مبهم است.")
		physical[row.item_code] = conversion
	return {"common_uom": common_uom or "", "physical": physical}


def _submitted_rows(card, items) -> tuple[dict, list]:
	"""Submitted entries of the Work Order the user may read, with their rows of these items."""
	entries = {
		entry.name: entry
		for entry in frappe.get_list(
			"Stock Entry",
			filters={"company": card.company, "work_order": card.work_order, "docstatus": 1},
			fields=["name", "purpose", "job_card", "posting_date", "posting_time"],
			order_by="posting_date, posting_time, creation, name",
			limit_page_length=MAX_ENTRIES + 1,
		)
	}
	if len(entries) > MAX_ENTRIES:
		frappe.throw("تعداد اسناد این دستورکار از سقف نسخه فعلی بیشتر است؛ نتیجه ناقص تولید نمی‌شود.")
	if not entries:
		return entries, []
	return entries, frappe.get_all(
		"Stock Entry Detail",
		filters={"parent": ["in", list(entries)], "item_code": ["in", list(items)]},
		fields=[
			"name",
			"parent",
			"item_code",
			"s_warehouse",
			"t_warehouse",
			"is_finished_item",
			"transfer_qty",
			"basic_amount",
			"batch_no",
			"serial_and_batch_bundle",
			"job_card_item",
		],
		order_by="parent, idx",
	)


def _batch_reader(rows, items):
	"""A function giving the single batch of a row. Only rows really used are held to that."""
	bundles = bundle_entries(row.serial_and_batch_bundle for row in rows)
	if bundles:
		frappe.has_permission("Serial and Batch Bundle", "read", throw=True)

	def batch_of(row) -> str:
		batches = {entry.batch_no for entry in bundles.get(row.serial_and_batch_bundle, ()) if entry.batch_no}
		if len(batches) > 1:
			frappe.throw(
				f"ردیف {row.name} از سند {row.parent} چند بچ در یک Bundle دارد؛ این نسخه برای آن نرخ "
				"تفکیکی نمی‌سازد."
			)
		if row.batch_no and batches and row.batch_no not in batches:
			frappe.throw(f"بچ ردیف و Bundle در سند {row.parent} یکسان نیست.")
		batch = row.batch_no or next(iter(batches), "")
		if items[row.item_code].has_batch_no and not batch:
			frappe.throw(f"بچ قابل اثبات برای ردیف {row.name} از سند {row.parent} پیدا نشد.")
		return batch

	return batch_of


def _add_to_group(groups: dict, batch: str, qty: float, amount: float) -> None:
	key = batch or NO_BATCH
	group = groups.setdefault(key, {"key": key, "batch_no": batch, "qty": 0.0, "amount": 0.0})
	group["qty"] += qty
	group["amount"] += amount


def _delivered_inputs(card, entries, rows, batch_of, choices) -> tuple[list[dict], object]:
	"""Per material, the batches delivered to the card and the one(s) that cover what it needs."""
	by_item = {row.item_code: row.name for row in card.items}
	groups = defaultdict(dict)
	cutoff = None
	for row in rows:
		entry = entries[row.parent]
		if entry.purpose not in (TRANSFER, "Material Transfer") or row.item_code not in by_item:
			continue
		material = by_item[row.item_code]
		if row.job_card_item != material and (row.job_card_item or entry.job_card != card.name):
			continue
		into, out_of = row.t_warehouse == card.wip_warehouse, row.s_warehouse == card.wip_warehouse
		if into == out_of:
			continue
		qty, amount = flt(row.transfer_qty), flt(row.basic_amount)
		if qty <= 0 or amount <= 0:
			frappe.throw(
				f"مقدار یا مبلغ معتبر در سند ارسال/برگشت {entry.name}، ردیف {row.name} وجود ندارد؛ صفر "
				"به‌عنوان نرخ مفقود جایگزین نمی‌شود."
			)
		sign = 1 if into else -1
		_add_to_group(groups[material], batch_of(row), sign * qty, sign * amount)
		cutoff = max(cutoff, posting_datetime(entry)) if cutoff else posting_datetime(entry)

	inputs = [
		_choose_input(
			row, [g for g in groups[row.name].values() if g["qty"] > TOLERANCE], choices.get(row.name)
		)
		for row in card.items
		if number(row.required_qty) > 0
	]
	if not inputs:
		frappe.throw("ردیف ورودی دیسپک با مقدار مصرف مثبت وجود ندارد.")
	return inputs, cutoff


def _choose_input(row, options, selected) -> dict:
	needed = number(row.required_qty)
	covers_all = same_qty(sum(group["qty"] for group in options), needed)
	if not selected and len(options) == 1:
		selected = options[0]["key"]
	elif not selected and options and covers_all:
		selected = ALL_BATCHES
	if selected == ALL_BATCHES and not covers_all:
		frappe.throw(
			f"مصرف بخشی از چند بچ برای {row.item_code} نیازمند تفکیک صریح مقدار هر بچ است؛ این نسخه فقط "
			"مصرف کامل آن چند بچ را تجمیع می‌کند."
		)
	chosen = options if selected == ALL_BATCHES else [g for g in options if g["key"] == selected]
	is_covered = bool(chosen) and sum(group["qty"] for group in chosen) + TOLERANCE >= needed
	if is_covered and sum(group["amount"] for group in chosen) <= 0:
		frappe.throw(f"ارزش خالص ارسال {row.item_code} مثبت نیست.")
	return {
		"row_name": row.name,
		"item_code": row.item_code,
		"needed_qty": needed,
		"options": options,
		"selected": selected if is_covered else None,
	}


def _reference_options(card, codes, entries, rows, batch_of, cutoff) -> dict[str, list[dict]]:
	"""Rates per batch from the Work Order's Manufacture entries up to the last delivery.

	The main output is referenced by its own production, the recovered items by their consumption.
	"""
	usable = {
		entry.name: entry
		for entry in entries.values()
		if entry.purpose == MANUFACTURE
		and entry.job_card != card.name
		and not (cutoff and posting_datetime(entry) > cutoff)
	}
	origins = {entry.job_card for entry in usable.values() if entry.job_card}
	if origins:
		readable = set(
			frappe.get_list(
				"Job Card",
				filters={"name": ["in", list(origins)], FLAG: 0},
				pluck="name",
				limit_page_length=0,
			)
		)
		usable = {name: e for name, e in usable.items() if not e.job_card or e.job_card in readable}

	groups = {code: {} for code in (card.finished_good, *codes)}
	for row in rows:
		if row.parent not in usable or row.item_code not in groups:
			continue
		if row.item_code == card.finished_good:
			is_reference = row.t_warehouse and not row.s_warehouse and row.is_finished_item
		else:
			is_reference = row.s_warehouse and not row.t_warehouse
		qty, amount = flt(row.transfer_qty), flt(row.basic_amount)
		if is_reference and qty > 0 and amount > 0:
			_add_to_group(groups[row.item_code], batch_of(row), qty, amount)
	for by_batch in groups.values():
		for group in by_batch.values():
			group["rate"] = group["amount"] / group["qty"]
	return {code: sorted(by_batch.values(), key=lambda g: g["key"]) for code, by_batch in groups.items()}


def _choose_reference(options, selected, label) -> tuple[dict | None, str | None]:
	"""The batch with the largest quantity, unless equal batches disagree on the rate."""
	if not options:
		return None, (
			f"منبع معتبر برای نرخ مرجع قلم {label} پیدا نشد؛ برای خروجی اصلی، سند تولید و برای اقلام "
			"بازیافتی، سند مصرف لازم است."
		)
	if selected:
		chosen = next((group for group in options if group["key"] == selected), None)
		return chosen, None if chosen else (
			f"بچ مرجع انتخاب‌شده برای قلم {label} در منابع معتبر فعلی وجود ندارد؛ پیشنهاد را دوباره دریافت کنید."
		)
	largest = max(group["qty"] for group in options)
	leaders = [group for group in options if same_qty(group["qty"], largest)]
	rates = [group["rate"] for group in leaders]
	if max(rates) - min(rates) <= 0.000000001:
		return leaders[0], None
	return None, (
		f"قلم {label} چند بچ با بیشترین مقدار مرجع برابر و نرخ متفاوت دارد؛ بچ مرجع باید صریح انتخاب شود."
	)


def apply_proposal(card, proposal: dict) -> None:
	if (
		card.docstatus == 1
		and not frappe.get_meta("Job Card Secondary Item").get_field(EQUIV_FACTOR_FIELD).allow_on_submit
	):
		frappe.throw("Allow on Submit فیلد ضریب باید فعال باشد؛ از تنظیمات استاندارد استفاده کنید.")
	factors = {row["row_name"]: row["suggested_factor"] for row in proposal["rows"]}
	for row in card.secondary_items:
		if row.name in factors:
			row.set(EQUIV_FACTOR_FIELD, factors[row.name])
	card.save()
