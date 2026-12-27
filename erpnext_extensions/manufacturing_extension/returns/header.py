# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Finished Good Quantity of a component return.

ERPNext subtracts it from the Job Card's transferred quantity and refuses more than the returned
components cover (``validate_returned_fg_qty_within_job_card``). Returning surplus material must not
lower it, and neither must it drop below what the card has already made.
"""

from __future__ import annotations

from collections import defaultdict

import frappe
from frappe.utils import cint, flt

from erpnext_extensions.manufacturing_extension.common import TRANSFER, is_linked_corrective, job_card_header


def returned_fg_qty(card, returned: dict[str, float]) -> float:
	"""``returned`` is the stock quantity per Job Card Item name; ``card`` is the Job Card document."""
	header_qty = flt(card.transferred_qty)
	covered = 0.0
	still_covered = None
	for row in card.items:
		transferred, required = flt(row.transferred_qty), flt(row.required_qty)
		qty = flt(returned.get(row.name))
		if transferred <= 0:
			continue
		covered = max(covered, header_qty * qty / transferred)
		if required > 0:
			covers = flt(card.for_quantity) * (transferred - qty) / required
		elif qty:
			# a substitute has no plan of its own, so its transferred quantity stands for the header
			covers = header_qty * (transferred - qty) / transferred
		else:
			continue
		still_covered = covers if still_covered is None else min(still_covered, covers)

	if still_covered is None:
		return 0.0
	made = flt(card.manufactured_qty) + flt(card.get_consumed_process_loss())
	qty = min(header_qty - max(still_covered, made), covered)
	precision = frappe.get_precision("Stock Entry", "fg_completed_qty")
	return min(max(flt(qty, precision), 0.0), max(header_qty, 0.0))


def set_return_header(doc) -> None:
	"""Keep the header right when the user edits the rows of a return from a submitted card."""
	if doc.purpose != TRANSFER or not cint(doc.is_return) or not doc.job_card:
		return
	header = job_card_header(doc)
	# corrective and disassembly cards count their main input instead
	if not header or header.docstatus != 1 or is_linked_corrective(header):
		return
	returned = defaultdict(float)
	for row in doc.items:
		if row.job_card_item:
			returned[row.job_card_item] += flt(row.qty) * flt(row.conversion_factor or 1)
	doc.fg_completed_qty = returned_fg_qty(frappe.get_doc("Job Card", doc.job_card), returned)
