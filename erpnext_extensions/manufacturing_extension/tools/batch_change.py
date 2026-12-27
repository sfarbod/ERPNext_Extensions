# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Replace a wrongly picked batch on every submitted Stock Entry of a Work Order.

A batch movement is either a row of a Serial and Batch Bundle or, on older entries, the ``batch_no``
of a Stock Ledger Entry without a bundle. Both count in the balance check and both are changed.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import escape_html, flt, getdate

from erpnext_extensions.manufacturing_extension.common import lock
from erpnext_extensions.manufacturing_extension.registry import require
from erpnext_extensions.manufacturing_extension.tools import ledger

BUNDLE_MOVEMENTS = """
	select sbe.name, 'Serial and Batch Entry' as source, sbe.parent as bundle, sbe.batch_no,
		sbb.item_code, sbe.qty, sbb.warehouse, sbb.voucher_no, sbb.voucher_detail_no,
		sbb.posting_datetime, sbe.creation, sbb.type_of_transaction
	from `tabSerial and Batch Entry` sbe
	join `tabSerial and Batch Bundle` sbb on sbb.name = sbe.parent
	where sbb.docstatus = 1 and sbb.is_cancelled = 0 and ifnull(sbe.batch_no, '') != ''"""
LEGACY_MOVEMENTS = """
	select sle.name, 'Stock Ledger Entry' as source, null as bundle, sle.batch_no,
		sle.item_code, sle.actual_qty as qty, sle.warehouse, sle.voucher_no, sle.voucher_detail_no,
		sle.posting_datetime, sle.creation,
		if(sle.actual_qty < 0, 'Outward', 'Inward') as type_of_transaction
	from `tabStock Ledger Entry` sle
	where sle.is_cancelled = 0 and ifnull(sle.batch_no, '') != ''
		and ifnull(sle.serial_and_batch_bundle, '') = ''"""


def get_work_order(work_order: str):
	require("work_order_tools")
	frappe.only_for(ledger.ALLOWED_ROLES, message=True)
	doc = frappe.get_doc("Work Order", work_order)
	doc.check_permission("read")
	if doc.docstatus != 1:
		frappe.throw(_("Work Order {0} is not submitted").format(work_order))
	return doc


def get_used_rows(work_order: str, item_code=None, batch_no=None) -> list:
	vouchers = frappe.get_all("Stock Entry", filters={"work_order": work_order, "docstatus": 1}, pluck="name")
	if not vouchers:
		return []

	params = {"vouchers": tuple(vouchers), "item": item_code, "batch": batch_no}
	bundle = " and sbb.voucher_type = 'Stock Entry' and sbb.voucher_no in %(vouchers)s"
	legacy = " and sle.voucher_type = 'Stock Entry' and sle.voucher_no in %(vouchers)s"
	if item_code:
		bundle += " and sbb.item_code = %(item)s"
		legacy += " and sle.item_code = %(item)s"
	if batch_no:
		bundle += " and sbe.batch_no = %(batch)s"
		legacy += " and sle.batch_no = %(batch)s"
	return frappe.db.sql(
		f"""{BUNDLE_MOVEMENTS}{bundle} union all {LEGACY_MOVEMENTS}{legacy}
			order by posting_datetime, creation""",
		params,
		as_dict=True,
	)


def get_history(batches, warehouses=None) -> dict:
	"""All movements of the batches, grouped by (batch, warehouse)."""
	if not batches:
		return {}
	params = {"batches": tuple(batches), "warehouses": tuple(warehouses or ())}
	bundle = " and sbe.batch_no in %(batches)s"
	legacy = " and sle.batch_no in %(batches)s"
	if warehouses:
		bundle += " and sbb.warehouse in %(warehouses)s"
		legacy += " and sle.warehouse in %(warehouses)s"
	history = {}
	for row in frappe.db.sql(
		f"{BUNDLE_MOVEMENTS}{bundle} union all {LEGACY_MOVEMENTS}{legacy}", params, as_dict=True
	):
		history.setdefault((row.batch_no, row.warehouse), []).append(row)
	return history


def find_problems(batch_no, warehouses, history, add=(), remove=()) -> list[str]:
	problems = []
	for warehouse in warehouses:
		rows = [row for row in history.get((batch_no, warehouse), ()) if row.name not in remove]
		rows += [row for row in add if row.warehouse == warehouse]
		if short := ledger.find_shortfall(rows):
			problems.append(
				f"{batch_no} @ {warehouse}: balance would become {short.balance} "
				f"at {short.posting_datetime} ({short.voucher_no})"
			)
	return problems


