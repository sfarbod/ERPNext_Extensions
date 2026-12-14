# Copyright (c) 2026, ERPNext Extensions contributors
from __future__ import annotations

import hashlib
import json
from typing import Any

import frappe
from frappe.utils import now_datetime

from erpnext_extensions.iran_accounting.party_account_migration import (
	API_VERSION,
	CONFIRM_EXECUTE,
	CONFIRM_ROLLBACK,
	DEFAULT_COMPANY,
)
from erpnext_extensions.iran_accounting.party_account_migration.constants import (
	ITEM_ALREADY,
	ITEM_FAILED,
	ITEM_INVALID,
	ITEM_PENDING,
	ITEM_REPOSTED,
	ITEM_SKIPPED,
	ITEM_UPDATED,
	ITEM_VERIFIED,
	LOG_DOCTYPE,
	RUN_DOCTYPE,
	STATUS_COMPLETED,
	STATUS_DRY_RUN,
	STATUS_FAILED,
	STATUS_PARTIAL,
	STATUS_QUEUED,
	STATUS_ROLLED_BACK,
	STATUS_RUNNING,
)
from erpnext_extensions.iran_accounting.party_account_migration.excel_loader import (
	account_code,
	codes_match,
	load_mapping_rows,
)
from erpnext_extensions.iran_accounting.party_account_migration.ral_runner import create_and_run_ral
from erpnext_extensions.iran_accounting.party_account_migration.validation import (
	build_dry_run_plan,
	require_privileged_user,
	resolve_account,
)


def _lock_key(idempotency_key: str) -> str:
	return f"party_account_migration::lock::{idempotency_key}"


def _acquire_lock(idempotency_key: str, migration_id: str, ttl: int = 7200) -> None:
	cache = frappe.cache()
	key = _lock_key(idempotency_key)
	existing = cache.get_value(key)
	if existing and existing != migration_id:
		frappe.throw(f"Migration lock held by {existing}", frappe.ValidationError)
	cache.set_value(key, migration_id, expires_in_sec=ttl)


def _release_lock(idempotency_key: str) -> None:
	frappe.cache().delete_value(_lock_key(idempotency_key))


def ensure_doctypes() -> None:
	"""Reload DocTypes if present; migrate creates them."""
	for dt in (RUN_DOCTYPE, LOG_DOCTYPE):
		if frappe.db.exists("DocType", dt):
			frappe.clear_cache(doctype=dt)


def dry_run(
	*,
	excel_path: str | None = None,
	mapping_json=None,
	company: str | None = None,
	persist: bool | int = 1,
) -> dict[str, Any]:
	require_privileged_user()
	ensure_doctypes()
	company = company or DEFAULT_COMPANY
	rows, source, digest = load_mapping_rows(excel_path=excel_path, mapping_json=mapping_json)
	plan = build_dry_run_plan(rows, company=company)
	plan_hash = hashlib.sha256(
		json.dumps(
			{
				"digest": digest,
				"unique_vouchers": plan["unique_vouchers"],
				"party_master_updates": plan["party_master_updates"],
			},
			sort_keys=True,
			default=str,
		).encode()
	).hexdigest()

	result = {
		"api_version": API_VERSION,
		"company": company,
		"mapping_source": source,
		"mapping_hash": digest,
		"plan_hash": plan_hash,
		"confirm_execute": CONFIRM_EXECUTE,
		"dry_run_only": True,
		"scope": {
			"includes": [
				"Purchase Invoice.credit_to",
				"Payment Entry.paid_to",
				"Journal Entry Account.account",
				"Repost Accounting Ledger (GL + PLE)",
			],
			"excludes": ["Supplier Party Account master defaults"],
		},
		**{k: v for k, v in plan.items() if k != "rows"},
		"row_sample": plan["rows"][:20],
		"invalid_sample": [r for r in plan["rows"] if r["validation_status"] not in ("VALID", "ALREADY_MIGRATED")][
			:30
		],
	}

	if int(persist or 0) and frappe.db.exists("DocType", RUN_DOCTYPE):
		run = frappe.get_doc(
			{
				"doctype": RUN_DOCTYPE,
				"company": company,
				"status": STATUS_DRY_RUN,
				"mapping_source": source[:140],
				"mapping_hash": digest,
				"plan_hash": plan_hash,
				"idempotency_key": f"dryrun-{plan_hash[:16]}",
				"total_rows": plan["total_rows"],
				"unique_vouchers": plan["unique_vouchers_to_repost"],
				"valid_rows": plan["valid_rows"],
				"invalid_rows": plan["invalid_rows"],
				"already_migrated_rows": plan["already_migrated_rows"],
				"estimated_ral_batches": plan["estimated_ral_batches"],
				"plan_json": json.dumps(
					{
						"unique_vouchers": plan["unique_vouchers"],
						"ral_batches": plan["ral_batches"],
						"party_master_updates": plan["party_master_updates"],
						"rows": plan["rows"],
						"status_counts": plan["status_counts"],
						"financial_by_status": plan["financial_by_status"],
					},
					ensure_ascii=False,
					default=str,
				),
				"remarks": "Dry-run only — no mutations",
			}
		)
		run.flags.ignore_permissions = True
		run.insert()
		frappe.db.commit()
		result["migration_id"] = run.name
	else:
		result["migration_id"] = None
		result["rows"] = plan["rows"]

	# Always stash full plan for execute (cache + optional private file)
	frappe.cache().set_value(f"pam::plan::{plan_hash}", plan, expires_in_sec=86400)
	return result


