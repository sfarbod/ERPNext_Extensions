# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Authoritative Iran whole-number ADS amount normalization & life-final balancing.

LOCKED (v5.3.29):
- Every persisted ADS ``depreciation_amount`` for IRR companies is whole IRR.
- Cumulative rounding residual is absorbed ONLY by the life-final schedule row.
- The final row itself must remain whole IRR.
- Do not use Python ``round()`` — use ``to_depr_amount`` / ``round_currency(..., 0)``.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import frappe
from frappe import _

from erpnext_extensions.asset_usage_depreciation.services.accounting_amounts import (
	as_money_decimal,
	to_depr_amount,
)
from erpnext_extensions.iran_accounting.domain.currency import get_company_currency, is_irr_currency


def company_requires_whole_ads(company: str | None) -> bool:
	if not company:
		return False
	return is_irr_currency(get_company_currency(company))


def authoritative_depreciable_total(asset_doc, fb_row) -> int:
	"""Whole-IRR depreciable total aligned with ERPNext schedule economics.

	ERPNext sizes ADS rows from Finance Book ``value_after_depreciation`` minus
	salvage (see StraightLineMethod / daily prorata). After Asset Value
	Adjustment the carrying value diverges from ``net_purchase_amount``, so the
	legacy purchase-cost formula undershoots upward revaluations and produces a
	negative life-final balancing installment.

	At inception ``value_after_depreciation == net_purchase - opening``, so this
	equals the historical ``net_purchase - opening - salvage`` identity.
	"""
	raw = as_money_decimal(fb_row.value_after_depreciation) - as_money_decimal(
		fb_row.expected_value_after_useful_life
	)
	return to_depr_amount(raw)


def is_whole_irr_amount(value: Any) -> bool:
	amount = as_money_decimal(value)
	return amount == Decimal(to_depr_amount(amount))


def normalize_full_schedule_amounts(
	rows: list[dict[str, Any]],
	*,
	depreciable_total: int,
	opening_accumulated: float | int = 0,
) -> list[dict[str, Any]]:
	"""Normalize an entire (unposted) schedule: round 1..N-1, balance on life-final row N."""
	if not rows:
		return rows

	total = to_depr_amount(depreciable_total)
	if total < 0:
		frappe.throw(_("Depreciable total cannot be negative ({0}).").format(total))

	n = len(rows)
	if n == 1:
		rows[0]["depreciation_amount"] = total
	else:
		running = 0
		for i in range(n - 1):
			amt = to_depr_amount(rows[i].get("depreciation_amount"))
			if amt < 0:
				frappe.throw(
					_("Rounded depreciation amount for {0} is negative.").format(
						rows[i].get("schedule_date")
					)
				)
			rows[i]["depreciation_amount"] = amt
			running += amt
		final_amt = total - running
		if final_amt < 0:
			# Independent HALF_UP rounding can overshoot by a few rials.
			# Absorb the residual backward from the last non-final row so the
			# life-final installment stays non-negative and the total is preserved.
			deficit = -final_amt
			for i in range(n - 2, -1, -1):
				if deficit <= 0:
					break
				reducible = min(deficit, int(rows[i]["depreciation_amount"]))
				rows[i]["depreciation_amount"] = int(rows[i]["depreciation_amount"]) - reducible
				deficit -= reducible
			final_amt = 0 if deficit == 0 else total - sum(int(r["depreciation_amount"]) for r in rows[:-1])
			if final_amt < 0:
				frappe.throw(
					_(
						"Life-final balancing installment would be negative ({0}). "
						"Check schedule economics / salvage."
					).format(final_amt)
				)
		# final_amt is integer by construction (int - int)
		rows[n - 1]["depreciation_amount"] = int(final_amt)

	_recompute_accumulated(rows, opening_accumulated)
	assert_schedule_whole_and_balanced(rows, total)
	return rows


