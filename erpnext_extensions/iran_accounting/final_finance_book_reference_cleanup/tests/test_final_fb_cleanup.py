# Copyright (c) 2026, ERPNext Extensions contributors
from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext_extensions.iran_accounting.final_finance_book_reference_cleanup import (
	CONFIRM_EXECUTE,
	CONFIRM_RESTORE,
	DEFAULT_COMPANY,
	DEFAULT_SOURCE_FINANCE_BOOK,
)
from erpnext_extensions.iran_accounting.final_finance_book_reference_cleanup import api, service


class TestFinalFBCleanup(FrappeTestCase):
	def test_dry_run_no_mutation(self):
		before_afb = frappe.db.sql(
			"""
			SELECT COUNT(*) FROM `tabAsset Finance Book`
			WHERE parenttype='Asset Category' AND finance_book=%s
			""",
			DEFAULT_SOURCE_FINANCE_BOOK,
		)[0][0]
		before_acap = frappe.db.count(
			"Asset Capitalization", {"finance_book": DEFAULT_SOURCE_FINANCE_BOOK}
		)
		result = service.dry_run(company=DEFAULT_COMPANY, persist=0)
		after_afb = frappe.db.sql(
			"""
			SELECT COUNT(*) FROM `tabAsset Finance Book`
			WHERE parenttype='Asset Category' AND finance_book=%s
			""",
			DEFAULT_SOURCE_FINANCE_BOOK,
		)[0][0]
		after_acap = frappe.db.count(
			"Asset Capitalization", {"finance_book": DEFAULT_SOURCE_FINANCE_BOOK}
		)
		self.assertEqual(before_afb, after_afb)
		self.assertEqual(before_acap, after_acap)
		self.assertTrue(result["dry_run_only"])
		self.assertIn("plan_hash", result)

	def test_execute_requires_confirm(self):
		plan = service.dry_run(company=DEFAULT_COMPANY, persist=0)
		with self.assertRaises(frappe.ValidationError):
			service.execute(
				confirm="WRONG",
				idempotency_key="ffbc-test-bad",
				plan_hash=plan["plan_hash"],
			)

	def test_stale_plan_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			service.execute(
				confirm=CONFIRM_EXECUTE,
				idempotency_key="ffbc-test-stale",
				plan_hash="0" * 64,
			)

	def test_capabilities(self):
		caps = api.capabilities()
		self.assertEqual(caps["confirm_execute"], CONFIRM_EXECUTE)
		self.assertEqual(caps["confirm_restore"], CONFIRM_RESTORE)

	def test_guest_denied(self):
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				service.dry_run(persist=0)
		finally:
			frappe.set_user("Administrator")