def execute(
	*,
	confirm: str | None = None,
	idempotency_key: str | None = None,
	plan_hash: str | None = None,
	migration_id: str | None = None,
	excel_path: str | None = None,
	mapping_json=None,
	company: str | None = None,
	update_party_masters: bool | int = 0,
	max_batches: int | None = None,
	voucher_limit: int | None = None,
	run_async: bool | int = 1,
) -> dict[str, Any]:
	"""Execute document account corrections + RAL.

	Supplier Party Account master updates are **out of scope** and always disabled.

	``run_async=1`` (default) enqueues a long RQ job and returns immediately so
	Nginx / proxy timeouts cannot orphan an in-flight HTTP worker.
	"""
	user = require_privileged_user()
	ensure_doctypes()
	if str(confirm or "").strip() != CONFIRM_EXECUTE:
		frappe.throw(f"confirm must equal {CONFIRM_EXECUTE}", frappe.ValidationError)
	if not idempotency_key:
		frappe.throw("idempotency_key is required", frappe.ValidationError)

	# Hard force: Supplier Party Account masters are never updated by this API.
	if int(update_party_masters or 0):
		frappe.msgprint(
			"update_party_masters is out of scope and ignored.",
			alert=True,
			indicator="orange",
		)
	update_party_masters = 0

	company = company or DEFAULT_COMPANY

	# Resume existing run
	existing = frappe.db.get_value(
		RUN_DOCTYPE,
		{"idempotency_key": idempotency_key},
		["name", "status", "plan_hash", "mapping_hash"],
		as_dict=True,
	) if frappe.db.exists("DocType", RUN_DOCTYPE) else None

	if existing and existing.status in (STATUS_COMPLETED, STATUS_ROLLED_BACK):
		return status(migration_id=existing.name)

	# If migration_id provided, it must match the idempotency key's run when both exist
	if existing and migration_id and existing.name != migration_id:
		frappe.throw(
			f"idempotency_key belongs to {existing.name}, not {migration_id}",
			frappe.ValidationError,
		)

	# Concurrent execution protection (active lock held by this or another worker)
	if existing:
		held = frappe.cache().get_value(_lock_key(idempotency_key))
		if held and existing.status in (STATUS_QUEUED, STATUS_RUNNING):
			# Allow orphaned Running with expired lock (held is falsy). If lock present, refuse.
			frappe.throw(
				f"Migration {existing.name} is already {existing.status} (lock={held}). "
				"Poll status() or wait for the background job.",
				frappe.ValidationError,
			)

	stored_plan = None
	plan = None
	if plan_hash:
		plan = frappe.cache().get_value(f"pam::plan::{plan_hash}")
	if not plan and migration_id and frappe.db.exists(RUN_DOCTYPE, migration_id):
		run_doc = frappe.get_doc(RUN_DOCTYPE, migration_id)
		if plan_hash and run_doc.plan_hash and plan_hash != run_doc.plan_hash:
			frappe.throw("plan_hash does not match migration run", frappe.ValidationError)
		plan_hash = plan_hash or run_doc.plan_hash
		stored_plan = json.loads(run_doc.plan_json or "{}")
		plan = stored_plan
		if plan and "rows" in plan:
			plan = {
				**plan,
				"unique_vouchers_to_repost": len(plan.get("unique_vouchers") or []),
				"estimated_ral_batches": len(plan.get("ral_batches") or []),
			}
	if not plan and existing:
		run_doc = frappe.get_doc(RUN_DOCTYPE, existing.name)
		if plan_hash and run_doc.plan_hash and plan_hash != run_doc.plan_hash:
			frappe.throw("plan_hash does not match migration run", frappe.ValidationError)
		plan_hash = plan_hash or run_doc.plan_hash
		stored_plan = json.loads(run_doc.plan_json or "{}")
		plan = stored_plan
		if plan and "rows" in plan:
			plan = {
				**plan,
				"unique_vouchers_to_repost": len(plan.get("unique_vouchers") or []),
				"estimated_ral_batches": len(plan.get("ral_batches") or []),
			}

	if not plan:
		# rebuild dry-run
		rows, source, digest = load_mapping_rows(excel_path=excel_path, mapping_json=mapping_json)
		plan = build_dry_run_plan(rows, company=company)
		plan_hash = hashlib.sha256(
			json.dumps(
				{"digest": digest, "unique_vouchers": plan["unique_vouchers"]},
				sort_keys=True,
				default=str,
			).encode()
		).hexdigest()
		source_label, mapping_hash = source, digest
	else:
		source_label = excel_path or "cached_plan"
		mapping_hash = (existing.mapping_hash if existing else None) or plan_hash

	# Revalidate live
	rows_for_reload = plan.get("rows")
	if rows_for_reload:
		# convert debit/credit back
		from decimal import Decimal

		norm = []
		for r in rows_for_reload:
			nr = dict(r)
			nr["debit"] = Decimal(str(r.get("debit") or 0))
			nr["credit"] = Decimal(str(r.get("credit") or 0))
			norm.append(nr)
		live = build_dry_run_plan(norm, company=company)
	else:
		rows, source_label, mapping_hash = load_mapping_rows(excel_path=excel_path, mapping_json=mapping_json)
		live = build_dry_run_plan(rows, company=company)

	# Resume must keep original unique voucher order from the stored plan so
	# reconciled batches remain skippable in the same sequence.
	if stored_plan and stored_plan.get("unique_vouchers"):
		live["unique_vouchers"] = stored_plan["unique_vouchers"]
		live["unique_vouchers_to_repost"] = len(stored_plan["unique_vouchers"])
		if stored_plan.get("ral_batches"):
			live["ral_batches"] = stored_plan["ral_batches"]

	invalid = live["invalid_rows"]
	if invalid:
		hard = [
			r
			for r in live["rows"]
			if r["validation_status"]
			in (
				"NEW_ACCOUNT_NOT_FOUND",
				"COMPANY_MISMATCH",
				"PARTY_MISMATCH",
				"OLD_ACCOUNT_MISMATCH",
				"CANCELLED_DOCUMENT",
			)
		]
		# Cancelled mapping rows are excluded from unique_vouchers; do not block resume.
		hard_blocking = [r for r in hard if r["validation_status"] != "CANCELLED_DOCUMENT"]
		if hard_blocking and not voucher_limit:
			frappe.throw(
				f"Dry-run has {len(hard_blocking)} hard-invalid rows; refuse execute. Re-run dry_run.",
				frappe.ValidationError,
			)

	if existing:
		run_name = existing.name
		run = frappe.get_doc(RUN_DOCTYPE, run_name)
		if not frappe.db.exists(LOG_DOCTYPE, {"migration_run": run_name}):
			_seed_logs(run_name, live["rows"])
	else:
		run = frappe.get_doc(
			{
				"doctype": RUN_DOCTYPE,
				"company": company,
				"status": STATUS_QUEUED,
				"mapping_source": str(source_label)[:140],
				"mapping_hash": mapping_hash,
				"plan_hash": plan_hash,
				"idempotency_key": idempotency_key,
				"total_rows": live["total_rows"],
				"unique_vouchers": live["unique_vouchers_to_repost"],
				"valid_rows": live["valid_rows"],
				"invalid_rows": live["invalid_rows"],
				"already_migrated_rows": live["already_migrated_rows"],
				"estimated_ral_batches": live["estimated_ral_batches"],
				"plan_json": json.dumps(
					{
						"unique_vouchers": live["unique_vouchers"],
						"ral_batches": live["ral_batches"],
						"party_master_updates": live["party_master_updates"],
						"rows": live["rows"],
						"status_counts": live["status_counts"],
						"financial_by_status": live["financial_by_status"],
					},
					ensure_ascii=False,
					default=str,
				),
				"started_by": user,
				"started_at": now_datetime(),
			}
		)
		run.flags.ignore_permissions = True
		run.insert()
		run_name = run.name
		_seed_logs(run_name, live["rows"])

	# Persist live plan snapshot used for this execution (for worker)
	frappe.cache().set_value(
		f"pam::live::{run_name}",
		{
			"company": company,
			"live": live,
			"update_party_masters": 0,
			"max_batches": int(max_batches) if max_batches not in (None, "") else None,
			"voucher_limit": int(voucher_limit) if voucher_limit not in (None, "") else None,
			"idempotency_key": idempotency_key,
		},
		expires_in_sec=86400,
	)

	_acquire_lock(idempotency_key, run_name)
	frappe.db.set_value(
		RUN_DOCTYPE,
		run_name,
		{
			"status": STATUS_QUEUED if int(run_async or 0) else STATUS_RUNNING,
			"started_by": user,
			"started_at": now_datetime(),
			"last_activity": now_datetime(),
		},
	)
	frappe.db.commit()

	if int(run_async or 0):
		try:
			job = frappe.enqueue(
				"erpnext_extensions.iran_accounting.party_account_migration.service.run_execute_job",
				queue="long",
				timeout=14400,
				job_name=f"pam-execute-{run_name}",
				migration_id=run_name,
				idempotency_key=idempotency_key,
				enqueue_after_commit=True,
			)
		except Exception:
			_release_lock(idempotency_key)
			raise
		job_id = getattr(job, "id", None) or getattr(job, "job_id", None) or str(job)
		frappe.db.set_value(RUN_DOCTYPE, run_name, {"background_job_id": job_id})
		frappe.db.commit()
		# Keep lock held (same migration_id); worker refreshes TTL and releases in finally.
		return {
			"api_version": API_VERSION,
			"migration_id": run_name,
			"status": STATUS_QUEUED,
			"async": True,
			"background_job_id": job_id,
			"message": "Execution enqueued on long queue; poll status().",
			"update_party_masters": 0,
			"party_master_updates_out_of_scope": True,
		}

	try:
		result = _execute_batches(
			run_name=run_name,
			company=company,
			live=live,
			update_party_masters=False,
			max_batches=int(max_batches) if max_batches not in (None, "") else None,
			voucher_limit=int(voucher_limit) if voucher_limit not in (None, "") else None,
		)
	except Exception:
		frappe.db.set_value(RUN_DOCTYPE, run_name, {"status": STATUS_FAILED, "last_error": frappe.get_traceback()[:4000]})
		frappe.db.commit()
		_release_lock(idempotency_key)
		raise
	finally:
		_release_lock(idempotency_key)

	return result


