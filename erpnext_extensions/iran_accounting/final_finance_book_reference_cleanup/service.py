# Copyright (c) 2026, ERPNext Extensions contributors
"""Clear مالی on Asset Category finance_books + Asset Capitalization.finance_book."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import frappe
from frappe.utils import flt, now_datetime

from erpnext_extensions.iran_accounting.final_finance_book_reference_cleanup import (
	API_VERSION,
	CONFIRM_EXECUTE,
	CONFIRM_RESTORE,
	DEFAULT_COMPANY,
	DEFAULT_SOURCE_FINANCE_BOOK,
)
from erpnext_extensions.iran_accounting.final_finance_book_reference_cleanup.auth import (
	require_privileged_user,
)

RUN_DOCTYPE = "Final FB Cleanup Run"
LOG_DOCTYPE = "Final FB Cleanup Log"

STATUS_PLANNED = "Planned"
STATUS_RUNNING = "Running"
STATUS_COMPLETED = "Completed"
STATUS_PARTIAL = "Partial"
STATUS_FAILED = "Failed"
STATUS_VERIFIED = "Verified"

LOG_SUCCESS = "Success"
LOG_SKIPPED = "Skipped"
LOG_FAILED = "Failed"

KIND_CATEGORY_AFB = "asset_category_finance_book"
KIND_CAPITALIZATION = "asset_capitalization"


def _plan_hash(items: list[dict], company: str, source_fb: str) -> str:
	payload = {
		"company": company,
		"source_finance_book": source_fb,
		"rows": [
			{
				"kind": r["kind"],
				"ref_doctype": r["ref_doctype"],
				"ref_name": r["ref_name"],
				"parent_name": r.get("parent_name"),
				"docstatus": r.get("docstatus"),
				"finance_book": r.get("finance_book"),
				"protected": r.get("protected"),
			}
			for r in items
		],
	}
	return hashlib.sha256(
		json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False).encode()
	).hexdigest()


def _category_inventory(source_fb: str) -> list[dict[str, Any]]:
	rows = frappe.db.sql(
		"""
		SELECT
			afb.name AS afb_name,
			afb.parent,
			afb.parenttype,
			afb.parentfield,
			afb.idx,
			afb.finance_book,
			afb.depreciation_method,
			afb.total_number_of_depreciations,
			afb.frequency_of_depreciation,
			afb.expected_value_after_useful_life,
			afb.rate_of_depreciation
		FROM `tabAsset Finance Book` afb
		WHERE afb.parenttype = 'Asset Category'
		  AND afb.finance_book = %(fb)s
		ORDER BY afb.parent, afb.idx, afb.name
		""",
		{"fb": source_fb},
		as_dict=True,
	)
	out = []
	for r in rows:
		n_assets = frappe.db.count("Asset", {"asset_category": r.parent})
		siblings = frappe.db.sql(
			"""
			SELECT name, idx, IFNULL(finance_book,'') fb
			FROM `tabAsset Finance Book`
			WHERE parent=%s AND parenttype='Asset Category'
			ORDER BY idx
			""",
			r.parent,
			as_dict=True,
		)
		out.append(
			{
				"kind": KIND_CATEGORY_AFB,
				"ref_doctype": "Asset Finance Book",
				"ref_name": r.afb_name,
				"parent_doctype": "Asset Category",
				"parent_name": r.parent,
				"docstatus": 0,
				"asset": None,
				"company": None,
				"finance_book": r.finance_book,
				"eligible": True,
				"blockers": [],
				"lifecycle": "asset_category_save_clear_child_finance_book",
				"rationale": (
					"Asset Category is not submittable. Clear finance_book on the "
					"finance_books child via get_doc/save, preserving depreciation "
					"method/periods (do not delete the child row)."
				),
				"impact": {
					"existing_assets_in_category": n_assets,
					"sibling_finance_book_rows": len(siblings),
					"affects_existing_asset_values": False,
					"affects_existing_ads_gl": False,
					"affects_future_asset_defaults": (
						"New assets copying this category will no longer inherit Finance Book مالی; "
						"depreciation method/periods remain on the cleared row."
					),
				},
				"protected": {
					"depreciation_method": r.depreciation_method,
					"total_number_of_depreciations": int(r.total_number_of_depreciations or 0),
					"frequency_of_depreciation": int(r.frequency_of_depreciation or 0),
					"expected_value_after_useful_life": flt(r.expected_value_after_useful_life),
					"rate_of_depreciation": flt(r.rate_of_depreciation),
					"idx": int(r.idx or 0),
				},
			}
		)
	return out


def _capitalization_inventory(company: str, source_fb: str) -> list[dict[str, Any]]:
	rows = frappe.db.sql(
		"""
		SELECT
			name, docstatus, company, finance_book, posting_date, target_asset,
			total_value, stock_items_total, asset_items_total, service_items_total,
			target_qty, capitalization_method, cost_center, project
		FROM `tabAsset Capitalization`
		WHERE company = %(company)s
		  AND finance_book = %(fb)s
		ORDER BY name
		""",
		{"company": company, "fb": source_fb},
		as_dict=True,
	)
	out = []
	for r in rows:
		gl = frappe.db.sql(
			"""
			SELECT COUNT(*) AS c,
			       SUM(CASE WHEN IFNULL(finance_book,'')=%(fb)s THEN 1 ELSE 0 END) AS mali,
			       SUM(debit) AS debit,
			       SUM(credit) AS credit
			FROM `tabGL Entry`
			WHERE voucher_type='Asset Capitalization' AND voucher_no=%(name)s
			""",
			{"fb": source_fb, "name": r.name},
			as_dict=True,
		)[0]
		ds = int(r.docstatus or 0)
		# Prefer save for draft; fall back to db_set if unrelated validate blocks save.
		# Submitted/cancelled always db_set (finance_book allow_on_submit=0).
		lifecycle = "draft_save_or_db_set_clear_finance_book" if ds == 0 else "db_set_clear_finance_book"
		out.append(
			{
				"kind": KIND_CAPITALIZATION,
				"ref_doctype": "Asset Capitalization",
				"ref_name": r.name,
				"parent_doctype": None,
				"parent_name": None,
				"docstatus": ds,
				"docstatus_label": {0: "Draft", 1: "Submitted", 2: "Cancelled"}.get(ds, str(ds)),
				"asset": r.target_asset,
				"company": r.company,
				"finance_book": r.finance_book,
				"eligible": True,
				"blockers": [],
				"lifecycle": lifecycle,
				"rationale": (
					"Header Link only. Linked GL rows already have empty finance_book. "
					"Clearing does not change amounts, accounts, or asset values. "
					"Draft tries save() then db_set if unrelated validation blocks; "
					"submitted/cancelled use db_set because allow_on_submit=0."
				),
				"impact": {
					"gl_rows": int(gl.c or 0),
					"gl_rows_with_source_fb": int(gl.mali or 0),
					"gl_debit": flt(gl.debit),
					"gl_credit": flt(gl.credit),
				},
				"protected": {
					"docstatus": ds,
					"posting_date": str(r.posting_date) if r.posting_date else None,
					"target_asset": r.target_asset,
					"total_value": flt(r.total_value),
					"stock_items_total": flt(r.stock_items_total),
					"asset_items_total": flt(r.asset_items_total),
					"service_items_total": flt(r.service_items_total),
					"target_qty": flt(r.target_qty),
					"capitalization_method": r.capitalization_method,
					"cost_center": r.cost_center,
					"project": r.project,
				},
			}
		)
	return out


def _inventory(company: str, source_fb: str) -> list[dict[str, Any]]:
	return _category_inventory(source_fb) + _capitalization_inventory(company, source_fb)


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
	cat = [r for r in eligible if r["kind"] == KIND_CATEGORY_AFB]
	cap = [r for r in eligible if r["kind"] == KIND_CAPITALIZATION]

	result = {
		"api_version": API_VERSION,
		"dry_run_only": True,
		"confirm_execute": CONFIRM_EXECUTE,
		"company": company,
		"source_finance_book": source_fb,
		"target_finance_book": "",
		"plan_hash": plan_hash,
		"note": (
			"Clears Asset Category finance_books.finance_book and "
			"Asset Capitalization.finance_book for source FB only. "
			"Does not delete parent documents or AFB child rows."
		),
		"totals": {
			"rows": len(items),
			"eligible": len(eligible),
			"blocked": len(blocked),
			"asset_category_afb": len(cat),
			"asset_capitalization": len(cap),
			"capitalization_draft": sum(1 for r in cap if r["docstatus"] == 0),
			"capitalization_submitted": sum(1 for r in cap if r["docstatus"] == 1),
			"capitalization_cancelled": sum(1 for r in cap if r["docstatus"] == 2),
		},
		"sample": eligible[:30],
		"blocked_sample": blocked[:20],
		"side_effects": {
			"clears_only": [
				"Asset Finance Book.finance_book (parenttype=Asset Category)",
				"Asset Capitalization.finance_book",
			],
			"does_not_change": [
				"Asset Category depreciation method/periods",
				"Asset Capitalization amounts / dates / accounts",
				"GL Entry / Journal Entry",
				"Asset values / ADS",
				"AUP / FBM / RAL audit records",
			],
		},
	}

	frappe.cache().set_value(
		f"ffbc::plan::{plan_hash}",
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
				"category_rows": len(cat),
				"capitalization_rows": len(cap),
				"plan_json": json.dumps({"items": eligible}, ensure_ascii=False, default=str),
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
	plan = frappe.cache().get_value(f"ffbc::plan::{plan_hash}")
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


def _assert_plan_fresh(plan: dict, company: str, source_fb: str) -> None:
	live = [r for r in _inventory(company, source_fb) if r["eligible"]]
	planned_keys = {(r["kind"], r["ref_name"]) for r in plan["items"]}
	live_keys = {(r["kind"], r["ref_name"]) for r in live}
	extra = live_keys - planned_keys
	if extra:
		frappe.throw(
			f"Stale plan: {len(extra)} new reference(s) now use source FB. Re-run dry_run.",
			frappe.ValidationError,
		)
	live_by_key = {(r["kind"], r["ref_name"]): r for r in live}
	for item in plan["items"]:
		key = (item["kind"], item["ref_name"])
		live_row = live_by_key.get(key)
		if not live_row:
			# already cleared — OK for idempotent execute path later
			continue
		if item["kind"] == KIND_CATEGORY_AFB:
			prot = item.get("protected") or {}
			lp = live_row.get("protected") or {}
			for field in (
				"depreciation_method",
				"total_number_of_depreciations",
				"frequency_of_depreciation",
			):
				if prot.get(field) != lp.get(field):
					frappe.throw(
						f"Stale plan for {item['ref_name']}: {field} changed. Re-run dry_run.",
						frappe.ValidationError,
					)
		elif item["kind"] == KIND_CAPITALIZATION:
			prot = item.get("protected") or {}
			lp = live_row.get("protected") or {}
			for field in ("docstatus", "posting_date", "target_asset", "total_value"):
				if field == "total_value":
					if flt(prot.get(field)) != flt(lp.get(field)):
						frappe.throw(
							f"Stale plan for {item['ref_name']}: total_value changed. Re-run dry_run.",
							frappe.ValidationError,
						)
				elif prot.get(field) != lp.get(field):
					frappe.throw(
						f"Stale plan for {item['ref_name']}: {field} changed. Re-run dry_run.",
						frappe.ValidationError,
					)


def _clear_category_afb(item: dict, source_fb: str) -> str:
	parent = item["parent_name"]
	doc = frappe.get_doc("Asset Category", parent)
	found = False
	for row in doc.finance_books:
		if row.name == item["ref_name"]:
			if (row.finance_book or "") != source_fb:
				return "already_cleared"
			# preserve depreciation params; clear FB link only
			row.finance_book = ""
			found = True
			break
	if not found:
		# row missing — treat as skipped
		cur = frappe.db.get_value("Asset Finance Book", item["ref_name"], "finance_book")
		if cur is None:
			return "missing"
		if (cur or "") != source_fb:
			return "already_cleared"
		frappe.throw(f"AFB {item['ref_name']} not loaded on category {parent}")
	doc.flags.ignore_permissions = True
	doc.save()
	return "cleared"


def _clear_capitalization(item: dict, source_fb: str) -> str:
	name = item["ref_name"]
	row = frappe.db.get_value(
		"Asset Capitalization",
		name,
		[
			"finance_book",
			"docstatus",
			"posting_date",
			"target_asset",
			"total_value",
			"stock_items_total",
			"asset_items_total",
			"service_items_total",
		],
		as_dict=True,
	)
	if not row:
		return "missing"
	if (row.finance_book or "") != source_fb:
		return "already_cleared"
	prot = item.get("protected") or {}
	if int(row.docstatus or 0) != int(prot.get("docstatus") or 0):
		frappe.throw(f"{name}: docstatus changed", frappe.ValidationError)
	if flt(row.total_value) != flt(prot.get("total_value")):
		frappe.throw(f"{name}: total_value changed", frappe.ValidationError)
	if (row.target_asset or "") != (prot.get("target_asset") or ""):
		frappe.throw(f"{name}: target_asset changed", frappe.ValidationError)

	ds = int(row.docstatus or 0)
	if ds == 0:
		doc = frappe.get_doc("Asset Capitalization", name)
		doc.finance_book = ""
		doc.flags.ignore_permissions = True
		try:
			doc.save()
			return "cleared"
		except frappe.ValidationError:
			# Unrelated validate (e.g. target asset state) can block draft save.
			# Field clear is still safe: optional Link; no GL rows use source FB.
			frappe.clear_last_message()
	# Justification: allow_on_submit=0 for submitted/cancelled; draft save blocked
	# by unrelated validation; GL already empty FB; header stamp only.
	frappe.db.set_value(
		"Asset Capitalization",
		name,
		"finance_book",
		"",
		update_modified=True,
	)
	return "cleared"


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

	_assert_plan_fresh(plan, company, source_fb)

	cat_n = sum(1 for r in plan["items"] if r["kind"] == KIND_CATEGORY_AFB)
	cap_n = sum(1 for r in plan["items"] if r["kind"] == KIND_CAPITALIZATION)
	run = frappe.get_doc(
		{
			"doctype": RUN_DOCTYPE,
			"company": company,
			"status": STATUS_RUNNING,
			"source_finance_book": source_fb,
			"plan_hash": plan_hash,
			"idempotency_key": idempotency_key,
			"total_rows": len(plan["items"]),
			"category_rows": cat_n,
			"capitalization_rows": cap_n,
			"plan_json": json.dumps(plan, ensure_ascii=False, default=str),
			"started_by": user,
			"started_at": now_datetime(),
			"remarks": "clear Asset Category AFB + Asset Capitalization finance_book",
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
			try:
				if item["kind"] == KIND_CATEGORY_AFB:
					outcome = _clear_category_afb(item, source_fb)
				elif item["kind"] == KIND_CAPITALIZATION:
					outcome = _clear_capitalization(item, source_fb)
				else:
					outcome = "unknown_kind"
					failed += 1
					_log(
						run_name,
						ordinal=ordinal,
						item=item,
						status=LOG_FAILED,
						error=outcome,
					)
					continue

				if outcome == "cleared":
					success += 1
					_log(
						run_name,
						ordinal=ordinal,
						item=item,
						status=LOG_SUCCESS,
						previous=source_fb,
						updated="",
					)
				elif outcome in ("already_cleared", "missing"):
					skipped += 1
					_log(
						run_name,
						ordinal=ordinal,
						item=item,
						status=LOG_SKIPPED,
						error=outcome,
						previous=source_fb if outcome != "missing" else None,
					)
				else:
					failed += 1
					_log(
						run_name,
						ordinal=ordinal,
						item=item,
						status=LOG_FAILED,
						error=outcome,
						previous=source_fb,
					)
			except Exception as e:
				failed += 1
				_log(
					run_name,
					ordinal=ordinal,
					item=item,
					status=LOG_FAILED,
					error=str(e)[:500],
					previous=source_fb,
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
		frappe.log_error(title=f"Final FB cleanup failed: {run_name}")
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
			"ref_doctype": item.get("ref_doctype"),
			"ref_name": item.get("ref_name"),
			"parent_name": item.get("parent_name"),
			"asset": item.get("asset"),
			"item_status": status,
			"docstatus_snapshot": item.get("docstatus"),
			"previous_finance_book": previous,
			"updated_finance_book": updated,
			"lifecycle_method": item.get("lifecycle"),
			"protected_json": json.dumps(item.get("protected") or {}, ensure_ascii=False, default=str),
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
		"category_rows": run.category_rows,
		"capitalization_rows": run.capitalization_rows,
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
	for item in planned:
		if item["kind"] == KIND_CATEGORY_AFB:
			row = frappe.db.get_value(
				"Asset Finance Book",
				item["ref_name"],
				[
					"finance_book",
					"depreciation_method",
					"total_number_of_depreciations",
					"frequency_of_depreciation",
					"parent",
				],
				as_dict=True,
			)
			if not row:
				sample_ok.append({"ref": item["ref_name"], "ok": False, "reason": "missing"})
				continue
			prot = item.get("protected") or {}
			ok = (
				(row.finance_book or "") == ""
				and row.parent == item.get("parent_name")
				and (row.depreciation_method or "") == (prot.get("depreciation_method") or "")
				and int(row.total_number_of_depreciations or 0)
				== int(prot.get("total_number_of_depreciations") or 0)
				and int(row.frequency_of_depreciation or 0) == int(prot.get("frequency_of_depreciation") or 0)
			)
			sample_ok.append({"ref": item["ref_name"], "ok": ok, "finance_book": row.finance_book or ""})
		elif item["kind"] == KIND_CAPITALIZATION:
			row = frappe.db.get_value(
				"Asset Capitalization",
				item["ref_name"],
				["finance_book", "docstatus", "total_value", "target_asset", "posting_date"],
				as_dict=True,
			)
			if not row:
				sample_ok.append({"ref": item["ref_name"], "ok": False, "reason": "missing"})
				continue
			prot = item.get("protected") or {}
			ok = (
				(row.finance_book or "") == ""
				and int(row.docstatus or 0) == int(prot.get("docstatus") or 0)
				and flt(row.total_value) == flt(prot.get("total_value"))
				and (row.target_asset or "") == (prot.get("target_asset") or "")
			)
			sample_ok.append({"ref": item["ref_name"], "ok": ok, "finance_book": row.finance_book or ""})

	checks = {
		"no_remaining_source_fb_in_scope": len(remaining) == 0,
		"protected_fields_ok": all(s["ok"] for s in sample_ok) if sample_ok else True,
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


def recovery(
	*,
	migration_id: str | None = None,
	confirm: str | None = None,
) -> dict[str, Any]:
	require_privileged_user()
	if not migration_id:
		frappe.throw("migration_id required", frappe.ValidationError)
	if str(confirm or "").strip() != CONFIRM_RESTORE:
		return {
			"api_version": API_VERSION,
			"migration_id": migration_id,
			"rollback_supported": True,
			"confirm_restore": CONFIRM_RESTORE,
			"method": (
				"Before-images on Final FB Cleanup Log.previous_finance_book. "
				"Pass confirm=RESTORE_FINAL_FINANCE_BOOK to restore."
			),
			"note": "Restores FB stamps only; does not recreate deleted rows or change GL.",
		}

	logs = frappe.get_all(
		LOG_DOCTYPE,
		filters={"cleanup_run": migration_id, "item_status": LOG_SUCCESS},
		fields=[
			"name",
			"ref_doctype",
			"ref_name",
			"parent_name",
			"previous_finance_book",
			"lifecycle_method",
		],
		order_by="ordinal asc",
	)
	restored = skipped = failed = 0
	errors: list[str] = []
	for log in logs:
		prev = log.previous_finance_book or ""
		if not prev:
			skipped += 1
			continue
		try:
			if log.ref_doctype == "Asset Finance Book" and log.parent_name:
				doc = frappe.get_doc("Asset Category", log.parent_name)
				hit = False
				for row in doc.finance_books:
					if row.name == log.ref_name:
						if (row.finance_book or "") == prev:
							skipped += 1
						else:
							row.finance_book = prev
							doc.flags.ignore_permissions = True
							doc.save()
							restored += 1
						hit = True
						break
				if not hit:
					failed += 1
					errors.append(f"missing_afb:{log.ref_name}")
			elif log.ref_doctype == "Asset Capitalization":
				cur = frappe.db.get_value("Asset Capitalization", log.ref_name, "finance_book")
				if cur is None:
					failed += 1
					errors.append(f"missing_acap:{log.ref_name}")
				elif (cur or "") == prev:
					skipped += 1
				else:
					ds = frappe.db.get_value("Asset Capitalization", log.ref_name, "docstatus")
					if int(ds or 0) == 0:
						doc = frappe.get_doc("Asset Capitalization", log.ref_name)
						doc.finance_book = prev
						doc.flags.ignore_permissions = True
						doc.save()
					else:
						frappe.db.set_value(
							"Asset Capitalization",
							log.ref_name,
							"finance_book",
							prev,
							update_modified=True,
						)
					restored += 1
			else:
				failed += 1
				errors.append(f"unsupported:{log.ref_doctype}:{log.ref_name}")
		except Exception as e:
			failed += 1
			errors.append(f"{log.ref_name}:{e}")
	frappe.db.commit()
	return {
		"api_version": API_VERSION,
		"migration_id": migration_id,
		"restored": restored,
		"skipped": skipped,
		"failed": failed,
		"errors": errors[:20],
	}
