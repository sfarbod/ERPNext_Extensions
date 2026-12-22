# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Detect and remove confirmed duplicate Asset Depreciation Schedule rows.

A repeated schedule date is not an error by itself. A row is an invalid
duplicate only when accounting evidence shows it does not represent the
posted depreciation transaction.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

import frappe
from frappe.utils import flt

AMOUNT_TOLERANCE = 0.015


def money(value) -> float:
	return flt(value, 2)


def amounts_match(left, right) -> bool:
	if left is None or right is None:
		return False
	return abs(money(left) - money(right)) < AMOUNT_TOLERANCE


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
	"""Return candidate classifications for one submitted schedule."""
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
		matches = [r for r in group if amounts_match(r.get("depreciation_amount"), posted)]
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
			if sib_info.get("docstatus") == 1 and amounts_match(sib.get("depreciation_amount"), sib_posted):
				posted_siblings.append((sib, sib_je, sib_posted))

		if (
			row.get("journal_entry")
			and info.get("docstatus") == 1
			and amounts_match(row.get("depreciation_amount"), posted)
		):
			item.update(
				classification="Valid",
				reason="Repeated schedule date, but this row has its own submitted Journal Entry whose posted amount matches.",
				action="Keep",
			)
		elif not row.get("journal_entry") and posted_siblings:
			keeper, keeper_je, keeper_posted = posted_siblings[0]
			if amounts_match(row.get("depreciation_amount"), keeper_posted):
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
		"depreciation_amount": money(row.get("depreciation_amount")),
		"accumulated_depreciation": money(row.get("accumulated_depreciation_amount")),
		"journal_entry": je_name,
		"je_status": info.get("docstatus") if je_name else None,
		"je_voucher_type": info.get("voucher_type") if je_name else None,
		"posted_depr_amount": posted,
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
			info["posted_by_asset"][acc.reference_name] = money(
				flt(info["posted_by_asset"].get(acc.reference_name, 0)) + flt(acc.debit)
			)
	return je_info


def audit_site() -> dict[str, Any]:
	"""Read-only scan of submitted Assets and Depreciation Schedules."""
	assets = frappe.get_all(
		"Asset",
		filters={"docstatus": 1},
		fields=["name", "asset_name", "company", "status"],
	)
	asset_map = {a.name: a for a in assets}
	ads_list = frappe.get_all(
		"Asset Depreciation Schedule",
		filters={"docstatus": 1},
		fields=["name", "asset", "finance_book", "finance_book_id", "status", "company"],
	)
	rows = frappe.db.sql(
		"""
		select ds.name, ds.parent, ds.idx, ds.schedule_date, ds.depreciation_amount,
		       ds.accumulated_depreciation_amount, ds.journal_entry,
		       ads.asset, ads.finance_book, ads.finance_book_id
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

	candidates: list[dict[str, Any]] = []
	summary = Counter()
	summary["total_assets_scanned"] = len(assets)
	summary["total_ads_scanned"] = len(ads_list)
	summary["total_schedule_rows_scanned"] = len(rows)

	assets_repeated = set()
	ads_repeated = set()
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
		classified = classify_schedule_rows(
			asset=asset,
			asset_name=asset_doc.asset_name if asset_doc else None,
			ads=ads_name,
			finance_book=ads_rows[0].finance_book,
			finance_book_id=ads_rows[0].finance_book_id,
			rows=[
				{
					"name": r.name,
					"idx": r.idx,
					"schedule_date": r.schedule_date,
					"depreciation_amount": r.depreciation_amount,
					"accumulated_depreciation_amount": r.accumulated_depreciation_amount,
					"journal_entry": r.journal_entry,
				}
				for r in ads_rows
			],
			je_info=je_info,
		)
		candidates.extend(classified)

	for item in candidates:
		if item["classification"] == "Confirmed Duplicate":
			summary["confirmed_duplicate"] += 1
		elif item["classification"] == "Needs Manual Review":
			summary["needs_manual_review"] += 1
		elif item["classification"] == "Valid":
			summary["valid_candidate"] += 1

	summary["assets_containing_repeated_dates"] = len(assets_repeated)
	summary["ads_containing_repeated_dates"] = len(ads_repeated)
	summary["confirmed_invalid_duplicate_rows"] = summary["confirmed_duplicate"]
	summary["valid_repeated_date_rows"] = summary["valid_candidate"]
	summary["rows_requiring_manual_review"] = summary["needs_manual_review"]
	summary["ads_with_confirmed_duplicates"] = len(
		{c["ads"] for c in candidates if c["classification"] == "Confirmed Duplicate"}
	)
	summary["assets_with_confirmed_duplicates"] = len(
		{c["asset"] for c in candidates if c["classification"] == "Confirmed Duplicate"}
	)

	return {
		"site": frappe.local.site,
		"summary": dict(summary),
		"candidates": candidates,
		"delete_rows": [c for c in candidates if c["action"] == "Delete"],
	}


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
			"candidates": report["candidates"],
		}

	for ads_name, planned in by_ads.items():
		changed.append(_delete_rows_via_document(ads_name, planned))

	return {
		"dry_run": False,
		"summary": report["summary"],
		"planned": report["delete_rows"],
		"changed": changed,
	}


def _delete_rows_via_document(ads_name: str, planned: list[dict[str, Any]]) -> dict[str, Any]:
	delete_names = {row["row_name"] for row in planned}
	doc = frappe.get_doc("Asset Depreciation Schedule", ads_name)
	before = [
		{
			"name": r.name,
			"idx": r.idx,
			"schedule_date": str(r.schedule_date),
			"depreciation_amount": money(r.depreciation_amount),
			"accumulated_depreciation_amount": money(r.accumulated_depreciation_amount),
			"journal_entry": r.journal_entry,
		}
		for r in doc.depreciation_schedule
	]
	kept = [r for r in doc.depreciation_schedule if r.name not in delete_names]
	if len(kept) == len(doc.depreciation_schedule):
		return {"ads": ads_name, "deleted": [], "skipped": "no matching child rows"}

	doc.set("depreciation_schedule", kept)
	for idx, row in enumerate(doc.depreciation_schedule, start=1):
		row.idx = idx
	doc.flags.ignore_permissions = True
	doc.flags.ignore_validate_update_after_submit = True
	doc.flags.skip_iran_ads_normalize = True
	doc.save()

	after = [
		{
			"name": r.name,
			"idx": r.idx,
			"schedule_date": str(r.schedule_date),
			"depreciation_amount": money(r.depreciation_amount),
			"accumulated_depreciation_amount": money(r.accumulated_depreciation_amount),
			"journal_entry": r.journal_entry,
		}
		for r in frappe.get_doc("Asset Depreciation Schedule", ads_name).depreciation_schedule
	]
	return {
		"ads": ads_name,
		"asset": doc.asset,
		"deleted": planned,
		"before": before,
		"after": after,
	}
