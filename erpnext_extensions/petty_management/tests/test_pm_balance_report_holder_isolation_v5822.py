# Copyright (c) 2026, ERPNext Extensions contributors
"""v5.8.22 — PM Balance Report: holder isolation + shared Account GL semantics."""

from __future__ import annotations

import unittest

import frappe
from frappe.utils import flt, today

from erpnext_extensions.petty_management.services import holder_service, report_service
from erpnext_extensions.petty_management.tests import test_pm_clearance as tpm
from erpnext_extensions.petty_management.tests.test_pm_request_multi_pe import (
	_close_pm_request,
	_create_funding_pe,
	_new_submitted_request,
	_sync_funding_fields,
)


class TestPmBalanceReportHolderIsolationV5822(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		tpm._ensure_company_context()
		if not tpm.COMPANY:
			raise unittest.SkipTest("No Company on site.")
		tpm._ensure_petty_account()

	def setUp(self):
		frappe.set_user("Administrator")
		self._cleanup: list[tuple[str, str]] = []

	def tearDown(self):
		frappe.set_user("Administrator")
		for dt, name in reversed(self._cleanup):
			try:
				if dt == "Employee" and name in tpm.REUSED_EMPLOYEES:
					continue
				if dt == "PM Holder":
					emp = frappe.db.get_value("PM Holder", name, "employee")
					if emp and emp in tpm.REUSED_EMPLOYEES:
						continue
				if not frappe.db.exists(dt, name):
					continue
				doc = frappe.get_doc(dt, name)
				if getattr(doc, "docstatus", 0) == 1:
					doc.cancel()
				frappe.delete_doc(dt, name, force=True, ignore_permissions=True)
			except Exception:
				pass
		frappe.db.commit()

	def _track(self, dt, name):
		self._cleanup.append((dt, name))

	def _two_holders_shared_account(self):
		emp_a = tpm._make_employee()
		emp_b = tpm._make_employee()
		self._track("Employee", emp_a)
		self._track("Employee", emp_b)
		ha = tpm._make_holder(emp_a)
		hb = tpm._make_holder(emp_b)
		# Force same petty account
		frappe.db.set_value("PM Holder", ha, "petty_cash_account", tpm.PETTY_ACCOUNT, update_modified=False)
		frappe.db.set_value("PM Holder", hb, "petty_cash_account", tpm.PETTY_ACCOUNT, update_modified=False)
		return emp_a, emp_b, ha, hb

	def test_shared_account_still_flags_holders_on_account(self):
		"""v5.8.25: GL is party-based; Holders on Account remains informational."""
		emp_a, emp_b, ha, hb = self._two_holders_shared_account()
		ba = holder_service.get_holder_balances(ha)
		bb = holder_service.get_holder_balances(hb)
		self.assertGreaterEqual(ba.holders_sharing_account, 2)
		self.assertTrue(ba.account_is_shared)
		# New employees typically have zero Employee Party GL independently.
		self.assertAlmostEqual(ba.account_gl_balance, bb.account_gl_balance, places=2)

		_cols, data = report_service.get_pm_balance_report_data({"company": tpm.COMPANY})
		rows = {r["name"]: r for r in data if r.get("name") in (ha, hb)}
		self.assertIn(ha, rows)
		self.assertIn(hb, rows)
		self.assertGreaterEqual(cint_safe(rows[ha]["holders_sharing_account"]), 2)
		labels = [c["label"] for c in _cols]
		self.assertTrue(any("Employee Party GL Outstanding" in (lbl or "") for lbl in labels))
		self.assertFalse(any("Account-Level" in (lbl or "") for lbl in labels))

	def test_funding_a_does_not_change_b_operational(self):
		emp_a, emp_b, ha, hb = self._two_holders_shared_account()
		before_b = holder_service.get_holder_balances(hb).available_amount

		req = _new_submitted_request(emp_a, 25_000)
		self._track("PM Request", req)
		pe = _create_funding_pe(req, 25_000)
		self._track("Payment Entry", pe)
		_sync_funding_fields(req)

		after_a = holder_service.get_holder_balances(ha).funded_available_amount
		after_b = holder_service.get_holder_balances(hb).available_amount
		self.assertGreaterEqual(after_a, 25_000 - 1e-3)
		self.assertAlmostEqual(after_b, before_b, places=2)

	def test_clearance_reservation_a_does_not_reduce_b(self):
		from erpnext_extensions.petty_management.tests.pm_cancel_qa_fixtures import (
			prepare_pi_for_clearance_fixture,
		)

		emp_a, emp_b, ha, hb = self._two_holders_shared_account()
		req = _new_submitted_request(emp_a, 40_000)
		self._track("PM Request", req)
		pe = _create_funding_pe(req, 40_000)
		self._track("Payment Entry", pe)
		_sync_funding_fields(req)
		_close_pm_request(req, close_reason="Partial Approval")
		_sync_funding_fields(req)

		before_b = holder_service.get_holder_balances(hb).available_amount
		pi = tpm._make_pi_outstanding(15_000)
		prepare_pi_for_clearance_fixture(pi)
		self._track("Purchase Invoice", pi.name)

		cl = frappe.new_doc("PM Clearance")
		cl.company = tpm.COMPANY
		cl.employee = emp_a
		cl.transaction_date = today()
		tpm._append_pm_clearance_detail_row(
			cl,
			{
				"settlement_type": "Purchase Invoice",
				"purchase_invoice": pi.name,
				"allocated_amount": 15_000,
				"outstanding_amount": 15_000,
			},
		)
		cl.append("request_allocations", {"pm_request": req, "allocated_amount": 15_000})
		cl.insert()
		self._track("PM Clearance", cl.name)

		after_a = holder_service.get_holder_balances(ha).funded_available_amount
		after_b = holder_service.get_holder_balances(hb).available_amount
		self.assertLessEqual(after_a, 40_000 - 15_000 + 1e-3)
		self.assertAlmostEqual(after_b, before_b, places=2)

	def test_refresh_persist_updates_stale_fields(self):
		emp = tpm._make_employee()
		self._track("Employee", emp)
		holder = tpm._make_holder(emp)
		# Stale stored snapshot
		frappe.db.set_value(
			"PM Holder",
			holder,
			{
				"account_gl_balance": 1.0,
				"current_balance": 2.0,
				"pending_clearance_amount": 3.0,
				"consumed_amount": 4.0,
			},
			update_modified=False,
		)
		out = holder_service.persist_holder_balance_fields(holder)
		live = holder_service.get_holder_balances(holder)
		self.assertAlmostEqual(flt(out["account_gl_balance"]), live.account_gl_balance, places=2)
		self.assertAlmostEqual(flt(out["current_balance"]), live.available_amount, places=2)
		stored = frappe.db.get_value(
			"PM Holder",
			holder,
			["account_gl_balance", "current_balance", "pending_clearance_amount", "consumed_amount"],
			as_dict=True,
		)
		self.assertAlmostEqual(flt(stored.account_gl_balance), live.account_gl_balance, places=2)
		self.assertAlmostEqual(flt(stored.current_balance), live.available_amount, places=2)


def cint_safe(v) -> int:
	try:
		return int(v or 0)
	except Exception:
		return 0