def get_scope(work_order: str, item_code: str, from_batch: str):
	rows = get_used_rows(work_order, item_code, from_batch)
	if not rows:
		frappe.throw(
			_("Batch {0} of item {1} is not used in Work Order {2}").format(from_batch, item_code, work_order)
		)
	return rows, list(dict.fromkeys(row.warehouse for row in rows))


@frappe.whitelist()
def get_items(work_order: str) -> list[dict]:
	"""Items and batches used in this Work Order's stock entries."""
	get_work_order(work_order)
	rows = get_used_rows(work_order)
	names = {}
	if rows:
		names = dict(
			frappe.get_all(
				"Item",
				filters={"name": ("in", list({row.item_code for row in rows}))},
				fields=["name", "item_name"],
				as_list=True,
			)
		)
	items = {}
	for row in rows:
		item = items.setdefault(
			row.item_code, {"item_code": row.item_code, "item_name": names.get(row.item_code), "batches": {}}
		)
		batch = item["batches"].setdefault(row.batch_no, {"batch_no": row.batch_no, "rows": []})
		batch["rows"].append(
			{
				"voucher_no": row.voucher_no,
				"warehouse": row.warehouse,
				"qty": row.qty,
				"type": row.type_of_transaction,
				"posting_datetime": str(row.posting_datetime),
			}
		)
	return [{**item, "batches": list(item["batches"].values())} for item in items.values()]


@frappe.whitelist()
def get_candidates(work_order: str, item_code: str, from_batch: str) -> dict:
	"""Every other batch of the item, marked ok when the swap leaves no balance negative."""
	get_work_order(work_order)
	rows, warehouses = get_scope(work_order, item_code, from_batch)
	batches = frappe.get_all(
		"Batch",
		filters={"item": item_code, "disabled": 0, "name": ("!=", from_batch)},
		fields=["name", "expiry_date"],
		order_by="creation asc",
	)
	history = get_history([from_batch, *(batch.name for batch in batches)], warehouses)
	first_date = getdate(rows[0].posting_datetime)
	candidates = []
	for batch in batches:
		problems = find_problems(batch.name, warehouses, history, add=rows)
		candidates.append(
			{
				"batch_no": batch.name,
				"expiry_date": str(batch.expiry_date or ""),
				"expired": bool(batch.expiry_date and getdate(batch.expiry_date) < first_date),
				"balances": [
					{"warehouse": warehouse, "qty": get_balance(history.get((batch.name, warehouse), ()))}
					for warehouse in warehouses
				],
				"ok": not problems,
				"problems": problems,
			}
		)
	return {
		"warehouses": warehouses,
		"old_batch_problems": find_problems(
			from_batch, warehouses, history, remove={row.name for row in rows}
		),
		"candidates": candidates,
	}


def get_balance(rows) -> float:
	return flt(sum(flt(row.qty) for row in rows), ledger.PRECISION)


@frappe.whitelist(methods=["POST"])
def apply(work_order: str, item_code: str, from_batch: str, to_batch: str, reason: str = "") -> dict:
	company = get_work_order(work_order).company
	if to_batch == from_batch:
		frappe.throw(_("New batch is the same as the current batch"))

	# One change of a batch at a time.
	lock("Work Order", work_order)
	for batch in sorted((from_batch, to_batch)):
		lock("Batch", batch)

	target = frappe.db.get_value("Batch", to_batch, ["item", "disabled", "expiry_date"], as_dict=True)
	if not target or target.item != item_code:
		frappe.throw(_("Batch {0} does not belong to item {1}").format(to_batch, item_code))
	if target.disabled:
		frappe.throw(_("Batch {0} is disabled").format(to_batch))

	rows, warehouses = get_scope(work_order, item_code, from_batch)
	check_still_used(rows, from_batch)
	vouchers = list(dict.fromkeys(row.voucher_no for row in rows))
	ledger.check_freeze(company, [row.posting_datetime for row in rows], ["Stock Entry"])
	ledger.check_no_pending_repost(vouchers, {(item_code, warehouse) for warehouse in warehouses})

	bundles = list({row.bundle for row in rows if row.bundle})
	if bundles:
		check_not_in_bundles(to_batch, bundles)

	history = get_history([from_batch, to_batch], warehouses)
	problems = find_problems(from_batch, warehouses, history, remove={row.name for row in rows})
	problems += find_problems(to_batch, warehouses, history, add=rows)
	if problems:
		return {"ok": False, "errors": problems}

	entry_rows = replace_batch(rows, bundles, vouchers, from_batch, to_batch, target.expiry_date)
	starts = {}
	for row in rows:  # ordered by posting datetime, so the first one per warehouse is its start
		starts.setdefault((item_code, row.warehouse), row.posting_datetime)
	reposts = ledger.queue_reposts(starts, company)

	note = escape_html(
		f"Batch of item {item_code} changed from {from_batch} to {to_batch} by {frappe.session.user} "
		f"on Work Order {work_order} ({len(rows)} ledger rows). Reason: {reason}"
	)
	ledger.add_audit_comment(
		"Work Order", work_order, f"{note} Stock Entries: {', '.join(vouchers)}. Repost: {', '.join(reposts)}"
	)
	for voucher in vouchers:
		ledger.add_audit_comment("Stock Entry", voucher, note)

	return {
		"ok": True,
		"from_batch": from_batch,
		"to_batch": to_batch,
		"stock_entries": vouchers,
		"ledger_rows": len(rows),
		"stock_entry_rows": entry_rows,
		"reposts": reposts,
	}


