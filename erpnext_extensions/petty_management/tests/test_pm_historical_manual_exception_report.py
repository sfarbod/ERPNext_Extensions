# Copyright (c) 2026, ERPNext Extensions contributors
"""Read-only historical manual exception report checks."""

from __future__ import annotations

import unittest

import frappe
from frappe.utils import flt

from erpnext_extensions.petty_management.services.historical_manual_exception_service import (
	CLASS_EXCEPTION,
	CLASS_PM_FUNDING,
	CLASS_PM_SETTLEMENT,
	CONFIDENCE_CONFIRMED,
	CONFIDENCE_SUSPECTED,
	get_historical_manual_exception_report_data,
)
from erpnext_extensions.petty_management.services.holder_service import get_holder_balances


class TestPmHistoricalManualExceptionReport(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		cls.employee = "HR-EMP-0023"
		cls.holder = frappe.db.get_value(
			"PM Holder", {"employee": cls.employee}, ["name", "company"], as_dict=True
		)
		if not cls.holder:
			raise unittest.SkipTest("HR-EMP-0023 holder is not on this site.")

	def setUp(self):
		frappe.set_user("Administrator")

	def test_unlinked_payment_entry_is_confirmed_exception_not_funding(self):
		_cols, data = get_historical_manual_exception_report_data(
			{"employee": self.employee, "view": "Exception Documents", "voucher_type": "Payment Entry"}
		)
		row = next((r for r in data if r.get("document_no") == "ACC-PAY-2026-00495"), None)
		self.assertIsNotNone(row, "Unlinked PE ACC-PAY-2026-00495 must appear as an exception")
		self.assertTrue(str(row["classification"]).startswith(CLASS_EXCEPTION))
		self.assertNotEqual(row["classification"], CLASS_PM_FUNDING)
		self.assertFalse(row.get("pm_request"))
		self.assertIn("outside the PM Request", row.get("exception_reason") or "")
		self.assertAlmostEqual(flt(row.get("amount")), 960729261, places=2)

	def test_unlinked_journal_entries_are_exceptions_not_settlements(self):
		_cols, data = get_historical_manual_exception_report_data(
			{"employee": self.employee, "view": "Exception Documents", "voucher_type": "Journal Entry"}
		)
		exceptions = [r for r in data if str(r.get("classification")).startswith(CLASS_EXCEPTION)]
		self.assertGreaterEqual(len(exceptions), 69)
		for row in exceptions:
			self.assertNotEqual(row["classification"], CLASS_PM_SETTLEMENT)
			self.assertIn("not treated as a PM settlement", row.get("exception_reason") or "")

	def test_linked_settlement_je_is_not_listed_as_exception(self):
		je = frappe.db.sql(
			"""
			select cl.journal_entry
			from `tabPM Clearance` cl
			inner join `tabJournal Entry` je on je.name = cl.journal_entry and je.docstatus = 1
			where cl.employee = %s
				and cl.docstatus = 1
				and ifnull(cl.status, '') not in ('Cancelled', 'Rejected')
				and ifnull(cl.journal_entry, '') != ''
			limit 1
			""",
			self.employee,
		)
		if not je:
			self.skipTest("No submitted PM settlement JE for HR-EMP-0023")
		je_name = je[0][0]
		_cols, data = get_historical_manual_exception_report_data(
			{"employee": self.employee, "view": "Exception Documents"}
		)
		listed = [r for r in data if r.get("document_no") == je_name]
		self.assertEqual(listed, [])

		_cols, included = get_historical_manual_exception_report_data(
			{
				"employee": self.employee,
				"view": "Exception Documents",
				"include_confirmed_pm": 1,
				"voucher_type": "Journal Entry",
			}
		)
		row = next((r for r in included if r.get("document_no") == je_name), None)
		self.assertIsNotNone(row)
		self.assertEqual(row["classification"], CLASS_PM_SETTLEMENT)
		self.assertTrue(row.get("pm_clearance"))

	def test_amount_match_is_suspected_not_confirmed(self):
		_cols, data = get_historical_manual_exception_report_data(
			{"employee": self.employee, "view": "Exception Documents"}
		)
		suspected = [
			r
			for r in data
			if r.get("invoice_relationship_confidence") == CONFIDENCE_SUSPECTED
		]
		for row in suspected:
			self.assertNotEqual(row.get("invoice_relationship_confidence"), CONFIDENCE_CONFIRMED)
			self.assertFalse(row.get("related_purchase_invoice"))
			note = (row.get("suspected_relationship_note") or "").lower()
			self.assertTrue("not proof" in note or "suspected" in note)

	def test_reconciliation_summary_matches_holder_balances(self):
		balances = get_holder_balances(self.holder.name)
		_cols, data = get_historical_manual_exception_report_data(
			{"employee": self.employee, "view": "Reconciliation Summary"}
		)
		row = next((r for r in data if r.get("holder") == self.holder.name), None)
		self.assertIsNotNone(row)
		self.assertAlmostEqual(flt(row["pm_funding"]), flt(balances.total_paid_amount), places=2)
		self.assertAlmostEqual(flt(row["pm_settlements"]), flt(balances.settled_amount), places=2)
		self.assertAlmostEqual(flt(row["current_gl_balance"]), flt(balances.account_gl_balance), places=2)
		self.assertAlmostEqual(
			flt(row["pm_operational_available"]), flt(balances.available_amount), places=2
		)
		self.assertAlmostEqual(
			flt(row["reconciliation_difference"]), flt(balances.reconciliation_difference), places=2
		)
		self.assertGreater(flt(row["external_manual_credits"]), 0)

	def test_report_does_not_change_historical_documents_or_balances(self):
		before_pe = frappe.db.get_value(
			"Payment Entry",
			"ACC-PAY-2026-00495",
			["docstatus", "custom_pm_request", "paid_amount", "modified"],
			as_dict=True,
		)
		before_bal = get_holder_balances(self.holder.name)
		before_je_count = frappe.db.count("Journal Entry")
		before_gl = frappe.db.sql("select count(*), coalesce(sum(debit),0), coalesce(sum(credit),0) from `tabGL Entry`")[0]
		get_historical_manual_exception_report_data({"employee": self.employee, "view": "Combined"})
		after_pe = frappe.db.get_value(
			"Payment Entry",
			"ACC-PAY-2026-00495",
			["docstatus", "custom_pm_request", "paid_amount", "modified"],
			as_dict=True,
		)
		after_bal = get_holder_balances(self.holder.name)
		self.assertEqual(before_pe, after_pe)
		self.assertEqual(before_je_count, frappe.db.count("Journal Entry"))
		after_gl = frappe.db.sql("select count(*), coalesce(sum(debit),0), coalesce(sum(credit),0) from `tabGL Entry`")[0]
		self.assertEqual(before_gl, after_gl)
		self.assertAlmostEqual(before_bal.available_amount, after_bal.available_amount, places=2)
		self.assertAlmostEqual(before_bal.account_gl_balance, after_bal.account_gl_balance, places=2)
		self.assertAlmostEqual(before_bal.total_paid_amount, after_bal.total_paid_amount, places=2)
		self.assertAlmostEqual(before_bal.settled_amount, after_bal.settled_amount, places=2)

	def test_pm_user_cannot_run_exception_report(self):
		user = "pm_list_desk_v413@example.com"
		if not frappe.db.exists("User", user):
			self.skipTest("Restricted Desk user is not on this site")
		frappe.set_user(user)
		with self.assertRaises(frappe.PermissionError):
			get_historical_manual_exception_report_data(
				{"employee": self.employee, "view": "Reconciliation Summary"}
			)
