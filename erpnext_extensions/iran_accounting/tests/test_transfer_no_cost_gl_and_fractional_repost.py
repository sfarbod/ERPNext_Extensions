# Copyright (c) 2026, ERPNext Extensions contributors
"""No-cost transfer GL validation and fractional moving-average repost."""

from __future__ import annotations

import unittest

import frappe
from frappe.utils import add_days, flt, random_string

from erpnext_extensions.iran_accounting.domain.stock_entry_ledger_contract import (
	collect_ledger_contract_failures,
)
from erpnext_extensions.iran_accounting.e2e_bootstrap import (
	enable_perpetual_inventory,
	ensure_test_item,
	get_irr_company,
	get_warehouse,
	submit_material_receipt,
)
from erpnext_extensions.iran_accounting.stock_gl_consistency import assert_stock_entry_ledger_determinism
from erpnext_extensions.iran_accounting.tests.test_transfer_additional_cost import (
	_account,
	_gl,
	_repost,
	_sle,
	_transfer,
	_warehouse,
)


def _economics(se) -> tuple:
	se.reload()
	rows = tuple(
		(flt(row.basic_amount), flt(row.amount), flt(row.additional_cost), flt(row.valuation_rate))
		for row in se.items
	)
	headers = (flt(se.total_incoming_value), flt(se.total_outgoing_value), flt(se.value_difference))
	return rows, headers, _sle(se), _gl(se)


