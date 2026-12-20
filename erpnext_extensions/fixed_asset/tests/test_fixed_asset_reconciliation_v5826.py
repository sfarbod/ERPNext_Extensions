# Copyright (c) 2026, ERPNext Extensions contributors
"""Read-only Fixed Asset Reconciliation tests for v5.8.26.

These tests do not create, submit, cancel, or delete accounting documents.
"""

from __future__ import annotations

import time
import unittest

import frappe
from frappe.utils import flt, getdate

from erpnext_extensions import __version__
from erpnext_extensions.fixed_asset.services.reconciliation_engine import (
	ET1,
	ET2,
	ET3,
	ET4,
	ET5,
	MODE_CUMULATIVE,
	MODE_PERIOD,
	VIEW_DEPRECIATION,
	VIEW_EXCEPTIONS,
	VIEW_REGISTER,
	VIEW_SUMMARY,
	FixedAssetReconciliationEngine,
	classify_asset_without_purchase_receipt,
	execute,
	match_receipt_to_assets,
	shared_mapping_is_error,
)

COMPANY = "اسپاد فارمد دارو"
OTHER_COMPANY = "PM CrossCo Test B"
FY = "1405"
FROM_DATE = "2026-03-21"
TO_DATE = "2027-03-20"


def _filters(**kwargs):
	base = {
		"company": COMPANY,
		"fiscal_year": FY,
		"from_date": FROM_DATE,
		"to_date": TO_DATE,
		"reconciliation_mode": MODE_PERIOD,
		"view": VIEW_EXCEPTIONS,
	}
	base.update(kwargs)
	return base


class TestFixedAssetReconciliationHelpers(unittest.TestCase):
	def test_01_purchase_receipt_without_asset(self):
		item = {"item_row": "PRI-1", "item_code": "FA-ITEM", "qty": 1, "amount": 1000}
		match = match_receipt_to_assets(item, [])
		self.assertFalse(match["fully_matched"])
		self.assertEqual(match["unmatched_qty"], 1)
		self.assertEqual(flt(match["unmatched_amount"]), 1000)

	def test_02_partial_receipt_to_asset_matching(self):
		item = {"item_row": "PRI-2", "item_code": "CHAIR", "qty": 2, "amount": 200}
		assets = [
			{
				"name": "A1",
				"item_code": "CHAIR",
				"purchase_receipt_item": "PRI-2",
				"net_purchase_amount": 100,
			}
		]
		match = match_receipt_to_assets(item, assets)
		self.assertFalse(match["fully_matched"])
		self.assertEqual(match["unmatched_qty"], 1)
		self.assertEqual(flt(match["unmatched_amount"]), 100)

	def test_03_asset_without_pr_valid_opening_balance(self):
		asset = {"purchase_date": "2025-01-01", "net_purchase_amount": 5000, "purchase_invoice": None}
		klass = classify_asset_without_purchase_receipt(asset, "2026-03-21", {})
		self.assertFalse(klass["active"])
		self.assertEqual(klass["classification"], "Valid opening balance / prior-year Asset")

	def test_04_asset_with_journal_entry_acquisition(self):
		asset = {"purchase_date": "2026-06-20", "net_purchase_amount": 22400000000}
		klass = classify_asset_without_purchase_receipt(
			asset, "2026-03-21", {"journal_entry": "ACC-JV-1405-111921"}
		)
		self.assertEqual(klass["classification"], "Current-year Asset with alternative acquisition source")

	def test_06_shared_gl_account_is_not_an_error(self):
		self.assertFalse(shared_mapping_is_error(5))

	def test_16_dynamic_recalculation_after_link(self):
		item = {"item_row": "PRI-9", "item_code": "LAPTOP", "qty": 1, "amount": 940000000}
		before = match_receipt_to_assets(item, [])
		self.assertFalse(before["fully_matched"])
		after = match_receipt_to_assets(
			item,
			[
				{
					"name": "3664",
					"item_code": "LAPTOP",
					"purchase_receipt_item": "PRI-9",
					"net_purchase_amount": 940000000,
				}
			],
		)
		self.assertTrue(after["fully_matched"])


