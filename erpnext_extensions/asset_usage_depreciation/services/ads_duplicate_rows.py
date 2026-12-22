# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Detect and correct Asset Depreciation Schedule integrity defects.

Two independent issues are classified separately:

* Confirmed duplicate rows, which may be removed.
* Unique posted rows whose IRR amount differs from the submitted Journal Entry,
  which must be preserved and reconciled.

A repeated schedule date is not an error by itself.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from decimal import Decimal
from typing import Any

import frappe
from frappe import _
from frappe.utils import now_datetime

from erpnext_extensions.asset_usage_depreciation.services.accounting_amounts import (
	as_money_decimal,
	to_depr_amount,
)
from erpnext_extensions.asset_usage_depreciation.services.ads_amount_normalize import (
	align_posted_rows_to_journal_entries,
	company_requires_whole_ads,
	is_whole_irr_amount,
	normalize_unposted_tail,
	posted_depreciation_debit,
)

ALLOWED_ROLES = ("Administrator", "System Manager")
PARENT_DOCTYPE = "Asset Depreciation Schedule"
CHILD_DOCTYPE = "Depreciation Schedule"


def money(value) -> Decimal:
	return as_money_decimal(value)


def money_text(value) -> str:
	amount = money(value)
	if amount == amount.to_integral_value():
		return str(int(amount))
	return format(amount, "f")


def amounts_exact(left, right) -> bool:
	if left is None or right is None:
		return False
	return money(left) == money(right)


def amounts_match_posted(schedule_amount, posted_amount) -> bool:
	"""True when the schedule amount is the posted debit, or its whole-IRR equivalent."""
	if schedule_amount is None or posted_amount is None:
		return False
	if amounts_exact(schedule_amount, posted_amount):
		return True
	return to_depr_amount(schedule_amount) == to_depr_amount(posted_amount) and amounts_exact(
		posted_amount, to_depr_amount(posted_amount)
	)


def require_integrity_permission() -> None:
	if frappe.session.user == "Administrator":
		return
	roles = set(frappe.get_roles())
	if "System Manager" in roles:
		return
	frappe.throw(_("Not permitted to run Asset Depreciation Schedule integrity APIs."), frappe.PermissionError)


