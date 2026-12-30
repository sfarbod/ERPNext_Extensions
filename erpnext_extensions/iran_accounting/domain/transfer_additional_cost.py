# Copyright (c) 2026, ERPNext Extensions contributors
"""IRR stock transfers that carry Additional Costs (ERPNext 16.64.1).

ERPNext copies ``amount`` (basic + additional cost) onto both header totals, so
``value_difference`` is 0 even though the transfer adds value to inventory. The
ledgers record the cost once, on the target leg:

* outgoing SLE = -(row.amount - row.additional_cost), the value that left the source
* incoming SLE = row.amount (``stock_ledger.get_outward_leg_value`` + additional cost)
* sum of SLE = sum of additional cost = credit on the Additional Cost accounts

Only the transfer purposes in ``ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES`` are handled.
"""

from __future__ import annotations

from collections import defaultdict

import frappe
from frappe.utils import flt

from erpnext_extensions.iran_accounting.domain.currency import (
	get_company_currency,
	is_irr_company,
	round_currency,
)
from erpnext_extensions.iran_accounting.zero_value_transfer import ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES


def transfer_has_additional_cost(doc) -> bool:
	"""True when a transfer declares, or has allocated, any Additional Cost.

	Individual cost lines are inspected because lines that cancel each other out
	leave ``total_additional_costs`` at 0.
	"""
	if doc.purpose not in ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES:
		return False
	return any(flt(cost.base_amount) for cost in doc.get("additional_costs") or []) or any(
		flt(row.get("additional_cost")) for row in doc.get("items") or []
	)


def outgoing_leg_additional_cost(row, actual_qty: float, purpose: str | None) -> float:
	"""Additional cost held in ``row.amount`` that never left the source warehouse.

	0 for every leg except the outgoing leg of a two-warehouse transfer row.
	"""
	if purpose not in ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES or flt(actual_qty) >= 0:
		return 0.0
	if not (row.get("s_warehouse") and row.get("t_warehouse")):
		return 0.0
	return flt(row.get("additional_cost"))


def additional_cost_by_account(doc) -> dict[str, float]:
	"""Whole-rial Additional Cost per expense account."""
	ccy = get_company_currency(doc.company)
	costs = defaultdict(float)
	for cost in doc.get("additional_costs") or []:
		costs[cost.expense_account] += flt(cost.base_amount)
	return {account: flt(round_currency(amount, ccy)) for account, amount in costs.items()}


def split_additional_cost_in_whole_rials(doc, split: list[tuple]) -> list[tuple]:
	"""Re-split Core's shares so whole-rial rows still add up to the cost.

	Core splits at field precision (2 decimals). Rounding those shares to rials
	turns 200 over three equal rows into 3 x 67 = 201. Core's own running-total
	split at 0 decimals keeps the rows and the expense accounts equal to the cost.
	"""
	if not split or doc.purpose not in ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES:
		return split
	if not is_irr_company(doc.company):
		return split

	from erpnext.stock.doctype.stock_entry.stock_entry import split_by_weights

	incoming_items, basis, total_basis = doc.get_additional_cost_allocation()
	weights = [flt(row.get(basis)) / total_basis for row in incoming_items]
	shares = {
		(id(row), account): share
		for account, cost in additional_cost_by_account(doc).items()
		for row, share in zip(incoming_items, split_by_weights(cost, weights, 0), strict=True)
	}
	# A foreign-currency expense account keeps Core's split of its own-currency amount.
	return [
		(row, account, shares[id(row), account] if amount == base_amount else amount, shares[id(row), account])
		for row, account, amount, base_amount in split
	]


