# Copyright (c) 2026, ERPNext Extensions contributors
"""Generate / Rebuild tests for Fixed Asset Reconciliation v5.8.26.

These tests do not create, submit, cancel, or delete accounting documents.
"""

from __future__ import annotations

import time
import unittest

import frappe
from frappe.desk.query_report import run as run_query_report
from frappe.model.document import get_document_cache_key
from frappe.utils import now_datetime

from erpnext_extensions import __version__
from erpnext_extensions.fixed_asset.services import reconciliation_actions
from erpnext_extensions.fixed_asset.services.reconciliation_actions import (
	ACTION_GENERATE,
	ACTION_REBUILD,
	acquire_generation_lock,
	generate_report,
	invalidate_reconciliation_cache,
	prepare_rebuild,
	rebuild_report,
	release_generation_lock,
)
from erpnext_extensions.fixed_asset.services.reconciliation_engine import (
	ET1,
	MODE_CUMULATIVE,
	MODE_PERIOD,
	VIEW_EXCEPTIONS,
	VIEW_SUMMARY,
	match_receipt_to_assets,
)
from erpnext_extensions.fixed_asset.report.fixed_asset_reconciliation.fixed_asset_reconciliation import (
	execute as report_execute,
)

COMPANY = "اسپاد فارمد دارو"
OTHER_COMPANY = "PM CrossCo Test B"
FY = "1405"
FROM_DATE = "2026-03-21"
TO_DATE = "2027-03-20"
TEST_REVIEW_KEY = "TEST-FA-RECON-REBUILD-PRESERVE-v5826"
ACCOUNTING_DOCTYPES = (
	"Asset",
	"Purchase Receipt",
	"Purchase Invoice",
	"Journal Entry",
	"GL Entry",
)


def _filters(**kwargs):
	base = {
		"company": COMPANY,
		"fiscal_year": FY,
		"from_date": FROM_DATE,
		"to_date": TO_DATE,
		"reconciliation_mode": MODE_PERIOD,
		"view": VIEW_EXCEPTIONS,
		"exception_type": ET1,
	}
	base.update(kwargs)
	return base


def _accounting_counts():
	return {dt: frappe.db.count(dt) for dt in ACCOUNTING_DOCTYPES}


def _review_snapshot(name):
	return frappe.db.get_value(
		"Fixed Asset Reconciliation Review",
		name,
		[
			"exception_key",
			"company",
			"exception_type",
			"review_status",
			"assigned_to",
			"review_notes",
			"resolution_reference",
			"resolution_date",
			"modified",
		],
		as_dict=True,
	)