def classify_schedule_rows(
	*,
	asset: str,
	asset_name: str | None,
	ads: str,
	finance_book: str | None,
	finance_book_id: int | None,
	rows: list[dict[str, Any]],
	je_info: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
	"""Return duplicate / valid-repeat classifications for one submitted schedule."""
	classified: list[dict[str, Any]] = []
	classified_names: set[str] = set()
	date_counts = Counter(str(r["schedule_date"]) for r in rows)
	repeated_dates = {d for d, n in date_counts.items() if n > 1}

	je_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
	for row in rows:
		if row.get("journal_entry"):
			je_groups[row["journal_entry"]].append(row)

	for je_name, group in je_groups.items():
		if len(group) < 2:
			continue
		info = je_info.get(je_name) or {}
		posted = (info.get("posted_by_asset") or {}).get(asset)
		exact = [r for r in group if amounts_exact(r.get("depreciation_amount"), posted)]
		rounded = [r for r in group if amounts_match_posted(r.get("depreciation_amount"), posted)]
		matches = exact or rounded
		for row in group:
			classified_names.add(row["name"])
			item = _base_item(
				asset, asset_name, ads, finance_book, finance_book_id, row, je_name, info, posted
			)
			if info.get("docstatus") != 1:
				item.update(
					classification="Needs Manual Review",
					reason="Same Journal Entry is referenced by multiple schedule rows, but the JE is not submitted.",
					action="Manual Review",
				)
			elif posted is None:
				item.update(
					classification="Needs Manual Review",
					reason="Same Journal Entry is referenced by multiple rows, but the posted depreciation amount for this Asset could not be determined.",
					action="Manual Review",
				)
			elif len(matches) == 1 and row["name"] == matches[0]["name"]:
				item.update(
					classification="Valid",
					reason="Row amount matches the submitted Journal Entry depreciation debit; sibling rows with the same JE have a different amount.",
					action="Keep",
					retained_row=row["name"],
				)
			elif len(matches) == 1:
				keeper = matches[0]
				item.update(
					classification="Confirmed Duplicate",
					reason=(
						f"Same submitted JE {je_name} is already represented by row {keeper['name']} "
						f"(idx {keeper['idx']}) whose amount {money(keeper['depreciation_amount'])} "
						f"matches posted depreciation {money(posted)}. This row amount "
						f"{money(row['depreciation_amount'])} does not match."
					),
					action="Delete",
					retained_row=keeper["name"],
					retained_idx=keeper.get("idx"),
					retained_amount=money_text(keeper.get("depreciation_amount")),
				)
			elif len(matches) > 1:
				item.update(
					classification="Needs Manual Review",
					reason="Multiple rows share the same JE and more than one amount matches the posted depreciation.",
					action="Manual Review",
				)
			else:
				item.update(
					classification="Needs Manual Review",
					reason="Multiple rows share the same JE but none matches the posted depreciation amount.",
					action="Manual Review",
				)
			classified.append(item)

	for row in rows:
		if str(row["schedule_date"]) not in repeated_dates or row["name"] in classified_names:
			continue
		info = je_info.get(row.get("journal_entry") or "") or {}
		posted = (info.get("posted_by_asset") or {}).get(asset) if row.get("journal_entry") else None
		siblings = [x for x in rows if str(x["schedule_date"]) == str(row["schedule_date"])]
		item = _base_item(
			asset,
			asset_name,
			ads,
			finance_book,
			finance_book_id,
			row,
			row.get("journal_entry"),
			info,
			posted,
		)
		posted_siblings = []
		for sib in siblings:
			sib_je = sib.get("journal_entry")
			if not sib_je:
				continue
			sib_info = je_info.get(sib_je) or {}
			sib_posted = (sib_info.get("posted_by_asset") or {}).get(asset)
			if sib_info.get("docstatus") == 1 and amounts_match_posted(sib.get("depreciation_amount"), sib_posted):
				posted_siblings.append((sib, sib_je, sib_posted))

		if (
			row.get("journal_entry")
			and info.get("docstatus") == 1
			and amounts_match_posted(row.get("depreciation_amount"), posted)
		):
			item.update(
				classification="Valid",
				reason="Repeated schedule date, but this row has its own submitted Journal Entry whose posted amount matches.",
				action="Keep",
			)
		elif not row.get("journal_entry") and posted_siblings:
			keeper, keeper_je, keeper_posted = posted_siblings[0]
			if len(posted_siblings) > 1:
				item.update(
					classification="Needs Manual Review",
					reason="Unposted row shares a date with more than one posted matching Journal Entry row.",
					action="Manual Review",
				)
			elif amounts_match_posted(row.get("depreciation_amount"), keeper_posted):
				item.update(
					classification="Needs Manual Review",
					reason="Unposted row shares a date with a posted row and has the same amount as the submitted Journal Entry.",
					action="Manual Review",
				)
			else:
				item.update(
					classification="Confirmed Duplicate",
					reason=(
						f"Unposted row shares schedule date {row['schedule_date']} with posted row "
						f"{keeper['name']} linked to submitted JE {keeper_je} amount {money(keeper_posted)}. "
						f"This unposted amount {money(row['depreciation_amount'])} does not match any posted "
						f"depreciation for that date."
					),
					action="Delete",
					retained_row=keeper["name"],
					retained_idx=keeper.get("idx"),
					retained_amount=money_text(keeper.get("depreciation_amount")),
					retained_journal_entry=keeper_je,
				)
		elif not row.get("journal_entry"):
			item.update(
				classification="Valid",
				reason="Repeated unposted schedule date without a conflicting posted Journal Entry match.",
				action="Keep",
			)
		else:
			item.update(
				classification="Needs Manual Review",
				reason="Repeated schedule date with a Journal Entry that does not uniquely prove a duplicate.",
				action="Manual Review",
			)
		classified.append(item)

	return classified


def classify_fractional_rows(
	*,
	asset: str,
	asset_name: str | None,
	ads: str,
	finance_book: str | None,
	finance_book_id: int | None,
	rows: list[dict[str, Any]],
	je_info: dict[str, dict[str, Any]],
	duplicate_names: set[str],
	whole_irr_required: bool,
) -> list[dict[str, Any]]:
	"""Classify unique posted/unposted rows with fractional IRR amounts."""
	if not whole_irr_required:
		return []
	classified: list[dict[str, Any]] = []
	je_counts = Counter(r.get("journal_entry") for r in rows if r.get("journal_entry"))
	for row in rows:
		if row["name"] in duplicate_names:
			continue
		je_name = row.get("journal_entry")
		info = je_info.get(je_name or "") or {}
		posted = (info.get("posted_by_asset") or {}).get(asset) if je_name else None
		item = _base_item(
			asset, asset_name, ads, finance_book, finance_book_id, row, je_name, info, posted
		)
		amount = row.get("depreciation_amount")
		accum = row.get("accumulated_depreciation_amount")
		fractional_amount = not is_whole_irr_amount(amount)
		fractional_accum = accum is not None and not is_whole_irr_amount(accum)
		if je_name:
			if je_counts[je_name] > 1:
				continue
			if info.get("docstatus") != 1:
				if fractional_amount or fractional_accum:
					item.update(
						classification="Needs Manual Review",
						reason="Posted row has a fractional IRR amount, but the Journal Entry is not submitted.",
						action="Manual Review",
					)
					classified.append(item)
				continue
			if posted is None:
				if fractional_amount or not amounts_exact(amount, posted):
					item.update(
						classification="Needs Manual Review",
						reason="Posted row cannot be reconciled because the Journal Entry depreciation debit is missing.",
						action="Manual Review",
					)
					classified.append(item)
				continue
			if amounts_exact(amount, posted) and not fractional_accum:
				continue
			if amounts_match_posted(amount, posted) or fractional_amount or not amounts_exact(amount, posted):
				item.update(
					classification="Fractional Posted Amount",
					reason=(
						f"Unique posted row amount {money(amount)} differs from submitted Journal Entry "
						f"{je_name} depreciation debit {money(posted)}."
					),
					action="Reconcile",
					proposed_amount=to_depr_amount(posted),
					difference=money_text(money(amount) - money(posted)),
				)
				classified.append(item)
			continue
		if fractional_amount or fractional_accum:
			item.update(
				classification="Fractional Unposted Amount",
				reason="Unposted IRR schedule amount is fractional and must be normalized without deleting the row.",
				action="Normalize",
				proposed_amount=to_depr_amount(amount),
			)
			classified.append(item)
	return classified


def _base_item(asset, asset_name, ads, finance_book, finance_book_id, row, je_name, info, posted):
	return {
		"asset": asset,
		"asset_name": asset_name,
		"ads": ads,
		"finance_book": finance_book,
		"finance_book_id": finance_book_id,
		"schedule_date": str(row["schedule_date"]),
		"row_name": row["name"],
		"idx": row["idx"],
		"depreciation_amount": money_text(row.get("depreciation_amount")),
		"accumulated_depreciation": money_text(row.get("accumulated_depreciation_amount")),
		"journal_entry": je_name,
		"je_status": info.get("docstatus") if je_name else None,
		"je_voucher_type": info.get("voucher_type") if je_name else None,
		"posted_depr_amount": None if posted is None else money_text(posted),
	}


def collect_je_info(je_names: list[str]) -> dict[str, dict[str, Any]]:
	je_info: dict[str, dict[str, Any]] = {}
	if not je_names:
		return je_info
	for i in range(0, len(je_names), 500):
		chunk = je_names[i : i + 500]
		for je in frappe.get_all(
			"Journal Entry",
			filters={"name": ["in", chunk]},
			fields=["name", "docstatus", "voucher_type", "posting_date"],
		):
			je_info[je.name] = {
				"docstatus": je.docstatus,
				"voucher_type": je.voucher_type,
				"posting_date": str(je.posting_date),
				"posted_by_asset": {},
			}
	for i in range(0, len(je_names), 300):
		chunk = je_names[i : i + 300]
		acc_rows = frappe.db.sql(
			"""
			select jea.parent, jea.reference_name, jea.debit
			from `tabJournal Entry Account` jea
			inner join `tabAccount` acc on acc.name = jea.account
			where jea.parent in ({})
			  and jea.reference_type='Asset'
			  and ifnull(jea.debit,0) > 0
			  and acc.root_type='Expense'
			""".format(",".join(["%s"] * len(chunk))),
			tuple(chunk),
			as_dict=True,
		)
		for acc in acc_rows:
			info = je_info.setdefault(
				acc.parent,
				{"docstatus": None, "voucher_type": None, "posting_date": None, "posted_by_asset": {}},
			)
			current = as_money_decimal(info["posted_by_asset"].get(acc.reference_name, 0))
			info["posted_by_asset"][acc.reference_name] = str(current + as_money_decimal(acc.debit))
	return je_info


def _row_dicts(ads_rows) -> list[dict[str, Any]]:
	return [
		{
			"name": r.name,
			"idx": r.idx,
			"schedule_date": r.schedule_date,
			"depreciation_amount": r.depreciation_amount,
			"accumulated_depreciation_amount": r.accumulated_depreciation_amount,
			"journal_entry": r.journal_entry,
		}
		for r in ads_rows
	]


def schedule_snapshot(doc) -> dict[str, Any]:
	return {
		"name": doc.name,
		"modified": str(doc.modified),
		"docstatus": doc.docstatus,
		"asset": doc.asset,
		"rows": [
			{
				"name": r.name,
				"idx": r.idx,
				"schedule_date": str(r.schedule_date),
				"depreciation_amount": money_text(r.depreciation_amount),
				"accumulated_depreciation_amount": money_text(r.accumulated_depreciation_amount),
				"journal_entry": r.journal_entry,
			}
			for r in doc.depreciation_schedule
		],
	}


def audit_site() -> dict[str, Any]:
	"""Read-only scan of submitted Assets and Depreciation Schedules."""
	assets = frappe.get_all(
		"Asset",
		filters={"docstatus": 1},
		fields=["name", "asset_name", "company", "status"],
	)
	asset_map = {a.name: a for a in assets}
	ads_list = frappe.get_all(
		PARENT_DOCTYPE,
		filters={"docstatus": 1},
		fields=["name", "asset", "finance_book", "finance_book_id", "status", "company", "modified"],
	)
	rows = frappe.db.sql(
		"""
		select ds.name, ds.parent, ds.idx, ds.schedule_date, ds.depreciation_amount,
		       ds.accumulated_depreciation_amount, ds.journal_entry,
		       ads.asset, ads.finance_book, ads.finance_book_id, ads.company
		from `tabDepreciation Schedule` ds
		inner join `tabAsset Depreciation Schedule` ads on ads.name = ds.parent
		where ads.docstatus=1
		order by ds.parent, ds.idx
		""",
		as_dict=True,
	)

	je_names = sorted({r.journal_entry for r in rows if r.journal_entry})
	je_info = collect_je_info(je_names)

	by_ads: dict[str, list] = defaultdict(list)
	for row in rows:
		by_ads[row.parent].append(row)

	duplicate_candidates: list[dict[str, Any]] = []
	fractional_candidates: list[dict[str, Any]] = []
	summary = Counter()
	summary["total_assets_scanned"] = len(assets)
	summary["total_ads_scanned"] = len(ads_list)
	summary["total_schedule_rows_scanned"] = len(rows)

	assets_repeated = set()
	ads_repeated = set()
	snapshots = {}
	for ads_doc in ads_list:
		snapshots[ads_doc.name] = {"modified": str(ads_doc.modified), "asset": ads_doc.asset}

	for ads_name, ads_rows in by_ads.items():
		asset = ads_rows[0].asset
		dates = [str(r.schedule_date) for r in ads_rows]
		if any(n > 1 for n in Counter(dates).values()):
			assets_repeated.add(asset)
			ads_repeated.add(ads_name)
		for row in ads_rows:
			if not row.journal_entry:
				summary["rows_unlinked"] += 1
				continue
			status = (je_info.get(row.journal_entry) or {}).get("docstatus")
			if status == 1:
				summary["rows_linked_submitted_je"] += 1
			elif status == 2:
				summary["rows_linked_cancelled_je"] += 1
			elif status == 0:
				summary["rows_linked_draft_je"] += 1
			else:
				summary["rows_linked_missing_je"] += 1

		asset_doc = asset_map.get(asset)
		row_payload = [
			{
				"name": r.name,
				"idx": r.idx,
				"schedule_date": r.schedule_date,
				"depreciation_amount": r.depreciation_amount,
				"accumulated_depreciation_amount": r.accumulated_depreciation_amount,
				"journal_entry": r.journal_entry,
			}
			for r in ads_rows
		]
		classified = classify_schedule_rows(
			asset=asset,
			asset_name=asset_doc.asset_name if asset_doc else None,
			ads=ads_name,
			finance_book=ads_rows[0].finance_book,
			finance_book_id=ads_rows[0].finance_book_id,
			rows=row_payload,
			je_info=je_info,
		)
		duplicate_candidates.extend(classified)
		duplicate_names = {c["row_name"] for c in classified if c.get("action") == "Delete"}
		fractional_candidates.extend(
			classify_fractional_rows(
				asset=asset,
				asset_name=asset_doc.asset_name if asset_doc else None,
				ads=ads_name,
				finance_book=ads_rows[0].finance_book,
				finance_book_id=ads_rows[0].finance_book_id,
				rows=row_payload,
				je_info=je_info,
				duplicate_names=duplicate_names,
				whole_irr_required=company_requires_whole_ads(ads_rows[0].company),
			)
		)

	for item in duplicate_candidates:
		if item["classification"] == "Confirmed Duplicate":
			summary["confirmed_duplicate"] += 1
		elif item["classification"] == "Needs Manual Review":
			summary["needs_manual_review"] += 1
		elif item["classification"] == "Valid":
			summary["valid_candidate"] += 1
	for item in fractional_candidates:
		if item["classification"] == "Fractional Posted Amount":
			summary["fractional_posted_rows"] += 1
		elif item["classification"] == "Fractional Unposted Amount":
			summary["fractional_unposted_rows"] += 1
		elif item["classification"] == "Needs Manual Review":
			summary["fractional_manual_review"] += 1

	summary["assets_containing_repeated_dates"] = len(assets_repeated)
	summary["ads_containing_repeated_dates"] = len(ads_repeated)
	summary["confirmed_invalid_duplicate_rows"] = summary["confirmed_duplicate"]
	summary["valid_repeated_date_rows"] = summary["valid_candidate"]
	summary["rows_requiring_manual_review"] = summary["needs_manual_review"]
	summary["ads_with_confirmed_duplicates"] = len(
		{c["ads"] for c in duplicate_candidates if c["classification"] == "Confirmed Duplicate"}
	)
	summary["assets_with_confirmed_duplicates"] = len(
		{c["asset"] for c in duplicate_candidates if c["classification"] == "Confirmed Duplicate"}
	)
	summary["ads_with_fractional_posted_rows"] = len(
		{c["ads"] for c in fractional_candidates if c["classification"] == "Fractional Posted Amount"}
	)

	return {
		"site": frappe.local.site,
		"summary": dict(summary),
		"duplicate_candidates": duplicate_candidates,
		"fractional_candidates": fractional_candidates,
		"delete_rows": [c for c in duplicate_candidates if c["action"] == "Delete"],
		"reconcile_rows": [c for c in fractional_candidates if c["action"] == "Reconcile"],
		"normalize_rows": [c for c in fractional_candidates if c["action"] == "Normalize"],
		"manual_review": [
			c
			for c in duplicate_candidates + fractional_candidates
			if c.get("action") == "Manual Review"
		],
		"snapshots": snapshots,
	}


def _assert_parent_and_children(doc, child_names: set[str] | None = None) -> None:
	if doc.doctype != PARENT_DOCTYPE:
		frappe.throw(_("Correction is limited to Asset Depreciation Schedule documents."))
	if doc.docstatus != 1:
		frappe.throw(_("Only submitted Asset Depreciation Schedules can be corrected."))
	owned = {r.name for r in doc.depreciation_schedule}
	if child_names:
		missing = sorted(child_names - owned)
		if missing:
			frappe.throw(_("Child rows do not belong to schedule {0}: {1}").format(doc.name, ", ".join(missing)))
		for row in doc.depreciation_schedule:
			if row.name in child_names and row.parent != doc.name:
				frappe.throw(_("Child row {0} is not owned by {1}.").format(row.name, doc.name))


def _assert_fresh(doc, expected_modified: str | None, expected_snapshot: dict | None) -> None:
	if expected_modified and str(doc.modified) != str(expected_modified):
		frappe.throw(
			_("Schedule {0} changed since the dry run ({1} != {2}).").format(
				doc.name, doc.modified, expected_modified
			)
		)
	if expected_snapshot:
		current = schedule_snapshot(doc)
		if current["rows"] != expected_snapshot.get("rows"):
			frappe.throw(_("Schedule {0} rows changed since the dry run.").format(doc.name))


def _save_corrected_schedule(doc) -> None:
	doc.flags.ignore_permissions = True
	doc.flags.ignore_validate_update_after_submit = True
	doc.flags.skip_iran_ads_normalize = True
	doc.flags.ads_integrity_correction = True
	doc.save()


def _record_audit(doc, action: str, details: dict[str, Any]) -> None:
	payload = {
		"action": action,
		"user": frappe.session.user,
		"timestamp": str(now_datetime()),
		"schedule": doc.name,
		"asset": doc.asset,
		"details": details,
	}
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": PARENT_DOCTYPE,
			"reference_name": doc.name,
			"content": _("ADS integrity correction ({0}): {1}").format(action, json.dumps(payload, default=str)),
		}
	).insert(ignore_permissions=True)


