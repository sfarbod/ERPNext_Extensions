# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Read-only ADS integrity monitoring tests."""

from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe
from erpnext.assets.doctype.asset_depreciation_schedule.asset_depreciation_schedule import (
	get_asset_depr_schedule_doc,
)
from frappe.utils import flt, random_string

from erpnext_extensions.asset_usage_depreciation.services.ads_integrity_monitor import (
	CATEGORY_DUPLICATE,
	CATEGORY_FRACTIONAL,
	CATEGORY_INVALID_JE,
	CATEGORY_MANUAL,
	CATEGORY_PENDING,
	CATEGORY_POSTED_MISMATCH,
	_acquire_lock,
	_release_lock,
	get_latest_ads_integrity_findings,
	get_latest_ads_integrity_status,
	run_daily_ads_integrity_scan,
	scan_ads_integrity,
	start_ads_integrity_scan,
)
from erpnext_extensions.asset_usage_depreciation.tests.replan_fixtures import (
	_ensure_finance_book,
	ensure_replan_fixtures,
)
from erpnext_extensions.asset_usage_depreciation.tests.test_ads_integrity_v5834 import (
	_ensure_irr_fixtures,
	_force_row_amount,
	_make_irr_asset,
	_post_first,
)
from erpnext_extensions.asset_usage_depreciation.tests.test_asset_usage_replan import _active_schedule


def _snapshot_business(asset_name, ads_name, je_name=None, ava_name=None):
	asset = frappe.get_doc("Asset", asset_name)
	ads = frappe.get_doc("Asset Depreciation Schedule", ads_name)
	snap = {
		"asset_modified": str(asset.modified),
		"asset_vad": str(asset.value_after_depreciation),
		"ads_modified": str(ads.modified),
		"ads_rows": [
			(
				r.name,
				str(r.schedule_date),
				str(r.depreciation_amount),
				str(r.accumulated_depreciation_amount),
				r.journal_entry,
			)
			for r in ads.depreciation_schedule
		],
	}
	if je_name:
		je = frappe.get_doc("Journal Entry", je_name)
		gl = frappe.get_all(
			"GL Entry",
			filters={"voucher_type": "Journal Entry", "voucher_no": je_name, "is_cancelled": 0},
			fields=["name", "account", "debit", "credit", "modified"],
			order_by="name",
		)
		snap["je_modified"] = str(je.modified)
		snap["je_docstatus"] = je.docstatus
		snap["je_total"] = str(je.total_debit)
		snap["gl"] = [(g.name, g.account, str(g.debit), str(g.credit), str(g.modified)) for g in gl]
	if ava_name:
		ava = frappe.get_doc("Asset Value Adjustment", ava_name)
		snap["ava_modified"] = str(ava.modified)
		snap["ava_docstatus"] = ava.docstatus
	return snap


