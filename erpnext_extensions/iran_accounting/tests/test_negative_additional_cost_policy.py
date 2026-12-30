# Copyright (c) 2026, ERPNext Extensions contributors
"""Negative Additional Cost is rejected only on Material Transfer and Manufacture."""

from __future__ import annotations

import unittest

import frappe
from frappe.utils import random_string

from erpnext_extensions.iran_accounting.domain.negative_additional_cost import (
	NEGATIVE_ADDITIONAL_COST_REJECT_PURPOSES,
	assert_no_negative_additional_cost,
)
from erpnext_extensions.iran_accounting.e2e_bootstrap import (
	apply_stock_entry_site_defaults,
	enable_perpetual_inventory,
	ensure_test_item,
	get_irr_company,
	get_second_warehouse,
	get_warehouse,
	submit_material_receipt,
)
from erpnext_extensions.iran_accounting.tests.test_transfer_additional_cost import (
	_account,
	_transfer,
	_warehouse,
)

REJECT_TEXT = "must not be negative"


def _cost_doc(doctype: str, purpose: str | None, costs: list[float], name: str = "DOC-1"):
	doc = frappe._dict(
		doctype=doctype,
		name=name,
		purpose=purpose,
		additional_costs=[
			frappe._dict(idx=idx, expense_account="Freight", amount=amount, base_amount=amount)
			for idx, amount in enumerate(costs, start=1)
		],
	)
	return doc


