"""Idempotent: cancelled PM Clearances keep status Cancelled and workflow_state Cancelled.

Does not change amounts, Journal Entries, Payment Entries, or docstatus.
"""

from __future__ import annotations

import frappe


def execute():
	if not frappe.db.has_table("PM Clearance"):
		return
	from erpnext_extensions.petty_management.services.clearance_action_policy import (
		ensure_workflow_state_record,
	)

	cancelled_ws = ensure_workflow_state_record("Cancelled") or "Cancelled"
	frappe.db.sql(
		"""
		update `tabPM Clearance`
		set status = 'Cancelled',
			workflow_state = %s
		where docstatus = 2
			and (
				ifnull(status, '') != 'Cancelled'
				or ifnull(workflow_state, '') != %s
			)
		""",
		(cancelled_ws, cancelled_ws),
	)