class TestAdsIntegrityMonitor(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		ensure_replan_fixtures()
		_ensure_irr_fixtures()
		cls.asset_1733_before = None
		cls.asset_1207_before = None
		if frappe.db.exists("Asset", "1733"):
			ads = frappe.db.get_value(
				"Asset Depreciation Schedule", {"asset": "1733", "docstatus": 1}, "name"
			)
			if ads:
				cls.asset_1733_before = _snapshot_business("1733", ads)
		if frappe.db.exists("Asset Depreciation Schedule", "ACC-ADS-2026-09824"):
			cls.asset_1207_before = _snapshot_business("1207", "ACC-ADS-2026-09824")

	@classmethod
	def tearDownClass(cls):
		if cls.asset_1733_before:
			ads = frappe.db.get_value(
				"Asset Depreciation Schedule", {"asset": "1733", "docstatus": 1}, "name"
			)
			assert _snapshot_business("1733", ads) == cls.asset_1733_before
		if cls.asset_1207_before:
			assert _snapshot_business("1207", "ACC-ADS-2026-09824") == cls.asset_1207_before

	def _scan(self, ads_name, notify=False):
		return scan_ads_integrity(ads_names=[ads_name], persist=True, notify=notify)

	def test_confirmed_duplicate_detection(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _post_first(asset)
		posted = ads.depreciation_schedule[0]
		ads.append(
			"depreciation_schedule",
			{
				"schedule_date": posted.schedule_date,
				"depreciation_amount": flt(posted.depreciation_amount) + 25,
				"accumulated_depreciation_amount": flt(posted.accumulated_depreciation_amount) + 25,
				"journal_entry": posted.journal_entry,
			},
		)
		ads.flags.ignore_validate_update_after_submit = True
		ads.flags.skip_iran_ads_normalize = True
		ads.save()
		result = self._scan(ads.name)
		dups = [f for f in result["findings"] if f["category"] == CATEGORY_DUPLICATE]
		self.assertTrue(dups)
		self.assertTrue(all(f["severity"] == "HIGH" for f in dups))

	def test_legitimate_repeated_dates_are_not_duplicates(self):
		_ensure_finance_book("AUD-WDV-FB")
		_ensure_finance_book("AUD-SL-FB")
		asset = _make_irr_asset(
			total_number_of_depreciations=3,
			net_purchase_amount=90000,
			purchase_amount=90000,
			finance_books=[
				{
					"finance_book": "AUD-SL-FB",
					"depreciation_method": "Straight Line",
					"frequency_of_depreciation": 1,
					"total_number_of_depreciations": 3,
					"expected_value_after_useful_life": 0,
					"depreciation_start_date": "2026-01-31",
				},
				{
					"finance_book": "AUD-WDV-FB",
					"depreciation_method": "Straight Line",
					"frequency_of_depreciation": 1,
					"total_number_of_depreciations": 3,
					"expected_value_after_useful_life": 0,
					"depreciation_start_date": "2026-01-31",
				},
			],
		)
		ads_a = get_asset_depr_schedule_doc(asset.name, "Active", "AUD-SL-FB")
		ads_b = get_asset_depr_schedule_doc(asset.name, "Active", "AUD-WDV-FB")
		result = scan_ads_integrity(ads_names=[ads_a.name, ads_b.name], persist=True, notify=False)
		self.assertFalse([f for f in result["findings"] if f["category"] == CATEGORY_DUPLICATE])

	def test_shared_je_keeper_is_not_classified_as_duplicate(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _post_first(asset)
		posted = ads.depreciation_schedule[0]
		ads.append(
			"depreciation_schedule",
			{
				"schedule_date": posted.schedule_date,
				"depreciation_amount": flt(posted.depreciation_amount) + 10,
				"accumulated_depreciation_amount": flt(posted.accumulated_depreciation_amount) + 10,
				"journal_entry": posted.journal_entry,
			},
		)
		ads.flags.ignore_validate_update_after_submit = True
		ads.flags.skip_iran_ads_normalize = True
		ads.save()
		ads.reload()
		dup_name = next(
			r.name
			for r in ads.depreciation_schedule
			if r.name != posted.name and r.journal_entry == posted.journal_entry
		)
		result = self._scan(ads.name)
		dup_rows = {f["row_name"] for f in result["findings"] if f["category"] == CATEGORY_DUPLICATE}
		self.assertIn(dup_name, dup_rows)
		self.assertNotIn(posted.name, dup_rows)

	def test_posted_amount_matches_submitted_je(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _post_first(asset)
		result = self._scan(ads.name)
		self.assertFalse([f for f in result["findings"] if f["category"] == CATEGORY_POSTED_MISMATCH])

	def test_posted_amount_mismatch_detection(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _post_first(asset)
		row = ads.depreciation_schedule[0]
		_force_row_amount(ads.name, row.name, int(flt(row.depreciation_amount)) + 40)
		result = self._scan(ads.name)
		mismatches = [f for f in result["findings"] if f["category"] == CATEGORY_POSTED_MISMATCH]
		self.assertTrue(mismatches)
		self.assertEqual(mismatches[0]["severity"], "CRITICAL")

	def test_fractional_irr_detection(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _active_schedule(asset.name)
		row = ads.depreciation_schedule[0]
		_force_row_amount(ads.name, row.name, "100.25")
		result = self._scan(ads.name)
		frac = [f for f in result["findings"] if f["category"] == CATEGORY_FRACTIONAL]
		self.assertTrue(frac)
		self.assertEqual(frac[0]["severity"], "MEDIUM")

	def test_unposted_installment_total_mismatch(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _active_schedule(asset.name)
		row = ads.depreciation_schedule[0]
		_force_row_amount(ads.name, row.name, flt(row.depreciation_amount) + 7)
		result = self._scan(ads.name)
		pending = [f for f in result["findings"] if f["category"] == CATEGORY_PENDING]
		self.assertTrue(pending)

	def test_invalid_je_references(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _active_schedule(asset.name)
		row = ads.depreciation_schedule[0]
		frappe.db.set_value("Depreciation Schedule", row.name, "journal_entry", "JE-DOES-NOT-EXIST")
		result = self._scan(ads.name)
		invalid = [f for f in result["findings"] if f["category"] == CATEGORY_INVALID_JE]
		self.assertTrue(invalid)
		self.assertEqual(invalid[0]["severity"], "CRITICAL")

	def test_manual_review_classification(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _post_first(asset)
		posted = ads.depreciation_schedule[0]
		ads.append(
			"depreciation_schedule",
			{
				"schedule_date": posted.schedule_date,
				"depreciation_amount": posted.depreciation_amount,
				"accumulated_depreciation_amount": posted.accumulated_depreciation_amount,
				"journal_entry": posted.journal_entry,
			},
		)
		ads.flags.ignore_validate_update_after_submit = True
		ads.flags.skip_iran_ads_normalize = True
		ads.save()
		result = self._scan(ads.name)
		review = [f for f in result["findings"] if f["category"] == CATEGORY_MANUAL]
		self.assertTrue(review)
		self.assertTrue(all(f["severity"] == "REVIEW" for f in review))

	def test_read_only_behavior_does_not_change_business_documents(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _post_first(asset)
		je = ads.depreciation_schedule[0].journal_entry
		before = _snapshot_business(asset.name, ads.name, je)
		self._scan(ads.name)
		after = _snapshot_business(asset.name, ads.name, je)
		self.assertEqual(before, after)

	def test_scheduler_execution(self):
		with patch(
			"erpnext_extensions.asset_usage_depreciation.services.ads_integrity_monitor.scan_ads_integrity",
			return_value={"status": "Clean"},
		) as mocked:
			result = run_daily_ads_integrity_scan()
		mocked.assert_called_once()
		self.assertEqual(result["status"], "Clean")

	def test_batch_failure_handling(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _active_schedule(asset.name)
		with patch(
			"erpnext_extensions.asset_usage_depreciation.services.ads_integrity_monitor.scan_batch",
			side_effect=RuntimeError("batch boom"),
		):
			result = scan_ads_integrity(ads_names=[ads.name], persist=True, notify=False, batch_size=1)
		self.assertEqual(result["status"], "Failed")
		self.assertTrue(result["errors"])

	def test_concurrent_execution_protection(self):
		self.assertTrue(_acquire_lock())
		try:
			result = scan_ads_integrity(persist=False, notify=False)
			self.assertEqual(result["status"], "Skipped")
		finally:
			_release_lock()

	def test_permission_enforcement(self):
		user = f"ads-monitor-{random_string(6)}@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": user,
					"first_name": "ADS Monitor",
					"send_welcome_email": 0,
					"user_type": "System User",
				}
			).insert(ignore_permissions=True)
		frappe.set_user(user)
		try:
			with self.assertRaises(frappe.PermissionError):
				start_ads_integrity_scan()
			with self.assertRaises(frappe.PermissionError):
				get_latest_ads_integrity_status()
			with self.assertRaises(frappe.PermissionError):
				get_latest_ads_integrity_findings()
		finally:
			frappe.set_user("Administrator")

	def test_clean_scan_produces_no_notification(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _active_schedule(asset.name)
		with patch("frappe.sendmail") as sendmail:
			result = scan_ads_integrity(ads_names=[ads.name], persist=True, notify=True)
		self.assertEqual(result["status"], "Clean")
		sendmail.assert_not_called()

	def test_findings_produce_notification(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000
		)
		ads = _active_schedule(asset.name)
		row = ads.depreciation_schedule[0]
		_force_row_amount(ads.name, row.name, "100.25")
		with patch("frappe.sendmail") as sendmail:
			result = scan_ads_integrity(ads_names=[ads.name], persist=True, notify=True)
		self.assertEqual(result["status"], "Findings")
		self.assertTrue(result["findings"])
		sendmail.assert_called()

	def test_asset_1733_and_1207_regression_read_only(self):
		if frappe.db.exists("Asset", "1733"):
			ads = frappe.db.get_value(
				"Asset Depreciation Schedule", {"asset": "1733", "docstatus": 1}, "name"
			)
			if ads:
				before = _snapshot_business("1733", ads)
				result = self._scan(ads)
				self.assertFalse([f for f in result["findings"] if f["category"] == CATEGORY_DUPLICATE])
				self.assertEqual(_snapshot_business("1733", ads), before)
		if frappe.db.exists("Asset Depreciation Schedule", "ACC-ADS-2026-09824"):
			before = _snapshot_business("1207", "ACC-ADS-2026-09824")
			result = self._scan("ACC-ADS-2026-09824")
			self.assertFalse([f for f in result["findings"] if f["category"] == CATEGORY_POSTED_MISMATCH])
			self.assertEqual(_snapshot_business("1207", "ACC-ADS-2026-09824"), before)
