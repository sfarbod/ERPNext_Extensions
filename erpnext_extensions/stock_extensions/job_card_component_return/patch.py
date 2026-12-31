# Copyright (c) 2026, ERPNext Extensions contributors
"""ERPNext 16.64.2 Job Card return validation.

ERPNext 16.64.2 Core already accepts a component return against a draft Job
Card. The 16.60 evidence-based bypass was removed with 16.60.0 support.
This module verifies the 16.64.2 Core fingerprint and otherwise leaves
Core validation in place (fail closed: unknown Core is never bypassed).
"""

from __future__ import annotations

import erpnext
import frappe

from erpnext_extensions.iran_accounting.domain.riv_rate_guard import (
	SUPPORTED_ERPNEXT_VERSION,
	source_sha256,
)

# 16.64.2 Core accepts a return against a draft Job Card.
_DRAFT_RETURN_SHA256 = "bd7ba317ef0fcee0bcbeee28cd0813b59b667a3b0dd7a464ff111948b09e9a33"
# Historical 16.60 digest. Kept only so tests can prove it is no longer accepted.
_LEGACY_SHA256 = "9c50bb7b9d1972827bf8e168c5c7c8ee79aa5ff7bf27b80f9624a370604de911"

_ATTR_FLAG = "_ee_jc_component_return_patched"
_ATTR_ORIGINAL = "_ee_jc_component_return_original"
_ATTR_BYPASS_ENABLED = "_ee_jc_component_return_bypass_enabled"
_ATTR_CORE_ALLOWS_DRAFT = "_ee_jc_component_return_core_allows_draft"


def apply_patch() -> None:
	"""Verify 16.64.2 Core Job Card validation. Do not install a 16.60 bypass."""
	from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry

	live = getattr(StockEntry, "validate_work_order_status_for_return", None)
	if live is None:
		frappe.log_error(
			title="JC component return patch skipped",
			message="StockEntry.validate_work_order_status_for_return missing",
		)
		StockEntry._ee_jc_component_return_patched = True
		StockEntry._ee_jc_component_return_bypass_enabled = False
		StockEntry._ee_jc_component_return_core_allows_draft = False
		return

	if getattr(live, "_ee_jc_return_wrap", False):
		# A previous process revision may have installed the 16.60 wrap. Restore Core.
		original = getattr(StockEntry, _ATTR_ORIGINAL, None)
		if original is not None:
			StockEntry.validate_work_order_status_for_return = original
			live = original
			if hasattr(StockEntry, _ATTR_FLAG):
				delattr(StockEntry, _ATTR_FLAG)

	erp_ver = getattr(erpnext, "__version__", "")
	reason = ""
	core_ok = False
	try:
		digest = source_sha256(live)
	except Exception as exc:
		digest = ""
		reason = f"fingerprint_failed:{exc}"

	if erp_ver != SUPPORTED_ERPNEXT_VERSION:
		reason = f"unsupported_erpnext:{erp_ver}"
	elif digest != _DRAFT_RETURN_SHA256:
		reason = f"unknown_core_fingerprint:{digest}"
	else:
		core_ok = True

	setattr(StockEntry, _ATTR_ORIGINAL, live)
	setattr(StockEntry, _ATTR_BYPASS_ENABLED, False)
	setattr(StockEntry, _ATTR_CORE_ALLOWS_DRAFT, core_ok)
	setattr(StockEntry, _ATTR_FLAG, True)

	if not core_ok:
		frappe.logger("erpnext_extensions").warning(
			"JC component return remains fail-closed on Core: %s", reason
		)


def bypass_enabled() -> bool:
	from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry

	return bool(getattr(StockEntry, _ATTR_BYPASS_ENABLED, False))