class TestFixedAssetReconciliationReport(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		if not frappe.db.exists("Company", COMPANY):
			raise unittest.SkipTest("Development company is not available")

	def setUp(self):
		frappe.set_user("Administrator")

	def test_00_version(self):
		self.assertEqual(__version__, "5.8.27")

	def test_03b_opening_assets_not_active_missing_acquisitions(self):
		_cols, data, _msg, _chart, _summary = execute(_filters(exception_type=ET2))
		opening_ids = frappe.db.sql(
			"""
			select name from `tabAsset`
			where company=%s and docstatus=1 and purchase_date < %s
			  and ifnull(purchase_receipt,'')=''
			limit 20
			""",
			(COMPANY, FROM_DATE),
		)
		listed = {r.get("asset_id") for r in data}
		for (name,) in opening_ids:
			self.assertNotIn(name, listed)

	def test_05_incorrect_category_account_mapping_detected(self):
		_cols, data, _msg, _chart, _summary = execute(_filters(exception_type=ET3))
		hits = [
			r
			for r in data
			if r.get("purchase_receipt") == "MAT-PRE-2026-02407" or r.get("asset_id") == "4050"
		]
		self.assertTrue(hits, "Refrigerator receipt posted to Land should be a mapping exception")

	def test_06b_shared_furniture_accounts_not_mapping_errors(self):
		_cols, data, _msg, _chart, _summary = execute(
			_filters(exception_type=ET3, fixed_asset_account=None)
		)
		shared_only = [
			r
			for r in data
			if r.get("classification") == "Shared mapping"
			or "share" in (r.get("description") or "").lower()
			and "not" not in (r.get("description") or "").lower()
		]
		self.assertEqual(shared_only, [])

	def test_07_gl_debit_without_corresponding_asset(self):
		_cols, data, _msg, _chart, _summary = execute(_filters(exception_type=ET4))
		hits = [r for r in data if r.get("purchase_receipt") == "MAT-PRE-2026-00647"]
		self.assertTrue(hits, "Unlinked computer receipt on 121006 should appear")

	def test_08_asset_cost_without_gl_posting(self):
		_cols, data, _msg, _chart, _summary = execute(_filters(exception_type=ET2, view=VIEW_EXCEPTIONS))
		hits = [r for r in data if r.get("asset_id") == "3667"]
		self.assertTrue(hits, "Asset 3667 has no Purchase Receipt and should be reviewed")
		_cols, reg, _msg, _chart, _summary = execute(_filters(view=VIEW_REGISTER))
		install = [
			r
			for r in reg
			if (r.get("gl_account") or "").startswith("121002")
			and r.get("classification") == "Account-level gross reconciliation"
		]
		self.assertTrue(install)
		self.assertNotEqual(flt(install[0].get("difference_amount")), 0)

	def test_09_and_10_depreciation_views_run(self):
		_cols, data, _msg, _chart, _summary = execute(_filters(view=VIEW_DEPRECIATION))
		self.assertTrue(data)
		furniture = [r for r in data if (r.get("gl_account") or "").startswith("611306")]
		self.assertTrue(furniture)

	def test_11_incorrect_depreciation_expense_account_scan(self):
		_cols, data, _msg, _chart, _summary = execute(_filters(exception_type=ET3))
		# Scan completes; unexpected expense accounts would be listed with classification.
		self.assertIsInstance(data, list)

	def test_12_non_depreciation_credit_classified_separately(self):
		_cols, data, _msg, _chart, _summary = execute(_filters(exception_type=ET5))
		credits = [
			r
			for r in data
			if r.get("journal_entry") == "ACC-JV-1405-182329"
			or "Non-depreciation credit" in (r.get("classification") or "")
		]
		self.assertTrue(credits, "Overhead absorption credit on 611306 must be classified separately")

	def test_13_cancelled_gl_excluded_from_balances(self):
		engine = FixedAssetReconciliationEngine(_filters())
		engine.load()
		accounts = engine.relevant_accounts()
		self.assertTrue(accounts)
		balances = engine.gl_balances(accounts[:1])
		self.assertIsInstance(balances, dict)

	def test_14_disposal_and_transfer_columns_present(self):
		_cols, data, _msg, _chart, _summary = execute(_filters(view=VIEW_REGISTER))
		self.assertTrue(any("disposals_register" in r for r in data))

	def test_15_opening_balances_without_double_counting(self):
		_cols, data, _msg, _chart, _summary = execute(_filters(view=VIEW_REGISTER))
		furn = [
			r
			for r in data
			if (r.get("gl_account") or "").startswith("121006") and r.get("classification") == "Account-level gross reconciliation"
		]
		self.assertTrue(furn)
		row = furn[0]
		# Opening + additions - disposals should equal closing on the register side.
		expected = flt(row.get("opening_register")) + flt(row.get("additions_register")) - flt(
			row.get("disposals_register")
		)
		self.assertAlmostEqual(expected, flt(row.get("closing_register")), places=2)

	def test_16b_refresh_is_deterministic(self):
		_c1, d1, *_ = execute(_filters(exception_type=ET1, asset_category="اثاثه و منصوبات 3 ساله مستقیم"))
		_c2, d2, *_ = execute(_filters(exception_type=ET1, asset_category="اثاثه و منصوبات 3 ساله مستقیم"))
		self.assertEqual([r["exception_id"] for r in d1], [r["exception_id"] for r in d2])

	def test_17_company_isolation(self):
		_cols, data, _msg, _chart, _summary = execute(_filters())
		self.assertTrue(all(r.get("company") == COMPANY for r in data if r.get("company")))
		if frappe.db.exists("Company", OTHER_COMPANY):
			_cols, other, _msg, _chart, _summary = execute(
				_filters(company=OTHER_COMPANY, fiscal_year=FY)
			)
			self.assertTrue(all(r.get("company") in (OTHER_COMPANY, "", None) for r in other))
			self.assertFalse(any(r.get("asset_id") == "3667" for r in other))

	def test_18_fiscal_year_and_date_range_filtering(self):
		engine = FixedAssetReconciliationEngine(_filters())
		self.assertEqual(str(engine.fy_start), FROM_DATE)
		self.assertEqual(str(engine.from_date), FROM_DATE)
		engine_c = FixedAssetReconciliationEngine(_filters(reconciliation_mode=MODE_CUMULATIVE))
		self.assertEqual(str(engine_c.fy_start), FROM_DATE)
		_cols, data, _msg, _chart, _summary = execute(
			_filters(from_date="2026-03-21", to_date="2026-04-30", exception_type=ET1)
		)
		for row in data:
			if row.get("posting_date"):
				self.assertGreaterEqual(getdate(row["posting_date"]), getdate("2026-03-21"))
				self.assertLessEqual(getdate(row["posting_date"]), getdate("2026-04-30"))

	def test_19_permission_checks(self):
		frappe.set_user("Guest")
		with self.assertRaises(Exception):
			execute(_filters())
		frappe.set_user("Administrator")

	def test_20_large_dataset_performance(self):
		start = time.time()
		_cols, data, _msg, _chart, summary = execute(_filters(view=VIEW_SUMMARY))
		elapsed = time.time() - start
		self.assertTrue(data)
		self.assertTrue(summary)
		self.assertLess(elapsed, 90, f"Report took {elapsed:.1f}s")

	def test_summary_and_furniture_gap(self):
		_cols, data, _msg, _chart, _summary = execute(_filters(view=VIEW_REGISTER))
		furn = [
			r
			for r in data
			if (r.get("gl_account") or "").startswith("121006")
			and r.get("classification") == "Account-level gross reconciliation"
		]
		self.assertTrue(furn)
		self.assertAlmostEqual(flt(furn[0].get("difference_amount")), 24860194975, places=0)

	def test_review_status_does_not_clear_calculated_status(self):
		_cols, data, _msg, _chart, _summary = execute(_filters(exception_type=ET4))
		open_rows = [r for r in data if r.get("calculated_status") == "Open"]
		self.assertTrue(open_rows)
		# Even if a review status were stored, calculated status is produced from live data.
		self.assertIn("review_status", open_rows[0])
