# Copyright (c) 2026, ERPNext Extensions contributors
"""Read-only inventory helpers for Finance Book Migration."""

from __future__ import annotations

from typing import Any

import frappe
from frappe.utils import flt


def _null_fb_sql(alias: str = "finance_book") -> str:
	return f"(IFNULL({alias}, '') = '' OR {alias} IS NULL)"


def company_default_finance_book(company: str) -> str | None:
	return frappe.db.get_value("Company", company, "default_finance_book")


def finance_book_exists(name: str) -> bool:
	return bool(frappe.db.exists("Finance Book", name))


def count_gl_active(
	company: str,
	finance_book: str,
	*,
	from_date: str | None = None,
	to_date: str | None = None,
) -> dict[str, Any]:
	conds = [
		"company = %(company)s",
		"finance_book = %(fb)s",
		"IFNULL(is_cancelled, 0) = 0",
	]
	params: dict[str, Any] = {"company": company, "fb": finance_book}
	if from_date:
		conds.append("posting_date >= %(from_date)s")
		params["from_date"] = from_date
	if to_date:
		conds.append("posting_date <= %(to_date)s")
		params["to_date"] = to_date
	where = " AND ".join(conds)
	row = frappe.db.sql(
		f"""
		SELECT
			COUNT(*) AS n,
			COALESCE(SUM(debit), 0) AS debit,
			COALESCE(SUM(credit), 0) AS credit,
			COUNT(DISTINCT voucher_no) AS vouchers
		FROM `tabGL Entry`
		WHERE {where}
		""",
		params,
		as_dict=True,
	)[0]
	return {
		"active_gl_rows": int(row.n or 0),
		"active_debit": flt(row.debit),
		"active_credit": flt(row.credit),
		"active_voucher_count": int(row.vouchers or 0),
	}


def list_journal_entries(
	company: str,
	finance_book: str,
	*,
	from_date: str | None = None,
	to_date: str | None = None,
	voucher_nos: list[str] | None = None,
) -> list[dict[str, Any]]:
	conds = [
		"je.company = %(company)s",
		"je.finance_book = %(fb)s",
		"je.docstatus < 2",
	]
	params: dict[str, Any] = {"company": company, "fb": finance_book}
	if from_date:
		conds.append("je.posting_date >= %(from_date)s")
		params["from_date"] = from_date
	if to_date:
		conds.append("je.posting_date <= %(to_date)s")
		params["to_date"] = to_date
	if voucher_nos:
		conds.append("je.name IN %(voucher_nos)s")
		params["voucher_nos"] = tuple(voucher_nos)

	where = " AND ".join(conds)
	rows = frappe.db.sql(
		f"""
		SELECT
			je.name,
			je.docstatus,
			je.posting_date,
			je.voucher_type,
			je.company,
			je.finance_book,
			je.total_debit,
			je.total_credit,
			je.user_remark,
			(
				SELECT COUNT(*) FROM `tabGL Entry` gle
				WHERE gle.voucher_type = 'Journal Entry'
				  AND gle.voucher_no = je.name
				  AND IFNULL(gle.is_cancelled, 0) = 0
			) AS active_gl_count,
			(
				SELECT COALESCE(SUM(gle.debit), 0) FROM `tabGL Entry` gle
				WHERE gle.voucher_type = 'Journal Entry'
				  AND gle.voucher_no = je.name
				  AND IFNULL(gle.is_cancelled, 0) = 0
			) AS active_debit,
			(
				SELECT COALESCE(SUM(gle.credit), 0) FROM `tabGL Entry` gle
				WHERE gle.voucher_type = 'Journal Entry'
				  AND gle.voucher_no = je.name
				  AND IFNULL(gle.is_cancelled, 0) = 0
			) AS active_credit
		FROM `tabJournal Entry` je
		WHERE {where}
		ORDER BY je.posting_date, je.name
		""",
		params,
		as_dict=True,
	)
	out = []
	for r in rows:
		out.append(
			{
				"name": r.name,
				"doctype": "Journal Entry",
				"docstatus": int(r.docstatus or 0),
				"posting_date": str(r.posting_date) if r.posting_date else None,
				"voucher_type": r.voucher_type,
				"company": r.company,
				"finance_book": r.finance_book,
				"total_debit": flt(r.total_debit),
				"total_credit": flt(r.total_credit),
				"user_remark": (r.user_remark or "")[:240],
				"active_gl_count": int(r.active_gl_count or 0),
				"active_debit": flt(r.active_debit),
				"active_credit": flt(r.active_credit),
				"lifecycle": "db_set_finance_book_then_ral",
				"is_depreciation": (r.voucher_type or "") == "Depreciation Entry"
				or "استهلاک" in (r.user_remark or ""),
				"is_revaluation": "تسعیر" in (r.user_remark or "")
				or "revalu" in (r.user_remark or "").lower(),
			}
		)
	return out


