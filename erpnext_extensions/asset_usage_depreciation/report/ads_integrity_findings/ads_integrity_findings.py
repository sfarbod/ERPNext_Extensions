# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

from __future__ import annotations

import frappe
from frappe import _

from erpnext_extensions.asset_usage_depreciation.services.ads_integrity_monitor import (
	require_monitor_permission,
)


def execute(filters=None):
	require_monitor_permission()
	filters = filters or {}
	columns = [
		{
			"label": _("Scan"),
			"fieldname": "scan",
			"fieldtype": "Link",
			"options": "ADS Integrity Scan",
			"width": 160,
		},
		{"label": _("Scan Date"), "fieldname": "scan_date", "fieldtype": "Date", "width": 110},
		{"label": _("Category"), "fieldname": "category", "fieldtype": "Data", "width": 180},
		{"label": _("Severity"), "fieldname": "severity", "fieldtype": "Data", "width": 90},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 80},
		{"label": _("Asset"), "fieldname": "asset", "fieldtype": "Link", "options": "Asset", "width": 120},
		{
			"label": _("Depreciation Schedule"),
			"fieldname": "depreciation_schedule",
			"fieldtype": "Link",
			"options": "Asset Depreciation Schedule",
			"width": 180,
		},
		{"label": _("Child Row"), "fieldname": "row_name", "fieldtype": "Data", "width": 120},
		{"label": _("Actual Amount"), "fieldname": "actual_amount", "fieldtype": "Data", "width": 120},
		{"label": _("Expected Amount"), "fieldname": "expected_amount", "fieldtype": "Data", "width": 120},
		{"label": _("Journal Entry"), "fieldname": "journal_entry", "fieldtype": "Data", "width": 150},
		{"label": _("Reason"), "fieldname": "reason", "fieldtype": "Data", "width": 320},
	]

	scan_filters = {}
	if filters.get("scan_date"):
		scan_filters["started_at"] = [
			"between",
			[f"{filters['scan_date']} 00:00:00", f"{filters['scan_date']} 23:59:59"],
		]
	scans = frappe.get_all(
		"ADS Integrity Scan",
		filters=scan_filters,
		fields=["name", "started_at"],
		order_by="creation desc",
		limit=20,
		ignore_permissions=False,
	)
	data = []
	for scan in scans:
		doc = frappe.get_doc("ADS Integrity Scan", scan.name)
		for row in doc.findings or []:
			if filters.get("category") and row.category != filters.get("category"):
				continue
			if filters.get("severity") and row.severity != filters.get("severity"):
				continue
			if filters.get("asset") and row.asset != filters.get("asset"):
				continue
			if filters.get("depreciation_schedule") and row.depreciation_schedule != filters.get(
				"depreciation_schedule"
			):
				continue
			if filters.get("status") and row.status != filters.get("status"):
				continue
			data.append(
				{
					"scan": scan.name,
					"scan_date": str(scan.started_at)[:10] if scan.started_at else None,
					"category": row.category,
					"severity": row.severity,
					"status": row.status,
					"asset": row.asset,
					"depreciation_schedule": row.depreciation_schedule,
					"row_name": row.row_name,
					"actual_amount": row.actual_amount,
					"expected_amount": row.expected_amount,
					"journal_entry": row.journal_entry,
					"reason": row.reason,
				}
			)
	return columns, data
