# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Regression: transactional Title length 140 -> 300 (v5.8.32)."""

from __future__ import annotations

import unittest

import frappe
from frappe.exceptions import CharacterLengthExceededError
from frappe.utils import cint, getdate, nowdate

from erpnext_extensions.title_field_length_v5832 import (
	CORE_TITLE_LIMIT,
	TARGET_TITLE_LENGTH,
	TITLE_FIELD_TARGETS,
	assert_title_schema,
	ensure_title_field_length,
	read_varchar_length,
)

INTERNAL_TRANSFER_MAX_TITLE = CORE_TITLE_LIMIT + 3 + CORE_TITLE_LIMIT  # 283


def _title(n: int) -> str:
	return ("T" * n) if n else ""


def _company_with_bank_accounts() -> str | None:
	rows = frappe.db.sql(
		"""
		SELECT company, COUNT(*) AS cnt
		FROM `tabAccount`
		WHERE is_group = 0 AND account_type IN ('Bank', 'Cash') AND IFNULL(disabled, 0) = 0
		GROUP BY company
		HAVING COUNT(*) >= 2
		ORDER BY cnt DESC, company ASC
		""",
		as_dict=True,
	)
	return rows[0].company if rows else frappe.db.get_value("Company", {}, "name")


def _company_currency(company: str) -> str | None:
	return frappe.get_cached_value("Company", company, "default_currency")


def _leaf_accounts_without_party(company: str, limit: int = 2) -> list[str]:
	currency = _company_currency(company)
	return frappe.get_all(
		"Account",
		filters={
			"company": company,
			"is_group": 0,
			"disabled": 0,
			"account_type": ["not in", ["Receivable", "Payable"]],
			"account_currency": currency,
		},
		pluck="name",
		limit=limit,
		order_by="name asc",
	)


def _bank_parent(company: str) -> str | None:
	return (
		frappe.db.get_value(
			"Account",
			{"company": company, "account_type": "Bank", "is_group": 1},
			"name",
			order_by="lft asc",
		)
		or frappe.db.get_value(
			"Account",
			{"company": company, "is_group": 1, "root_type": "Asset"},
			"name",
			order_by="lft asc",
		)
	)


def _company_currency_bank_accounts(company: str, limit: int = 2) -> list[str]:
	currency = _company_currency(company)
	return frappe.get_all(
		"Account",
		filters={
			"company": company,
			"is_group": 0,
			"disabled": 0,
			"account_type": ["in", ["Bank", "Cash"]],
			"account_currency": currency,
		},
		pluck="name",
		limit=limit,
		order_by="name asc",
	)


