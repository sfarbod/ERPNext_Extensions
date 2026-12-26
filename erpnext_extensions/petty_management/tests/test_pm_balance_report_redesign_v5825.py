# Copyright (c) 2026, ERPNext Extensions contributors
"""v5.8.25 — PM Balance Report column redesign + eligibility matrix unit checks."""

from __future__ import annotations

import unittest

import frappe
from frappe.utils import flt

from erpnext_extensions.petty_management.services.allocation_service import (
	evaluate_clearance_eligibility_matrix,
)
from erpnext_extensions.petty_management.services import holder_service, report_service


class TestClearanceEligibilityMatrixV5825(unittest.TestCase):
	def test_matrix_closed_paid(self):
		ok, _ = evaluate_clearance_eligibility_matrix(
			payment_status="Paid", status="Closed", is_closed=1
		)
		self.assertTrue(ok)

	def test_matrix_closed_partial(self):
		ok, _ = evaluate_clearance_eligibility_matrix(
			payment_status="Partially Paid", status="Closed", is_closed=1
		)
		self.assertTrue(ok)

	def test_matrix_open_paid(self):
		ok, _ = evaluate_clearance_eligibility_matrix(
			payment_status="Paid", status="Paid", is_closed=0
		)
		self.assertTrue(ok)

	def test_matrix_open_partial_blocked(self):
		for status in ("Partially Paid", "Waiting for Payment", "Paid", "Draft"):
			ok, reason = evaluate_clearance_eligibility_matrix(
				payment_status="Partially Paid", status=status, is_closed=0
			)
			self.assertFalse(ok, status)
			self.assertTrue(reason)

	def test_matrix_unpaid_blocked(self):
		for status in ("Closed", "Paid", "Waiting for Payment"):
			ok, _ = evaluate_clearance_eligibility_matrix(
				payment_status="Not Paid", status=status, is_closed=0
			)
			self.assertFalse(ok)

	def test_matrix_rejected_cancelled_blocked(self):
		ok, _ = evaluate_clearance_eligibility_matrix(
			payment_status="Paid", status="Rejected", is_closed=0
		)
		self.assertFalse(ok)
		ok, _ = evaluate_clearance_eligibility_matrix(
			payment_status="Paid", status="Cancelled", is_closed=0
		)
		self.assertFalse(ok)
		ok, _ = evaluate_clearance_eligibility_matrix(
			payment_status="Paid", status="Paid", is_closed=0, docstatus=2
		)
		self.assertFalse(ok)


