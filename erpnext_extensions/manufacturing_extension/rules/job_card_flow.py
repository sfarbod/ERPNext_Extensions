# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Stock Entry, Job Card and Batch rules that ERPNext 16.64 does not cover.

Checks ERPNext now does itself are left to it: registered alternatives, returned quantity, excess
transfer, transferred and consumed quantity on the Job Card, and the finished quantity.
"""

from __future__ import annotations

from collections import defaultdict
from math import ceil

import frappe
from frappe.query_builder.functions import Sum
from frappe.utils import add_to_date, cint, cstr, escape_html, flt, get_datetime

from erpnext_extensions.manufacturing_extension.common import (
	EDIT_MARKER_PREFIX,
	TOLERANCE,
	TRANSFER,
	is_linked_corrective,
	is_whole_number_uom,
	job_card_header,
	lock,
	posting_datetime,
	throw_rtl,
)
from erpnext_extensions.stock_extensions.job_card_alternative_transfer.attribution import (
	get_attributed_transferred_qty_by_item,
)

CANCELLED_STATES = ("Cancelled", "Canceled", "کنسل شده", "لغو شده")


def _normal_card(doc):
	"""The entry's Job Card, unless the corrective or disassembly flow owns it."""
	card = job_card_header(doc)
	return None if not card or is_linked_corrective(card) else card


# --- Stock Entry: before_validate -------------------------------------------------------------


def link_transfer_rows(doc) -> None:
	"""Point each transferred row at the Job Card row of the same item, adding one for a substitute."""
	if doc.purpose != TRANSFER or cint(doc.is_return) or not doc.job_card:
		return
	rows = [row for row in doc.items if row.item_code and row.t_warehouse]
	card = _normal_card(doc)
	if not rows or not card:
		return

	names = _job_card_rows(card.name)
	missing = {row.item_code: row for row in reversed(rows) if row.item_code not in names}
	if missing:
		_add_substitutes(card, missing)
		names = _job_card_rows(card.name)

	for row in rows:
		# keep a valid link: an item can stand on more than one Job Card row
		if row.job_card_item not in names.get(row.item_code, ()):
			row.job_card_item = names[row.item_code][0]


def _job_card_rows(job_card: str) -> dict[str, list[str]]:
	names = defaultdict(list)
	for row in frappe.get_all(
		"Job Card Item",
		filters={"parent": job_card, "parenttype": "Job Card"},
		fields=["name", "item_code"],
		order_by="idx",
	):
		names[row.item_code].append(row.name)
	return names


def _add_substitutes(card, missing: dict) -> None:
	if card.docstatus != 0:
		frappe.throw(
			f"Job Card {card.name} is already submitted, so the substituted item(s) {', '.join(missing)} "
			"cannot be added to its material table. Cancel the Job Card, or send only the items it "
			"already lists."
		)
	job_card = frappe.get_doc("Job Card", card.name)
	planned = {row.item_code: row for row in job_card.items}
	for row in reversed(missing.values()):
		original = planned.get(row.original_item)
		job_card.append(
			"items",
			{
				"item_code": row.item_code,
				"item_name": row.item_name,
				"description": row.description,
				"source_warehouse": row.s_warehouse,
				"uom": row.uom,
				"stock_uom": row.stock_uom,
				# the plan stays on the original item; this row records what was sent
				"required_qty": 0,
				"allow_alternative_item": original.allow_alternative_item if original else 0,
				"item_group": original.item_group if original else None,
			},
		)
	job_card.flags.ignore_permissions = True
	job_card.save()


def set_transfer_header(doc) -> None:
	"""Finished Good Quantity of a transfer that was saved without one.

	ERPNext adds it up as the card's transferred quantity, and a card where that is 0 cannot be saved or
	submitted although its materials were moved. The form fills it; other ways to make the entry may not.
	"""
	if doc.purpose != TRANSFER or cint(doc.is_return) or not doc.job_card or flt(doc.fg_completed_qty):
		return
	if not _normal_card(doc):
		return
	card = frappe.get_doc("Job Card", doc.job_card)
	moved = defaultdict(float, get_attributed_transferred_qty_by_item(card.name))
	for row in doc.items:
		moved[row.original_item or row.item_code] += flt(row.qty) * flt(row.conversion_factor or 1)
	doc.fg_completed_qty = _uncounted_units(card, moved)