def run_execute_job(migration_id: str, idempotency_key: str) -> dict[str, Any]:
	"""RQ worker entrypoint for async PAM execute."""
	frappe.set_user("Administrator")
	payload = frappe.cache().get_value(f"pam::live::{migration_id}")
	if not payload:
		# Rebuild from stored plan
		run = frappe.get_doc(RUN_DOCTYPE, migration_id)
		from decimal import Decimal

		plan = json.loads(run.plan_json or "{}")
		norm = []
		for r in plan.get("rows") or []:
			nr = dict(r)
			nr["debit"] = Decimal(str(r.get("debit") or 0))
			nr["credit"] = Decimal(str(r.get("credit") or 0))
			norm.append(nr)
		live = build_dry_run_plan(norm, company=run.company)
		if plan.get("unique_vouchers"):
			live["unique_vouchers"] = plan["unique_vouchers"]
		payload = {
			"company": run.company,
			"live": live,
			"update_party_masters": 0,
			"max_batches": None,
			"voucher_limit": None,
			"idempotency_key": idempotency_key or run.idempotency_key,
		}

	_acquire_lock(payload["idempotency_key"], migration_id)
	frappe.db.set_value(RUN_DOCTYPE, migration_id, {"status": STATUS_RUNNING, "last_activity": now_datetime()})
	frappe.db.commit()
	try:
		result = _execute_batches(
			run_name=migration_id,
			company=payload["company"],
			live=payload["live"],
			update_party_masters=False,
			max_batches=payload.get("max_batches"),
			voucher_limit=payload.get("voucher_limit"),
		)
		return result
	except Exception:
		frappe.db.set_value(
			RUN_DOCTYPE,
			migration_id,
			{"status": STATUS_FAILED, "last_error": frappe.get_traceback()[:4000]},
		)
		frappe.db.commit()
		raise
	finally:
		_release_lock(payload["idempotency_key"])


