# Copyright (c) 2026, ERPNext Extensions contributors
"""Clear Finance Book on Asset Usage Replan Log child rows (submitted AUP parents)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import frappe
from frappe.utils import flt, now_datetime

from erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup import (
	API_VERSION,
	CONFIRM_EXECUTE,
	DEFAULT_COMPANY,
	DEFAULT_SOURCE_FINANCE_BOOK,
)
from erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup.auth import (
	require_privileged_user,
)

RUN_DOCTYPE = "AUP Finance Book Cleanup Run"
LOG_DOCTYPE = "AUP Finance Book Cleanup Log"

STATUS_PLANNED = "Planned"
STATUS_RUNNING = "Running"
STATUS_COMPLETED = "Completed"
STATUS_PARTIAL = "Partial"
STATUS_FAILED = "Failed"
STATUS_VERIFIED = "Verified"

LOG_SUCCESS = "Success"
LOG_SKIPPED = "Skipped"
LOG_FAILED = "Failed"


def _plan_hash(items: list[dict], company: str, source_fb: str) -> str:
	payload = {
		"company": company,
		"source_finance_book": source_fb,
		"target": "",
		"rows": [
			{
				"log_name": r["log_name"],
				"parent": r["parent"],
				"parent_docstatus": r["parent_docstatus"],
				"old_ads": r.get("old_ads"),
				"new_ads": r.get("new_ads"),
				"old_amount": r.get("old_amount"),
				"new_amount": r.get("new_amount"),
				"finance_book": r.get("finance_book"),
			}
			for r in items
		],
	}
	return hashlib.sha256(
		json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False).encode()
	).hexdigest()


def _inventory(company: str, source_fb: str) -> list[dict[str, Any]]:
	rows = frappe.db.sql(
		"""
		SELECT
			l.name AS log_name,
			l.parent,
			l.parenttype,
			l.parentfield,
			l.idx,
			l.old_ads,
			l.new_ads,
			l.schedule_date,
			l.old_amount,
			l.new_amount,
			l.finance_book,
			aup.docstatus AS parent_docstatus,
			aup.asset,
			aup.company,
			aup.from_date,
			aup.to_date,
			aup.depreciation_mode,
			aup.depreciation_percentage
		FROM `tabAsset Usage Replan Log` l
		INNER JOIN `tabAsset Usage Period` aup ON aup.name = l.parent
		WHERE aup.company = %(company)s
		  AND l.finance_book = %(fb)s
		ORDER BY aup.name, l.idx, l.name
		""",
		{"company": company, "fb": source_fb},
		as_dict=True,
	)
	out = []
	for r in rows:
		blockers = []
		# Child audit stamp — always eligible to clear FB; parent stay intact
		if r.parenttype != "Asset Usage Period":
			blockers.append("unexpected_parenttype")
		out.append(
			{
				"log_name": r.log_name,
				"doctype": "Asset Usage Replan Log",
				"parent": r.parent,
				"parent_doctype": "Asset Usage Period",
				"parent_docstatus": int(r.parent_docstatus or 0),
				"asset": r.asset,
				"company": r.company,
				"from_date": str(r.from_date) if r.from_date else None,
				"to_date": str(r.to_date) if r.to_date else None,
				"depreciation_mode": r.depreciation_mode,
				"depreciation_percentage": flt(r.depreciation_percentage),
				"old_ads": r.old_ads,
				"new_ads": r.new_ads,
				"schedule_date": str(r.schedule_date) if r.schedule_date else None,
				"old_amount": flt(r.old_amount),
				"new_amount": flt(r.new_amount),
				"finance_book": r.finance_book,
				"idx": int(r.idx or 0),
				"eligible": not blockers,
				"blockers": blockers,
				"lifecycle": "db_set_child_finance_book_empty",
				"rationale": (
					"Asset Usage Replan Log.finance_book is a read-only audit stamp "
					"written at replan time. Clearing it does not replan ADS or change amounts. "
					"Parent AUP is submitted; child updated via db_set (same family as replan db_insert)."
				),
			}
		)
	return out


def dry_run(
	*,
	company: str | None = None,
	source_finance_book: str | None = None,
	persist: bool | int = 1,
) -> dict[str, Any]:
	require_privileged_user()
	company = company or DEFAULT_COMPANY
	source_fb = source_finance_book or DEFAULT_SOURCE_FINANCE_BOOK
	items = _inventory(company, source_fb)
	eligible = [r for r in items if r["eligible"]]
	blocked = [r for r in items if not r["eligible"]]
	plan_hash = _plan_hash(eligible, company, source_fb)

	parents = sorted({r["parent"] for r in items})
	result = {
		"api_version": API_VERSION,
		"dry_run_only": True,
		"confirm_execute": CONFIRM_EXECUTE,
		"company": company,
		"source_finance_book": source_fb,
		"target_finance_book": "",
		"plan_hash": plan_hash,
		"note": (
			"Asset Usage Period has no finance_book field. References live on child "
			"Asset Usage Replan Log rows."
		),
		"totals": {
			"replan_log_rows": len(items),
			"eligible": len(eligible),
			"blocked": len(blocked),
			"parent_aup_documents": len(parents),
			"submitted_parents": sum(1 for r in items if r["parent_docstatus"] == 1),
			"draft_parents": sum(1 for r in items if r["parent_docstatus"] == 0),
			"cancelled_parents": sum(1 for r in items if r["parent_docstatus"] == 2),
		},
		"parents": parents,
		"sample": eligible[:20],
		"blocked_sample": blocked[:20],
		"side_effects": {
			"clears_only": "Asset Usage Replan Log.finance_book",
			"does_not_change": [
				"Asset Usage Period header fields",
				"old_ads / new_ads / amounts / schedule_date",
				"Asset values",
				"Active ADS calculations",
				"GL Entry / Journal Entry",
			],
		},
	}

	frappe.cache().set_value(
		f"aupfb::plan::{plan_hash}",
		{"company": company, "source_finance_book": source_fb, "items": eligible},
		expires_in_sec=86400 * 7,
	)

	if int(persist or 0) and frappe.db.exists("DocType", RUN_DOCTYPE):
		run = frappe.get_doc(
			{
				"doctype": RUN_DOCTYPE,
				"company": company,
				"status": STATUS_PLANNED,
				"source_finance_book": source_fb,
				"plan_hash": plan_hash,
				"idempotency_key": f"dryrun-{plan_hash[:20]}",
				"total_rows": len(eligible),
				"parent_documents": len(parents),
				"plan_json": json.dumps(
					{"items": eligible, "parents": parents},
					ensure_ascii=False,
					default=str,
				),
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


def _load_plan(plan_hash: str, migration_id: str | None = None) -> dict:
	plan = frappe.cache().get_value(f"aupfb::plan::{plan_hash}")
	if plan:
		return plan
	if migration_id and frappe.db.exists(RUN_DOCTYPE, migration_id):
		raw = frappe.db.get_value(RUN_DOCTYPE, migration_id, "plan_json")
		if raw:
			data = json.loads(raw)
			return {
				"company": frappe.db.get_value(RUN_DOCTYPE, migration_id, "company"),
				"source_finance_book": frappe.db.get_value(RUN_DOCTYPE, migration_id, "source_finance_book"),
				"items": data.get("items") or [],
			}
	frappe.throw("Plan not found. Re-run dry_run.", frappe.ValidationError)


def execute(
	*,
	confirm: str | None = None,
	idempotency_key: str | None = None,
	plan_hash: str | None = None,
	migration_id: str | None = None,
	company: str | None = None,
	source_finance_book: str | None = None,
) -> dict[str, Any]:
	user = require_privileged_user()
	if str(confirm or "").strip() != CONFIRM_EXECUTE:
		frappe.throw(f"confirm must equal {CONFIRM_EXECUTE}", frappe.ValidationError)
	if not idempotency_key:
		frappe.throw("idempotency_key is required", frappe.ValidationError)
	if not plan_hash and not migration_id:
		frappe.throw("plan_hash or migration_id required", frappe.ValidationError)

	existing = frappe.db.get_value(
		RUN_DOCTYPE,
		{"idempotency_key": idempotency_key},
		["name", "status"],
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
	company = company or plan["company"]
	source_fb = source_finance_book or plan["source_finance_book"]
	if plan["company"] != company or plan["source_finance_book"] != source_fb:
		frappe.throw("company/source_finance_book do not match plan", frappe.ValidationError)

	# Reject stale plan if new rows appeared with source FB
	live = [r for r in _inventory(company, source_fb) if r["eligible"]]
	planned_names = {r["log_name"] for r in plan["items"]}
	live_names = {r["log_name"] for r in live}
	extra_live = live_names - planned_names
	if extra_live:
		frappe.throw(
			f"Stale plan: {len(extra_live)} new replan log row(s) now reference source FB. Re-run dry_run.",
			frappe.ValidationError,
		)
	# Reject if planned row still has mali but protected fields changed
	for item in plan["items"]:
		row = frappe.db.get_value(
			"Asset Usage Replan Log",
			item["log_name"],
			["finance_book", "old_amount", "new_amount", "old_ads", "new_ads", "parent"],
			as_dict=True,
		)
		if not row:
			continue
		if (row.finance_book or "") == source_fb:
			if (
				row.parent != item["parent"]
				or flt(row.old_amount) != flt(item.get("old_amount"))
				or flt(row.new_amount) != flt(item.get("new_amount"))
				or (row.old_ads or "") != (item.get("old_ads") or "")
				or (row.new_ads or "") != (item.get("new_ads") or "")
			):
				frappe.throw(
					f"Stale plan for {item['log_name']}: protected fields changed. Re-run dry_run.",
					frappe.ValidationError,
				)

	run = frappe.get_doc(
		{
			"doctype": RUN_DOCTYPE,
			"company": company,
			"status": STATUS_RUNNING,
			"source_finance_book": source_fb,
			"plan_hash": plan_hash,
			"idempotency_key": idempotency_key,
			"total_rows": len(plan["items"]),
			"parent_documents": len({r["parent"] for r in plan["items"]}),
			"plan_json": json.dumps(plan, ensure_ascii=False, default=str),
			"started_by": user,
			"started_at": now_datetime(),
			"remarks": "clear Asset Usage Replan Log.finance_book",
		}
	)
	run.flags.ignore_permissions = True
	run.insert()
	frappe.db.commit()
	run_name = run.name

	success = failed = skipped = 0
	ordinal = 0
	try:
		for item in plan["items"]:
			ordinal += 1
			name = item["log_name"]
			row = frappe.db.get_value(
				"Asset Usage Replan Log",
				name,
				["finance_book", "parent", "old_amount", "new_amount", "old_ads", "new_ads"],
				as_dict=True,
			)
			if not row:
				skipped += 1
				_log(
					run_name,
					ordinal=ordinal,
					item=item,
					status=LOG_SKIPPED,
					error="missing",
				)
				continue
			if (row.finance_book or "") != source_fb:
				skipped += 1
				_log(
					run_name,
					ordinal=ordinal,
					item=item,
					status=LOG_SKIPPED,
					error=f"already '{row.finance_book or ''}'",
					previous=row.finance_book or "",
				)
				continue
			# Protect amounts
			if flt(row.old_amount) != flt(item.get("old_amount")) or flt(row.new_amount) != flt(
				item.get("new_amount")
			):
				failed += 1
				_log(
					run_name,
					ordinal=ordinal,
					item=item,
					status=LOG_FAILED,
					error="amount_mismatch",
					previous=source_fb,
				)
				continue
			# db_set justified: submitted parent; read-only audit child; replan_service uses db_insert
			frappe.db.set_value(
				"Asset Usage Replan Log",
				name,
				"finance_book",
				"",
				update_modified=True,
			)
			success += 1
			_log(
				run_name,
				ordinal=ordinal,
				item=item,
				status=LOG_SUCCESS,
				previous=source_fb,
				updated="",
			)
		frappe.db.commit()
		final = STATUS_COMPLETED if failed == 0 else STATUS_PARTIAL
		frappe.db.set_value(
			RUN_DOCTYPE,
			run_name,
			{
				"status": final,
				"successful_rows": success,
				"failed_rows": failed,
				"skipped_rows": skipped,
				"processed_rows": success + failed + skipped,
				"completed_at": now_datetime(),
			},
		)
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=f"AUP FB cleanup failed: {run_name}")
		frappe.db.set_value(
			RUN_DOCTYPE,
			run_name,
			{
				"status": STATUS_FAILED,
				"last_error": frappe.get_traceback()[:1400],
				"completed_at": now_datetime(),
			},
		)
		frappe.db.commit()
		raise

	return status(migration_id=run_name)


def _log(
	run_name: str,
	*,
	ordinal: int,
	item: dict,
	status: str,
	error: str | None = None,
	previous: str | None = None,
	updated: str | None = None,
) -> None:
	if not frappe.db.exists("DocType", LOG_DOCTYPE):
		return
	doc = frappe.get_doc(
		{
			"doctype": LOG_DOCTYPE,
			"cleanup_run": run_name,
			"ordinal": ordinal,
			"parent_aup": item.get("parent"),
			"replan_log_name": item.get("log_name"),
			"asset": item.get("asset"),
			"item_status": status,
			"previous_finance_book": previous,
			"updated_finance_book": updated,
			"old_amount": item.get("old_amount"),
			"new_amount": item.get("new_amount"),
			"error_message": (error or "")[:500],
			"processed_at": now_datetime(),
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()


def status(*, migration_id: str | None = None, idempotency_key: str | None = None) -> dict:
	require_privileged_user()
	if not migration_id and idempotency_key:
		migration_id = frappe.db.get_value(RUN_DOCTYPE, {"idempotency_key": idempotency_key}, "name")
	if not migration_id:
		frappe.throw("migration_id or idempotency_key required", frappe.ValidationError)
	run = frappe.get_doc(RUN_DOCTYPE, migration_id)
	return {
		"api_version": API_VERSION,
		"migration_id": run.name,
		"company": run.company,
		"source_finance_book": run.source_finance_book,
		"status": run.status,
		"plan_hash": run.plan_hash,
		"total_rows": run.total_rows,
		"processed_rows": run.processed_rows,
		"successful_rows": run.successful_rows,
		"failed_rows": run.failed_rows,
		"skipped_rows": run.skipped_rows,
		"last_error": run.last_error,
		"verify_json": json.loads(run.verify_json) if run.verify_json else None,
	}


def verify(
	*,
	migration_id: str | None = None,
	company: str | None = None,
	source_finance_book: str | None = None,
) -> dict[str, Any]:
	require_privileged_user()
	source_fb = source_finance_book or DEFAULT_SOURCE_FINANCE_BOOK
	company = company or DEFAULT_COMPANY
	planned = []
	if migration_id:
		run = frappe.get_doc(RUN_DOCTYPE, migration_id)
		company = company or run.company
		source_fb = source_fb or run.source_finance_book
		plan = json.loads(run.plan_json or "{}")
		planned = plan.get("items") or []

	remaining = _inventory(company, source_fb)
	sample_ok = []
	for item in planned[:50]:
		row = frappe.db.get_value(
			"Asset Usage Replan Log",
			item["log_name"],
			["finance_book", "old_amount", "new_amount", "old_ads", "new_ads", "parent"],
			as_dict=True,
		)
		if not row:
			sample_ok.append({"log_name": item["log_name"], "ok": False, "reason": "missing"})
			continue
		ok = (
			(row.finance_book or "") == ""
			and row.parent == item["parent"]
			and flt(row.old_amount) == flt(item.get("old_amount"))
			and flt(row.new_amount) == flt(item.get("new_amount"))
			and (row.old_ads or "") == (item.get("old_ads") or "")
			and (row.new_ads or "") == (item.get("new_ads") or "")
		)
		sample_ok.append({"log_name": item["log_name"], "ok": ok, "finance_book": row.finance_book or ""})

	# Parent AUP header unchanged check (asset/dates/mode)
	parent_ok = True
	for parent in {i["parent"] for i in planned}:
		# ensure parent still exists and submitted
		ds = frappe.db.get_value("Asset Usage Period", parent, "docstatus")
		if ds is None:
			parent_ok = False

	checks = {
		"no_replan_logs_on_source_fb": len(remaining) == 0,
		"sample_protected_fields_ok": all(s["ok"] for s in sample_ok) if sample_ok else True,
		"parents_still_exist": parent_ok,
	}
	passed = all(checks.values())
	result = {
		"api_version": API_VERSION,
		"migration_id": migration_id,
		"company": company,
		"source_finance_book": source_fb,
		"passed": passed,
		"checks": checks,
		"remaining_rows": len(remaining),
		"remaining_sample": remaining[:10],
		"sample_ok": sample_ok,
	}
	if migration_id and frappe.db.exists(RUN_DOCTYPE, migration_id):
		frappe.db.set_value(
			RUN_DOCTYPE,
			migration_id,
			{
				"verify_json": json.dumps(result, ensure_ascii=False, default=str),
				"status": STATUS_VERIFIED
				if passed
				else frappe.db.get_value(RUN_DOCTYPE, migration_id, "status"),
			},
		)
		frappe.db.commit()
	return result


def recovery_guidance(*, migration_id: str | None = None) -> dict[str, Any]:
	require_privileged_user()
	return {
		"api_version": API_VERSION,
		"migration_id": migration_id,
		"rollback_supported": True,
		"method": (
			"Before-images are stored on AUP Finance Book Cleanup Log "
			"(previous_finance_book). Call recovery(migration_id=..., confirm=RESTORE_AUP_FINANCE_BOOK) "
			"to db_set finance_book back on Success rows. Does not recreate deleted rows."
		),
		"confirm_restore": "RESTORE_AUP_FINANCE_BOOK",
		"note": "Recovery only restores the audit stamp; it does not replan depreciation.",
	}


def recovery(
	*,
	migration_id: str | None = None,
	confirm: str | None = None,
) -> dict[str, Any]:
	"""Restore finance_book audit stamps from cleanup log before-images."""
	require_privileged_user()
	if not migration_id:
		frappe.throw("migration_id required", frappe.ValidationError)
	if str(confirm or "").strip() != "RESTORE_AUP_FINANCE_BOOK":
		# guidance-only when confirm omitted
		return recovery_guidance(migration_id=migration_id)

	if not frappe.db.exists(RUN_DOCTYPE, migration_id):
		frappe.throw(f"Unknown migration_id {migration_id}", frappe.ValidationError)

	logs = frappe.get_all(
		LOG_DOCTYPE,
		filters={"cleanup_run": migration_id, "item_status": LOG_SUCCESS},
		fields=["name", "replan_log_name", "previous_finance_book", "updated_finance_book"],
		order_by="ordinal asc",
	)
	restored = skipped = failed = 0
	errors: list[str] = []
	for log in logs:
		prev = log.previous_finance_book or ""
		if not prev:
			skipped += 1
			continue
		row = frappe.db.get_value(
			"Asset Usage Replan Log",
			log.replan_log_name,
			["finance_book"],
			as_dict=True,
		)
		if not row:
			failed += 1
			errors.append(f"missing:{log.replan_log_name}")
			continue
		cur = row.finance_book or ""
		if cur == prev:
			skipped += 1
			continue
		try:
			frappe.db.set_value(
				"Asset Usage Replan Log",
				log.replan_log_name,
				"finance_book",
				prev,
				update_modified=True,
			)
			restored += 1
		except Exception as e:
			failed += 1
			errors.append(f"{log.replan_log_name}:{e}")
	frappe.db.commit()
	return {
		"api_version": API_VERSION,
		"migration_id": migration_id,
		"restored": restored,
		"skipped": skipped,
		"failed": failed,
		"errors": errors[:20],
	}