def normalize_unposted_tail(
	rows: list[dict[str, Any]],
	*,
	remaining_depreciable: int,
	opening_accumulated: float | int = 0,
	allow_incomplete: bool = False,
) -> list[dict[str, Any]]:
	"""Normalize unposted rows only; life-final unposted row absorbs residual.

	Posted rows keep exact stored amounts. Remaining budget is
	``remaining_depreciable`` (typically FB value_after_depreciation - salvage),
	already whole via ``to_depr_amount``.
	"""
	target = to_depr_amount(remaining_depreciable)
	unposted = [r for r in rows if not r.get("journal_entry")]
	if not unposted:
		if abs(target) > 0 and not allow_incomplete:
			frappe.throw(
				_("No unposted rows available to allocate remaining depreciable value {0}.").format(
					target
				)
			)
		_recompute_accumulated(rows, opening_accumulated)
		return rows

	if allow_incomplete:
		for row in unposted:
			row["depreciation_amount"] = to_depr_amount(row.get("depreciation_amount"))
		total = sum(to_depr_amount(r["depreciation_amount"]) for r in unposted)
		if total > target:
			frappe.throw(
				_("Usage replan would depreciate below salvage value (unposted {0} > remaining {1}).").format(
					total, target
				)
			)
		_recompute_accumulated(rows, opening_accumulated)
		return rows

	if len(unposted) == 1:
		unposted[0]["depreciation_amount"] = target
	else:
		running = 0
		for row in unposted[:-1]:
			amt = to_depr_amount(row.get("depreciation_amount"))
			if amt < 0:
				frappe.throw(
					_("Rounded depreciation amount for {0} is negative.").format(row.get("schedule_date"))
				)
			row["depreciation_amount"] = amt
			running += amt
		final_amt = target - running
		if final_amt < 0:
			# Independent HALF_UP rounding of earlier unposted rows can overshoot
			# the remaining whole-IRR budget by a few rials. Absorb that residual
			# backward so the life-final unposted row stays non-negative.
			deficit = -final_amt
			for row in reversed(unposted[:-1]):
				if deficit <= 0:
					break
				reducible = min(deficit, int(row["depreciation_amount"]))
				row["depreciation_amount"] = int(row["depreciation_amount"]) - reducible
				deficit -= reducible
			running = sum(int(row["depreciation_amount"]) for row in unposted[:-1])
			final_amt = target - running
			if final_amt < 0:
				frappe.throw(_("Salvage / residual balancing produced a negative depreciation amount."))
		unposted[-1]["depreciation_amount"] = int(final_amt)

	_recompute_accumulated(rows, opening_accumulated)
	for row in unposted:
		if not is_whole_irr_amount(row["depreciation_amount"]):
			frappe.throw(
				_("Unposted depreciation amount {0} on {1} is not whole IRR.").format(
					row["depreciation_amount"], row.get("schedule_date")
				)
			)
	return rows


def posted_depreciation_debit(journal_entry: str | None, asset: str | None) -> int | None:
	"""Return the submitted depreciation debit for Asset on a Journal Entry."""
	if not journal_entry or not asset:
		return None
	if not frappe.db.exists("Journal Entry", journal_entry):
		return None
	if frappe.db.get_value("Journal Entry", journal_entry, "docstatus") != 1:
		return None
	rows = frappe.db.sql(
		"""
		select jea.debit
		from `tabJournal Entry Account` jea
		inner join `tabAccount` acc on acc.name = jea.account
		where jea.parent = %s
		  and jea.reference_type = 'Asset'
		  and jea.reference_name = %s
		  and ifnull(jea.debit, 0) > 0
		  and acc.root_type = 'Expense'
		""",
		(journal_entry, asset),
	)
	if not rows:
		return None
	total = Decimal("0")
	for (debit,) in rows:
		total += as_money_decimal(debit)
	return to_depr_amount(total)


