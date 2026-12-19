# Copyright (c) 2026, ERPNext Extensions contributors
"""v5.8.25 release gates: PI uniqueness, outstanding, cancel workflow, isolation."""

from __future__ import annotations

import threading
import unittest

import frappe
from frappe.utils import flt, today
from frappe.utils.password import update_password

from erpnext_extensions.petty_management.permissions import _user_employee
from erpnext_extensions.petty_management.services.purchase_invoice_readiness import (
	get_pi_allocatable_amount,
	get_purchase_invoice_readiness,
	validate_purchase_invoices_for_settlement,
)
from erpnext_extensions.petty_management.services.holder_service import get_holder_context
from erpnext_extensions.petty_management.services.report_service import get_pm_balance_report_data
from erpnext_extensions.petty_management.tests import test_pm_clearance as tpm


def _ensure_role(role: str) -> None:
	if not frappe.db.exists("Role", role):
		frappe.get_doc({"doctype": "Role", "role_name": role}).insert(ignore_permissions=True)


def _make_user(email: str, roles: list[str], password: str = "pm_rel_test_1") -> str:
	for role in roles:
		_ensure_role(role)
	if not frappe.db.exists("User", email):
		u = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0][:30],
				"send_welcome_email": 0,
				"user_type": "System User",
			}
		)
		u.insert(ignore_permissions=True)
	update_password(email, password)
	user = frappe.get_doc("User", email)
	user.roles = []
	for role in roles:
		user.append("roles", {"role": role})
	user.save(ignore_permissions=True)
	return email


def _submitted_pi(amount: float):
	pi = tpm._make_pi_outstanding(amount)
	pi.insert(ignore_permissions=True)
	pi.submit()
	return pi


def _draft_clearance(employee: str, req: str, pi_name: str, amount: float):
	cl = frappe.new_doc("PM Clearance")
	cl.company = tpm.COMPANY
	cl.employee = employee
	cl.transaction_date = today()
	tpm._append_pm_clearance_detail_row(
		cl,
		{
			"settlement_type": "Purchase Invoice",
			"purchase_invoice": pi_name,
			"allocated_amount": amount,
		},
	)
	cl.append(
		"request_allocations",
		{
			"funding_source_type": "PM Request",
			"pm_request": req,
			"allocated_amount": amount,
		},
	)
	return cl