class TestNoCostTransferGLAndFractionalRepost(unittest.TestCase):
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
		cls.unexpected = _account(
			cls.company, frappe.get_cached_value("Company", cls.company, "stock_adjustment_account")
		)
		cls.source = _warehouse(cls.company, cls.stock_account)
		cls.same_account_target = _warehouse(cls.company, cls.stock_account)
		cls.other_account_target = _warehouse(cls.company, cls.other_stock_account)
		cls.freight = _account(
			cls.company, frappe.get_cached_value("Company", cls.company, "stock_adjustment_account")
		)

	def setUp(self):
		frappe.db.savepoint("no_cost_transfer")
		self.addCleanup(frappe.db.rollback, save_point="no_cost_transfer")

	def _row(self, target: str, qty: float = 2, rate: float = 1000, receipts=None, **extra) -> dict:
		item = ensure_test_item(self.company, f"IA-NCG-{random_string(8)}")
		for receipt_qty, receipt_rate in receipts or [(10, rate)]:
			submit_material_receipt(
				self.company, item, qty=receipt_qty, rate=receipt_rate, warehouse=self.source
			)
		return {"item_code": item, "qty": qty, "s_warehouse": self.source, "t_warehouse": target, **extra}

	def _assert_passes(self, se):
		self.assertEqual(collect_ledger_contract_failures(se.name, self.company), [])
		out = assert_stock_entry_ledger_determinism(se.name, self.company)
		self.assertEqual(out["status"], "PASS", out["failures"])

	def _assert_fails(self, se, text: str):
		failures = collect_ledger_contract_failures(se.name, self.company)
		self.assertTrue(any(text in failure for failure in failures), failures)
		self.assertEqual(assert_stock_entry_ledger_determinism(se.name, self.company)["status"], "FAIL")

	def _copy_gl(self, source_voucher: str, account: str, voucher_no: str, **values):
		gl = frappe.get_doc("GL Entry", {"voucher_no": source_voucher, "account": account, "is_cancelled": 0})
		copy = frappe.copy_doc(gl)
		copy.docstatus = gl.docstatus
		copy.voucher_no = voucher_no
		copy.update(values)
		copy.db_insert()
		return copy

	def test_same_account_without_cost_posts_no_gl(self):
		se = _transfer(self.company, [self._row(self.same_account_target, qty=7, rate=500_000)], [])
		self.assertEqual(_sle(se), {(1, "out"): -3_500_000, (1, "in"): 3_500_000})
		self.assertEqual(_gl(se), [])
		self._assert_passes(se)

		donor = _transfer(self.company, [self._row(self.other_account_target, qty=2, rate=1000)], [])
		frappe.db.savepoint("tamper")
		try:
			self._copy_gl(donor.name, self.stock_account, se.name, debit=0, credit=3_500_000)
			self._copy_gl(donor.name, self.other_stock_account, se.name, debit=3_500_000, credit=0)
			self._assert_fails(se, "unexpected GL")
		finally:
			frappe.db.rollback(save_point="tamper")

	def test_different_account_without_cost_posts_both_legs(self):
		se = _transfer(self.company, [self._row(self.other_account_target, qty=4, rate=1_550_000)], [])
		self.assertEqual(_sle(se), {(1, "out"): -6_200_000, (1, "in"): 6_200_000})
		self.assertEqual(
			_gl(se),
			sorted([(self.other_stock_account, 6_200_000, 0), (self.stock_account, 0, 6_200_000)]),
		)
		self._assert_passes(se)

		def gl_name(account):
			return frappe.db.get_value("GL Entry", {"voucher_no": se.name, "account": account})

		def set_gl(posted_account, **values):
			frappe.db.set_value("GL Entry", gl_name(posted_account), values)

		def extra(account, debit, credit):
			gl = frappe.get_doc("GL Entry", gl_name(self.stock_account))
			copy = frappe.copy_doc(gl)
			copy.docstatus = gl.docstatus
			copy.update({"account": account, "debit": debit, "credit": credit})
			copy.db_insert()

		cases = {
			"target debit on an unexpected account": (
				lambda: set_gl(self.other_stock_account, account=self.unexpected),
				"missing GL",
			),
			"missing source credit": (
				lambda: frappe.db.delete("GL Entry", {"name": gl_name(self.stock_account)}),
				"missing GL",
			),
			"missing target debit": (
				lambda: frappe.db.delete("GL Entry", {"name": gl_name(self.other_stock_account)}),
				"missing GL",
			),
			"excess debit": (
				lambda: set_gl(self.other_stock_account, debit=6_201_000),
				"excess or duplicate GL",
			),
			"duplicate pair": (
				lambda: (
					extra(self.other_stock_account, 6_200_000, 0),
					extra(self.stock_account, 0, 6_200_000),
				),
				"excess or duplicate GL",
			),
			"self-cancelling pair": (
				lambda: (
					extra(self.other_stock_account, 6_200_000, 0),
					extra(self.other_stock_account, 0, 6_200_000),
				),
				"excess or duplicate GL",
			),
			"unexpected additional account": (
				lambda: (extra(self.unexpected, 1_000, 0), extra(self.unexpected, 0, 1_000)),
				"unexpected GL",
			),
		}
		for label, (tamper, text) in cases.items():
			with self.subTest(label):
				frappe.db.savepoint("tamper")
				try:
					tamper()
					self._assert_fails(se, text)
				finally:
					frappe.db.rollback(save_point="tamper")

	def test_split_gl_rows_with_exact_totals_are_accepted(self):
		se = _transfer(self.company, [self._row(self.other_account_target, qty=4, rate=1_550_000)], [])
		for account, side in ((self.other_stock_account, "debit"), (self.stock_account, "credit")):
			name = frappe.db.get_value("GL Entry", {"voucher_no": se.name, "account": account})
			gl = frappe.get_doc("GL Entry", name)
			copy = frappe.copy_doc(gl)
			copy.docstatus = gl.docstatus
			copy.update({side: 200_000})
			copy.db_insert()
			frappe.db.set_value("GL Entry", name, side, 6_000_000)
		self.assertEqual(len(_gl(se)), 4)
		self._assert_passes(se)

	def _fractional_rows(self, target: str) -> list[dict]:
		receipts = [(1, 1000), (2, 1001)]
		return [self._row(target, qty=2, receipts=receipts) for _ in range(2)]

	def _assert_repost_stable(self, se, costs: bool):
		before = _economics(se)
		rows, headers, sle, gl = before
		self.assertEqual(headers[0], headers[1])
		self.assertEqual(sum(row[1] for row in rows), headers[0])
		for idx, row in enumerate(rows, start=1):
			self.assertEqual(sle[(idx, "out")], -row[0])
			self.assertEqual(sle[(idx, "in")], row[1])
		if costs:
			self.assertEqual(sum(entry[1] - entry[2] for entry in gl), 0)
		self._assert_passes(se)
		for _ in range(2):
			self.assertEqual(_repost(se).status, "Completed")
			self.assertEqual(_economics(se), before)
			self._assert_passes(se)

	def test_fractional_repost_without_additional_cost(self):
		se = _transfer(self.company, self._fractional_rows(self.other_account_target), [])
		self.assertEqual([flt(row.basic_amount) for row in se.items], [2001, 2001])
		self._assert_repost_stable(se, costs=False)

	def test_fractional_repost_with_additional_cost(self):
		se = _transfer(self.company, self._fractional_rows(self.other_account_target), [(self.freight, 205)])
		self.assertEqual(sum(flt(row.additional_cost) for row in se.items), 205)
		self._assert_repost_stable(se, costs=True)

	def test_backdated_receipt_repost_keeps_rows_and_ledgers_aligned(self):
		row = self._row(self.same_account_target, qty=2, rate=1000)
		se = _transfer(self.company, [row], [])
		receipt = frappe.new_doc("Stock Entry")
		receipt.company = self.company
		receipt.stock_entry_type = receipt.purpose = "Material Receipt"
		receipt.set_stock_entry_type()
		receipt.set_posting_time = 1
		receipt.posting_date = add_days(se.posting_date, -1)
		receipt.append(
			"items",
			{"item_code": row["item_code"], "qty": 10, "basic_rate": 1400, "t_warehouse": self.source},
		)
		receipt.insert()
		receipt.submit()
		self.assertEqual(_repost(se).status, "Completed")
		se.reload()
		rows, headers, sle, gl = _economics(se)
		self.assertEqual(sle[(1, "out")], -rows[0][0])
		self.assertEqual(sle[(1, "in")], rows[0][1])
		self.assertEqual(headers, (rows[0][1], rows[0][1], 0))
		self.assertNotEqual(rows[0][0], 2000)
		self.assertEqual(gl, [])
		self._assert_passes(se)
		stable = _economics(se)
		self.assertEqual(_repost(se).status, "Completed")
		self.assertEqual(_economics(se), stable)
		self._assert_passes(se)


if __name__ == "__main__":
	unittest.main()