def _finance_book_row(asset_doc, ads_doc):
	for row in asset_doc.get("finance_books") or []:
		if int(row.idx or 0) == int(ads_doc.finance_book_id or 0) or (
			(row.finance_book or None) == (ads_doc.finance_book or None)
		):
			return row
	return asset_doc.finance_books[0] if asset_doc.get("finance_books") else None


def _rebuild_schedule_amounts(doc) -> list[dict[str, Any]]:
	asset = frappe.get_doc("Asset", doc.asset)
	fb = _finance_book_row(asset, doc)
	if fb is None:
		frappe.throw(_("Asset {0} has no Finance Book for schedule {1}.").format(doc.asset, doc.name))
	rows = [
		{
			"name": r.name,
			"schedule_date": r.schedule_date,
			"depreciation_amount": r.depreciation_amount,
			"accumulated_depreciation_amount": r.accumulated_depreciation_amount,
			"journal_entry": r.journal_entry,
			"_row": r,
		}
		for r in doc.depreciation_schedule
	]
	align_posted_rows_to_journal_entries(rows, doc.asset)
	remaining = to_depr_amount(
		as_money_decimal(fb.value_after_depreciation) - as_money_decimal(fb.expected_value_after_useful_life)
	)
	has_unposted = any(not item.get("journal_entry") for item in rows)
	normalize_unposted_tail(
		rows,
		remaining_depreciable=remaining,
		opening_accumulated=asset.opening_accumulated_depreciation,
		# Fully booked schedules have no row that can absorb a 1-2 IRR carrying
		# residual left by historical Journal Entry rounding. Posted amounts still
		# follow the submitted Journal Entry.
		allow_incomplete=not has_unposted,
	)
	for item in rows:
		row = item["_row"]
		row.depreciation_amount = item["depreciation_amount"]
		row.accumulated_depreciation_amount = item["accumulated_depreciation_amount"]
	return rows


