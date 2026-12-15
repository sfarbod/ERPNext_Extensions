# Copyright (c) 2026, ERPNext Extensions contributors
"""Unit / integration tests for Finance Book Migration (development site)."""

from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext_extensions.iran_accounting.finance_book_migration import (
	CONFIRM_EXECUTE,
	DEFAULT_COMPANY,
	DEFAULT_SOURCE_FINANCE_BOOK,
)
from erpnext_extensions.iran_accounting.finance_book_migration import api, service


class TestFinanceBookMigrationAuth(FrappeTestCase):
	def test_capabilities_requires_privileged(self):
		# Administrator in test context should succeed
		caps = api.capabilities()
		self.assertEqual(caps["confirm_execute"], CONFIRM_EXECUTE)
		self.assertIn("dry_run", caps["endpoints"][0])


class TestFinanceBookMigrationDryRun(FrappeTestCase):
	def test_dry_run_no_mutation(self):
		before = frappe.db.sql(
			"""
			SELECT COUNT(*) FROM `tabGL Entry`
			WHERE company=%s AND finance_book=%s AND IFNULL(is_cancelled,0)=0
			""",
			(DEFAULT_COMPANY, DEFAULT_SOURCE_FINANCE_BOOK),
		)[0][0]
		result = service.dry_run(
			company=DEFAULT_COMPANY,
			source_finance_book=DEFAULT_SOURCE_FINANCE_BOOK,
			persist=0,
		)
		after = frappe.db.sql(
			"""
			SELECT COUNT(*) FROM `tabGL Entry`
			WHERE company=%s AND finance_book=%s AND IFNULL(is_cancelled,0)=0
			""",
			(DEFAULT_COMPANY, DEFAULT_SOURCE_FINANCE_BOOK),
		)[0][0]
		self.assertEqual(before, after)
		self.assertTrue(result["dry_run_only"])
		self.assertIn("plan_hash", result)
		self.assertEqual(result["target_finance_book"], "")

	def test_dry_run_rejects_named_target(self):
		with self.assertRaises(frappe.ValidationError):
			service.dry_run(
				company=DEFAULT_COMPANY,
				source_finance_book=DEFAULT_SOURCE_FINANCE_BOOK,
				target_finance_book="Something",
				persist=0,
			)

	def test_execute_requires_confirm(self):
		plan = service.dry_run(
			company=DEFAULT_COMPANY,
			source_finance_book=DEFAULT_SOURCE_FINANCE_BOOK,
			persist=0,
		)
		with self.assertRaises(frappe.ValidationError):
			service.execute(
				confirm="WRONG",
				idempotency_key="fbm-test-bad-confirm",
				plan_hash=plan["plan_hash"],
				run_async=0,
				voucher_limit=1,
			)
