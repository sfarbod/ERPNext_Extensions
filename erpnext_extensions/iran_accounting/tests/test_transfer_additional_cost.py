# Copyright (c) 2026, ERPNext Extensions contributors
"""Stock transfers with Additional Costs: document -> SLE -> GL (ERPNext 16.64.1).

Every ledger assertion reads submitted Stock Ledger Entry and GL Entry rows.
"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe
from erpnext.accounts.utils import FiscalYearError, get_fiscal_year
from erpnext.stock.utils import get_valuation_method
from frappe.utils import add_days, flt, nowdate, random_string

from erpnext_extensions.iran_accounting.domain.stock_entry_ledger_contract import (
	collect_ledger_contract_failures,
	enforce_stock_entry_ledger_contract,
)
from erpnext_extensions.iran_accounting.domain.transfer_additional_cost import (
	outgoing_leg_additional_cost,
	transfer_has_additional_cost,
)
from erpnext_extensions.iran_accounting.e2e_bootstrap import (
	enable_perpetual_inventory,
	ensure_test_item,
	get_irr_company,
	get_warehouse,
	submit_material_receipt,
)
from erpnext_extensions.iran_accounting.stock_gl_consistency import assert_stock_entry_ledger_determinism


def _warehouse(company: str, account: str) -> str:
	wh = frappe.new_doc("Warehouse")
	wh.warehouse_name = f"IA-TAC-{random_string(8)}"
	wh.company = company
	wh.account = account
	wh.insert(ignore_permissions=True)
	return wh.name


def _account(company: str, sibling: str, account_type: str = "") -> str:
	acc = frappe.new_doc("Account")
	acc.account_name = f"IA-TAC-{random_string(8)}"
	acc.parent_account = frappe.db.get_value("Account", sibling, "parent_account")
	acc.company = company
	acc.account_type = account_type
	acc.insert(ignore_permissions=True)
	return acc.name


def _transfer(company: str, rows: list[dict], costs: list[tuple], purpose: str = "Material Transfer"):
	se = frappe.new_doc("Stock Entry")
	se.company = company
	se.stock_entry_type = purpose
	se.purpose = purpose
	se.set_stock_entry_type()
	for row in rows:
		se.append("items", row)
	for account, amount in costs:
		se.append(
			"additional_costs", {"expense_account": account, "description": "Freight", "amount": amount}
		)
	se.insert()
	se.submit()
	se.reload()
	return se


def _sle(se) -> dict[tuple, float]:
	"""{(row idx, "in"/"out"): stock_value_difference}"""
	idx = {row.name: row.idx for row in se.items}
	return {
		(idx[sle.voucher_detail_no], "in" if sle.actual_qty > 0 else "out"): flt(sle.stock_value_difference)
		for sle in frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_no": se.name, "is_cancelled": 0},
			fields=["voucher_detail_no", "actual_qty", "stock_value_difference"],
		)
	}


def _gl(se) -> list[tuple]:
	return sorted(
		(gl.account, flt(gl.debit), flt(gl.credit))
		for gl in frappe.get_all(
			"GL Entry",
			filters={"voucher_no": se.name, "is_cancelled": 0},
			fields=["account", "debit", "credit"],
		)
	)


def _repost(se):
	"""Run a Repost Item Valuation for the first row without committing."""
	from erpnext.stock.doctype.repost_item_valuation.repost_item_valuation import repost

	row = se.items[0]
	riv = frappe.new_doc("Repost Item Valuation")
	riv.update(
		{
			"based_on": "Item and Warehouse",
			"company": se.company,
			"item_code": row.item_code,
			"warehouse": row.s_warehouse,
			"posting_date": se.posting_date,
			"posting_time": "00:00:00",
			"allow_negative_stock": 1,
		}
	)
	riv.flags.dont_run_in_test = True
	with patch.object(frappe.db, "commit"):
		riv.insert()
		riv.submit()
		repost(riv)
	riv.reload()
	return riv


class TestIRRTransferAdditionalCost(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		from erpnext_extensions.iran_accounting.integration.bootstrap import apply

		apply()
		frappe.set_user("Administrator")
		cls.addClassCleanup(frappe.db.rollback)
		cls.addClassCleanup(setattr, frappe.flags, "iran_gate_defaults", frappe.flags.iran_gate_defaults)
		cls.company = get_irr_company("ESPAD")
		if not frappe.get_cached_value("Company", cls.company, "enable_perpetual_inventory"):
			enable_perpetual_inventory(cls.company)
		frappe.flags.iran_gate_defaults = True

		cls.stock_account = frappe.db.get_value(
			"Warehouse", get_warehouse(cls.company), "account"
		) or frappe.get_cached_value("Company", cls.company, "default_inventory_account")
		cls.other_stock_account = _account(cls.company, cls.stock_account, "Stock")
		cls.stock_adjustment = frappe.get_cached_value("Company", cls.company, "stock_adjustment_account")
		cls.freight = _account(cls.company, cls.stock_adjustment)
		cls.customs = _account(cls.company, cls.stock_adjustment)
		cls.source = _warehouse(cls.company, cls.stock_account)
		cls.same_account_target = _warehouse(cls.company, cls.stock_account)
		cls.other_account_target = _warehouse(cls.company, cls.other_stock_account)

	def setUp(self):
		frappe.db.savepoint("transfer_additional_cost")
		self.addCleanup(frappe.db.rollback, save_point="transfer_additional_cost")

	def _row(self, target: str, qty: float = 2, rate: float = 1000, **extra) -> dict:
		item = ensure_test_item(self.company, f"IA-TAC-{random_string(8)}")
		submit_material_receipt(self.company, item, qty=10, rate=rate, warehouse=self.source)
		return {"item_code": item, "qty": qty, "s_warehouse": self.source, "t_warehouse": target, **extra}

	def _same_account_with_cost(self):
		return _transfer(
			self.company,
			[self._row(self.same_account_target, qty=7, rate=500_000)],
			[(self.freight, 275_000)],
		)

	def _different_accounts_with_cost(self):
		return _transfer(
			self.company,
			[self._row(self.other_account_target, qty=8, rate=600_000)],
			[(self.freight, 325_000)],
		)

	def _post_extra(self, se, like: str, **values):
		"""Add one GL row copied from the voucher's row on account ``like``."""
		gl = frappe.get_doc("GL Entry", {"voucher_no": se.name, "account": like, "is_cancelled": 0})
		copy = frappe.copy_doc(gl)
		copy.docstatus = gl.docstatus
		copy.update(values)
		copy.db_insert()
		return copy

	def _assert_tampering_fails(self, se, cases: dict):
		for label, (tamper, text) in cases.items():
			with self.subTest(label):
				frappe.db.savepoint("tamper")
				try:
					tamper()
					self._assert_contract_fails(se, text)
				finally:
					frappe.db.rollback(save_point="tamper")

	def _assert_contract_passes(self, se):
		self.assertEqual(collect_ledger_contract_failures(se.name, self.company), [])
		out = assert_stock_entry_ledger_determinism(se.name, self.company)
		self.assertEqual(out["status"], "PASS", out["failures"])

	def _assert_contract_fails(self, se, text: str):
		failures = collect_ledger_contract_failures(se.name, self.company)
		self.assertTrue(any(text in failure for failure in failures), failures)
		self.assertEqual(assert_stock_entry_ledger_determinism(se.name, self.company)["status"], "FAIL")
		with self.assertRaises(frappe.ValidationError):
			enforce_stock_entry_ledger_contract(se.name, self.company)

	# A. No additional cost: zero-net transfer, as before.
	def test_without_additional_cost_stays_zero_net(self):
		se = _transfer(self.company, [self._row(self.same_account_target, qty=7, rate=500_000)], [])
		self.assertFalse(transfer_has_additional_cost(se))
		self.assertEqual(_sle(se), {(1, "out"): -3_500_000, (1, "in"): 3_500_000})
		self.assertEqual(_gl(se), [])
		self._assert_contract_passes(se)

		se = _transfer(self.company, [self._row(self.other_account_target)], [])
		self.assertEqual(_sle(se), {(1, "out"): -2000, (1, "in"): 2000})
		self.assertEqual(
			_gl(se), sorted([(self.other_stock_account, 2000, 0), (self.stock_account, 0, 2000)])
		)
		self._assert_contract_passes(se)

	# B + C. Same stock account: only the cost reaches the General Ledger.
	def test_same_stock_account_capitalizes_cost(self):
		se = self._same_account_with_cost()
		self.assertEqual(_sle(se), {(1, "out"): -3_500_000, (1, "in"): 3_775_000})
		self.assertEqual(_gl(se), sorted([(self.stock_account, 275_000, 0), (self.freight, 0, 275_000)]))
		self.assertEqual((se.items[0].basic_amount, se.items[0].amount), (3_500_000, 3_775_000))
		self._assert_contract_passes(se)

	# B + D. Different stock accounts: basic value moves between them, cost is added.
	def test_different_stock_accounts_keep_both_legs(self):
		se = self._different_accounts_with_cost()
		self.assertEqual(_sle(se), {(1, "out"): -4_800_000, (1, "in"): 5_125_000})
		self.assertEqual(
			_gl(se),
			sorted(
				[
					(self.other_stock_account, 5_125_000, 0),
					(self.stock_account, 0, 4_800_000),
					(self.freight, 0, 325_000),
				]
			),
		)
		self._assert_contract_passes(se)

	def test_uneven_cost_split_adds_up_to_the_cost(self):
		rows = [self._row(self.other_account_target, qty=1) for _ in range(3)]
		se = _transfer(self.company, rows, [(self.freight, 200), (self.customs, 100)])
		self.assertEqual(sum(row.additional_cost for row in se.items), 300)
		self.assertTrue(all(row.additional_cost == int(row.additional_cost) for row in se.items))
		self.assertEqual(
			_gl(se),
			sorted(
				[
					(self.other_stock_account, 3300, 0),
					(self.stock_account, 0, 3000),
					(self.freight, 0, 200),
					(self.customs, 0, 100),
				]
			),
		)
		self._assert_contract_passes(se)

	def test_manual_rate_source_leg_excludes_cost(self):
		row = self._row(
			self.same_account_target, set_basic_rate_manually=1, valuation_type="Manual", basic_rate=1000
		)
		se = _transfer(self.company, [row], [(self.freight, 200)])
		self.assertEqual(_sle(se), {(1, "out"): -2000, (1, "in"): 2200})
		self.assertEqual(_gl(se), sorted([(self.stock_account, 200, 0), (self.freight, 0, 200)]))
		self._assert_contract_passes(se)

	def test_inward_conservation_counts_cost_once_in_the_row(self):
		"""Repost inflates row.amount by rate x qty; restoring it must not add the cost twice."""
		from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
			sync_irr_sle_from_stock_entry_row,
		)

		se = _transfer(self.company, [self._row(self.other_account_target)], [(self.freight, 200)])
		frappe.db.set_value("Stock Entry Detail", se.items[0].name, {"amount": 2202, "basic_amount": 2002})
		sle = frappe.get_doc("Stock Ledger Entry", {"voucher_no": se.name, "actual_qty": (">", 0)})
		sync_irr_sle_from_stock_entry_row(sle)
		row = frappe.db.get_value(
			"Stock Entry Detail",
			se.items[0].name,
			["basic_rate", "basic_amount", "amount", "valuation_rate"],
			as_dict=True,
		)
		self.assertEqual(
			row, {"basic_rate": 1000, "basic_amount": 2000, "amount": 2200, "valuation_rate": 1100}
		)
		self.assertEqual(sle.stock_value_difference, 2200)

	def test_cancel_leaves_no_active_ledger_rows(self):
		for make in (self._same_account_with_cost, self._different_accounts_with_cost):
			with self.subTest(make.__name__):
				se = make()
				self.assertTrue(_sle(se) and _gl(se))
				se.cancel()
				self.assertEqual((_sle(se), _gl(se)), ({}, []))

	def test_repost_does_not_capitalize_the_cost_again(self):
		for make in (self._same_account_with_cost, self._different_accounts_with_cost):
			with self.subTest(make.__name__):
				se = make()
				before = (_sle(se), _gl(se))
				for _ in range(2):
					self.assertEqual(_repost(se).status, "Completed")
					self.assertEqual((_sle(se), _gl(se)), before)
				self._assert_contract_passes(se)

	def test_repost_after_source_value_changes(self):
		"""A backdated receipt changes the basic value; the cost stays 275,000."""
		se = self._same_account_with_cost()
		self.assertEqual(get_valuation_method(se.items[0].item_code, self.company), "FIFO")
		receipt = frappe.new_doc("Stock Entry")
		receipt.company = self.company
		receipt.stock_entry_type = receipt.purpose = "Material Receipt"
		receipt.set_stock_entry_type()
		receipt.set_posting_time = 1
		receipt.posting_date = add_days(se.posting_date, -1)
		receipt.append(
			"items",
			{
				"item_code": se.items[0].item_code,
				"qty": 10,
				"basic_rate": 700_000,
				"t_warehouse": self.source,
			},
		)
		receipt.insert()
		receipt.submit()
		self.assertEqual(_repost(se).status, "Completed")
		self.assertEqual(_sle(se), {(1, "out"): -4_900_000, (1, "in"): 5_175_000})
		self.assertEqual(_gl(se), sorted([(self.stock_account, 275_000, 0), (self.freight, 0, 275_000)]))
		self._assert_contract_passes(se)

	# Several GL rows per account are fine as long as each side adds up.
	def test_multiple_gl_rows_with_exact_totals_are_accepted(self):
		se = self._same_account_with_cost()
		for account, side in ((self.stock_account, "debit"), (self.freight, "credit")):
			name = frappe.db.get_value("GL Entry", {"voucher_no": se.name, "account": account})
			self._post_extra(se, account, **{side: 100_000})
			frappe.db.set_value("GL Entry", name, side, 175_000)
		self.assertEqual(len(_gl(se)), 4)
		self._assert_contract_passes(se)

	def test_cost_centers_are_compared_separately(self):
		cost_center = frappe.new_doc("Cost Center")
		cost_center.cost_center_name = f"IA-TAC-{random_string(8)}"
		cost_center.company = self.company
		cost_center.parent_cost_center = frappe.db.get_value(
			"Cost Center", {"company": self.company, "is_group": 1}
		)
		cost_center.insert(ignore_permissions=True)
		rows = [
			self._row(self.same_account_target, qty=1, rate=1_000_000, cost_center=cost_center.name),
			self._row(self.same_account_target, qty=1, rate=3_000_000),
		]
		se = _transfer(self.company, rows, [(self.freight, 280_000)])
		self.assertEqual(
			_gl(se),
			sorted(
				[
					(self.stock_account, 70_000, 0),
					(self.stock_account, 210_000, 0),
					(self.freight, 0, 70_000),
					(self.freight, 0, 210_000),
				]
			),
		)
		self._assert_contract_passes(se)

		def move_to_other_cost_center():
			gl = {"voucher_no": se.name, "account": self.freight, "cost_center": cost_center.name}
			frappe.db.set_value(
				"GL Entry", gl, "cost_center", rows[1].get("cost_center") or se.items[1].cost_center
			)

		self._assert_tampering_fails(
			se, {"cost on another cost center": (move_to_other_cost_center, "missing GL")}
		)

	def test_row_project_keeps_core_expense_legs(self):
		"""Core books the cost without the row's project, so Stock Adjustment carries both sides."""
		project = frappe.new_doc("Project")
		project.project_name = f"IA-TAC-{random_string(8)}"
		project.company = self.company
		project.insert(ignore_permissions=True)
		se = _transfer(
			self.company,
			[self._row(self.same_account_target, qty=7, rate=500_000, project=project.name)],
			[(self.freight, 275_000)],
		)
		self.assertIn((self.stock_adjustment, 275_000, 0), _gl(se))
		self.assertIn((self.stock_adjustment, 0, 275_000), _gl(se))
		self._assert_contract_passes(se)

	# F. Invalid data and inconsistent ledgers are still rejected.
	def test_negative_additional_cost_is_rejected(self):
		cases = {
			"single": [(self.freight, -50)],
			"net positive": [(self.freight, 200), (self.customs, -50)],
			"net zero": [(self.freight, 50), (self.customs, -50)],
		}
		for target in (self.same_account_target, self.other_account_target):
			for label, costs in cases.items():
				with self.subTest(label, target=target):
					with self.assertRaisesRegex(frappe.ValidationError, "must not be negative"):
						_transfer(self.company, [self._row(target)], costs)

	def test_missing_expense_account_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			_transfer(self.company, [self._row(self.same_account_target)], [(None, 200)])

	def test_same_account_transfer_rejects_tampered_gl(self):
		"""Every case keeps, or could keep, a plausible net balance on the stock account."""
		se = self._same_account_with_cost()
		self._assert_contract_passes(se)
		stock, freight, amount = self.stock_account, self.freight, 275_000

		def extra(*postings):
			for account, debit, credit in postings:
				self._post_extra(se, stock, account=account, debit=debit, credit=credit)

		def set_gl(posted_account, **values):
			frappe.db.set_value("GL Entry", {"voucher_no": se.name, "account": posted_account}, values)

		self._assert_tampering_fails(
			se,
			{
				"stock debit and credit pair": (
					lambda: extra((stock, amount, 0), (stock, 0, amount)),
					"excess or duplicate GL",
				),
				"gross transfer legs": (
					lambda: extra((stock, 3_500_000, 0), (stock, 0, 3_500_000)),
					"excess or duplicate GL",
				),
				"cost debit and credit pair": (
					lambda: extra((freight, amount, 0), (freight, 0, amount)),
					"excess or duplicate GL",
				),
				"entry posted twice": (
					lambda: extra((stock, amount, 0), (freight, 0, amount)),
					"excess or duplicate GL",
				),
				"excess stock debit": (lambda: set_gl(stock, debit=amount + 1_000), "excess or duplicate GL"),
				"stock debit too low": (lambda: set_gl(stock, debit=amount - 1_000), "incomplete GL"),
				"cost credit missing": (
					lambda: frappe.db.delete("GL Entry", {"voucher_no": se.name, "account": freight}),
					"missing GL",
				),
				"all GL missing": (
					lambda: frappe.db.delete("GL Entry", {"voucher_no": se.name}),
					"missing GL",
				),
				"unexpected account pair": (
					lambda: extra((self.customs, amount, 0), (self.customs, 0, amount)),
					"unexpected GL",
				),
				"cost on an unexpected account": (
					lambda: set_gl(freight, account=self.customs),
					"unexpected GL",
				),
			},
		)

	def test_different_account_transfer_rejects_tampered_ledgers(self):
		se = self._different_accounts_with_cost()
		self._assert_contract_passes(se)
		target, source, freight = self.other_stock_account, self.stock_account, self.freight

		def extra(*postings):
			for account, debit, credit in postings:
				self._post_extra(se, source, account=account, debit=debit, credit=credit)

		def set_gl(posted_account, **values):
			frappe.db.set_value("GL Entry", {"voucher_no": se.name, "account": posted_account}, values)

		def set_sle(sign, value):
			name = frappe.db.get_value("Stock Ledger Entry", {"voucher_no": se.name, "actual_qty": (sign, 0)})
			frappe.db.set_value("Stock Ledger Entry", name, "stock_value_difference", value)

		self._assert_tampering_fails(
			se,
			{
				"outgoing SLE includes the cost": (lambda: set_sle("<", -5_125_000), "row mirror"),
				"incoming SLE omits the cost": (lambda: set_sle(">", 4_800_000), "row mirror"),
				"cost debited": (lambda: set_gl(freight, debit=325_000, credit=0), "GL debit"),
				"target debit on the source account": (lambda: set_gl(target, account=source), "missing GL"),
				"pair on the target account": (
					lambda: extra((target, 325_000, 0), (target, 0, 325_000)),
					"excess or duplicate GL",
				),
				"every entry posted twice": (
					lambda: extra((target, 5_125_000, 0), (source, 0, 4_800_000), (freight, 0, 325_000)),
					"excess or duplicate GL",
				),
				"row cost differs from the document": (
					lambda: frappe.db.set_value(
						"Stock Entry Detail",
						se.items[0].name,
						{"additional_cost": 324_999, "amount": 5_124_999},
					),
					"sum of row.additional_cost",
				),
			},
		)

	def test_source_leg_rule_is_limited_to_transfer_rows(self):
		row = {"s_warehouse": "A", "t_warehouse": "B", "additional_cost": 200}
		for purpose in ("Material Transfer", "Material Transfer for Manufacture", "Send to Subcontractor"):
			self.assertEqual(outgoing_leg_additional_cost(row, -2, purpose), 200)
			self.assertEqual(outgoing_leg_additional_cost(row, 2, purpose), 0)
			self.assertEqual(outgoing_leg_additional_cost({**row, "t_warehouse": None}, -2, purpose), 0)
		for purpose in ("Material Issue", "Material Receipt", "Manufacture", "Repack", None):
			self.assertEqual(outgoing_leg_additional_cost(row, -2, purpose), 0)


