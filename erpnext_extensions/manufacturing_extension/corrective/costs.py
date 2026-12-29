# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Operation cost of a corrective card, booked on its own Manufacture entry."""

from __future__ import annotations

import frappe
from frappe.query_builder.functions import Sum
from frappe.utils import cint, flt


def set_missing_hour_rate(card) -> None:
	"""ERPNext takes the workstation's rate only when the workstation changes.

	A card made for the source card's own workstation, other than with the button, kept a rate of 0 and
	its Manufacture got no overhead. A rate that was entered stays.
	"""
	if card.docstatus == 2 or not cint(card.is_corrective_job_card) or flt(card.hour_rate):
		return
	if card.workstation:
		card.hour_rate = flt(frappe.get_cached_value("Workstation", card.workstation, "hour_rate"))


def add_card_cost(entry, card) -> None:
	"""Same amount ERPNext adds to the Work Order's corrective cost, split by the workstation's components."""
	amount = flt(card.total_time_in_mins) / 60 * flt(card.hour_rate)
	if amount < 0:
		frappe.throw("زمان یا نرخ ساعتی کارت اصلاحی منفی است.")
	if not amount:
		return

	from erpnext.manufacturing.doctype.bom.bom import (
		_get_operating_components,
		_split_by_component_rate,
		get_component_account,
	)

	company = frappe.get_cached_value(
		"Company", card.company, ["default_operating_cost_account", "default_currency"], as_dict=True
	)
	components = _get_operating_components(card) if card.workstation or card.workstation_type else []
	if components:
		total_rate = sum(flt(row.operating_cost) for row in components)
		shares = [
			(
				row.operating_component,
				get_component_account(row.operating_component, card.company)
				or company.default_operating_cost_account,
				share,
			)
			for row, share in zip(
				components, _split_by_component_rate(amount, components, total_rate), strict=True
			)
		]
	else:
		precision = frappe.get_precision("Landed Cost Taxes and Charges", "amount")
		shares = [(None, company.default_operating_cost_account, flt(amount, precision))]

	for component, account, share in shares:
		if not account and not component:
			frappe.throw(
				"برای ایستگاه کاری این کارت، حساب جزء هزینه پیدا نشد و حساب پیش‌فرض شرکت هم خالی است؛ "
				"تنظیمات هزینهٔ همان Workstation را بررسی کنید."
			)
		if not account:
			frappe.throw(
				f"حساب هزینه برای جزء «{component}» در شرکت «{card.company}» تعریف نشده است. حساب را در همان "
				"جزء هزینهٔ ایستگاه کاری تعیین کنید."
			)
		entry.append(
			"additional_costs",
			{
				"description": " - ".join(filter(None, ("Corrective Operation Cost", card.name, component))),
				"expense_account": account,
				"account_currency": company.default_currency,
				"exchange_rate": 1,
				"amount": share,
				"base_amount": share,
				"has_corrective_cost": 1,
				"has_operating_cost": 0,
				"operating_component": component,
			},
		)


def limit_to_unbooked_cost(entry) -> None:
	"""Keep a corrective cost from entering stock twice.

	With "Add Corrective Operation Cost in Finished Good Valuation" on, a finished good made after this
	card was submitted has already taken a share of the Work Order's corrective cost. Only the rest may
	be booked here. ERPNext counts these rows as used, so later finished goods do not take them again.
	"""
	rows = [row for row in entry.additional_costs if cint(row.has_corrective_cost)]
	booked = sum(flt(row.amount) for row in rows)
	if booked <= 0 or not cint(
		frappe.db.get_single_value(
			"Manufacturing Settings", "add_corrective_operation_cost_in_finished_good_valuation"
		)
	):
		return
	precision = rows[0].precision("amount")
	unbooked = flt(_unbooked_cost(entry.work_order), precision)
	if flt(booked - unbooked, precision) <= 0:
		return

	left = unbooked
	for position, row in enumerate(rows, start=1):
		share = flt(unbooked * flt(row.amount) / booked, precision)
		share = left if position == len(rows) else min(share, left)
		left = flt(left - share, precision)
		row.amount = share
		row.base_amount = flt(share * flt(row.exchange_rate or 1), row.precision("base_amount"))
	for row in rows:
		if not flt(row.amount):
			entry.remove(row)


def _unbooked_cost(work_order: str) -> float:
	"""Cost of all submitted corrective cards less what entries and receipts already booked.

	The total is read from the cards: the Work Order's own field is stale when the setting was turned on
	after a card was submitted.
	"""
	from erpnext.manufacturing.doctype.bom.bom import _utilised_corrective_cost

	card = frappe.qb.DocType("Job Card")
	total = (
		frappe.qb.from_(card)
		.select(Sum(card.total_time_in_mins * card.hour_rate / 60))
		.where((card.work_order == work_order) & (card.docstatus == 1) & (card.is_corrective_job_card == 1))
	).run()[0][0]
	return max(flt(total) - _utilised_corrective_cost(frappe._dict(name=work_order)), 0.0)