def _uncounted_units(card, moved: dict[str, float]) -> float:
	"""Units the moved materials cover beyond the card's transferred quantity."""
	required = defaultdict(float)
	for row in card.items:
		required[row.item_code] += max(flt(row.required_qty), 0.0)
	covers = [flt(card.for_quantity) * moved.get(item, 0.0) / qty for item, qty in required.items() if qty]
	if not covers:
		return 0.0
	units = min(min(covers), flt(card.for_quantity)) - flt(card.transferred_qty)
	return max(flt(units, frappe.get_precision("Stock Entry", "fg_completed_qty")), 0.0)


def copy_dimensions_from_transfers(doc) -> None:
	"""Fill an empty department or cost center from the transfers that fed the Job Card."""
	if doc.purpose != "Manufacture" or not doc.job_card or not _normal_card(doc):
		return
	fields = [f for f in ("department", "cost_center") if frappe.get_meta("Stock Entry Detail").has_field(f)]
	fields = [f for f in fields if any(not row.get(f) for row in doc.items)]
	if not fields:
		return

	detail, entry = frappe.qb.DocType("Stock Entry Detail"), frappe.qb.DocType("Stock Entry")
	sources = (
		frappe.qb.from_(detail)
		.join(entry)
		.on(entry.name == detail.parent)
		.select(detail.job_card_item, *(detail[f] for f in fields))
		.where((entry.docstatus == 1) & (entry.job_card == doc.job_card) & (entry.purpose == TRANSFER))
		.orderby(entry.creation)
		.orderby(detail.idx)
	).run(as_dict=True)

	for fieldname in fields:
		by_row, fallback = {}, None
		for source in sources:
			if value := source[fieldname]:
				fallback = fallback or value
				by_row.setdefault(source.job_card_item, value)
		for row in doc.items:
			if fallback and not row.get(fieldname):
				row.set(fieldname, by_row.get(row.job_card_item) or fallback)


def follow_transfer_posting(doc) -> None:
	"""Post a Manufacture after the last transfer of its Job Card.

	``iran_accounting.stock_posting_order`` already does this within a day and runs first. This covers
	what it leaves: a transfer on a later date.
	"""
	if doc.purpose != "Manufacture" or not doc.job_card or doc.flags.get("jc_manufacture_repair"):
		return
	filters = {"docstatus": 1, "job_card": doc.job_card, "purpose": TRANSFER, "is_return": 0}
	fields = ["name", "posting_date", "posting_time"]
	has_state = frappe.get_meta("Stock Entry").has_field("workflow_state")
	transfers = frappe.get_all(
		"Stock Entry",
		filters=filters,
		fields=[*fields, "workflow_state"] if has_state else fields,
		order_by="posting_date desc, posting_time desc, creation desc",
	)
	last = next((row for row in transfers if row.get("workflow_state") not in CANCELLED_STATES), None)
	if not last or posting_datetime(doc) > posting_datetime(last):
		return

	moved = get_datetime(add_to_date(posting_datetime(last), seconds=1)).replace(microsecond=0)
	doc.set_posting_time = 1
	doc.posting_date = str(moved.date())
	doc.posting_time = str(moved.time())
	note = f"Posting moved to {moved} to follow material transfer {last.name}."
	doc.remarks = f"{doc.remarks} | {note}" if doc.remarks else note