def _seed_logs(run_name: str, rows: list[dict]) -> None:
	if not frappe.db.exists("DocType", LOG_DOCTYPE):
		return
	# Avoid duplicating on resume
	if frappe.db.exists(LOG_DOCTYPE, {"migration_run": run_name}):
		return
	for idx, r in enumerate(rows):
		status = (
			ITEM_PENDING
			if r["validation_status"] == "VALID"
			else (ITEM_ALREADY if r["validation_status"] == "ALREADY_MIGRATED" else ITEM_INVALID)
		)
		doc = frappe.get_doc(
			{
				"doctype": LOG_DOCTYPE,
				"migration_run": run_name,
				"ordinal": idx + 1,
				"excel_row": r.get("excel_row"),
				"voucher_type": r.get("doctype"),
				"voucher_no": r.get("document_number"),
				"party": r.get("party"),
				"old_account_code": r.get("old_account_code"),
				"new_account_code": r.get("new_account_code"),
				"old_account": r.get("old_account_name"),
				"new_account": r.get("new_account_name"),
				"previous_source_value": r.get("actual_account"),
				"item_status": status,
				"validation_status": r.get("validation_status"),
				"je_line_names": json.dumps(r.get("je_line_names") or []),
				"remarks": (r.get("identified_issue") or "")[:140],
			}
		)
		doc.flags.ignore_permissions = True
		doc.insert(ignore_permissions=True)
		if idx and idx % 100 == 0:
			frappe.db.commit()
	frappe.db.commit()


