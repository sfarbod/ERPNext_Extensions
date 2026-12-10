# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""v5.8.17 — depreciation posting guard signature compatibility + idempotency."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, today

from erpnext_extensions.asset_usage_depreciation.services import depr_posting_guard as guard


def _row(schedule_date=None, journal_entry=None, amount=1000, name="row-1"):
	return SimpleNamespace(
		name=name,
		schedule_date=schedule_date or today(),
		journal_entry=journal_entry,
		depreciation_amount=amount,
	)


def _asset(name="AST-1", company="Test Co"):
	return SimpleNamespace(name=name, company=company)


class TestDeprPostingGuardSignatureV5817(FrappeTestCase):
	"""Unit: guard accepts current Core (≥16.54) positional call shape."""

	_saved_core = None
	_saved_uses_sch = None
	_saved_patched = None

	def setUp(self):
		# Snapshot live Core binding so tearDown can undo per-test mocks.
		self._saved_core = guard._core_make_journal_entry_for_depreciation
		self._saved_uses_sch = guard._CORE_USES_SCH_IDX
		self._saved_patched = guard._PATCHED
		import erpnext.assets.doctype.asset.depreciation as depr_mod

		already = getattr(
			depr_mod._make_journal_entry_for_depreciation, "_is_depr_posting_guard", False
		)
		if not already:
			guard.install_depreciation_idempotency_patch()
			self._saved_core = guard._core_make_journal_entry_for_depreciation
			self._saved_uses_sch = guard._CORE_USES_SCH_IDX
			self._saved_patched = guard._PATCHED

	def tearDown(self):
		# Restore real Core forward target — never leave a test double installed.
		guard._core_make_journal_entry_for_depreciation = self._saved_core
		guard._CORE_USES_SCH_IDX = self._saved_uses_sch
		guard._PATCHED = bool(self._saved_patched)
		import erpnext.assets.doctype.asset.depreciation as depr_mod

		if not getattr(depr_mod._make_journal_entry_for_depreciation, "_is_depr_posting_guard", False):
			guard._PATCHED = False
			guard.install_depreciation_idempotency_patch()

	def test_core_uses_sch_idx_false_on_current_erpnext(self):
		"""Live ERPNext 16.54+ Core must not expose sch_start_idx."""
		import erpnext.assets.doctype.asset.depreciation as depr_mod

		# Ensure we inspect real Core, not the guard
		guard.install_depreciation_idempotency_patch()
		self.assertFalse(guard.core_uses_sch_idx(guard._core_make_journal_entry_for_depreciation))
		self.assertFalse(guard._CORE_USES_SCH_IDX)

	def test_new_signature_call_forwards_without_typeerror(self):
		"""Core ≥16.54 call shape (5 trailing args) must not raise TypeError."""
		calls = []

		def fake_core(*a, **k):
			calls.append((a, k))
			return "ok"

		guard._core_make_journal_entry_for_depreciation = fake_core
		guard._CORE_USES_SCH_IDX = False

		ads = SimpleNamespace()
		asset = _asset()
		row = _row()

		with (
			patch.object(guard, "resolve_existing_je_for_row", return_value=None),
			patch.object(guard, "_is_asset_claimed", return_value=False),
		):
			out = guard.guarded_make_journal_entry_for_depreciation(
				ads,
				asset,
				today(),
				row,
				"Cost Center - X",
				"ACC-JV-.YYYY.-",
				"Accum Depr - X",
				"Depreciation - X",
				[],
			)

		self.assertEqual(out, "ok")
		self.assertEqual(len(calls), 1)
		# 9 positional args, no sch indices
		self.assertEqual(len(calls[0][0]), 9)
		self.assertEqual(calls[0][0][4], "Cost Center - X")
		self.assertEqual(calls[0][0][7], "Depreciation - X")

	def test_legacy_signature_call_forwards_sch_indices(self):
		"""Core ≤16.53 call shape (7 trailing args) must forward sch indices."""
		calls = []

		def fake_core(*a, **k):
			calls.append(a)
			return "ok"

		guard._core_make_journal_entry_for_depreciation = fake_core
		guard._CORE_USES_SCH_IDX = True

		with (
			patch.object(guard, "resolve_existing_je_for_row", return_value=None),
			patch.object(guard, "_is_asset_claimed", return_value=False),
		):
			guard.guarded_make_journal_entry_for_depreciation(
				SimpleNamespace(),
				_asset(),
				today(),
				_row(),
				2,  # sch_start_idx
				5,  # sch_end_idx
				"CC",
				"SERIES",
				"CRED",
				"DEB",
				[],
			)

		self.assertEqual(len(calls), 1)
		self.assertEqual(len(calls[0]), 11)
		self.assertEqual(calls[0][4], 2)
		self.assertEqual(calls[0][5], 5)

	def test_skips_future_schedule_date(self):
		calls = []
		guard._core_make_journal_entry_for_depreciation = lambda *a, **k: calls.append(a)
		guard._CORE_USES_SCH_IDX = False

		future = add_days(today(), 30)
		guard.guarded_make_journal_entry_for_depreciation(
			SimpleNamespace(),
			_asset(),
			today(),
			_row(schedule_date=future),
			"CC",
			None,
			"CRED",
			"DEB",
			[],
		)
		self.assertEqual(calls, [])

	def test_links_existing_je_without_calling_core(self):
		calls = []
		guard._core_make_journal_entry_for_depreciation = lambda *a, **k: calls.append(a)
		guard._CORE_USES_SCH_IDX = False

		with (
			patch.object(guard, "resolve_existing_je_for_row", return_value="JE-EXIST"),
			patch.object(guard, "_warn_amount_mismatch"),
			patch.object(guard, "_is_asset_claimed", return_value=False),
		):
			out = guard.guarded_make_journal_entry_for_depreciation(
				SimpleNamespace(),
				_asset(),
				today(),
				_row(),
				"CC",
				None,
				"CRED",
				"DEB",
				[],
			)
		self.assertIsNone(out)
		self.assertEqual(calls, [])

	def test_campaign_claim_skips_core(self):
		calls = []
		guard._core_make_journal_entry_for_depreciation = lambda *a, **k: calls.append(a)
		guard._CORE_USES_SCH_IDX = False

		with patch.object(guard, "_is_asset_claimed", return_value=True):
			guard.guarded_make_journal_entry_for_depreciation(
				SimpleNamespace(),
				_asset(),
				today(),
				_row(),
				"CC",
				None,
				"CRED",
				"DEB",
				[],
			)
		self.assertEqual(calls, [])

	def test_install_patch_binds_current_signature(self):
		import inspect

		import erpnext.assets.doctype.asset.depreciation as depr_mod

		guard.install_depreciation_idempotency_patch()
		self.assertTrue(guard._PATCHED)
		self.assertTrue(
			getattr(depr_mod._make_journal_entry_for_depreciation, "_is_depr_posting_guard", False)
		)
		self.assertFalse(guard._CORE_USES_SCH_IDX)
		self.assertIsNotNone(guard._core_make_journal_entry_for_depreciation)
		self.assertNotIn(
			"sch_start_idx",
			inspect.signature(guard._core_make_journal_entry_for_depreciation).parameters,
		)
		# Second install is a no-op
		prev_core = guard._core_make_journal_entry_for_depreciation
		guard.install_depreciation_idempotency_patch()
		self.assertIs(guard._core_make_journal_entry_for_depreciation, prev_core)