def batch_product_rejects(doc) -> None:
	"""Give rejects of the finished good its item and the batch the user picked for it."""
	if doc.purpose != "Manufacture" or not doc.job_card or not _normal_card(doc):
		return
	finished = [row for row in doc.items if row.is_finished_item and row.t_warehouse]
	outputs = [r for r in doc.items if r.t_warehouse and not r.s_warehouse and not r.is_finished_item]
	if not finished or not outputs:
		return
	finished = finished[-1]

	main_item = {}
	if frappe.get_meta("Item").has_field("custom_main_item_code"):
		main_item = dict(
			frappe.get_all(
				"Item",
				filters={"name": ["in", list({row.item_code for row in outputs})]},
				fields=["name", "custom_main_item_code"],
				as_list=True,
			)
		)
	for row in outputs:
		main = main_item.get(row.item_code)
		if row.secondary_item_type != "Scrap" and not main:
			continue
		row.secondary_item_type = "Scrap"
		if finished.item_code not in (row.item_code, main):
			continue  # a component reject keeps its own item, UOM and batch
		if row.item_code != finished.item_code:
			for fieldname in (
				"item_code",
				"item_name",
				"description",
				"uom",
				"stock_uom",
				"conversion_factor",
			):
				row.set(fieldname, finished.get(fieldname))
			row.transfer_qty = flt(row.qty) * flt(finished.conversion_factor or 1)
		if finished.batch_no:
			row.use_serial_batch_fields = 1
			row.batch_no = finished.batch_no
			row.serial_and_batch_bundle = None


# --- Stock Entry: validate --------------------------------------------------------------------


def require_manufacturing_reference(doc) -> None:
	if doc.purpose in ("Manufacture", TRANSFER) and not doc.work_order and not doc.job_card:
		frappe.throw(
			f"ثبت سند از نوع {doc.purpose} بدون مرجع تولید مجاز نیست. "
			"لطفاً سند را از طریق دستور تولید (Work Order) یا کارت عملیات (Job Card) ایجاد کنید.",
			title="مرجع تولید الزامی است",
		)


def restrict_repack(doc) -> None:
	if doc.purpose == "Repack" and "System Manager" not in frappe.get_roles():
		frappe.throw(
			"فقط Administrator یا کاربران دارای نقش System Manager مجاز به ثبت سند Repack هستند.",
			frappe.PermissionError,
		)


# --- Stock Entry: before_submit ---------------------------------------------------------------


def reject_outdated_draft(doc) -> None:
	"""Refuse a Manufacture drafted before the Job Card's quantities were last corrected."""
	if doc.purpose != "Manufacture":
		return
	card = job_card_header(doc)
	work_order = doc.work_order or (card and card.work_order)
	# same order as the quantity editor, so the two wait for each other
	lock("Work Order", work_order)
	lock("Job Card", doc.job_card)
	cards = [doc.job_card] if doc.job_card else []
	if not cards and work_order:
		cards = frappe.get_all("Job Card", filters={"work_order": work_order}, pluck="name")
	if not cards:
		return
	corrected = frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": "Job Card",
			"reference_name": ["in", cards],
			"comment_type": "Comment",
			"content": ["like", f"{EDIT_MARKER_PREFIX}%"],
		},
		order_by="creation desc",
		limit=1,
		pluck="creation",
	)
	if corrected and (not doc.creation or get_datetime(doc.creation) <= get_datetime(corrected[0])):
		frappe.throw(
			"این پیش‌نویس تولید قبل از آخرین اصلاح جاب‌کارد ساخته شده است. "
			"آن را حذف کنید و سند Manufacture را از جاب‌کارد/ورک‌اوردر دوباره بسازید "
			"تا مقدار تولید، خروجی‌های ثانویه و ارزش‌گذاری از اطلاعات جدید محاسبه شوند.",
			title="پیش‌نویس تولید قدیمی است",
		)


def validate_integrity(doc) -> None:
	"""Work Order, Job Card and rows must agree, and a Manufacture must use up what was transferred."""
	if doc.purpose not in (TRANSFER, "Manufacture") or not doc.job_card:
		return
	card = job_card_header(doc)
	materials = {
		row.name: row
		for row in frappe.get_all(
			"Job Card Item",
			filters={"parent": card.name, "parenttype": "Job Card"},
			fields=[
				"name",
				"item_code",
				"stock_uom",
				"required_qty",
				"transferred_qty",
				"consumed_qty",
				"allow_alternative_item",
			],
			order_by="idx",
		)
	}
	issued = _issued_rows(doc) if cint(doc.is_return) else None
	problems = [
		*_header_problems(doc, card),
		*_row_problems(doc, card, materials, issued),
		*_batch_problems(doc, card, issued),
	]
	if doc.purpose == "Manufacture":
		problems += _manufacture_problems(doc, card, materials)
	if problems:
		frappe.throw(
			"<ul>" + "".join(f"<li>{escape_html(problem)}</li>" for problem in problems) + "</ul>",
			title="Manufacturing integrity check failed",
		)


