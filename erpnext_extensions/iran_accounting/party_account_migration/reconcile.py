# Copyright (c) 2026, ERPNext Extensions contributors
"""Reconcile a completed Repost Accounting Ledger into PAM audit logs without re-running RAL."""

from __future__ import annotations

import json
from typing import Any

import frappe
from frappe.utils import cint, now_datetime

from erpnext_extensions.iran_accounting.party_account_migration import (
	API_VERSION,
	CONFIRM_RECONCILE_RAL,
)
from erpnext_extensions.iran_accounting.party_account_migration.constants import (
	ITEM_FAILED,
	ITEM_REPOSTED,
	ITEM_UPDATED,
	LOG_DOCTYPE,
	RUN_DOCTYPE,
	STATUS_RUNNING,
)
from erpnext_extensions.iran_accounting.party_account_migration.excel_loader import codes_match
from erpnext_extensions.iran_accounting.party_account_migration.validation import require_privileged_user

ITEM_SOURCE_UPDATED = ITEM_UPDATED


def _plan(run) -> dict:
	return json.loads(run.plan_json or "{}")


def _ral_voucher_set(ral_name: str) -> list[dict[str, str]]:
	rows = frappe.get_all(
		"Repost Accounting Ledger Items",
		filters={"parent": ral_name},
		fields=["voucher_type", "voucher_no", "status", "traceback"],
		order_by="idx asc",
	)
	return rows


def _find_matching_plan_batch(plan: dict, ral_vouchers: list[dict]) -> int | None:
	"""Return plan ral_batches index that exactly matches RAL voucher set, else None."""
	ral_set = {(r.voucher_type, r.voucher_no) for r in ral_vouchers}
	for idx, batch in enumerate(plan.get("ral_batches") or []):
		batch_set = {(b["voucher_type"], b["voucher_no"]) for b in batch}
		if batch_set == ral_set:
			return idx
	# Fallback: contiguous slice of unique_vouchers
	unique = plan.get("unique_vouchers") or []
	unique_keys = [(u["voucher_type"], u["voucher_no"]) for u in unique]
	ral_keys = [(r.voucher_type, r.voucher_no) for r in ral_vouchers]
	n = len(ral_keys)
	for i in range(0, len(unique_keys) - n + 1):
		if unique_keys[i : i + n] == ral_keys:
			return i // 50
	return None


def _source_matches_target(row: dict) -> tuple[bool, str]:
	"""Validate live source document already reflects the mapping target."""
	dt = row.get("doctype") or row.get("voucher_type")
	docname = row.get("document_number") or row.get("voucher_no")
	new_code = row.get("new_account_code")
	old_code = row.get("old_account_code")
	party = row.get("party")
	if not dt or not docname or not new_code:
		return False, "incomplete mapping row"

	if dt == "Purchase Invoice":
		val = frappe.db.get_value("Purchase Invoice", docname, "credit_to")
		if codes_match(new_code, val):
			return True, val or ""
		return False, f"credit_to={val}"

	if dt == "Payment Entry":
		paid_to = frappe.db.get_value("Payment Entry", docname, "paid_to")
		paid_from = frappe.db.get_value("Payment Entry", docname, "paid_from")
		if codes_match(new_code, paid_to) or codes_match(new_code, paid_from):
			return True, paid_to if codes_match(new_code, paid_to) else paid_from
		if codes_match(old_code, paid_to) or codes_match(old_code, paid_from):
			return False, f"still_old paid_to={paid_to} paid_from={paid_from}"
		return False, f"paid_to={paid_to} paid_from={paid_from}"

	if dt == "Journal Entry":
		line_names = row.get("je_line_names") or []
		if isinstance(line_names, str):
			try:
				line_names = json.loads(line_names or "[]")
			except Exception:
				line_names = []
		filters = {"parent": docname}
		lines = frappe.get_all(
			"Journal Entry Account",
			filters=filters,
			fields=["name", "account", "party"],
		)
		if line_names:
			lines = [l for l in lines if l.name in set(line_names)]
		elif party:
			lines = [
				l
				for l in lines
				if l.party == party and (codes_match(old_code, l.account) or codes_match(new_code, l.account))
			]
		else:
			lines = [
				l for l in lines if codes_match(old_code, l.account) or codes_match(new_code, l.account)
			]
		if not lines:
			return False, "no matching JE lines"
		still_old = [l.name for l in lines if codes_match(old_code, l.account) and not codes_match(new_code, l.account)]
		if still_old:
			return False, f"JE lines still on old account: {still_old}"
		if not any(codes_match(new_code, l.account) for l in lines):
			return False, "no JE lines on new account"
		return True, ";".join(l.account for l in lines)

	return False, f"unsupported doctype {dt}"


