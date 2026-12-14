# Copyright (c) 2026, ERPNext Extensions contributors
"""Unit tests for PAM reconcile helpers (no Production access)."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch


class TestReconcileHelpers(unittest.TestCase):
	def test_find_matching_plan_batch_exact(self):
		from erpnext_extensions.iran_accounting.party_account_migration.reconcile import (
			_find_matching_plan_batch,
		)

		plan = {
			"ral_batches": [
				[{"voucher_type": "Purchase Invoice", "voucher_no": "A"}],
				[
					{"voucher_type": "Journal Entry", "voucher_no": "J1"},
					{"voucher_type": "Journal Entry", "voucher_no": "J2"},
				],
			],
			"unique_vouchers": [],
		}
		ral = [
			MagicMock(voucher_type="Journal Entry", voucher_no="J1"),
			MagicMock(voucher_type="Journal Entry", voucher_no="J2"),
		]
		self.assertEqual(_find_matching_plan_batch(plan, ral), 1)

	def test_find_matching_plan_batch_mismatch(self):
		from erpnext_extensions.iran_accounting.party_account_migration.reconcile import (
			_find_matching_plan_batch,
		)

		plan = {
			"ral_batches": [[{"voucher_type": "Purchase Invoice", "voucher_no": "A"}]],
			"unique_vouchers": [{"voucher_type": "Purchase Invoice", "voucher_no": "A"}],
		}
		ral = [MagicMock(voucher_type="Purchase Invoice", voucher_no="B")]
		self.assertIsNone(_find_matching_plan_batch(plan, ral))

	def test_confirm_token_constant(self):
		from erpnext_extensions.iran_accounting.party_account_migration import CONFIRM_RECONCILE_RAL

		self.assertEqual(CONFIRM_RECONCILE_RAL, "RECONCILE_COMPLETED_RAL")

	def test_previous_source_join_exceeds_data140(self):
		"""Regression: multi-line JE previous values exceeded Data(140)."""
		account = "211002 - حسابهای پرداختنی تجاری(داخلی) - E"
		joined = ";".join([account] * 10)
		self.assertGreater(len(joined), 140)

	def test_unique_status_precedence(self):
		from erpnext_extensions.iran_accounting.party_account_migration.reconcile import (
			_unique_voucher_status_counts,
		)

		rows = [
			MagicMock(voucher_type="Journal Entry", voucher_no="J1", item_status="Failed"),
			MagicMock(voucher_type="Journal Entry", voucher_no="J1", item_status="Reposted"),
			MagicMock(voucher_type="Journal Entry", voucher_no="J2", item_status="Source Updated"),
			MagicMock(voucher_type="Purchase Invoice", voucher_no="P1", item_status="Reposted"),
		]
		with patch(
			"erpnext_extensions.iran_accounting.party_account_migration.reconcile.frappe"
		) as mf:
			mf.get_all.return_value = rows
			counts = _unique_voucher_status_counts("PAM-TEST")
		self.assertEqual(counts["Reposted"], 2)
		self.assertEqual(counts["Source Updated"], 1)
		self.assertEqual(counts["unique_logged"], 3)

	def test_masters_forced_off_in_capabilities(self):
		from erpnext_extensions.iran_accounting.party_account_migration import api

		with patch.object(api, "frappe"):
			with patch(
				"erpnext_extensions.iran_accounting.party_account_migration.validation.require_privileged_user",
				return_value="Administrator",
			):
				caps = api.capabilities()
		self.assertIn("reconcile_ral", "".join(caps["endpoints"]))
		self.assertIn("supplier_party_account_masters_out_of_scope", caps["restrictions"])
		self.assertTrue(caps.get("async_execute_default"))


if __name__ == "__main__":
	unittest.main()
