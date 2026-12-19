# Copyright (c) 2026, ERPNext Extensions contributors
"""Prep fixtures for v4.8.5 Cancel PM Request Playwright E2E."""

from __future__ import annotations

import frappe
from frappe.utils import flt
from frappe.utils.password import update_password

from erpnext_extensions.e2e.e2e_fixture import e2e_run_context
from erpnext_extensions.petty_management.tests import test_pm_clearance as tpm
from erpnext_extensions.petty_management.services.allocation_service import (
	sum_prior_pm_request_allocations,
)
from erpnext_extensions.petty_management.services.request_lifecycle_eligibility import (
	get_pm_request_cancel_blockers,
)
from erpnext_extensions.petty_management.tests.test_pm_request_cancel_delete import _make_clearance
from erpnext_extensions.petty_management.tests.test_pm_request_multi_pe import (
	_create_funding_pe,
	_ensure_pm_settings_bank,
	_new_submitted_request,
	_sync_funding_fields,
)

E2E_ACCOUNTANT = "pm_cancel_action_v485@example.com"
E2E_PASSWORD = "pm_cancel_v485_e2e"


def _ensure_accountant_user() -> dict:
	frappe.set_user("Administrator")
	if frappe.db.exists("User", E2E_ACCOUNTANT):
		frappe.delete_doc("User", E2E_ACCOUNTANT, force=True, ignore_permissions=True)
	doc = frappe.get_doc(
		{
			"doctype": "User",
			"email": E2E_ACCOUNTANT,
			"first_name": "PM",
			"last_name": "CancelV485",
			"send_welcome_email": 0,
			"user_type": "System User",
			"enabled": 1,
		}
	)
	doc.insert(ignore_permissions=True)
	for role in ("Petty Management Accountant", "Accounts User"):
		doc.append("roles", {"role": role})
	doc.save(ignore_permissions=True)
	update_password(E2E_ACCOUNTANT, E2E_PASSWORD)
	frappe.db.commit()
	return {"email": E2E_ACCOUNTANT, "password": E2E_PASSWORD}


def _site_ready() -> None:
	frappe.set_user("Administrator")
	tpm._ensure_company_context()
	tpm._ensure_petty_account()
	_ensure_pm_settings_bank()


@frappe.whitelist()
def prepare_cancel_action_visible() -> dict:
	"""Finance-approved unfunded request — Cancel PM Request should be visible."""
	_site_ready()
	user = _ensure_accountant_user()
	emp = tpm._make_employee()
	tpm._make_holder(emp)
	req = _new_submitted_request(emp, 25_000)
	frappe.db.commit()
	return {
		**e2e_run_context(),
		"pm_request": req,
		"user": user,
		"expect_cancel_visible": True,
	}


@frappe.whitelist()
def prepare_cancel_action_hidden_funded() -> dict:
	_site_ready()
	user = _ensure_accountant_user()
	emp = tpm._make_employee()
	tpm._make_holder(emp)
	req = _new_submitted_request(emp, 30_000)
	pe = _create_funding_pe(req, 15_000)
	_sync_funding_fields(req)
	frappe.db.commit()
	return {
		**e2e_run_context(),
		"pm_request": req,
		"payment_entry": pe,
		"user": user,
		"expect_cancel_visible": False,
	}


@frappe.whitelist()
def prepare_cancel_action_hidden_closed() -> dict:
	_site_ready()
	user = _ensure_accountant_user()
	emp = tpm._make_employee()
	tpm._make_holder(emp)
	req = _new_submitted_request(emp, 22_000)
	frappe.db.set_value("PM Request", req, "is_closed", 1, update_modified=False)
	frappe.db.commit()
	return {
		**e2e_run_context(),
		"pm_request": req,
		"user": user,
		"expect_cancel_visible": False,
	}


def _reservation_snapshot(pm_request: str, clearance: str | None = None) -> dict:
	reserved = flt(sum_prior_pm_request_allocations(pm_request, None))
	clearance_state = None
	if clearance and frappe.db.exists("PM Clearance", clearance):
		clearance_state = frappe.db.get_value(
			"PM Clearance",
			clearance,
			["name", "docstatus", "workflow_state", "status"],
			as_dict=True,
		)
	return {
		"reserved": reserved,
		"clearance": clearance_state,
		"clearance_exists": bool(clearance_state),
	}


@frappe.whitelist()
def prepare_cancel_action_hidden_draft_clearance() -> dict:
	"""Keep the draft Clearance reservation intact; do not cancel the funding PE."""
	_site_ready()
	user = _ensure_accountant_user()
	emp = tpm._make_employee()
	tpm._make_holder(emp)
	req = _new_submitted_request(emp, 35_000)
	pe = _create_funding_pe(req, 35_000)
	_sync_funding_fields(req)
	cl = _make_clearance(emp, req, 5_000, submit=False)
	frappe.db.commit()

	reservation = _reservation_snapshot(req, cl)
	pe_cancel_blocked = False
	pe_cancel_error = ""
	try:
		frappe.get_doc("Payment Entry", pe).cancel()
		frappe.db.commit()
	except Exception as exc:
		pe_cancel_blocked = True
		pe_cancel_error = str(exc)
		frappe.db.rollback()

	pe_docstatus = cint_docstatus("Payment Entry", pe)
	if not pe_cancel_blocked or pe_docstatus != 1:
		frappe.throw(
			"Payment Entry cancel must remain blocked while the draft Clearance reservation is active."
		)
	if reservation["reserved"] < 5_000 - 0.01:
		frappe.throw(f"Draft Clearance reservation missing: {reservation}")

	return {
		**e2e_run_context(),
		"pm_request": req,
		"payment_entry": pe,
		"clearance": cl,
		"user": user,
		"expect_cancel_visible": False,
		"reservation": reservation,
		"pe_cancel_blocked": pe_cancel_blocked,
		"pe_cancel_error": pe_cancel_error[:500],
		"pe_docstatus": pe_docstatus,
		"cancel_blockers": get_pm_request_cancel_blockers(req),
	}


@frappe.whitelist()
def cleanup_cancel_action_draft_clearance(pm_request: str, clearance: str) -> dict:
	"""Release the test reservation through the supported Draft delete path."""
	from erpnext_extensions.petty_management.services.draft_approval_guards import (
		is_pending_approval_workflow,
	)
	from erpnext_extensions.petty_management.services.workflow_utils import apply_pm_workflow

	_site_ready()
	before = _reservation_snapshot(pm_request, clearance)
	if frappe.db.exists("PM Clearance", clearance):
		doc = frappe.get_doc("PM Clearance", clearance)
		if is_pending_approval_workflow(doc):
			apply_pm_workflow(doc, "PM Return for Correction")
			frappe.db.commit()
			doc = frappe.get_doc("PM Clearance", clearance)
		if cint_docstatus("PM Clearance", clearance) == 0:
			frappe.delete_doc("PM Clearance", clearance, ignore_permissions=True)
			frappe.db.commit()
		elif cint_docstatus("PM Clearance", clearance) == 1:
			doc.cancel()
			frappe.db.commit()
	after = _reservation_snapshot(pm_request, clearance)
	return {
		"before": before,
		"after": after,
		"released": after["reserved"] <= 0.01 and not after["clearance_exists"],
		"payment_entry_untouched": True,
	}


def cint_docstatus(doctype: str, name: str) -> int:
	from frappe.utils import cint

	return cint(frappe.db.get_value(doctype, name, "docstatus"))
