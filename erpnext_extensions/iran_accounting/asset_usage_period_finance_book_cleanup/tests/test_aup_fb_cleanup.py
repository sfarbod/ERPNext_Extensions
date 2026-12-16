# Copyright (c) 2026, ERPNext Extensions contributors
from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup import (
	CONFIRM_EXECUTE,
	DEFAULT_COMPANY,
	DEFAULT_SOURCE_FINANCE_BOOK,
)
from erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup import api, service


class TestAUPFinanceBookCleanup(FrappeTestCase):
	def test_dry_run_no_mutation(self):
		before = frappe.db.count(
			"Asset Usage Replan Log", {"finance_book": DEFAULT_SOURCE_FINANCE_BOOK}
		)
		result = service.dry_run(company=DEFAULT_COMPANY, persist=0)
		after = frappe.db.count(
			"Asset Usage Replan Log", {"finance_book": DEFAULT_SOURCE_FINANCE_BOOK}
		)
		self.assertEqual(before, after)
		self.assertTrue(result["dry_run_only"])
		self.assertIn("plan_hash", result)
		self.assertIn("note", result)

	def test_execute_requires_confirm(self):
		plan = service.dry_run(company=DEFAULT_COMPANY, persist=0)
		with self.assertRaises(frappe.ValidationError):
			service.execute(
				confirm="WRONG",
				idempotency_key="aupfb-test-bad-confirm",
				plan_hash=plan["plan_hash"],
			)

	def test_execute_requires_idempotency_key(self):
		plan = service.dry_run(company=DEFAULT_COMPANY, persist=0)
		with self.assertRaises(frappe.ValidationError):
			service.execute(
				confirm=CONFIRM_EXECUTE,
				idempotency_key=None,
				plan_hash=plan["plan_hash"],
			)

	def test_stale_plan_hash_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			service.execute(
				confirm=CONFIRM_EXECUTE,
				idempotency_key="aupfb-test-stale-hash",
				plan_hash="0" * 64,
			)

	def test_capabilities_token(self):
		caps = api.capabilities()
		self.assertEqual(caps["confirm_execute"], CONFIRM_EXECUTE)
		self.assertEqual(caps["target_field"], "Asset Usage Replan Log.finance_book")

	def test_recovery_guidance_without_confirm(self):
		guide = service.recovery(migration_id="AUPFB-NOEXIST-GUIDE")
		# without confirm returns guidance (and does not require existing id for guidance path
		# when confirm omitted — but missing id still ok for guidance)
		self.assertTrue(guide.get("rollback_supported"))
		self.assertEqual(guide.get("confirm_restore"), "RESTORE_AUP_FINANCE_BOOK")

	def test_inventory_classifies_submitted_parent(self):
		items = service._inventory(DEFAULT_COMPANY, DEFAULT_SOURCE_FINANCE_BOOK)
		# After local cleanup this may be empty; still must return list
		self.assertIsInstance(items, list)
		for item in items:
			self.assertIn(item["parent_docstatus"], (0, 1, 2))
			self.assertEqual(item["doctype"], "Asset Usage Replan Log")

	def test_permission_denied_for_guest(self):
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				service.dry_run(persist=0)
		finally:
			frappe.set_user("Administrator")