def _execute_batches(
	*,
	run_name: str,
	company: str,
	live: dict,
	update_party_masters: bool,
	max_batches: int | None,
	voucher_limit: int | None,
) -> dict[str, Any]:
	vouchers = list(live.get("unique_vouchers") or [])
	if voucher_limit:
		vouchers = vouchers[:voucher_limit]
	batches = [vouchers[i : i + 50] for i in range(0, len(vouchers), 50)]
	if max_batches is not None:
		batches = batches[:max_batches]

	rows_by_voucher = defaultdict_list(live.get("rows") or [])
	ral_refs = []
	completed = failed = 0

	# Skip already completed vouchers on resume
	done = set()
	if frappe.db.exists("DocType", LOG_DOCTYPE):
		for row in frappe.get_all(
			LOG_DOCTYPE,
			filters={"migration_run": run_name, "item_status": ["in", [ITEM_REPOSTED, ITEM_VERIFIED, ITEM_SKIPPED, ITEM_ALREADY]]},
			fields=["voucher_type", "voucher_no"],
		):
			done.add((row.voucher_type, row.voucher_no))

	for batch_idx, batch in enumerate(batches):
		batch = [v for v in batch if (v["voucher_type"], v["voucher_no"]) not in done]
		if not batch:
			continue

		# 1) Update source fields for all rows targeting vouchers in batch
		for v in batch:
			for row in rows_by_voucher.get((v["voucher_type"], v["voucher_no"]), []):
				if row.get("validation_status") not in ("VALID", "ALREADY_MIGRATED"):
					_log_update(run_name, row, ITEM_INVALID, error=row.get("identified_issue"))
					continue
				try:
					prev, newv, skipped = _update_source_fields(row)
					_log_update(
						run_name,
						row,
						ITEM_SKIPPED if skipped else ITEM_UPDATED,
						previous=prev,
						updated=newv,
					)
				except Exception:
					_log_update(run_name, row, ITEM_FAILED, error=frappe.get_traceback())
					frappe.log_error(
						title=f"PAM source update failed {row.get('document_number')}",
						message=frappe.get_traceback(),
					)
					frappe.db.commit()
					# continue other rows; RAL outcome decides voucher success
		frappe.db.commit()

		# 2) RAL for unique vouchers in batch
		ral_result = create_and_run_ral(company=company, vouchers=batch, migration_id=run_name)
		ral_refs.append(ral_result)
		frappe.db.set_value(
			RUN_DOCTYPE,
			run_name,
			{
				"last_ral": ral_result.get("ral_name"),
				"last_activity": now_datetime(),
				"ral_refs_json": json.dumps(ral_refs, default=str),
			},
		)

		item_map = {}
		for i in ral_result.get("items") or []:
			vt = i.get("voucher_type") if isinstance(i, dict) else i.voucher_type
			vn = i.get("voucher_no") if isinstance(i, dict) else i.voucher_no
			item_map[(vt, vn)] = i
		for v in batch:
			st = item_map.get((v["voucher_type"], v["voucher_no"]))
			st_status = None
			st_tb = None
			if st is not None:
				st_status = st.get("status") if isinstance(st, dict) else st.status
				st_tb = st.get("traceback") if isinstance(st, dict) else st.traceback
			ok = (st_status in ("Reposted", "Skipped")) or ral_result.get("status") == "Completed"
			if ok:
				completed += 1
				_mark_voucher(run_name, v["voucher_type"], v["voucher_no"], ITEM_REPOSTED, ral=ral_result.get("ral_name"))
			else:
				failed += 1
				tb = st_tb or ral_result.get("error") or ral_result.get("status")
				_mark_voucher(
					run_name,
					v["voucher_type"],
					v["voucher_no"],
					ITEM_FAILED,
					ral=ral_result.get("ral_name"),
					error=str(tb)[:500],
				)
		frappe.db.commit()

	# Supplier Party Account masters are explicitly out of scope.
	party_results = []
	if update_party_masters:
		frappe.msgprint(
			"update_party_masters=1 is deprecated/out of scope for Party Account Migration; skipping.",
			alert=True,
			indicator="orange",
		)
		party_results = []

	# Authoritative counters from logs (includes previously Reposted + reconciled).
	from erpnext_extensions.iran_accounting.party_account_migration.reconcile import (
		_unique_voucher_status_counts,
	)

	counts = _unique_voucher_status_counts(run_name)
	total_target = len(vouchers)
	completed_total = counts.get("Reposted", 0)
	failed_total = counts.get("Failed", 0)
	pending_total = max(total_target - completed_total - failed_total, 0)

	if pending_total == 0 and failed_total == 0:
		final_status = STATUS_COMPLETED
	elif completed_total and (failed_total or pending_total):
		final_status = STATUS_PARTIAL
	elif failed_total and not completed_total:
		final_status = STATUS_FAILED
	else:
		final_status = STATUS_PARTIAL if completed_total else STATUS_FAILED

	# Merge ral refs
	existing_refs = json.loads(frappe.db.get_value(RUN_DOCTYPE, run_name, "ral_refs_json") or "[]")
	merged = list(existing_refs)
	seen = {x.get("ral_name") for x in merged if isinstance(x, dict)}
	for ref in ral_refs:
		if isinstance(ref, dict) and ref.get("ral_name") and ref.get("ral_name") not in seen:
			merged.append(ref)
			seen.add(ref.get("ral_name"))

	frappe.db.set_value(
		RUN_DOCTYPE,
		run_name,
		{
			"status": final_status,
			"completed_vouchers": completed_total,
			"failed_vouchers": failed_total,
			"completed_at": now_datetime() if final_status == STATUS_COMPLETED else None,
			"last_activity": now_datetime(),
			"ral_refs_json": json.dumps(merged, ensure_ascii=False, default=str),
			"party_master_json": json.dumps(
				{
					"out_of_scope": True,
					"note": "Supplier Party Account master updates are excluded from this migration.",
					"results": party_results,
				},
				default=str,
			),
		},
	)
	frappe.db.commit()

	return {
		"api_version": API_VERSION,
		"migration_id": run_name,
		"status": final_status,
		"completed_vouchers": completed_total,
		"failed_vouchers": failed_total,
		"session_completed": completed,
		"session_failed": failed,
		"pending_vouchers": pending_total,
		"unique_status_counts": counts,
		"ral_refs": merged,
		"party_master_updates": [],
		"party_master_updates_out_of_scope": True,
		"batches_processed": len([b for b in batches if b]),
	}


def defaultdict_list(rows: list[dict]) -> dict:
	from collections import defaultdict

	out = defaultdict(list)
	for r in rows:
		out[(r.get("doctype"), r.get("document_number"))].append(r)
	return out