def _issued_rows(doc) -> list:
	entry, detail = frappe.qb.DocType("Stock Entry"), frappe.qb.DocType("Stock Entry Detail")
	return (
		frappe.qb.from_(detail)
		.join(entry)
		.on(entry.name == detail.parent)
		.select(detail.job_card_item, detail.item_code, detail.batch_no, detail.serial_and_batch_bundle)
		.where(
			(entry.docstatus == 1)
			& (entry.job_card == doc.job_card)
			& (entry.purpose == TRANSFER)
			& (entry.is_return == 0)
		)
	).run(as_dict=True)


def _header_problems(doc, card):
	if card.work_order and doc.work_order != card.work_order:
		yield (
			f"Work Order mismatch: this entry says {doc.work_order or '(empty)'} but Job Card {card.name} "
			f"belongs to {card.work_order}."
		)


def _row_problems(doc, card, materials, issued):
	# a return repeats the issued row, so an issued substitute is a fact and not a new choice
	issued = {(row.job_card_item, row.item_code) for row in issued or ()}
	for row in doc.items:
		if not row.item_code or row.is_finished_item or (row.t_warehouse and not row.s_warehouse):
			continue
		if not row.job_card_item:
			yield (
				f"Row {row.idx} ({row.item_code}) has no Job Card Item. Every consumed or transferred "
				"line must name the Job Card row it belongs to."
			)
			continue
		material = materials.get(row.job_card_item)
		if not material:
			yield (
				f"Row {row.idx} ({row.item_code}) points at Job Card Item {row.job_card_item}, which does "
				f"not belong to Job Card {card.name}."
			)
			continue
		if (row.job_card_item, row.item_code) in issued:
			continue
		if material.item_code != row.item_code:
			yield (
				f"Row {row.idx}: item {row.item_code} is attached to a Job Card row for "
				f"{material.item_code}. A line must point at the Job Card row with the same item."
			)
		if row.original_item and row.original_item != row.item_code:
			# ERPNext checks the Work Order and Item flags, not the one on the planned row
			planned = [
				m for m in materials.values() if m.item_code == row.original_item and flt(m.required_qty) > 0
			]
			if planned and not planned[-1].allow_alternative_item:
				yield (
					f"Row {row.idx}: substitution of {row.original_item} is not permitted on Job Card "
					f"{card.name} (Allow Alternative Item is off for that material)."
				)


def _batch_problems(doc, card, issued):
	if issued is None or not any(row.batch_no for row in doc.items):
		return
	sent = {(row.item_code, row.batch_no) for row in issued if row.batch_no}
	bundles = [row.serial_and_batch_bundle for row in issued if row.serial_and_batch_bundle]
	if bundles:
		item_of = {row.serial_and_batch_bundle: row.item_code for row in issued}
		for entry in frappe.get_all(
			"Serial and Batch Entry",
			filters={"parent": ["in", bundles], "batch_no": ["is", "set"]},
			fields=["parent", "batch_no"],
		):
			sent.add((item_of[entry.parent], entry.batch_no))
	for row in doc.items:
		if row.batch_no and (row.item_code, row.batch_no) not in sent:
			yield (
				f"Row {row.idx}: batch {row.batch_no} of {row.item_code} was never sent to Job Card "
				f"{card.name}, so it cannot be returned from it."
			)


