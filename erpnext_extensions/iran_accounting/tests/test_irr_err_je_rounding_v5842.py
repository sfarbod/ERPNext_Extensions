# Copyright (c) 2026, ERPNext Extensions contributors
"""v5.8.42 — IRR whole-rial rounding for Exchange Rate Revaluation and Journal Entry."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.utils import flt, nowdate

from erpnext_extensions import __version__
from erpnext_extensions.iran_accounting.domain.currency import round_currency
from erpnext_extensions.iran_accounting.exchange_rate_revaluation import (
	round_irr_exchange_rate_revaluation,
)
from erpnext_extensions.iran_accounting.journal_entry import round_irr_journal_entry_amounts

PROTECTED_ERR = "ACC-ERR-2026-00011"
PROTECTED_JE = "ACC-JV-1405-185652"
EUR_QTY = 811.15
NEW_RATE = 1930915
OLD_RATE = 1583008.999568514
EXPECTED_NEW_BALANCE = 1566261702
EXPECTED_OLD_BALANCE = 1284057750
EXPECTED_GAIN = 282203952


class AttrDict(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)

	def set(self, key, value):
		setattr(self, key, value)


def _irr_company():
	company = frappe.db.get_value("Company", {"default_currency": "IRR"}, "name")
	if not company:
		raise unittest.SkipTest("No IRR company on this site")
	return company


def _accounts(company):
	eur = frappe.db.get_value(
		"Account",
		{"company": company, "account_currency": "EUR", "is_group": 0, "account_type": "Bank"},
		"name",
	)
	usd = frappe.db.get_value(
		"Account",
		{"company": company, "account_currency": "USD", "is_group": 0},
		"name",
	)
	irr_bank = frappe.db.get_value(
		"Account",
		{"company": company, "account_currency": "IRR", "is_group": 0, "account_type": "Bank"},
		"name",
	)
	gain = frappe.db.get_value("Company", company, "unrealized_exchange_gain_loss_account") or frappe.db.get_value(
		"Company", company, "exchange_gain_loss_account"
	)
	cost_center = frappe.db.get_value("Cost Center", {"company": company, "is_group": 0}, "name")
	department = frappe.db.get_value("Department", {"company": company}, "name")
	return {
		"eur": eur,
		"usd": usd,
		"irr_bank": irr_bank,
		"gain": gain,
		"cost_center": cost_center,
		"department": department,
	}


class TestRoundingContractsV5842(unittest.TestCase):
	def test_version(self):
		self.assertEqual(__version__, "5.8.42")

	def test_half_up_products(self):
		self.assertEqual(round_currency(1566261702.25, "IRR"), 1566261702)
		self.assertEqual(round_currency(10.50, "IRR"), 11)
		self.assertEqual(round_currency(10.75, "IRR"), 11)
		self.assertEqual(round_currency(10.25, "IRR"), 10)
		self.assertEqual(round_currency(EUR_QTY * NEW_RATE, "IRR"), EXPECTED_NEW_BALANCE)

	def test_err_rounding_recomputes_gain_from_rounded_balances(self):
		row = AttrDict(
			balance_in_account_currency=EUR_QTY,
			new_balance_in_account_currency=EUR_QTY,
			current_exchange_rate=OLD_RATE,
			new_exchange_rate=NEW_RATE,
			balance_in_base_currency=EXPECTED_OLD_BALANCE + 0.25,
			new_balance_in_base_currency=EXPECTED_NEW_BALANCE + 0.25,
			gain_loss=EXPECTED_GAIN + 0.25,
			zero_balance=0,
		)
		doc = AttrDict(
			doctype="Exchange Rate Revaluation",
			company="IRR-CO",
			accounts=[row],
			gain_loss_booked=0,
			gain_loss_unbooked=0,
			total_gain_loss=0,
		)
		with patch(
			"erpnext_extensions.iran_accounting.exchange_rate_revaluation.is_irr_company",
			return_value=True,
		), patch(
			"erpnext_extensions.iran_accounting.exchange_rate_revaluation.get_company_currency",
			return_value="IRR",
		):
			round_irr_exchange_rate_revaluation(doc)
		self.assertEqual(row.balance_in_account_currency, EUR_QTY)
		self.assertEqual(row.new_exchange_rate, NEW_RATE)
		self.assertEqual(row.balance_in_base_currency, EXPECTED_OLD_BALANCE)
		self.assertEqual(row.new_balance_in_base_currency, EXPECTED_NEW_BALANCE)
		self.assertEqual(row.gain_loss, EXPECTED_GAIN)
		self.assertEqual(doc.total_gain_loss, EXPECTED_GAIN)
		self.assertEqual(doc.gain_loss_unbooked, EXPECTED_GAIN)

	def test_err_zero_balance_rounds_existing_gain_loss(self):
		row = AttrDict(
			balance_in_account_currency=0,
			new_balance_in_account_currency=0,
			balance_in_base_currency=100.75,
			new_balance_in_base_currency=0,
			gain_loss=-100.75,
			zero_balance=1,
			new_exchange_rate=0,
		)
		doc = AttrDict(
			doctype="Exchange Rate Revaluation",
			company="IRR-CO",
			accounts=[row],
		)
		with patch(
			"erpnext_extensions.iran_accounting.exchange_rate_revaluation.is_irr_company",
			return_value=True,
		), patch(
			"erpnext_extensions.iran_accounting.exchange_rate_revaluation.get_company_currency",
			return_value="IRR",
		):
			round_irr_exchange_rate_revaluation(doc)
		self.assertEqual(row.balance_in_base_currency, 101)
		self.assertEqual(row.gain_loss, -101)
		self.assertEqual(doc.gain_loss_booked, -101)
		self.assertEqual(doc.total_gain_loss, -101)

	def test_err_non_irr_company_unchanged(self):
		row = AttrDict(
			balance_in_base_currency=10.25,
			new_balance_in_base_currency=11.75,
			gain_loss=1.50,
			zero_balance=0,
			balance_in_account_currency=5.15,
		)
		doc = AttrDict(doctype="Exchange Rate Revaluation", company="USD-CO", accounts=[row])
		with patch(
			"erpnext_extensions.iran_accounting.exchange_rate_revaluation.is_irr_company",
			return_value=False,
		):
			round_irr_exchange_rate_revaluation(doc)
		self.assertEqual(row.new_balance_in_base_currency, 11.75)
		self.assertEqual(row.gain_loss, 1.50)

	def test_negative_gain_loss(self):
		row = AttrDict(
			balance_in_base_currency=200.75,
			new_balance_in_base_currency=150.25,
			gain_loss=-50.50,
			zero_balance=0,
			balance_in_account_currency=1.25,
			new_exchange_rate=120.2,
		)
		doc = AttrDict(doctype="Exchange Rate Revaluation", company="IRR-CO", accounts=[row])
		with patch(
			"erpnext_extensions.iran_accounting.exchange_rate_revaluation.is_irr_company",
			return_value=True,
		), patch(
			"erpnext_extensions.iran_accounting.exchange_rate_revaluation.get_company_currency",
			return_value="IRR",
		):
			round_irr_exchange_rate_revaluation(doc)
		self.assertEqual(row.balance_in_base_currency, 201)
		self.assertEqual(row.new_balance_in_base_currency, 150)
		self.assertEqual(row.gain_loss, -51)
		self.assertEqual(row.balance_in_account_currency, 1.25)


class FakeJournalEntry:
	def __init__(self, company, voucher_type="Journal Entry", multi_currency=1):
		self.doctype = "Journal Entry"
		self.name = "TEST-JE"
		self.company = company
		self.voucher_type = voucher_type
		self.multi_currency = multi_currency
		self.accounts = []
		self.total_debit = 0
		self.total_credit = 0
		self.difference = 0

	def get(self, key, default=None):
		return getattr(self, key, default)

	def set_total_debit_credit(self):
		self.total_debit = sum(flt(row.debit) for row in self.accounts)
		self.total_credit = sum(flt(row.credit) for row in self.accounts)
		self.difference = self.total_debit - self.total_credit


class TestJournalEntryRoundingUnitV5842(unittest.TestCase):
	def _row(self, **kwargs):
		defaults = dict(
			account="ACC",
			account_currency="IRR",
			debit=0,
			credit=0,
			debit_in_account_currency=0,
			credit_in_account_currency=0,
		)
		defaults.update(kwargs)
		return AttrDict(**defaults)

	def test_manual_fx_rounding_preserves_eur(self):
		doc = FakeJournalEntry("IRR-CO")
		doc.accounts = [
			self._row(
				account="EUR-BANK",
				account_currency="EUR",
				debit=EXPECTED_NEW_BALANCE + 0.25,
				debit_in_account_currency=EUR_QTY,
			),
			self._row(
				account="IRR-BANK",
				account_currency="IRR",
				credit=EXPECTED_NEW_BALANCE + 0.25,
				credit_in_account_currency=EXPECTED_NEW_BALANCE + 0.25,
			),
		]
		with patch(
			"erpnext_extensions.iran_accounting.journal_entry.is_irr_company", return_value=True
		), patch(
			"erpnext_extensions.iran_accounting.journal_entry.get_company_currency", return_value="IRR"
		), patch(
			"erpnext_extensions.iran_accounting.journal_entry._company_gain_loss_accounts",
			return_value=set(),
		):
			round_irr_journal_entry_amounts(doc)
		self.assertEqual(doc.accounts[0].debit, EXPECTED_NEW_BALANCE)
		self.assertEqual(doc.accounts[0].debit_in_account_currency, EUR_QTY)
		self.assertEqual(doc.accounts[1].credit, EXPECTED_NEW_BALANCE)
		self.assertEqual(doc.difference, 0)

	def test_one_rial_difference_adjusts_gain_loss_row_only(self):
		doc = FakeJournalEntry("IRR-CO", voucher_type="Exchange Rate Revaluation")
		doc.accounts = [
			self._row(account="EUR-BANK", account_currency="EUR", debit=100.50, debit_in_account_currency=1),
			self._row(account="EUR-BANK", account_currency="EUR", credit=60.00, credit_in_account_currency=1),
			self._row(
				account="GAIN",
				account_currency="IRR",
				credit=40.00,
				credit_in_account_currency=40.00,
			),
		]
		with patch(
			"erpnext_extensions.iran_accounting.journal_entry.is_irr_company", return_value=True
		), patch(
			"erpnext_extensions.iran_accounting.journal_entry.get_company_currency", return_value="IRR"
		), patch(
			"erpnext_extensions.iran_accounting.journal_entry._company_gain_loss_accounts",
			return_value={"GAIN"},
		):
			round_irr_journal_entry_amounts(doc)
		# 100.50 -> 101; 60 stays 60; gain credit 40 -> 41
		self.assertEqual(doc.accounts[0].debit, 101)
		self.assertEqual(doc.accounts[1].credit, 60)
		self.assertEqual(doc.accounts[2].credit, 41)
		self.assertEqual(doc.difference, 0)

	def test_unbalanced_without_gain_loss_row_fails(self):
		doc = FakeJournalEntry("IRR-CO")
		doc.accounts = [
			self._row(account="A", debit=10.50),
			self._row(account="B", credit=10.00),
		]
		with patch(
			"erpnext_extensions.iran_accounting.journal_entry.is_irr_company", return_value=True
		), patch(
			"erpnext_extensions.iran_accounting.journal_entry.get_company_currency", return_value="IRR"
		), patch(
			"erpnext_extensions.iran_accounting.journal_entry._company_gain_loss_accounts",
			return_value=set(),
		):
			with self.assertRaises(frappe.ValidationError):
				round_irr_journal_entry_amounts(doc)

	def test_non_irr_journal_unchanged(self):
		doc = FakeJournalEntry("USD-CO")
		doc.accounts = [self._row(debit=10.25, debit_in_account_currency=10.25)]
		with patch(
			"erpnext_extensions.iran_accounting.journal_entry.is_irr_company", return_value=False
		):
			round_irr_journal_entry_amounts(doc)
		self.assertEqual(doc.accounts[0].debit, 10.25)


class TestLiveErrJeRoundingV5842(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.company = _irr_company()
		cls.acc = _accounts(cls.company)
		if not cls.acc["eur"] or not cls.acc["gain"] or not cls.acc["irr_bank"]:
			raise unittest.SkipTest("Required EUR/IRR/gain accounts are missing")
		cls.protected = {
			PROTECTED_ERR: frappe.db.get_value(
				"Exchange Rate Revaluation", PROTECTED_ERR, ["docstatus", "modified"], as_dict=True
			),
			PROTECTED_JE: frappe.db.get_value(
				"Journal Entry", PROTECTED_JE, ["docstatus", "modified"], as_dict=True
			),
			"je_debit": frappe.db.get_value(
				"Journal Entry Account", {"parent": PROTECTED_JE, "idx": 1}, "debit"
			),
		}

	@classmethod
	def tearDownClass(cls):
		err = frappe.db.get_value(
			"Exchange Rate Revaluation", PROTECTED_ERR, ["docstatus", "modified"], as_dict=True
		)
		je = frappe.db.get_value("Journal Entry", PROTECTED_JE, ["docstatus", "modified"], as_dict=True)
		debit = frappe.db.get_value("Journal Entry Account", {"parent": PROTECTED_JE, "idx": 1}, "debit")
		assert err == cls.protected[PROTECTED_ERR]
		assert je == cls.protected[PROTECTED_JE]
		assert flt(debit) == flt(cls.protected["je_debit"])

	def setUp(self):
		self._created = []

	def tearDown(self):
		protected = {PROTECTED_ERR, PROTECTED_JE}
		for doctype, name in list(self._created):
			if doctype != "Exchange Rate Revaluation" or not name:
				continue
			linked = frappe.get_all(
				"Journal Entry Account",
				filters={"reference_type": "Exchange Rate Revaluation", "reference_name": name},
				pluck="parent",
			)
			for je_name in set(linked):
				if je_name not in protected and ("Journal Entry", je_name) not in self._created:
					self._created.append(("Journal Entry", je_name))

		for doctype, name in reversed(self._created):
			if not name or name in protected or not frappe.db.exists(doctype, name):
				continue
			doc = frappe.get_doc(doctype, name)
			if doc.docstatus == 1:
				doc.cancel()
			try:
				frappe.delete_doc(doctype, name, force=1, ignore_permissions=True)
			except frappe.DoesNotExistError:
				# Isolated benches can miss optional apps used only by delete feed comments.
				if frappe.db.exists(doctype, name):
					raise
		frappe.db.commit()

	def _track(self, doc):
		self._created.append((doc.doctype, doc.name))
		return doc

	def _err_row(self, currency, qty, old_base, new_base, gain, rate, zero=0, current_rate=None):
		account = self.acc["eur"] if currency == "EUR" else (self.acc["usd"] or self.acc["eur"])
		return {
			"account": account,
			"account_currency": currency,
			"balance_in_account_currency": qty,
			"new_balance_in_account_currency": 0 if zero else qty,
			"balance_in_base_currency": old_base,
			"new_balance_in_base_currency": new_base,
			"gain_loss": gain,
			"current_exchange_rate": current_rate if current_rate is not None else rate,
			"new_exchange_rate": 0 if zero else rate,
			"zero_balance": zero,
		}

	def _insert_err(self, rows):
		doc = frappe.new_doc("Exchange Rate Revaluation")
		doc.company = self.company
		doc.posting_date = nowdate()
		doc.rounding_loss_allowance = 0.05
		for row in rows:
			doc.append("accounts", row)
		doc.insert()
		return self._track(doc)

	def test_eur_err_save_reload_whole_rials(self):
		doc = self._insert_err(
			[
				self._err_row(
					"EUR",
					EUR_QTY,
					EXPECTED_OLD_BALANCE,
					EXPECTED_NEW_BALANCE + 0.25,
					EXPECTED_GAIN,
					NEW_RATE,
					current_rate=OLD_RATE,
				)
			]
		)
		reloaded = frappe.get_doc("Exchange Rate Revaluation", doc.name)
		row = reloaded.accounts[0]
		self.assertEqual(flt(row.balance_in_account_currency), EUR_QTY)
		self.assertEqual(flt(row.new_balance_in_account_currency), EUR_QTY)
		self.assertEqual(flt(row.new_exchange_rate), NEW_RATE)
		self.assertEqual(flt(row.new_balance_in_base_currency), EXPECTED_NEW_BALANCE)
		self.assertEqual(flt(row.gain_loss), EXPECTED_GAIN)
		self.assertEqual(flt(reloaded.total_gain_loss), EXPECTED_GAIN)
		self.assertEqual(flt(row.new_balance_in_base_currency), flt(row.balance_in_base_currency) + flt(row.gain_loss))

	def test_usd_err_half_and_negative_gain(self):
		if not self.acc["usd"]:
			self.skipTest("No USD account")
		doc = self._insert_err(
			[
				self._err_row("USD", 10.50, 2000.75, 1500.25, -500.50, 142.857),
			]
		)
		row = frappe.get_doc("Exchange Rate Revaluation", doc.name).accounts[0]
		self.assertEqual(flt(row.balance_in_account_currency), 10.50)
		self.assertEqual(flt(row.balance_in_base_currency), 2001)
		self.assertEqual(flt(row.new_balance_in_base_currency), 1500)
		self.assertEqual(flt(row.gain_loss), -501)

	def test_zero_balance_err(self):
		doc = self._insert_err(
			[
				self._err_row("EUR", 0, 80.75, 0, -80.75, 0, zero=1),
			]
		)
		reloaded = frappe.get_doc("Exchange Rate Revaluation", doc.name)
		row = reloaded.accounts[0]
		self.assertEqual(flt(row.balance_in_base_currency), 81)
		self.assertEqual(flt(row.gain_loss), -81)
		self.assertEqual(flt(reloaded.gain_loss_booked), -81)
		self.assertEqual(flt(reloaded.total_gain_loss), -81)

	def _manual_fx_je(self, debit_company_amount=None):
		je = frappe.new_doc("Journal Entry")
		je.voucher_type = "Bank Entry"
		je.company = self.company
		je.posting_date = nowdate()
		je.multi_currency = 1
		je.append(
			"accounts",
			{
				"account": self.acc["eur"],
				"debit_in_account_currency": EUR_QTY,
				"exchange_rate": NEW_RATE,
				"cost_center": self.acc["cost_center"],
				"department": self.acc["department"],
			},
		)
		je.append(
			"accounts",
			{
				"account": self.acc["irr_bank"],
				"credit_in_account_currency": debit_company_amount or EXPECTED_NEW_BALANCE,
				"exchange_rate": 1,
				"cost_center": self.acc["cost_center"],
				"department": self.acc["department"],
			},
		)
		je.insert()
		return self._track(je)

	def test_manual_fx_je_save_reload_and_eur_precision(self):
		je = self._manual_fx_je()
		reloaded = frappe.get_doc("Journal Entry", je.name)
		self.assertEqual(flt(reloaded.accounts[0].debit_in_account_currency), EUR_QTY)
		self.assertEqual(flt(reloaded.accounts[0].debit), EXPECTED_NEW_BALANCE)
		self.assertEqual(flt(reloaded.accounts[1].credit), EXPECTED_NEW_BALANCE)
		self.assertEqual(flt(reloaded.total_debit), EXPECTED_NEW_BALANCE)
		self.assertEqual(flt(reloaded.difference), 0)

	def test_exchange_gain_or_loss_je_rounding(self):
		je = frappe.new_doc("Journal Entry")
		je.voucher_type = "Exchange Gain Or Loss"
		je.company = self.company
		je.posting_date = nowdate()
		je.multi_currency = 1
		je.append(
			"accounts",
			{
				"account": self.acc["eur"],
				"debit_in_account_currency": EUR_QTY,
				"debit": EXPECTED_NEW_BALANCE + 0.25,
				"exchange_rate": NEW_RATE,
				"cost_center": self.acc["cost_center"],
				"department": self.acc["department"],
			},
		)
		je.append(
			"accounts",
			{
				"account": self.acc["gain"],
				"credit_in_account_currency": EXPECTED_NEW_BALANCE + 0.25,
				"credit": EXPECTED_NEW_BALANCE + 0.25,
				"exchange_rate": 1,
				"cost_center": self.acc["cost_center"],
				"department": self.acc["department"],
			},
		)
		je.insert()
		self._track(je)
		reloaded = frappe.get_doc("Journal Entry", je.name)
		self.assertEqual(flt(reloaded.accounts[0].debit), EXPECTED_NEW_BALANCE)
		self.assertEqual(flt(reloaded.accounts[0].debit_in_account_currency), EUR_QTY)
		self.assertEqual(flt(reloaded.accounts[1].credit), EXPECTED_NEW_BALANCE)
		self.assertEqual(flt(reloaded.difference), 0)

	def test_revaluation_je_generation_and_gl(self):
		err = self._insert_err(
			[
				self._err_row(
					"EUR",
					EUR_QTY,
					EXPECTED_OLD_BALANCE,
					EXPECTED_NEW_BALANCE + 0.25,
					EXPECTED_GAIN,
					NEW_RATE,
					current_rate=OLD_RATE,
				)
			]
		)
		err.submit()
		result = err.make_jv_entries()
		je_name = result.get("revaluation_jv")
		self.assertTrue(je_name)
		je = frappe.get_doc("Journal Entry", je_name)
		self._track(je)
		self.assertEqual(flt(je.accounts[0].debit_in_account_currency), EUR_QTY)
		self.assertEqual(flt(je.accounts[0].debit), EXPECTED_NEW_BALANCE)
		self.assertEqual(flt(je.accounts[1].credit), EXPECTED_OLD_BALANCE)
		self.assertEqual(flt(je.accounts[2].credit), EXPECTED_GAIN)
		self.assertEqual(flt(je.difference), 0)
		for row in je.accounts:
			row.cost_center = self.acc["cost_center"]
			row.department = self.acc["department"]
		je.save()
		je.submit()
		gl = frappe.get_all(
			"GL Entry",
			filters={"voucher_type": "Journal Entry", "voucher_no": je.name, "is_cancelled": 0},
			fields=["debit", "credit", "debit_in_account_currency", "account_currency"],
		)
		self.assertTrue(gl)
		self.assertEqual(sum(flt(r.debit) for r in gl), EXPECTED_NEW_BALANCE)
		self.assertEqual(sum(flt(r.credit) for r in gl), EXPECTED_NEW_BALANCE)
		eur_gl = [r for r in gl if r.account_currency == "EUR"]
		self.assertTrue(any(flt(r.debit_in_account_currency) == EUR_QTY for r in eur_gl))
		for row in gl:
			self.assertEqual(flt(row.debit), round_currency(row.debit, "IRR"))
			self.assertEqual(flt(row.credit), round_currency(row.credit, "IRR"))

		from erpnext.accounts.doctype.journal_entry.journal_entry import make_reverse_journal_entry

		reversal = make_reverse_journal_entry(je.name)
		reversal.posting_date = nowdate()
		reversal.save()
		self._track(reversal)
		self.assertEqual(flt(reversal.accounts[0].credit), EXPECTED_NEW_BALANCE)
		self.assertEqual(flt(reversal.accounts[0].credit_in_account_currency), EUR_QTY)
		self.assertEqual(flt(reversal.difference), 0)

		je.cancel()
		err.cancel()

	def test_half_up_live_journal_products(self):
		for amount, expected in ((10.25, 10), (10.50, 11), (10.75, 11)):
			je = frappe.new_doc("Journal Entry")
			je.voucher_type = "Journal Entry"
			je.company = self.company
			je.posting_date = nowdate()
			je.append(
				"accounts",
				{
					"account": self.acc["irr_bank"],
					"debit_in_account_currency": amount,
					"exchange_rate": 1,
					"cost_center": self.acc["cost_center"],
					"department": self.acc["department"],
				},
			)
			je.append(
				"accounts",
				{
					"account": self.acc["gain"],
					"credit_in_account_currency": amount,
					"exchange_rate": 1,
					"cost_center": self.acc["cost_center"],
					"department": self.acc["department"],
				},
			)
			je.insert()
			self._track(je)
			reloaded = frappe.get_doc("Journal Entry", je.name)
			self.assertEqual(flt(reloaded.accounts[0].debit), expected)
			self.assertEqual(flt(reloaded.accounts[1].credit), expected)
			self.assertEqual(flt(reloaded.difference), 0)

	def test_desk_refresh_matches_saved_whole_rials_and_submit_stays_available(self):
		je = self._manual_fx_je()
		reloaded = frappe.get_doc("Journal Entry", je.name)
		client_debit = flt(EUR_QTY * NEW_RATE, 0)
		self.assertEqual(flt(reloaded.accounts[0].debit_in_account_currency), EUR_QTY)
		self.assertEqual(flt(reloaded.accounts[0].debit), EXPECTED_NEW_BALANCE)
		self.assertEqual(flt(reloaded.accounts[0].debit), client_debit)
		self.assertEqual(reloaded.docstatus, 0)
		self.assertEqual(flt(reloaded.difference), 0)
		self.assertTrue(frappe.has_permission("Journal Entry", "submit", reloaded))

		err = self._insert_err(
			[
				self._err_row(
					"EUR",
					EUR_QTY,
					EXPECTED_OLD_BALANCE,
					EXPECTED_NEW_BALANCE + 0.25,
					EXPECTED_GAIN,
					NEW_RATE,
					current_rate=OLD_RATE,
				)
			]
		)
		err_reloaded = frappe.get_doc("Exchange Rate Revaluation", err.name)
		self.assertEqual(flt(err_reloaded.accounts[0].new_balance_in_base_currency), client_debit)
		self.assertEqual(err_reloaded.docstatus, 0)
		self.assertTrue(frappe.has_permission("Exchange Rate Revaluation", "submit", err_reloaded))

	def test_zero_balance_revaluation_journal(self):
		err = self._insert_err(
			[
				self._err_row("EUR", 0, 80.75, 0, -80.75, 0, zero=1),
			]
		)
		err.submit()
		result = err.make_jv_entries()
		je_name = result.get("zero_balance_jv")
		self.assertTrue(je_name)
		je = frappe.get_doc("Journal Entry", je_name)
		self._track(je)
		self.assertEqual(je.voucher_type, "Exchange Gain Or Loss")
		for row in je.accounts:
			if row.account_currency == "EUR":
				self.assertEqual(flt(row.debit_in_account_currency) or flt(row.credit_in_account_currency), 0)
			self.assertEqual(flt(row.debit), round_currency(row.debit, "IRR"))
			self.assertEqual(flt(row.credit), round_currency(row.credit, "IRR"))
		self.assertEqual(flt(je.difference), 0)
		err.cancel()
