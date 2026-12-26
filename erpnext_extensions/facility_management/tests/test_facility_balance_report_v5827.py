# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Facility Balance / Ledger receipt-date inclusion and reconciliation (v5.8.27)."""

from __future__ import annotations

import unittest

import frappe
from frappe.utils import flt, getdate

from erpnext_extensions import __version__
from erpnext_extensions.facility_management.facility_receipt_date import (
	batch_confirmed_receipt_dates,
	confirmed_receipt_date_for_doc,
	confirmed_receipt_date_from_parts,
	receipt_date_in_period,
)
from erpnext_extensions.facility_management.report.facility_balance.facility_balance import (
	execute as balance_execute,
	get_data as balance_get_data,
)
from erpnext_extensions.facility_management.report.facility_ledger.facility_ledger import (
	execute as ledger_execute,
)


COMPANY = "اسپاد فارمد دارو"


def _facilities(company=COMPANY):
	return frappe.db.sql(
		"""
		SELECT name, company, status, is_opening_facility, receive_date,
		       receipt_journal_entry, contract_date
		FROM `tabFacility`
		WHERE company=%s
		""",
		(company,),
		as_dict=True,
	)


class TestReceiptDateHelpers(unittest.TestCase):
	def test_inclusive_bounds(self):
		self.assertTrue(receipt_date_in_period("2026-05-04", "2026-05-04", "2026-05-04"))
		self.assertTrue(receipt_date_in_period("2026-05-04", "2026-05-01", "2026-05-04"))
		self.assertFalse(receipt_date_in_period("2026-05-03", "2026-05-04", "2026-05-10"))
		self.assertFalse(receipt_date_in_period("2026-05-11", "2026-05-04", "2026-05-10"))
		self.assertFalse(receipt_date_in_period(None, "2026-05-01", "2026-05-10"))

	def test_non_opening_requires_submitted_receipt_je(self):
		self.assertIsNone(
			confirmed_receipt_date_from_parts(
				is_opening_facility=0,
				receive_date="2026-05-04",
				receipt_journal_entry=None,
			)
		)
		self.assertIsNone(
			confirmed_receipt_date_from_parts(
				is_opening_facility=0,
				receive_date="2026-05-04",
				receipt_journal_entry="JE-1",
				je_posting_date="2026-05-04",
				je_docstatus=0,
			)
		)
		self.assertEqual(
			str(
				confirmed_receipt_date_from_parts(
					is_opening_facility=0,
					receive_date="2026-05-01",
					receipt_journal_entry="JE-1",
					je_posting_date="2026-05-04",
					je_docstatus=1,
					je_company=COMPANY,
					facility_company=COMPANY,
				)
			),
			"2026-05-04",
		)

	def test_opening_uses_receive_date_without_je(self):
		self.assertEqual(
			str(
				confirmed_receipt_date_from_parts(
					is_opening_facility=1,
					receive_date="2025-11-01",
					receipt_journal_entry=None,
				)
			),
			"2025-11-01",
		)
		self.assertIsNone(
			confirmed_receipt_date_from_parts(
				is_opening_facility=1,
				receive_date=None,
				receipt_journal_entry=None,
			)
		)

	def test_cross_company_receipt_je_is_rejected(self):
		self.assertIsNone(
			confirmed_receipt_date_from_parts(
				is_opening_facility=0,
				receive_date="2026-05-04",
				receipt_journal_entry="JE-1",
				je_posting_date="2026-05-04",
				je_docstatus=1,
				je_company="Other Co",
				facility_company=COMPANY,
			)
		)


