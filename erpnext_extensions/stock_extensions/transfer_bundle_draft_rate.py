# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Transfer-bundle draft filtering for ERPNext 16.64.2.

ERPNext 16.64.2 Core ``SerialandBatchBundle.get_transfer_rates`` already
filters leftover draft outward bundles (``docstatus``). The 16.60 wrap
and the ``additional_cost / transfer_qty`` fallback were removed with
16.60.0 support. ``apply_patch`` verifies the 16.64.2 Core fingerprint
and skips the wrap. It never installs a compatibility fallback.

Upstream issue: ERPNext #72799.
"""

from __future__ import annotations

import inspect

import frappe
from frappe.utils import flt

from erpnext_extensions.iran_accounting.domain.riv_rate_guard import (
	SUPPORTED_ERPNEXT_VERSION,
	source_sha256,
)

MARKER = "_ext_transfer_bundle_draft_rate"
_ATTR_ORIGINAL = "_ee_original_get_transfer_rates"
_GET_TRANSFER_RATES_SHA256 = "3575611ed400ccdd73ac19bd23e0d1da90ef2d08ade646e47b79b2e19187c0d1"


def core_handles_drafts(fn) -> bool:
	"""True when Core already looks at the docstatus of the outward bundles."""
	try:
		return "docstatus" in inspect.getsource(fn)
	except (OSError, TypeError):
		return False


def get_transfer_added_cost_per_unit(bundle) -> float:
	"""Cost a transfer row adds to each stock unit.

	ERPNext 16.64.2 exposes ``SerialandBatchBundle.get_transfer_added_cost_per_unit``.
	The 16.60 inline ``additional_cost / transfer_qty`` fallback is not used.
	"""
	getter = getattr(bundle, "get_transfer_added_cost_per_unit", None)
	if callable(getter):
		return flt(getter())
	raise RuntimeError(
		"ERPNext 16.64.2 SerialandBatchBundle.get_transfer_added_cost_per_unit is required"
	)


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

		added_cost_per_unit = get_transfer_added_cost_per_unit(self)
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
	"""Skip the wrap when Core already filters drafts. Never install a 16.60 fallback."""
	import erpnext
	from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
		SerialandBatchBundle,
	)

	live = getattr(SerialandBatchBundle, "get_transfer_rates", None)
	if live is None:
		return False
	if getattr(live, MARKER, False):
		original = getattr(SerialandBatchBundle, _ATTR_ORIGINAL, None)
		if original is not None:
			SerialandBatchBundle.get_transfer_rates = original
			live = original
		else:
			return False

	if getattr(erpnext, "__version__", "") != SUPPORTED_ERPNEXT_VERSION:
		return False
	if not core_handles_drafts(live):
		return False
	core_module = "erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle"
	if getattr(live, "__module__", "") == core_module:
		digest = source_sha256(live)
		if digest != _GET_TRANSFER_RATES_SHA256:
			raise RuntimeError(
				"ERPNext 16.64.2 SerialandBatchBundle.get_transfer_rates fingerprint "
				f"{digest} != allow-list {_GET_TRANSFER_RATES_SHA256}. "
				"Transfer-bundle wrap not installed (fail-closed)."
			)
	return False
