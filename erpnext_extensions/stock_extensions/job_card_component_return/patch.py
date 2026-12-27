# Copyright (c) 2026, ERPNext Extensions contributors
"""Fingerprint-guarded wrap of StockEntry.validate_work_order_status_for_return.

ERPNext 16.36+/16.37 introduced:

	Components can be returned only after Work Order … is Completed or Closed

This patch does NOT disable that check globally. It only skips the throw when a
Job Card–scoped, evidence-proven component return is fully validated.

ERPNext 16.62+ accepts returns against a draft Job Card. There every return core accepts is left to
core, and only a return from a submitted Job Card is considered, when the feature is enabled.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from erpnext_extensions.iran_accounting.domain.riv_rate_guard import major_minor, source_sha256
from erpnext_extensions.stock_extensions.job_card_component_return.eligibility import (
	decide_work_order_status_bypass,
	looks_like_job_card_component_return,
)

# Core method bodies this wrap was checked against, by ``source_sha256`` digest, with the versions
# that carry them. Any other pair keeps ERPNext's own check, so an upgrade fails closed.
#
# Up to 16.60 core refuses every return while the Work Order is open.
_LEGACY_SHA256 = "9c50bb7b9d1972827bf8e168c5c7c8ee79aa5ff7bf27b80f9624a370604de911"
_LEGACY_MINOR = frozenset({"16.36", "16.37", "16.51", "16.52", "16.53", "16.54", "16.55", "16.60"})
# From 16.62 core also accepts a return against a draft Job Card (computed on the 16.64.1 source).
_DRAFT_RETURN_SHA256 = "bd7ba317ef0fcee0bcbeee28cd0813b59b667a3b0dd7a464ff111948b09e9a33"
_DRAFT_RETURN_MINOR = frozenset({"16.62", "16.63", "16.64"})

_SUPPORTED_CORE = {_LEGACY_SHA256: _LEGACY_MINOR, _DRAFT_RETURN_SHA256: _DRAFT_RETURN_MINOR}

# Feature that turns the bypass on where core has its own return path.
_FEATURE = "job_card_returns"

_ATTR_FLAG = "_ee_jc_component_return_patched"
_ATTR_ORIGINAL = "_ee_jc_component_return_original"
_ATTR_BYPASS_ENABLED = "_ee_jc_component_return_bypass_enabled"
_ATTR_CORE_ALLOWS_DRAFT = "_ee_jc_component_return_core_allows_draft"


def apply_patch() -> None:
	"""Install idempotent wrap. Fail closed on unknown Core → no bypass."""
	from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry

	if getattr(StockEntry, _ATTR_FLAG, False):
		return

	import erpnext

	live = getattr(StockEntry, "validate_work_order_status_for_return", None)
	if live is None:
		frappe.log_error(
			title="JC component return patch skipped",
			message="StockEntry.validate_work_order_status_for_return missing",
		)
		StockEntry._ee_jc_component_return_patched = True
		StockEntry._ee_jc_component_return_bypass_enabled = False
		return

	# Already our wrap (re-entry)
	if getattr(live, "_ee_jc_return_wrap", False):
		StockEntry._ee_jc_component_return_patched = True
		return

	erp_mm = major_minor(getattr(erpnext, "__version__", ""))
	bypass_ok = True
	reason = ""
	try:
		digest = source_sha256(live)
	except Exception as exc:
		bypass_ok = False
		reason = f"fingerprint_failed:{exc}"
		digest = ""

	if bypass_ok and digest not in _SUPPORTED_CORE:
		bypass_ok = False
		reason = f"unknown_core_fingerprint:{digest}"
	elif bypass_ok and erp_mm not in _SUPPORTED_CORE[digest]:
		bypass_ok = False
		reason = f"unsupported_erpnext:{erp_mm}"

	setattr(StockEntry, _ATTR_ORIGINAL, live)
	setattr(StockEntry, _ATTR_BYPASS_ENABLED, bypass_ok)
	setattr(StockEntry, _ATTR_CORE_ALLOWS_DRAFT, digest == _DRAFT_RETURN_SHA256)

	def validate_work_order_status_for_return(self):
		original = getattr(StockEntry, _ATTR_ORIGINAL)
		# Core accepts Completed/Closed and has nothing to check on non-returns.
		if not (cint(self.is_return) and getattr(self, "pro_doc", None)) or (
			self.pro_doc.status in ("Completed", "Closed")
		):
			return original(self)

		if not getattr(StockEntry, _ATTR_BYPASS_ENABLED, False):
			# Fail closed: unknown Core → never bypass.
			return original(self)

		if getattr(StockEntry, _ATTR_CORE_ALLOWS_DRAFT, False) and not _is_submitted_card_return(self):
			return original(self)

		decision = decide_work_order_status_bypass(self)
		if decision.allow:
			return

		if decision.is_attempted_jc_return:
			frappe.throw(
				decision.message or _("Job Card component return blocked"),
				title=_("Job Card Component Return Blocked"),
			)

		# Manual / WO-only returns keep the original Core throw.
		return original(self)

	validate_work_order_status_for_return._ee_jc_return_wrap = True  # type: ignore[attr-defined]
	validate_work_order_status_for_return._ee_jc_return_reason = reason  # type: ignore[attr-defined]
	StockEntry.validate_work_order_status_for_return = validate_work_order_status_for_return
	setattr(StockEntry, _ATTR_FLAG, True)

	if not bypass_ok:
		frappe.logger("erpnext_extensions").warning(
			"JC component return bypass DISABLED (fail closed): %s", reason
		)


def _is_submitted_card_return(stock_entry) -> bool:
	"""A return core refuses only because its Job Card is submitted, with the feature turned on."""
	from erpnext_extensions.manufacturing_extension.registry import is_enabled

	return (
		looks_like_job_card_component_return(stock_entry)
		and cint(frappe.db.get_value("Job Card", stock_entry.job_card, "docstatus")) == 1
		and is_enabled(_FEATURE)
	)


def bypass_enabled() -> bool:
	from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry

	return bool(getattr(StockEntry, _ATTR_BYPASS_ENABLED, False))