class TestNegativeAdditionalCostPolicy(unittest.TestCase):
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
		cls.stock_adjustment = frappe.get_cached_value("Company", cls.company, "stock_adjustment_account")
		cls.freight = _account(cls.company, cls.stock_adjustment)
		cls.customs = _account(cls.company, cls.stock_adjustment)
		cls.source = _warehouse(cls.company, cls.stock_account)
		cls.target = _warehouse(cls.company, cls.stock_account)
		cls.fg = get_second_warehouse(cls.company, cls.source)
		cls.wip = cls.source

	def setUp(self):
		frappe.db.savepoint("neg_addl_cost_policy")
		self.addCleanup(frappe.db.rollback, save_point="neg_addl_cost_policy")

	def _transfer_row(self, qty: float = 2, rate: float = 1000) -> dict:
		item = ensure_test_item(self.company, f"IA-NAC-{random_string(8)}")
		submit_material_receipt(self.company, item, qty=10, rate=rate, warehouse=self.source)
		return {"item_code": item, "qty": qty, "s_warehouse": self.source, "t_warehouse": self.target}

	def _manufacture(self, costs: list[tuple], submit: bool = True):
		rm = ensure_test_item(self.company, f"IA-NAC-RM-{random_string(6)}")
		fg = ensure_test_item(self.company, f"IA-NAC-FG-{random_string(6)}")
		submit_material_receipt(self.company, rm, qty=10, rate=1000, warehouse=self.wip)
		se = frappe.new_doc("Stock Entry")
		se.company = self.company
		se.stock_entry_type = se.purpose = "Manufacture"
		se.set_stock_entry_type()
		se.fg_completed_qty = 1
		se.append("items", {"item_code": rm, "qty": 1, "s_warehouse": self.wip})
		se.append(
			"items",
			{"item_code": fg, "qty": 1, "t_warehouse": self.fg, "is_finished_item": 1, "basic_rate": 1000},
		)
		for account, amount in costs:
			se.append(
				"additional_costs",
				{"expense_account": account, "description": "Operating", "amount": amount},
			)
		apply_stock_entry_site_defaults(se)
		se.insert()
		if submit:
			se.submit()
			se.reload()
		return se

	def _assert_rejected(self, maker):
		with self.assertRaises(frappe.ValidationError) as raised:
			maker()
		message = str(raised.exception)
		self.assertIn(REJECT_TEXT, message)
		self.assertIn("Additional Cost row", message)
		self.assertIn("Stock Entry", message)

	def test_scope_is_material_transfer_and_manufacture_only(self):
		self.assertEqual(NEGATIVE_ADDITIONAL_COST_REJECT_PURPOSES, {"Material Transfer", "Manufacture"})

	def test_material_transfer_negative_cost_is_rejected(self):
		self._assert_rejected(lambda: _transfer(self.company, [self._transfer_row()], [(self.freight, -50)]))

	def test_material_transfer_mixed_rows_are_rejected(self):
		for label, costs in (
			("net positive", [(self.freight, 200), (self.customs, -50)]),
			("net zero", [(self.freight, 50), (self.customs, -50)]),
		):
			with self.subTest(label):
				self._assert_rejected(
					lambda costs=costs: _transfer(self.company, [self._transfer_row()], costs)
				)

	def test_material_transfer_zero_cost_keeps_existing_behavior(self):
		se = _transfer(self.company, [self._transfer_row(qty=7, rate=500_000)], [(self.freight, 0)])
		self.assertEqual(se.docstatus, 1)
		self.assertEqual(se.additional_costs[0].amount, 0)

	def test_material_transfer_positive_cost_is_accepted(self):
		se = _transfer(self.company, [self._transfer_row(qty=7, rate=500_000)], [(self.freight, 275_000)])
		self.assertEqual(se.docstatus, 1)
		self.assertEqual(se.items[0].additional_cost, 275_000)

	def test_manufacture_negative_cost_is_rejected(self):
		self._assert_rejected(lambda: self._manufacture([(self.freight, -50)]))

	def test_manufacture_mixed_rows_are_rejected(self):
		for label, costs in (
			("net positive", [(self.freight, 200), (self.customs, -50)]),
			("net zero", [(self.freight, 50), (self.customs, -50)]),
		):
			with self.subTest(label):
				self._assert_rejected(lambda costs=costs: self._manufacture(costs))

	def test_manufacture_positive_cost_is_accepted(self):
		se = self._manufacture([(self.freight, 150)])
		self.assertEqual(se.docstatus, 1)
		self.assertEqual(se.purpose, "Manufacture")
		self.assertEqual(se.additional_costs[0].amount, 150)

	def test_rejected_error_identifies_document_and_cost_row(self):
		row = self._transfer_row()
		se = frappe.new_doc("Stock Entry")
		se.company = self.company
		se.stock_entry_type = se.purpose = "Material Transfer"
		se.set_stock_entry_type()
		se.append("items", row)
		se.append(
			"additional_costs",
			{"expense_account": self.freight, "description": "Freight", "amount": -75},
		)
		apply_stock_entry_site_defaults(se)
		with self.assertRaises(frappe.ValidationError) as raised:
			se.insert()
		message = str(raised.exception)
		self.assertTrue(se.name)
		self.assertIn(se.name, message)
		self.assertIn("Additional Cost row 1", message)
		self.assertIn(self.freight, message)

	def _assert_excluded_stock_entry_accepts_or_fails_elsewhere(self, purpose: str, builder):
		try:
			doc = builder()
		except frappe.ValidationError as exc:
			self.assertNotIn(REJECT_TEXT, str(exc), f"{purpose} hit the new negative-cost rule: {exc}")
			self.assertNotIn("Additional Cost row", str(exc))
			return
		self.assertEqual(doc.purpose, purpose)
		self.assertEqual(doc.docstatus, 0)
		# Core may drop Additional Cost rows on purposes that do not use them.
		# The new rule must still leave the draft unsaved-error-free.

	def test_other_stock_entry_purposes_have_no_new_restriction(self):
		item = ensure_test_item(self.company, f"IA-NAC-OTH-{random_string(6)}")
		submit_material_receipt(self.company, item, qty=10, rate=1000, warehouse=self.source)

		def receipt():
			se = frappe.new_doc("Stock Entry")
			se.company = self.company
			se.stock_entry_type = se.purpose = "Material Receipt"
			se.set_stock_entry_type()
			se.append("items", {"item_code": item, "qty": 1, "t_warehouse": self.target, "basic_rate": 1000})
			se.append(
				"additional_costs",
				{"expense_account": self.freight, "description": "Freight", "amount": -20},
			)
			apply_stock_entry_site_defaults(se)
			se.insert()
			return se

		def issue():
			se = frappe.new_doc("Stock Entry")
			se.company = self.company
			se.stock_entry_type = se.purpose = "Material Issue"
			se.set_stock_entry_type()
			se.append("items", {"item_code": item, "qty": 1, "s_warehouse": self.source})
			se.append(
				"additional_costs",
				{"expense_account": self.freight, "description": "Freight", "amount": -20},
			)
			apply_stock_entry_site_defaults(se)
			se.insert()
			return se

		def mtfm():
			se = frappe.new_doc("Stock Entry")
			se.company = self.company
			se.stock_entry_type = se.purpose = "Material Transfer for Manufacture"
			se.set_stock_entry_type()
			se.append(
				"items",
				{"item_code": item, "qty": 1, "s_warehouse": self.source, "t_warehouse": self.target},
			)
			se.append(
				"additional_costs",
				{"expense_account": self.freight, "description": "Freight", "amount": -20},
			)
			apply_stock_entry_site_defaults(se)
			se.insert()
			return se

		def repack():
			fg = ensure_test_item(self.company, f"IA-NAC-RP-{random_string(6)}")
			se = frappe.new_doc("Stock Entry")
			se.company = self.company
			se.stock_entry_type = se.purpose = "Repack"
			se.set_stock_entry_type()
			se.append("items", {"item_code": item, "qty": 1, "s_warehouse": self.source})
			se.append("items", {"item_code": fg, "qty": 1, "t_warehouse": self.target, "basic_rate": 1000})
			se.append(
				"additional_costs",
				{"expense_account": self.freight, "description": "Freight", "amount": -20},
			)
			apply_stock_entry_site_defaults(se)
			se.insert()
			return se

		for purpose, builder in (
			("Material Receipt", receipt),
			("Material Issue", issue),
			("Material Transfer for Manufacture", mtfm),
			("Repack", repack),
		):
			with self.subTest(purpose):
				assert_no_negative_additional_cost(
					_cost_doc("Stock Entry", purpose, [-20], name=f"{purpose}-NEG")
				)
				self._assert_excluded_stock_entry_accepts_or_fails_elsewhere(purpose, builder)

	def _invoice(self, doctype: str, *, is_return: int = 0):
		company = "_Test Company"
		doc = frappe.new_doc(doctype)
		doc.company = company
		doc.currency = "INR"
		doc.conversion_rate = 1
		doc.is_return = is_return
		qty = -1 if is_return else 1
		if doctype == "Sales Invoice":
			doc.customer = "_Test Customer"
			doc.append(
				"items",
				{
					"item_code": "_Test Item",
					"qty": qty,
					"rate": 100,
					"income_account": "Sales - _TC",
					"cost_center": "_Test Cost Center - _TC",
				},
			)
		else:
			doc.supplier = "_Test Supplier"
			doc.append(
				"items",
				{
					"item_code": "_Test Item",
					"qty": qty,
					"rate": 100,
					"expense_account": "_Test Account Cost for Goods Sold - _TC",
					"cost_center": "_Test Cost Center - _TC",
				},
			)
		assert_no_negative_additional_cost(doc)
		doc.insert()
		return doc

	def test_sales_and_purchase_documents_have_no_new_restriction(self):
		for doctype in ("Sales Invoice", "Purchase Invoice", "Purchase Receipt", "Delivery Note"):
			assert_no_negative_additional_cost(_cost_doc(doctype, None, [-10], name=f"{doctype}-NEG"))

		if not frappe.db.exists("Company", "_Test Company"):
			self.skipTest("ERPNext test company is not installed on this site")
		if not frappe.db.exists("Item", "_Test Item"):
			self.skipTest("ERPNext test item is not installed on this site")

		si = self._invoice("Sales Invoice")
		self.assertEqual((si.docstatus, si.is_return), (0, 0))
		si_return = self._invoice("Sales Invoice", is_return=1)
		self.assertEqual(si_return.is_return, 1)
		pi = self._invoice("Purchase Invoice")
		self.assertEqual((pi.docstatus, pi.is_return), (0, 0))
		pi_return = self._invoice("Purchase Invoice", is_return=1)
		self.assertEqual(pi_return.is_return, 1)

	def test_validator_ignores_excluded_purposes_even_with_mixed_negative_rows(self):
		for purpose in (
			"Material Receipt",
			"Material Issue",
			"Material Transfer for Manufacture",
			"Send to Subcontractor",
			"Repack",
		):
			with self.subTest(purpose):
				assert_no_negative_additional_cost(_cost_doc("Stock Entry", purpose, [200, -50]))


if __name__ == "__main__":
	unittest.main()