def _manufacture_problems(doc, card, materials):
	if cint(card.is_corrective_job_card) and not is_linked_corrective(card):
		yield "Corrective Manufacture requires a linked semi-finished Job Card."

	consumed = defaultdict(float)
	for row in doc.items:
		if row.s_warehouse and not row.t_warehouse and row.job_card_item:
			consumed[row.job_card_item] += flt(row.transfer_qty) or flt(row.qty) * flt(
				row.conversion_factor or 1
			)
	left_over = []
	for name, material in materials.items():
		transferred = flt(material.transferred_qty)
		if consumed[name] - transferred > TOLERANCE:
			yield (
				f"Consuming {flt(consumed[name], 6)} of {material.item_code} but only {flt(transferred, 6)} "
				f"is transferred and unreturned on Job Card {card.name}."
			)
		left = transferred - flt(material.consumed_qty) - consumed[name]
		if left > TOLERANCE:
			left_over.append(f"{material.item_code} ({flt(left, 6)} {material.stock_uom or ''})")

	others = frappe.get_all(
		"Stock Entry",
		filters={
			"docstatus": 1,
			"job_card": card.name,
			"purpose": "Manufacture",
			"name": ["!=", doc.name],
		},
		pluck="name",
	)
	if others:
		yield (
			f"Job Card {card.name} already has a submitted Manufacture ({', '.join(others)}). "
			"A second one is not allowed."
		)
	if left_over:
		yield (
			f"Job Card {card.name} would close with material still standing in WIP: {', '.join(left_over)}. "
			"Consume it on this Manufacture. Surplus goes back with Create > Return Components before the "
			"Job Card is submitted, or once the Work Order is Completed or Closed."
		)


def block_zero_rate(doc) -> None:
	if doc.purpose not in ("Material Transfer", TRANSFER, "Manufacture"):
		return
	rows = [
		f"Row {row.idx} - Item {escape_html(cstr(row.item_code))}"
		for row in doc.items
		if row.secondary_item_type != "Scrap" and flt(row.basic_rate) <= 0
	]
	if rows:
		frappe.throw(
			"Submit blocked.<br><br>The following items have a zero Basic Rate:<br>"
			+ "<br>".join(rows)
			+ "<br><br>Zero rate is not allowed for Material Transfer, Material Transfer for Manufacture, "
			"or Manufacture Stock Entries, except Scrap items.",
			title="Zero Rate Not Allowed",
		)


# --- Stock Entry: on_submit, before_cancel, on_cancel -----------------------------------------


def update_material_balance(doc) -> None:
	"""Show issued, returned and still-in-WIP quantities on the Job Card rows."""
	if doc.purpose not in (TRANSFER, "Manufacture") or not doc.job_card or not _normal_card(doc):
		return
	write_material_balance(doc.job_card)


def write_material_balance(job_card: str) -> None:
	if not frappe.get_meta("Job Card Item").has_field("custom_returnable_qty"):
		return
	entry, detail = frappe.qb.DocType("Stock Entry"), frappe.qb.DocType("Stock Entry Detail")
	moved = defaultdict(lambda: [0.0, 0.0])
	for name, is_return, qty in (
		frappe.qb.from_(detail)
		.join(entry)
		.on(entry.name == detail.parent)
		.select(detail.job_card_item, entry.is_return, Sum(detail.transfer_qty))
		.where(
			(entry.docstatus == 1)
			& (entry.purpose == TRANSFER)
			& (entry.job_card == job_card)
			& (detail.job_card_item.isnotnull())
		)
		.groupby(detail.job_card_item, entry.is_return)
	).run():
		moved[name][cint(is_return)] += flt(qty)

	fields = ("custom_issued_qty", "custom_returned_qty", "custom_returnable_qty")
	for row in frappe.get_all(
		"Job Card Item",
		filters={"parent": job_card, "parenttype": "Job Card"},
		fields=["name", "consumed_qty", *fields],
	):
		issued, returned = moved[row.name]
		values = dict(zip(fields, (issued, returned, issued - returned - flt(row.consumed_qty)), strict=True))
		if any(abs(flt(row[f]) - value) > TOLERANCE for f, value in values.items()):
			frappe.db.set_value("Job Card Item", row.name, values, update_modified=False)


def guard_transfer_cancel(doc) -> None:
	"""Name the Manufacture to cancel first. A return can always be cancelled: it adds material to WIP."""
	if doc.purpose != TRANSFER or not doc.job_card or cint(doc.is_return):
		return
	dependents = frappe.get_all(
		"Stock Entry",
		filters={"docstatus": 1, "job_card": doc.job_card, "purpose": "Manufacture"},
		order_by="creation",
		pluck="name",
	)
	if dependents:
		frappe.throw(
			"This material transfer cannot be cancelled while the following submitted document(s) for Job "
			f"Card {doc.job_card} still depend on it: {', '.join(dependents)}. Cancel the downstream "
			"document first."
		)


