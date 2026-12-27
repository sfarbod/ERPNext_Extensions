# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Move a submitted Stock Entry or Purchase Receipt to another posting date and time.

Works on the site DocType "Stock Transaction Date Change". The voucher, its ledger entries and its
bundles are re-dated, then every item and warehouse it moved is reposted from the earlier of the old
and new datetime. A repost based on the transaction would start at the new date and leave the days
between unrecalculated when an entry moves later.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, escape_html, get_datetime, get_time, getdate, now_datetime

from erpnext_extensions.manufacturing_extension.registry import require
from erpnext_extensions.manufacturing_extension.tools import ledger

DOCTYPE = "Stock Transaction Date Change"
DETAIL_FIELD = {"Stock Entry": "stock_entry_type", "Purchase Receipt": "supplier_name"}


def validate(doc) -> None:
	"""Keep completed records unchanged and check the request before it is saved."""
	if doc.is_new():
		doc.status = "Pending"
	else:
		before = doc.get_doc_before_save()
		if before and before.status == "Completed":
			frappe.throw(_("A completed Stock Transaction Date Change cannot be edited. Create a new one."))

	if doc.status == "Failed":
		# editing a failed request puts it back in the queue
		doc.status = "Pending"
		doc.log = None

	check_supported(doc.voucher_type)
	if not doc.voucher_no:
		frappe.throw(_("Transaction is required"))

	detail_field = DETAIL_FIELD[doc.voucher_type]
	voucher = frappe.db.get_value(
		doc.voucher_type,
		doc.voucher_no,
		["docstatus", "posting_date", "posting_time", detail_field],
		as_dict=True,
	)
	if not voucher:
		frappe.throw(_("{0} {1} not found").format(_(doc.voucher_type), doc.voucher_no))
	if voucher.docstatus != 1:
		frappe.throw(_("{0} {1} must be submitted").format(_(doc.voucher_type), doc.voucher_no))

	doc.current_posting_date = voucher.posting_date
	doc.current_posting_time = voucher.posting_time
	doc.transaction_detail = voucher.get(detail_field)
	if doc.new_posting_date:
		get_datetimes(voucher, doc)


def on_trash(doc) -> None:
	if doc.status == "Completed":
		frappe.throw(
			_("Completed Stock Transaction Date Change records are kept for audit and cannot be deleted")
		)


def check_supported(voucher_type) -> None:
	if voucher_type not in DETAIL_FIELD:
		frappe.throw(_("Transaction type {0} is not supported").format(voucher_type))


def get_datetimes(voucher, change):
	"""Old and new posting datetime; the time is kept when the request gives none."""
	old_time = get_time(voucher.posting_time)
	new_time = get_time(change.new_posting_time) if change.new_posting_time else old_time
	old = get_datetime(f"{getdate(voucher.posting_date)} {old_time}")
	new = get_datetime(f"{getdate(change.new_posting_date)} {new_time}")
	if new == old:
		frappe.throw(_("New posting date/time is the same as the current posting date/time"))
	if new > now_datetime():
		frappe.throw(_("New posting date/time cannot be in the future"))
	return old, new


@frappe.whitelist(methods=["POST"])
def apply(name: str) -> dict:
	require("date_change")
	frappe.only_for(ledger.ALLOWED_ROLES, message=True)
	change = frappe.get_doc(DOCTYPE, name, for_update=True)
	change.check_permission("write")
	if change.status == "Completed":
		frappe.throw(_("This date change was already applied"))
	if cint(change.ignore_negative_stock_check):
		frappe.only_for("System Manager", message=True)

	check_supported(change.voucher_type)
	voucher = frappe.get_doc(change.voucher_type, change.voucher_no, for_update=True)
	voucher.check_permission("read")
	if voucher.docstatus != 1:
		frappe.throw(_("{0} {1} is not submitted").format(_(voucher.doctype), voucher.name))
	old, new = get_datetimes(voucher, change)
	start = min(old, new)

	ledger.check_freeze(voucher.company, [old, new], [voucher.doctype])
	role = frappe.db.get_single_value("Stock Settings", "role_allowed_to_create_edit_back_dated_transactions")
	if role and not ledger.user_has(role):
		frappe.throw(
			_("Only users with role {0} may create or edit back-dated stock transactions").format(role)
		)

	entries = get_ledger_entries(voucher)
	item_warehouses = {(row.item_code, row.warehouse) for row in entries}
	ledger.check_no_pending_repost([voucher.name], item_warehouses)

	if not cint(change.ignore_negative_stock_check):
		if errors := find_negative_stock(entries, start, new):
			change.db_set(
				{
					"status": "Failed",
					"log": "NEGATIVE STOCK CHECK FAILED - nothing was changed.\n\n" + "\n".join(errors),
				}
			)
			return {"ok": False, "errors": errors}

	counts = redate(voucher, entries, new)
	reposts = ledger.queue_reposts({pair: start for pair in item_warehouses}, voucher.company)
	record_result(change, voucher, old, new, start, counts, reposts)
	return {
		"ok": True,
		"voucher_type": voucher.doctype,
		"voucher_no": voucher.name,
		"old": str(old),
		"new": str(new),
		"reposts": reposts,
		**counts,
	}


