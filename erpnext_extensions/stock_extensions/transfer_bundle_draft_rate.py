# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Keep leftover draft bundles out of the transfer rate (temporary ERPNext fix).

``SerialandBatchBundle.get_transfer_rates`` values the inward leg of a transfer at the
rate its outward leg left at. ERPNext (seen on 16.63 and 16.64) reads every outward bundle
of the row that is not cancelled, drafts included. A draft left over from an earlier save
has rate 0. When it is read last, a Repost Item Valuation writes rate 0 and amount 0 to the
submitted inward bundle, while its Stock Ledger Entry keeps the right value.

The wrapper keeps the Core result and only recomputes it from the submitted bundles when
the row has both submitted and draft outward bundles.

Upstream issue: ERPNext #72799.
REMOVE once the installed ERPNext filters the drafts itself. ``apply_patch`` already skips
such a version, and versions without ``get_transfer_rates``.
"""

from __future__ import annotations

import inspect

import frappe
from frappe.utils import flt

MARKER = "_ext_transfer_bundle_draft_rate"


def core_handles_drafts(fn) -> bool:
	"""True when Core already looks at the docstatus of the outward bundles."""
	try:
		return "docstatus" in inspect.getsource(fn)
	except (OSError, TypeError):
		return False


def make_get_transfer_rates_wrapper(original):
	def get_transfer_rates(self) -> dict:
		rates = original(self)
		if not rates:
			return rates

		bundles = frappe.get_all(
			"Serial and Batch Bundle",
			filters={
				"voucher_type": self.voucher_type,
				"voucher_detail_no": self.voucher_detail_no,
				"item_code": self.item_code,
				"type_of_transaction": "Outward",
				"is_cancelled": 0,
			},
			fields=["name", "docstatus"],
		)
		submitted = [d.name for d in bundles if d.docstatus == 1]
		if not submitted or len(submitted) == len(bundles):
			return rates

		added_cost_per_unit = flt(self.get_transfer_added_cost_per_unit())
		return {
			(d.serial_no, d.batch_no): flt(d.incoming_rate) + added_cost_per_unit
			for d in frappe.get_all(
				"Serial and Batch Entry",
				filters={"parent": ("in", submitted)},
				fields=["serial_no", "batch_no", "incoming_rate"],
			)
		}

	setattr(get_transfer_rates, MARKER, True)
	return get_transfer_rates


def apply_patch() -> bool:
	"""Install the wrapper once. Returns True when it is active."""
	from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
		SerialandBatchBundle,
	)

	live = getattr(SerialandBatchBundle, "get_transfer_rates", None)
	if live is None:
		return False
	if getattr(live, MARKER, False):
		return True
	if core_handles_drafts(live):
		return False

	SerialandBatchBundle.get_transfer_rates = make_get_transfer_rates_wrapper(live)
	return True
