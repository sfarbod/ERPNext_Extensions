# Copyright (c) 2026, ERPNext Extensions contributors
"""Sum Serial and Batch Entry quantities by batch number.

ERPNext ``get_batches_from_bundle()`` builds ``frappe._dict(entries)``. Duplicate
batch rows keep only the last quantity. Physical Two-Slice writes two rows for
the same batch, so return validation under-reads delivered qty.

This module replaces that helper with signed aggregation and rebinds every
already-imported consumer. Function signature and return contract stay the same.
"""

from __future__ import annotations

import sys
from functools import wraps

import frappe
from frappe.utils import flt

PATCH_FLAG = "_iran_batch_qty_aggregation"
ORIGINAL_ATTR = "_iran_original_get_batches_from_bundle"


def aggregate_batch_qty(entries) -> frappe._dict:
	"""Sum signed qty by batch, preserving first-seen batch order."""
	aggregated = frappe._dict()
	for batch_no, qty in entries or []:
		if not batch_no:
			continue
		aggregated[batch_no] = flt(aggregated.get(batch_no)) + flt(qty)
	return aggregated


def get_batches_from_bundle(serial_and_batch_bundle, batches=None):
	"""Drop-in replacement for ERPNext ``get_batches_from_bundle``."""
	if not serial_and_batch_bundle:
		return []

	filters = {"parent": serial_and_batch_bundle, "batch_no": ("is", "set")}
	if isinstance(serial_and_batch_bundle, list):
		filters = {"parent": ("in", serial_and_batch_bundle)}

	if batches:
		filters["batch_no"] = ("in", batches)

	entries = frappe.get_all(
		"Serial and Batch Entry",
		fields=["batch_no", "qty"],
		filters=filters,
		order_by="idx",
		as_list=1,
	)
	if not entries:
		return frappe._dict({})

	return aggregate_batch_qty(entries)


def _mark_patched(fn):
	setattr(fn, PATCH_FLAG, True)
	return fn


_mark_patched(get_batches_from_bundle)


def _is_our_patch(fn) -> bool:
	return bool(getattr(fn, PATCH_FLAG, False))


def _consumer_needs_rebind(current, original, patched) -> bool:
	if current is None or current is patched:
		return False
	if current is original or _is_our_patch(current):
		return True
	return getattr(current, "__name__", None) == "get_batches_from_bundle" and getattr(
		current, "__module__", None
	) in {
		"erpnext.stock.serial_batch_bundle",
		__name__,
	}


def rebind_get_batches_from_bundle(patched, original) -> list[str]:
	"""Point every imported ``get_batches_from_bundle`` name at ``patched``."""
	rebound = []
	for mod_name, mod in list(sys.modules.items()):
		if mod is None:
			continue
		current = getattr(mod, "get_batches_from_bundle", None)
		if not _consumer_needs_rebind(current, original, patched):
			continue
		setattr(mod, "get_batches_from_bundle", patched)
		rebound.append(mod_name)
	return rebound


def patch_get_batches_from_bundle() -> None:
	"""Install the aggregating helper and rebind stale direct imports."""
	import erpnext.stock.serial_batch_bundle as serial_batch_bundle

	live = serial_batch_bundle.get_batches_from_bundle
	original = getattr(serial_batch_bundle, ORIGINAL_ATTR, None)
	if original is None:
		original = live if not _is_our_patch(live) else live
		serial_batch_bundle._iran_original_get_batches_from_bundle = original

	patched = get_batches_from_bundle
	if live is not patched:
		if not _is_our_patch(live):
			wraps(live)(patched)
			_mark_patched(patched)
		serial_batch_bundle.get_batches_from_bundle = patched

	rebind_get_batches_from_bundle(patched, original)