def get_ledger_entries(voucher) -> list:
	entries = frappe.get_all(
		"Stock Ledger Entry",
		filters={"voucher_type": voucher.doctype, "voucher_no": voucher.name, "is_cancelled": 0},
		fields=["name", "item_code", "warehouse", "serial_and_batch_bundle", "batch_no"],
	)
	if not entries:
		frappe.throw(
			_("No active Stock Ledger Entries found for {0} {1}").format(_(voucher.doctype), voucher.name)
		)
	return entries


def find_negative_stock(entries, start, new) -> list[str]:
	"""Walk each item/warehouse, and each batch in it, with this voucher at its new datetime."""
	own = {row.name for row in entries}
	pairs = {(row.item_code, row.warehouse) for row in entries}
	errors = check_balances(*get_stock_history(pairs, start), own, new, "{0} @ {1}")
	if batches := get_batches(entries):
		errors += check_balances(*get_batch_history(batches, start), own, new, "{0} / batch {2} @ {1}")
	return errors


def check_balances(openings, rows, own, new, label) -> list[str]:
	history = {}
	for row in rows:
		if row.name in own:
			row.posting_datetime = new
		key = tuple(row[field] for field in ("item_code", "warehouse", "batch_no") if field in row)
		history.setdefault(key, []).append(row)

	errors = []
	for key, key_rows in sorted(history.items()):
		if short := ledger.find_shortfall(key_rows, openings.get(key)):
			errors.append(
				f"{label.format(*key)}: balance would become {short.balance} "
				f"at {short.posting_datetime} (voucher {short.voucher_no})"
			)
	return errors


def get_stock_history(pairs, start):
	params = {"items": tuple({item for item, _w in pairs}), "pairs": tuple(pairs), "start": start}
	where = """from `tabStock Ledger Entry`
		where item_code in %(items)s and (item_code, warehouse) in %(pairs)s and is_cancelled = 0"""
	openings = frappe.db.sql(
		f"""select item_code, warehouse, sum(actual_qty) {where}
			and posting_datetime < %(start)s group by item_code, warehouse""",
		params,
	)
	rows = frappe.db.sql(
		f"""select name, item_code, warehouse, voucher_no, posting_datetime, creation, actual_qty as qty
			{where} and posting_datetime >= %(start)s""",
		params,
		as_dict=True,
	)
	return {(item, warehouse): qty for item, warehouse, qty in openings}, rows


def get_batches(entries) -> set:
	"""(item, warehouse, batch) moved by the voucher, from bundles or from a legacy batch on the entry."""
	batches = {
		(row.item_code, row.warehouse, row.batch_no)
		for row in entries
		if row.batch_no and not row.serial_and_batch_bundle
	}
	by_bundle = {row.serial_and_batch_bundle: row for row in entries if row.serial_and_batch_bundle}
	if by_bundle:
		for part in frappe.get_all(
			"Serial and Batch Entry",
			filters={
				"parent": ("in", list(by_bundle)),
				"parenttype": "Serial and Batch Bundle",
				"batch_no": ("is", "set"),
			},
			fields=["parent", "batch_no"],
		):
			row = by_bundle[part.parent]
			batches.add((row.item_code, row.warehouse, part.batch_no))
	return batches