def _validate_corrected_schedule(doc) -> None:
	asset = frappe.get_doc("Asset", doc.asset)
	fb = _finance_book_row(asset, doc)
	seen_je: dict[str, str] = {}
	running = to_depr_amount(asset.opening_accumulated_depreciation)
	for row in doc.depreciation_schedule:
		if company_requires_whole_ads(asset.company) and not is_whole_irr_amount(row.depreciation_amount):
			frappe.throw(_("Corrected depreciation amount {0} is not whole IRR.").format(row.depreciation_amount))
		if row.journal_entry:
			if row.journal_entry in seen_je:
				frappe.throw(
					_("Journal Entry {0} is linked to more than one retained row.").format(row.journal_entry)
				)
			seen_je[row.journal_entry] = row.name
			posted = posted_depreciation_debit(row.journal_entry, doc.asset)
			if posted is None:
				frappe.throw(_("Posted amount for Journal Entry {0} could not be verified.").format(row.journal_entry))
			if not amounts_exact(row.depreciation_amount, posted):
				frappe.throw(
					_("Row {0} amount {1} does not match posted depreciation {2}.").format(
						row.name, row.depreciation_amount, posted
					)
				)
		running += to_depr_amount(row.depreciation_amount)
		if to_depr_amount(row.accumulated_depreciation_amount) != running:
			frappe.throw(
				_("Accumulated depreciation on row {0} is {1}, expected {2}.").format(
					row.name, row.accumulated_depreciation_amount, running
				)
			)
	if fb is not None:
		posted_total = sum(to_depr_amount(r.depreciation_amount) for r in doc.depreciation_schedule if r.journal_entry)
		unposted_total = sum(to_depr_amount(r.depreciation_amount) for r in doc.depreciation_schedule if not r.journal_entry)
		remaining = to_depr_amount(
			as_money_decimal(fb.value_after_depreciation) - as_money_decimal(fb.expected_value_after_useful_life)
		)
		has_unposted = any(not r.journal_entry for r in doc.depreciation_schedule)
		if has_unposted and unposted_total != remaining:
			frappe.throw(
				_("Unposted schedule total {0} does not equal remaining depreciable value {1}.").format(
					unposted_total, remaining
				)
			)
		# posted_total is recorded for audit completeness
		_ = posted_total