def _update_source_fields(row: dict) -> tuple[str, str, bool]:
	"""Update source document account fields. Returns (previous, new, skipped)."""
	dt = row["doctype"]
	docname = row["document_number"]
	new_account = row.get("new_account_name") or (resolve_account(row["new_account_code"], row.get("company")) or {}).get(
		"name"
	)
	old_code = row["old_account_code"]
	if not new_account:
		frappe.throw(f"Cannot resolve new account {row['new_account_code']}")

	if dt == "Purchase Invoice":
		prev = frappe.db.get_value("Purchase Invoice", docname, "credit_to")
		if codes_match(row["new_account_code"], prev):
			return prev, prev, True
		if not codes_match(old_code, prev):
			frappe.throw(f"{docname}: credit_to changed since dry-run ({prev})")
		frappe.db.set_value("Purchase Invoice", docname, "credit_to", new_account, update_modified=True)
		return prev, new_account, False

	if dt == "Payment Entry":
		paid_to = frappe.db.get_value("Payment Entry", docname, "paid_to")
		paid_from = frappe.db.get_value("Payment Entry", docname, "paid_from")
		payment_type = frappe.db.get_value("Payment Entry", docname, "payment_type")
		field = "paid_to" if payment_type == "Pay" else "paid_from"
		# Prefer the side that currently holds old account
		if codes_match(old_code, paid_to):
			field = "paid_to"
			prev = paid_to
		elif codes_match(old_code, paid_from):
			field = "paid_from"
			prev = paid_from
		else:
			prev = paid_to if field == "paid_to" else paid_from
			if codes_match(row["new_account_code"], prev):
				return prev, prev, True
			frappe.throw(f"{docname}: neither paid_to/paid_from matches old account")
		if codes_match(row["new_account_code"], prev):
			return prev, prev, True
		frappe.db.set_value("Payment Entry", docname, field, new_account, update_modified=True)
		return prev, new_account, False

	if dt == "Journal Entry":
		line_names = row.get("je_line_names") or []
		if isinstance(line_names, str):
			line_names = json.loads(line_names or "[]")
		if not line_names:
			# resolve again
			lines = frappe.get_all(
				"Journal Entry Account",
				filters={"parent": docname},
				fields=["name", "account", "party"],
			)
			line_names = [
				l.name
				for l in lines
				if codes_match(old_code, l.account) and (not row.get("party") or l.party == row.get("party"))
			]
		prev_vals = []
		updated = 0
		for name in line_names:
			prev = frappe.db.get_value("Journal Entry Account", name, "account")
			prev_vals.append(prev)
			if codes_match(row["new_account_code"], prev):
				continue
			if not codes_match(old_code, prev):
				continue
			frappe.db.set_value("Journal Entry Account", name, "account", new_account, update_modified=True)
			updated += 1
		if not line_names:
			frappe.throw(f"{docname}: no JE lines to update for party={row.get('party')} old={old_code}")
		return ";".join(prev_vals), new_account, updated == 0

	frappe.throw(f"Unsupported DocType {dt}")


def _log_update(run_name, row, status, previous=None, updated=None, error=None):
	if not frappe.db.exists("DocType", LOG_DOCTYPE):
		return
	filters = {
		"migration_run": run_name,
		"voucher_no": row.get("document_number"),
		"party": row.get("party") or "",
		"old_account_code": row.get("old_account_code"),
		"new_account_code": row.get("new_account_code"),
	}
	name = frappe.db.get_value(LOG_DOCTYPE, filters, "name")
	# previous_source_value may be semicolon-joined JE accounts (Text field as of 5.8.19)
	vals = {
		"item_status": status,
		"previous_source_value": previous,
		"updated_source_value": updated,
		"processed_at": now_datetime(),
	}
	if error:
		vals["error_message"] = str(error)[:8000]
	if name:
		frappe.db.set_value(LOG_DOCTYPE, name, vals)
	else:
		doc = frappe.get_doc(
			{
				"doctype": LOG_DOCTYPE,
				"migration_run": run_name,
				**filters,
				**vals,
				"voucher_type": row.get("doctype"),
				"ordinal": row.get("excel_row") or 0,
			}
		)
		doc.flags.ignore_permissions = True
		doc.insert(ignore_permissions=True)


def _mark_voucher(run_name, voucher_type, voucher_no, status, ral=None, error=None):
	if not frappe.db.exists("DocType", LOG_DOCTYPE):
		return
	for name in frappe.get_all(
		LOG_DOCTYPE,
		filters={"migration_run": run_name, "voucher_type": voucher_type, "voucher_no": voucher_no},
		pluck="name",
	):
		vals = {
			"item_status": status,
			"ral_reference": ral,
			"processed_at": now_datetime(),
		}
		# Preserve historical error_message unless explicitly recording a new failure.
		if error:
			vals["error_message"] = str(error)[:8000]
		frappe.db.set_value(LOG_DOCTYPE, name, vals)


def _update_party_masters(targets: list[dict], run_name: str | None = None) -> list[dict]:
	results = []
	for t in targets:
		supplier = t["supplier"]
		company = t["company"]
		old_name = t.get("old_account") or (resolve_account(t["old_account_code"], company) or {}).get("name")
		new_name = t.get("new_account") or (resolve_account(t["new_account_code"], company) or {}).get("name")
		rows = frappe.get_all(
			"Party Account",
			filters={"parenttype": "Supplier", "parent": supplier, "company": company},
			fields=["name", "account"],
		)
		matched = [r for r in rows if codes_match(t["old_account_code"], r.account)]
		entry = {"supplier": supplier, "company": company, "old": old_name, "new": new_name, "updated": 0}
		if not matched:
			# already new?
			if any(codes_match(t["new_account_code"], r.account) for r in rows):
				entry["status"] = "already_new"
			else:
				entry["status"] = "no_matching_party_account"
			results.append(entry)
			continue
		for r in matched:
			if codes_match(t["new_account_code"], r.account):
				continue
			frappe.db.set_value("Party Account", r.name, "account", new_name, update_modified=True)
			entry["updated"] += 1
		entry["status"] = "updated" if entry["updated"] else "skipped"
		results.append(entry)
	frappe.db.commit()
	return results


