# Copyright (c) 2026, ERPNext Extensions contributors
"""Whitelisted Finance Book Migration API."""

from __future__ import annotations

import json

import frappe

from erpnext_extensions.iran_accounting.finance_book_migration import (
	API_VERSION,
	CONFIRM_CONFIG_ONLY,
	CONFIRM_EXECUTE,
	DEFAULT_COMPANY,
	DEFAULT_SOURCE_FINANCE_BOOK,
)
from erpnext_extensions.iran_accounting.finance_book_migration import service
from erpnext_extensions.iran_accounting.finance_book_migration.auth import require_privileged_user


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
def dry_run(
	company=None,
	source_finance_book=None,
	target_finance_book="",
	from_date=None,
	to_date=None,
	voucher_nos=None,
	include_config=1,
	persist=1,
):
	"""Identify affected Assets / JEs / GL. No mutations."""
	return service.dry_run(
		company=company,
		source_finance_book=source_finance_book,
		target_finance_book=target_finance_book,
		from_date=from_date,
		to_date=to_date,
		voucher_nos=_parse(voucher_nos) if voucher_nos else None,
		include_config=include_config,
		persist=persist,
	)


@frappe.whitelist(methods=["POST"])
def execute(
	confirm=None,
	idempotency_key=None,
	plan_hash=None,
	migration_id=None,
	company=None,
	source_finance_book=None,
	config_only=0,
	voucher_limit=None,
	max_batches=None,
	run_async=1,
	allow_blockers=0,
):
	"""Clear Finance Book on config + JEs, then RAL. Requires confirm + plan."""
	return service.execute(
		confirm=confirm,
		idempotency_key=idempotency_key,
		plan_hash=plan_hash,
		migration_id=migration_id,
		company=company,
		source_finance_book=source_finance_book,
		config_only=config_only,
		voucher_limit=voucher_limit,
		max_batches=max_batches,
		run_async=run_async,
		allow_blockers=allow_blockers,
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
def recovery(migration_id=None):
	"""Recovery guidance — automatic rollback is not supported."""
	return service.recovery_guidance(migration_id=migration_id)


@frappe.whitelist(methods=["GET", "POST"])
def capabilities():
	require_privileged_user()
	return {
		"api_version": API_VERSION,
		"confirm_execute": CONFIRM_EXECUTE,
		"confirm_config_only": CONFIRM_CONFIG_ONLY,
		"default_company": DEFAULT_COMPANY,
		"default_source_finance_book": DEFAULT_SOURCE_FINANCE_BOOK,
		"endpoints": [
			"erpnext_extensions.iran_accounting.finance_book_migration.api.dry_run",
			"erpnext_extensions.iran_accounting.finance_book_migration.api.execute",
			"erpnext_extensions.iran_accounting.finance_book_migration.api.status",
			"erpnext_extensions.iran_accounting.finance_book_migration.api.verify",
			"erpnext_extensions.iran_accounting.finance_book_migration.api.recovery",
			"erpnext_extensions.iran_accounting.finance_book_migration.api.capabilities",
		],
		"async_execute_default": True,
		"lifecycle": [
			"Asset Finance Book / ADS / AVA: db_set finance_book to empty",
			"Journal Entry (draft/submitted): db_set finance_book to empty",
			"Submitted JE: Repost Accounting Ledger regenerates GL without finance_book",
			"No direct GL Entry updates",
			"No cancel/amend of Journal Entry required for finance_book-only change",
		],
		"restrictions": [
			"target_finance_book must be empty",
			"requires prior dry_run plan_hash",
			"confirm token required",
			"idempotency_key required",
			"max_50_vouchers_per_ral",
			"privileged roles only",
			"no automatic rollback",
		],
		"production_warning": (
			"Development validation only until a separately approved production rollout. "
			"Do not call execute against production without explicit approval."
		),
	}
