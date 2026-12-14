# Copyright (c) 2026, ERPNext Extensions contributors
"""Create and run Repost Accounting Ledger in controlled foreground batches."""

from __future__ import annotations

from typing import Any

import frappe

from erpnext_extensions.iran_accounting.party_account_migration.constants import MAX_VOUCHERS_PER_RAL


def create_and_run_ral(
	*,
	company: str,
	vouchers: list[dict[str, str]],
	migration_id: str | None = None,
) -> dict[str, Any]:
	"""Insert a RAL document and execute ``repost()`` in-process.

	Uses ERPNext's official repost path (including Iran accounting wrappers).
	Does not rewrite GL/PLE tables directly.
	"""
	if not vouchers:
		return {"skipped": True, "reason": "empty_batch"}
	if len(vouchers) > MAX_VOUCHERS_PER_RAL:
		frappe.throw(f"RAL batch exceeds {MAX_VOUCHERS_PER_RAL} vouchers")

	# Ensure allowed types include our doctypes (listed in Accounts Settings).
	ral = frappe.get_doc(
		{
			"doctype": "Repost Accounting Ledger",
			"company": company,
			"delete_cancelled_entries": 0,
			"vouchers": [
				{"voucher_type": v["voucher_type"], "voucher_no": v["voucher_no"]} for v in vouchers
			],
		}
	)
	ral.flags.ignore_permissions = True
	ral.insert()

	# Submit via db_set to avoid racing a background enqueue; then run foreground repost.
	ral.db_set({"docstatus": 1, "status": "Queued"})
	frappe.db.commit()

	from erpnext.accounts.doctype.repost_accounting_ledger.repost_accounting_ledger import repost

	try:
		repost(ral.name, commit=True)
	except Exception:
		frappe.log_error(
			title=f"Party Account Migration RAL failed: {ral.name}",
			reference_doctype="Repost Accounting Ledger",
			reference_name=ral.name,
		)
		status = frappe.db.get_value("Repost Accounting Ledger", ral.name, "status")
		return {
			"ral_name": ral.name,
			"status": status or "Failed",
			"error": frappe.get_traceback(),
			"migration_id": migration_id,
			"voucher_count": len(vouchers),
		}

	ral.reload()
	item_statuses = frappe.get_all(
		"Repost Accounting Ledger Items",
		filters={"parent": ral.name},
		fields=["voucher_type", "voucher_no", "status", "traceback"],
	)
	return {
		"ral_name": ral.name,
		"status": ral.status,
		"migration_id": migration_id,
		"voucher_count": len(vouchers),
		"items": item_statuses,
	}
