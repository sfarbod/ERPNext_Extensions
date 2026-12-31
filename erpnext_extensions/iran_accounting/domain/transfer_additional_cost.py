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
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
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


def split_by_weights(amount: float, weights: list[float], precision: int) -> list[float]:
	"""Running-total split. Uses Core when present; ERPNext 16.60 has no helper."""
	try:
		from erpnext.stock.doctype.stock_entry.stock_entry import split_by_weights as core_split
	except ImportError:
		core_split = None
	if core_split:
		return core_split(amount, weights, precision)

	shares, previous_total, cumulative_weight = [], 0.0, 0.0
	for weight in weights:
		cumulative_weight += weight
		total = flt(amount * cumulative_weight, precision)
		shares.append(flt(total - previous_total, precision))
		previous_total = total
	return shares


def legacy_additional_cost_split(doc) -> list[tuple]:
	"""16.64-shaped Additional Cost split for ERPNext 16.60, which has no Core method.

	ERPNext 16.60 still allocates Additional Cost through
	``get_additional_cost_allocation``. The 5.9 transfer ledger contract always
	reads ``get_additional_cost_split``, so this rebuilds the same
	``(row, account, amount, base_amount)`` tuples from the 16.60 allocation.
	"""
	incoming_items, basis, total_basis = doc.get_additional_cost_allocation()
	if not total_basis:
		return []

	precision = incoming_items[0].precision("additional_cost")
	weights = [flt(d.get(basis)) / total_basis for d in incoming_items]
	costs: dict[str, tuple[float, float]] = {}
	for cost in doc.get("additional_costs") or []:
		amount, base_amount = costs.get(cost.expense_account, (0.0, 0.0))
		costs[cost.expense_account] = (amount + flt(cost.amount), base_amount + flt(cost.base_amount))

	split = []
	for account, (amount, base_amount) in costs.items():
		amounts = split_by_weights(amount, weights, precision)
		base_amounts = split_by_weights(base_amount, weights, precision)
		for row, row_amount, row_base_amount in zip(incoming_items, amounts, base_amounts, strict=True):
			split.append((row, account, row_amount, row_base_amount))
	return split


def additional_cost_split(doc) -> list[tuple]:
	"""Return Core or 16.60-compatible Additional Cost shares for a Stock Entry."""
	method = getattr(doc, "get_additional_cost_split", None)
	if callable(method):
		return method()
	return split_additional_cost_in_whole_rials(doc, legacy_additional_cost_split(doc))


def core_has_native_additional_cost_split() -> bool:
	"""True when installed ERPNext Core defines StockEntry.get_additional_cost_split.

	ERPNext 16.64+ has the method. ERPNext 16.60 does not. Inspect the Core class
	source so a later extension shim is not mistaken for Core.
	"""
	import inspect

	from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry

	return "def get_additional_cost_split" in inspect.getsource(StockEntry)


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

	incoming_items, basis, total_basis = doc.get_additional_cost_allocation()
	weights = [flt(row.get(basis)) / total_basis for row in incoming_items]
	shares = {
		(id(row), account): share
		for account, cost in additional_cost_by_account(doc).items()
		for row, share in zip(incoming_items, split_by_weights(cost, weights, 0), strict=True)
	}
	# A foreign-currency expense account keeps Core's split of its own-currency amount.
	return [
		(
			row,
			account,
			shares[id(row), account] if amount == base_amount else amount,
			shares[id(row), account],
		)
		for row, account, amount, base_amount in split
	]