class TestTitleFieldLengthV5832(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		ensure_title_field_length()
		cls.company = _company_with_bank_accounts()
		if not cls.company:
			raise unittest.SkipTest("No Company available")
		cls.accounts = _leaf_accounts_without_party(cls.company, 2)
		if len(cls.accounts) < 2:
			raise unittest.SkipTest("Need two non-party leaf accounts")
		cls.cost_center = frappe.db.get_value(
			"Cost Center", {"company": cls.company, "is_group": 0}, "name"
		)
		cls.bank_accounts = _company_currency_bank_accounts(cls.company, 2)
		cls.bank_parent = _bank_parent(cls.company)
		cls.currency = _company_currency(cls.company)
		cls.abbr = frappe.get_cached_value("Company", cls.company, "abbr")

	def setUp(self):
		frappe.set_user("Administrator")
		ensure_title_field_length()
		self._docs: list[tuple[str, str]] = []
		self._accounts: list[str] = []

	def tearDown(self):
		for doctype, name in reversed(self._docs):
			if frappe.db.exists(doctype, name):
				doc = frappe.get_doc(doctype, name)
				if cint(getattr(doc, "docstatus", 0)) == 1:
					doc.cancel()
				frappe.delete_doc(doctype, name, force=1, ignore_permissions=True)
			if frappe.db.table_exists("GL Entry"):
				frappe.db.sql("DELETE FROM `tabGL Entry` WHERE voucher_no=%s", name)
			if frappe.db.table_exists("Payment Ledger Entry"):
				frappe.db.sql("DELETE FROM `tabPayment Ledger Entry` WHERE voucher_no=%s", name)
		for account in self._accounts:
			if not frappe.db.exists("Account", account):
				continue
			if frappe.db.table_exists("GL Entry"):
				frappe.db.sql("DELETE FROM `tabGL Entry` WHERE account=%s", account)
			if frappe.db.table_exists("Payment Ledger Entry"):
				frappe.db.sql("DELETE FROM `tabPayment Ledger Entry` WHERE account=%s", account)
			try:
				frappe.delete_doc("Account", account, force=1, ignore_permissions=True)
			except Exception:
				frappe.db.set_value("Account", account, "disabled", 1, update_modified=False)
		frappe.db.commit()

	def _track(self, doctype: str, name: str) -> None:
		self._docs.append((doctype, name))

	def _make_journal_entry(self, title: str, submit: bool = False):
		je = frappe.new_doc("Journal Entry")
		je.posting_date = nowdate()
		je.company = self.company
		je.title = title
		je.voucher_type = "Journal Entry"
		for account, debit, credit in (
			(self.accounts[0], 100, 0),
			(self.accounts[1], 0, 100),
		):
			je.append(
				"accounts",
				{
					"account": account,
					"debit_in_account_currency": debit,
					"credit_in_account_currency": credit,
					"cost_center": self.cost_center,
				},
			)
		je.insert()
		self._track("Journal Entry", je.name)
		if submit:
			je.submit()
		return je

	def _make_internal_transfer(self, paid_from: str, paid_to: str, submit: bool = False):
		pe = frappe.new_doc("Payment Entry")
		pe.payment_type = "Internal Transfer"
		pe.company = self.company
		pe.posting_date = nowdate()
		pe.paid_from = paid_from
		pe.paid_to = paid_to
		pe.paid_amount = 1
		pe.received_amount = 1
		pe.source_exchange_rate = 1
		pe.target_exchange_rate = 1
		pe.reference_no = f"TITLE-5832-{frappe.generate_hash(length=6)}"
		pe.reference_date = nowdate()
		pe.insert()
		self._track("Payment Entry", pe.name)
		if submit:
			pe.submit()
		return pe

	def _make_bank_account_with_name_length(self, number: str, target_len: int) -> str:
		if not self.bank_parent:
			self.skipTest("No Bank/Asset group account available")
		prefix = f"{number} - "
		suffix = f" - {self.abbr}"
		account_name_len = target_len - len(prefix) - len(suffix)
		self.assertGreater(account_name_len, 0)
		self.assertLessEqual(account_name_len, CORE_TITLE_LIMIT)
		doc = frappe.get_doc(
			{
				"doctype": "Account",
				"account_name": "B" * account_name_len,
				"account_number": number,
				"parent_account": self.bank_parent,
				"company": self.company,
				"account_type": "Bank",
				"is_group": 0,
				"account_currency": self.currency,
			}
		)
		doc.insert()
		self._accounts.append(doc.name)
		self.assertEqual(len(doc.name), target_len)
		self.assertLessEqual(len(doc.account_name), CORE_TITLE_LIMIT)
		self.assertEqual(cint(frappe.db.get_value("Account", doc.name, "disabled")), 0)
		return doc.name

	def _prepare_invoice_for_title_save(self, doc) -> None:
		if doc.meta.has_field("remarks") and not doc.remarks:
			doc.remarks = "v5.8.32 title regression"
		posting = getdate(doc.posting_date or nowdate())
		doc.posting_date = posting
		if doc.meta.has_field("bill_date"):
			bill = getdate(doc.bill_date) if doc.bill_date else posting
			if bill > posting:
				doc.posting_date = bill
				posting = bill
			doc.bill_date = bill
			if not doc.due_date or getdate(doc.due_date) < bill:
				doc.due_date = bill
		if doc.meta.has_field("due_date") and (not doc.due_date or getdate(doc.due_date) < posting):
			doc.due_date = posting
		for row in doc.get("payment_schedule") or []:
			if not row.due_date or getdate(row.due_date) < posting:
				row.due_date = posting

	def _assert_invoice_title_save(self, doctype: str, doc) -> None:
		title = _title(200)
		self._prepare_invoice_for_title_save(doc)
		doc.title = title
		if not doc.get("name"):
			doc.insert()
		else:
			doc.save()
		self._track(doctype, doc.name)
		reloaded = frappe.get_doc(doctype, doc.name)
		self.assertEqual(reloaded.title, title)
		self.assertEqual(len(reloaded.title), 200)
		listed = frappe.get_list(
			doctype,
			filters={"name": doc.name},
			fields=["name", "title"],
			limit=1,
		)
		self.assertEqual(len(listed), 1)
		self.assertEqual(listed[0].title, title)

	def _unbilled_source(self, doctype: str) -> str | None:
		table = f"tab{doctype}"
		rows = frappe.db.sql(
			f"""
			SELECT name FROM `{table}`
			WHERE docstatus=1 AND company=%s AND IFNULL(per_billed, 0) < 100
			ORDER BY modified DESC
			LIMIT 1
			""",
			self.company,
		)
		if rows:
			return rows[0][0]
		rows = frappe.db.sql(
			f"""
			SELECT name FROM `{table}`
			WHERE docstatus=1 AND IFNULL(per_billed, 0) < 100
			ORDER BY modified DESC
			LIMIT 1
			"""
		)
		return rows[0][0] if rows else None

	def _party_for_currency(self, doctype: str, currency: str) -> str | None:
		return frappe.db.get_value(
			doctype,
			{"disabled": 0, "default_currency": ["in", [currency, "", None]]},
			"name",
		) or frappe.db.get_value(doctype, {"disabled": 0}, "name")

	def _make_sales_invoice_for_title_test(self):
		so_required = frappe.db.get_single_value("Selling Settings", "so_required") == "Yes"
		source = self._unbilled_source("Sales Order")
		if source:
			from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice

			return make_sales_invoice(source)
		if so_required:
			self.fail("Sales Order is required and no unbilled Sales Order is available")
		customer = self._party_for_currency("Customer", self.currency)
		item = frappe.db.get_value("Item", {"disabled": 0, "is_sales_item": 1, "is_stock_item": 0}, "name")
		if not customer or not item:
			self.fail("Need a Customer and non-stock sales Item to create a Sales Invoice")
		si = frappe.new_doc("Sales Invoice")
		si.company = self.company
		si.customer = customer
		si.currency = self.currency
		si.conversion_rate = 1
		si.posting_date = nowdate()
		si.append("items", {"item_code": item, "qty": 1, "rate": 1})
		return si

	def _make_purchase_invoice_for_title_test(self):
		pr_required = frappe.db.get_single_value("Buying Settings", "pr_required") == "Yes"
		po_required = frappe.db.get_single_value("Buying Settings", "po_required") == "Yes"
		pr = self._unbilled_source("Purchase Receipt")
		if pr:
			from erpnext.stock.doctype.purchase_receipt.purchase_receipt import (
				make_purchase_invoice,
			)

			return make_purchase_invoice(pr)
		po = self._unbilled_source("Purchase Order")
		if po:
			from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_invoice

			return make_purchase_invoice(po)
		if pr_required or po_required:
			self.fail("Purchase Receipt/Order is required and no unbilled source document is available")
		supplier = self._party_for_currency("Supplier", self.currency)
		item = frappe.db.get_value(
			"Item", {"disabled": 0, "is_purchase_item": 1, "is_stock_item": 0}, "name"
		)
		if not supplier or not item:
			self.fail("Need a Supplier and non-stock purchase Item to create a Purchase Invoice")
		pi = frappe.new_doc("Purchase Invoice")
		pi.company = self.company
		pi.supplier = supplier
		pi.currency = self.currency
		pi.conversion_rate = 1
		pi.posting_date = nowdate()
		pi.append("items", {"item_code": item, "qty": 1, "rate": 1})
		return pi

	def test_schema_and_metadata_are_300(self):
		for doctype, fieldname in TITLE_FIELD_TARGETS:
			if not frappe.db.exists("DocType", doctype):
				continue
			assert_title_schema(doctype, fieldname)
			self.assertEqual(read_varchar_length(f"tab{doctype}", fieldname), TARGET_TITLE_LENGTH)
			self.assertEqual(
				cint(frappe.get_meta(doctype).get_field(fieldname).length), TARGET_TITLE_LENGTH
			)

	def test_patch_is_idempotent(self):
		from erpnext_extensions.patches.post_model_sync.expand_title_field_length_v5832 import (
			execute,
		)

		execute()
		execute()
		assert_title_schema("Journal Entry")
		assert_title_schema("Payment Entry")
		dups = frappe.db.sql(
			"""
			SELECT doc_type, COUNT(*) AS cnt
			FROM `tabProperty Setter`
			WHERE field_name='title' AND property='length'
			GROUP BY doc_type
			HAVING COUNT(*) > 1
			"""
		)
		self.assertFalse(dups)

	def test_journal_entry_title_within_legacy_140(self):
		title = _title(CORE_TITLE_LIMIT)
		je = self._make_journal_entry(title)
		je.reload()
		self.assertEqual(je.title, title)
		self.assertEqual(len(je.title), CORE_TITLE_LIMIT)

	def test_journal_entry_title_exceeding_140(self):
		title = _title(CORE_TITLE_LIMIT + 1)
		je = self._make_journal_entry(title)
		reloaded = frappe.get_doc("Journal Entry", je.name)
		self.assertEqual(reloaded.title, title)
		self.assertEqual(len(reloaded.title), 141)

	def test_journal_entry_title_at_new_maximum(self):
		title = _title(TARGET_TITLE_LENGTH)
		je = self._make_journal_entry(title, submit=True)
		reloaded = frappe.get_doc("Journal Entry", je.name)
		self.assertEqual(reloaded.docstatus, 1)
		self.assertEqual(reloaded.title, title)
		self.assertEqual(len(reloaded.title), TARGET_TITLE_LENGTH)
		gl = frappe.get_all(
			"GL Entry",
			filters={"voucher_no": je.name, "is_cancelled": 0},
			fields=["account", "debit", "credit"],
		)
		self.assertEqual(len(gl), 2)

	def test_journal_entry_title_exceeding_new_maximum(self):
		with self.assertRaises(CharacterLengthExceededError):
			self._make_journal_entry(_title(TARGET_TITLE_LENGTH + 1))

	def test_existing_journal_entry_titles_are_preserved(self):
		existing = frappe.db.sql(
			"""
			SELECT name, title FROM `tabJournal Entry`
			WHERE IFNULL(title, '') != ''
			ORDER BY CHAR_LENGTH(title) DESC
			LIMIT 1
			""",
			as_dict=True,
		)
		if not existing:
			self.skipTest("No Journal Entry titles on site")
		doc = frappe.get_doc("Journal Entry", existing[0].name)
		self.assertEqual(doc.title, existing[0].title)

	def test_payment_entry_internal_transfer_title_uses_account_names(self):
		if len(self.bank_accounts) < 2:
			self.skipTest("Need two Bank/Cash accounts")
		paid_from = self.bank_accounts[0]
		paid_to = self.bank_accounts[1]
		expected = f"{paid_from} - {paid_to}"
		pe = self._make_internal_transfer(paid_from, paid_to, submit=False)
		pe.reload()
		self.assertEqual(pe.title, expected)
		self.assertEqual(len(pe.title), len(expected))
		self.assertLessEqual(len(pe.title), TARGET_TITLE_LENGTH)

	def test_payment_entry_internal_transfer_283_character_title(self):
		suffix = frappe.generate_hash(length=4).upper()
		paid_from = self._make_bank_account_with_name_length(f"T5832A{suffix}", CORE_TITLE_LIMIT)
		paid_to = self._make_bank_account_with_name_length(f"T5832B{suffix}", CORE_TITLE_LIMIT)
		self.assertEqual(len(paid_from), CORE_TITLE_LIMIT)
		self.assertEqual(len(paid_to), CORE_TITLE_LIMIT)

		expected = paid_from + " - " + paid_to
		self.assertEqual(len(expected), INTERNAL_TRANSFER_MAX_TITLE)
		self.assertEqual(INTERNAL_TRANSFER_MAX_TITLE, 283)

		pe = self._make_internal_transfer(paid_from, paid_to, submit=True)
		reloaded = frappe.get_doc("Payment Entry", pe.name)
		self.assertEqual(reloaded.docstatus, 1)
		self.assertEqual(reloaded.title, expected)
		self.assertEqual(len(reloaded.title), 283)
		self.assertEqual(frappe.db.get_value("Payment Entry", pe.name, "title"), expected)

		listed = frappe.get_list(
			"Payment Entry",
			filters={"name": pe.name, "docstatus": 1, "payment_type": "Internal Transfer"},
			fields=["name", "title", "paid_from", "paid_to", "payment_type", "docstatus"],
			limit=1,
		)
		self.assertEqual(len(listed), 1)
		self.assertEqual(listed[0].title, expected)
		self.assertEqual(len(listed[0].title), 283)
		self.assertEqual(listed[0].paid_from, paid_from)
		self.assertEqual(listed[0].paid_to, paid_to)

		gl = frappe.get_all(
			"GL Entry",
			filters={"voucher_no": pe.name, "is_cancelled": 0},
			fields=["account", "debit", "credit"],
		)
		self.assertGreaterEqual(len(gl), 2)
		by_account = {row.account: row for row in gl}
		self.assertIn(paid_from, by_account)
		self.assertIn(paid_to, by_account)
		self.assertEqual(by_account[paid_from].credit, 1)
		self.assertEqual(by_account[paid_to].debit, 1)

	def test_sales_invoice_title_regression(self):
		if not frappe.db.exists("DocType", "Sales Invoice"):
			self.skipTest("Sales Invoice missing")
		assert_title_schema("Sales Invoice")
		self.assertEqual(read_varchar_length("tabSales Invoice", "title"), TARGET_TITLE_LENGTH)
		self.assertEqual(
			cint(frappe.get_meta("Sales Invoice").get_field("title").length), TARGET_TITLE_LENGTH
		)
		si = self._make_sales_invoice_for_title_test()
		self._assert_invoice_title_save("Sales Invoice", si)

	def test_purchase_invoice_title_regression(self):
		if not frappe.db.exists("DocType", "Purchase Invoice"):
			self.skipTest("Purchase Invoice missing")
		assert_title_schema("Purchase Invoice")
		self.assertEqual(read_varchar_length("tabPurchase Invoice", "title"), TARGET_TITLE_LENGTH)
		self.assertEqual(
			cint(frappe.get_meta("Purchase Invoice").get_field("title").length), TARGET_TITLE_LENGTH
		)
		pi = self._make_purchase_invoice_for_title_test()
		self._assert_invoice_title_save("Purchase Invoice", pi)

	def test_unrelated_workspace_title_keeps_core_limit(self):
		if not frappe.db.exists("DocType", "Workspace"):
			self.skipTest("Workspace missing")
		length = read_varchar_length("tabWorkspace", "title")
		self.assertEqual(length, CORE_TITLE_LIMIT)

	def test_unrelated_account_explorer_level_title_keeps_core_limit(self):
		if not frappe.db.exists("DocType", "Account Explorer Level"):
			self.skipTest("Account Explorer Level missing")
		length = read_varchar_length("tabAccount Explorer Level", "title")
		self.assertEqual(length, CORE_TITLE_LIMIT)
		meta_length = cint(frappe.get_meta("Account Explorer Level").get_field("title").length) or CORE_TITLE_LIMIT
		self.assertEqual(meta_length, CORE_TITLE_LIMIT)


if __name__ == "__main__":
	unittest.main()