class TestPmBalanceReportRedesignV5825(unittest.TestCase):
	EXPECTED_FIELDNAMES = [
		"employee",
		"holder",
		"company",
		"total_requested_amount",
		"total_paid_amount",
		"total_unpaid_amount",
		"total_settled_amount",
		"pending_settlement_amount",
		"draft_reservation_amount",
		"active_unposted_reservation_amount",
		"opening_available_amount",
		"available_for_settlement",
		"opening_gl_balance",
		"gl_debit_turnover",
		"gl_credit_turnover",
		"employee_party_gl_outstanding",
		"reconciliation_difference",
		"maximum_advance_limit",
		"current_limit_utilization",
		"remaining_limit",
		"limit_excess",
		"petty_cash_account",
		"holders_sharing_account",
	]

	def test_column_order_left_to_right(self):
		columns, _ = report_service.get_pm_balance_report_data({})
		fieldnames = [c["fieldname"] for c in columns]
		self.assertEqual(fieldnames, self.EXPECTED_FIELDNAMES)

	def test_commitment_identity_and_gl_independent(self):
		holders = frappe.get_all(
			"PM Holder",
			filters={"is_blocked": 0},
			fields=["name", "employee", "company"],
			limit=5,
		)
		if not holders:
			self.skipTest("No PM Holder")
		for h in holders:
			b = holder_service.get_holder_balances(h.name)
			stats = holder_service.get_holder_request_commitment_stats(h.name)
			self.assertAlmostEqual(flt(b.total_requested_amount), flt(stats["total_requested"]), places=2)
			self.assertAlmostEqual(flt(b.total_unpaid_amount), flt(stats["total_unpaid"]), places=2)
			self.assertGreaterEqual(flt(b.total_unpaid_amount) + 1e-9, 0.0)
			# Over-funding on a request can make Paid + Unpaid > Requested; never Unpaid < 0.
			self.assertGreaterEqual(
				flt(stats["total_paid"]) + flt(stats["total_unpaid"]) + 1e-6,
				flt(stats["total_requested"]),
			)
			party_gl = holder_service.get_employee_party_gl_balance(
				frappe.db.get_value("PM Holder", h.name, "petty_cash_account"),
				h.company,
				h.employee,
			)
			self.assertAlmostEqual(flt(b.account_gl_balance), flt(party_gl), places=2)
			ops_proxy = flt(b.total_paid_amount) - flt(b.settled_amount)
			if abs(ops_proxy - flt(party_gl)) > 1.0:
				self.assertNotAlmostEqual(flt(party_gl), ops_proxy, places=0)

	def test_report_row_matches_holder_balances(self):
		row = frappe.db.sql(
			"""
			select name, employee, company from `tabPM Holder`
			where ifnull(is_blocked,0)=0 and ifnull(petty_cash_account,'')!=''
			limit 1
			""",
			as_dict=True,
		)
		if not row:
			self.skipTest("No PM Holder")
		h = row[0]
		b = holder_service.get_holder_balances(h.name)
		_, data = report_service.get_pm_balance_report_data(
			{"employee": h.employee, "company": h.company}
		)
		self.assertTrue(data)
		r = data[0]
		self.assertEqual(r["holder"], h.name)
		self.assertAlmostEqual(flt(r["total_paid_amount"]), flt(b.total_paid_amount), places=2)
		self.assertAlmostEqual(flt(r["total_funded_amount"]), flt(b.total_paid_amount), places=2)
		self.assertAlmostEqual(flt(r["total_settled_amount"]), flt(b.settled_amount), places=2)
		self.assertAlmostEqual(
			flt(r["pending_settlement_amount"]), flt(b.pending_clearance_amount), places=2
		)
		self.assertAlmostEqual(
			flt(r["draft_reservation_amount"]), flt(b.draft_reservation_amount), places=2
		)
		self.assertAlmostEqual(flt(r["reserved_amount"]), flt(b.funded_reserved_amount), places=2)
		self.assertAlmostEqual(
			flt(r["available_for_settlement"]), flt(b.available_amount), places=2
		)
		self.assertAlmostEqual(
			flt(r["employee_party_gl_outstanding"]), flt(b.account_gl_balance), places=2
		)
		self.assertAlmostEqual(flt(r["gl_debit_turnover"]), flt(b.gl_debit_turnover), places=2)
		self.assertAlmostEqual(flt(r["gl_credit_turnover"]), flt(b.gl_credit_turnover), places=2)
		self.assertAlmostEqual(flt(r["reconciliation_difference"]), flt(b.reconciliation_difference), places=2)
		self.assertAlmostEqual(
			flt(r["reconciliation_difference"]),
			flt(b.account_gl_balance) - flt(b.available_amount) - flt(b.pending_clearance_amount),
			places=2,
		)
		self.assertAlmostEqual(flt(r["current_limit_utilization"]), flt(b.available_amount), places=2)
		self.assertAlmostEqual(
			flt(r["active_unposted_reservation_amount"]),
			max(0.0, flt(b.funded_reserved_amount) - flt(b.settled_reservation_amount)),
			places=2,
		)
		self.assertAlmostEqual(flt(r["active_reservation_amount"]), flt(b.funded_reserved_amount), places=2)
		self.assertAlmostEqual(flt(r["total_settled_amount"]), flt(b.settled_amount), places=2)

	def test_settled_matches_party_gl_credits(self):
		row = frappe.db.sql(
			"""
			select name, employee, company, petty_cash_account from `tabPM Holder`
			where ifnull(is_blocked,0)=0 and ifnull(petty_cash_account,'')!=''
			limit 1
			""",
			as_dict=True,
		)
		if not row:
			self.skipTest("No PM Holder")
		h = row[0]
		b = holder_service.get_holder_balances(h.name)
		# Settled from service equals sum of party credits on linked submitted JEs
		from erpnext_extensions.petty_management.services.holder_service import get_holder_settled_amount
		live = get_holder_settled_amount(h.name)
		self.assertAlmostEqual(flt(b.settled_amount), flt(live), places=2)

	def test_version_unchanged(self):

		from erpnext_extensions import __version__

		self.assertEqual(__version__, "5.8.41")