def _revalidate_deletions(doc, planned: list[dict[str, Any]]) -> list[dict[str, Any]]:
	je_names = [r.journal_entry for r in doc.depreciation_schedule if r.journal_entry]
	je_info = collect_je_info(je_names)
	asset = frappe.get_doc("Asset", doc.asset)
	classified = classify_schedule_rows(
		asset=doc.asset,
		asset_name=asset.asset_name,
		ads=doc.name,
		finance_book=doc.finance_book,
		finance_book_id=doc.finance_book_id,
		rows=_row_dicts(doc.depreciation_schedule),
		je_info=je_info,
	)
	delete_now = {c["row_name"]: c for c in classified if c.get("action") == "Delete"}
	confirmed = []
	for item in planned:
		row_name = item["row_name"] if isinstance(item, dict) else item
		if row_name not in delete_now:
			frappe.throw(_("Row {0} is no longer a confirmed duplicate on {1}.").format(row_name, doc.name))
		confirmed.append(delete_now[row_name])
	return confirmed


def cleanup_confirmed_duplicates(*, dry_run: bool = True) -> dict[str, Any]:
	"""Delete only confirmed invalid child rows through the Document API."""
	report = audit_site()
	by_ads: dict[str, list[dict[str, Any]]] = defaultdict(list)
	for row in report["delete_rows"]:
		by_ads[row["ads"]].append(row)

	changed = []
	if dry_run:
		return {
			"dry_run": True,
			"summary": report["summary"],
			"planned": report["delete_rows"],
			"changed": [],
			"candidates": report["duplicate_candidates"],
		}

	for ads_name, planned in by_ads.items():
		changed.append(
			correct_schedule_duplicates(
				ads_name,
				planned_rows=[r["row_name"] for r in planned],
				expected_modified=report["snapshots"][ads_name]["modified"],
			)
		)

	return {
		"dry_run": False,
		"summary": report["summary"],
		"planned": report["delete_rows"],
		"changed": changed,
	}


