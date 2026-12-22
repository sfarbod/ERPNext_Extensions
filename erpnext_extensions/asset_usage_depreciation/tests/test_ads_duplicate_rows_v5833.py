# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""v5.8.33 — duplicate Asset Depreciation Schedule rows after fully booked AVA.

Run::

    bench --site development.localhost run-tests \\
        --module erpnext_extensions.asset_usage_depreciation.tests.test_ads_duplicate_rows_v5833 \\
        --skip-before-tests
"""

from __future__ import annotations

import unittest

import frappe
from frappe.utils import flt

from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry
from erpnext.assets.doctype.asset_depreciation_schedule.asset_depreciation_schedule import (
	get_asset_depr_schedule_doc,
	reschedule_depreciation,
)
from erpnext.assets.doctype.asset_depreciation_schedule.deppreciation_schedule_controller import (
	DepreciationScheduleController,
)

from erpnext_extensions.asset_usage_depreciation.services.ads_duplicate_rows import (
	classify_schedule_rows,
)
from erpnext_extensions.asset_usage_depreciation.services.ads_fully_booked_guard import (
	install_fully_booked_schedule_guard,
)
from erpnext_extensions.asset_usage_depreciation.services.depr_posting_guard import (
	install_depreciation_idempotency_patch,
	resolve_existing_je_for_row,
)
from erpnext_extensions.asset_usage_depreciation.services.je_link import (
	ensure_depreciation_schedule_je_link,
)
from erpnext_extensions.asset_usage_depreciation.tests.replan_fixtures import ensure_replan_fixtures
from erpnext_extensions.asset_usage_depreciation.tests.test_asset_usage_replan import (
	_active_schedule,
	_make_sl_asset,
)
from erpnext_extensions.asset_usage_depreciation.tests.test_ava_life_final_reval_v5740 import _make_ava


def _fx():
	return ensure_replan_fixtures()


def _post_all(asset):
	ads = _active_schedule(asset.name)
	last_date = ads.depreciation_schedule[-1].schedule_date
	make_depreciation_entry(ads.name, date=last_date)
	return _active_schedule(asset.name)


def _legacy_fully_booked_clear(original_clear):
	def _clear(self):
		original_clear(self)
		rows = list(self.get("depreciation_schedule") or [])
		if rows and all(getattr(row, "journal_entry", None) for row in rows):
			self.first_non_depreciated_row_idx = 0

	return _clear


class TestAdsDuplicateClassificationV5833(unittest.TestCase):
	def test_same_je_keeps_row_matching_posted_amount(self):
		rows = [
			{
				"name": "r1",
				"idx": 1,
				"schedule_date": "2026-04-20",
				"depreciation_amount": 174098,
				"accumulated_depreciation_amount": 5583324,
				"journal_entry": "JE-1",
			},
			{
				"name": "r2",
				"idx": 2,
				"schedule_date": "2026-04-20",
				"depreciation_amount": 748626.16,
				"accumulated_depreciation_amount": 6848626.16,
				"journal_entry": "JE-1",
			},
		]
		je_info = {
			"JE-1": {
				"docstatus": 1,
				"voucher_type": "Depreciation Entry",
				"posted_by_asset": {"1733": 174098},
			}
		}
		out = classify_schedule_rows(
			asset="1733",
			asset_name="Keyboard",
			ads="ADS-1",
			finance_book=None,
			finance_book_id=1,
			rows=rows,
			je_info=je_info,
		)
		by_name = {r["row_name"]: r for r in out}
		self.assertEqual(by_name["r1"]["action"], "Keep")
		self.assertEqual(by_name["r2"]["classification"], "Confirmed Duplicate")
		self.assertEqual(by_name["r2"]["action"], "Delete")

	def test_repeated_date_with_distinct_submitted_jes_is_valid(self):
		rows = [
			{
				"name": "a",
				"idx": 1,
				"schedule_date": "2026-04-20",
				"depreciation_amount": 100,
				"accumulated_depreciation_amount": 100,
				"journal_entry": "JE-A",
			},
			{
				"name": "b",
				"idx": 2,
				"schedule_date": "2026-04-20",
				"depreciation_amount": 40,
				"accumulated_depreciation_amount": 140,
				"journal_entry": "JE-B",
			},
		]
		je_info = {
			"JE-A": {"docstatus": 1, "voucher_type": "Depreciation Entry", "posted_by_asset": {"X": 100}},
			"JE-B": {"docstatus": 1, "voucher_type": "Depreciation Entry", "posted_by_asset": {"X": 40}},
		}
		out = classify_schedule_rows(
			asset="X",
			asset_name="X",
			ads="ADS",
			finance_book=None,
			finance_book_id=1,
			rows=rows,
			je_info=je_info,
		)
		self.assertTrue(all(r["action"] == "Keep" for r in out))
		self.assertTrue(all(r["classification"] == "Valid" for r in out))

	def test_cancelled_je_duplicate_needs_manual_review(self):
		rows = [
			{
				"name": "a",
				"idx": 1,
				"schedule_date": "2026-04-20",
				"depreciation_amount": 100,
				"accumulated_depreciation_amount": 100,
				"journal_entry": "JE-C",
			},
			{
				"name": "b",
				"idx": 2,
				"schedule_date": "2026-04-20",
				"depreciation_amount": 200,
				"accumulated_depreciation_amount": 300,
				"journal_entry": "JE-C",
			},
		]
		je_info = {
			"JE-C": {"docstatus": 2, "voucher_type": "Depreciation Entry", "posted_by_asset": {"X": 100}}
		}
		out = classify_schedule_rows(
			asset="X",
			asset_name="X",
			ads="ADS",
			finance_book=None,
			finance_book_id=1,
			rows=rows,
			je_info=je_info,
		)
		self.assertTrue(all(r["classification"] == "Needs Manual Review" for r in out))

	def test_unposted_regenerated_row_is_confirmed_duplicate(self):
		rows = [
			{
				"name": "posted",
				"idx": 1,
				"schedule_date": "2026-04-20",
				"depreciation_amount": 89357,
				"accumulated_depreciation_amount": 2730820,
				"journal_entry": "JE-P",
			},
			{
				"name": "extra",
				"idx": 2,
				"schedule_date": "2026-04-20",
				"depreciation_amount": 384239.56,
				"accumulated_depreciation_amount": 3184239.56,
				"journal_entry": None,
			},
		]
		je_info = {
			"JE-P": {"docstatus": 1, "voucher_type": "Depreciation Entry", "posted_by_asset": {"1684": 89357}}
		}
		out = classify_schedule_rows(
			asset="1684",
			asset_name="Mouse",
			ads="ADS",
			finance_book=None,
			finance_book_id=1,
			rows=rows,
			je_info=je_info,
		)
		by_name = {r["row_name"]: r for r in out}
		self.assertEqual(by_name["posted"]["action"], "Keep")
		self.assertEqual(by_name["extra"]["action"], "Delete")


class TestAdsDuplicateRowsIntegrationV5833(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		_fx()
		install_fully_booked_schedule_guard()
		install_depreciation_idempotency_patch()

	def _fully_booked_asset(self, periods=4, amount=120000):
		asset = _make_sl_asset(
			total_number_of_depreciations=periods,
			net_purchase_amount=amount,
			purchase_amount=amount,
			depreciation_start_date="2026-01-31",
			available_for_use_date="2026-01-01",
			purchase_date="2026-01-01",
		)
		ads = _post_all(asset)
		self.assertEqual(len(ads.depreciation_schedule), periods)
		self.assertTrue(all(r.journal_entry for r in ads.depreciation_schedule))
		return asset

	def test_initial_schedule_generation(self):
		asset = _make_sl_asset(total_number_of_depreciations=4, net_purchase_amount=120000, purchase_amount=120000)
		ads = _active_schedule(asset.name)
		self.assertEqual(len(ads.depreciation_schedule), 4)
		self.assertEqual(len({str(r.schedule_date) for r in ads.depreciation_schedule}), 4)

	def test_repeated_schedule_generation_is_idempotent(self):
		asset = _make_sl_asset(total_number_of_depreciations=4, net_purchase_amount=120000, purchase_amount=120000)
		ads = _active_schedule(asset.name)
		before = [(str(r.schedule_date), flt(r.depreciation_amount), r.journal_entry) for r in ads.depreciation_schedule]
		fb = frappe.get_doc("Asset", asset.name).finance_books[0]
		ads.create_depreciation_schedule(fb)
		ads.create_depreciation_schedule(fb)
		after = [(str(r.schedule_date), flt(r.depreciation_amount), r.journal_entry) for r in ads.depreciation_schedule]
		self.assertEqual(len(after), 4)
		self.assertEqual([x[0] for x in before], [x[0] for x in after])

	def test_fully_booked_ava_does_not_append_duplicate_dates(self):
		asset = self._fully_booked_asset()
		ads_before = _active_schedule(asset.name)
		jes = [r.journal_entry for r in ads_before.depreciation_schedule]
		amounts = [flt(r.depreciation_amount) for r in ads_before.depreciation_schedule]
		asset.reload()
		new_value = flt(asset.value_after_depreciation) + 50000
		_make_ava(asset, new_value, "2026-05-15").submit()
		ads_after = _active_schedule(asset.name)
		dates = [str(r.schedule_date) for r in ads_after.depreciation_schedule]
		self.assertEqual(len(dates), len(set(dates)))
		self.assertEqual(len(ads_after.depreciation_schedule), 4)
		self.assertEqual([r.journal_entry for r in ads_after.depreciation_schedule], jes)
		self.assertEqual([flt(r.depreciation_amount) for r in ads_after.depreciation_schedule], amounts)

	def test_legacy_clear_without_guard_reproduces_asset_1733_append(self):
		asset = self._fully_booked_asset()
		from erpnext_extensions.asset_usage_depreciation.services import ads_fully_booked_guard as guard

		install_fully_booked_schedule_guard()
		saved = DepreciationScheduleController.clear
		saved_original = guard._ORIGINAL_CLEAR
		core_clear = guard._ORIGINAL_CLEAR or saved
		DepreciationScheduleController.clear = _legacy_fully_booked_clear(core_clear)
		try:
			ads = _active_schedule(asset.name)
			temp = frappe.copy_doc(ads)
			fb = frappe.get_doc("Asset", asset.name).finance_books[0]
			fb.value_after_depreciation = flt(fb.value_after_depreciation) + 50000
			temp.create_depreciation_schedule(fb)
			dates = [str(r.schedule_date) for r in temp.depreciation_schedule]
			self.assertGreater(len(dates), len(set(dates)))
			self.assertEqual(len(temp.depreciation_schedule), 8)
			self.assertTrue(all(r.journal_entry for r in temp.depreciation_schedule[:4]))
			self.assertTrue(all(not r.journal_entry for r in temp.depreciation_schedule[4:]))
		finally:
			DepreciationScheduleController.clear = saved
			guard._ORIGINAL_CLEAR = saved_original

	def test_guard_blocks_legacy_fully_booked_append(self):
		asset = self._fully_booked_asset()
		from erpnext_extensions.asset_usage_depreciation.services import ads_fully_booked_guard as guard

		install_fully_booked_schedule_guard()
		saved = DepreciationScheduleController.clear
		saved_original = guard._ORIGINAL_CLEAR
		core_clear = guard._ORIGINAL_CLEAR or saved
		DepreciationScheduleController.clear = _legacy_fully_booked_clear(core_clear)
		guard._PATCHED = False
		install_fully_booked_schedule_guard()
		try:
			ads = _active_schedule(asset.name)
			temp = frappe.copy_doc(ads)
			fb = frappe.get_doc("Asset", asset.name).finance_books[0]
			fb.value_after_depreciation = flt(fb.value_after_depreciation) + 50000
			temp.create_depreciation_schedule(fb)
			dates = [str(r.schedule_date) for r in temp.depreciation_schedule]
			self.assertEqual(len(temp.depreciation_schedule), 4)
			self.assertEqual(len(dates), len(set(dates)))
		finally:
			DepreciationScheduleController.clear = saved
			guard._ORIGINAL_CLEAR = saved_original
			guard._PATCHED = True

	def test_repeated_ava_processing_stays_idempotent(self):
		asset = self._fully_booked_asset()
		asset.reload()
		_make_ava(asset, flt(asset.value_after_depreciation) + 10000, "2026-05-15").submit()
		first = _active_schedule(asset.name)
		asset.reload()
		reschedule_depreciation(asset, "v5.8.33 repeated reschedule")
		second = _active_schedule(asset.name)
		self.assertEqual(len(first.depreciation_schedule), len(second.depreciation_schedule))
		self.assertEqual(
			[str(r.schedule_date) for r in first.depreciation_schedule],
			[str(r.schedule_date) for r in second.depreciation_schedule],
		)
		self.assertEqual(len({str(r.schedule_date) for r in second.depreciation_schedule}), len(second.depreciation_schedule))

	def test_multiple_finance_books_keep_separate_schedules(self):
		fx = _fx()
		asset = _make_sl_asset(
			total_number_of_depreciations=4,
			net_purchase_amount=120000,
			purchase_amount=120000,
			finance_books=[
				{
					"finance_book": fx["finance_book"],
					"depreciation_method": "Straight Line",
					"frequency_of_depreciation": 1,
					"total_number_of_depreciations": 4,
					"expected_value_after_useful_life": 0,
					"depreciation_start_date": "2026-01-31",
				},
				{
					"finance_book": fx["finance_book_wdv"],
					"depreciation_method": "Straight Line",
					"frequency_of_depreciation": 1,
					"total_number_of_depreciations": 4,
					"expected_value_after_useful_life": 0,
					"depreciation_start_date": "2026-01-31",
				},
			],
		)
		ads_a = get_asset_depr_schedule_doc(asset.name, "Active", fx["finance_book"])
		ads_b = get_asset_depr_schedule_doc(asset.name, "Active", fx["finance_book_wdv"])
		self.assertIsNotNone(ads_a)
		self.assertIsNotNone(ads_b)
		self.assertNotEqual(ads_a.name, ads_b.name)
		self.assertEqual(len(ads_a.depreciation_schedule), 4)
		self.assertEqual(len(ads_b.depreciation_schedule), 4)

	def test_cancelled_and_submitted_journal_entries(self):
		asset = _make_sl_asset(total_number_of_depreciations=4, net_purchase_amount=120000, purchase_amount=120000)
		ads = _active_schedule(asset.name)
		first_date = ads.depreciation_schedule[0].schedule_date
		make_depreciation_entry(ads.name, date=first_date)
		ads = _active_schedule(asset.name)
		je_name = ads.depreciation_schedule[0].journal_entry
		self.assertTrue(je_name)
		frappe.get_doc("Journal Entry", je_name).cancel()
		ads = _active_schedule(asset.name)
		self.assertFalse(ads.depreciation_schedule[0].journal_entry)
		asset.reload()
		_make_ava(asset, flt(asset.value_after_depreciation) - 1000, "2026-02-15").submit()
		ads_after = _active_schedule(asset.name)
		dates = [str(r.schedule_date) for r in ads_after.depreciation_schedule]
		self.assertEqual(len(dates), len(set(dates)))

	def test_posting_guard_does_not_link_je_already_used_on_schedule(self):
		asset = self._fully_booked_asset()
		ads = _active_schedule(asset.name)
		posted = ads.depreciation_schedule[0]
		fake = frappe._dict(
			{
				"name": "fake-dup-row",
				"parent": ads.name,
				"schedule_date": posted.schedule_date,
				"depreciation_amount": flt(posted.depreciation_amount) + 10,
				"journal_entry": None,
			}
		)
		linked_before = frappe.db.get_value("Depreciation Schedule", posted.name, "journal_entry")
		existing = resolve_existing_je_for_row(asset.name, fake, asset.company)
		self.assertEqual(existing, posted.journal_entry)
		self.assertEqual(
			frappe.db.get_value("Depreciation Schedule", posted.name, "journal_entry"),
			linked_before,
		)
		self.assertFalse(
			frappe.db.exists("Depreciation Schedule", {"name": "fake-dup-row", "journal_entry": posted.journal_entry})
		)

	def test_je_link_does_not_attach_je_already_used_on_schedule(self):
		asset = self._fully_booked_asset()
		ads = _active_schedule(asset.name)
		posted = ads.depreciation_schedule[0]
		je = frappe.get_doc("Journal Entry", posted.journal_entry)
		# Simulate a regenerated unposted row that shares the posted date and amount.
		ads.append(
			"depreciation_schedule",
			{
				"schedule_date": posted.schedule_date,
				"depreciation_amount": posted.depreciation_amount,
				"accumulated_depreciation_amount": posted.accumulated_depreciation_amount,
			},
		)
		ads.flags.ignore_permissions = True
		ads.flags.ignore_validate_update_after_submit = True
		ads.flags.skip_iran_ads_normalize = True
		ads.save()
		ads = _active_schedule(asset.name)
		dup = ads.depreciation_schedule[-1]
		self.assertFalse(dup.journal_entry)
		ensure_depreciation_schedule_je_link(je)
		ads = _active_schedule(asset.name)
		linked = [r for r in ads.depreciation_schedule if r.journal_entry == je.name]
		self.assertEqual(len(linked), 1)
		self.assertEqual(linked[0].name, posted.name)
		self.assertFalse(frappe.db.get_value("Depreciation Schedule", dup.name, "journal_entry"))
		# Restore the fully booked schedule used by later assertions in this process.
		ads = frappe.get_doc("Asset Depreciation Schedule", ads.name)
		ads.set("depreciation_schedule", [r for r in ads.depreciation_schedule if r.name != dup.name])
		for idx, row in enumerate(ads.depreciation_schedule, start=1):
			row.idx = idx
		ads.flags.ignore_permissions = True
		ads.flags.ignore_validate_update_after_submit = True
		ads.flags.skip_iran_ads_normalize = True
		ads.save()
