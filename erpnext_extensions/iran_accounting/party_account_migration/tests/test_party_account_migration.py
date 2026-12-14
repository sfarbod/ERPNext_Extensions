# Copyright (c) 2026, ERPNext Extensions contributors
"""Unit/integration tests for Party Account Migration validation and helpers."""

from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from erpnext_extensions.iran_accounting.party_account_migration.excel_loader import (
	account_code,
	codes_match,
	infer_doctype,
	money,
)
from erpnext_extensions.iran_accounting.party_account_migration.validation import build_dry_run_plan


class TestPartyAccountMigrationHelpers(FrappeTestCase):
	def test_infer_doctype(self):
		self.assertEqual(infer_doctype("ACC-PINV-2026-00001"), "Purchase Invoice")
		self.assertEqual(infer_doctype("ACC-PAY-2026-00001"), "Payment Entry")
		self.assertEqual(infer_doctype("ACC-JV-1405-1"), "Journal Entry")
		self.assertIsNone(infer_doctype("X-1"))

	def test_codes_match(self):
		self.assertTrue(codes_match("211002", "211002 - حسابهای پرداختنی تجاری(داخلی) - E"))
		self.assertFalse(codes_match("211002", "211220 - x - E"))
		self.assertEqual(account_code("211002 - x - E"), "211002")

	def test_money(self):
		self.assertEqual(str(money(10)), "10.00")
		self.assertEqual(str(money(None)), "0.00")


class TestPartyAccountMigrationValidation(FrappeTestCase):
	def test_missing_document(self):
		rows = [
			{
				"excel_row": 1,
				"document_number": "ACC-PINV-DOES-NOT-EXIST-99999",
				"doctype": "Purchase Invoice",
				"old_account_code": "211002",
				"new_account_code": "211220",
				"debit": money(0),
				"credit": money(1),
				"party": "SUP-00001",
				"party_name": "x",
			}
		]
		plan = build_dry_run_plan(rows, company=frappe.db.get_single_value("Global Defaults", "default_company"))
		self.assertEqual(plan["rows"][0]["validation_status"], "REQUIRES_MANUAL_REVIEW")

	def test_missing_new_account(self):
		# Pick an existing PI if any
		pi = frappe.db.get_value("Purchase Invoice", {"docstatus": 1}, ["name", "supplier", "credit_to", "company"], as_dict=True)
		if not pi:
			self.skipTest("No submitted Purchase Invoice")
		old_code = account_code(pi.credit_to)
		rows = [
			{
				"excel_row": 1,
				"document_number": pi.name,
				"doctype": "Purchase Invoice",
				"old_account_code": old_code,
				"new_account_code": "999999",
				"debit": money(0),
				"credit": money(1),
				"party": pi.supplier,
				"party_name": "",
			}
		]
		plan = build_dry_run_plan(rows, company=pi.company)
		self.assertEqual(plan["rows"][0]["validation_status"], "NEW_ACCOUNT_NOT_FOUND")

	def test_wrong_party(self):
		pi = frappe.db.get_value("Purchase Invoice", {"docstatus": 1}, ["name", "supplier", "credit_to", "company"], as_dict=True)
		if not pi:
			self.skipTest("No submitted Purchase Invoice")
		old_code = account_code(pi.credit_to)
		# find another supplier
		other = frappe.db.get_value("Supplier", {"name": ["!=", pi.supplier]}, "name")
		if not other:
			self.skipTest("No alternate supplier")
		new_code = "211220" if old_code != "211220" else "211002"
		rows = [
			{
				"excel_row": 1,
				"document_number": pi.name,
				"doctype": "Purchase Invoice",
				"old_account_code": old_code,
				"new_account_code": new_code,
				"debit": money(0),
				"credit": money(1),
				"party": other,
				"party_name": "",
			}
		]
		plan = build_dry_run_plan(rows, company=pi.company)
		self.assertEqual(plan["rows"][0]["validation_status"], "PARTY_MISMATCH")

	def test_duplicate_mapping_flag(self):
		pi = frappe.db.get_value("Purchase Invoice", {"docstatus": 1}, ["name", "supplier", "credit_to", "company"], as_dict=True)
		if not pi:
			self.skipTest("No submitted Purchase Invoice")
		old_code = account_code(pi.credit_to)
		new_code = "211220" if old_code != "211220" else "211002"
		base = {
			"document_number": pi.name,
			"doctype": "Purchase Invoice",
			"old_account_code": old_code,
			"new_account_code": new_code,
			"debit": money(0),
			"credit": money(1),
			"party": pi.supplier,
			"party_name": "",
		}
		rows = [{**base, "excel_row": 1}, {**base, "excel_row": 2}]
		plan = build_dry_run_plan(rows, company=pi.company)
		self.assertTrue(all(r["validation_status"] == "DUPLICATE_MAPPING" for r in plan["rows"]))