class TestNonIRRTransferAdditionalCost(unittest.TestCase):
	"""E. Other currencies keep the ERPNext Core result, including its 2-decimal split."""

	def _link_fiscal_year(self, company: str):
		"""Suites that link the fiscal year to IRR companies lock this company out of it."""
		try:
			get_fiscal_year(nowdate(), company=company)
		except FiscalYearError:
			fiscal_year = get_fiscal_year(nowdate())[0]
			frappe.get_doc(
				{
					"doctype": "Fiscal Year Company",
					"company": company,
					"parent": fiscal_year,
					"parenttype": "Fiscal Year",
					"parentfield": "companies",
				}
			).db_insert()
			frappe.cache().delete_value("fiscal_years")

	def test_core_behavior_is_unchanged(self):
		company = "_Test Company with perpetual inventory"
		if not frappe.db.exists("Company", company):
			self.skipTest("ERPNext test company is not installed on this site")

		from erpnext.stock.doctype.stock_entry.test_stock_entry import make_stock_entry

		# Cleanups run in reverse: undo the link, then drop the cached fiscal years.
		self.addCleanup(frappe.cache().delete_value, "fiscal_years")
		self.addCleanup(frappe.db.rollback)
		self._link_fiscal_year(company)
		source, target = "Stores - TCP1", "Finished Goods - TCP1"
		cost_account = "Expenses Included In Valuation - TCP1"
		rows = []
		for _ in range(3):
			item = ensure_test_item(company, f"IA-TAC-{random_string(8)}")
			make_stock_entry(item_code=item, target=source, company=company, qty=1, basic_rate=100)
			rows.append({"item_code": item, "qty": 1, "s_warehouse": source, "t_warehouse": target})

		se = _transfer(company, rows, [(cost_account, 10)])
		self.assertEqual([row.additional_cost for row in se.items], [3.33, 3.34, 3.33])
		self.assertEqual(
			_sle(se),
			{
				(1, "out"): -100,
				(2, "out"): -100,
				(3, "out"): -100,
				(1, "in"): 103.33,
				(2, "in"): 103.34,
				(3, "in"): 103.33,
			},
		)
		self.assertEqual(_gl(se), sorted([("Stock In Hand - TCP1", 10, 0), (cost_account, 0, 10)]))
		self.assertEqual(enforce_stock_entry_ledger_contract(se.name, company)["status"], "SKIP")

		se.cancel()
		self.assertEqual((_sle(se), _gl(se)), ({}, []))


if __name__ == "__main__":
	unittest.main()