def _unique_voucher_status_counts(migration_id: str) -> dict[str, int]:
	"""Authoritative unique-voucher counts from logs (Reposted wins over Failed/Source Updated)."""
	rows = frappe.get_all(
		LOG_DOCTYPE,
		filters={"migration_run": migration_id},
		fields=["voucher_type", "voucher_no", "item_status"],
	)
	by_v: dict[tuple[str, str], set[str]] = {}
	for r in rows:
		by_v.setdefault((r.voucher_type, r.voucher_no), set()).add(r.item_status)

	counts = {
		"Reposted": 0,
		"Verified": 0,
		"Source Updated": 0,
		"Failed": 0,
		"Pending": 0,
		"other": 0,
	}
	for statuses in by_v.values():
		if ITEM_REPOSTED in statuses or "Verified" in statuses:
			counts["Reposted"] += 1
		elif ITEM_SOURCE_UPDATED in statuses and ITEM_FAILED not in statuses:
			counts["Source Updated"] += 1
		elif ITEM_FAILED in statuses:
			counts["Failed"] += 1
		elif "Pending" in statuses:
			counts["Pending"] += 1
		else:
			counts["other"] += 1
	counts["unique_logged"] = len(by_v)
	return counts


def reconcile_ral(
	*,
	migration_id: str | None = None,
	ral_name: str | None = None,
	confirm: str | None = None,
	expected_plan_hash: str | None = None,
	expected_mapping_hash: str | None = None,
) -> dict[str, Any]:
	"""Mark migration logs Reposted for vouchers already completed by ``ral_name``.

	Does **not** create or execute any Repost Accounting Ledger document.
	"""
	user = require_privileged_user()
	if str(confirm or "").strip() != CONFIRM_RECONCILE_RAL:
		frappe.throw(f"confirm must equal {CONFIRM_RECONCILE_RAL}", frappe.ValidationError)
	if not migration_id or not frappe.db.exists(RUN_DOCTYPE, migration_id):
		frappe.throw("migration_id not found", frappe.ValidationError)
	if not ral_name or not frappe.db.exists("Repost Accounting Ledger", ral_name):
		frappe.throw("ral_name not found", frappe.ValidationError)

	run = frappe.get_doc(RUN_DOCTYPE, migration_id)
	idem = run.idempotency_key
	from erpnext_extensions.iran_accounting.party_account_migration.service import (
		_acquire_lock,
		_release_lock,
	)

	_acquire_lock(idem, migration_id, ttl=1800)
	try:
		return _reconcile_ral_locked(
			run=run,
			ral_name=ral_name,
			user=user,
			expected_plan_hash=expected_plan_hash,
			expected_mapping_hash=expected_mapping_hash,
		)
	finally:
		_release_lock(idem)


