# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Correct the outputs, completed quantities and employees of a submitted Job Card.

Allowed until the card's Manufacture entry is submitted. The planned quantity, the pending quantity and
the raw materials stay as they are. All checks are the Job Card's own methods; they are called one by
one because saving a submitted document does not run ``validate`` or ``on_submit``.
"""

from __future__ import annotations

import math
from contextlib import contextmanager

import frappe
from frappe.core.doctype.server_script.server_script_utils import run_server_script_for_doc_event
from frappe.model.document import Document
from frappe.utils import cstr, escape_html, flt

from erpnext_extensions.manufacturing_extension.common import EDIT_MARKER, is_whole_number_uom, lock
from erpnext_extensions.manufacturing_extension.registry import require
from erpnext_extensions.manufacturing_extension.tools.ledger import add_audit_comment

OUTPUT_TYPES = ("Scrap", "Co-Product", "By-Product", "Additional Finished Good")
PAYLOAD_KEYS = {"modified", "reason", "time_logs", "secondary_items"}
TIME_KEYS = {"row_name", "employee", "completed_qty"}
OUTPUT_KEYS = {"row_name", "item_code", "stock_qty", "secondary_item_type", "bom_secondary_item"}
MAX_OUTPUTS = 500


def fail(message: str) -> None:
	frappe.throw(message, title="امکان اصلاح جاب‌کارد نیست")


@frappe.whitelist()
def load(job_card: str) -> dict:
	check_access(job_card)
	doc = frappe.get_doc("Job Card", job_card)
	doc.check_permission("read")
	blocked = get_blocked_reason(doc)
	return {
		"allowed": not blocked,
		"blocked": blocked,
		"job_card": doc.name,
		"modified": str(doc.modified),
		"for_quantity": doc.for_quantity,
		"pending_qty": doc.pending_qty,
		"total_completed_qty": doc.total_completed_qty,
		"process_loss_qty": doc.process_loss_qty,
		"sub_operations": bool(doc.sub_operations),
		"time_logs": [
			{
				"row_name": row.name,
				"idx": row.idx,
				"employee": row.employee,
				"operation": row.operation,
				"from_time": row.from_time,
				"to_time": row.to_time,
				"completed_qty": row.completed_qty,
			}
			for row in doc.time_logs
		],
		"secondary_items": [
			{
				"row_name": row.name,
				"item_code": row.item_code,
				"stock_qty": row.stock_qty,
				"secondary_item_type": row.secondary_item_type,
				"bom_secondary_item": row.bom_secondary_item,
			}
			for row in doc.secondary_items
		],
		"draft_manufactures": get_draft_manufactures(doc.name),
		"bom_rows": get_bom_rows(doc),
	}


@frappe.whitelist(methods=["POST"])
def apply(job_card: str, payload: str | dict) -> dict:
	check_access(job_card)
	payload = frappe.parse_json(payload)
	time_rows, outputs, reason = read_payload(payload)

	# Same lock order as the Manufacture guard: Work Order, then Job Card.
	work_order = frappe.db.get_value("Job Card", job_card, "work_order")
	lock("Work Order", work_order)
	doc = frappe.get_doc("Job Card", job_card, for_update=True)
	doc.check_permission("write")
	if doc.work_order != work_order:
		fail("ارتباط ورک‌اوردر تغییر کرده است؛ صفحه را دوباره باز کنید.")
	if blocked := get_blocked_reason(doc):
		fail(blocked)
	if cstr(payload.get("modified")) != str(doc.modified):
		fail("جاب‌کارد پس از باز کردن فرم تغییر کرده است؛ فرم اصلاح را دوباره باز کنید.")

	doc.load_doc_before_save()
	before = get_snapshot(doc)
	fixed = get_fixed_values(doc)
	old_quantities = (flt(doc.total_completed_qty), flt(doc.process_loss_qty))

	qty_changed, employee_changes = apply_time_rows(doc, time_rows)
	apply_outputs(doc, outputs)
	recalculate_and_check(doc, bool(qty_changed or employee_changes))
	check_untouched_values(doc, fixed, time_rows)

	# Only this checked request may change the submitted tables; no field is opened for edits.
	doc.flags.ignore_validate_update_after_submit = True
	doc.save()
	if qty_changed or old_quantities != (flt(doc.total_completed_qty), flt(doc.process_loss_qty)):
		doc.validate_later_operations()
		doc.update_work_order()
	doc.validate_job_card_qty()

	add_audit_comment(
		"Job Card", doc.name, get_audit_content(reason, before, get_snapshot(doc)), comment_type="Comment"
	)
	return {
		"applied": True,
		"job_card": doc.name,
		"total_completed_qty": doc.total_completed_qty,
		"process_loss_qty": doc.process_loss_qty,
		"status": doc.status,
		"draft_manufactures": get_draft_manufactures(doc.name),
		"employee_changes": employee_changes,
	}


def check_access(job_card) -> None:
	require("job_card_tools")
	frappe.only_for("System Manager", message=True)
	if not frappe.db.exists("Job Card", job_card):
		fail("جاب‌کارد معتبر انتخاب کنید.")


def get_blocked_reason(doc) -> str:
	if doc.docstatus != 1:
		return "این ابزار فقط برای جاب‌کارد سابمیت‌شده است."
	if doc.is_subcontracted:
		return "جاب‌کارد پیمانکاری وابستگی به رسید پیمانکاری دارد و در این ابزار پشتیبانی نمی‌شود."
	if doc.is_work_order_closed():
		return "ورک‌اوردر بسته یا متوقف شده است."
	for hook in ("override_doctype_class", "extend_doctype_class"):
		if (frappe.get_hooks(hook) or {}).get("Job Card"):
			return "کلاس Job Card سفارشی شده است؛ ابتدا وابستگی‌های کلاس سفارشی باید بررسی شود."

	manufactures = frappe.get_all(
		"Stock Entry",
		filters={"docstatus": 1, "purpose": "Manufacture", "job_card": doc.name},
		pluck="name",
	)
	if doc.work_order:
		# An entry made from the Work Order alone cannot be attributed to a card.
		manufactures += frappe.get_all(
			"Stock Entry",
			filters={
				"docstatus": 1,
				"purpose": "Manufacture",
				"work_order": doc.work_order,
				"job_card": ("is", "not set"),
			},
			pluck="name",
		)
	if manufactures:
		return "سند Manufacture سابمیت‌شده وجود دارد: " + ", ".join(sorted(manufactures))
	return ""


def get_draft_manufactures(job_card) -> list[str]:
	return frappe.get_all(
		"Stock Entry",
		filters={"job_card": job_card, "docstatus": 0, "purpose": "Manufacture"},
		pluck="name",
	)


def get_bom_rows(doc) -> list:
	bom = doc.semi_fg_bom or doc.bom_no
	if not bom:
		return []
	return frappe.get_all(
		"BOM Secondary Item",
		filters={"parent": bom, "parenttype": "BOM"},
		fields=["name", "item_code", "secondary_item_type", "valuation_type"],
		order_by="idx",
	)


def read_payload(payload):
	if not isinstance(payload, dict):
		fail("ساختار اطلاعات اصلاح معتبر نیست.")
	if set(payload) - PAYLOAD_KEYS:
		fail("درخواست شامل فیلد خارج از محدودهٔ اصلاح است.")
	reason = cstr(payload.get("reason")).strip()
	if not 5 <= len(reason) <= 1000:
		fail("علت اصلاح را بین ۵ تا ۱۰۰۰ نویسه بنویسید.")
	time_rows, outputs = payload.get("time_logs"), payload.get("secondary_items")
	if not isinstance(time_rows, list) or not isinstance(outputs, list) or len(outputs) > MAX_OUTPUTS:
		fail("ساختار جدول‌ها معتبر نیست یا تعداد خروجی‌های ثانویه بیش از ۵۰۰ ردیف است.")
	if any(not isinstance(row, dict) or set(row) - TIME_KEYS for row in time_rows):
		fail("فیلدهای ردیف Actual Time معتبر نیست.")
	if any(not isinstance(row, dict) or set(row) - OUTPUT_KEYS for row in outputs):
		fail("فیلدهای ردیف Secondary Items معتبر نیست.")
	return time_rows, outputs, reason


def read_number(value, label: str) -> float:
	try:
		number = float(value)
	except (ValueError, TypeError):
		fail(f"{label}: مقدار عددی معتبر وارد کنید.")
	if not math.isfinite(number) or number < 0:
		fail(f"{label}: عدد باید متناهی و نامنفی باشد.")
	return number


def apply_time_rows(doc, time_rows):
	"""Write the requested quantities and employees; returns (quantity changed, employee changes)."""
	by_name = {row.name: row for row in doc.time_logs}
	if len(time_rows) != len(by_name):
		fail("افزودن یا حذف ردیف Actual Time مجاز نیست؛ فقط کارمند و مقدار تکمیل‌شده قابل اصلاح‌اند.")
	if {value.get("row_name") for value in time_rows} != set(by_name):
		fail("شناسهٔ ردیف Actual Time نامعتبر یا تکراری است.")

	whole_number = is_whole_number_uom(doc.stock_uom)
	qty_changed, employee_changes = False, []
	for value in time_rows:
		row = by_name[value["row_name"]]
		old_employee = cstr(row.employee).strip()
		# a client that leaves the employee out keeps the stored one
		employee = cstr(value.get("employee")).strip() if "employee" in value else old_employee
		value["employee"] = employee
		if employee != old_employee:
			if not employee:
				fail("حذف کارمند ثبت‌شده مجاز نیست؛ کارمند جایگزین را انتخاب کنید.")
			employee_changes.append(
				{"row_name": row.name, "idx": row.idx, "before": old_employee, "after": employee}
			)
			row.employee = employee

		qty = flt(read_number(value.get("completed_qty"), "مقدار تکمیل‌شده"), row.precision("completed_qty"))
		if whole_number and qty != int(qty):
			fail("مقدار تکمیل‌شده برای واحد شمارشی باید عدد صحیح باشد.")
		value["completed_qty"] = qty
		if qty != flt(row.completed_qty):
			qty_changed = True
			row.completed_qty = qty

	check_employees(doc, {change["after"] for change in employee_changes})
	return qty_changed, employee_changes


def check_employees(doc, employees) -> None:
	for employee in sorted(employees):
		company = frappe.db.get_value("Employee", employee, "company")
		if not company:
			fail("کد پرسنلی معتبر نیست: " + escape_html(employee))
		frappe.has_permission("Employee", "read", doc=employee, throw=True)
		if doc.company and company != doc.company:
			fail("کارمند انتخاب‌شده متعلق به شرکت این جاب‌کارد نیست: " + employee)


def get_allowed_types(doc, item_code) -> tuple[str, ...]:
	if item_code == doc.produced_item:
		return ("Scrap", "Additional Finished Good")
	if any(row.item_code == item_code for row in doc.items):
		return ("Scrap",)
	return ("Co-Product", "By-Product")


def apply_outputs(doc, outputs) -> None:
	existing = {row.name: row for row in doc.secondary_items}
	used_rows = [value["row_name"] for value in outputs if value.get("row_name")]
	if len(used_rows) != len(set(used_rows)) or set(used_rows) - set(existing):
		fail("شناسهٔ ردیف خروجی ثانویه نامعتبر یا تکراری است.")

	items = get_items({cstr(value.get("item_code")).strip() for value in outputs})
	bom_rows = get_bom_rows(doc)
	rebuilt, keys = [], set()
	for value in outputs:
		item_code = cstr(value.get("item_code")).strip()
		kind = value.get("secondary_item_type")
		qty = read_number(value.get("stock_qty"), "تعداد خروجی ثانویه")
		item = items.get(item_code)
		if not item or kind not in OUTPUT_TYPES:
			fail("کالا یا نوع خروجی ثانویه معتبر نیست.")
		allowed = get_allowed_types(doc, item_code)
		if kind not in allowed:
			fail(f"نوع مجاز برای کالای {item_code}: {' / '.join(allowed)}")
		if item.disabled or not item.is_stock_item or item.has_variants:
			fail("خروجی ثانویه باید کالای انباری فعال و قابل ثبت باشد: " + item_code)
		if is_whole_number_uom(item.stock_uom) and qty != int(qty):
			fail(f"تعداد کالای {item_code} باید عدد صحیح باشد.")

		old = existing.get(value.get("row_name"))
		bom_row = find_bom_row(value, old, item_code, kind, bom_rows)
		row = old or frappe.new_doc("Job Card Secondary Item")
		qty = flt(qty, row.precision("stock_qty"))
		if qty <= 0:
			fail("تعداد خروجی ثانویه باید بیشتر از صفر باشد؛ ردیف بدون مقدار را حذف کنید.")
		key = bom_row or (item_code, kind)
		if key in keys:
			fail(f"خروجی ثانویه تکراری است: {item_code} / {kind}. مقدارها را در یک ردیف تجمیع کنید.")
		keys.add(key)
		row.update(
			{
				"item_code": item_code,
				"item_name": item.item_name,
				"description": item.description,
				"stock_uom": item.stock_uom,
				"stock_qty": qty,
				"secondary_item_type": kind,
				"bom_secondary_item": bom_row,
			}
		)
		rebuilt.append(row)
	doc.set("secondary_items", rebuilt)


def get_items(item_codes) -> dict:
	if not item_codes:
		return {}
	rows = frappe.get_all(
		"Item",
		filters={"name": ("in", list(item_codes))},
		fields=[
			"name",
			"item_name",
			"description",
			"stock_uom",
			"disabled",
			"is_stock_item",
			"has_variants",
		],
	)
	return {row.name: row for row in rows}


def find_bom_row(value, old, item_code, kind, bom_rows) -> str | None:
	"""BOM row that values this output. Core links a unique match; an ambiguous one must be chosen."""
	reference = cstr(value.get("bom_secondary_item")).strip()
	matches = [row.name for row in bom_rows if (row.item_code, row.secondary_item_type) == (item_code, kind)]
	changed = not old or (old.item_code, old.secondary_item_type) != (item_code, kind)
	if changed and old and reference == cstr(old.bom_secondary_item):
		reference = ""
	if not reference and changed:
		if len(matches) > 1:
			fail(f"برای {item_code} چند مرجع BOM وجود دارد؛ مرجع درست را در ستون BOM انتخاب کنید.")
		reference = matches[0] if matches else ""
	if reference and reference not in matches:
		fail("مرجع BOM با کالا و نوع خروجی همخوان نیست: " + item_code)
	return reference or None


@contextmanager
def own_submission_excluded(doc):
	"""Core adds a card's completed qty to that of the submitted cards, which here already hold this one."""
	doc.get_current_operation_data = lambda: frappe.get_all(
		"Job Card",
		fields=[
			{"SUM": "total_time_in_mins", "as": "time_in_mins"},
			{"SUM": "total_completed_qty", "as": "completed_qty"},
			{"SUM": "process_loss_qty", "as": "process_loss_qty"},
			{"SUM": "pending_qty", "as": "pending_qty"},
		],
		filters={
			"docstatus": 1,
			"work_order": doc.work_order,
			"operation_id": doc.operation_id,
			"is_corrective_job_card": 0,
			"name": ("!=", doc.name),
		},
	)
	try:
		yield
	finally:
		del doc.get_current_operation_data


