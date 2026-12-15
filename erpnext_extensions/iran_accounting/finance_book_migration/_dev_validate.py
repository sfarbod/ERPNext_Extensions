# Copyright (c) 2026, ERPNext Extensions contributors
"""Development-only validation helpers for Finance Book Migration.

Run via: bench --site development.localhost execute \\
  erpnext_extensions.iran_accounting.finance_book_migration._dev_validate.run_all
"""

from __future__ import annotations

import frappe
from frappe.utils import flt


COMPANY = "اسپاد فارمد دارو"
SOURCE_FB = "مالی"
SAMPLE_VOUCHERS = ("ACC-JV-1405-182340", "ACC-JV-1405-147807")


def _ae_voucher_visible(voucher_no: str) -> dict:
	from erpnext_extensions.iran_accounting.account_explorer.api import get_voucher_summary

	payload = {
		"company": COMPANY,
		"from_date": "2000-01-01",
		"to_date": "2099-12-31",
		"include_default_finance_book_entries": 1,
		"view_axis": "voucher",
		"detail_mode": "summary",
		"voucher_no": voucher_no,
		"page_length": 20,
	}
	try:
		res = get_voucher_summary(payload)
	except Exception as e:
		return {"voucher_no": voucher_no, "ok": False, "error": str(e)}
	rows = res.get("rows") or res.get("data") or []
	if isinstance(rows, dict):
		rows = rows.get("rows") or []
	return {
		"voucher_no": voucher_no,
		"ok": bool(rows) or bool(res.get("total")),
		"total": res.get("total"),
		"row_count": len(rows) if isinstance(rows, list) else None,
		"response_keys": list(res.keys())[:12] if isinstance(res, dict) else None,
	}


def _future_fb_sources() -> dict:
	"""Confirm config no longer points at source FB for this company."""
	afb = frappe.db.sql(
		"""
		SELECT COUNT(*) FROM `tabAsset Finance Book` afb
		INNER JOIN `tabAsset` a ON a.name=afb.parent
		WHERE a.company=%s AND afb.finance_book=%s
		""",
		(COMPANY, SOURCE_FB),
	)[0][0]
	ads = frappe.db.sql(
		"""
		SELECT COUNT(*) FROM `tabAsset Depreciation Schedule` ads
		INNER JOIN `tabAsset` a ON a.name=ads.asset
		WHERE a.company=%s AND ads.finance_book=%s
		""",
		(COMPANY, SOURCE_FB),
	)[0][0]
	default_fb = frappe.db.get_value("Company", COMPANY, "default_finance_book")
	# Sample: what would setup_journal_entry_metadata assign?
	sample = frappe.db.sql(
		"""
		SELECT ads.name, ads.asset, IFNULL(ads.finance_book,'') fb, ads.docstatus
		FROM `tabAsset Depreciation Schedule` ads
		INNER JOIN `tabAsset` a ON a.name=ads.asset
		WHERE a.company=%s AND ads.docstatus=1
		ORDER BY ads.modified DESC LIMIT 5
		""",
		(COMPANY,),
		as_dict=True,
	)
	would_assign_mali = any((r.fb or "") == SOURCE_FB for r in sample)
	return {
		"afb_on_source": int(afb),
		"ads_on_source": int(ads),
		"company_default_finance_book": default_fb or "",
		"sample_ads_finance_books": [(r.name, r.asset, r.fb) for r in sample],
		"future_depreciation_would_assign_mali": would_assign_mali,
		"path": "erpnext.assets.doctype.asset.depreciation.setup_journal_entry_metadata sets je.finance_book = depr_schedule_doc.finance_book",
	}


def _amount_invariants(vouchers=SAMPLE_VOUCHERS) -> list[dict]:
	out = []
	for vn in vouchers:
		je = frappe.db.get_value(
			"Journal Entry", vn, ["finance_book", "total_debit", "total_credit", "company"], as_dict=True
		)
		gl = frappe.db.sql(
			"""
			SELECT COALESCE(SUM(debit),0), COALESCE(SUM(credit),0),
				GROUP_CONCAT(DISTINCT IFNULL(finance_book,''))
			FROM `tabGL Entry`
			WHERE voucher_type='Journal Entry' AND voucher_no=%s AND IFNULL(is_cancelled,0)=0
			""",
			(vn,),
		)[0]
		out.append(
			{
				"voucher_no": vn,
				"je_finance_book": (je.finance_book or "") if je else None,
				"je_debit": flt(je.total_debit) if je else None,
				"gl_debit": flt(gl[0]),
				"gl_credit": flt(gl[1]),
				"active_fbs": gl[2],
				"amounts_match": abs(flt(je.total_debit) - flt(gl[0])) < 0.01 if je else False,
				"balanced": abs(flt(gl[0]) - flt(gl[1])) < 0.01,
				"no_source_fb": SOURCE_FB not in (gl[2] or "").split(","),
			}
		)
	return out


def run_all():
	"""Return validation bundle for the report."""
	from erpnext_extensions.iran_accounting.finance_book_migration.service import verify

	return {
		"verify": verify(company=COMPANY, source_finance_book=SOURCE_FB),
		"amount_invariants": _amount_invariants(),
		"future_fb_sources": _future_fb_sources(),
		"ae_voucher_checks": [_ae_voucher_visible(v) for v in SAMPLE_VOUCHERS],
		"gle_filter_note": (
			"With Company.default_finance_book NULL and include_default_finance_book_entries=1, "
			"Account Explorer allows only empty/NULL finance_book GL rows. After migration, "
			"corrected fixed-asset GLs have empty finance_book and are visible. "
			"Do not broaden AE filters to include مالی indiscriminately."
		),
	}
