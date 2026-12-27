# Copyright (c) 2026, ERPNext Extensions contributors
"""IRR whole-rial rounding for Exchange Rate Revaluation."""

from __future__ import annotations

from frappe.utils import flt

from erpnext_extensions.iran_accounting.rounding import (
	get_company_currency,
	is_irr_company,
	round_currency,
)

IRR_BASE_FIELDS = (
	"balance_in_base_currency",
	"new_balance_in_base_currency",
	"gain_loss",
)


def round_irr_exchange_rate_revaluation(doc, method=None) -> None:
	"""Round IRR company-currency amounts on Exchange Rate Revaluation.

	Foreign-currency balances and exchange rates are left unchanged. Gain/loss
	for non-zero-balance rows is recomputed from the rounded base balances so
	parent totals stay consistent with the child rows.
	"""
	if getattr(doc, "doctype", None) != "Exchange Rate Revaluation":
		return
	if not doc.company or not is_irr_company(doc.company):
		return

	currency = get_company_currency(doc.company)
	for row in doc.get("accounts") or []:
		_round_revaluation_row(row, currency)
	_recalculate_parent_totals(doc, currency)


def before_submit_exchange_rate_revaluation(doc, method=None) -> None:
	round_irr_exchange_rate_revaluation(doc, method)


def _round_revaluation_row(row, currency: str) -> None:
	if row.get("balance_in_base_currency") is not None:
		row.balance_in_base_currency = round_currency(row.balance_in_base_currency, currency)
	if row.get("new_balance_in_base_currency") is not None:
		row.new_balance_in_base_currency = round_currency(row.new_balance_in_base_currency, currency)

	if row.get("zero_balance"):
		if row.get("gain_loss") is not None:
			row.gain_loss = round_currency(row.gain_loss, currency)
		return

	row.gain_loss = round_currency(
		flt(row.new_balance_in_base_currency) - flt(row.balance_in_base_currency),
		currency,
	)


def _recalculate_parent_totals(doc, currency: str) -> None:
	gain_loss_booked = 0
	gain_loss_unbooked = 0
	total_gain_loss = 0
	for row in doc.get("accounts") or []:
		gain_loss = round_currency(row.get("gain_loss") or 0, currency)
		row.gain_loss = gain_loss
		total_gain_loss += gain_loss
		if row.get("zero_balance"):
			gain_loss_booked += gain_loss
		else:
			gain_loss_unbooked += gain_loss

	doc.gain_loss_booked = round_currency(gain_loss_booked, currency)
	doc.gain_loss_unbooked = round_currency(gain_loss_unbooked, currency)
	doc.total_gain_loss = round_currency(total_gain_loss, currency)