def get_batch_history(batches, start):
	params = {
		"items": tuple({item for item, _w, _b in batches}),
		"batches": tuple(batches),
		"start": start,
	}
	movements = """(
		select sle.name, sle.item_code, sle.warehouse, sbe.batch_no, sle.voucher_no,
			sle.posting_datetime, sle.creation, sbe.qty
		from `tabStock Ledger Entry` sle
		join `tabSerial and Batch Entry` sbe on sbe.parent = sle.serial_and_batch_bundle
		where sle.item_code in %(items)s and sle.is_cancelled = 0
			and (sle.item_code, sle.warehouse, sbe.batch_no) in %(batches)s
		union all
		select sle.name, sle.item_code, sle.warehouse, sle.batch_no, sle.voucher_no,
			sle.posting_datetime, sle.creation, sle.actual_qty as qty
		from `tabStock Ledger Entry` sle
		where sle.item_code in %(items)s and sle.is_cancelled = 0
			and ifnull(sle.serial_and_batch_bundle, '') = ''
			and (sle.item_code, sle.warehouse, sle.batch_no) in %(batches)s
	) movement"""
	openings = frappe.db.sql(
		f"""select item_code, warehouse, batch_no, sum(qty) from {movements}
			where posting_datetime < %(start)s group by item_code, warehouse, batch_no""",
		params,
	)
	rows = frappe.db.sql(
		f"""select name, item_code, warehouse, batch_no, voucher_no, posting_datetime, creation,
				sum(qty) as qty
			from {movements} where posting_datetime >= %(start)s
			group by name, item_code, warehouse, batch_no, voucher_no, posting_datetime, creation""",
		params,
		as_dict=True,
	)
	return {tuple(row[:3]): row[3] for row in openings}, rows


def redate(voucher, entries, new) -> dict:
	from erpnext.accounts.utils import get_fiscal_year

	date, time = str(new.date()), str(new.time())
	fiscal_year = get_fiscal_year(date, company=voucher.company)[0]
	of_voucher = {"voucher_type": voucher.doctype, "voucher_no": voucher.name, "is_cancelled": 0}

	voucher.db_set({"posting_date": date, "posting_time": time, "set_posting_time": 1})
	frappe.db.set_value(
		"Stock Ledger Entry",
		{"name": ("in", [row.name for row in entries])},
		{"posting_date": date, "posting_time": time, "posting_datetime": new, "fiscal_year": fiscal_year},
		update_modified=False,
	)

	gl_count = frappe.db.count("GL Entry", of_voucher)
	if gl_count:
		frappe.db.set_value(
			"GL Entry", of_voucher, {"posting_date": date, "fiscal_year": fiscal_year}, update_modified=False
		)

	bundles = set(
		frappe.get_all("Serial and Batch Bundle", filters={**of_voucher, "docstatus": 1}, pluck="name")
	)
	bundles.update(row.serial_and_batch_bundle for row in entries)
	for row in voucher.items:
		bundles.update((row.get("serial_and_batch_bundle"), row.get("rejected_serial_and_batch_bundle")))
	bundles -= {None, ""}

	bundle_rows = 0
	if bundles:
		of_bundles = {"parent": ("in", list(bundles)), "parenttype": "Serial and Batch Bundle"}
		bundle_rows = frappe.db.count("Serial and Batch Entry", of_bundles)
		for doctype, filters in (
			("Serial and Batch Bundle", {"name": ("in", list(bundles))}),
			("Serial and Batch Entry", of_bundles),
		):
			frappe.db.set_value(doctype, filters, "posting_datetime", new, update_modified=False)

	return {
		"sle_count": len(entries),
		"gle_count": gl_count,
		"bundle_count": len(bundles),
		"bundle_entry_count": bundle_rows,
	}


def record_result(change, voucher, old, new, start, counts, reposts) -> None:
	user = frappe.session.user
	log = [
		f"{voucher.doctype} {voucher.name}: {old} -> {new} (by {user})",
		f"Stock Ledger Entries re-dated: {counts['sle_count']}",
		f"GL Entries re-dated: {counts['gle_count']}",
		f"Serial and Batch Bundles re-dated: {counts['bundle_count']} (rows: {counts['bundle_entry_count']})",
	]
	assets = [row.item_code for row in voucher.items if row.get("is_fixed_asset")]
	if assets:
		log.append(
			f"WARNING: fixed-asset items ({', '.join(assets)}) - Asset records keep their purchase date; "
			"review them manually."
		)
	log.append(f"Repost Item Valuation queued from {start}: {', '.join(reposts)}")

	ledger.add_audit_comment(
		voucher.doctype,
		voucher.name,
		f"Posting date changed from {old} to {new} via {escape_html(change.name)} ({escape_html(user)}). "
		f"Reason: {escape_html(change.reason or '')}",
	)
	change.db_set(
		{
			"status": "Completed",
			"applied_by": user,
			"applied_on": now_datetime(),
			"previous_posting_date": str(old.date()),
			"previous_posting_time": str(old.time()),
			# the field holds one link; the log lists all of them
			"repost_item_valuation": reposts[0],
			**counts,
			"log": "\n".join(log),
		}
	)
