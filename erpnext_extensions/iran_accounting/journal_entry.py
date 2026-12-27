# Copyright (c) 2026, ERPNext Extensions contributors
"""IRR whole-rial rounding for Journal Entry."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt

from erpnext_extensions.iran_accounting.rounding import (
	get_company_currency,
	is_irr_company,
	is_irr_currency,
	round_currency,
)


def round_irr_journal_entry_amounts(doc, method=None) -> None:
	"""Round IRR Journal Entry amounts after ERPNext company-currency conversion.

	Company-currency debit/credit are always rounded for IRR companies.
	Account-currency amounts are rounded only when the account currency is IRR.
	Foreign-currency amounts such as EUR 811.15 are preserved.
	"""
	if getattr(doc, "doctype", None) != "Journal Entry":
		return
	if not doc.company or not is_irr_company(doc.company):
		return

	company_currency = get_company_currency(doc.company)
	for row in doc.get("accounts") or []:
		_round_journal_row(row, company_currency)

	doc.set_total_debit_credit()
	_balance_one_rial_difference(doc, company_currency)
	doc.set_total_debit_credit()
	_assert_balanced_after_rounding(doc)


def before_submit_journal_entry(doc, method=None) -> None:
	round_irr_journal_entry_amounts(doc, method)


def _round_journal_row(row, company_currency: str) -> None:
	if row.get("debit") is not None:
		row.debit = round_currency(row.debit or 0, company_currency)
	if row.get("credit") is not None:
		row.credit = round_currency(row.credit or 0, company_currency)

	account_currency = row.get("account_currency") or company_currency
	if not is_irr_currency(account_currency):
		return
	if row.get("debit_in_account_currency") is not None:
		row.debit_in_account_currency = round_currency(row.debit_in_account_currency or 0, account_currency)
	if row.get("credit_in_account_currency") is not None:
		row.credit_in_account_currency = round_currency(
			row.credit_in_account_currency or 0, account_currency
		)


def _balance_one_rial_difference(doc, company_currency: str) -> None:
	difference = round_currency(flt(doc.difference), company_currency)
	if not difference:
		return
	if abs(difference) != 1:
		return

	row = _gain_loss_balancing_row(doc)
	if not row:
		return

	# difference = total_debit - total_credit. Positive difference needs more credit
	# or less debit on the existing gain/loss row.
	if flt(row.credit):
		new_credit = round_currency(flt(row.credit) + difference, company_currency)
		if new_credit < 0:
			return
		row.credit = new_credit
		if is_irr_currency(row.get("account_currency") or company_currency):
			row.credit_in_account_currency = new_credit
	elif flt(row.debit):
		new_debit = round_currency(flt(row.debit) - difference, company_currency)
		if new_debit < 0:
			return
		row.debit = new_debit
		if is_irr_currency(row.get("account_currency") or company_currency):
			row.debit_in_account_currency = new_debit


def _gain_loss_balancing_row(doc):
	accounts = _company_gain_loss_accounts(doc.company)
	if not accounts:
		return None

	candidates = [
		row
		for row in (doc.get("accounts") or [])
		if row.get("account") in accounts and (flt(row.get("debit")) or flt(row.get("credit")))
	]
	if not candidates:
		return None
	return candidates[-1]


def _company_gain_loss_accounts(company: str) -> set[str]:
	values = frappe.get_cached_value(
		"Company",
		company,
		["exchange_gain_loss_account", "unrealized_exchange_gain_loss_account"],
		as_dict=True,
	) or {}
	return {account for account in values.values() if account}


def _assert_balanced_after_rounding(doc) -> None:
	if doc.voucher_type == "Exchange Gain Or Loss" and doc.multi_currency:
		return
	if flt(doc.difference):
		frappe.throw(
			_(
				"Journal Entry {0} is not balanced after Iranian Rial rounding. Difference is {1}."
			).format(doc.name or _("new"), doc.difference),
			title=_("Unbalanced Journal Entry"),
		)
	if flt(doc.total_debit) != flt(doc.total_credit):
		frappe.throw(
			_("Journal Entry {0} total debit must equal total credit after Iranian Rial rounding.").format(
				doc.name or _("new")
			),
			title=_("Unbalanced Journal Entry"),
		)
