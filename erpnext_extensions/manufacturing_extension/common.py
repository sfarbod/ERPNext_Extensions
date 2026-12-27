# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Small helpers shared by the features."""

from __future__ import annotations

import frappe
from frappe.utils import cint, flt, get_datetime

TOLERANCE = 0.000001
TRANSFER = "Material Transfer for Manufacture"


def same_qty(first, second) -> bool:
	return abs(flt(first) - flt(second)) <= TOLERANCE


def is_whole_number_uom(uom: str | None) -> bool:
	return bool(uom and cint(frappe.get_cached_value("UOM", uom, "must_be_whole_number")))


def posting_datetime(doc):
	return get_datetime(f"{doc.posting_date} {doc.posting_time or '00:00:00'}")


def is_linked_corrective(job_card) -> bool:
	"""Corrective or disassembly card on semi-finished goods; those flows keep their own checks."""
	return bool(
		job_card
		and cint(job_card.get("is_corrective_job_card"))
		and job_card.get("finished_good")
		and job_card.get("for_job_card")
	)


def job_card_header(stock_entry):
	"""The entry's Job Card header, read once per document instead of loading the card in each rule."""
	name = stock_entry.get("job_card")
	if not name:
		return None
	cached = stock_entry.flags.get("mfg_job_card_header")
	if not cached or cached.name != name:
		cached = frappe.db.get_value(
			"Job Card",
			name,
			[
				"name",
				"docstatus",
				"work_order",
				"company",
				"is_corrective_job_card",
				"for_job_card",
				"finished_good",
				"custom_disassembly_job_card",
				"total_completed_qty",
				"manufactured_qty",
				"wip_warehouse",
			],
			as_dict=True,
		)
		stock_entry.flags.mfg_job_card_header = cached
	return cached


def lock(doctype: str, name: str | None) -> None:
	if name:
		frappe.db.get_value(doctype, name, "name", for_update=True)


# Comment prefix written by the Job Card quantity editor; Manufacture drafts older than it are refused.
# Earlier editors wrote V1 and V2, so readers match the part before the number.
EDIT_MARKER_PREFIX = "JC-EDIT-V"
EDIT_MARKER = f"{EDIT_MARKER_PREFIX}3"


def throw_rtl(message: str, title: str) -> None:
	"""Persian messages need an explicit direction: Frappe strips plain ``dir`` styling from dialogs."""
	message = message.replace("<p>", "<p>\u2067").replace("</p>", "\u2069</p>")
	frappe.throw(
		'<table width="100%" dir="rtl"><tbody><tr><td align="right" dir="rtl">'
		f"{message}</td></tr></tbody></table>",
		title=f'<div dir="rtl" style="text-align:right;">{title}</div>',
	)
