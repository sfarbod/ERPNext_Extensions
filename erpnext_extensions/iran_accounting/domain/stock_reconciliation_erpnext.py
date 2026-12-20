# Copyright (c) 2026, ERPNext Extensions contributors
"""ERPNext Stock Reconciliation class overrides (header / row totals)."""

from __future__ import annotations

from frappe.utils import flt

from erpnext_extensions.iran_accounting.domain.qty_rate_amount import (
	normalize_stock_reconciliation_row,
	override_difference_amount,
	sum_stock_reconciliation_amount_difference,
)

_SR_LEDGER_MONEY_FIELDS = (
	"amount",
	"current_amount",
	"amount_difference",
	"valuation_rate",
	"current_valuation_rate",
	"quantity_difference",
	"current_qty",
)


def patched_set_total_qty_and_amount(self) -> None:
	"""Replace ERPNext row totals + header; single source: iran_accounting financial rounding."""
	override_difference_amount(self)


def patched_calculate_difference_amount(self, item, item_dict) -> None:
	"""ERPNext accumulates header here during remove_items_with_no_change — disabled."""
	return


def patched_remove_items_with_no_change(self) -> None:
	"""Run ERPNext row filter; never leave header on ERPNext difference_amount accumulation."""
	StockReconciliation = self.__class__
	StockReconciliation._iran_original_remove_items_with_no_change(self)
	override_difference_amount(self)


def _persist_irr_sr_row_from_ledger(row) -> None:
	row.db_set(
		{field: row.get(field) for field in _SR_LEDGER_MONEY_FIELDS},
		update_modified=False,
	)


def _realign_irr_sr_row_after_ledger_sync(self, row) -> None:
	"""Restore IRR integer row truth after Core ``set_row_values_from_ledger``.

	ERPNext 16.60+ RIV calls ``update_rate_on_stock_reconciliation`` →
	``recalculate_difference_amount_from_ledger`` → ``set_row_values_from_ledger``.
	Core writes ``amount = flt(qty * rate, row.precision("amount"))`` and anchors
	``amount_difference`` to SLE ``stock_value_difference``. On IRR companies that
	float rewrite makes the residual classifier treat ``amount_difference`` as
	qty×rate and fail closed (Class B) during GL rebuild, before the post-repost
	pipeline can run. Re-apply Iran qty×rate integers immediately after Core.
	"""
	from erpnext_extensions.iran_accounting.domain.currency import (
		get_company_currency,
		is_irr_company,
		round_currency,
		round_monetary_rate,
	)

	if not self.get("company") or not is_irr_company(self.company):
		return

	currency = get_company_currency(self.company)
	if getattr(self, "is_adjustment_row", None) and self.is_adjustment_row(row):
		# Value-only rows keep Core qty/rate identity; integerize money only.
		if row.get("valuation_rate") not in (None, ""):
			row.valuation_rate = round_monetary_rate(row.valuation_rate, currency)
		if row.get("current_valuation_rate") not in (None, ""):
			row.current_valuation_rate = round_monetary_rate(row.current_valuation_rate, currency)
		row.amount = flt(round_currency(row.amount, currency))
		row.current_amount = flt(round_currency(row.current_amount, currency))
		row.amount_difference = flt(round_currency(row.amount_difference, currency))
		row.quantity_difference = 0.0
	else:
		normalize_stock_reconciliation_row(row, currency)

	_persist_irr_sr_row_from_ledger(row)


def _core_stock_reconciliation_cls():
	from erpnext.stock.doctype.stock_reconciliation.stock_reconciliation import StockReconciliation

	return StockReconciliation


def patched_set_row_values_from_ledger(self, row) -> None:
	"""Run Core ledger sync, then restore IRR integer row amounts before GL rebuild."""
	original = getattr(
		_core_stock_reconciliation_cls(), "_iran_original_set_row_values_from_ledger", None
	)
	if original is None:
		return
	original(self, row)
	_realign_irr_sr_row_after_ledger_sync(self, row)


def patched_recalculate_difference_amount_from_ledger(self, voucher_detail_no: str | None = None) -> None:
	"""Run Core header sync, then persist IRR integer ``difference_amount``."""
	original = getattr(
		_core_stock_reconciliation_cls(),
		"_iran_original_recalculate_difference_amount_from_ledger",
		None,
	)
	if original is None:
		return
	original(self, voucher_detail_no)

	from erpnext_extensions.iran_accounting.domain.currency import is_irr_company

	if not self.get("company") or not is_irr_company(self.company):
		return

	from erpnext.stock.valuation_adjustment import ADJUSTMENT_ENTRY

	if self.purpose == ADJUSTMENT_ENTRY:
		from erpnext_extensions.iran_accounting.domain.currency import get_company_currency, round_currency

		currency = get_company_currency(self.company)
		for item in self.get("items") or []:
			item.amount = flt(round_currency(item.amount, currency))
			item.current_amount = flt(round_currency(item.current_amount, currency))
			item.amount_difference = flt(round_currency(item.amount_difference, currency))
			_persist_irr_sr_row_from_ledger(item)
	else:
		override_difference_amount(self)
		for item in self.get("items") or []:
			_realign_irr_sr_row_after_ledger_sync(self, item)

	self.db_set(
		"difference_amount",
		sum_stock_reconciliation_amount_difference(self),
		update_modified=False,
	)
