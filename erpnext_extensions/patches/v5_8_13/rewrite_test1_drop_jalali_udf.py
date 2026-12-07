# Copyright (c) 2026, ERPNext Extensions contributors
"""Rewrite site Report ``test1`` to drop undocumented MariaDB UDF ``jalali_date``.

``jalali_date`` is not installed by Frappe, ERPNext, persian_calendar, or
erpnext_extensions. Query Reports must return Gregorian/ISO datetimes; Desk and
persian_calendar format Jalali in the UI when enabled.
"""

from __future__ import annotations

import frappe

_REPORT = "test1"
_NEW_QUERY = """SELECT
	mr.name AS `ID`,
	mr.owner AS `ایجاد شده توسط`,
	mr.creation AS `ایجاد شده در`,
	mr.modified_by AS `آخرین آپدیت توسط`,
	mr.modified AS `آخرین آپدیت در`
FROM `tabMaterial Request` mr
ORDER BY mr.creation DESC"""


def execute() -> None:
	if not frappe.db.exists("Report", _REPORT):
		return

	query = frappe.db.get_value("Report", _REPORT, "query") or ""
	if "jalali_date" not in query:
		return

	frappe.db.set_value(
		"Report",
		_REPORT,
		{
			"query": _NEW_QUERY,
			"report_type": "Query Report",
		},
		update_modified=False,
	)