class TestFixedAssetReconciliationActions(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		if not frappe.db.exists("Company", COMPANY):
			raise unittest.SkipTest("Development company is not available")

	def setUp(self):
		frappe.set_user("Administrator")
		self._created_reviews = []

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self._created_reviews:
			if frappe.db.exists("Fixed Asset Reconciliation Review", name):
				frappe.delete_doc(
					"Fixed Asset Reconciliation Review",
					name,
					ignore_permissions=True,
					force=True,
				)
		self._created_reviews = []

	def _ensure_review(self, exception_key, **values):
		existing = frappe.db.exists("Fixed Asset Reconciliation Review", exception_key)
		payload = {
			"doctype": "Fixed Asset Reconciliation Review",
			"exception_key": exception_key,
			"company": COMPANY,
			"exception_type": ET1,
			"review_status": "Needs Review",
			"assigned_to": "Administrator",
			"review_notes": "Preserve this review note during rebuild",
			"resolution_reference": "TEST-REF",
		}
		payload.update(values)
		if existing:
			return existing, False
		doc = frappe.get_doc(payload)
		doc.insert(ignore_permissions=True)
		self._created_reviews.append(doc.name)
		return doc.name, True

	def test_00_version_unchanged(self):
		self.assertEqual(__version__, "5.8.27")

	def test_01_generate_report_uses_selected_filters(self):
		result = generate_report(_filters())
		self.assertEqual(result["action"], ACTION_GENERATE)
		self.assertEqual(result["applied_filters"]["company"], COMPANY)
		self.assertEqual(result["applied_filters"]["fiscal_year"], FY)
		self.assertEqual(result["applied_filters"]["from_date"], FROM_DATE)
		self.assertEqual(result["applied_filters"]["to_date"], TO_DATE)
		self.assertEqual(result["applied_filters"]["reconciliation_mode"], MODE_PERIOD)
		self.assertIn("Last generated at", result["message"])
		self.assertIn(COMPANY, result["message"])
		self.assertIn(FY, result["message"])
		self.assertTrue(result["generated_at"])
		self.assertTrue(result["report_summary"])
		self.assertIsInstance(result["data"], list)
		self.assertFalse(result["snapshot_persisted"])

	def test_02_rebuild_forces_fresh_source_retrieval(self):
		account = frappe.db.get_value(
			"Account", {"company": COMPANY, "account_type": "Fixed Asset", "is_group": 0}, "name"
		)
		self.assertTrue(account)
		frappe.get_cached_doc("Account", account)
		cache_key = get_document_cache_key("Account", account)
		self.assertTrue(frappe.cache.get_value(cache_key))
		prepared = prepare_rebuild(_filters())
		self.assertTrue(prepared["ok"])
		self.assertIn("Account", prepared["cleared_doctypes"])
		self.assertFalse(prepared["accounting_documents_modified"])
		self.assertIsNone(frappe.cache.get_value(cache_key))
		result = rebuild_report(_filters())
		self.assertEqual(result["action"], ACTION_REBUILD)
		self.assertIn("Last generated at", result["message"])
		self.assertTrue(result["data"] is not None)

	def test_03_rebuild_reflects_recalculated_matching(self):
		item = {"item_row": "PRI-REBUILD", "item_code": "FA-ITEM", "qty": 1, "amount": 1000}
		before = match_receipt_to_assets(item, [])
		self.assertFalse(before["fully_matched"])
		after = match_receipt_to_assets(
			item,
			[
				{
					"name": "ASSET-NEW",
					"item_code": "FA-ITEM",
					"purchase_receipt_item": "PRI-REBUILD",
					"net_purchase_amount": 1000,
				}
			],
		)
		self.assertTrue(after["fully_matched"])
		first = generate_report(_filters())
		second = rebuild_report(_filters())
		self.assertEqual(
			[row.get("exception_id") for row in first["data"]],
			[row.get("exception_id") for row in second["data"]],
		)
		self.assertGreaterEqual(second["generated_at"], first["generated_at"])

	def test_04_changing_filters_changes_report_scope(self):
		period = generate_report(_filters(reconciliation_mode=MODE_PERIOD, view=VIEW_SUMMARY, exception_type=""))
		cumulative = generate_report(
			_filters(reconciliation_mode=MODE_CUMULATIVE, view=VIEW_SUMMARY, exception_type="")
		)
		self.assertEqual(period["applied_filters"]["reconciliation_mode"], MODE_PERIOD)
		self.assertEqual(cumulative["applied_filters"]["reconciliation_mode"], MODE_CUMULATIVE)
		self.assertIn("Period Movement", period["message"])
		self.assertIn("Cumulative Balance", cumulative["message"])
		narrow = generate_report(_filters(from_date=FROM_DATE, to_date="2026-04-30"))
		self.assertEqual(narrow["applied_filters"]["to_date"], "2026-04-30")
		self.assertIn("2026-04-30", narrow["message"])

	def test_05_company_and_fiscal_year_isolation(self):
		result = generate_report(_filters())
		self.assertTrue(all(row.get("company") in (COMPANY, None, "") for row in result["data"]))
		if frappe.db.exists("Company", OTHER_COMPANY):
			other = generate_report(_filters(company=OTHER_COMPANY))
			self.assertEqual(other["applied_filters"]["company"], OTHER_COMPANY)
			self.assertTrue(all(row.get("company") in (OTHER_COMPANY, None, "") for row in other["data"]))
			self.assertNotEqual(other["applied_filters"]["company"], result["applied_filters"]["company"])
		missing = dict(_filters())
		missing["company"] = ""
		with self.assertRaises(Exception):
			generate_report(missing)

	def test_06_concurrent_generation_is_locked(self):
		filters = frappe._dict(_filters())
		lock = acquire_generation_lock(filters)
		try:
			with self.assertRaises(Exception):
				generate_report(_filters())
			with self.assertRaises(Exception):
				rebuild_report(_filters())
		finally:
			release_generation_lock(lock)
		result = generate_report(_filters())
		self.assertEqual(result["action"], ACTION_GENERATE)

	def test_07_invalid_filters_and_permissions(self):
		with self.assertRaises(Exception):
			generate_report(_filters(from_date="2027-03-20", to_date="2026-03-21"))
		frappe.set_user("Guest")
		with self.assertRaises(Exception):
			generate_report(_filters())
		with self.assertRaises(Exception):
			rebuild_report(_filters())
		frappe.set_user("Administrator")

	def test_08_review_records_unchanged_after_rebuild(self):
		name, _created = self._ensure_review(TEST_REVIEW_KEY)
		before = _review_snapshot(name)
		before_count = frappe.db.count("Fixed Asset Reconciliation Review")
		rebuild_report(_filters())
		after = _review_snapshot(name)
		self.assertEqual(before, after)
		self.assertEqual(frappe.db.count("Fixed Asset Reconciliation Review"), before_count)

	def test_09_review_notes_and_assignments_are_preserved(self):
		generated = generate_report(_filters())
		live_key = next((row.get("exception_id") for row in generated["data"] if row.get("exception_id")), None)
		if live_key and not frappe.db.exists("Fixed Asset Reconciliation Review", live_key):
			self._ensure_review(
				live_key,
				review_notes="Live exception assignment must survive rebuild",
				assigned_to="Administrator",
				review_status="Explained",
			)
			rebuilt = rebuild_report(_filters())
			matched = [row for row in rebuilt["data"] if row.get("exception_id") == live_key]
			self.assertTrue(matched)
			self.assertEqual(matched[0].get("assigned_to"), "Administrator")
			self.assertEqual(matched[0].get("review_notes"), "Live exception assignment must survive rebuild")
			original = next(row for row in generated["data"] if row.get("exception_id") == live_key)
			self.assertEqual(matched[0].get("calculated_status"), original.get("calculated_status"))
			self.assertEqual(matched[0].get("review_status"), "Explained")
		disappeared_key = TEST_REVIEW_KEY + "-GONE"
		name, _created = self._ensure_review(
			disappeared_key,
			review_notes="Disappeared exception history",
			review_status="Resolved",
		)
		rebuilt = rebuild_report(_filters())
		self.assertFalse(any(row.get("exception_id") == disappeared_key for row in rebuilt["data"]))
		preserved = _review_snapshot(name)
		self.assertEqual(preserved.review_notes, "Disappeared exception history")
		self.assertEqual(preserved.review_status, "Resolved")
		self.assertEqual(preserved.assigned_to, "Administrator")

	def test_10_excel_and_csv_source_data_still_available(self):
		result = run_query_report(
			"Fixed Asset Reconciliation",
			filters=_filters(generation_action=ACTION_GENERATE),
			ignore_prepared_report=True,
		)
		self.assertTrue(result.get("columns"))
		self.assertIsInstance(result.get("result"), list)
		self.assertIn("Last generated at", result.get("message") or "")
		from frappe.utils.xlsxutils import make_xlsx

		rows = [[col.get("label") for col in result["columns"]]]
		for row in result["result"][:5]:
			if isinstance(row, dict):
				rows.append([row.get(col.get("fieldname")) for col in result["columns"]])
		xlsx = make_xlsx(rows, "Fixed Asset Reconciliation")
		self.assertTrue(xlsx)
		csv_text = ",".join(str(col.get("label") or "") for col in result["columns"])
		self.assertIn("Exception", csv_text)

	def test_11_no_stale_cache_after_rebuild(self):
		account = frappe.db.get_value(
			"Account", {"company": COMPANY, "account_type": "Fixed Asset", "is_group": 0}, "name"
		)
		doc = frappe.get_cached_doc("Account", account)
		original_type = doc.account_type
		doc.account_type = "STALE-CACHE-TYPE"
		rebuild_report(_filters())
		fresh = frappe.get_cached_value("Account", account, "account_type")
		self.assertEqual(fresh, original_type)
		self.assertNotEqual(fresh, "STALE-CACHE-TYPE")

	def test_12_accounting_documents_are_not_modified(self):
		before = _accounting_counts()
		before_modified = {
			dt: frappe.db.sql(f"select max(modified) from `tab{dt}`")[0][0] for dt in ACCOUNTING_DOCTYPES
		}
		generate_report(_filters())
		rebuild_report(_filters())
		report_execute(_filters(generation_action=ACTION_REBUILD))
		self.assertEqual(_accounting_counts(), before)
		after_modified = {
			dt: frappe.db.sql(f"select max(modified) from `tab{dt}`")[0][0] for dt in ACCOUNTING_DOCTYPES
		}
		self.assertEqual(after_modified, before_modified)

	def test_13_report_execute_returns_timestamp_and_mode(self):
		_cols, data, message, _chart, summary = report_execute(
			_filters(generation_action=ACTION_GENERATE, view=VIEW_SUMMARY, exception_type="")
		)
		self.assertTrue(data)
		self.assertTrue(summary)
		self.assertIn("Last generated at", message)
		self.assertIn("Reporting Mode", message)
		self.assertIn(str(now_datetime())[:10], message)
		self.assertEqual(
			frappe.db.get_value("Report", "Fixed Asset Reconciliation", "disable_prepared_report_automation"),
			1,
		)
		self.assertEqual(frappe.db.get_value("Report", "Fixed Asset Reconciliation", "prepared_report"), 0)

	def test_14_lock_released_after_engine_exception(self):
		original = reconciliation_actions.run_engine

		def boom(_filters):
			raise RuntimeError("forced reconciliation failure")

		reconciliation_actions.run_engine = boom
		try:
			with self.assertRaises(RuntimeError):
				generate_report(_filters())
		finally:
			reconciliation_actions.run_engine = original
		lock = acquire_generation_lock(frappe._dict(_filters()))
		release_generation_lock(lock)

	def test_15_expired_lock_can_be_reacquired(self):
		filters = frappe._dict(_filters())
		lock = acquire_generation_lock(filters)
		frappe.cache.expire(lock.key, 1)
		time.sleep(1.2)
		reacquired = acquire_generation_lock(filters)
		self.assertNotEqual(reacquired.token, lock.token)
		release_generation_lock(reacquired)

	def test_16_different_company_locks_are_independent(self):
		filters = frappe._dict(_filters())
		lock = acquire_generation_lock(filters)
		try:
			other_company = OTHER_COMPANY if frappe.db.exists("Company", OTHER_COMPANY) else COMPANY + "-OTHER"
			other = frappe._dict(_filters(company=other_company))
			other_lock = acquire_generation_lock(other)
			release_generation_lock(other_lock)
		finally:
			release_generation_lock(lock)

	def test_17_stale_release_does_not_drop_new_owner_lock(self):
		filters = frappe._dict(_filters())
		first = acquire_generation_lock(filters)
		frappe.cache.delete(first.key)
		second = acquire_generation_lock(filters)
		release_generation_lock(first)
		with self.assertRaises(Exception):
			acquire_generation_lock(filters)
		release_generation_lock(second)

	def test_18_lock_released_after_success_and_failed_rebuild(self):
		generate_report(_filters())
		key = reconciliation_actions._lock_redis_key(frappe._dict(_filters()))
		self.assertIsNone(frappe.cache.get(key))
		original = reconciliation_actions.run_engine

		def boom(_filters):
			raise RuntimeError("forced rebuild failure")

		reconciliation_actions.run_engine = boom
		try:
			with self.assertRaises(RuntimeError):
				rebuild_report(_filters())
		finally:
			reconciliation_actions.run_engine = original
		self.assertIsNone(frappe.cache.get(key))
		lock = acquire_generation_lock(frappe._dict(_filters()))
		release_generation_lock(lock)