def run_validate_hooks(doc) -> None:
	"""Validate hooks and scripts of the site, without the controller's own ``validate``."""

	def validate(self):
		return None

	Document.hook(validate)(doc)
	run_server_script_for_doc_event(doc, "validate")


def recalculate_and_check(doc, work_changed: bool) -> None:
	doc.run_method("before_validate")
	doc.validate_time_logs()
	doc.validate_on_hold()
	doc.set_operation_id()
	doc.set_operation_row_id()
	doc.set_sub_operations()
	doc.link_secondary_items_to_bom()
	if doc.sub_operations:
		if work_changed:
			# Core keeps the old qty of a sub operation whose new total is zero.
			for row in doc.sub_operations:
				row.completed_qty = 0
			doc.update_sub_operation_status()
		doc.set_total_completed_qty_from_sub_operations()
	doc.validate_work_order()
	doc.set_employees()
	run_validate_hooks(doc)

	# Core books a loss only when the card already has some output or loss, so start from the remainder.
	doc.process_loss_qty = max(flt(doc.for_quantity) - flt(doc.pending_qty) - flt(doc.total_completed_qty), 0)
	doc.run_method("before_save")
	if flt(doc.total_completed_qty) < flt(doc.manufactured_qty):
		fail("مقدار تکمیل‌شده نمی‌تواند از مقدار تولید ثبت‌شده کمتر باشد؛ ابتدا مغایرت تولید را بررسی کنید.")

	with own_submission_excluded(doc):
		doc.validate_pending_qty()
		doc.validate_sequence_id()
		doc.validate_input_from_previous_operations()
	doc.validate_semi_finished_goods()
	doc.validate_inspection()
	doc.validate_transfer_qty()
	doc.validate_job_card()
	doc.set_status()