# --- Job Card ---------------------------------------------------------------------------------


def copy_alternative_flag(doc) -> None:
	"""ERPNext does not carry Allow Alternative Item from the Work Order row to the Job Card row."""
	if not doc.work_order or not doc.items or is_linked_corrective(doc):
		return
	allowed = dict(
		frappe.get_all(
			"Work Order Item",
			filters={"parent": doc.work_order, "parenttype": "Work Order"},
			fields=["item_code", "allow_alternative_item"],
			order_by="idx",
			as_list=True,
		)
	)
	for row in doc.items:
		if row.item_code in allowed:
			row.allow_alternative_item = allowed[row.item_code]


def restore_header_qty(doc) -> None:
	"""Count transfers that were submitted without a Finished Good Quantity (see ``set_transfer_header``)."""
	if (
		doc.docstatus == 2
		or doc.is_new()
		or not doc.track_semi_finished_goods
		or is_linked_corrective(doc)
		or not doc.items
		or flt(frappe.db.get_value("Job Card", doc.name, "transferred_qty"))
	):
		return
	entries = frappe.get_all(
		"Stock Entry",
		filters={"job_card": doc.name, "docstatus": 1, "purpose": TRANSFER},
		fields=["name", "is_return", "fg_completed_qty"],
		order_by="creation desc",
	)
	# a card whose entries carry quantities that cancel out was returned on purpose
	if not entries or any(flt(row.fg_completed_qty) for row in entries):
		return
	doc.transferred_qty = 0
	units = _uncounted_units(doc, get_attributed_transferred_qty_by_item(doc.name))
	last_transfer = next((row.name for row in entries if not cint(row.is_return)), None)
	if not units or not last_transfer:
		return
	frappe.db.set_value("Stock Entry", last_transfer, "fg_completed_qty", units, update_modified=False)
	doc.transferred_qty = units
	doc.add_comment("Info", f"Finished quantity {flt(units, 6)} set on earlier transfer {last_transfer}")


def _costed_outputs(doc) -> list:
	"""Co- and by-products that take a share of the cost; one valued by its BOM row does not."""
	from erpnext_extensions.iran_accounting.scrap_costing import STAGE_SECONDARY_TYPES

	outputs = [
		row
		for row in doc.secondary_items
		if row.secondary_item_type in STAGE_SECONDARY_TYPES and row.item_code != doc.finished_good
	]
	bom_rows = {row.bom_secondary_item for row in outputs if row.get("bom_secondary_item")}
	if bom_rows:
		valued = set(
			frappe.get_all(
				"BOM Secondary Item",
				filters={"name": ["in", list(bom_rows)], "valuation_type": ["is", "set"]},
				pluck="name",
			)
		)
		outputs = [row for row in outputs if row.get("bom_secondary_item") not in valued]
	return outputs


def _share_a_unit(finished_good, rows) -> bool:
	from erpnext_extensions.iran_accounting.manufacture_stage_costing import resolve_common_uom

	finished = frappe._dict(item_code=finished_good, is_finished_item=1)
	return bool(
		resolve_common_uom(
			[finished, *(frappe._dict(item_code=row.item_code, stock_uom=row.stock_uom) for row in rows)]
		)
	)


def drop_entered_factors(doc) -> None:
	"""Job Card, before_validate: where the items convert, the conversion alone sets the cost shares.

	The factor multiplies the conversion, so entering the same number again counts it twice. Only
	disassembly cards work with factors, which they calculate themselves.
	"""
	from erpnext_extensions.iran_accounting.manufacture_stage_costing import EQUIV_FACTOR_FIELD

	if doc.docstatus == 2 or doc.get("custom_disassembly_job_card") or not doc.finished_good:
		return
	entered = [row for row in doc.secondary_items if flt(row.get(EQUIV_FACTOR_FIELD))]
	if entered and _share_a_unit(doc.finished_good, _costed_outputs(doc)):
		for row in entered:
			row.set(EQUIV_FACTOR_FIELD, 0)


