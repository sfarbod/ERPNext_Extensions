# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Read-only Asset Depreciation Schedule integrity monitoring.

This service reuses the v5.8.34 classification rules and never writes to
Assets, Depreciation Schedules, Journal Entries, GL Entries, or Asset Value
Adjustments. Scan history is stored only on ADS Integrity Scan documents.
"""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from typing import Any

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from erpnext_extensions.asset_usage_depreciation.services.accounting_amounts import (
	as_money_decimal,
	to_depr_amount,
)
from erpnext_extensions.asset_usage_depreciation.services.ads_amount_normalize import (
	company_requires_whole_ads,
	is_whole_irr_amount,
)
from erpnext_extensions.asset_usage_depreciation.services.ads_duplicate_rows import (
	amounts_exact,
	amounts_match_posted,
	classify_fractional_rows,
	classify_schedule_rows,
	money_text,
)

LOGGER = frappe.logger("ads_integrity_monitor")
LOCK_KEY = "ads_integrity_monitor_lock"
LOCK_TTL_SECONDS = 3600
DEFAULT_BATCH_SIZE = 50
FULLY_BOOKED_RESIDUAL_LIMIT = 2

CATEGORY_DUPLICATE = "Duplicate rows"
CATEGORY_POSTED_MISMATCH = "Posted amount mismatch"
CATEGORY_FRACTIONAL = "Fractional IRR"
CATEGORY_PENDING = "Pending amount mismatch"
CATEGORY_INVALID_JE = "Invalid JE reference"
CATEGORY_MANUAL = "Manual review"

SEVERITY_CRITICAL = "CRITICAL"
SEVERITY_HIGH = "HIGH"
SEVERITY_MEDIUM = "MEDIUM"
SEVERITY_REVIEW = "REVIEW"


def require_monitor_permission() -> None:
	if frappe.session.user == "Administrator":
		return
	roles = set(frappe.get_roles())
	if "System Manager" in roles:
		return
	authorized = _settings_value("authorized_role") or "System Manager"
	if authorized in roles:
		return
	frappe.throw(
		_("Not permitted to run Asset Depreciation Schedule integrity monitoring."), frappe.PermissionError
	)


def _settings_doc():
	if not frappe.db.exists("DocType", "ADS Integrity Monitor Settings"):
		return None
	return frappe.get_single("ADS Integrity Monitor Settings")


def _settings_value(fieldname: str, default=None):
	doc = _settings_doc()
	if not doc:
		return default
	value = doc.get(fieldname)
	return default if value in (None, "") else value


def ensure_monitor_settings() -> None:
	if not frappe.db.exists("DocType", "ADS Integrity Monitor Settings"):
		return
	doc = frappe.get_single("ADS Integrity Monitor Settings")
	changed = False
	if not doc.authorized_role:
		doc.authorized_role = "System Manager"
		changed = True
	if not cint(doc.batch_size):
		doc.batch_size = DEFAULT_BATCH_SIZE
		changed = True
	if changed:
		doc.save(ignore_permissions=True)


def get_monitor_settings() -> dict[str, Any]:
	doc = _settings_doc()
	return {
		"enable_daily_scan": cint(getattr(doc, "enable_daily_scan", 1) if doc else 1),
		"enable_notifications": cint(getattr(doc, "enable_notifications", 1) if doc else 1),
		"notify_system_managers": cint(getattr(doc, "notify_system_managers", 1) if doc else 1),
		"authorized_role": (getattr(doc, "authorized_role", None) if doc else None) or "System Manager",
		"batch_size": cint(getattr(doc, "batch_size", DEFAULT_BATCH_SIZE) if doc else DEFAULT_BATCH_SIZE)
		or DEFAULT_BATCH_SIZE,
		"additional_recipients": (getattr(doc, "additional_recipients", None) if doc else None) or "",
	}


def _chunks(items: list[Any], size: int):
	for i in range(0, len(items), size):
		yield items[i : i + size]


def collect_je_info_orm(je_names: list[str]) -> dict[str, dict[str, Any]]:
	"""Load Journal Entry status and Asset depreciation debits through the ORM."""
	je_info: dict[str, dict[str, Any]] = {}
	if not je_names:
		return je_info
	unique = sorted({name for name in je_names if name})
	for chunk in _chunks(unique, 200):
		for je in frappe.get_all(
			"Journal Entry",
			filters={"name": ["in", chunk]},
			fields=["name", "docstatus", "voucher_type", "posting_date", "company"],
			ignore_permissions=False,
		):
			je_info[je.name] = {
				"docstatus": je.docstatus,
				"voucher_type": je.voucher_type,
				"posting_date": str(je.posting_date) if je.posting_date else None,
				"company": je.company,
				"posted_by_asset": {},
			}
		accounts = frappe.get_all(
			"Journal Entry Account",
			filters={
				"parent": ["in", chunk],
				"parenttype": "Journal Entry",
				"reference_type": "Asset",
				"debit": [">", 0],
			},
			fields=["parent", "reference_name", "debit", "account"],
			ignore_permissions=False,
		)
		account_names = sorted({row.account for row in accounts if row.account})
		expense_accounts = set()
		if account_names:
			for acc in frappe.get_all(
				"Account",
				filters={"name": ["in", account_names], "root_type": "Expense"},
				fields=["name"],
				ignore_permissions=False,
			):
				expense_accounts.add(acc.name)
		for acc in accounts:
			if acc.account not in expense_accounts:
				continue
			info = je_info.setdefault(
				acc.parent,
				{
					"docstatus": None,
					"voucher_type": None,
					"posting_date": None,
					"company": None,
					"posted_by_asset": {},
				},
			)
			current = as_money_decimal(info["posted_by_asset"].get(acc.reference_name, 0))
			info["posted_by_asset"][acc.reference_name] = str(current + as_money_decimal(acc.debit))
	for info in je_info.values():
		for asset_name, posted in list((info.get("posted_by_asset") or {}).items()):
			info["posted_by_asset"][asset_name] = str(as_money_decimal(posted))
	return je_info


def _finding(
	*,
	category: str,
	severity: str,
	asset: str | None,
	ads: str | None,
	reason: str,
	row: dict[str, Any] | None = None,
	actual_amount=None,
	expected_amount=None,
	classification: str | None = None,
	journal_entry: str | None = None,
	je_status=None,
) -> dict[str, Any]:
	row = row or {}
	return {
		"category": category,
		"severity": severity,
		"status": "Open",
		"asset": asset,
		"depreciation_schedule": ads,
		"row_name": row.get("name") or row.get("row_name"),
		"idx_no": row.get("idx") or row.get("idx_no"),
		"schedule_date": str(row.get("schedule_date")) if row.get("schedule_date") else None,
		"journal_entry": journal_entry if journal_entry is not None else row.get("journal_entry"),
		"je_status": None if je_status is None else str(je_status),
		"actual_amount": None if actual_amount is None else money_text(actual_amount),
		"expected_amount": None if expected_amount is None else money_text(expected_amount),
		"classification": classification,
		"reason": reason,
	}


def _finance_book_row(asset_doc, ads_row):
	for row in asset_doc.get("finance_books") or []:
		if int(row.idx or 0) == int(ads_row.get("finance_book_id") or 0) or (
			(row.finance_book or None) == (ads_row.get("finance_book") or None)
		):
			return row
	return asset_doc.finance_books[0] if asset_doc.get("finance_books") else None


def inspect_schedule(
	*,
	ads_row: dict[str, Any],
	rows: list[dict[str, Any]],
	asset_doc,
	je_info: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
	"""Return read-only findings for one submitted Depreciation Schedule."""
	findings: list[dict[str, Any]] = []
	asset = ads_row["asset"]
	ads = ads_row["name"]
	whole_irr = company_requires_whole_ads(ads_row.get("company") or asset_doc.company)

	classified = classify_schedule_rows(
		asset=asset,
		asset_name=asset_doc.asset_name,
		ads=ads,
		finance_book=ads_row.get("finance_book"),
		finance_book_id=ads_row.get("finance_book_id"),
		rows=rows,
		je_info=je_info,
	)
	duplicate_names = {item["row_name"] for item in classified if item.get("action") == "Delete"}
	for item in classified:
		if item.get("classification") == "Confirmed Duplicate":
			findings.append(
				_finding(
					category=CATEGORY_DUPLICATE,
					severity=SEVERITY_HIGH,
					asset=asset,
					ads=ads,
					reason=item.get("reason") or "Confirmed invalid duplicate schedule row.",
					row=item,
					actual_amount=item.get("depreciation_amount"),
					expected_amount=item.get("retained_amount"),
					classification=item.get("classification"),
					journal_entry=item.get("journal_entry"),
					je_status=item.get("je_status"),
				)
			)
		elif item.get("classification") == "Needs Manual Review":
			findings.append(
				_finding(
					category=CATEGORY_MANUAL,
					severity=SEVERITY_REVIEW,
					asset=asset,
					ads=ads,
					reason=item.get("reason") or "Ambiguous schedule row requires review.",
					row=item,
					actual_amount=item.get("depreciation_amount"),
					classification=item.get("classification"),
					journal_entry=item.get("journal_entry"),
					je_status=item.get("je_status"),
				)
			)

	je_counts = Counter(row.get("journal_entry") for row in rows if row.get("journal_entry"))
	for row in rows:
		je_name = row.get("journal_entry")
		if not je_name:
			continue
		info = je_info.get(je_name) or {}
		status = info.get("docstatus")
		posted = (info.get("posted_by_asset") or {}).get(asset)
		if not info or status is None:
			findings.append(
				_finding(
					category=CATEGORY_INVALID_JE,
					severity=SEVERITY_CRITICAL,
					asset=asset,
					ads=ads,
					reason=f"Schedule row is linked to missing Journal Entry {je_name}.",
					row=row,
					actual_amount=row.get("depreciation_amount"),
					classification="Missing Journal Entry",
					journal_entry=je_name,
					je_status="Missing",
				)
			)
			continue
		if status == 0:
			findings.append(
				_finding(
					category=CATEGORY_INVALID_JE,
					severity=SEVERITY_CRITICAL,
					asset=asset,
					ads=ads,
					reason=f"Schedule row is linked to draft Journal Entry {je_name}.",
					row=row,
					actual_amount=row.get("depreciation_amount"),
					classification="Draft Journal Entry",
					journal_entry=je_name,
					je_status=status,
				)
			)
			continue
		if status == 2:
			findings.append(
				_finding(
					category=CATEGORY_INVALID_JE,
					severity=SEVERITY_CRITICAL,
					asset=asset,
					ads=ads,
					reason=f"Schedule row is linked to cancelled Journal Entry {je_name}.",
					row=row,
					actual_amount=row.get("depreciation_amount"),
					classification="Cancelled Journal Entry",
					journal_entry=je_name,
					je_status=status,
				)
			)
			continue
		if info.get("voucher_type") and info.get("voucher_type") != "Depreciation Entry":
			findings.append(
				_finding(
					category=CATEGORY_INVALID_JE,
					severity=SEVERITY_CRITICAL,
					asset=asset,
					ads=ads,
					reason=(
						f"Journal Entry {je_name} voucher type {info.get('voucher_type')} "
						"is not a Depreciation Entry."
					),
					row=row,
					actual_amount=row.get("depreciation_amount"),
					classification="Inappropriate Journal Entry",
					journal_entry=je_name,
					je_status=status,
				)
			)
			continue
		if posted is None:
			findings.append(
				_finding(
					category=CATEGORY_INVALID_JE,
					severity=SEVERITY_CRITICAL,
					asset=asset,
					ads=ads,
					reason=(
						f"Submitted Journal Entry {je_name} has no depreciation debit for Asset {asset}."
					),
					row=row,
					actual_amount=row.get("depreciation_amount"),
					classification="Inappropriate Journal Entry",
					journal_entry=je_name,
					je_status=status,
				)
			)
			continue
		if row["name"] in duplicate_names or je_counts[je_name] > 1:
			continue
		posted_expected = to_depr_amount(posted) if whole_irr else posted
		schedule_matches = (
			amounts_match_posted(row.get("depreciation_amount"), posted_expected)
			if whole_irr
			else amounts_exact(row.get("depreciation_amount"), posted)
		)
		if not schedule_matches:
			findings.append(
				_finding(
					category=CATEGORY_POSTED_MISMATCH,
					severity=SEVERITY_CRITICAL,
					asset=asset,
					ads=ads,
					reason=(
						f"Posted schedule amount {money_text(row.get('depreciation_amount'))} "
						f"differs from submitted Journal Entry {je_name} debit {money_text(posted_expected)}."
					),
					row=row,
					actual_amount=row.get("depreciation_amount"),
					expected_amount=posted_expected,
					classification="Posted Amount Mismatch",
					journal_entry=je_name,
					je_status=status,
				)
			)

	if whole_irr:
		for row in rows:
			if not is_whole_irr_amount(row.get("depreciation_amount")) or (
				row.get("accumulated_depreciation_amount") is not None
				and not is_whole_irr_amount(row.get("accumulated_depreciation_amount"))
			):
				findings.append(
					_finding(
						category=CATEGORY_FRACTIONAL,
						severity=SEVERITY_MEDIUM,
						asset=asset,
						ads=ads,
						reason="IRR schedule amount or accumulated depreciation is fractional.",
						row=row,
						actual_amount=row.get("depreciation_amount"),
						expected_amount=to_depr_amount(row.get("depreciation_amount")),
						classification="Fractional IRR",
						journal_entry=row.get("journal_entry"),
					)
				)

		frac_rows = classify_fractional_rows(
			asset=asset,
			asset_name=asset_doc.asset_name,
			ads=ads,
			finance_book=ads_row.get("finance_book"),
			finance_book_id=ads_row.get("finance_book_id"),
			rows=rows,
			je_info=je_info,
			duplicate_names=duplicate_names,
			whole_irr_required=True,
		)
		for item in frac_rows:
			if item.get("classification") == "Needs Manual Review":
				findings.append(
					_finding(
						category=CATEGORY_MANUAL,
						severity=SEVERITY_REVIEW,
						asset=asset,
						ads=ads,
						reason=item.get("reason") or "Fractional posted row requires review.",
						row=item,
						actual_amount=item.get("depreciation_amount"),
						expected_amount=item.get("posted_depr_amount"),
						classification=item.get("classification"),
						journal_entry=item.get("journal_entry"),
						je_status=item.get("je_status"),
					)
				)

	fb = _finance_book_row(asset_doc, ads_row)
	if fb is not None:
		remaining = to_depr_amount(
			as_money_decimal(fb.value_after_depreciation)
			- as_money_decimal(fb.expected_value_after_useful_life)
		)
		unposted = [row for row in rows if not row.get("journal_entry")]
		unposted_total = sum(to_depr_amount(row.get("depreciation_amount")) for row in unposted)
		if unposted:
			if unposted_total != remaining:
				findings.append(
					_finding(
						category=CATEGORY_PENDING,
						severity=SEVERITY_MEDIUM,
						asset=asset,
						ads=ads,
						reason=(
							f"Unposted schedule total {unposted_total} does not equal remaining "
							f"depreciable value {remaining}."
						),
						actual_amount=unposted_total,
						expected_amount=remaining,
						classification="Pending Amount Mismatch",
					)
				)
			for row in unposted:
				if as_money_decimal(row.get("depreciation_amount")) < 0:
					findings.append(
						_finding(
							category=CATEGORY_PENDING,
							severity=SEVERITY_MEDIUM,
							asset=asset,
							ads=ads,
							reason="Unposted schedule row has a negative depreciation amount.",
							row=row,
							actual_amount=row.get("depreciation_amount"),
							classification="Negative Pending Amount",
						)
					)
			prior_unposted = sum(to_depr_amount(row.get("depreciation_amount")) for row in unposted[:-1])
			expected_final = remaining - prior_unposted
			final_row = unposted[-1]
			if (
				to_depr_amount(final_row.get("depreciation_amount")) != expected_final
				and unposted_total != remaining
			):
				findings.append(
					_finding(
						category=CATEGORY_PENDING,
						severity=SEVERITY_MEDIUM,
						asset=asset,
						ads=ads,
						reason=(
							f"Life-final unposted installment {to_depr_amount(final_row.get('depreciation_amount'))} "
							f"does not absorb the remaining residual {expected_final}."
						),
						row=final_row,
						actual_amount=final_row.get("depreciation_amount"),
						expected_amount=expected_final,
						classification="Final Life Residual",
					)
				)
		if remaining < 0 and abs(remaining) > FULLY_BOOKED_RESIDUAL_LIMIT:
			findings.append(
				_finding(
					category=CATEGORY_PENDING,
					severity=SEVERITY_MEDIUM,
					asset=asset,
					ads=ads,
					reason=f"Remaining depreciable value {remaining} is negative.",
					actual_amount=remaining,
					expected_amount=0,
					classification="Negative Remaining Amount",
				)
			)
		elif not unposted and abs(remaining) > FULLY_BOOKED_RESIDUAL_LIMIT:
			findings.append(
				_finding(
					category=CATEGORY_PENDING,
					severity=SEVERITY_MEDIUM,
					asset=asset,
					ads=ads,
					reason=(
						f"Fully booked schedule has remaining depreciable value {remaining}, "
						"outside the accepted 1-2 IRR historical carrying residual."
					),
					actual_amount=remaining,
					expected_amount=0,
					classification="Fully Booked Residual",
				)
			)

	running = to_depr_amount(asset_doc.opening_accumulated_depreciation)
	for row in rows:
		running = running + to_depr_amount(row.get("depreciation_amount"))
		stored = row.get("accumulated_depreciation_amount")
		if stored is not None and to_depr_amount(stored) != running:
			findings.append(
				_finding(
					category=CATEGORY_PENDING,
					severity=SEVERITY_MEDIUM,
					asset=asset,
					ads=ads,
					reason=(
						f"Accumulated depreciation {money_text(stored)} does not equal the "
						f"running total {running}."
					),
					row=row,
					actual_amount=stored,
					expected_amount=running,
					classification="Accumulated Depreciation Mismatch",
				)
			)
	return findings


def _load_schedule_batch(
	ads_names: list[str],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
	ads_rows = frappe.get_all(
		"Asset Depreciation Schedule",
		filters={"name": ["in", ads_names], "docstatus": 1},
		fields=["name", "asset", "finance_book", "finance_book_id", "company", "modified"],
		ignore_permissions=False,
	)
	submitted_assets = set()
	asset_names = sorted({row.asset for row in ads_rows if row.asset})
	if asset_names:
		submitted_assets = set(
			frappe.get_all(
				"Asset",
				filters={"name": ["in", asset_names], "docstatus": 1},
				pluck="name",
				ignore_permissions=False,
			)
		)
	ads_rows = [row for row in ads_rows if row.asset in submitted_assets]
	parent_names = [row.name for row in ads_rows]
	child_rows = (
		frappe.get_all(
			"Depreciation Schedule",
			filters={"parent": ["in", parent_names or [""]], "parenttype": "Asset Depreciation Schedule"},
			fields=[
				"name",
				"parent",
				"idx",
				"schedule_date",
				"depreciation_amount",
				"accumulated_depreciation_amount",
				"journal_entry",
			],
			order_by="parent asc, idx asc",
			ignore_permissions=False,
		)
		if parent_names
		else []
	)
	by_parent: dict[str, list[dict[str, Any]]] = defaultdict(list)
	for row in child_rows:
		by_parent[row.parent].append(row)
	return ads_rows, by_parent


def scan_batch(ads_names: list[str]) -> dict[str, Any]:
	"""Inspect one batch of submitted schedules. Read-only against business documents."""
	findings: list[dict[str, Any]] = []
	ads_rows, by_parent = _load_schedule_batch(ads_names)
	je_names = [row.journal_entry for rows in by_parent.values() for row in rows if row.journal_entry]
	je_info = collect_je_info_orm(je_names)
	assets_seen: set[str] = set()
	rows_inspected = 0
	for ads_row in ads_rows:
		rows = by_parent.get(ads_row.name) or []
		rows_inspected += len(rows)
		assets_seen.add(ads_row.asset)
		asset_doc = frappe.get_doc("Asset", ads_row.asset)
		findings.extend(
			inspect_schedule(
				ads_row=ads_row,
				rows=rows,
				asset_doc=asset_doc,
				je_info=je_info,
			)
		)
	return {
		"ads_scanned": len(ads_rows),
		"assets_scanned": len(assets_seen),
		"rows_inspected": rows_inspected,
		"findings": findings,
	}


def _cache():
	return frappe.cache


def _acquire_lock() -> bool:
	cache = _cache()
	key = cache.make_key(LOCK_KEY) if hasattr(cache, "make_key") else LOCK_KEY
	try:
		return bool(cache.set(key, frappe.session.user or "scheduler", nx=True, ex=LOCK_TTL_SECONDS))
	except TypeError:
		if cache.get(key):
			return False
		cache.set_value(LOCK_KEY, 1, expires_in_sec=LOCK_TTL_SECONDS)
		return True


def _release_lock() -> None:
	cache = _cache()
	key = cache.make_key(LOCK_KEY) if hasattr(cache, "make_key") else LOCK_KEY
	try:
		cache.delete(key)
	except Exception:
		cache.delete_value(LOCK_KEY)


def _summarize(findings: list[dict[str, Any]]) -> dict[str, Any]:
	by_category = Counter(item["category"] for item in findings)
	by_severity = Counter(item["severity"] for item in findings)
	return {
		"findings_total": len(findings),
		"by_category": dict(by_category),
		"by_severity": dict(by_severity),
		"critical_count": by_severity.get(SEVERITY_CRITICAL, 0),
		"high_count": by_severity.get(SEVERITY_HIGH, 0),
		"medium_count": by_severity.get(SEVERITY_MEDIUM, 0),
		"review_count": by_severity.get(SEVERITY_REVIEW, 0),
	}


def notification_recipients() -> list[str]:
	settings = get_monitor_settings()
	emails: set[str] = set()
	if settings["notify_system_managers"]:
		users = frappe.get_all(
			"Has Role",
			filters={"role": "System Manager", "parenttype": "User"},
			pluck="parent",
			ignore_permissions=False,
		)
		for user in users:
			if user in ("Guest",):
				continue
			info = frappe.db.get_value("User", user, ["enabled", "email"], as_dict=True)
			if info and cint(info.enabled) and info.email:
				emails.add(info.email)
	for line in (settings.get("additional_recipients") or "").splitlines():
		email = line.strip()
		if email and "@" in email:
			emails.add(email)
	return sorted(emails)


def notify_findings(scan_name: str, summary: dict[str, Any], findings: list[dict[str, Any]]) -> bool:
	if not findings:
		return False
	settings = get_monitor_settings()
	if not settings["enable_notifications"]:
		return False
	recipients = notification_recipients()
	if not recipients:
		LOGGER.warning("ADS integrity findings exist but no notification recipients are configured.")
		return False
	lines = [
		f"ADS integrity scan {scan_name} found {summary['findings_total']} issue(s).",
		f"CRITICAL: {summary['critical_count']}",
		f"HIGH: {summary['high_count']}",
		f"MEDIUM: {summary['medium_count']}",
		f"REVIEW: {summary['review_count']}",
		"",
		"Categories:",
	]
	for category, count in sorted((summary.get("by_category") or {}).items()):
		lines.append(f"- {category}: {count}")
	lines.append("")
	lines.append("Open ADS Integrity Scan for the full finding list. No records were modified.")
	frappe.sendmail(
		recipients=recipients,
		subject=_("Asset Depreciation Schedule integrity findings"),
		message="<br>".join(frappe.utils.escape_html(line) for line in lines),
		now=True,
	)
	return True


def _persist_scan(payload: dict[str, Any]) -> str:
	doc = frappe.get_doc(
		{
			"doctype": "ADS Integrity Scan",
			"scan_id": payload["scan_id"],
			"status": payload["status"],
			"started_at": payload["started_at"],
			"finished_at": payload["finished_at"],
			"duration_seconds": payload["duration_seconds"],
			"app_version": payload["app_version"],
			"erpnext_version": payload["erpnext_version"],
			"frappe_version": payload["frappe_version"],
			"triggered_by": payload["triggered_by"],
			"assets_scanned": payload["assets_scanned"],
			"ads_scanned": payload["ads_scanned"],
			"rows_inspected": payload["rows_inspected"],
			"findings_total": payload["summary"]["findings_total"],
			"critical_count": payload["summary"]["critical_count"],
			"high_count": payload["summary"]["high_count"],
			"medium_count": payload["summary"]["medium_count"],
			"review_count": payload["summary"]["review_count"],
			"error_count": len(payload["errors"]),
			"notification_sent": cint(payload.get("notification_sent")),
			"errors": "\n".join(payload["errors"]),
			"findings": payload["findings"],
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def scan_ads_integrity(
	*,
	ads_names: list[str] | None = None,
	asset: str | None = None,
	persist: bool = True,
	notify: bool = True,
	batch_size: int | None = None,
) -> dict[str, Any]:
	"""Run a read-only integrity scan and optionally persist monitoring history."""
	require_monitor_permission()
	if not _acquire_lock():
		return {
			"status": "Skipped",
			"reason": "An ADS integrity scan is already running.",
			"findings": [],
			"summary": _summarize([]),
		}

	started = now_datetime()
	t0 = time.monotonic()
	scan_id = frappe.generate_hash(length=12)
	errors: list[str] = []
	findings: list[dict[str, Any]] = []
	assets_scanned: set[str] = set()
	ads_scanned = 0
	rows_inspected = 0
	settings = get_monitor_settings()
	size = cint(batch_size or settings["batch_size"]) or DEFAULT_BATCH_SIZE

	try:
		filters: dict[str, Any] = {"docstatus": 1}
		if ads_names:
			filters["name"] = ["in", list(dict.fromkeys(ads_names))]
		if asset:
			filters["asset"] = asset
		names = frappe.get_all(
			"Asset Depreciation Schedule",
			filters=filters,
			pluck="name",
			order_by="name asc",
			ignore_permissions=False,
		)
		seen: set[str] = set()
		unique_names = []
		for name in names:
			if name in seen:
				continue
			seen.add(name)
			unique_names.append(name)

		for batch in _chunks(unique_names, size):
			try:
				result = scan_batch(batch)
				findings.extend(result["findings"])
				ads_scanned += result["ads_scanned"]
				rows_inspected += result["rows_inspected"]
				assets_scanned.update(
					frappe.get_all(
						"Asset Depreciation Schedule",
						filters={"name": ["in", batch], "docstatus": 1},
						pluck="asset",
						ignore_permissions=False,
					)
				)
			except Exception as exc:
				message = f"Batch {batch[0]}..{batch[-1]} failed: {exc}"
				errors.append(message)
				LOGGER.exception(message)

		summary = _summarize(findings)
		if errors and findings:
			status = "Incomplete"
		elif errors:
			status = "Failed"
		elif findings:
			status = "Findings"
		else:
			status = "Clean"
		finished = now_datetime()
		duration = round(time.monotonic() - t0, 3)
		payload = {
			"scan_id": scan_id,
			"status": status,
			"started_at": started,
			"finished_at": finished,
			"duration_seconds": duration,
			"app_version": frappe.get_attr("erpnext_extensions.__version__"),
			"erpnext_version": getattr(frappe.get_module("erpnext"), "__version__", None),
			"frappe_version": frappe.__version__,
			"triggered_by": frappe.session.user,
			"assets_scanned": len(assets_scanned),
			"ads_scanned": ads_scanned,
			"rows_inspected": rows_inspected,
			"findings": findings,
			"summary": summary,
			"errors": errors,
			"notification_sent": 0,
		}
		# Prefer installed app versions from the standard helper when available.
		try:
			from frappe.utils.change_log import get_versions

			versions = get_versions() or {}
			payload["erpnext_version"] = (versions.get("erpnext") or {}).get("version") or payload[
				"erpnext_version"
			]
			payload["frappe_version"] = (versions.get("frappe") or {}).get("version") or payload[
				"frappe_version"
			]
			payload["app_version"] = (versions.get("erpnext_extensions") or {}).get("version") or payload[
				"app_version"
			]
		except Exception:
			pass

		scan_name = None
		if persist and frappe.db.exists("DocType", "ADS Integrity Scan"):
			scan_name = _persist_scan(payload)
			payload["name"] = scan_name
			if notify and findings:
				sent = notify_findings(scan_name, summary, findings)
				payload["notification_sent"] = cint(sent)
				if sent:
					frappe.db.set_value("ADS Integrity Scan", scan_name, "notification_sent", 1)

		LOGGER.info(
			"ADS integrity scan %s status=%s ads=%s rows=%s findings=%s errors=%s duration=%ss",
			scan_id,
			status,
			ads_scanned,
			rows_inspected,
			summary["findings_total"],
			len(errors),
			duration,
		)
		return payload
	finally:
		_release_lock()


def run_daily_ads_integrity_scan() -> dict[str, Any] | None:
	"""Scheduler entry point. Read-only against business documents."""
	settings = get_monitor_settings()
	if not settings["enable_daily_scan"]:
		LOGGER.info("Daily ADS integrity scan is disabled.")
		return None
	frappe.set_user("Administrator")
	return scan_ads_integrity(persist=True, notify=bool(settings["enable_notifications"]))


def latest_scan_name() -> str | None:
	if not frappe.db.exists("DocType", "ADS Integrity Scan"):
		return None
	rows = frappe.get_all(
		"ADS Integrity Scan",
		pluck="name",
		order_by="creation desc",
		limit=1,
		ignore_permissions=False,
	)
	return rows[0] if rows else None


def get_scan_status(scan_name: str | None = None) -> dict[str, Any]:
	require_monitor_permission()
	name = scan_name or latest_scan_name()
	if not name:
		return {"status": "None", "message": "No ADS integrity scan has been recorded."}
	doc = frappe.get_doc("ADS Integrity Scan", name)
	return {
		"name": doc.name,
		"scan_id": doc.scan_id,
		"status": doc.status,
		"started_at": str(doc.started_at) if doc.started_at else None,
		"finished_at": str(doc.finished_at) if doc.finished_at else None,
		"duration_seconds": doc.duration_seconds,
		"app_version": doc.app_version,
		"erpnext_version": doc.erpnext_version,
		"frappe_version": doc.frappe_version,
		"assets_scanned": doc.assets_scanned,
		"ads_scanned": doc.ads_scanned,
		"rows_inspected": doc.rows_inspected,
		"findings_total": doc.findings_total,
		"critical_count": doc.critical_count,
		"high_count": doc.high_count,
		"medium_count": doc.medium_count,
		"review_count": doc.review_count,
		"error_count": doc.error_count,
		"notification_sent": doc.notification_sent,
		"errors": doc.errors,
	}


def get_scan_findings(
	*,
	scan_name: str | None = None,
	asset: str | None = None,
	ads: str | None = None,
	category: str | None = None,
	severity: str | None = None,
) -> dict[str, Any]:
	require_monitor_permission()
	name = scan_name or latest_scan_name()
	if not name:
		return {"scan": None, "findings": []}
	doc = frappe.get_doc("ADS Integrity Scan", name)
	findings = []
	for row in doc.findings or []:
		if asset and row.asset != asset:
			continue
		if ads and row.depreciation_schedule != ads:
			continue
		if category and row.category != category:
			continue
		if severity and row.severity != severity:
			continue
		findings.append(
			{
				"category": row.category,
				"severity": row.severity,
				"status": row.status,
				"asset": row.asset,
				"depreciation_schedule": row.depreciation_schedule,
				"row_name": row.row_name,
				"idx_no": row.idx_no,
				"schedule_date": str(row.schedule_date) if row.schedule_date else None,
				"journal_entry": row.journal_entry,
				"je_status": row.je_status,
				"actual_amount": row.actual_amount,
				"expected_amount": row.expected_amount,
				"classification": row.classification,
				"reason": row.reason,
			}
		)
	return {"scan": get_scan_status(name), "findings": findings}


@frappe.whitelist()
def start_ads_integrity_scan(
	asset: str | None = None, depreciation_schedule: str | None = None
) -> dict[str, Any]:
	require_monitor_permission()
	ads_names = [depreciation_schedule] if depreciation_schedule else None
	result = scan_ads_integrity(ads_names=ads_names, asset=asset, persist=True, notify=True)
	payload = dict(result)
	payload.pop("findings", None)
	return payload


@frappe.whitelist()
def get_latest_ads_integrity_status() -> dict[str, Any]:
	return get_scan_status()


@frappe.whitelist()
def get_latest_ads_integrity_findings(
	asset: str | None = None,
	depreciation_schedule: str | None = None,
	category: str | None = None,
	severity: str | None = None,
) -> dict[str, Any]:
	return get_scan_findings(
		asset=asset,
		ads=depreciation_schedule,
		category=category,
		severity=severity,
	)
