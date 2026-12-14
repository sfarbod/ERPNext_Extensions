# Copyright (c) 2026, ERPNext Extensions contributors
"""Whitelisted Party Account Migration API."""

from __future__ import annotations

import json

import frappe

from erpnext_extensions.iran_accounting.party_account_migration import (
	API_VERSION,
	CONFIRM_EXECUTE,
	CONFIRM_ROLLBACK,
)
from erpnext_extensions.iran_accounting.party_account_migration import service


def _parse(value):
	if isinstance(value, str):
		value = value.strip()
		if not value:
			return None
		try:
			return json.loads(value)
		except Exception:
			return value
	return value


@frappe.whitelist(methods=["GET", "POST"])
def dry_run(excel_path=None, mapping_json=None, company=None, persist=1):
	"""Validate mapping against live DB. No mutations."""
	return service.dry_run(
		excel_path=excel_path,
		mapping_json=_parse(mapping_json),
		company=company,
		persist=persist,
	)


@frappe.whitelist(methods=["POST"])
def execute(
	confirm=None,
	idempotency_key=None,
	plan_hash=None,
	migration_id=None,
	excel_path=None,
	mapping_json=None,
	company=None,
	update_party_masters=0,
	max_batches=None,
	voucher_limit=None,
):
	"""Execute source updates + RAL. Requires confirm token and idempotency key.

	Supplier Party Account master updates are out of scope (default off).
	"""
	return service.execute(
		confirm=confirm,
		idempotency_key=idempotency_key,
		plan_hash=plan_hash,
		migration_id=migration_id,
		excel_path=excel_path,
		mapping_json=_parse(mapping_json),
		company=company,
		update_party_masters=update_party_masters,
		max_batches=max_batches,
		voucher_limit=voucher_limit,
	)


@frappe.whitelist(methods=["GET", "POST"])
def status(migration_id=None, idempotency_key=None):
	return service.status(migration_id=migration_id, idempotency_key=idempotency_key)


@frappe.whitelist(methods=["GET", "POST"])
def verify(migration_id=None, excel_path=None, mapping_json=None, company=None):
	return service.verify(
		migration_id=migration_id,
		excel_path=excel_path,
		mapping_json=_parse(mapping_json),
		company=company,
	)


@frappe.whitelist(methods=["POST"])
def rollback(confirm=None, migration_id=None, idempotency_key=None):
	return service.rollback(confirm=confirm, migration_id=migration_id, idempotency_key=idempotency_key)


@frappe.whitelist(methods=["GET", "POST"])
def capabilities():
	from erpnext_extensions.iran_accounting.party_account_migration.validation import require_privileged_user

	require_privileged_user()
	return {
		"api_version": API_VERSION,
		"confirm_execute": CONFIRM_EXECUTE,
		"confirm_rollback": CONFIRM_ROLLBACK,
		"endpoints": [
			"erpnext_extensions.iran_accounting.party_account_migration.api.dry_run",
			"erpnext_extensions.iran_accounting.party_account_migration.api.execute",
			"erpnext_extensions.iran_accounting.party_account_migration.api.status",
			"erpnext_extensions.iran_accounting.party_account_migration.api.verify",
			"erpnext_extensions.iran_accounting.party_account_migration.api.rollback",
		],
		"restrictions": [
			"no_direct_gl_or_ple_updates",
			"uses_repost_accounting_ledger",
			"max_50_vouchers_per_ral",
			"submitted_docs_via_db_set_then_ral",
			"supplier_party_account_masters_out_of_scope",
		],
		"out_of_scope": [
			"Supplier Party Account master default updates",
			"Requiring all suppliers to default to the new account",
		],
	}
