# Copyright (c) 2026, ERPNext Extensions contributors
"""Regression: MFG Cost absorption JE vs Depreciation voucher-type guard (v5.8.8)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.utils import today

from erpnext_extensions.costing.journal_entry_cost_absorption import (
	MFGCC_NAME_PREFIX,
	MONTHLY_FG_COST_CALCULATION,
	is_mfg_cost_expense_absorption_je,
)


def _row(**kwargs):
	defaults = {
		"account": "X",
		"debit": 0,
		"credit": 0,
		"account_type": None,
		"reference_type": None,
		"reference_name": None,
	}
	defaults.update(kwargs)
	return SimpleNamespace(**defaults)


def _doc(**kwargs):
	defaults = {
		"voucher_type": "Journal Entry",
		"cheque_no": f"{MFGCC_NAME_PREFIX}2026-00006",
		"bill_no": None,
		"accounts": [],
	}
	defaults.update(kwargs)
	return SimpleNamespace(**defaults)


class TestMfgCostAbsorptionEligibility(unittest.TestCase):
	def test_rejects_non_journal_entry_voucher_type(self):
		doc = _doc(
			voucher_type="Depreciation Entry",
			accounts=[_row(account="CTRL", debit=1)],
		)
		with patch(
			"erpnext_extensions.costing.journal_entry_cost_absorption.frappe.db.exists",
			return_value=True,
		), patch(
			"erpnext_extensions.costing.journal_entry_cost_absorption._control_accounts_for_source",
			return_value={"CTRL"},
		):
			self.assertFalse(is_mfg_cost_expense_absorption_je(doc))

	def test_rejects_missing_mfgcc_reference(self):
		doc = _doc(cheque_no="", bill_no="", accounts=[_row(account="CTRL", debit=1)])
		self.assertFalse(is_mfg_cost_expense_absorption_je(doc))

	def test_rejects_asset_reference_even_with_mfgcc(self):
		doc = _doc(
			accounts=[
				_row(account="CTRL", debit=1),
				_row(account="DEP", credit=1, account_type="Depreciation", reference_type="Asset"),
			]
		)
		with patch(
			"erpnext_extensions.costing.journal_entry_cost_absorption.frappe.db.exists",
			return_value=True,
		), patch(
			"erpnext_extensions.costing.journal_entry_cost_absorption._control_accounts_for_source",
			return_value={"CTRL"},
		):
			self.assertFalse(is_mfg_cost_expense_absorption_je(doc))

	def test_rejects_when_control_debits_incomplete(self):
		doc = _doc(
			accounts=[
				_row(account="CTRL-A", debit=1),
				_row(account="DEP", credit=1, account_type="Depreciation"),
			]
		)
		with patch(
			"erpnext_extensions.costing.journal_entry_cost_absorption.frappe.db.exists",
			return_value=True,
		), patch(
			"erpnext_extensions.costing.journal_entry_cost_absorption._control_accounts_for_source",
			return_value={"CTRL-A", "CTRL-B"},
		):
			self.assertFalse(is_mfg_cost_expense_absorption_je(doc))

	def test_accepts_approved_absorption_shape(self):
		doc = _doc(
			cheque_no=f"{MFGCC_NAME_PREFIX}2026-00006",
			accounts=[
				_row(account="CTRL-A", debit=50),
				_row(account="CTRL-B", debit=50),
				_row(account="DEP", credit=100, account_type="Depreciation"),
			],
		)
		with patch(
			"erpnext_extensions.costing.journal_entry_cost_absorption.frappe.db.exists",
			return_value=True,
		), patch(
			"erpnext_extensions.costing.journal_entry_cost_absorption._control_accounts_for_source",
			return_value={"CTRL-A", "CTRL-B"},
		):
			self.assertTrue(is_mfg_cost_expense_absorption_je(doc))

	def test_control_accounts_lookup_uses_doctype_exists_correctly(self):
		"""Regression: exists(doctype_only) must not short-circuit control discovery."""
		from erpnext_extensions.costing import journal_entry_cost_absorption as mod

		calls = []

		def fake_exists(dt, dn=None, *args, **kwargs):
			calls.append((dt, dn))
			if dt == "DocType" and dn == mod.MFG_COST_EXPENSE_POOL:
				return True
			# Bug pattern: exists("MFG Cost Expense Pool") with dn=None must not be used
			# as a successful DocType presence check.
			if dt == mod.MFG_COST_EXPENSE_POOL and dn is None:
				return None
			return True

		with patch.object(mod.frappe.db, "exists", side_effect=fake_exists), patch.object(
			mod.frappe, "get_all", return_value=["CTRL-A", "CTRL-B"]
		):
			controls = mod._control_accounts_for_source(f"{MFGCC_NAME_PREFIX}2026-00006")
		self.assertEqual(controls, {"CTRL-A", "CTRL-B"})
		self.assertIn(("DocType", mod.MFG_COST_EXPENSE_POOL), calls)

	def test_missing_expense_pool_doctype_does_not_activate_exemption(self):
		"""Empty control discovery must keep the exemption inactive."""
		from erpnext_extensions.costing import journal_entry_cost_absorption as mod

		doc = _doc(
			accounts=[
				_row(account="CTRL-A", debit=50),
				_row(account="DEP", credit=50, account_type="Depreciation"),
			]
		)
		with patch(
			"erpnext_extensions.costing.journal_entry_cost_absorption.frappe.db.exists",
			side_effect=lambda dt, dn=None, *a, **k: (
				True if dt == MONTHLY_FG_COST_CALCULATION else False
			),
		), patch.object(mod.frappe, "get_all", return_value=[]):
			self.assertFalse(is_mfg_cost_expense_absorption_je(doc))
			self.assertEqual(mod._control_accounts_for_source(f"{MFGCC_NAME_PREFIX}2026-00006"), set())


class TestMfgCostAbsorptionJournalEntryValidate(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.company = frappe.db.get_value("Company", {}, "name")
		if not cls.company:
			raise unittest.SkipTest("No Company")
		cls.currency = frappe.get_cached_value("Company", cls.company, "default_currency")

	def _expense_parent(self):
		return frappe.db.get_value(
			"Account",
			{"company": self.company, "root_type": "Expense", "is_group": 1},
			"name",
			order_by="lft asc",
		)

	def _make_account(self, name_suffix: str, account_type: str | None = None) -> str:
		parent = self._expense_parent()
		if not parent:
			raise unittest.SkipTest("No Expense parent account")
		doc = frappe.get_doc(
			{
				"doctype": "Account",
				"account_name": f"AbsV588 {name_suffix} {frappe.generate_hash(length=5)}",
				"company": self.company,
				"parent_account": parent,
				"is_group": 0,
				"account_currency": self.currency,
			}
		)
		if account_type:
			doc.account_type = account_type
		doc.insert(ignore_permissions=True)
		return doc.name

	def _make_je(self, *, voucher_type: str, depr_account: str, contra: str, cheque_no: str | None = None):
		je = frappe.get_doc(
			{
				"doctype": "Journal Entry",
				"voucher_type": voucher_type,
				"company": self.company,
				"posting_date": today(),
				"cheque_no": cheque_no,
				"accounts": [
					{
						"account": depr_account,
						"debit_in_account_currency": 0,
						"credit_in_account_currency": 100,
						"credit": 100,
					},
					{
						"account": contra,
						"debit_in_account_currency": 100,
						"credit_in_account_currency": 0,
						"debit": 100,
					},
				],
			}
		)
		return je

	def test_ordinary_je_with_depreciation_account_still_rejected(self):
		depr = self._make_account("Depr", account_type="Depreciation")
		contra = self._make_account("Contra")
		je = self._make_je(voucher_type="Journal Entry", depr_account=depr, contra=contra, cheque_no=None)
		with self.assertRaises(frappe.ValidationError) as ctx:
			je.insert(ignore_permissions=True)
		self.assertIn("Depreciation Entry", str(ctx.exception))

	def test_depreciation_entry_voucher_type_still_allowed_for_depr_account(self):
		depr = self._make_account("DeprOk", account_type="Depreciation")
		contra = self._make_account("ContraOk")
		je = self._make_je(
			voucher_type="Depreciation Entry",
			depr_account=depr,
			contra=contra,
			cheque_no=None,
		)
		# Should not fail the voucher-type guard (may still fail unrelated company rules).
		try:
			je.insert(ignore_permissions=True)
		except frappe.ValidationError as e:
			self.assertNotIn("Depreciation Entry for asset depreciation", str(e))
			raise
		finally:
			if je.name and frappe.db.exists("Journal Entry", je.name):
				frappe.delete_doc("Journal Entry", je.name, force=1, ignore_permissions=True)

	def test_absorption_je_skips_voucher_type_guard(self):
		if not frappe.db.exists("DocType", MONTHLY_FG_COST_CALCULATION):
			raise unittest.SkipTest(f"{MONTHLY_FG_COST_CALCULATION} missing")

		depr = self._make_account("AbsDepr", account_type="Depreciation")
		labor = self._make_account("AbsLabor")
		oh = self._make_account("AbsOH")

		# Minimal Monthly FG Cost Calculation + expense pools for control discovery
		mfgcc_name = None
		existing = frappe.get_all(
			MONTHLY_FG_COST_CALCULATION,
			filters={"name": ("like", f"{MFGCC_NAME_PREFIX}%")},
			pluck="name",
			limit=1,
		)
		created_mfgcc = False
		if existing:
			mfgcc_name = existing[0]
		else:
			raise unittest.SkipTest("No Monthly FG Cost Calculation fixture available")

		# Patch pool controls to the accounts we created for this JE
		je = frappe.get_doc(
			{
				"doctype": "Journal Entry",
				"voucher_type": "Journal Entry",
				"company": self.company,
				"posting_date": today(),
				"cheque_no": mfgcc_name,
				"bill_no": mfgcc_name,
				"accounts": [
					{
						"account": depr,
						"debit_in_account_currency": 0,
						"credit_in_account_currency": 100,
						"credit": 100,
					},
					{
						"account": labor,
						"debit_in_account_currency": 60,
						"credit_in_account_currency": 0,
						"debit": 60,
					},
					{
						"account": oh,
						"debit_in_account_currency": 40,
						"credit_in_account_currency": 0,
						"debit": 40,
					},
				],
			}
		)

		with patch(
			"erpnext_extensions.costing.journal_entry_cost_absorption._control_accounts_for_source",
			return_value={labor, oh},
		):
			# Validate method path used by core; insert exercises full validate.
			je.validate_depr_account_and_depr_entry_voucher_type()
			try:
				je.insert(ignore_permissions=True)
			except frappe.ValidationError as e:
				self.assertNotIn("Depreciation Entry for asset depreciation", str(e))
				# Other validations (dimensions, etc.) may still raise; that is OK.
				return
			finally:
				if je.name and frappe.db.exists("Journal Entry", je.name):
					frappe.delete_doc("Journal Entry", je.name, force=1, ignore_permissions=True)

		self.assertEqual(je.voucher_type, "Journal Entry")
		# Account type of the depreciation expense must remain Depreciation
		self.assertEqual(
			frappe.get_cached_value("Account", depr, "account_type"),
			"Depreciation",
		)

	def test_absorption_with_asset_reference_does_not_exempt(self):
		depr = self._make_account("AbsAssetDepr", account_type="Depreciation")
		contra = self._make_account("AbsAssetContra")
		existing = frappe.get_all(
			MONTHLY_FG_COST_CALCULATION,
			filters={"name": ("like", f"{MFGCC_NAME_PREFIX}%")},
			pluck="name",
			limit=1,
		)
		if not existing:
			raise unittest.SkipTest("No Monthly FG Cost Calculation fixture available")
		mfgcc_name = existing[0]
		je = frappe.get_doc(
			{
				"doctype": "Journal Entry",
				"voucher_type": "Journal Entry",
				"company": self.company,
				"posting_date": today(),
				"cheque_no": mfgcc_name,
				"accounts": [
					{
						"account": depr,
						"debit_in_account_currency": 0,
						"credit_in_account_currency": 100,
						"credit": 100,
						"reference_type": "Asset",
					},
					{
						"account": contra,
						"debit_in_account_currency": 100,
						"credit_in_account_currency": 0,
						"debit": 100,
					},
				],
			}
		)
		# Populate account_type the same way core validate does before the guard.
		for row in je.accounts:
			row.account_type = frappe.get_cached_value("Account", row.account, "account_type")
		with patch(
			"erpnext_extensions.costing.journal_entry_cost_absorption._control_accounts_for_source",
			return_value={contra},
		):
			with self.assertRaises(frappe.ValidationError) as ctx:
				je.validate_depr_account_and_depr_entry_voucher_type()
			self.assertIn("Depreciation Entry", str(ctx.exception))