class TestDeprPostingGuardLivePostingV5817(FrappeTestCase):
	"""Integration against site data when a due ADS row exists."""

	def setUp(self):
		guard.install_depreciation_idempotency_patch()
		frappe.set_user("Administrator")

	def _find_due_ads(self):
		rows = frappe.db.sql(
			"""
			select ads.name as ads, a.name as asset
			from `tabAsset Depreciation Schedule` ads
			inner join `tabAsset` a on a.name = ads.asset
			  and a.docstatus = 1 and a.calculate_depreciation = 1
			  and ifnull(a.status, '') not in ('Sold', 'Scrapped', 'Fully Depreciated')
			inner join `tabDepreciation Schedule` ds on ds.parent = ads.name
			  and ifnull(ds.journal_entry, '') = ''
			  and ds.schedule_date <= %s
			where ads.docstatus = 1
			limit 1
			""",
			(today(),),
			as_dict=True,
		)
		return rows[0] if rows else None

	def test_make_depreciation_entry_no_typeerror(self):
		sample = self._find_due_ads()
		if not sample:
			self.skipTest("No due unposted ADS row on site")

		from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry

		# Must not raise TypeError (the v5.8.17 regression). Other accounting
		# validation errors are acceptable for arbitrary site assets.
		try:
			make_depreciation_entry(sample.ads, date=today())
		except TypeError as e:
			self.fail(f"TypeError from signature mismatch: {e}")
		except Exception:
			# Configuration / data issues on arbitrary assets are out of scope
			pass

	def test_repeated_make_depreciation_entry_no_duplicate_jes(self):
		sample = self._find_due_ads()
		if not sample:
			self.skipTest("No due unposted ADS row on site")

		from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry

		def count_jes(asset):
			return len(guard.find_submitted_depreciation_jes(asset, today()))

		# Post once for today-or-earlier due rows (may span multiple schedule dates)
		try:
			make_depreciation_entry(sample.ads, date=today())
		except TypeError as e:
			self.fail(f"TypeError from signature mismatch: {e}")
		except Exception:
			self.skipTest("Asset posting blocked by site configuration/data")

		after_first = frappe.db.sql(
			"""
			select count(distinct je.name)
			from `tabJournal Entry` je
			inner join `tabJournal Entry Account` jea on jea.parent = je.name
			where je.voucher_type = 'Depreciation Entry' and je.docstatus = 1
			  and jea.reference_type = 'Asset' and jea.reference_name = %s
			  and jea.debit > 0
			""",
			(sample.asset,),
		)[0][0]

		# Repeat — idempotent guard must not create extras
		make_depreciation_entry(sample.ads, date=today())
		make_depreciation_entry(sample.ads, date=today())

		after_repeat = frappe.db.sql(
			"""
			select count(distinct je.name)
			from `tabJournal Entry` je
			inner join `tabJournal Entry Account` jea on jea.parent = je.name
			where je.voucher_type = 'Depreciation Entry' and je.docstatus = 1
			  and jea.reference_type = 'Asset' and jea.reference_name = %s
			  and jea.debit > 0
			""",
			(sample.asset,),
		)[0][0]
		self.assertEqual(after_first, after_repeat)