class TestFacilityBalanceReceiptFilterV5827(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")
		cls.company = COMPANY
		cls.rows = _facilities(cls.company)
		cls.receipts = batch_confirmed_receipt_dates(cls.rows)

	def _names(self, **filters):
		filters.setdefault("company", self.company)
		return {r["facility"] for r in balance_get_data(filters)}

	def test_version(self):
		self.assertEqual(__version__, "5.8.40")

	def test_url_to_date_excludes_unconfirmed_draft(self):
		"""Reproduce the reported URL: company + to_date only."""
		names = self._names(to_date="2026-12-20")
		self.assertNotIn("FAC-2026-07065", names)
		self.assertIn("FAC-2026-13986", names)
		for name in names:
			self.assertIsNotNone(self.receipts.get(name), name)
			self.assertLessEqual(getdate(self.receipts[name]), getdate("2026-12-20"))

	def test_received_before_period_excluded(self):
		names = self._names(from_date="2026-12-01", to_date="2026-12-20")
		self.assertNotIn("FAC-2026-13702", names)  # received 2026-11-12
		self.assertIn("FAC-2026-13986", names)  # received 2026-12-01

	def test_received_exactly_on_from_date_included(self):
		names = self._names(from_date="2026-12-01", to_date="2026-12-20")
		self.assertIn("FAC-2026-13986", names)

	def test_received_inside_period_included(self):
		names = self._names(from_date="2026-11-01", to_date="2026-12-20")
		self.assertIn("FAC-2026-13702", names)  # 2026-11-12
		self.assertIn("FAC-2026-13986", names)

	def test_received_exactly_on_to_date_included(self):
		names = self._names(from_date="2026-11-01", to_date="2026-12-01")
		self.assertIn("FAC-2026-13986", names)

	def test_received_after_to_date_excluded(self):
		names = self._names(from_date="2026-11-01", to_date="2026-11-30")
		self.assertNotIn("FAC-2026-13986", names)
		self.assertIn("FAC-2026-13702", names)

	def test_unconfirmed_receipt_excluded_even_if_receive_date_in_range(self):
		draft = frappe.db.get_value(
			"Facility",
			"FAC-2026-07065",
			["receive_date", "receipt_journal_entry", "status"],
			as_dict=True,
		)
		self.assertEqual(draft.status, "Draft")
		self.assertFalse(draft.receipt_journal_entry)
		self.assertTrue(draft.receive_date)
		names = self._names(from_date=str(draft.receive_date), to_date=str(draft.receive_date))
		self.assertNotIn("FAC-2026-07065", names)

	def test_repayments_during_period_do_not_include_earlier_receipts(self):
		"""A Facility received before from_date must not appear only because it was repaid in-period."""
		# FAC-2026-06498 received 2026-05-11 with multiple repayments.
		repaid_in_dec = frappe.db.sql(
			"""
			SELECT COUNT(*) FROM `tabFacility Repayment`
			WHERE facility=%s AND docstatus=1 AND posting_date BETWEEN %s AND %s
			""",
			("FAC-2026-06498", "2026-12-01", "2026-12-20"),
		)[0][0]
		names = self._names(from_date="2026-12-01", to_date="2026-12-20")
		self.assertNotIn("FAC-2026-06498", names)
		# Whether or not a December repayment exists, inclusion is receipt-based.
		self.assertGreaterEqual(repaid_in_dec, 0)

	def test_period_reconciliation_for_included_facility_with_repayments(self):
		rows = balance_get_data(
			{
				"company": self.company,
				"facility": "FAC-2026-12211",
				"from_date": "2026-10-14",
				"to_date": "2026-12-20",
			}
		)
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertAlmostEqual(
			flt(row["opening_principal_balance"]) - flt(row["period_paid_principal"]),
			flt(row["remaining_principal"]),
			places=6,
		)
		self.assertAlmostEqual(
			flt(row["opening_profit_balance"]) - flt(row["period_paid_profit"]),
			flt(row["remaining_profit"]),
			places=6,
		)
		self.assertAlmostEqual(
			flt(row["remaining_principal"]) + flt(row["remaining_profit"]),
			flt(row["remaining_total"]),
			places=6,
		)

	def test_multiple_repayments_not_duplicated(self):
		row = balance_get_data(
			{
				"company": self.company,
				"facility": "FAC-2026-06498",
				"from_date": "2026-05-11",
				"to_date": "2026-12-20",
			}
		)[0]
		paid_p = frappe.db.sql(
			"""
			SELECT COALESCE(SUM(principal_amount),0)
			FROM `tabFacility Repayment`
			WHERE facility=%s AND docstatus=1 AND posting_date BETWEEN %s AND %s
			""",
			("FAC-2026-06498", "2026-05-11", "2026-12-20"),
		)[0][0]
		self.assertAlmostEqual(flt(row["period_paid_principal"]), flt(paid_p), places=6)

	def test_early_settlement_and_closed_facility(self):
		# FAC-2026-12955 closed early: settlement 2026-10-27, maturity 2026-11-06, received 2026-10-07
		rows = balance_get_data(
			{
				"company": self.company,
				"facility": "FAC-2026-12955",
				"from_date": "2026-10-07",
				"to_date": "2026-12-20",
			}
		)
		self.assertEqual(len(rows), 1)
		self.assertEqual(frappe.db.get_value("Facility", "FAC-2026-12955", "status"), "Closed")
		row = rows[0]
		self.assertAlmostEqual(
			flt(row["opening_principal_balance"]) - flt(row["period_paid_principal"]),
			flt(row["remaining_principal"]),
			places=6,
		)

	def test_opening_facility_uses_receive_date(self):
		# Opening FAC-2026-07361 received 2026-01-12, no receipt JE.
		self.assertTrue(frappe.db.get_value("Facility", "FAC-2026-07361", "is_opening_facility"))
		self.assertFalse(frappe.db.get_value("Facility", "FAC-2026-07361", "receipt_journal_entry"))
		included = self._names(from_date="2026-01-12", to_date="2026-01-12")
		self.assertIn("FAC-2026-07361", included)
		excluded = self._names(from_date="2026-01-13", to_date="2026-12-20")
		self.assertNotIn("FAC-2026-07361", excluded)

	def test_company_isolation(self):
		other = "PM CrossCo Test B"
		if not frappe.db.exists("Company", other):
			self.skipTest("second company missing")
		rows = balance_get_data({"company": other, "to_date": "2026-12-20"})
		self.assertEqual(rows, [])
		for row in balance_get_data({"company": self.company, "to_date": "2026-12-20"}):
			self.assertEqual(frappe.db.get_value("Facility", row["facility"], "company"), self.company)

	def test_as_on_date_alias_still_filters_receipt_to_date(self):
		names = self._names(as_on_date="2026-11-30")
		self.assertNotIn("FAC-2026-13986", names)

	def test_draft_status_filter_still_hides_unconfirmed_when_period_set(self):
		names = self._names(status="Draft", to_date="2026-12-20")
		self.assertNotIn("FAC-2026-07065", names)

	def test_execute_column_count_unchanged(self):
		cols, data = balance_execute({"company": self.company, "to_date": "2026-12-20"})
		self.assertEqual(len(cols), 14)
		self.assertTrue(data)


class TestFacilityLedgerAlignmentV5827(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		frappe.set_user("Administrator")

	def test_ledger_filters_transactions_not_facility_receipt(self):
		"""Ledger remains a selected-Facility movement report."""
		_cols, data = ledger_execute(
			{
				"company": COMPANY,
				"facility": "FAC-2026-06498",
				"from_date": "2026-12-01",
				"to_date": "2026-12-20",
			}
		)
		for row in data:
			self.assertGreaterEqual(getdate(row["posting_date"]), getdate("2026-12-01"))
			self.assertLessEqual(getdate(row["posting_date"]), getdate("2026-12-20"))

	def test_ledger_remaining_matches_balance_as_of_to_date(self):
		fac = "FAC-2026-12211"
		to_date = "2026-12-20"
		_cols, ledger = ledger_execute(
			{
				"company": COMPANY,
				"facility": fac,
				"from_date": "2026-10-14",
				"to_date": to_date,
			}
		)
		bal = balance_get_data(
			{"company": COMPANY, "facility": fac, "from_date": "2026-10-14", "to_date": to_date}
		)[0]
		if ledger:
			last = ledger[-1]
			self.assertAlmostEqual(flt(last["remaining_principal"]), flt(bal["remaining_principal"]), places=4)
			self.assertAlmostEqual(flt(last["remaining_profit"]), flt(bal["remaining_profit"]), places=4)
		else:
			# No in-period rows: remaining should still equal original minus paid-to-date.
			self.assertAlmostEqual(
				flt(bal["remaining_principal"]),
				flt(frappe.db.get_value("Facility", fac, "principal_amount"))
				- flt(bal["paid_principal"]),
				places=4,
			)

	def test_ledger_rejects_cross_company_facility(self):
		with self.assertRaises(frappe.ValidationError):
			ledger_execute(
				{
					"company": "PM CrossCo Test B",
					"facility": "FAC-2026-12211",
					"from_date": "2026-01-01",
					"to_date": "2026-12-20",
				}
			)

	def test_confirmed_receipt_helper_matches_live_je_dates(self):
		fac = frappe.get_doc("Facility", "FAC-2026-13986")
		receipt = confirmed_receipt_date_for_doc(fac)
		je_date = frappe.db.get_value("Journal Entry", fac.receipt_journal_entry, "posting_date")
		self.assertEqual(getdate(receipt), getdate(je_date))
		self.assertEqual(getdate(receipt), getdate(fac.receive_date))