def status(migration_id: str | None = None, idempotency_key: str | None = None) -> dict[str, Any]:
	require_privileged_user()
	if not migration_id and idempotency_key:
		migration_id = frappe.db.get_value(RUN_DOCTYPE, {"idempotency_key": idempotency_key}, "name")
	if not migration_id or not frappe.db.exists(RUN_DOCTYPE, migration_id):
		frappe.throw("migration_id not found")
	run = frappe.get_doc(RUN_DOCTYPE, migration_id)
	counts = {}
	if frappe.db.exists("DocType", LOG_DOCTYPE):
		for row in frappe.get_all(LOG_DOCTYPE, filters={"migration_run": migration_id}, fields=["item_status"]):
			counts[row.item_status] = counts.get(row.item_status, 0) + 1
	from erpnext_extensions.iran_accounting.party_account_migration.reconcile import (
		_unique_voucher_status_counts,
	)

	unique_counts = _unique_voucher_status_counts(migration_id) if frappe.db.exists("DocType", LOG_DOCTYPE) else {}
	failed = frappe.get_all(
		LOG_DOCTYPE,
		filters={"migration_run": migration_id, "item_status": ITEM_FAILED},
		fields=["voucher_type", "voucher_no", "party", "error_message"],
		limit=50,
	) if frappe.db.exists("DocType", LOG_DOCTYPE) else []
	pending = max(int(run.unique_vouchers or 0) - int(unique_counts.get("Reposted") or 0) - int(unique_counts.get("Failed") or 0), 0)
	return {
		"api_version": API_VERSION,
		"migration_id": run.name,
		"status": run.status,
		"total_rows": run.total_rows,
		"unique_vouchers": run.unique_vouchers,
		"completed_vouchers": unique_counts.get("Reposted", run.completed_vouchers),
		"failed_vouchers": unique_counts.get("Failed", run.failed_vouchers),
		"pending_vouchers": pending,
		"item_status_counts": counts,
		"unique_status_counts": unique_counts,
		"last_ral": run.last_ral,
		"background_job_id": getattr(run, "background_job_id", None),
		"ral_refs": json.loads(run.ral_refs_json or "[]"),
		"last_activity": run.last_activity,
		"last_error": run.last_error,
		"failed_sample": failed,
		"plan_hash": run.plan_hash,
		"mapping_hash": run.mapping_hash,
	}


def verify(migration_id: str | None = None, excel_path: str | None = None, mapping_json=None, company: str | None = None) -> dict[str, Any]:
	require_privileged_user()
	company = company or DEFAULT_COMPANY
	rows = None
	if migration_id and frappe.db.exists(RUN_DOCTYPE, migration_id):
		plan = json.loads(frappe.db.get_value(RUN_DOCTYPE, migration_id, "plan_json") or "{}")
		rows = plan.get("rows")
	if not rows:
		loaded, _, _ = load_mapping_rows(excel_path=excel_path, mapping_json=mapping_json)
		from decimal import Decimal

		# build lightweight verify from live
		live = build_dry_run_plan(loaded, company=company)
		rows = live["rows"]

	ok = bad = 0
	details = []
	debit_old = credit_old = debit_new = credit_new = 0.0
	for r in rows:
		if r.get("validation_status") not in ("VALID", "ALREADY_MIGRATED") and r.get("validation_status") not in (None,):
			# when verifying post-migration, re-check GL
			pass
		doc = r.get("document_number")
		party = r.get("party")
		old_c = r.get("old_account_code")
		new_c = r.get("new_account_code")
		gl = frappe.get_all(
			"GL Entry",
			filters={"voucher_no": doc, "is_cancelled": 0},
			fields=["account", "party", "debit", "credit"],
		)
		old_lines = [g for g in gl if codes_match(old_c, g.account) and (not party or g.party == party)]
		new_lines = [g for g in gl if codes_match(new_c, g.account) and (not party or g.party == party)]
		# source field
		src_ok = True
		if r.get("doctype") == "Purchase Invoice":
			src = frappe.db.get_value("Purchase Invoice", doc, "credit_to")
			src_ok = codes_match(new_c, src)
		elif r.get("doctype") == "Payment Entry":
			pt = frappe.db.get_value("Payment Entry", doc, ["payment_type", "paid_to", "paid_from"], as_dict=True)
			side = pt.paid_to if pt.payment_type == "Pay" else pt.paid_from
			src_ok = codes_match(new_c, side) or codes_match(new_c, pt.paid_to) or codes_match(new_c, pt.paid_from)

		entry_ok = src_ok and (not old_lines) and bool(new_lines)
		# allow JE multi where some lines may differ
		if r.get("doctype") == "Journal Entry":
			entry_ok = src_ok or bool(new_lines)
			if old_lines and not new_lines:
				entry_ok = False
			elif new_lines and not old_lines:
				entry_ok = True

		if entry_ok:
			ok += 1
		else:
			bad += 1
			if len(details) < 40:
				details.append(
					{
						"document_number": doc,
						"doctype": r.get("doctype"),
						"party": party,
						"src_ok": src_ok,
						"old_gl": len(old_lines),
						"new_gl": len(new_lines),
					}
				)
		for g in old_lines:
			debit_old += float(g.debit or 0)
			credit_old += float(g.credit or 0)
		for g in new_lines:
			debit_new += float(g.debit or 0)
			credit_new += float(g.credit or 0)

	# Trial Balance sanity: company-level debit==credit on active GL
	tb = frappe.db.sql(
		"""
		SELECT SUM(debit) d, SUM(credit) c
		FROM `tabGL Entry`
		WHERE company=%s AND IFNULL(is_cancelled,0)=0
		""",
		company,
	)[0]

	# Outstanding check for PIs in mapping
	outstanding_mismatches = []
	for r in rows:
		if r.get("doctype") != "Purchase Invoice":
			continue
		pi = frappe.db.get_value(
			"Purchase Invoice",
			r.get("document_number"),
			["outstanding_amount", "grand_total", "credit_to"],
			as_dict=True,
		)
		if not pi:
			continue
		# PLE sum for voucher
		ple = frappe.db.sql(
			"""
			SELECT SUM(amount) FROM `tabPayment Ledger Entry`
			WHERE voucher_no=%s AND IFNULL(delinked,0)=0
			""",
			r.get("document_number"),
		)[0][0]
		# just record; outstanding preserved means PI.outstanding unchanged conceptually — we compare PLE account
		ple_acct = frappe.db.sql(
			"""
			SELECT account, SUM(amount) amt FROM `tabPayment Ledger Entry`
			WHERE voucher_no=%s AND IFNULL(delinked,0)=0 AND party=%s
			GROUP BY account
			""",
			(r.get("document_number"), r.get("party")),
			as_dict=True,
		)
		if ple_acct and not any(codes_match(r.get("new_account_code"), p.account) for p in ple_acct):
			if any(codes_match(r.get("old_account_code"), p.account) for p in ple_acct):
				outstanding_mismatches.append(r.get("document_number"))

	result = {
		"api_version": API_VERSION,
		"migration_id": migration_id,
		"verified_ok": ok,
		"verified_bad": bad,
		"bad_sample": details,
		"gl_amount_on_old": {"debit": debit_old, "credit": credit_old},
		"gl_amount_on_new": {"debit": debit_new, "credit": credit_new},
		"trial_balance": {"debit": float(tb[0] or 0), "credit": float(tb[1] or 0), "balanced": abs(float(tb[0] or 0) - float(tb[1] or 0)) < 1.0},
		"ple_still_on_old_account_vouchers": outstanding_mismatches[:50],
		"ple_still_on_old_count": len(outstanding_mismatches),
		"passed": bad == 0 and abs(float(tb[0] or 0) - float(tb[1] or 0)) < 1.0 and len(outstanding_mismatches) == 0,
	}
	if migration_id and frappe.db.exists(RUN_DOCTYPE, migration_id):
		frappe.db.set_value(RUN_DOCTYPE, migration_id, "verify_json", json.dumps(result, default=str))
		frappe.db.commit()
	return result