def get_fixed_values(doc) -> str:
	return frappe.as_json(
		[
			doc.work_order,
			doc.operation_id,
			flt(doc.for_quantity),
			flt(doc.pending_qty),
			[row.as_dict() for row in doc.items],
		]
	)


def check_untouched_values(doc, fixed, time_rows) -> None:
	"""Hooks, site scripts and core's loss adjustment may not change more than was asked for."""
	by_name = {row.name: row for row in doc.time_logs}
	for value in time_rows:
		row = by_name[value["row_name"]]
		if cstr(row.employee).strip() != value["employee"]:
			fail("یکی از اسکریپت‌های فعال کارمند Actual Time را تغییر داده است؛ اصلاح متوقف شد.")
		if flt(row.completed_qty, row.precision("completed_qty")) != value["completed_qty"]:
			fail("یکی از اسکریپت‌های فعال مقدار Actual Time را تغییر داده است؛ اصلاح متوقف شد.")
	if get_fixed_values(doc) != fixed:
		fail(
			"کنترل‌های سیستم یا یکی از اسکریپت‌های فعال مقدار برنامه، اطلاعات ثابت یا مواد اولیه را "
			"تغییر داده است؛ اصلاح متوقف شد."
		)


def get_snapshot(doc) -> dict:
	fields = ("total_completed_qty", "process_loss_qty", "pending_qty", "status")
	tables = ("time_logs", "secondary_items", "sub_operations")
	return {
		**{field: doc.get(field) for field in fields},
		**{table: [row.as_dict() for row in doc.get(table)] for table in tables},
	}


def get_audit_content(reason, before, after) -> str:
	def block(title, snapshot):
		return (
			f"<details><summary>{title}</summary><pre>{escape_html(frappe.as_json(snapshot))}</pre></details>"
		)

	return (
		f"{EDIT_MARKER}<br><div dir='rtl'>اصلاح کنترل‌شدهٔ جاب‌کارد توسط {escape_html(frappe.session.user)}"
		f"<br>علت: {escape_html(reason)}</div>" + block("قبل از اصلاح", before) + block("پس از اصلاح", after)
	)