def share_cost_by_conversion(doc) -> None:
	"""Stock Entry, before_validate: the same for the Manufacture of a card submitted with a factor."""
	from erpnext_extensions.iran_accounting.manufacture_stage_costing import EQUIV_FACTOR_FIELD
	from erpnext_extensions.iran_accounting.scrap_costing import STAGE_SECONDARY_TYPES

	if doc.purpose != "Manufacture" or doc.docstatus == 2:
		return
	card = job_card_header(doc)
	if not card or card.custom_disassembly_job_card or not card.finished_good:
		return
	outputs = [
		row
		for row in doc.items
		if row.t_warehouse and not row.s_warehouse and row.secondary_item_type in STAGE_SECONDARY_TYPES
	]
	if not outputs or not _share_a_unit(card.finished_good, outputs):
		return
	for row in outputs:
		in_bom = row.bom_secondary_item and frappe.db.get_value(
			"BOM Secondary Item", row.bom_secondary_item, EQUIV_FACTOR_FIELD
		)
		row.set(EQUIV_FACTOR_FIELD, flt(in_bom) or 1)


def warn_missing_conversion(doc) -> None:
	"""before_submit: name the items whose conversion the Manufacture will need.

	It belongs on the Item and is entered once, so whoever reports production is not stopped by it.
	"""
	from erpnext_extensions.iran_accounting.manufacture_stage_costing import EQUIV_FACTOR_FIELD
	from erpnext_extensions.iran_accounting.rounding import is_irr_company

	if doc.get("custom_disassembly_job_card") or not doc.finished_good or not is_irr_company(doc.company):
		return
	outputs = _costed_outputs(doc)
	if not outputs or _share_a_unit(doc.finished_good, outputs):
		return
	missing = [row for row in outputs if flt(row.get(EQUIV_FACTOR_FIELD)) <= 0]
	if not missing:
		return
	unit = escape_html(cstr(frappe.get_cached_value("Item", doc.finished_good, "stock_uom")))
	lines = "".join(
		f"<li>{escape_html(row.item_code)} ({escape_html(cstr(row.stock_uom))})</li>" for row in missing
	)
	frappe.msgprint(
		f"These items have no conversion to {unit}, the unit of {escape_html(doc.finished_good)}. The "
		f"Manufacture entry cannot be made until it is added:<ul>{lines}</ul>"
		f"Ask whoever maintains Items to add {unit} once in the item's UOM table, with how many {unit} one "
		"unit of the item fills (1 ml into 1.2 ml syringes: 0.833333). Nothing has to be entered on the "
		"Job Card.",
		title="Unit conversion missing on the Item",
		indicator="orange",
	)


def round_required_qty(doc) -> None:
	"""Round up materials counted in whole units.

	ERPNext gives a card the running total less what the other cards hold, so rounding the remainder
	up rounds the running total: split cards never add up to more than the Work Order.
	"""
	if doc.docstatus != 0:
		return
	for row in doc.items:
		qty = flt(row.required_qty, 6)
		if qty > 0 and qty != int(qty) and is_whole_number_uom(row.uom or row.stock_uom):
			row.required_qty = ceil(qty)


SECONDARY_LABELS = {
	"Scrap": "ضایعات",
	"Co-Product": "محصول مشترک",
	"By-Product": "محصول جانبی",
	"Additional Finished Good": "محصول نهایی اضافی",
}
SECONDARY_TITLE = "امکان ذخیره جاب‌کارد نیست"


