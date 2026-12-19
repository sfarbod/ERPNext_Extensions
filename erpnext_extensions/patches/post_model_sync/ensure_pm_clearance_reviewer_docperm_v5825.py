"""Idempotent: restore PM Clearance Reviewer DocPerm if an older role sync removed it.

Does not change Custom DocPerm, workflow, amounts, or financial documents.
"""

from __future__ import annotations

import frappe


def execute():
	if not frappe.db.exists("DocType", "PM Clearance"):
		return
	from erpnext_extensions.patches.post_model_sync.migrate_pm_clearance_finance_role_queue_v453 import (
		_ensure_role,
		_sync_clearance_reviewer_docperm,
	)
	from erpnext_extensions.petty_management.services.clearance_finance_review import (
		DEFAULT_CLEARANCE_FINANCE_REVIEW_ROLE,
		get_clearance_finance_review_role,
	)

	role = get_clearance_finance_review_role() or DEFAULT_CLEARANCE_FINANCE_REVIEW_ROLE
	_ensure_role(role)
	_sync_clearance_reviewer_docperm()
	frappe.clear_cache(doctype="PM Clearance")