def _reconcile_ral_locked(
	*,
	run,
	ral_name: str,
	user: str,
	expected_plan_hash: str | None,
	expected_mapping_hash: str | None,
) -> dict[str, Any]:
	# Reload under lock
	run = frappe.get_doc(RUN_DOCTYPE, run.name)
	plan = _plan(run)

	if expected_plan_hash and expected_plan_hash != run.plan_hash:
		frappe.throw("plan_hash mismatch — refusing reconcile", frappe.ValidationError)
	if expected_mapping_hash and expected_mapping_hash != run.mapping_hash:
		frappe.throw("mapping_hash mismatch — refusing reconcile", frappe.ValidationError)

	ral = frappe.get_doc("Repost Accounting Ledger", ral_name)
	if cint(ral.docstatus) != 1:
		frappe.throw(f"RAL {ral_name} is not submitted", frappe.ValidationError)
	if (ral.status or "") != "Completed":
		frappe.throw(f"RAL {ral_name} status is {ral.status!r}, expected Completed", frappe.ValidationError)
	if (ral.error_log or "").strip():
		frappe.throw(f"RAL {ral_name} has error_log set; refusing reconcile", frappe.ValidationError)

	ral_items = _ral_voucher_set(ral_name)
	if not ral_items:
		frappe.throw(f"RAL {ral_name} has no voucher items", frappe.ValidationError)

	bad_status = [r for r in ral_items if (r.status or "Reposted") not in ("Reposted", "Skipped", "")]
	# ERPNext may leave empty status when parent Completed; treat empty as ok when parent Completed
	hard_bad = [r for r in ral_items if r.status and r.status not in ("Reposted", "Skipped")]
	if hard_bad:
		frappe.throw(
			f"RAL {ral_name} has non-success item statuses: "
			+ ", ".join(f"{r.voucher_no}:{r.status}" for r in hard_bad[:10]),
			frappe.ValidationError,
		)

	batch_idx = _find_matching_plan_batch(plan, ral_items)
	if batch_idx is None:
		frappe.throw(
			f"RAL {ral_name} voucher set does not match any plan batch for {run.name}",
			frappe.ValidationError,
		)

	plan_keys = {(u["voucher_type"], u["voucher_no"]) for u in (plan.get("unique_vouchers") or [])}
	for r in ral_items:
		if (r.voucher_type, r.voucher_no) not in plan_keys:
			frappe.throw(
				f"RAL voucher {r.voucher_type} {r.voucher_no} is not in migration plan",
				frappe.ValidationError,
			)

	# Build mapping rows by voucher for source checks
	rows_by_v: dict[tuple[str, str], list[dict]] = {}
	for row in plan.get("rows") or []:
		key = (row.get("doctype"), row.get("document_number"))
		rows_by_v.setdefault(key, []).append(row)

	# Reject cancelled / non-migratable
	for r in ral_items:
		key = (r.voucher_type, r.voucher_no)
		for row in rows_by_v.get(key, []):
			if row.get("validation_status") in (
				"CANCELLED_DOCUMENT",
				"NEW_ACCOUNT_NOT_FOUND",
				"COMPANY_MISMATCH",
				"PARTY_MISMATCH",
				"OLD_ACCOUNT_MISMATCH",
			):
				frappe.throw(
					f"{r.voucher_no} has hard-invalid validation_status={row.get('validation_status')}",
					frappe.ValidationError,
				)

	# Conflicting RAL references + source validation
	already_ok = 0
	to_update: list[tuple[str, str]] = []
	source_failures = []
	for r in ral_items:
		key = (r.voucher_type, r.voucher_no)
		logs = frappe.get_all(
			LOG_DOCTYPE,
			filters={"migration_run": run.name, "voucher_type": r.voucher_type, "voucher_no": r.voucher_no},
			fields=["name", "item_status", "ral_reference", "error_message", "reconciliation_note", "party"],
		)
		# Conflicting RAL
		for log in logs:
			if log.ral_reference and log.ral_reference != ral_name and log.item_status in (ITEM_REPOSTED, "Verified"):
				frappe.throw(
					f"{r.voucher_no} already reconciled to conflicting RAL {log.ral_reference}",
					frappe.ValidationError,
				)

		# Source checks against plan rows (or synthesize from logs)
		plan_rows = rows_by_v.get(key) or []
		if not plan_rows and logs:
			# minimal synthetic from log fields
			for log in logs:
				full = frappe.get_doc(LOG_DOCTYPE, log.name)
				plan_rows.append(
					{
						"doctype": r.voucher_type,
						"document_number": r.voucher_no,
						"old_account_code": full.old_account_code,
						"new_account_code": full.new_account_code,
						"party": full.party,
						"je_line_names": full.je_line_names,
					}
				)
		if not plan_rows:
			source_failures.append({"voucher_no": r.voucher_no, "reason": "no plan/log mapping rows"})
			continue

		# Validate each mapped party/row
		ok_all = True
		for prow in plan_rows:
			if prow.get("validation_status") and prow.get("validation_status") not in (
				"VALID",
				"ALREADY_MIGRATED",
				None,
				"",
			):
				# skip non-migratable companion rows
				if prow.get("validation_status") == "CANCELLED_DOCUMENT":
					ok_all = False
					source_failures.append({"voucher_no": r.voucher_no, "reason": "cancelled mapping row"})
					break
			ok, detail = _source_matches_target(prow)
			if not ok:
				ok_all = False
				source_failures.append({"voucher_no": r.voucher_no, "reason": detail, "party": prow.get("party")})
				break
		if not ok_all:
			continue

		# Idempotent already reconciled
		if logs and all(
			(log.item_status == ITEM_REPOSTED and (log.ral_reference == ral_name or not log.ral_reference))
			for log in logs
		) and any(log.ral_reference == ral_name for log in logs):
			already_ok += 1
			continue

		to_update.append(key)

	if source_failures:
		frappe.throw(
			"Source account validation failed for "
			+ json.dumps(source_failures[:20], ensure_ascii=False),
			frappe.ValidationError,
		)

	# Apply audit updates
	ts = now_datetime()
	updated_logs = 0
	updated_vouchers = 0
	for vt, vn in to_update:
		logs = frappe.get_all(
			LOG_DOCTYPE,
			filters={"migration_run": run.name, "voucher_type": vt, "voucher_no": vn},
			fields=["name", "item_status", "error_message", "reconciliation_note", "ral_reference"],
		)
		if not logs:
			# Create a minimal audit row so counters remain complete (should be rare)
			doc = frappe.get_doc(
				{
					"doctype": LOG_DOCTYPE,
					"migration_run": run.name,
					"voucher_type": vt,
					"voucher_no": vn,
					"item_status": ITEM_REPOSTED,
					"ral_reference": ral_name,
					"reconciliation_note": (
						f"Audit reconciliation from completed RAL {ral_name} by {user} at {ts}; "
						"no new RAL executed; log created because prior row was missing."
					),
					"processed_at": ts,
				}
			)
			doc.flags.ignore_permissions = True
			doc.insert(ignore_permissions=True)
			updated_logs += 1
			updated_vouchers += 1
			continue

		for log in logs:
			prior_status = log.item_status
			note = (
				f"Audit reconciliation from completed RAL {ral_name} by {user} at {ts}; "
				f"prior_status={prior_status}; no new RAL executed. "
				"Original error_message preserved if present."
			)
			if log.reconciliation_note:
				note = (log.reconciliation_note + "\n" + note)[:4000]
			# Preserve error_message; do not clear historical evidence
			frappe.db.set_value(
				LOG_DOCTYPE,
				log.name,
				{
					"item_status": ITEM_REPOSTED,
					"ral_reference": ral_name,
					"reconciliation_note": note,
					"processed_at": ts,
				},
				update_modified=True,
			)
			updated_logs += 1
		updated_vouchers += 1

	# Update run metadata / counters from authoritative logs
	counts = _unique_voucher_status_counts(run.name)
	ral_refs = json.loads(run.ral_refs_json or "[]")
	# Ensure this RAL is recorded once
	if not any(isinstance(x, dict) and x.get("ral_name") == ral_name for x in ral_refs):
		ral_refs.append(
			{
				"ral_name": ral_name,
				"status": "Completed",
				"migration_id": run.name,
				"voucher_count": len(ral_items),
				"reconciled_audit_only": True,
				"batch_index": batch_idx,
			}
		)

	frappe.db.set_value(
		RUN_DOCTYPE,
		run.name,
		{
			"last_ral": ral_name,
			"last_activity": ts,
			"completed_vouchers": counts.get("Reposted", 0),
			"failed_vouchers": counts.get("Failed", 0),
			"ral_refs_json": json.dumps(ral_refs, ensure_ascii=False, default=str),
			# Leave status Running/Queued if incomplete; do not mark Completed here
			"status": run.status if run.status not in ("Draft", "Dry Run") else STATUS_RUNNING,
			"remarks": (
				(run.remarks or "")
				+ f"\nReconciled RAL {ral_name} (audit only) by {user} at {ts}; "
				f"reposted_unique={counts.get('Reposted')}"
			)[:1000],
		},
	)
	frappe.db.commit()

	return {
		"api_version": API_VERSION,
		"migration_id": run.name,
		"ral_name": ral_name,
		"batch_index": batch_idx,
		"ral_voucher_count": len(ral_items),
		"vouchers_already_reconciled": already_ok,
		"vouchers_newly_reconciled": updated_vouchers,
		"logs_updated": updated_logs,
		"unique_status_counts": counts,
		"update_party_masters": 0,
		"party_master_updates_out_of_scope": True,
		"executed_new_ral": False,
		"idempotent_replay": updated_vouchers == 0 and already_ok == len(ral_items),
	}