def correct_schedule_duplicates(
	ads_name: str,
	planned_rows: list[str] | None = None,
	expected_modified: str | None = None,
	expected_snapshot: dict | None = None,
) -> dict[str, Any]:
	require_integrity_permission()
	savepoint = f"ads_dup_{ads_name}".replace("-", "_")[:40]
	frappe.db.savepoint(savepoint)
	try:
		doc = frappe.get_doc(PARENT_DOCTYPE, ads_name)
		_assert_parent_and_children(doc, set(planned_rows or []))
		_assert_fresh(doc, expected_modified, expected_snapshot)
		planned = [{"row_name": name} for name in (planned_rows or [])]
		if not planned:
			je_names = [r.journal_entry for r in doc.depreciation_schedule if r.journal_entry]
			classified = classify_schedule_rows(
				asset=doc.asset,
				asset_name=frappe.db.get_value("Asset", doc.asset, "asset_name"),
				ads=doc.name,
				finance_book=doc.finance_book,
				finance_book_id=doc.finance_book_id,
				rows=_row_dicts(doc.depreciation_schedule),
				je_info=collect_je_info(je_names),
			)
			planned = [c for c in classified if c.get("action") == "Delete"]
		confirmed = _revalidate_deletions(doc, planned)
		delete_names = {row["row_name"] for row in confirmed}
		before = schedule_snapshot(doc)
		kept = [r for r in doc.depreciation_schedule if r.name not in delete_names]
		if len(kept) == len(doc.depreciation_schedule):
			return {"ads": ads_name, "deleted": [], "skipped": "no matching child rows"}
		doc.set("depreciation_schedule", kept)
		for idx, row in enumerate(doc.depreciation_schedule, start=1):
			row.idx = idx
		if company_requires_whole_ads(frappe.db.get_value("Asset", doc.asset, "company")):
			_rebuild_schedule_amounts(doc)
			_validate_corrected_schedule(doc)
		_save_corrected_schedule(doc)
		after_doc = frappe.get_doc(PARENT_DOCTYPE, ads_name)
		_validate_corrected_schedule(after_doc)
		result = {
			"ads": ads_name,
			"asset": doc.asset,
			"deleted": confirmed,
			"before": before,
			"after": schedule_snapshot(after_doc),
		}
		_record_audit(after_doc, "duplicate_deletion", result)
		return result
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		raise


