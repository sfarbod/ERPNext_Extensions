# Copyright (c) 2026, ERPNext Extensions contributors
from __future__ import annotations

import frappe


def require_privileged_user() -> str:
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	if user == "Administrator" or "System Manager" in roles or "Accounts Manager" in roles:
		return user
	frappe.throw(
		"Final Finance Book Cleanup requires Administrator, System Manager, or Accounts Manager",
		frappe.PermissionError,
	)