def list_asset_finance_books(company: str, finance_book: str) -> list[dict[str, Any]]:
	rows = frappe.db.sql(
		"""
		SELECT afb.name, afb.parent AS asset, afb.finance_book,
			afb.idx, a.asset_name, a.status, a.docstatus, a.company
		FROM `tabAsset Finance Book` afb
		INNER JOIN `tabAsset` a ON a.name = afb.parent
		WHERE a.company = %(company)s
		  AND afb.finance_book = %(fb)s
		ORDER BY a.name, afb.idx
		""",
		{"company": company, "fb": finance_book},
		as_dict=True,
	)
	return [
		{
			"name": r.name,
			"doctype": "Asset Finance Book",
			"asset": r.asset,
			"asset_name": r.asset_name,
			"asset_status": r.status,
			"asset_docstatus": int(r.docstatus or 0),
			"finance_book": r.finance_book,
			"idx": int(r.idx or 0),
			"lifecycle": "db_set_finance_book_empty",
		}
		for r in rows
	]


def list_asset_depreciation_schedules(company: str, finance_book: str) -> list[dict[str, Any]]:
	rows = frappe.db.sql(
		"""
		SELECT ads.name, ads.asset, ads.finance_book, ads.docstatus,
			ads.status, a.company, a.asset_name
		FROM `tabAsset Depreciation Schedule` ads
		INNER JOIN `tabAsset` a ON a.name = ads.asset
		WHERE a.company = %(company)s
		  AND ads.finance_book = %(fb)s
		ORDER BY ads.asset, ads.name
		""",
		{"company": company, "fb": finance_book},
		as_dict=True,
	)
	return [
		{
			"name": r.name,
			"doctype": "Asset Depreciation Schedule",
			"asset": r.asset,
			"asset_name": r.asset_name,
			"docstatus": int(r.docstatus or 0),
			"status": r.status,
			"finance_book": r.finance_book,
			"lifecycle": "db_set_finance_book_empty",
		}
		for r in rows
	]


def list_asset_value_adjustments(company: str, finance_book: str) -> list[dict[str, Any]]:
	rows = frappe.db.sql(
		"""
		SELECT name, asset, finance_book, docstatus, company,
			date, journal_entry, difference_amount
		FROM `tabAsset Value Adjustment`
		WHERE company = %(company)s
		  AND finance_book = %(fb)s
		ORDER BY name
		""",
		{"company": company, "fb": finance_book},
		as_dict=True,
	)
	return [
		{
			"name": r.name,
			"doctype": "Asset Value Adjustment",
			"asset": r.asset,
			"docstatus": int(r.docstatus or 0),
			"finance_book": r.finance_book,
			"date": str(r.date) if r.date else None,
			"journal_entry": r.journal_entry,
			"difference_amount": flt(r.difference_amount),
			"lifecycle": "db_set_finance_book_empty",
		}
		for r in rows
	]


def list_reference_counts(company: str, finance_book: str) -> dict[str, int]:
	"""Counts of remaining references (any docstatus) for deletion eligibility."""
	return {
		"gl_entry_any": int(
			frappe.db.sql(
				"""
				SELECT COUNT(*) FROM `tabGL Entry`
				WHERE company=%s AND finance_book=%s
				""",
				(company, finance_book),
			)[0][0]
		),
		"journal_entry_any": int(
			frappe.db.count("Journal Entry", {"company": company, "finance_book": finance_book})
		),
		"asset_finance_book": int(
			frappe.db.sql(
				"""
				SELECT COUNT(*) FROM `tabAsset Finance Book` afb
				INNER JOIN `tabAsset` a ON a.name = afb.parent
				WHERE a.company=%s AND afb.finance_book=%s
				""",
				(company, finance_book),
			)[0][0]
		),
		"asset_depreciation_schedule": int(
			frappe.db.sql(
				"""
				SELECT COUNT(*) FROM `tabAsset Depreciation Schedule` ads
				INNER JOIN `tabAsset` a ON a.name = ads.asset
				WHERE a.company=%s AND ads.finance_book=%s
				""",
				(company, finance_book),
			)[0][0]
		),
		"asset_value_adjustment": int(
			frappe.db.count(
				"Asset Value Adjustment", {"company": company, "finance_book": finance_book}
			)
		),
		"company_default": int(
			frappe.db.count("Company", {"name": company, "default_finance_book": finance_book})
		),
	}


