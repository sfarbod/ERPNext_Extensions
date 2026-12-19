"""Idempotent: repair drifted PM Custom DocPerm rows that override DocType JSON.

Frappe uses Custom DocPerm exclusively when any Custom DocPerm exists for a DocType.
This patch upserts only the managed PM roles already defined by v414. It does not
delete unrelated Custom DocPerm rows and does not touch standard ERPNext DocTypes.
"""

from __future__ import annotations

import frappe


TARGET_DOCTYPES = ("PM Request", "PM Opening Advance")


def execute():
	from erpnext_extensions.patches.post_model_sync.migrate_pm_roles_autoskip_v414 import (
		DOCTYPE_PERMS,
		_sync_custom_docperm_managed_roles,
	)

	if not frappe.db.exists("DocType", "Custom DocPerm"):
		return
	for doctype in TARGET_DOCTYPES:
		if not frappe.db.exists("DocType", doctype):
			continue
		_sync_custom_docperm_managed_roles(doctype, DOCTYPE_PERMS[doctype])
		frappe.clear_cache(doctype=doctype)