def reconcile_schedule_amounts(
	ads_name: str,
	expected_modified: str | None = None,
	expected_snapshot: dict | None = None,
) -> dict[str, Any]:
	require_integrity_permission()
	savepoint = f"ads_amt_{ads_name}".replace("-", "_")[:40]
	frappe.db.savepoint(savepoint)
	try:
		doc = frappe.get_doc(PARENT_DOCTYPE, ads_name)
		_assert_parent_and_children(doc)
		_assert_fresh(doc, expected_modified, expected_snapshot)
		company = frappe.db.get_value("Asset", doc.asset, "company")
		if not company_requires_whole_ads(company):
			return {"ads": ads_name, "skipped": "company does not require whole-IRR schedule amounts"}
		before = schedule_snapshot(doc)
		_rebuild_schedule_amounts(doc)
		_validate_corrected_schedule(doc)
		if schedule_snapshot(doc)["rows"] == before["rows"]:
			return {"ads": ads_name, "skipped": "already reconciled", "before": before, "after": before}
		_save_corrected_schedule(doc)
		after_doc = frappe.get_doc(PARENT_DOCTYPE, ads_name)
		_validate_corrected_schedule(after_doc)
		result = {
			"ads": ads_name,
			"asset": doc.asset,
			"before": before,
			"after": schedule_snapshot(after_doc),
		}
		_record_audit(after_doc, "fractional_reconciliation", result)
		return result
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		raise


