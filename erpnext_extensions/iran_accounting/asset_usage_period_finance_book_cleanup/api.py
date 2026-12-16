# Copyright (c) 2026, ERPNext Extensions contributors
"""Whitelisted AUP Finance Book cleanup API."""

from __future__ import annotations

import frappe

from erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup import (
	API_VERSION,
	CONFIRM_EXECUTE,
	DEFAULT_COMPANY,
	DEFAULT_SOURCE_FINANCE_BOOK,
	service,
)
from erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup.auth import (
	require_privileged_user,
)


@frappe.whitelist(methods=["GET", "POST"])
def dry_run(company=None, source_finance_book=None, persist=1):
	return service.dry_run(company=company, source_finance_book=source_finance_book, persist=persist)


@frappe.whitelist(methods=["POST"])
def execute(
	confirm=None,
	idempotency_key=None,
	plan_hash=None,
	migration_id=None,
	company=None,
	source_finance_book=None,
):
	return service.execute(
		confirm=confirm,
		idempotency_key=idempotency_key,
		plan_hash=plan_hash,
		migration_id=migration_id,
		company=company,
		source_finance_book=source_finance_book,
	)


@frappe.whitelist(methods=["GET", "POST"])
def status(migration_id=None, idempotency_key=None):
	return service.status(migration_id=migration_id, idempotency_key=idempotency_key)


@frappe.whitelist(methods=["GET", "POST"])
def verify(migration_id=None, company=None, source_finance_book=None):
	return service.verify(
		migration_id=migration_id,
		company=company,
		source_finance_book=source_finance_book,
	)


@frappe.whitelist(methods=["GET", "POST"])
def recovery(migration_id=None, confirm=None):
	return service.recovery(migration_id=migration_id, confirm=confirm)


@frappe.whitelist(methods=["GET", "POST"])
def capabilities():
	require_privileged_user()
	return {
		"api_version": API_VERSION,
		"confirm_execute": CONFIRM_EXECUTE,
		"default_company": DEFAULT_COMPANY,
		"default_source_finance_book": DEFAULT_SOURCE_FINANCE_BOOK,
		"target_field": "Asset Usage Replan Log.finance_book",
		"endpoints": [
			"erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup.api.dry_run",
			"erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup.api.execute",
			"erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup.api.status",
			"erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup.api.verify",
			"erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup.api.recovery",
		],
		"notes": [
			"Asset Usage Period has no finance_book field",
			"Clears read-only audit stamp on child replan log only",
			"Uses db_set because parent AUP is submitted and field is read_only",
			"Does not cancel/delete AUP or change ADS/GL amounts",
		],
	}
