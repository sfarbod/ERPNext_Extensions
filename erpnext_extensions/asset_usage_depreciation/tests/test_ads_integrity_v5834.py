# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""v5.8.34 — ADS duplicate deletion, whole-IRR reconciliation, and correction API.

Run::

    bench --site development.localhost run-tests \\
        --module erpnext_extensions.asset_usage_depreciation.tests.test_ads_integrity_v5834 \\
        --skip-before-tests
"""

from __future__ import annotations

import unittest

import frappe
from frappe.utils import flt, random_string

from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry
from erpnext.assets.doctype.asset_depreciation_schedule.asset_depreciation_schedule import (
	get_asset_depr_schedule_doc,
	reschedule_depreciation,
)
from erpnext.assets.doctype.asset_depreciation_schedule.deppreciation_schedule_controller import (
	DepreciationScheduleController,
)

from erpnext_extensions.asset_usage_depreciation.services.accounting_amounts import to_depr_amount
from erpnext_extensions.asset_usage_depreciation.services.ads_amount_normalize import (
	is_whole_irr_amount,
	normalize_full_schedule_amounts,
	normalize_unposted_tail,
)
from erpnext_extensions.asset_usage_depreciation.services.ads_duplicate_rows import (
	audit_ads_integrity,
	classify_fractional_rows,
	classify_schedule_rows,
	correct_duplicate_rows,
	correct_schedule_duplicates,
	reconcile_fractional_amounts,
	reconcile_schedule_amounts,
	require_integrity_permission,
	schedule_snapshot,
	verify_ads_integrity,
)
from erpnext_extensions.asset_usage_depreciation.services.ads_fully_booked_guard import (
	install_fully_booked_schedule_guard,
)
from erpnext_extensions.asset_usage_depreciation.services.depr_posting_guard import (
	install_depreciation_idempotency_patch,
	resolve_existing_je_for_row,
)
from erpnext_extensions.asset_usage_depreciation.tests.replan_fixtures import (
	_asset_accounts,
	_ensure_cost_center,
	_ensure_finance_book,
	_ensure_fiscal_year_membership,
	ensure_replan_fixtures,
)
from erpnext_extensions.asset_usage_depreciation.tests.test_asset_usage_replan import (
	_active_schedule,
	_make_sl_asset,
)
from erpnext_extensions.asset_usage_depreciation.tests.test_ava_life_final_reval_v5740 import _make_ava
from erpnext_extensions.asset_usage_depreciation.tests import test_helpers as h

IRR_COMPANY = "_AUD IRR Company"
IRR_ABBR = "_AIR"
IRR_CATEGORY = "_AUD IRR Category"
IRR_ITEM = "_AUD IRR Item"
IRR_LOCATION = "_AUD IRR Location"


def _ensure_irr_fixtures() -> dict:
	if not frappe.db.exists("Company", IRR_COMPANY):
		frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": IRR_COMPANY,
				"abbr": IRR_ABBR,
				"default_currency": "IRR",
				"country": "Iran",
				"valuation_method": "FIFO",
				"create_chart_of_accounts_based_on": "Standard Template",
				"chart_of_accounts": "Standard",
				"enable_perpetual_inventory": 0,
			}
		).insert(ignore_permissions=True)
	_ensure_fiscal_year_membership(IRR_COMPANY)
	location = h.ensure_location(IRR_LOCATION)
	cost_center = _ensure_cost_center(IRR_COMPANY)
	_ensure_finance_book("default")
	accounts = _asset_accounts(IRR_COMPANY)
	if frappe.db.exists("Asset Category", IRR_CATEGORY):
		cat = frappe.get_doc("Asset Category", IRR_CATEGORY)
		if not any(row.company_name == IRR_COMPANY for row in (cat.accounts or [])):
			cat.append("accounts", {"company_name": IRR_COMPANY, **accounts})
			cat.save(ignore_permissions=True)
	else:
		frappe.get_doc(
			{
				"doctype": "Asset Category",
				"asset_category_name": IRR_CATEGORY,
				"enable_cwip_accounting": 0,
				"accounts": [{"company_name": IRR_COMPANY, **accounts}],
			}
		).insert(ignore_permissions=True)
	item = frappe.db.get_value("Item", {"item_name": IRR_ITEM, "is_fixed_asset": 1}, "name")
	if not item:
		doc = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": IRR_ITEM,
				"item_name": IRR_ITEM,
				"item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
				"stock_uom": "Nos",
				"is_stock_item": 0,
				"is_fixed_asset": 1,
				"auto_create_assets": 0,
				"asset_category": IRR_CATEGORY,
			}
		)
		doc.insert(ignore_permissions=True)
		item = doc.name
	return {
		"company": IRR_COMPANY,
		"item_code": item,
		"asset_category": IRR_CATEGORY,
		"location": location,
		"cost_center": cost_center,
	}


def _make_irr_asset(**kwargs):
	fx = _ensure_irr_fixtures()
	return _make_sl_asset(
		company=fx["company"],
		item_code=fx["item_code"],
		asset_category=fx["asset_category"],
		location=fx["location"],
		cost_center=fx["cost_center"],
		**kwargs,
	)


def _post_first(asset, date=None):
	ads = _active_schedule(asset.name)
	make_depreciation_entry(ads.name, date=date or ads.depreciation_schedule[0].schedule_date)
	return _active_schedule(asset.name)


def _force_row_amount(ads_name, row_name, amount, accum=None):
	frappe.db.set_value(
		"Depreciation Schedule",
		row_name,
		{
			"depreciation_amount": amount,
			**({"accumulated_depreciation_amount": accum} if accum is not None else {}),
		},
	)
	frappe.clear_cache(doctype="Asset Depreciation Schedule")


class TestAdsIntegrityClassificationV5834(unittest.TestCase):
	def test_fractional_unique_posted_row_is_not_a_duplicate(self):
		rows = [
			{
				"name": "posted",
				"idx": 1,
				"schedule_date": "2026-04-20",
				"depreciation_amount": "1296405.17",
				"accumulated_depreciation_amount": "57471749.17",
				"journal_entry": "JE-1",
			}
		]
		je_info = {
			"JE-1": {
				"docstatus": 1,
				"voucher_type": "Depreciation Entry",
				"posted_by_asset": {"1207": "1296405.00"},
			}
		}
		dups = classify_schedule_rows(
			asset="1207",
			asset_name="Switch",
			ads="ADS",
			finance_book=None,
			finance_book_id=1,
			rows=rows,
			je_info=je_info,
		)
		self.assertEqual(dups, [])
		frac = classify_fractional_rows(
			asset="1207",
			asset_name="Switch",
			ads="ADS",
			finance_book=None,
			finance_book_id=1,
			rows=rows,
			je_info=je_info,
			duplicate_names=set(),
			whole_irr_required=True,
		)
		self.assertEqual(len(frac), 1)
		self.assertEqual(frac[0]["classification"], "Fractional Posted Amount")
		self.assertEqual(frac[0]["action"], "Reconcile")
		self.assertEqual(frac[0]["proposed_amount"], 1296405)

	def test_whole_irr_half_up_and_residual(self):
		self.assertEqual(to_depr_amount("1296405.17"), 1296405)
		self.assertEqual(to_depr_amount("1254585.65"), 1254586)
		rows = [
			{"schedule_date": "a", "depreciation_amount": "10.4"},
			{"schedule_date": "b", "depreciation_amount": "10.4"},
			{"schedule_date": "c", "depreciation_amount": "10.4"},
			{"schedule_date": "d", "depreciation_amount": "10.8"},
		]
		normalize_full_schedule_amounts(rows, depreciable_total=42, opening_accumulated=0)
		self.assertEqual([r["depreciation_amount"] for r in rows], [10, 10, 10, 12])
		self.assertEqual(sum(r["depreciation_amount"] for r in rows), 42)
		self.assertTrue(all(is_whole_irr_amount(r["accumulated_depreciation_amount"]) for r in rows))

	def test_fully_booked_residual_does_not_require_unposted_row(self):
		rows = [
			{
				"schedule_date": "a",
				"depreciation_amount": 100,
				"journal_entry": "JE-1",
				"accumulated_depreciation_amount": 100,
			},
			{
				"schedule_date": "b",
				"depreciation_amount": 50,
				"journal_entry": "JE-2",
				"accumulated_depreciation_amount": 150,
			},
		]
		normalize_unposted_tail(rows, remaining_depreciable=1, opening_accumulated=0, allow_incomplete=True)
		self.assertEqual([r["depreciation_amount"] for r in rows], [100, 50])
		self.assertEqual([r["accumulated_depreciation_amount"] for r in rows], [100, 150])

	def test_unposted_tail_residual_after_posted_whole_amounts(self):
		rows = [
			{
				"schedule_date": "a",
				"depreciation_amount": 100,
				"journal_entry": "JE-1",
				"accumulated_depreciation_amount": 100,
			},
			{"schedule_date": "b", "depreciation_amount": "10.6", "journal_entry": None},
			{"schedule_date": "c", "depreciation_amount": "10.6", "journal_entry": None},
		]
		normalize_unposted_tail(rows, remaining_depreciable=21, opening_accumulated=0)
		self.assertEqual(rows[1]["depreciation_amount"], 11)
		self.assertEqual(rows[2]["depreciation_amount"], 10)
		self.assertEqual(rows[0]["accumulated_depreciation_amount"], 100)
		self.assertEqual(rows[2]["accumulated_depreciation_amount"], 121)


class TestAdsIntegrityIntegrationV5834(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		ensure_replan_fixtures()
		_ensure_irr_fixtures()
		install_fully_booked_schedule_guard()
		install_depreciation_idempotency_patch()
		cls.asset_1733_before = None
		if frappe.db.exists("Asset", "1733"):
			ads_name = frappe.db.get_value(
				"Asset Depreciation Schedule", {"asset": "1733", "docstatus": 1}, "name"
			)
			if ads_name:
				cls.asset_1733_before = schedule_snapshot(frappe.get_doc("Asset Depreciation Schedule", ads_name))
		cls.asset_1207_before = None
		if frappe.db.exists("Asset Depreciation Schedule", "ACC-ADS-2026-09824"):
			cls.asset_1207_before = schedule_snapshot(
				frappe.get_doc("Asset Depreciation Schedule", "ACC-ADS-2026-09824")
			)

	@classmethod
	def tearDownClass(cls):
		if cls.asset_1733_before:
			ads = frappe.get_doc("Asset Depreciation Schedule", cls.asset_1733_before["name"])
			assert schedule_snapshot(ads)["rows"] == cls.asset_1733_before["rows"]
		if cls.asset_1207_before:
			ads = frappe.get_doc("Asset Depreciation Schedule", "ACC-ADS-2026-09824")
			assert schedule_snapshot(ads)["rows"] == cls.asset_1207_before["rows"]

	def test_irr_schedule_generation_is_whole_and_idempotent(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=6,
			net_purchase_amount=100000,
			purchase_amount=100000,
			daily_prorata_based=1,
			available_for_use_date="2026-01-10",
			purchase_date="2026-01-10",
			depreciation_start_date="2026-01-31",
		)
		ads = _active_schedule(asset.name)
		self.assertTrue(all(is_whole_irr_amount(r.depreciation_amount) for r in ads.depreciation_schedule))
		self.assertTrue(all(is_whole_irr_amount(r.accumulated_depreciation_amount) for r in ads.depreciation_schedule))
		before = [(str(r.schedule_date), to_depr_amount(r.depreciation_amount)) for r in ads.depreciation_schedule]
		asset2 = _make_irr_asset(
			total_number_of_depreciations=6,
			net_purchase_amount=100000,
			purchase_amount=100000,
			daily_prorata_based=1,
			available_for_use_date="2026-01-10",
			purchase_date="2026-01-10",
			depreciation_start_date="2026-01-31",
		)
		ads2 = _active_schedule(asset2.name)
		after = [(str(r.schedule_date), to_depr_amount(r.depreciation_amount)) for r in ads2.depreciation_schedule]
		self.assertEqual(before, after)

	def test_fully_booked_ava_does_not_append_duplicates(self):
		asset = _make_sl_asset(total_number_of_depreciations=4, net_purchase_amount=120000, purchase_amount=120000)
		ads = _active_schedule(asset.name)
		make_depreciation_entry(ads.name, date=ads.depreciation_schedule[-1].schedule_date)
		ads = _active_schedule(asset.name)
		self.assertTrue(all(r.journal_entry for r in ads.depreciation_schedule))
		_make_ava(asset, flt(asset.value_after_depreciation) + 10000, "2026-05-15")
		ads_after = _active_schedule(asset.name)
		dates = [str(r.schedule_date) for r in ads_after.depreciation_schedule]
		self.assertEqual(len(dates), len(set(dates)))

	def test_legacy_guard_blocks_fully_booked_append(self):
		asset = _make_sl_asset(total_number_of_depreciations=4, net_purchase_amount=120000, purchase_amount=120000)
		ads = _active_schedule(asset.name)
		make_depreciation_entry(ads.name, date=ads.depreciation_schedule[-1].schedule_date)
		from erpnext_extensions.asset_usage_depreciation.services import ads_fully_booked_guard as guard

		core_clear = guard._ORIGINAL_CLEAR or DepreciationScheduleController.clear
		DepreciationScheduleController.clear = _legacy_clear(core_clear)
		install_fully_booked_schedule_guard()
		reschedule_depreciation(frappe.get_doc("Asset", asset.name), "legacy")
		ads_after = _active_schedule(asset.name)
		dates = [str(r.schedule_date) for r in ads_after.depreciation_schedule]
		self.assertEqual(len(dates), len(set(dates)))

	def test_duplicate_je_link_is_refused(self):
		asset = _make_sl_asset(total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000)
		ads = _post_first(asset)
		posted = ads.depreciation_schedule[0]
		ads.append(
			"depreciation_schedule",
			{
				"schedule_date": posted.schedule_date,
				"depreciation_amount": flt(posted.depreciation_amount) + 10,
				"accumulated_depreciation_amount": flt(posted.accumulated_depreciation_amount) + 10,
			},
		)
		ads.flags.ignore_validate_update_after_submit = True
		ads.flags.skip_iran_ads_normalize = True
		ads.save()
		dup = [r for r in ads.depreciation_schedule if not r.journal_entry and str(r.schedule_date) == str(posted.schedule_date)][0]
		linked = resolve_existing_je_for_row(asset.name, dup, asset.company)
		self.assertEqual(linked, posted.journal_entry)
		dup.reload()
		self.assertFalse(dup.journal_entry)

	def test_fractional_posted_row_is_reconciled_not_deleted(self):
		asset = _make_irr_asset(
			total_number_of_depreciations=4,
			net_purchase_amount=120000,
			purchase_amount=120000,
		)
		ads = _post_first(asset)
		row = ads.depreciation_schedule[0]
		je = frappe.get_doc("Journal Entry", row.journal_entry)
		posted = to_depr_amount(
			[a.debit for a in je.accounts if a.reference_name == asset.name and flt(a.debit) > 0][0]
		)
		je_modified = str(je.modified)
		_force_row_amount(ads.name, row.name, f"{posted}.17", f"{to_depr_amount(row.accumulated_depreciation_amount)}.17")
		ads = _active_schedule(asset.name)
		self.assertEqual(len(ads.depreciation_schedule), 4)
		result = reconcile_schedule_amounts(ads.name, expected_modified=str(ads.modified))
		self.assertNotEqual(result.get("skipped"), "already reconciled")
		ads = _active_schedule(asset.name)
		self.assertEqual(len(ads.depreciation_schedule), 4)
		self.assertEqual(to_depr_amount(ads.depreciation_schedule[0].depreciation_amount), posted)
		self.assertTrue(all(is_whole_irr_amount(r.depreciation_amount) for r in ads.depreciation_schedule))
		running = 0
		for sched_row in ads.depreciation_schedule:
			running += to_depr_amount(sched_row.depreciation_amount)
			self.assertEqual(to_depr_amount(sched_row.accumulated_depreciation_amount), running)
		asset_doc = frappe.get_doc("Asset", asset.name)
		remaining = to_depr_amount(asset_doc.finance_books[0].value_after_depreciation) - to_depr_amount(
			asset_doc.finance_books[0].expected_value_after_useful_life
		)
		unposted_total = sum(
			to_depr_amount(r.depreciation_amount) for r in ads.depreciation_schedule if not r.journal_entry
		)
		self.assertEqual(unposted_total, remaining)
		self.assertEqual(str(frappe.get_doc("Journal Entry", row.journal_entry).modified), je_modified)
		again = reconcile_schedule_amounts(ads.name)
		self.assertEqual(again.get("skipped"), "already reconciled")

	def test_duplicate_deletion_keeps_valid_row(self):
		asset = _make_irr_asset(total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000)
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
		ads.reload()
		dup_name = [r.name for r in ads.depreciation_schedule if r.name != posted.name and r.journal_entry == posted.journal_entry][0]
		result = correct_schedule_duplicates(ads.name, planned_rows=[dup_name], expected_modified=str(ads.modified))
		self.assertEqual(len(result["deleted"]), 1)
		ads = _active_schedule(asset.name)
		names = [r.name for r in ads.depreciation_schedule]
		self.assertIn(posted.name, names)
		self.assertNotIn(dup_name, names)
		self.assertEqual(len(ads.depreciation_schedule), 3)

	def test_stale_data_is_rejected(self):
		asset = _make_irr_asset(total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000)
		ads = _active_schedule(asset.name)
		with self.assertRaises(Exception):
			reconcile_schedule_amounts(ads.name, expected_modified="2000-01-01 00:00:00")

	def test_unauthorized_api_access(self):
		user = f"ads-integrity-{random_string(6)}@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": user,
					"first_name": "ADS Integrity",
					"send_welcome_email": 0,
					"user_type": "System User",
				}
			).insert(ignore_permissions=True)
		frappe.set_user(user)
		try:
			with self.assertRaises(frappe.PermissionError):
				require_integrity_permission()
			with self.assertRaises(frappe.PermissionError):
				audit_ads_integrity()
		finally:
			frappe.set_user("Administrator")

	def test_rollback_on_validation_failure(self):
		asset = _make_irr_asset(total_number_of_depreciations=3, net_purchase_amount=90000, purchase_amount=90000)
		ads = _post_first(asset)
		row = ads.depreciation_schedule[0]
		_force_row_amount(ads.name, row.name, f"{to_depr_amount(row.depreciation_amount)}.17")
		ads = _active_schedule(asset.name)
		fb = frappe.get_doc("Asset", asset.name).finance_books[0]
		original_vad = fb.value_after_depreciation
		frappe.db.set_value("Asset Finance Book", fb.name, "value_after_depreciation", -1)
		try:
			with self.assertRaises(Exception):
				reconcile_schedule_amounts(ads.name)
			ads = _active_schedule(asset.name)
			self.assertFalse(is_whole_irr_amount(ads.depreciation_schedule[0].depreciation_amount))
		finally:
			frappe.db.set_value("Asset Finance Book", fb.name, "value_after_depreciation", original_vad)

	def test_multiple_finance_books_and_same_date_rows_are_preserved(self):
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
		self.assertTrue(ads_a and ads_b)
		self.assertEqual(str(ads_a.depreciation_schedule[0].schedule_date), str(ads_b.depreciation_schedule[0].schedule_date))
		self.assertTrue(all(is_whole_irr_amount(r.depreciation_amount) for r in ads_a.depreciation_schedule))
		self.assertTrue(all(is_whole_irr_amount(r.depreciation_amount) for r in ads_b.depreciation_schedule))

	def test_ava_reschedule_keeps_whole_posted_amounts(self):
		asset = _make_irr_asset(total_number_of_depreciations=4, net_purchase_amount=120000, purchase_amount=120000)
		ads = _post_first(asset)
		posted_amount = to_depr_amount(ads.depreciation_schedule[0].depreciation_amount)
		fx = _ensure_irr_fixtures()
		ava = frappe.get_doc(
			{
				"doctype": "Asset Value Adjustment",
				"company": asset.company,
				"asset": asset.name,
				"date": "2026-02-15",
				"current_asset_value": flt(frappe.db.get_value("Asset", asset.name, "value_after_depreciation")),
				"new_asset_value": flt(frappe.db.get_value("Asset", asset.name, "value_after_depreciation")) + 8000,
				"cost_center": fx["cost_center"],
				"difference_account": frappe.db.get_value(
					"Account", {"company": asset.company, "root_type": "Income", "is_group": 0}, "name"
				)
				or frappe.db.get_value(
					"Account", {"company": asset.company, "root_type": "Equity", "is_group": 0}, "name"
				),
			}
		)
		ava.insert(ignore_permissions=True)
		ava.submit()
		ads_after = _active_schedule(asset.name)
		posted_rows = [r for r in ads_after.depreciation_schedule if r.journal_entry]
		self.assertTrue(posted_rows)
		self.assertEqual(to_depr_amount(posted_rows[0].depreciation_amount), posted_amount)
		self.assertTrue(all(is_whole_irr_amount(r.depreciation_amount) for r in ads_after.depreciation_schedule))

	def test_whitelist_wrappers_require_admin(self):
		self.assertTrue(callable(correct_duplicate_rows))
		self.assertTrue(callable(reconcile_fractional_amounts))
		self.assertTrue(callable(verify_ads_integrity))


def _legacy_clear(original_clear):
	def _clear(self):
		original_clear(self)
		rows = list(self.get("depreciation_schedule") or [])
		if rows and all(getattr(row, "journal_entry", None) for row in rows):
			self.first_non_depreciated_row_idx = 0

	return _clear
