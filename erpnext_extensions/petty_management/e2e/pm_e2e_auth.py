# Copyright (c) 2026, ERPNext Extensions contributors
"""Administrator Desk credentials for Playwright without rotating passwords."""

from __future__ import annotations

import os

import frappe


def get_e2e_admin_password() -> str:
	pwd = (
		os.environ.get("FRAPPE_E2E_PASSWORD")
		or os.environ.get("ADMIN_PASSWORD")
		or (frappe.conf.get("admin_password") or "")
	).strip()
	if not pwd:
		frappe.throw(
			"FRAPPE_E2E_PASSWORD is required for Administrator Desk login. "
			"E2E must not rotate Administrator credentials."
		)
	return pwd


@frappe.whitelist()
def get_e2e_administrator_credentials() -> dict:
	return {"email": "Administrator", "password": get_e2e_admin_password()}