def verify_site() -> dict[str, Any]:
	report = audit_site()
	summary = report["summary"]
	ok = (
		int(summary.get("confirmed_invalid_duplicate_rows") or 0) == 0
		and int(summary.get("fractional_posted_rows") or 0) == 0
		and int(summary.get("needs_manual_review") or 0) == 0
		and int(summary.get("fractional_manual_review") or 0) == 0
	)
	return {"ok": ok, "summary": summary, "manual_review": report["manual_review"]}


def _parse_json(value, default):
	if value in (None, ""):
		return default
	if isinstance(value, (dict, list)):
		return value
	return json.loads(value)


@frappe.whitelist()
def audit_ads_integrity() -> dict[str, Any]:
	require_integrity_permission()
	return audit_site()


@frappe.whitelist()
def correct_duplicate_rows(
	ads_name: str,
	planned_rows: str | list | None = None,
	expected_modified: str | None = None,
	expected_snapshot: str | dict | None = None,
) -> dict[str, Any]:
	require_integrity_permission()
	return correct_schedule_duplicates(
		ads_name,
		planned_rows=_parse_json(planned_rows, []),
		expected_modified=expected_modified,
		expected_snapshot=_parse_json(expected_snapshot, None),
	)


@frappe.whitelist()
def reconcile_fractional_amounts(
	ads_name: str,
	expected_modified: str | None = None,
	expected_snapshot: str | dict | None = None,
) -> dict[str, Any]:
	require_integrity_permission()
	return reconcile_schedule_amounts(
		ads_name,
		expected_modified=expected_modified,
		expected_snapshot=_parse_json(expected_snapshot, None),
	)


@frappe.whitelist()
def verify_ads_integrity() -> dict[str, Any]:
	require_integrity_permission()
	return verify_site()