def check_still_used(rows, from_batch) -> None:
	"""A locking read, so a change committed while this request waited for the locks is noticed."""
	for source in ("Serial and Batch Entry", "Stock Ledger Entry"):
		names = [row.name for row in rows if row.source == source]
		if not names:
			continue
		table = frappe.qb.DocType(source)
		current = (
			frappe.qb.from_(table)
			.select(table.name)
			.where(table.name.isin(names) & (table.batch_no == from_batch))
			.for_update()
		).run()
		if len(current) != len(names):
			frappe.throw(_("The batch rows changed in the meantime. Reload the Work Order and try again."))


def check_not_in_bundles(to_batch, bundles) -> None:
	clash = frappe.get_all(
		"Serial and Batch Entry",
		filters={"parent": ("in", bundles), "parenttype": "Serial and Batch Bundle", "batch_no": to_batch},
		pluck="parent",
	)
	if clash:
		frappe.throw(
			_("Batch {0} is already in the same bundle(s) {1} - change it manually").format(
				to_batch, ", ".join(sorted(set(clash)))
			)
		)


def replace_batch(rows, bundles, vouchers, from_batch, to_batch, expiry_date) -> int:
	for source in ("Serial and Batch Entry", "Stock Ledger Entry"):
		if names := [row.name for row in rows if row.source == source]:
			frappe.db.set_value(source, {"name": ("in", names)}, "batch_no", to_batch, update_modified=False)

	entry_rows = []
	if details := list({row.voucher_detail_no for row in rows if row.voucher_detail_no}):
		entry_rows = frappe.get_all(
			"Stock Entry Detail", filters={"name": ("in", details), "batch_no": from_batch}, pluck="name"
		)
		# entries that carry both a bundle and the old batch field
		frappe.db.set_value(
			"Stock Ledger Entry",
			{
				"voucher_type": "Stock Entry",
				"voucher_no": ("in", vouchers),
				"voucher_detail_no": ("in", details),
				"batch_no": from_batch,
				"is_cancelled": 0,
			},
			"batch_no",
			to_batch,
			update_modified=False,
		)
	if entry_rows:
		values = {"batch_no": to_batch}
		if frappe.get_meta("Stock Entry Detail").has_field("custom_batch_expiry_date"):
			values["custom_batch_expiry_date"] = str(expiry_date) if expiry_date else None
		frappe.db.set_value("Stock Entry Detail", {"name": ("in", entry_rows)}, values, update_modified=False)

	# The rows were changed below their parents; the repost must not read stale cached documents.
	for bundle in bundles:
		frappe.clear_document_cache("Serial and Batch Bundle", bundle)
	for voucher in vouchers:
		frappe.clear_document_cache("Stock Entry", voucher)

	totals = {}
	for (batch, _warehouse), movements in get_history([from_batch, to_batch]).items():
		totals[batch] = totals.get(batch, 0) + get_balance(movements)
	for batch in (from_batch, to_batch):
		frappe.db.set_value(
			"Batch", batch, "batch_qty", flt(totals.get(batch), ledger.PRECISION), update_modified=False
		)
	return len(entry_rows)