def rollback(
	*,
	confirm: str | None = None,
	migration_id: str | None = None,
	idempotency_key: str | None = None,
) -> dict[str, Any]:
	"""Reverse mapping using stored logs: swap new→old on source fields, then RAL."""
	require_privileged_user()
	if str(confirm or "").strip() != CONFIRM_ROLLBACK:
		frappe.throw(f"confirm must equal {CONFIRM_ROLLBACK}", frappe.ValidationError)
	st = status(migration_id=migration_id, idempotency_key=idempotency_key)
	migration_id = st["migration_id"]
	run = frappe.get_doc(RUN_DOCTYPE, migration_id)
	company = run.company
	logs = frappe.get_all(
		LOG_DOCTYPE,
		filters={"migration_run": migration_id, "item_status": ["in", [ITEM_REPOSTED, ITEM_VERIFIED, ITEM_UPDATED]]},
		fields=[
			"voucher_type",
			"voucher_no",
			"party",
			"old_account_code",
			"new_account_code",
			"old_account",
			"new_account",
			"previous_source_value",
			"updated_source_value",
			"je_line_names",
		],
	)
	# Build reverse rows
	reverse_rows = []
	seen = set()
	for l in logs:
		key = (l.voucher_type, l.voucher_no, l.party, l.new_account_code, l.old_account_code)
		if key in seen:
			continue
		seen.add(key)
		reverse_rows.append(
			{
				"excel_row": 0,
				"document_number": l.voucher_no,
				"doctype": l.voucher_type,
				"old_account_code": l.new_account_code,
				"new_account_code": l.old_account_code,
				"old_account_name": l.new_account or l.updated_source_value,
				"new_account_name": l.old_account or l.previous_source_value,
				"party": l.party,
				"party_name": "",
				"debit": 0,
				"credit": 0,
				"validation_status": "VALID",
				"je_line_names": json.loads(l.je_line_names or "[]"),
				"company": company,
			}
		)

	# unique vouchers
	vouchers = []
	vseen = set()
	for r in reverse_rows:
		k = (r["doctype"], r["document_number"])
		if k in vseen:
			continue
		vseen.add(k)
		vouchers.append({"voucher_type": r["doctype"], "voucher_no": r["document_number"]})

	from collections import defaultdict

	by_v = defaultdict(list)
	for r in reverse_rows:
		by_v[(r["doctype"], r["document_number"])].append(r)

	ral_refs = []
	for i in range(0, len(vouchers), 50):
		batch = vouchers[i : i + 50]
		for v in batch:
			for row in by_v[(v["voucher_type"], v["voucher_no"])]:
				_update_source_fields(row)
		frappe.db.commit()
		ral_refs.append(create_and_run_ral(company=company, vouchers=batch, migration_id=migration_id))

	# Supplier Party Account masters are out of scope — never reverse them here.
	frappe.db.set_value(RUN_DOCTYPE, migration_id, {"status": STATUS_ROLLED_BACK, "completed_at": now_datetime()})
	frappe.db.commit()
	return {
		"migration_id": migration_id,
		"status": STATUS_ROLLED_BACK,
		"ral_refs": ral_refs,
		"reversed_vouchers": len(vouchers),
		"party_master_updates_reversed": False,
		"party_master_updates_out_of_scope": True,
	}
