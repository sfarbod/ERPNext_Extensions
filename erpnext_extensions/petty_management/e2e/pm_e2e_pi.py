# Copyright (c) 2026, ERPNext Extensions contributors
"""Isolated Purchase Invoice fixtures for PM Playwright prep."""

from __future__ import annotations

import frappe
from frappe.utils import flt

from erpnext_extensions.petty_management.tests import test_pm_clearance as tpm


def fresh_submitted_pi(amount: float) -> str:
	"""Create and submit a new Purchase Invoice. Never reuse live accounting documents."""
	tpm._ensure_company_context()
	pi = tpm._make_pi_outstanding(flt(amount))
	pi.insert(ignore_permissions=True)
	pi.submit()
	frappe.db.commit()
	return pi.name