class TestPmReleaseReadinessV5825(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		tpm._ensure_company_context()
		if not tpm.COMPANY:
			raise unittest.SkipTest("No Company on site")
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

	def _holder_funded(self, amount: float):
		emp = tpm._make_employee()
		self._track("Employee", emp)
		holder = tpm._make_holder(emp)
		self._track("PM Holder", holder)
		req, pe = tpm._fund_pm_request(emp, amount)
		self._track("PM Request", req)
		self._track("Payment Entry", pe)
		return emp, holder, req

	def test_second_clearance_cannot_allocate_same_pi_outstanding(self):
		emp, _holder, req = self._holder_funded(2000)
		pi = _submitted_pi(1000)
		self._track("Purchase Invoice", pi.name)
		cl1 = _draft_clearance(emp, req, pi.name, 1000)
		cl1.insert(ignore_permissions=True)
		self._track("PM Clearance", cl1.name)
		cl2 = _draft_clearance(emp, req, pi.name, 1000)
		with self.assertRaises(Exception) as ctx:
			cl2.insert(ignore_permissions=True)
		msg = str(ctx.exception).lower()
		self.assertTrue(
			"reserved" in msg or "outstanding" in msg or "allocatable" in msg,
			msg,
		)

	def test_partial_pi_allocation_across_clearances_allowed(self):
		emp, _holder, req = self._holder_funded(2000)
		pi = _submitted_pi(1000)
		self._track("Purchase Invoice", pi.name)
		cl1 = _draft_clearance(emp, req, pi.name, 400)
		cl1.insert(ignore_permissions=True)
		self._track("PM Clearance", cl1.name)
		cl2 = _draft_clearance(emp, req, pi.name, 600)
		cl2.insert(ignore_permissions=True)
		self._track("PM Clearance", cl2.name)
		self.assertEqual(flt(get_pi_allocatable_amount(pi.as_dict())), 0.0)

	def test_supplier_paid_pi_cannot_be_allocated(self):
		emp, _holder, req = self._holder_funded(2000)
		pi = _submitted_pi(500)
		self._track("Purchase Invoice", pi.name)
		frappe.db.set_value("Purchase Invoice", pi.name, "outstanding_amount", 0, update_modified=False)
		cl = _draft_clearance(emp, req, pi.name, 500)
		with self.assertRaises(Exception):
			cl.insert(ignore_permissions=True)

	def test_settlement_readiness_revalidates_live_outstanding(self):
		emp, _holder, req = self._holder_funded(2000)
		pi = _submitted_pi(800)
		self._track("Purchase Invoice", pi.name)
		cl = _draft_clearance(emp, req, pi.name, 800)
		cl.insert(ignore_permissions=True)
		self._track("PM Clearance", cl.name)
		frappe.db.set_value("Purchase Invoice", pi.name, "outstanding_amount", 0, update_modified=False)
		ready = get_purchase_invoice_readiness(cl.name)
		self.assertFalse(ready["ready"])
		with self.assertRaises(Exception):
			validate_purchase_invoices_for_settlement(frappe.get_doc("PM Clearance", cl.name))

	def test_cancel_sets_workflow_and_releases_reservation(self):
		emp, _holder, req = self._holder_funded(2000)
		pi = _submitted_pi(300)
		self._track("Purchase Invoice", pi.name)
		cl = _draft_clearance(emp, req, pi.name, 300)
		cl.insert(ignore_permissions=True)
		self._track("PM Clearance", cl.name)
		cl.submit()
		cl.reload()
		cl.cancel()
		row = frappe.db.get_value(
			"PM Clearance",
			cl.name,
			["docstatus", "status", "workflow_state"],
			as_dict=True,
		)
		self.assertEqual(int(row.docstatus), 2)
		self.assertEqual(row.status, "Cancelled")
		title = (
			frappe.db.get_value("Workflow State", row.workflow_state, "workflow_state_name")
			or row.workflow_state
			or ""
		)
		self.assertEqual(title, "Cancelled")
		from erpnext_extensions.petty_management.services.clearance_reservation import (
			clearance_reserves_pm_request_balance,
		)

		self.assertFalse(clearance_reserves_pm_request_balance(row))
		self.assertGreater(get_pi_allocatable_amount(frappe.get_doc("Purchase Invoice", pi.name)), 0)

	def test_pm_user_cannot_see_other_holder_or_report_rows(self):
		emp_a, holder_a, _req_a = self._holder_funded(1000)
		emp_b, holder_b, _req_b = self._holder_funded(1000)
		email = "pm_rel_user_iso@example.com"
		_make_user(email, ["Petty Management User", "Employee", "Desk User"])
		frappe.db.set_value("Employee", emp_a, "user_id", email, update_modified=False)
		self.assertEqual(_user_employee(email), emp_a)

		frappe.set_user(email)
		try:
			listed = frappe.get_list("PM Holder", fields=["name", "employee"], limit_page_length=100)
			names = {r.name for r in listed}
			self.assertIn(holder_a, names)
			self.assertNotIn(holder_b, names)
			_cols, data = get_pm_balance_report_data({})
			holders = {r.get("holder") for r in data}
			self.assertIn(holder_a, holders)
			self.assertNotIn(holder_b, holders)
			self.assertFalse(frappe.has_permission("PM Holder", "read", doc=holder_b))
			with self.assertRaises(frappe.PermissionError):
				get_holder_context(emp_b, tpm.COMPANY)
			own = get_holder_context(emp_a, tpm.COMPANY)
			self.assertEqual(own.get("name"), holder_a)
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value("Employee", emp_a, "user_id", None, update_modified=False)

	def test_concurrent_same_pi_only_one_full_allocation(self):
		emp, _holder, req = self._holder_funded(3000)
		pi = _submitted_pi(1000)
		self._track("Purchase Invoice", pi.name)
		frappe.db.commit()
		site = frappe.local.site
		results: list[dict] = []
		barrier = threading.Barrier(2, timeout=30)

		def worker(label: str):
			import frappe as _frappe

			_frappe.init(site=site)
			_frappe.connect()
			_frappe.set_user("Administrator")
			err = None
			name = None
			ok = False
			try:
				barrier.wait()
				_frappe.db.begin()
				cl = _draft_clearance(emp, req, pi.name, 1000)
				cl.insert(ignore_permissions=True)
				_frappe.db.commit()
				name = cl.name
				ok = True
			except Exception as e:
				_frappe.db.rollback()
				err = str(e)[:300]
			results.append({"label": label, "ok": ok, "name": name, "err": err})
			_frappe.destroy()

		t1 = threading.Thread(target=worker, args=("A",))
		t2 = threading.Thread(target=worker, args=("B",))
		t1.start()
		t2.start()
		t1.join(60)
		t2.join(60)
		frappe.connect()
		frappe.set_user("Administrator")
		success = [r for r in results if r["ok"]]
		self.assertEqual(len(success), 1, results)
		for r in success:
			self._track("PM Clearance", r["name"])
		self.assertEqual(len(results), 2, results)

	def test_pi_delete_blocked_while_clearance_references_name(self):
		emp, _holder, req = self._holder_funded(2000)
		pi = _submitted_pi(1000)
		self._track("Purchase Invoice", pi.name)
		cl = _draft_clearance(emp, req, pi.name, 1000)
		cl.insert(ignore_permissions=True)
		self._track("PM Clearance", cl.name)
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Purchase Invoice", pi.name, force=1)
		self.assertTrue(frappe.db.exists("Purchase Invoice", pi.name))
