# Copyright (c) 2026, ERPNext Extensions contributors
"""Finance Book Migration service — dry_run / execute / status / verify / recovery."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import frappe
from frappe.utils import flt, now_datetime

from erpnext_extensions.iran_accounting.finance_book_migration import (
	API_VERSION,
	CONFIRM_CONFIG_ONLY,
	CONFIRM_EXECUTE,
	DEFAULT_COMPANY,
	DEFAULT_SOURCE_FINANCE_BOOK,
	MAX_VOUCHERS_PER_RAL,
)
from erpnext_extensions.iran_accounting.finance_book_migration.auth import require_privileged_user
from erpnext_extensions.iran_accounting.finance_book_migration.constants import (
	ACTION_CLEAR_ADS,
	ACTION_CLEAR_AFB,
	ACTION_CLEAR_AVA,
	ACTION_CLEAR_JE,
	ACTION_RAL,
	LOG_FAILED,
	LOG_PENDING,
	LOG_SKIPPED,
	LOG_SUCCESS,
	PHASE_CONFIG,
	PHASE_RAL,
	PHASE_VOUCHER,
	STATUS_COMPLETED,
	STATUS_FAILED,
	STATUS_PARTIAL,
	STATUS_PLANNED,
	STATUS_RUNNING,
	STATUS_VERIFIED,
)
from erpnext_extensions.iran_accounting.finance_book_migration.inventory import (
	build_inventory,
	count_gl_active,
	list_reference_counts,
)
from erpnext_extensions.iran_accounting.party_account_migration.ral_runner import create_and_run_ral

RUN_DOCTYPE = "Finance Book Migration Run"
LOG_DOCTYPE = "Finance Book Migration Log"


def _lock_key(idempotency_key: str) -> str:
	return f"finance_book_migration::lock::{idempotency_key}"


def _acquire_lock(idempotency_key: str, run_id: str, ttl: int = 7200) -> None:
	cache = frappe.cache()
	key = _lock_key(idempotency_key)
	existing = cache.get_value(key)
	if existing and existing != run_id:
		frappe.throw(f"Migration lock held by {existing}", frappe.ValidationError)
	cache.set_value(key, run_id, expires_in_sec=ttl)


def _release_lock(idempotency_key: str) -> None:
	frappe.cache().delete_value(_lock_key(idempotency_key))


def ensure_doctypes() -> None:
	for dt in (RUN_DOCTYPE, LOG_DOCTYPE):
		if frappe.db.exists("DocType", dt):
			frappe.clear_cache(doctype=dt)


def _parse_voucher_list(voucher_nos) -> list[str] | None:
	if voucher_nos is None or voucher_nos == "":
		return None
	if isinstance(voucher_nos, str):
		voucher_nos = voucher_nos.strip()
		if not voucher_nos:
			return None
		try:
			parsed = json.loads(voucher_nos)
			if isinstance(parsed, list):
				return [str(v).strip() for v in parsed if str(v).strip()]
		except Exception:
			pass
		return [v.strip() for v in voucher_nos.split(",") if v.strip()]
	if isinstance(voucher_nos, (list, tuple)):
		return [str(v).strip() for v in voucher_nos if str(v).strip()]
	return None


def _plan_hash(inventory: dict[str, Any]) -> str:
	payload = {
		"company": inventory["company"],
		"source_finance_book": inventory["source_finance_book"],
		"target_finance_book": inventory["target_finance_book"],
		"filters": inventory["filters"],
		"je_names": [j["name"] for j in inventory["journal_entries"]["items"]],
		"afb_names": [r["name"] for r in inventory["asset_finance_books"]["items"]],
		"ads_names": [r["name"] for r in inventory["asset_depreciation_schedules"]["items"]],
		"ava_names": [r["name"] for r in inventory["asset_value_adjustments"]["items"]],
		"gl_summary": inventory["gl_summary"],
	}
	return hashlib.sha256(
		json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False).encode()
	).hexdigest()


def _slim_inventory_for_storage(inventory: dict[str, Any]) -> dict[str, Any]:
	"""Store plan without huge nested duplicates for list views."""
	return {
		"company": inventory["company"],
		"source_finance_book": inventory["source_finance_book"],
		"target_finance_book": inventory["target_finance_book"],
		"company_default_finance_book": inventory["company_default_finance_book"],
		"filters": inventory["filters"],
		"gl_summary": inventory["gl_summary"],
		"journal_entries": {
			"total": inventory["journal_entries"]["total"],
			"submitted": inventory["journal_entries"]["submitted"],
			"draft": inventory["journal_entries"]["draft"],
			"depreciation_entry": inventory["journal_entries"]["depreciation_entry"],
			"revaluation_like": inventory["journal_entries"]["revaluation_like"],
			"names": [j["name"] for j in inventory["journal_entries"]["items"]],
			"items": inventory["journal_entries"]["items"],
		},
		"asset_finance_books": {
			"total": inventory["asset_finance_books"]["total"],
			"names": [r["name"] for r in inventory["asset_finance_books"]["items"]],
			"items": inventory["asset_finance_books"]["items"],
		},
		"asset_depreciation_schedules": {
			"total": inventory["asset_depreciation_schedules"]["total"],
			"names": [r["name"] for r in inventory["asset_depreciation_schedules"]["items"]],
			"items": inventory["asset_depreciation_schedules"]["items"],
		},
		"asset_value_adjustments": {
			"total": inventory["asset_value_adjustments"]["total"],
			"names": [r["name"] for r in inventory["asset_value_adjustments"]["items"]],
			"items": inventory["asset_value_adjustments"]["items"],
		},
		"reference_counts": inventory["reference_counts"],
		"plan_steps": inventory["plan_steps"],
		"blockers": inventory["blockers"],
		"deletion_eligibility": inventory["deletion_eligibility"],
		"expected_amounts": inventory["expected_amounts"],
	}


def dry_run(
	*,
	company: str | None = None,
	source_finance_book: str | None = None,
	target_finance_book: str | None = "",
	from_date: str | None = None,
	to_date: str | None = None,
	voucher_nos=None,
	include_config: bool | int = 1,
	persist: bool | int = 1,
) -> dict[str, Any]:
	"""Identify affected documents. Never mutates accounting data."""
	require_privileged_user()
	ensure_doctypes()
	company = company or DEFAULT_COMPANY
	source_finance_book = source_finance_book or DEFAULT_SOURCE_FINANCE_BOOK
	target = "" if target_finance_book in (None, "") else str(target_finance_book)
	if target:
		frappe.throw(
			"Target Finance Book must be empty/null for this migration "
			"(fixed-asset accounting must not use a named Finance Book).",
			frappe.ValidationError,
		)

	vouchers = _parse_voucher_list(voucher_nos)
	inventory = build_inventory(
		company,
		source_finance_book,
		from_date=from_date or None,
		to_date=to_date or None,
		voucher_nos=vouchers,
		include_config=bool(int(include_config or 0)),
	)
	plan_hash = _plan_hash(inventory)
	slim = _slim_inventory_for_storage(inventory)

	result = {
		"api_version": API_VERSION,
		"dry_run_only": True,
		"confirm_execute": CONFIRM_EXECUTE,
		"confirm_config_only": CONFIRM_CONFIG_ONLY,
		"plan_hash": plan_hash,
		**{k: v for k, v in inventory.items() if k not in ("journal_entries",)},
		"journal_entries": {
			"total": inventory["journal_entries"]["total"],
			"submitted": inventory["journal_entries"]["submitted"],
			"draft": inventory["journal_entries"]["draft"],
			"depreciation_entry": inventory["journal_entries"]["depreciation_entry"],
			"revaluation_like": inventory["journal_entries"]["revaluation_like"],
			"sample": inventory["journal_entries"]["items"][:30],
			"names": [j["name"] for j in inventory["journal_entries"]["items"]],
		},
		"asset_finance_books": {
			"total": inventory["asset_finance_books"]["total"],
			"sample": inventory["asset_finance_books"]["items"][:30],
		},
		"asset_depreciation_schedules": {
			"total": inventory["asset_depreciation_schedules"]["total"],
			"sample": inventory["asset_depreciation_schedules"]["items"][:30],
		},
		"asset_value_adjustments": {
			"total": inventory["asset_value_adjustments"]["total"],
			"sample": inventory["asset_value_adjustments"]["items"][:30],
		},
	}

	frappe.cache().set_value(f"fbm::plan::{plan_hash}", slim, expires_in_sec=86400 * 7)

	if int(persist or 0) and frappe.db.exists("DocType", RUN_DOCTYPE):
		run = frappe.get_doc(
			{
				"doctype": RUN_DOCTYPE,
				"company": company,
				"status": STATUS_PLANNED,
				"source_finance_book": source_finance_book,
				"target_finance_book": "",
				"plan_hash": plan_hash,
				"idempotency_key": f"dryrun-{plan_hash[:20]}",
				"from_date": from_date,
				"to_date": to_date,
				"include_config": 1 if int(include_config or 0) else 0,
				"total_documents": (
					inventory["journal_entries"]["total"]
					+ inventory["asset_finance_books"]["total"]
					+ inventory["asset_depreciation_schedules"]["total"]
					+ inventory["asset_value_adjustments"]["total"]
				),
				"total_vouchers": inventory["journal_entries"]["total"],
				"submitted_vouchers": inventory["journal_entries"]["submitted"],
				"config_rows": (
					inventory["asset_finance_books"]["total"]
					+ inventory["asset_depreciation_schedules"]["total"]
					+ inventory["asset_value_adjustments"]["total"]
				),
				"estimated_ral_batches": (
					inventory["journal_entries"]["submitted"] + MAX_VOUCHERS_PER_RAL - 1
				)
				// MAX_VOUCHERS_PER_RAL
				if inventory["journal_entries"]["submitted"]
				else 0,
				"before_active_debit": inventory["gl_summary"]["active_debit"],
				"before_active_credit": inventory["gl_summary"]["active_credit"],
				"plan_json": json.dumps(slim, ensure_ascii=False, default=str),
				"remarks": "Dry-run only — no mutations",
				"started_by": frappe.session.user,
			}
		)
		run.flags.ignore_permissions = True
		run.insert()
		frappe.db.commit()
		result["migration_id"] = run.name
	else:
		result["migration_id"] = None

	return result


def _load_plan(plan_hash: str, migration_id: str | None = None) -> dict[str, Any]:
	plan = frappe.cache().get_value(f"fbm::plan::{plan_hash}")
	if plan:
		return plan
	if migration_id and frappe.db.exists(RUN_DOCTYPE, migration_id):
		raw = frappe.db.get_value(RUN_DOCTYPE, migration_id, "plan_json")
		if raw:
			return json.loads(raw)
	frappe.throw(
		"Plan not found. Re-run dry_run and pass the returned plan_hash / migration_id.",
		frappe.ValidationError,
	)


def _append_log(
	run_name: str,
	*,
	ordinal: int,
	phase: str,
	action: str,
	reference_doctype: str | None = None,
	reference_name: str | None = None,
	asset: str | None = None,
	item_status: str = LOG_PENDING,
	previous_finance_book: str | None = None,
	updated_finance_book: str | None = None,
	original_debit: float | None = None,
	original_credit: float | None = None,
	resulting_debit: float | None = None,
	resulting_credit: float | None = None,
	ral_reference: str | None = None,
	error_message: str | None = None,
	remarks: str | None = None,
) -> None:
	if not frappe.db.exists("DocType", LOG_DOCTYPE):
		return
	doc = frappe.get_doc(
		{
			"doctype": LOG_DOCTYPE,
			"migration_run": run_name,
			"ordinal": ordinal,
			"phase": phase,
			"action": action,
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"asset": asset,
			"item_status": item_status,
			"previous_finance_book": previous_finance_book,
			"updated_finance_book": updated_finance_book,
			"original_debit": original_debit,
			"original_credit": original_credit,
			"resulting_debit": resulting_debit,
			"resulting_credit": resulting_credit,
			"ral_reference": ral_reference,
			"error_message": (error_message or "")[:1400],
			"remarks": (remarks or "")[:500],
			"processed_at": now_datetime(),
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()


def _clear_child_finance_book(
	doctype: str, name: str, source_fb: str
) -> tuple[str, str | None]:
	"""Return (status, error). status in Success/Skipped/Failed."""
	current = frappe.db.get_value(doctype, name, "finance_book")
	if current is None and not frappe.db.exists(doctype, name):
		return LOG_SKIPPED, "missing"
	if (current or "") != source_fb:
		return LOG_SKIPPED, f"already '{current or ''}'"
	frappe.db.set_value(doctype, name, "finance_book", "", update_modified=True)
	return LOG_SUCCESS, None


def _clear_journal_entry_finance_book(name: str, source_fb: str) -> tuple[str, str | None, dict]:
	row = frappe.db.get_value(
		"Journal Entry",
		name,
		["finance_book", "docstatus", "total_debit", "total_credit"],
		as_dict=True,
	)
	if not row:
		return LOG_SKIPPED, "missing", {}
	meta = {
		"docstatus": int(row.docstatus or 0),
		"original_debit": flt(row.total_debit),
		"original_credit": flt(row.total_credit),
		"previous_finance_book": row.finance_book or "",
	}
	if (row.finance_book or "") != source_fb:
		# Already cleared (idempotent) — still eligible for RAL if submitted and GL stale
		meta["already_cleared"] = True
		return LOG_SKIPPED, f"already '{row.finance_book or ''}'", meta
	frappe.db.set_value("Journal Entry", name, "finance_book", "", update_modified=True)
	meta["already_cleared"] = False
	return LOG_SUCCESS, None, meta


def _voucher_gl_totals(voucher_no: str) -> tuple[float, float, int]:
	row = frappe.db.sql(
		"""
		SELECT COALESCE(SUM(debit),0), COALESCE(SUM(credit),0), COUNT(*)
		FROM `tabGL Entry`
		WHERE voucher_type='Journal Entry' AND voucher_no=%s
		  AND IFNULL(is_cancelled,0)=0
		""",
		(voucher_no,),
	)[0]
	return flt(row[0]), flt(row[1]), int(row[2] or 0)


def _active_gl_still_on_fb(voucher_no: str, source_fb: str) -> bool:
	return bool(
		frappe.db.sql(
			"""
			SELECT 1 FROM `tabGL Entry`
			WHERE voucher_type='Journal Entry' AND voucher_no=%s
			  AND finance_book=%s AND IFNULL(is_cancelled,0)=0
			LIMIT 1
			""",
			(voucher_no, source_fb),
		)
	)


def execute(
	*,
	confirm: str | None = None,
	idempotency_key: str | None = None,
	plan_hash: str | None = None,
	migration_id: str | None = None,
	company: str | None = None,
	source_finance_book: str | None = None,
	config_only: bool | int = 0,
	voucher_limit: int | None = None,
	max_batches: int | None = None,
	run_async: bool | int = 1,
	allow_blockers: bool | int = 0,
) -> dict[str, Any]:
	"""Execute config clear + JE finance_book clear + RAL.

	Requires a prior dry_run plan_hash (or migration_id with plan_json).
	Default ``run_async=1`` enqueues a long RQ job.
	"""
	user = require_privileged_user()
	ensure_doctypes()

	config_only = bool(int(config_only or 0))
	expected = CONFIRM_CONFIG_ONLY if config_only else CONFIRM_EXECUTE
	if str(confirm or "").strip() != expected:
		frappe.throw(f"confirm must equal {expected}", frappe.ValidationError)
	if not idempotency_key:
		frappe.throw("idempotency_key is required", frappe.ValidationError)
	if not plan_hash and not migration_id:
		frappe.throw("plan_hash or migration_id is required", frappe.ValidationError)

	# Idempotent return if same key already finished
	existing = frappe.db.get_value(
		RUN_DOCTYPE,
		{"idempotency_key": idempotency_key},
		["name", "status", "plan_hash"],
		as_dict=True,
	)
	if existing and existing.status in (
		STATUS_COMPLETED,
		STATUS_VERIFIED,
		STATUS_PARTIAL,
		STATUS_FAILED,
		STATUS_RUNNING,
	):
		return status(migration_id=existing.name)

	if not plan_hash and migration_id:
		plan_hash = frappe.db.get_value(RUN_DOCTYPE, migration_id, "plan_hash")

	plan = _load_plan(plan_hash, migration_id)
	company = company or plan.get("company") or DEFAULT_COMPANY
	source_finance_book = (
		source_finance_book or plan.get("source_finance_book") or DEFAULT_SOURCE_FINANCE_BOOK
	)
	if plan.get("company") and plan["company"] != company:
		frappe.throw("company does not match dry-run plan", frappe.ValidationError)
	if plan.get("source_finance_book") and plan["source_finance_book"] != source_finance_book:
		frappe.throw("source_finance_book does not match dry-run plan", frappe.ValidationError)

	blockers = list(plan.get("blockers") or [])
	# Overlap blocker is informational for AFB; allow with allow_blockers
	hard_blockers = [b for b in blockers if "default_finance_book" in b or "does not exist" in b]
	if hard_blockers and not int(allow_blockers or 0):
		frappe.throw(
			"Hard blockers present: " + "; ".join(hard_blockers),
			frappe.ValidationError,
		)

	# Create / reuse run doc
	if existing:
		run_name = existing.name
		run = frappe.get_doc(RUN_DOCTYPE, run_name)
	else:
		run = frappe.get_doc(
			{
				"doctype": RUN_DOCTYPE,
				"company": company,
				"status": STATUS_RUNNING,
				"source_finance_book": source_finance_book,
				"target_finance_book": "",
				"plan_hash": plan_hash,
				"idempotency_key": idempotency_key,
				"from_date": (plan.get("filters") or {}).get("from_date"),
				"to_date": (plan.get("filters") or {}).get("to_date"),
				"include_config": 1 if plan.get("filters", {}).get("include_config", True) else 0,
				"config_only": 1 if config_only else 0,
				"total_documents": 0,
				"total_vouchers": len(plan.get("journal_entries", {}).get("items") or []),
				"submitted_vouchers": sum(
					1
					for j in (plan.get("journal_entries", {}).get("items") or [])
					if j.get("docstatus") == 1
				),
				"config_rows": (
					len(plan.get("asset_finance_books", {}).get("items") or [])
					+ len(plan.get("asset_depreciation_schedules", {}).get("items") or [])
					+ len(plan.get("asset_value_adjustments", {}).get("items") or [])
				),
				"before_active_debit": (plan.get("gl_summary") or {}).get("active_debit"),
				"before_active_credit": (plan.get("gl_summary") or {}).get("active_credit"),
				"plan_json": json.dumps(plan, ensure_ascii=False, default=str),
				"started_by": user,
				"started_at": now_datetime(),
				"remarks": "config_only" if config_only else "full execute",
			}
		)
		run.flags.ignore_permissions = True
		run.insert()
		run_name = run.name
		frappe.db.commit()

	_acquire_lock(idempotency_key, run_name)

	if int(run_async or 0):
		frappe.db.set_value(
			RUN_DOCTYPE,
			run_name,
			{
				"status": STATUS_RUNNING,
				"started_at": now_datetime(),
				"last_activity": now_datetime(),
			},
		)
		frappe.db.commit()
		job = frappe.enqueue(
			"erpnext_extensions.iran_accounting.finance_book_migration.service._execute_job",
			queue="long",
			timeout=21600,
			run_name=run_name,
			plan_hash=plan_hash,
			config_only=config_only,
			voucher_limit=int(voucher_limit) if voucher_limit else None,
			max_batches=int(max_batches) if max_batches else None,
			idempotency_key=idempotency_key,
			job_name=f"fbm-execute-{run_name}",
		)
		job_id = getattr(job, "id", None) or str(job)
		frappe.db.set_value(RUN_DOCTYPE, run_name, "background_job_id", job_id)
		frappe.db.commit()
		return {
			"api_version": API_VERSION,
			"migration_id": run_name,
			"status": STATUS_RUNNING,
			"async": True,
			"background_job_id": job_id,
			"message": "Execution enqueued on long queue",
		}

	try:
		return _execute_job(
			run_name=run_name,
			plan_hash=plan_hash,
			config_only=config_only,
			voucher_limit=int(voucher_limit) if voucher_limit else None,
			max_batches=int(max_batches) if max_batches else None,
			idempotency_key=idempotency_key,
		)
	finally:
		_release_lock(idempotency_key)


def _execute_job(
	*,
	run_name: str,
	plan_hash: str,
	config_only: bool = False,
	voucher_limit: int | None = None,
	max_batches: int | None = None,
	idempotency_key: str | None = None,
) -> dict[str, Any]:
	plan = _load_plan(plan_hash, run_name)
	company = plan["company"]
	source_fb = plan["source_finance_book"]
	ordinal = 0
	success = 0
	failed = 0
	skipped = 0
	ral_refs: list[str] = []

	frappe.db.set_value(
		RUN_DOCTYPE,
		run_name,
		{"status": STATUS_RUNNING, "last_activity": now_datetime()},
	)
	frappe.db.commit()

	try:
		# --- Phase: config ---
		if plan.get("filters", {}).get("include_config", True):
			for row in plan.get("asset_finance_books", {}).get("items") or []:
				ordinal += 1
				st, err = _clear_child_finance_book("Asset Finance Book", row["name"], source_fb)
				if st == LOG_SUCCESS:
					success += 1
				elif st == LOG_SKIPPED:
					skipped += 1
				else:
					failed += 1
				_append_log(
					run_name,
					ordinal=ordinal,
					phase=PHASE_CONFIG,
					action=ACTION_CLEAR_AFB,
					reference_doctype="Asset Finance Book",
					reference_name=row["name"],
					asset=row.get("asset"),
					item_status=st,
					previous_finance_book=source_fb if st == LOG_SUCCESS else row.get("finance_book"),
					updated_finance_book="" if st == LOG_SUCCESS else None,
					error_message=err,
				)

			for row in plan.get("asset_depreciation_schedules", {}).get("items") or []:
				ordinal += 1
				st, err = _clear_child_finance_book(
					"Asset Depreciation Schedule", row["name"], source_fb
				)
				if st == LOG_SUCCESS:
					success += 1
				elif st == LOG_SKIPPED:
					skipped += 1
				else:
					failed += 1
				_append_log(
					run_name,
					ordinal=ordinal,
					phase=PHASE_CONFIG,
					action=ACTION_CLEAR_ADS,
					reference_doctype="Asset Depreciation Schedule",
					reference_name=row["name"],
					asset=row.get("asset"),
					item_status=st,
					previous_finance_book=source_fb if st == LOG_SUCCESS else row.get("finance_book"),
					updated_finance_book="" if st == LOG_SUCCESS else None,
					error_message=err,
				)

			for row in plan.get("asset_value_adjustments", {}).get("items") or []:
				ordinal += 1
				st, err = _clear_child_finance_book(
					"Asset Value Adjustment", row["name"], source_fb
				)
				if st == LOG_SUCCESS:
					success += 1
				elif st == LOG_SKIPPED:
					skipped += 1
				else:
					failed += 1
				_append_log(
					run_name,
					ordinal=ordinal,
					phase=PHASE_CONFIG,
					action=ACTION_CLEAR_AVA,
					reference_doctype="Asset Value Adjustment",
					reference_name=row["name"],
					asset=row.get("asset"),
					item_status=st,
					previous_finance_book=source_fb if st == LOG_SUCCESS else row.get("finance_book"),
					updated_finance_book="" if st == LOG_SUCCESS else None,
					error_message=err,
				)
			frappe.db.commit()

		if config_only:
			final = STATUS_COMPLETED if failed == 0 else STATUS_PARTIAL
			frappe.db.set_value(
				RUN_DOCTYPE,
				run_name,
				{
					"status": final,
					"processed_documents": success + failed + skipped,
					"successful_documents": success,
					"failed_documents": failed,
					"skipped_documents": skipped,
					"completed_at": now_datetime(),
					"last_activity": now_datetime(),
				},
			)
			frappe.db.commit()
			if idempotency_key:
				_release_lock(idempotency_key)
			return status(migration_id=run_name)

		# --- Phase: clear JE finance_book ---
		jes = list(plan.get("journal_entries", {}).get("items") or [])
		if voucher_limit:
			jes = jes[: int(voucher_limit)]

		submitted_for_ral: list[str] = []
		voucher_meta: dict[str, dict] = {}

		for je in jes:
			ordinal += 1
			st, err, meta = _clear_journal_entry_finance_book(je["name"], source_fb)
			voucher_meta[je["name"]] = meta
			if st == LOG_SUCCESS:
				success += 1
			elif st == LOG_SKIPPED:
				skipped += 1
			else:
				failed += 1
			_append_log(
				run_name,
				ordinal=ordinal,
				phase=PHASE_VOUCHER,
				action=ACTION_CLEAR_JE,
				reference_doctype="Journal Entry",
				reference_name=je["name"],
				item_status=st,
				previous_finance_book=meta.get("previous_finance_book"),
				updated_finance_book="" if st in (LOG_SUCCESS, LOG_SKIPPED) else None,
				original_debit=meta.get("original_debit"),
				original_credit=meta.get("original_credit"),
				error_message=err,
			)
			# RAL needed when submitted and (cleared now OR still has GL on source FB)
			if meta.get("docstatus") == 1:
				if st == LOG_SUCCESS or _active_gl_still_on_fb(je["name"], source_fb):
					submitted_for_ral.append(je["name"])

		frappe.db.commit()

		# --- Phase: RAL batches ---
		batches = [
			submitted_for_ral[i : i + MAX_VOUCHERS_PER_RAL]
			for i in range(0, len(submitted_for_ral), MAX_VOUCHERS_PER_RAL)
		]
		if max_batches is not None:
			batches = batches[: int(max_batches)]

		for batch_idx, batch in enumerate(batches, start=1):
			frappe.db.set_value(
				RUN_DOCTYPE,
				run_name,
				{
					"current_batch": batch_idx,
					"last_activity": now_datetime(),
				},
			)
			frappe.db.commit()

			vouchers = [{"voucher_type": "Journal Entry", "voucher_no": n} for n in batch]
			ral_result = create_and_run_ral(
				company=company, vouchers=vouchers, migration_id=run_name
			)
			ral_name = ral_result.get("ral_name")
			if ral_name:
				ral_refs.append(ral_name)
			ral_ok = (ral_result.get("status") or "").lower() in ("completed", "success")
			item_map = {
				(it.get("voucher_no") or ""): it for it in (ral_result.get("items") or [])
			}
			# ERPNext RAL item status after success is typically "Reposted"
			_ok_item = {"", "completed", "success", "reposted"}

			for vn in batch:
				ordinal += 1
				it = item_map.get(vn) or {}
				it_status = (it.get("status") or "").lower()
				deb, cred, _n = _voucher_gl_totals(vn)
				still_fb = _active_gl_still_on_fb(vn, source_fb)
				ok = ral_ok and (not still_fb) and (it_status in _ok_item)
				st = LOG_SUCCESS if ok else LOG_FAILED
				if st == LOG_SUCCESS:
					success += 1
				else:
					failed += 1
				meta = voucher_meta.get(vn) or {}
				_append_log(
					run_name,
					ordinal=ordinal,
					phase=PHASE_RAL,
					action=ACTION_RAL,
					reference_doctype="Journal Entry",
					reference_name=vn,
					item_status=st,
					previous_finance_book=source_fb,
					updated_finance_book="",
					original_debit=meta.get("original_debit"),
					original_credit=meta.get("original_credit"),
					resulting_debit=deb,
					resulting_credit=cred,
					ral_reference=ral_name,
					error_message=None
					if ok
					else (
						it.get("traceback")
						or ral_result.get("error")
						or f"RAL/GL check failed (ral_ok={ral_ok}, item_status={it_status}, still_fb={still_fb})"
					),
					remarks=f"batch={batch_idx}; still_on_source_fb={still_fb}; item_status={it_status}",
				)
			frappe.db.commit()

		gl_after = count_gl_active(company, source_fb)
		final = STATUS_COMPLETED if failed == 0 else STATUS_PARTIAL
		if failed and success == 0:
			final = STATUS_FAILED

		frappe.db.set_value(
			RUN_DOCTYPE,
			run_name,
			{
				"status": final,
				"processed_documents": success + failed + skipped,
				"successful_documents": success,
				"failed_documents": failed,
				"skipped_documents": skipped,
				"current_batch": len(batches),
				"last_ral": ral_refs[-1] if ral_refs else None,
				"ral_refs_json": json.dumps(ral_refs),
				"after_active_debit": gl_after["active_debit"],
				"after_active_credit": gl_after["active_credit"],
				"completed_at": now_datetime(),
				"last_activity": now_datetime(),
			},
		)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=f"Finance Book Migration failed: {run_name}")
		frappe.db.set_value(
			RUN_DOCTYPE,
			run_name,
			{
				"status": STATUS_FAILED,
				"last_error": frappe.get_traceback()[:1400],
				"last_activity": now_datetime(),
				"completed_at": now_datetime(),
			},
		)
		frappe.db.commit()
		raise
	finally:
		if idempotency_key:
			_release_lock(idempotency_key)

	return status(migration_id=run_name)


def status(*, migration_id: str | None = None, idempotency_key: str | None = None) -> dict[str, Any]:
	require_privileged_user()
	if not migration_id and idempotency_key:
		migration_id = frappe.db.get_value(
			RUN_DOCTYPE, {"idempotency_key": idempotency_key}, "name"
		)
	if not migration_id:
		frappe.throw("migration_id or idempotency_key required", frappe.ValidationError)
	run = frappe.get_doc(RUN_DOCTYPE, migration_id)
	log_counts = {}
	if frappe.db.exists("DocType", LOG_DOCTYPE):
		for row in frappe.db.sql(
			"""
			SELECT item_status, COUNT(*) FROM `tabFinance Book Migration Log`
			WHERE migration_run=%s GROUP BY item_status
			""",
			(migration_id,),
		):
			log_counts[row[0]] = int(row[1])

	return {
		"api_version": API_VERSION,
		"migration_id": run.name,
		"company": run.company,
		"source_finance_book": run.source_finance_book,
		"target_finance_book": run.target_finance_book or "",
		"status": run.status,
		"plan_hash": run.plan_hash,
		"idempotency_key": run.idempotency_key,
		"total_documents": run.total_documents,
		"total_vouchers": run.total_vouchers,
		"submitted_vouchers": run.submitted_vouchers,
		"config_rows": run.config_rows,
		"processed_documents": run.processed_documents,
		"successful_documents": run.successful_documents,
		"failed_documents": run.failed_documents,
		"skipped_documents": run.skipped_documents,
		"current_batch": run.current_batch,
		"last_ral": run.last_ral,
		"background_job_id": run.background_job_id,
		"before_active_debit": run.before_active_debit,
		"before_active_credit": run.before_active_credit,
		"after_active_debit": run.after_active_debit,
		"after_active_credit": run.after_active_credit,
		"started_by": run.started_by,
		"started_at": str(run.started_at) if run.started_at else None,
		"completed_at": str(run.completed_at) if run.completed_at else None,
		"last_error": run.last_error,
		"log_status_counts": log_counts,
		"verify_json": json.loads(run.verify_json) if run.verify_json else None,
	}


def verify(
	*,
	migration_id: str | None = None,
	company: str | None = None,
	source_finance_book: str | None = None,
) -> dict[str, Any]:
	"""Independent SQL + document checks after execute."""
	require_privileged_user()
	source_fb = source_finance_book
	if migration_id:
		run = frappe.get_doc(RUN_DOCTYPE, migration_id)
		company = company or run.company
		source_fb = source_fb or run.source_finance_book
		plan = json.loads(run.plan_json) if run.plan_json else {}
		je_names = [j["name"] for j in (plan.get("journal_entries") or {}).get("items") or []]
		if not je_names and plan.get("journal_entries", {}).get("names"):
			je_names = plan["journal_entries"]["names"]
	else:
		company = company or DEFAULT_COMPANY
		source_fb = source_fb or DEFAULT_SOURCE_FINANCE_BOOK
		je_names = []

	gl = count_gl_active(company, source_fb)
	refs = list_reference_counts(company, source_fb)

	# JE still on source FB (docstatus < 2)
	je_remaining = int(
		frappe.db.count(
			"Journal Entry",
			{"company": company, "finance_book": source_fb, "docstatus": ["<", 2]},
		)
	)

	# Sample corrected vouchers: amounts + empty FB on active GL
	sample_checks = []
	for vn in je_names[:50]:
		fb_row = frappe.db.get_value(
			"Journal Entry", vn, ["finance_book", "total_debit", "total_credit", "docstatus"], as_dict=True
		)
		if not fb_row:
			continue
		deb, cred, n = _voucher_gl_totals(vn)
		active_fb = frappe.db.sql(
			"""
			SELECT DISTINCT IFNULL(finance_book,'') FROM `tabGL Entry`
			WHERE voucher_type='Journal Entry' AND voucher_no=%s
			  AND IFNULL(is_cancelled,0)=0
			""",
			(vn,),
		)
		fbs = [r[0] for r in active_fb]
		ok = (
			(fb_row.finance_book or "") == ""
			and source_fb not in fbs
			and abs(deb - flt(fb_row.total_debit)) < 0.01
			and abs(cred - flt(fb_row.total_credit)) < 0.01
			and abs(deb - cred) < 0.01
		)
		sample_checks.append(
			{
				"voucher_no": vn,
				"je_finance_book": fb_row.finance_book or "",
				"active_gl_finance_books": fbs,
				"je_debit": flt(fb_row.total_debit),
				"gl_debit": deb,
				"je_credit": flt(fb_row.total_credit),
				"gl_credit": cred,
				"active_gl_rows": n,
				"ok": ok,
			}
		)

	afb_remaining = refs["asset_finance_book"]
	ads_remaining = refs["asset_depreciation_schedule"]
	ava_remaining = refs["asset_value_adjustment"]

	checks = {
		"no_active_gl_on_source_fb": gl["active_gl_rows"] == 0,
		"no_open_je_on_source_fb": je_remaining == 0,
		"no_afb_on_source_fb": afb_remaining == 0,
		"no_ads_on_source_fb": ads_remaining == 0,
		"no_ava_on_source_fb": ava_remaining == 0,
		"sample_vouchers_ok": all(s["ok"] for s in sample_checks) if sample_checks else True,
		"company_default_not_source": (frappe.db.get_value("Company", company, "default_finance_book") or "")
		!= source_fb,
	}
	passed = all(checks.values())

	result = {
		"api_version": API_VERSION,
		"migration_id": migration_id,
		"company": company,
		"source_finance_book": source_fb,
		"passed": passed,
		"checks": checks,
		"gl_summary": gl,
		"reference_counts": refs,
		"je_remaining_on_source_fb": je_remaining,
		"sample_checks": sample_checks,
		"deletion_eligibility": {
			"can_delete_now": all(v == 0 for v in refs.values()),
			"recommendation": "Disable Finance Book; delete only when reference_counts are all zero.",
		},
	}

	if migration_id and frappe.db.exists(RUN_DOCTYPE, migration_id):
		frappe.db.set_value(
			RUN_DOCTYPE,
			migration_id,
			{
				"verify_json": json.dumps(result, ensure_ascii=False, default=str),
				"status": STATUS_VERIFIED if passed else frappe.db.get_value(RUN_DOCTYPE, migration_id, "status"),
				"last_activity": now_datetime(),
			},
		)
		frappe.db.commit()

	return result


def recovery_guidance(*, migration_id: str | None = None) -> dict[str, Any]:
	"""Document recovery — RAL cancel/recreate is not a simple DB undo."""
	require_privileged_user()
	return {
		"api_version": API_VERSION,
		"migration_id": migration_id,
		"rollback_supported": False,
		"reason": (
			"Clearing Finance Book + Repost Accounting Ledger regenerates GL Entries. "
			"There is no safe automatic undo that restores the original finance_book on "
			"active GL without a reverse migration (source='', target='مالی') using the "
			"same lifecycle. Partial failures should be resumed via execute with the same "
			"plan_hash (idempotent skips for already-cleared rows) and remaining RAL batches."
		),
		"partial_failure_procedure": [
			"Call status(migration_id) and inspect Finance Book Migration Log failures.",
			"Fix the underlying voucher/RAL error.",
			"Re-run dry_run (or reuse plan_hash) and execute with a new idempotency_key "
			"scoped to remaining vouchers via voucher_nos allowlist.",
			"Call verify after completion.",
		],
		"preserve": [
			"Original Journal Entry names are preserved (no amend).",
			"RAL references are stored on the run and per-log rows.",
			"Amounts and posting dates are not intentionally changed.",
		],
	}
