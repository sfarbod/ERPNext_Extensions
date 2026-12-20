# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Generate / Rebuild actions for the read-only Fixed Asset Reconciliation report."""

from __future__ import annotations

import json
from typing import Any

import frappe
from frappe import _
from frappe.utils import escape_html, now_datetime

from erpnext_extensions.fixed_asset.services.reconciliation_engine import execute as run_engine

REPORT_ROLES = ("System Manager", "Accounts Manager", "Accounts User", "Asset Manager")
ACTION_GENERATE = "Generate Report"
ACTION_REBUILD = "Rebuild Report"
ACTION_REFRESH = "Refresh"
REPORT_TIMEOUT_SEC = 120
LOCK_TTL_SEC = REPORT_TIMEOUT_SEC + 60
_LOCK_RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
	return redis.call('del', KEYS[1])
end
return 0
"""
CACHE_DOCTYPES = (
	"Account",
	"Asset",
	"Asset Category",
	"Purchase Receipt",
	"Purchase Invoice",
	"Journal Entry",
	"GL Entry",
	"Asset Depreciation Schedule",
	"Fiscal Year",
	"Company",
	"Fixed Asset Reconciliation Review",
)


def parse_filters(filters: str | dict | None) -> frappe._dict:
	if isinstance(filters, str):
		filters = json.loads(filters) if filters else {}
	return frappe._dict(filters or {})


def check_report_permission() -> None:
	if frappe.session.user == "Guest":
		frappe.throw(_("Not permitted to read Asset"), frappe.PermissionError)
	if not frappe.has_permission("Asset", "read") or not frappe.has_permission("Asset", "report"):
		frappe.throw(_("Not permitted to read Asset"), frappe.PermissionError)
	roles = set(frappe.get_roles())
	if frappe.session.user != "Administrator" and not roles.intersection(REPORT_ROLES):
		frappe.throw(_("Not permitted to run Fixed Asset Reconciliation"), frappe.PermissionError)


def validate_report_filters(filters: frappe._dict) -> None:
	if not filters.company:
		frappe.throw(_("Company is mandatory"))
	if not frappe.db.exists("Company", filters.company):
		frappe.throw(_("Company {0} was not found").format(filters.company))
	if filters.fiscal_year and not frappe.db.exists("Fiscal Year", filters.fiscal_year):
		frappe.throw(_("Fiscal Year {0} was not found").format(filters.fiscal_year))
	if not filters.from_date or not filters.to_date:
		if not filters.fiscal_year:
			frappe.throw(_("From Date, To Date or Fiscal Year is required"))
		frappe.throw(_("From Date and To Date are required"))


def applied_filters_payload(filters: frappe._dict) -> dict[str, Any]:
	return {
		"company": filters.company,
		"fiscal_year": filters.fiscal_year or "",
		"from_date": str(filters.from_date or ""),
		"to_date": str(filters.to_date or ""),
		"reconciliation_mode": filters.reconciliation_mode or "Period Movement",
		"view": filters.view or "Exception Register",
		"asset_category": filters.asset_category or "",
		"fixed_asset_account": filters.fixed_asset_account or "",
		"accumulated_depreciation_account": filters.accumulated_depreciation_account or "",
		"depreciation_expense_account": filters.depreciation_expense_account or "",
		"exception_type": filters.exception_type or "",
		"exception_status": filters.exception_status or "",
		"priority": filters.priority or "",
	}


def generation_action(filters: frappe._dict | None) -> str:
	action = (filters or {}).get("generation_action") or ACTION_REFRESH
	if action not in (ACTION_GENERATE, ACTION_REBUILD, ACTION_REFRESH):
		return ACTION_REFRESH
	return action


def lock_scope(filters: frappe._dict) -> str:
	return "|".join(
		[
			str(filters.company or ""),
			str(filters.fiscal_year or ""),
			str(filters.from_date or ""),
			str(filters.to_date or ""),
			str(filters.reconciliation_mode or ""),
		]
	)


def _lock_redis_key(filters: frappe._dict):
	return frappe.cache.make_key("fa_recon_gen_lock:" + lock_scope(filters))


def acquire_generation_lock(filters: frappe._dict) -> frappe._dict:
	"""Acquire an exclusive Redis lock for this company/date scope.

	SET NX EX is atomic. The TTL recovers the lock if a worker dies before release.
	"""
	key = _lock_redis_key(filters)
	token = frappe.generate_hash(length=20)
	acquired = bool(frappe.cache.set(key, token, nx=True, ex=LOCK_TTL_SEC))
	if not acquired:
		frappe.throw(
			_(
				"A Fixed Asset Reconciliation generation is already in progress for this Company and date range."
			)
		)
	return frappe._dict(key=key, token=token)


def release_generation_lock(lock) -> None:
	"""Release the lock only if this request still owns it."""
	if not lock:
		return
	key = lock.get("key") if isinstance(lock, dict) else None
	token = lock.get("token") if isinstance(lock, dict) else None
	if not key or not token:
		return
	frappe.cache.eval(_LOCK_RELEASE_SCRIPT, 1, key, token)


def invalidate_reconciliation_cache() -> list[str]:
	"""Drop document caches used by reconciliation. Does not persist calculated results."""
	cleared: list[str] = []
	for doctype in CACHE_DOCTYPES:
		if not frappe.db.exists("DocType", doctype):
			continue
		frappe.clear_cache(doctype=doctype)
		cleared.append(doctype)
	frappe.local.cache = {}
	if hasattr(frappe.local, "document_cache"):
		frappe.local.document_cache = {}
	return cleared


def build_report_message(filters: frappe._dict, action: str, generated_at: str) -> str:
	applied = applied_filters_payload(filters)
	rows = [
		(_("Last generated at"), generated_at),
		(_("Action"), action),
		(_("Company"), applied["company"]),
		(_("Fiscal Year"), applied["fiscal_year"] or _("Not selected")),
		(_("From Date"), applied["from_date"]),
		(_("To Date"), applied["to_date"]),
		(_("Reporting Mode"), applied["reconciliation_mode"]),
		(_("View"), applied["view"]),
	]
	items = "".join(
		f"<div><strong>{escape_html(str(label))}:</strong> {escape_html(str(value))}</div>"
		for label, value in rows
	)
	note = _(
		"Account-level differences, voucher-level exceptions and diagnostic amounts are not additive. "
		"This report is calculated from current ERPNext data. Review Status does not clear a calculated discrepancy. "
		"Rebuild recalculates the report only and does not modify accounting documents or Asset records."
	)
	return f'<div class="fa-recon-generation-meta">{items}<p class="text-muted">{escape_html(note)}</p></div>'


def run_reconciliation(filters=None, *, action: str | None = None, rebuild: bool = False):
	filters = parse_filters(filters)
	check_report_permission()
	validate_report_filters(filters)
	action = action or generation_action(filters)
	if rebuild or action == ACTION_REBUILD:
		action = ACTION_REBUILD
	lock = acquire_generation_lock(filters)
	try:
		if action == ACTION_REBUILD:
			invalidate_reconciliation_cache()
		columns, data, _message, chart, report_summary = run_engine(filters)
	finally:
		release_generation_lock(lock)
	generated_at = str(now_datetime())
	message = build_report_message(filters, action, generated_at)
	return {
		"columns": columns,
		"data": data,
		"message": message,
		"chart": chart,
		"report_summary": report_summary,
		"generated_at": generated_at,
		"action": action,
		"applied_filters": applied_filters_payload(filters),
		"snapshot_persisted": False,
	}


@frappe.whitelist()
def prepare_rebuild(filters=None) -> dict:
	"""Invalidate reconciliation caches before a Desk rebuild. Does not modify accounting data."""
	filters = parse_filters(filters)
	check_report_permission()
	validate_report_filters(filters)
	cleared = invalidate_reconciliation_cache()
	return {
		"ok": True,
		"cleared_doctypes": cleared,
		"applied_filters": applied_filters_payload(filters),
		"accounting_documents_modified": False,
		"review_records_modified": False,
	}


@frappe.whitelist()
def generate_report(filters=None) -> dict:
	return run_reconciliation(filters, action=ACTION_GENERATE, rebuild=False)


@frappe.whitelist()
def rebuild_report(filters=None) -> dict:
	return run_reconciliation(filters, action=ACTION_REBUILD, rebuild=True)
