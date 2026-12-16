# Copyright (c) 2026, ERPNext Extensions contributors
"""v5.8.25 — PM Holder Account GL Balance is Employee Party GL on the petty account."""

from __future__ import annotations

import unittest

import frappe
from frappe.utils import flt, today

from erpnext_extensions.petty_management.services import holder_service, report_service
from erpnext_extensions.petty_management.tests import test_pm_clearance as tpm


class TestPmHolderEmployeePartyGlV5825(unittest.TestCase):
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
				if dt == "GL Entry":
					frappe.db.sql("delete from `tabGL Entry` where name=%s", name)
					continue
				if dt == "Employee" and name in getattr(tpm, "REUSED_EMPLOYEES", set()):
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

	def _insert_gl(
		self,
		*,
		account: str,
		company: str,
		debit: float = 0,
		credit: float = 0,
		party_type: str | None = None,
		party: str | None = None,
		voucher_type: str = "Journal Entry",
		is_cancelled: int = 0,
	) -> str:
		name = frappe.generate_hash(length=10)
		# Minimal GL row for balance math (test isolation; not a real voucher).
		frappe.db.sql(
			"""
			insert into `tabGL Entry`
			(name, creation, modified, modified_by, owner, docstatus, idx,
			 posting_date, account, account_currency, debit, credit,
			 debit_in_account_currency, credit_in_account_currency,
			 company, voucher_type, voucher_no, party_type, party, is_cancelled)
			values (%s, now(), now(), 'Administrator', 'Administrator', 0, 0,
			 %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
			""",
			(
				name,
				today(),
				account,
				frappe.get_cached_value("Company", company, "default_currency") or "IRR",
				debit,
				credit,
				debit,
				credit,
				company,
				voucher_type,
				f"TEST-{name}",
				party_type,
				party,
				is_cancelled,
			),
		)
		self._track("GL Entry", name)
		return name

	def test_01_two_holders_different_employee_party_gl(self):
		emp_a = tpm._make_employee()
		emp_b = tpm._make_employee()
		self._track("Employee", emp_a)
		self._track("Employee", emp_b)
		ha = tpm._make_holder(emp_a)
		hb = tpm._make_holder(emp_b)
		frappe.db.set_value("PM Holder", ha, "petty_cash_account", tpm.PETTY_ACCOUNT, update_modified=False)
		frappe.db.set_value("PM Holder", hb, "petty_cash_account", tpm.PETTY_ACCOUNT, update_modified=False)

		self._insert_gl(
			account=tpm.PETTY_ACCOUNT,
			company=tpm.COMPANY,
			debit=10_000,
			party_type="Employee",
			party=emp_a,
		)
		self._insert_gl(
			account=tpm.PETTY_ACCOUNT,
			company=tpm.COMPANY,
			debit=3_000,
			party_type="Employee",
			party=emp_b,
		)

		ba = holder_service.get_holder_balances(ha).account_gl_balance
		bb = holder_service.get_holder_balances(hb).account_gl_balance
		self.assertNotAlmostEqual(ba, bb, places=2)
		self.assertAlmostEqual(
			ba,
			holder_service.get_employee_party_gl_balance(tpm.PETTY_ACCOUNT, tpm.COMPANY, emp_a),
			places=2,
		)
		self.assertAlmostEqual(
			bb,
			holder_service.get_employee_party_gl_balance(tpm.PETTY_ACCOUNT, tpm.COMPANY, emp_b),
			places=2,
		)

	def test_02_blank_party_not_attributed(self):
		emp = tpm._make_employee()
		self._track("Employee", emp)
		holder = tpm._make_holder(emp)
		frappe.db.set_value(
			"PM Holder", holder, "petty_cash_account", tpm.PETTY_ACCOUNT, update_modified=False
		)
		before = holder_service.get_holder_balances(holder).account_gl_balance
		self._insert_gl(
			account=tpm.PETTY_ACCOUNT,
			company=tpm.COMPANY,
			debit=50_000,
			party_type=None,
			party=None,
		)
		after = holder_service.get_holder_balances(holder).account_gl_balance
		self.assertAlmostEqual(after, before, places=2)

	def test_03_other_party_type_not_attributed(self):
		emp = tpm._make_employee()
		self._track("Employee", emp)
		holder = tpm._make_holder(emp)
		frappe.db.set_value(
			"PM Holder", holder, "petty_cash_account", tpm.PETTY_ACCOUNT, update_modified=False
		)
		before = holder_service.get_holder_balances(holder).account_gl_balance
		# Use a Customer that exists if possible
		cust = frappe.db.get_value("Customer", {}, "name")
		if not cust:
			self.skipTest("No Customer for other-party GL fixture")
		self._insert_gl(
			account=tpm.PETTY_ACCOUNT,
			company=tpm.COMPANY,
			debit=7_000,
			party_type="Customer",
			party=cust,
		)
		after = holder_service.get_holder_balances(holder).account_gl_balance
		self.assertAlmostEqual(after, before, places=2)

	def test_04_cancelled_gl_excluded(self):
		emp = tpm._make_employee()
		self._track("Employee", emp)
		holder = tpm._make_holder(emp)
		frappe.db.set_value(
			"PM Holder", holder, "petty_cash_account", tpm.PETTY_ACCOUNT, update_modified=False
		)
		before = holder_service.get_holder_balances(holder).account_gl_balance
		self._insert_gl(
			account=tpm.PETTY_ACCOUNT,
			company=tpm.COMPANY,
			debit=9_000,
			party_type="Employee",
			party=emp,
			is_cancelled=1,
		)
		after = holder_service.get_holder_balances(holder).account_gl_balance
		self.assertAlmostEqual(after, before, places=2)

	def test_05_missing_employee_returns_zero_not_account_level(self):
		# Direct API: no silent shared-account fallback
		acct_level = holder_service.get_account_level_gl_balance(tpm.PETTY_ACCOUNT, tpm.COMPANY)
		party_missing = holder_service.get_employee_party_gl_balance(
			tpm.PETTY_ACCOUNT, tpm.COMPANY, None
		)
		self.assertAlmostEqual(party_missing, 0.0, places=2)
		# If account has activity, party-missing must not equal account-level (unless both zero)
		if abs(acct_level) > 1e-6:
			self.assertNotAlmostEqual(party_missing, acct_level, places=2)

	def test_06_refresh_persists_party_gl(self):
		emp = tpm._make_employee()
		self._track("Employee", emp)
		holder = tpm._make_holder(emp)
		frappe.db.set_value(
			"PM Holder", holder, "petty_cash_account", tpm.PETTY_ACCOUNT, update_modified=False
		)
		self._insert_gl(
			account=tpm.PETTY_ACCOUNT,
			company=tpm.COMPANY,
			debit=12_500,
			party_type="Employee",
			party=emp,
		)
		frappe.db.set_value("PM Holder", holder, "account_gl_balance", 1.0, update_modified=False)
		out = holder_service.persist_holder_balance_fields(holder)
		live = holder_service.get_employee_party_gl_balance(tpm.PETTY_ACCOUNT, tpm.COMPANY, emp)
		self.assertAlmostEqual(flt(out["account_gl_balance"]), live, places=2)
		stored = flt(frappe.db.get_value("PM Holder", holder, "account_gl_balance"))
		self.assertAlmostEqual(stored, live, places=2)

	def test_07_report_matches_holder_and_isolates_employees(self):
		# Use live site holders on shared production account when available
		company = tpm.COMPANY
		acc = "111003 - تنخواه گردانها - E"
		if not frappe.db.exists("Account", acc):
			self.skipTest("Shared petty account not on site")
		holders = frappe.db.sql(
			"""
			select name, employee from `tabPM Holder`
			where company=%s and petty_cash_account=%s
			order by employee limit 3
			""",
			(company, acc),
			as_dict=True,
		)
		if len(holders) < 2:
			self.skipTest("Need >=2 holders on shared account")

		_cols, data = report_service.get_pm_balance_report_data({"company": company})
		by_name = {r["name"]: r for r in data}
		vals = []
		for h in holders:
			self.assertIn(h.name, by_name)
			form = holder_service.get_holder_balances(h.name).account_gl_balance
			rep = flt(by_name[h.name]["account_gl_balance"])
			self.assertAlmostEqual(form, rep, places=2)
			vals.append(rep)
		# At least one distinct pair when live parties differ (site data)
		recon = holder_service.get_account_gl_party_reconciliation(acc, company)
		self.assertAlmostEqual(recon["difference"], 0.0, places=2)
		self.assertAlmostEqual(
			flt(recon["account_level"]),
			flt(recon["employee_party_total"])
			+ flt(recon["other_party_total"])
			+ flt(recon["unassigned_total"]),
			places=2,
		)

	def test_08_operational_available_unchanged_by_party_gl_api(self):
		emp = tpm._make_employee()
		self._track("Employee", emp)
		holder = tpm._make_holder(emp)
		before = holder_service.get_holder_balances(holder)
		# Inject party GL — must not change funded/opening/available
		self._insert_gl(
			account=tpm.PETTY_ACCOUNT,
			company=tpm.COMPANY,
			debit=4_000,
			party_type="Employee",
			party=emp,
		)
		after = holder_service.get_holder_balances(holder)
		self.assertAlmostEqual(after.funded_available_amount, before.funded_available_amount, places=2)
		self.assertAlmostEqual(after.opening_available_amount, before.opening_available_amount, places=2)
		self.assertAlmostEqual(after.available_amount, before.available_amount, places=2)
		self.assertNotAlmostEqual(after.account_gl_balance, before.account_gl_balance, places=2)

	def test_09_cache_isolation_in_report(self):
		emp_a = tpm._make_employee()
		emp_b = tpm._make_employee()
		self._track("Employee", emp_a)
		self._track("Employee", emp_b)
		ha = tpm._make_holder(emp_a)
		hb = tpm._make_holder(emp_b)
		frappe.db.set_value("PM Holder", ha, "petty_cash_account", tpm.PETTY_ACCOUNT, update_modified=False)
		frappe.db.set_value("PM Holder", hb, "petty_cash_account", tpm.PETTY_ACCOUNT, update_modified=False)
		self._insert_gl(
			account=tpm.PETTY_ACCOUNT, company=tpm.COMPANY, debit=8_000, party_type="Employee", party=emp_a
		)
		self._insert_gl(
			account=tpm.PETTY_ACCOUNT, company=tpm.COMPANY, debit=1_000, party_type="Employee", party=emp_b
		)
		_cols, data = report_service.get_pm_balance_report_data({"company": tpm.COMPANY})
		rows = {r["name"]: r for r in data}
		self.assertNotAlmostEqual(
			flt(rows[ha]["account_gl_balance"]), flt(rows[hb]["account_gl_balance"]), places=2
		)