def build_inventory(
	company: str,
	source_finance_book: str,
	*,
	from_date: str | None = None,
	to_date: str | None = None,
	voucher_nos: list[str] | None = None,
	include_config: bool = True,
) -> dict[str, Any]:
	gl = count_gl_active(
		company, source_finance_book, from_date=from_date, to_date=to_date
	)
	jes = list_journal_entries(
		company,
		source_finance_book,
		from_date=from_date,
		to_date=to_date,
		voucher_nos=voucher_nos,
	)
	afb = list_asset_finance_books(company, source_finance_book) if include_config else []
	ads = (
		list_asset_depreciation_schedules(company, source_finance_book)
		if include_config
		else []
	)
	ava = list_asset_value_adjustments(company, source_finance_book) if include_config else []
	refs = list_reference_counts(company, source_finance_book)

	submitted = [j for j in jes if j["docstatus"] == 1]
	draft = [j for j in jes if j["docstatus"] == 0]
	dep = [j for j in jes if j["is_depreciation"]]
	rev = [j for j in jes if j["is_revaluation"]]

	blockers: list[str] = []
	if not finance_book_exists(source_finance_book):
		blockers.append(f"Finance Book '{source_finance_book}' does not exist")
	default_fb = company_default_finance_book(company)
	if default_fb == source_finance_book:
		blockers.append(
			f"Company.default_finance_book is still '{source_finance_book}' — clear before execute"
		)

	# Overlap risk: assets that already have an empty-FB AFB row + مالی AFB
	overlap = 0
	if afb:
		asset_names = list({r["asset"] for r in afb})
		if asset_names:
			overlap = int(
				frappe.db.sql(
					"""
					SELECT COUNT(DISTINCT afb.parent)
					FROM `tabAsset Finance Book` afb
					WHERE afb.parent IN %(assets)s
					  AND IFNULL(afb.finance_book, '') = ''
					""",
					{"assets": tuple(asset_names)},
				)[0][0]
			)
	if overlap:
		blockers.append(
			f"{overlap} asset(s) already have an empty Finance Book AFB row; "
			"clearing مالی AFB may create duplicate empty rows — review manually"
		)

	plan_steps: list[dict[str, Any]] = []
	if include_config:
		plan_steps.append(
			{
				"phase": "config",
				"action": "clear_asset_finance_book",
				"count": len(afb),
				"description": "Set Asset Finance Book.finance_book to empty for matching rows",
			}
		)
		plan_steps.append(
			{
				"phase": "config",
				"action": "clear_asset_depreciation_schedule",
				"count": len(ads),
				"description": "Set Asset Depreciation Schedule.finance_book to empty",
			}
		)
		plan_steps.append(
			{
				"phase": "config",
				"action": "clear_asset_value_adjustment",
				"count": len(ava),
				"description": "Set Asset Value Adjustment.finance_book to empty",
			}
		)
	plan_steps.append(
		{
			"phase": "voucher",
			"action": "clear_journal_entry_finance_book",
			"count": len(jes),
			"description": "db_set Journal Entry.finance_book to empty (docstatus 0/1)",
		}
	)
	plan_steps.append(
		{
			"phase": "ral",
			"action": "repost_accounting_ledger",
			"count": len(submitted),
			"description": "Repost Accounting Ledger for submitted JEs to regenerate GL without Finance Book",
		}
	)

	return {
		"company": company,
		"source_finance_book": source_finance_book,
		"target_finance_book": "",
		"company_default_finance_book": default_fb or "",
		"filters": {
			"from_date": from_date,
			"to_date": to_date,
			"voucher_nos": voucher_nos,
			"include_config": include_config,
		},
		"gl_summary": gl,
		"journal_entries": {
			"total": len(jes),
			"submitted": len(submitted),
			"draft": len(draft),
			"depreciation_entry": len(dep),
			"revaluation_like": len(rev),
			"items": jes,
		},
		"asset_finance_books": {"total": len(afb), "items": afb},
		"asset_depreciation_schedules": {"total": len(ads), "items": ads},
		"asset_value_adjustments": {"total": len(ava), "items": ava},
		"reference_counts": refs,
		"plan_steps": plan_steps,
		"blockers": blockers,
		"deletion_eligibility": {
			"finance_book": source_finance_book,
			"can_delete_now": all(v == 0 for v in refs.values()),
			"recommendation": (
				"Disable Finance Book (do not delete) while cancelled GL / historical "
				"references may still name it. Delete only after reference_counts are all zero."
			),
			"note": "Cancelled GL Entry rows may retain finance_book even after RAL of active rows.",
		},
		"expected_amounts": {
			"before_active_debit": gl["active_debit"],
			"before_active_credit": gl["active_credit"],
			"after_active_debit_on_source_fb": 0,
			"after_active_credit_on_source_fb": 0,
			"amounts_preserved_on_vouchers": True,
		},
	}