def collect_transfer_gl_failures(doc) -> list[str]:
	"""Exact GL debit and credit for a submitted transfer, with or without Additional Cost.

	Built from the active stock ledger, so a same-account transfer expects no
	stock posting and a different-account transfer expects each leg on its own
	account. Additional Cost credits are included only when the document has them.
	"""
	label = f"{doc.doctype} {doc.name}"
	sles = frappe.get_all(
		"Stock Ledger Entry",
		filters={"voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0},
		fields=["name", "voucher_detail_no", "actual_qty", "stock_value_difference", "project"],
	)
	costs = additional_cost_by_account(doc) if transfer_has_additional_cost(doc) else {}
	return _collect_gl_failures(doc, label, sles, costs)


def collect_transfer_additional_cost_failures(doc, check_gl: bool = True) -> list[str]:
	"""Exact document -> SLE -> GL relationship for a transfer with Additional Cost.

	The per-leg SLE amounts are checked by ``assert_stock_entry_row_sle_mirror``.
	Pass ``check_gl=False`` for a voucher that is not submitted.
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

	if not core_has_native_additional_cost_split():
		# ERPNext 16.60 allocates Additional Cost proportionally and can round
		# the row/SLE totals away from the declared cost. Keep that Core posting.
		# The 16.64 exact document/SLE/GL contract runs only when Core itself
		# provides get_additional_cost_split.
		if check_gl and doc.docstatus == 1:
			gl_rows = frappe.get_all(
				"GL Entry",
				filters={"voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0},
				fields=["debit", "credit"],
			)
			debit = sum(flt(row.debit) for row in gl_rows)
			credit = sum(flt(row.credit) for row in gl_rows)
			if debit != credit:
				failures.append(f"{label}: 16.60 transfer GL debit {debit} != credit {credit}")
		return failures

	total_cost = sum(costs.values())
	allocated = sum(flt(row.get("additional_cost")) for row in doc.get("items") or [])
	if allocated != total_cost:
		failures.append(f"{label}: sum of row.additional_cost {allocated} != additional costs {total_cost}")
	if flt(doc.value_difference):
		failures.append(f"{label}: transfer value_difference must be 0, got {doc.value_difference}")

	sles = frappe.get_all(
		"Stock Ledger Entry",
		filters={"voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0},
		fields=["name", "voucher_detail_no", "actual_qty", "stock_value_difference", "project"],
	)
	sle_sum = sum(flt(sle.stock_value_difference) for sle in sles)
	incoming = sum(flt(sle.stock_value_difference) for sle in sles if flt(sle.actual_qty) > 0)
	row_amounts = sum(flt(row.amount) for row in doc.get("items") or [])
	if sle_sum != total_cost:
		failures.append(f"{label}: transfer SLE net {sle_sum} != additional costs {total_cost}")
	if incoming != row_amounts:
		failures.append(f"{label}: transfer incoming SLE {incoming} != sum of row.amount {row_amounts}")

	if check_gl:
		failures.extend(collect_transfer_gl_failures(doc))
	return failures


def _posting_key(leg, dimensions: list[str]) -> tuple:
	"""Account and accounting dimensions: the fields that keep Core GL rows apart."""
	return (
		leg.get("account"),
		*(leg.get(field) or None for field in ("cost_center", "project", *dimensions)),
	)


def _expected_gl(doc, sles: list, dimensions: list[str]) -> dict[tuple, dict[str, float]]:
	"""Exact debit and credit per account and accounting dimensions.

	Same construction as Core: each SLE posts its signed value on the warehouse
	account and the opposite on the row's expense account, and each cost share
	credits the cost account and takes the same amount off the expense account.
	Legs with one key are netted, so a transfer inside one stock account expects
	only the cost on it, and a transfer between two accounts expects both legs.
	"""
	from erpnext_extensions.iran_accounting.domain.gl_cost_center_allocation import (
		distribute_gl_based_on_cost_center_allocation_irr,
	)

	account_map = doc.get_inventory_account_map()
	rows = {row.name: row for row in doc.get("items") or []}

	def leg(row, account, project=None, **amounts):
		return frappe._dict(
			{field: row.get(field) or doc.get(field) for field in dimensions},
			account=account,
			cost_center=row.get("cost_center"),
			project=project or doc.get("project"),
			company=doc.company,
			posting_date=doc.posting_date,
			**amounts,
		)

	stock_legs, cost_legs = [], []
	for sle in sles:
		row = rows[sle.voucher_detail_no]
		side = "t_warehouse" if flt(sle.actual_qty) > 0 else "s_warehouse"
		account = doc.get_inventory_account_dict(row, account_map, warehouse_field=side).get("account")
		value = flt(sle.stock_value_difference)
		project = sle.project or row.get("project")
		stock_legs.append(leg(row, account, project, debit=value))
		stock_legs.append(leg(row, row.expense_account, project, debit=-value))
	# Core posts cost shares with the document's project, not the row's.
	for row, account, _amount, base_amount in additional_cost_split(doc):
		cost_legs.append(leg(row, account, credit=flt(base_amount)))
		cost_legs.append(leg(row, row.expense_account, credit=-flt(base_amount)))

	def allocate(legs):
		return distribute_gl_based_on_cost_center_allocation_irr(legs, from_repost=True)

	stock_net = defaultdict(float)
	for entry in allocate(stock_legs):
		stock_net[_posting_key(entry, dimensions)] += flt(entry.debit)
	expected = defaultdict(lambda: {"debit": 0.0, "credit": 0.0})
	for key, net in stock_net.items():
		expected[key]["debit" if net > 0 else "credit"] = abs(net)
	for entry in allocate(cost_legs):
		expected[_posting_key(entry, dimensions)]["credit"] += flt(entry.credit)
	for amounts in expected.values():
		if amounts["credit"] < 0:
			amounts["debit"] -= amounts["credit"]
			amounts["credit"] = 0.0
	return expected


def _collect_gl_failures(doc, label: str, sles: list, costs: dict[str, float]) -> list[str]:
	"""Compare active GL debits and credits, separately, with the expected postings.

	Several GL rows may share a key as long as their totals match. Net balances are
	never compared on their own: a debit and credit pair that cancels out would pass.
	"""
	rows = {row.name for row in doc.get("items") or []}
	unmatched = [sle.name for sle in sles if sle.voucher_detail_no not in rows]
	if unmatched:
		return [f"{label}: SLE {name} has no matching Stock Entry row" for name in unmatched]

	failures = []
	split = defaultdict(float)
	for _row, account, _amount, base_amount in additional_cost_split(doc):
		split[account] += flt(base_amount)
	for account, cost in costs.items():
		if split[account] != cost:
			failures.append(f"{label}: cost split {split[account]} on {account} != additional cost {cost}")

	dimensions = get_accounting_dimensions()
	expected = _expected_gl(doc, sles, dimensions)
	posted = defaultdict(lambda: {"debit": 0.0, "credit": 0.0})
	for gl in frappe.get_all(
		"GL Entry",
		filters={"voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0},
		fields=["account", "cost_center", "project", *dimensions, "debit", "credit"],
	):
		posted[_posting_key(gl, dimensions)]["debit"] += flt(gl.debit)
		posted[_posting_key(gl, dimensions)]["credit"] += flt(gl.credit)

	debit = sum(amounts["debit"] for amounts in posted.values())
	credit = sum(amounts["credit"] for amounts in posted.values())
	if debit != credit:
		failures.append(f"{label}: GL debit {debit} != credit {credit}")

	for key in sorted(set(expected) | set(posted), key=str):
		exp, act = expected[key], posted[key]
		if exp == act:
			continue
		if not any(exp.values()):
			problem = "unexpected GL"
		elif not any(act.values()):
			problem = "missing GL"
		elif act["debit"] > exp["debit"] or act["credit"] > exp["credit"]:
			problem = "excess or duplicate GL"
		else:
			problem = "incomplete GL"
		where = " / ".join(str(part) for part in key if part)
		failures.append(
			f"{label}: {problem} on {where}: debit/credit {act['debit']}/{act['credit']}, "
			f"expected {exp['debit']}/{exp['credit']}"
		)
	return failures