def collect_transfer_additional_cost_failures(doc, gl_rows: list[dict] | None) -> list[str]:
	"""Exact document -> SLE -> GL relationship for a transfer with Additional Cost.

	The per-leg SLE amounts are checked by ``assert_stock_entry_row_sle_mirror``.
	Pass ``gl_rows=None`` to skip the GL checks (voucher not submitted).
	"""
	label = f"{doc.doctype} {doc.name}"
	failures = []

	costs = additional_cost_by_account(doc)
	for cost in doc.get("additional_costs") or []:
		if flt(cost.base_amount) < 0:
			failures.append(
				f"{label}: transfer additional cost must not be negative "
				f"(row {cost.idx} account={cost.expense_account} amount={cost.base_amount})"
			)
		if flt(cost.base_amount) and not cost.expense_account:
			failures.append(f"{label}: transfer additional cost row {cost.idx} has no expense account")
	for row in doc.get("items") or []:
		if flt(row.get("additional_cost")) < 0:
			failures.append(f"{label} row {row.idx}: additional_cost {row.additional_cost} is negative")

	total_cost = sum(costs.values())
	allocated = sum(flt(row.get("additional_cost")) for row in doc.get("items") or [])
	if allocated != total_cost:
		failures.append(f"{label}: sum of row.additional_cost {allocated} != additional costs {total_cost}")
	if flt(doc.value_difference):
		failures.append(f"{label}: transfer value_difference must be 0, got {doc.value_difference}")

	sles = frappe.get_all(
		"Stock Ledger Entry",
		filters={"voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0},
		fields=["name", "voucher_detail_no", "actual_qty", "stock_value_difference"],
	)
	sle_sum = sum(flt(sle.stock_value_difference) for sle in sles)
	incoming = sum(flt(sle.stock_value_difference) for sle in sles if flt(sle.actual_qty) > 0)
	row_amounts = sum(flt(row.amount) for row in doc.get("items") or [])
	if sle_sum != total_cost:
		failures.append(f"{label}: transfer SLE net {sle_sum} != additional costs {total_cost}")
	if incoming != row_amounts:
		failures.append(f"{label}: transfer incoming SLE {incoming} != sum of row.amount {row_amounts}")

	if gl_rows is not None:
		failures.extend(_collect_gl_failures(doc, label, sles, costs, gl_rows))
	return failures


def _collect_gl_failures(doc, label: str, sles: list, costs: dict[str, float], gl_rows: list[dict]) -> list[str]:
	"""Compare every GL account with the SLE legs and cost lines that own it.

	``expected`` holds the largest gross value each side may carry. Netting legs of
	one account is allowed; posting anything twice exceeds the bound even when the
	duplicate cancels itself out.
	"""
	expected = defaultdict(lambda: {"debit": 0.0, "credit": 0.0})
	rows = {row.name: row for row in doc.get("items") or []}
	account_map = doc.get_inventory_account_map()
	failures = []

	for sle in sles:
		row = rows.get(sle.voucher_detail_no)
		if not row:
			failures.append(f"{label}: SLE {sle.name} has no matching Stock Entry row")
			continue
		side = "t_warehouse" if flt(sle.actual_qty) > 0 else "s_warehouse"
		account = doc.get_inventory_account_dict(row, account_map, warehouse_field=side).get("account")
		value = flt(sle.stock_value_difference)
		expected[account]["debit" if value > 0 else "credit"] += abs(value)
	for account, cost in costs.items():
		expected[account]["credit" if cost > 0 else "debit"] += abs(cost)

	posted = defaultdict(lambda: {"debit": 0.0, "credit": 0.0})
	for gl in gl_rows:
		posted[gl.get("account")]["debit"] += flt(gl.get("debit"))
		posted[gl.get("account")]["credit"] += flt(gl.get("credit"))

	debit = sum(p["debit"] for p in posted.values())
	credit = sum(p["credit"] for p in posted.values())
	if debit != credit:
		failures.append(f"{label}: GL debit {debit} != credit {credit}")

	for account in sorted(set(expected) | set(posted), key=str):
		exp, act = expected[account], posted[account]
		exp_net, act_net = exp["debit"] - exp["credit"], act["debit"] - act["credit"]
		if act_net != exp_net:
			failures.append(f"{label}: GL net {act_net} on {account} != expected {exp_net}")
		elif act["debit"] > exp["debit"] or act["credit"] > exp["credit"]:
			failures.append(
				f"{label}: unexpected or duplicate GL on {account}: debit/credit {act['debit']}/{act['credit']} "
				f"exceeds expected {exp['debit']}/{exp['credit']}"
			)
	return failures
