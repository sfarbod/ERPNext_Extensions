# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Rebuild a Job Card's material quantities from its submitted Stock Entries.

``preview`` lists what would change and what prevents it; ``apply`` repeats the same reading under row
locks and writes only if nothing changed since the preview. Supported: ordinary in-house cards with
explicit transfers to the WIP warehouse, moved in the stock unit.
"""

from __future__ import annotations

import hashlib
import math

import frappe
from frappe.utils import cint, cstr, escape_html, flt, now

from erpnext_extensions.manufacturing_extension.common import TOLERANCE, TRANSFER
from erpnext_extensions.manufacturing_extension.registry import require
from erpnext_extensions.manufacturing_extension.tools.ledger import add_audit_comment

QTY_FIELDS = (
	"transferred_qty",
	"consumed_qty",
	"custom_issued_qty",
	"custom_returned_qty",
	"custom_returnable_qty",
)
CONSUMPTION = ("Manufacture", "Material Consumption for Manufacture")
LIMIT = 1_000_000_000_000


@frappe.whitelist()
def preview(job_card: str) -> dict:
	check_access()
	return JobCardSync(job_card).get_result()


@frappe.whitelist(methods=["POST"])
def apply(job_card: str, preview_token: str) -> dict:
	check_access()
	frappe.has_permission("Job Card", "write", doc=job_card, throw=True)
	sync = JobCardSync(job_card, for_update=True)
	if sync.blockers:
		frappe.throw("اصلاح انجام نشد: " + " | ".join(escape_html(row) for row in sync.blockers))
	if preview_token != sync.get_token():
		frappe.throw("داده‌ها از زمان پیش‌نمایش تغییر کرده‌اند؛ دوباره پیش‌نمایش بگیرید.")
	if sync.changes:
		sync.write()
	return {**sync.get_result(), "applied": True}


def check_access() -> None:
	require("job_card_tools")
	frappe.only_for("System Manager", message=True)


def to_number(value) -> float:
	number = flt(value)
	if not math.isfinite(number) or abs(number) >= LIMIT:
		frappe.throw("مقدار عددی نامعتبر یا خارج از محدوده است.")
	return number


def differs(first, second) -> bool:
	return abs(to_number(first) - to_number(second)) > TOLERANCE


class JobCardSync:
	def __init__(self, job_card: str, for_update: bool = False):
		self.for_update = for_update
		self.blockers, self.findings, self.changes = [], [], []
		self.load(job_card)
		self.totals = {row.name: {"issued": 0.0, "returned": 0.0, "consumed": 0.0} for row in self.items}
		self.batch_totals = {}
		self.linked = set()
		self.check_sources()
		for row in self.details:
			self.read_detail(row)
		self.check_batches()
		self.compare_items()
		self.compare_header()

	# reading

	def select(self, doctype, field, values, fields, order=("name",)):
		values = sorted({value for value in values if value})
		if not values:
			return []
		table = frappe.qb.DocType(doctype)
		columns = (table[name] for name in fields)
		query = frappe.qb.from_(table).select(*columns).where(table[field].isin(values))
		for name in order:
			query = query.orderby(table[name])
		if self.for_update:
			query = query.for_update()
		return query.run(as_dict=True)

	def load(self, job_card) -> None:
		meta = frappe.get_meta("Job Card Item")
		if missing := [field for field in QTY_FIELDS if not meta.has_field(field)]:
			frappe.throw("فیلد موردنیاز در Job Card Item وجود ندارد: " + ", ".join(missing))

		self.job_card = frappe.get_doc("Job Card", job_card, for_update=self.for_update)
		self.job_card.check_permission("read")
		self.check_supported()

		self.items = self.select(
			"Job Card Item",
			"parent",
			[job_card],
			[
				"name",
				"idx",
				"parenttype",
				"parentfield",
				"item_code",
				"uom",
				"stock_uom",
				"required_qty",
				*QTY_FIELDS,
			],
			("idx", "name"),
		)
		if not self.items:
			frappe.throw("جدول مواد جاب‌کارد خالی است.")
		self.items_by_name = {row.name: row for row in self.items}

		names = frappe.get_all("Stock Entry", filters={"job_card": job_card, "docstatus": 1}, pluck="name")
		self.entries = self.select(
			"Stock Entry",
			"name",
			names,
			["name", "purpose", "is_return", "company", "work_order", "fg_completed_qty", "modified"],
		)
		self.entries_by_name = {row.name: row for row in self.entries}
		self.details = self.select(
			"Stock Entry Detail",
			"parent",
			names,
			[
				"name",
				"parent",
				"idx",
				"item_code",
				"s_warehouse",
				"t_warehouse",
				"qty",
				"transfer_qty",
				"conversion_factor",
				"uom",
				"stock_uom",
				"is_finished_item",
				"batch_no",
				"serial_no",
				"serial_and_batch_bundle",
				"job_card_item",
			],
			("parent", "idx", "name"),
		)

		codes = {row.item_code for row in (*self.items, *self.details)}
		self.item_info = {
			row.name: row
			for row in self.select(
				"Item", "name", codes, ["name", "stock_uom", "has_batch_no", "has_serial_no"]
			)
		}
		self.batches = {
			row.name: row.item
			for row in self.select("Batch", "name", {row.batch_no for row in self.details}, ["name", "item"])
		}
		self.load_bundles({row.serial_and_batch_bundle for row in self.details})
		self.outside = self.get_outside_references()

	def check_supported(self) -> None:
		doc = self.job_card
		if doc.docstatus not in (0, 1):
			frappe.throw("جاب‌کارد لغوشده قابل Sync نیست.")
		if doc.is_corrective_job_card or doc.get("custom_disassembly_job_card"):
			frappe.throw("این Sync برای جاب‌کارد اصلاحی یا دیس‌اسمبل مجاز نیست.")
		if doc.is_subcontracted or doc.skip_material_transfer or doc.backflush_from_wip_warehouse:
			frappe.throw("این نسخه فقط برای تولید داخلی با انتقال صریح مواد به WIP است.")
		if not (doc.work_order and doc.company and doc.wip_warehouse):
			frappe.throw("شرکت، ورک‌اردر و انبار WIP جاب‌کارد باید مشخص باشند.")

	def load_bundles(self, names) -> None:
		self.bundles = {
			row.name: row
			for row in self.select(
				"Serial and Batch Bundle",
				"name",
				names,
				["name", "item_code", "is_cancelled", "voucher_type", "voucher_no", "voucher_detail_no"],
			)
		}
		self.bundle_parts = {}
		for part in self.select(
			"Serial and Batch Entry",
			"parent",
			names,
			["name", "parent", "idx", "batch_no", "serial_no", "qty"],
			("parent", "idx", "name"),
		):
			self.bundle_parts.setdefault(part.parent, []).append(part)

	def get_outside_references(self) -> list:
		"""Submitted rows that point at this card's materials from an entry of no or another card."""
		entry = frappe.qb.DocType("Stock Entry")
		detail = frappe.qb.DocType("Stock Entry Detail")
		return (
			frappe.qb.from_(detail)
			.join(entry)
			.on(entry.name == detail.parent)
			.select(detail.name, detail.parent, detail.job_card_item, entry.job_card)
			.where(entry.docstatus == 1)
			.where(detail.job_card_item.isin(list(self.items_by_name)))
			.where(entry.job_card.isnull() | (entry.job_card != self.job_card.name))
			.orderby(detail.parent)
			.orderby(detail.name)
		).run(as_dict=True)

	# checks

	def block(self, message, name="") -> None:
		self.blockers.append(f"{message}: {name}" if name else message)

	def check_sources(self) -> None:
		doc = self.job_card
		if not self.details:
			self.block("سند انبار Submit‌شدهٔ مرتبطی برای بازسازی وجود ندارد؛ مقدارها صفر نمی‌شوند.")
		for row in self.outside:
			self.block(
				f"ردیف {row.name} در {row.parent} به مواد این کارت اشاره می‌کند، "
				"ولی هدر سند به این کارت وصل نیست."
			)
		for row in self.items:
			if row.parenttype != "Job Card" or row.parentfield != "items":
				self.block("مالکیت ردیف مواد معتبر نیست", row.name)
			if not row.stock_uom or (row.uom and row.uom != row.stock_uom):
				self.block("واحد ردیف مواد نیاز به بررسی دستی دارد", row.name)

		with_rows = {row.parent for row in self.details}
		for entry in self.entries:
			if entry.company != doc.company or entry.work_order != doc.work_order:
				self.block("شرکت یا ورک‌اردر سند با جاب‌کارد یکسان نیست", entry.name)
			if entry.purpose != TRANSFER and entry.purpose not in CONSUMPTION:
				self.block("نوع سند برای این Sync پشتیبانی نمی‌شود", entry.name)
			if entry.purpose != TRANSFER and entry.is_return:
				self.block("برگشت تولید/مصرف نیاز به بررسی دستی دارد", entry.name)
			if entry.name not in with_rows:
				self.block("سند انبار بدون ردیف است", entry.name)

	def read_detail(self, row) -> None:
		"""Add one Stock Entry row to the totals of the material row it belongs to."""
		entry = self.entries_by_name[row.parent]
		is_transfer = entry.purpose == TRANSFER
		if not is_transfer:
			if entry.purpose not in CONSUMPTION:
				return
			if row.t_warehouse and not row.s_warehouse:
				# finished goods and secondary outputs are not consumption
				if row.job_card_item:
					self.findings.append(
						f"اتصال موجود روی ردیف خروجی {row.name} تغییر نکرد و در مصرف محاسبه نشد."
					)
				return

		if problem := self.get_row_problem(row, entry, is_transfer):
			self.block(problem, row.name)
			return
		item = self.match_item(row)
		if not item:
			return

		self.linked.add(item.name)
		kind = "consumed"
		if is_transfer:
			kind = "returned" if entry.is_return else "issued"
		qty = to_number(row.transfer_qty)
		self.totals[item.name][kind] += qty
		batch_key = (item.name, row.item_code, cstr(row.batch_no))
		batch_total = self.batch_totals.setdefault(
			batch_key, {"issued": 0.0, "returned": 0.0, "consumed": 0.0}
		)
		batch_total[kind] += qty

	def get_row_problem(self, row, entry, is_transfer) -> str:
		if not row.item_code:
			return "کد کالای ردیف خالی است"
		if not self.is_wip_movement(row, entry, is_transfer):
			return "جهت حرکت یا انبار ردیف با گردش مواد WIP سازگار نیست"
		if (
			to_number(row.transfer_qty) <= 0
			or differs(row.conversion_factor, 1)
			or differs(row.transfer_qty, row.qty)
			or row.uom != row.stock_uom
		):
			return "مقدار منفی/صفر یا تبدیل واحد در این نسخه نیاز به بررسی دستی دارد"
		item = self.item_info.get(row.item_code)
		if not item or item.stock_uom != row.stock_uom:
			return "کالا یا واحد موجودی با ردیف سند سازگار نیست"
		if item.has_serial_no or row.serial_no:
			return "کالای سریال‌دار نیاز به بررسی اختصاصی دارد"
		if (item.has_batch_no or row.serial_and_batch_bundle) and not row.batch_no:
			return "ردیف دارای Bundle/Batch بدون batch_no صریح نیاز به بررسی اختصاصی دارد"
		if row.batch_no and self.batches.get(row.batch_no) != row.item_code:
			return "بچ معتبر متعلق به همان کالا پیدا نشد"
		if row.serial_and_batch_bundle and not self.is_bundle_consistent(row):
			return "محتوا/مالکیت/مقدار Bundle با ردیف سند سازگار نیست"
		return ""

	def is_wip_movement(self, row, entry, is_transfer) -> bool:
		wip = self.job_card.wip_warehouse
		if not is_transfer:
			return row.s_warehouse == wip and not row.t_warehouse and not row.is_finished_item
		if not row.s_warehouse or not row.t_warehouse or row.s_warehouse == row.t_warehouse:
			return False
		return (row.s_warehouse if entry.is_return else row.t_warehouse) == wip

	def is_bundle_consistent(self, row) -> bool:
		bundle = self.bundles.get(row.serial_and_batch_bundle)
		parts = self.bundle_parts.get(row.serial_and_batch_bundle)
		return bool(
			bundle
			and parts
			and bundle.item_code == row.item_code
			and not bundle.is_cancelled
			and (bundle.voucher_type, bundle.voucher_no, bundle.voucher_detail_no)
			== ("Stock Entry", row.parent, row.name)
			and all(not part.serial_no and part.batch_no == row.batch_no and flt(part.qty) for part in parts)
			and not differs(sum(abs(to_number(part.qty)) for part in parts), row.transfer_qty)
		)

	def match_item(self, row):
		"""The material row this movement belongs to. A lost link is restored only if one row fits."""
		item = self.items_by_name.get(row.job_card_item)
		if item and item.item_code != row.item_code:
			self.block("اتصال موجود به ردیفی با کالای متفاوت اشاره می‌کند؛ جایگزین حدس زده نمی‌شود", row.name)
			return None
		if not item:
			candidates = [item for item in self.items if item.item_code == row.item_code]
			if len(candidates) != 1:
				self.block("تطبیق یکتای همان کالا ممکن نیست؛ ردیف تکراری/کالای جایگزین بررسی شود", row.name)
				return None
			item = candidates[0]
		if item.stock_uom != row.stock_uom:
			self.block("واحد موجودی ردیف جاب‌کارد و سند متفاوت است", row.name)
			return None
		if item.name != row.job_card_item:
			self.add_change(
				"Stock Entry Detail",
				row.name,
				"job_card_item",
				cstr(row.job_card_item),
				item.name,
				row.item_code,
				row.parent,
			)
		return item

	def check_batches(self) -> None:
		for (_name, item_code, batch_no), qty in sorted(self.batch_totals.items()):
			if qty["issued"] - qty["returned"] - qty["consumed"] < -TOLERANCE:
				self.block(
					f"مصرف و برگشت از انتقال مستند بیشتر است؛ کالا/بچ: {item_code} / {batch_no or 'بدون بچ'}"
				)

	# result

	def add_change(self, doctype, name, field, old, new, item_code="", stock_entry="") -> None:
		self.changes.append(
			{
				"doctype": doctype,
				"name": name,
				"field": field,
				"old": old,
				"new": new,
				"item_code": item_code,
				"stock_entry": stock_entry,
			}
		)

	def compare_items(self) -> None:
		for row in self.items:
			total = self.totals[row.name]
			net = total["issued"] - total["returned"]
			values = {
				"transferred_qty": net,
				"consumed_qty": total["consumed"],
				"custom_issued_qty": total["issued"],
				"custom_returned_qty": total["returned"],
				"custom_returnable_qty": net - total["consumed"],
			}
			if net - to_number(row.required_qty) > TOLERANCE:
				self.findings.append(
					f"انتقال مستند بیشتر از Required Qty است؛ مقدار برنامه تغییر نمی‌کند: {row.item_code}"
				)
			if row.name not in self.linked and any(differs(row.get(field), 0) for field in QTY_FIELDS):
				self.block(
					"برای مقادیر فعلی این ردیف مدرک مرتبط پیدا نشد؛ صفرکردن خودکار مجاز نیست", row.name
				)
			if to_number(row.consumed_qty) > TOLERANCE >= total["consumed"]:
				self.block(
					"مصرف فعلی مثبت است ولی سند مصرف مرتبط پیدا نشد؛ صفرکردن آن نیاز به بررسی دستی دارد",
					row.name,
				)
			for field, value in values.items():
				value = 0.0 if abs(value) <= TOLERANCE else value
				if differs(row.get(field), value):
					self.add_change(
						"Job Card Item", row.name, field, flt(row.get(field)), value, row.item_code
					)
		self.findings.append(
			"شناسه‌های خالی/حذف‌شده فقط با همان کالای یکتا تطبیق داده می‌شوند؛ Required Qty تغییر نمی‌کند."
		)

	def compare_header(self) -> None:
		"""Same sum as core's ``set_transferred_qty``, which writes it."""
		qty = sum(
			-flt(entry.fg_completed_qty) if cint(entry.is_return) else flt(entry.fg_completed_qty)
			for entry in self.entries
			if entry.purpose == TRANSFER
		)
		if differs(self.job_card.transferred_qty, qty):
			self.add_change(
				"Job Card", self.job_card.name, "transferred_qty", flt(self.job_card.transferred_qty), qty
			)

	def get_token(self) -> str:
		"""Fingerprint of everything the result was worked out from. Access is checked separately."""
		state = [
			frappe.session.user,
			self.job_card.name,
			str(self.job_card.modified),
			self.items,
			self.entries,
			self.details,
			self.item_info,
			self.batches,
			self.bundles,
			self.bundle_parts,
			self.outside,
			self.changes,
			self.blockers,
		]
		return hashlib.sha256(frappe.as_json(state).encode()).hexdigest()

	def get_result(self) -> dict:
		blocked = bool(self.blockers)
		return {
			"job_card": self.job_card.name,
			"applied": False,
			"blocked": blocked,
			"can_apply": bool(self.changes) and not blocked,
			"blockers": self.blockers,
			"findings": self.findings,
			"changes": self.changes,
			"preview_token": None if blocked or self.for_update else self.get_token(),
		}

	def write(self) -> None:
		for change in self.changes:
			if change["doctype"] != "Job Card":
				frappe.db.set_value(
					change["doctype"], change["name"], change["field"], change["new"], update_modified=False
				)

		stamp = {"modified": now(), "modified_by": frappe.session.user}
		for name in {change["stock_entry"] for change in self.changes if change["stock_entry"]}:
			frappe.db.set_value("Stock Entry", name, stamp, update_modified=False)

		job_card = frappe.get_doc("Job Card", self.job_card.name)
		job_card.set_transferred_qty(update_status=True)
		frappe.db.set_value("Job Card", job_card.name, stamp, update_modified=False)
		add_audit_comment("Job Card", job_card.name, self.get_audit_content(), comment_type="Comment")

	def get_audit_content(self) -> str:
		rows = "".join(
			"<li>{doctype} / {name} / {field}: {old} → {new} ({source})</li>".format(
				**{key: escape_html(cstr(change[key])) for key in ("doctype", "name", "field", "old", "new")},
				source=escape_html(change["stock_entry"] or change["item_code"] or change["name"]),
			)
			for change in self.changes
		)
		return f"<b>Job Card Qty Sync</b><br>{escape_html(frappe.session.user)}<ul>{rows}</ul>"