def align_posted_rows_to_journal_entries(rows: list[dict[str, Any]], asset: str | None) -> None:
	"""Set posted IRR schedule amounts to the submitted Journal Entry debit."""
	for row in rows:
		je_name = row.get("journal_entry")
		if not je_name:
			continue
		posted = posted_depreciation_debit(je_name, asset)
		if posted is None:
			# Keep a whole-IRR posted amount when the Journal Entry cannot be read.
			row["depreciation_amount"] = to_depr_amount(row.get("depreciation_amount"))
			continue
		row["depreciation_amount"] = posted


def _recompute_accumulated(rows: list[dict[str, Any]], opening_accumulated: float | int) -> None:
	accum = to_depr_amount(opening_accumulated)
	for row in rows:
		accum = accum + to_depr_amount(row.get("depreciation_amount"))
		row["accumulated_depreciation_amount"] = accum


def assert_schedule_whole_and_balanced(rows: list[dict[str, Any]], depreciable_total: int) -> None:
	total = to_depr_amount(depreciable_total)
	running = 0
	for row in rows:
		amt = row.get("depreciation_amount")
		if not is_whole_irr_amount(amt):
			frappe.throw(
				_("ADS depreciation_amount {0} on {1} is not whole IRR.").format(
					amt, row.get("schedule_date")
				)
			)
		running += to_depr_amount(amt)
		accum = row.get("accumulated_depreciation_amount")
		if accum is not None and not is_whole_irr_amount(accum):
			frappe.throw(
				_("ADS accumulated_depreciation_amount {0} on {1} is not whole IRR.").format(
					accum, row.get("schedule_date")
				)
			)
	if running != total:
		frappe.throw(
			_("ADS schedule sum {0} does not equal depreciable total {1}.").format(running, total)
		)


def normalize_ads_document(doc) -> None:
	"""Mutate an Asset Depreciation Schedule document in-place before submit/save."""
	company = None
	asset_name = getattr(doc, "asset", None)
	if asset_name:
		company = frappe.db.get_value("Asset", asset_name, "company")
	if not company_requires_whole_ads(company):
		return

	schedule = list(doc.get("depreciation_schedule") or [])
	if not schedule:
		return

	asset = frappe.get_doc("Asset", asset_name)
	fb = None
	for row in asset.get("finance_books") or []:
		if cint_eq(row.idx, getattr(doc, "finance_book_id", None)) or (
			(row.finance_book or None) == (getattr(doc, "finance_book", None) or None)
		):
			fb = row
			break
	if fb is None and asset.get("finance_books"):
		fb = asset.finance_books[0]
	if fb is None:
		return

	rows = [
		{
			"schedule_date": r.schedule_date,
			"depreciation_amount": r.depreciation_amount,
			"accumulated_depreciation_amount": r.accumulated_depreciation_amount,
			"journal_entry": r.journal_entry,
			"_row": r,
		}
		for r in schedule
	]

	opening = to_depr_amount(asset.opening_accumulated_depreciation)
	if any(item.get("journal_entry") for item in rows):
		# Posted rows must match the submitted Journal Entry. Unposted tail is
		# then balanced to remaining carrying value after salvage.
		align_posted_rows_to_journal_entries(rows, asset_name)
		remaining = to_depr_amount(
			as_money_decimal(fb.value_after_depreciation)
			- as_money_decimal(fb.expected_value_after_useful_life)
		)
		has_unposted = any(not item.get("journal_entry") for item in rows)
		normalize_unposted_tail(
			rows,
			remaining_depreciable=remaining,
			opening_accumulated=opening,
			# Fully booked schedules cannot absorb a 1-2 IRR carrying residual
			# without changing a submitted Journal Entry amount.
			allow_incomplete=not has_unposted,
		)
	else:
		total = authoritative_depreciable_total(asset, fb)
		normalize_full_schedule_amounts(
			rows,
			depreciable_total=total,
			opening_accumulated=opening,
		)

	for item in rows:
		row = item["_row"]
		row.depreciation_amount = item["depreciation_amount"]
		row.accumulated_depreciation_amount = item["accumulated_depreciation_amount"]


def cint_eq(a, b) -> bool:
	try:
		return int(a or 0) == int(b or 0)
	except (TypeError, ValueError):
		return False