def validate_secondary_types(doc) -> None:
	"""Allow only the secondary item types that fit the item's role on this Job Card."""
	if not doc.secondary_items:
		return
	finished_good = doc.finished_good or doc.production_item
	if not finished_good:
		throw_rtl(
			"<p>محصول مربوط به این جاب‌کارد مشخص نیست؛ بنابراین امکان بررسی خروجی‌ها وجود ندارد.</p>"
			"<p>از مسئول تولید بخواهید اطلاعات محصول همین مرحله را در جاب‌کارد بررسی و تکمیل کند؛ "
			"سپس دوباره ذخیره کنید.</p>",
			SECONDARY_TITLE,
		)
	materials = {row.item_code for row in doc.items if row.item_code}
	table = f"خروجی‌های ثانویه ({_ltr('Secondary Items')})"
	for row in doc.secondary_items:
		if not row.item_code:
			throw_rtl(
				f"<p>در ردیف {row.idx} جدول {table}، کالا انتخاب نشده است.</p>"
				"<p>در همان ردیف، ابتدا کد کالا را انتخاب کنید. اگر ردیف را اشتباهی اضافه کرده‌اید، آن را "
				"حذف کنید؛ سپس دوباره ذخیره کنید.</p>",
				SECONDARY_TITLE,
			)
		allowed, reason, guidance = _secondary_rule(row.item_code, finished_good, materials)
		if row.secondary_item_type not in allowed:
			_throw_secondary_type(row, table, finished_good, allowed, reason, guidance)


def _ltr(text) -> str:
	return f"\u2066{escape_html(cstr(text))}\u2069"


def _secondary_rule(item_code, finished_good, materials):
	if item_code == finished_good:
		return (
			("Scrap", "Additional Finished Good"),
			"این کالا محصول همین جاب‌کارد است.",
			"برای ضایعات این محصول، «ضایعات» و برای تولید سالمِ اضافی از همین محصول، «محصول نهایی اضافی» "
			"را انتخاب کنید.",
		)
	if item_code in materials:
		return (
			("Scrap",),
			"این کالا در جدول مواد اولیه همین جاب‌کارد وجود دارد؛ در خروجی‌های ثانویه فقط با نوع «ضایعات» "
			"مجاز است.",
			"اگر این مقدار واقعاً ضایعات ماده اولیه است، نوع را روی «ضایعات» بگذارید. اگر کالا یا محل ثبت "
			"آن اشتباه است، ابتدا همان مورد را اصلاح کنید.",
		)
	return (
		("Co-Product", "By-Product"),
		"این کد نه محصول همین جاب‌کارد است و نه در جدول مواد اولیه آن وجود دارد.",
		"برای این خروجی، نوع «محصول مشترک» یا «محصول جانبی» را مطابق ماهیت واقعی آن انتخاب کنید. اگر کد "
		"کالا اشتباه است، ابتدا کد درست را انتخاب کنید.",
	)


def _throw_secondary_type(row, table, finished_good, allowed, reason, guidance) -> None:
	selected = row.secondary_item_type
	if selected == "Additional Finished Good":
		reason = (
			"نوع «محصول نهایی اضافی» فقط برای کد محصول همین جاب‌کارد مجاز است: "
			f"{_ltr(finished_good)}. کد این ردیف با آن یکسان نیست."
		)
	item = _ltr(row.item_code)
	if row.item_name:
		item = f"\u2068{escape_html(row.item_name)}\u2069 — کد: {item}"
	current = (
		f"{SECONDARY_LABELS.get(selected, 'نوع نامعتبر')} ({_ltr(selected)})" if selected else "انتخاب نشده"
	)
	choices = " یا ".join(f"{SECONDARY_LABELS[kind]} ({_ltr(kind)})" for kind in allowed)
	throw_rtl(
		f"<p>نوع انتخاب‌شده در ردیف {row.idx} جدول {table} مجاز نیست.</p>"
		f"<p>کالا: {item}</p><p>نوع فعلی: {current}</p><p>{reason}</p><p>نوع‌های مجاز: {choices}</p>"
		f"<p>{guidance}</p><p>در همان ردیف، فیلد «نوع ({_ltr('Type')})» یا کد کالا را اصلاح کنید و دوباره "
		"ذخیره را بزنید.</p>",
		SECONDARY_TITLE,
	)


# --- Batch ------------------------------------------------------------------------------------


def set_batch_reference_type(doc) -> None:
	"""A batch made for a Work Order must say so, or the Work Order's batch lists miss it."""
	if (
		doc.reference_name
		and doc.reference_doctype != "Work Order"
		and frappe.db.exists("Work Order", doc.reference_name)
	):
		doc.reference_doctype = "Work Order"
