# Copyright (c) 2026, ERPNext Extensions contributors
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal
from typing import Any

import frappe

from erpnext_extensions.iran_accounting.party_account_migration.constants import MAX_VOUCHERS_PER_RAL
from erpnext_extensions.iran_accounting.party_account_migration.excel_loader import (
	account_code,
	codes_match,
	infer_doctype,
	money,
)


def require_privileged_user() -> str:
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	if user == "Administrator" or "System Manager" in roles or "Accounts Manager" in roles:
		return user
	frappe.throw(
		"Party Account Migration requires Administrator, System Manager, or Accounts Manager",
		frappe.PermissionError,
	)


def resolve_account(code: str, company: str | None = None) -> dict | None:
	code = (code or "").strip()
	if not code:
		return None
	filters = {"is_group": 0}
	if company:
		filters["company"] = company
	# exact name
	if frappe.db.exists("Account", code):
		return frappe.db.get_value(
			"Account",
			code,
			["name", "account_number", "account_type", "company", "root_type", "account_currency", "disabled"],
			as_dict=True,
		)
	rows = frappe.db.sql(
		"""
		SELECT name, account_number, account_type, company, root_type, account_currency, disabled
		FROM tabAccount
		WHERE is_group=0 AND disabled=0
		  AND (account_number=%s OR name LIKE %s)
		  {company_clause}
		ORDER BY name LIMIT 5
		""".format(company_clause="AND company=%s" if company else ""),
		(code, f"{code} %", company) if company else (code, f"{code} %"),
		as_dict=True,
	)
	return rows[0] if rows else None


def build_dry_run_plan(
	rows: list[dict[str, Any]],
	*,
	company: str | None = None,
) -> dict[str, Any]:
	"""Validate all mapping rows against live DB. Read-only."""
	status_counts: Counter = Counter()
	fin = defaultdict(lambda: {"debit": Decimal("0"), "credit": Decimal("0"), "count": 0})
	validated_rows = []
	party_master_targets = {}
	doc_key_counts = Counter(
		(r["document_number"], r["party"], r["old_account_code"], r["new_account_code"]) for r in rows
	)
	voucher_row_counts = Counter(r["document_number"] for r in rows)

	# Prefetch
	by_type = defaultdict(list)
	for r in rows:
		dt = r.get("doctype") or infer_doctype(r["document_number"])
		r["doctype"] = dt
		if dt:
			by_type[dt].append(r["document_number"])

	pi = _fetch_map(
		"Purchase Invoice",
		by_type.get("Purchase Invoice") or [],
		"name, docstatus, supplier, supplier_name, credit_to, company, posting_date, outstanding_amount, is_return, return_against, status",
	)
	pe = _fetch_map(
		"Payment Entry",
		by_type.get("Payment Entry") or [],
		"name, docstatus, party_type, party, party_name, paid_from, paid_to, company, posting_date, payment_type, status",
	)
	je = _fetch_map(
		"Journal Entry",
		by_type.get("Journal Entry") or [],
		"name, docstatus, company, posting_date, total_debit, total_credit, voucher_type",
	)
	je_lines = _fetch_je_lines(by_type.get("Journal Entry") or [])
	gl_by_voucher = _fetch_gl(list({r["document_number"] for r in rows}))
	party_accounts = _fetch_party_accounts(sorted({r["party"] for r in rows if r["party"]}))

	account_cache = {}

	def acct(code):
		if code not in account_cache:
			account_cache[code] = resolve_account(code, company)
		return account_cache[code]

	for r in rows:
		issues = []
		primary = "VALID"
		dt = r["doctype"]
		doc = r["document_number"]
		old_acc = acct(r["old_account_code"])
		new_acc = acct(r["new_account_code"])
		old_name = old_acc["name"] if old_acc else ""
		new_name = new_acc["name"] if new_acc else ""
		actual_account = ""
		party_db = ""
		docstatus = None
		doc_company = ""
		outstanding = None
		already = False
		je_line_names = []

		if doc_key_counts[(doc, r["party"], r["old_account_code"], r["new_account_code"])] > 1:
			primary = "DUPLICATE_MAPPING"
			issues.append("exact_duplicate_mapping_row")

		if not new_acc:
			primary = "NEW_ACCOUNT_NOT_FOUND"
			issues.append(f"new account {r['new_account_code']} not found")
		elif new_acc.get("disabled"):
			primary = "REQUIRES_MANUAL_REVIEW"
			issues.append("new account disabled")

		if not dt:
			primary = "REQUIRES_MANUAL_REVIEW"
			issues.append("unknown doctype")
		elif dt == "Purchase Invoice":
			src = pi.get(doc)
			if not src:
				primary = "REQUIRES_MANUAL_REVIEW"
				issues.append("Purchase Invoice not found")
			else:
				actual_account = src.credit_to or ""
				party_db = src.supplier or ""
				docstatus = src.docstatus
				doc_company = src.company or ""
				outstanding = src.outstanding_amount
				if src.docstatus == 2:
					primary = "CANCELLED_DOCUMENT"
				elif src.docstatus != 1:
					primary = "REQUIRES_MANUAL_REVIEW"
					issues.append(f"docstatus={src.docstatus}")
				if party_db and r["party"] and party_db != r["party"]:
					primary = "PARTY_MISMATCH"
					issues.append(f"supplier={party_db} vs excel={r['party']}")
				if codes_match(r["new_account_code"], actual_account):
					already = True
				elif not codes_match(r["old_account_code"], actual_account):
					primary = "OLD_ACCOUNT_MISMATCH"
					issues.append(f"credit_to={actual_account}")
		elif dt == "Payment Entry":
			src = pe.get(doc)
			if not src:
				primary = "REQUIRES_MANUAL_REVIEW"
				issues.append("Payment Entry not found")
			else:
				cands = [src.paid_to or "", src.paid_from or ""]
				actual_account = next(
					(c for c in cands if codes_match(r["old_account_code"], c) or codes_match(r["new_account_code"], c)),
					(src.paid_to if src.payment_type == "Pay" else src.paid_from) or "",
				)
				party_db = src.party or ""
				docstatus = src.docstatus
				doc_company = src.company or ""
				if src.docstatus == 2:
					primary = "CANCELLED_DOCUMENT"
				elif src.docstatus != 1:
					primary = "REQUIRES_MANUAL_REVIEW"
					issues.append(f"docstatus={src.docstatus}")
				if party_db and r["party"] and party_db != r["party"]:
					primary = "PARTY_MISMATCH"
				if codes_match(r["new_account_code"], actual_account):
					already = True
				elif not any(codes_match(r["old_account_code"], c) for c in cands):
					primary = "OLD_ACCOUNT_MISMATCH"
					issues.append(f"paid_from={src.paid_from} paid_to={src.paid_to}")
		elif dt == "Journal Entry":
			src = je.get(doc)
			if not src:
				primary = "REQUIRES_MANUAL_REVIEW"
				issues.append("Journal Entry not found")
			else:
				docstatus = src.docstatus
				doc_company = src.company or ""
				lines = je_lines.get(doc) or []
				matched = [
					l
					for l in lines
					if codes_match(r["old_account_code"], l.account)
					and (not r["party"] or l.party == r["party"])
				]
				if not matched:
					matched = [l for l in lines if codes_match(r["new_account_code"], l.account) and (not r["party"] or l.party == r["party"])]
					if matched:
						already = True
						actual_account = matched[0].account
						party_db = matched[0].party or ""
						je_line_names = [l.name for l in matched]
					else:
						primary = "OLD_ACCOUNT_MISMATCH"
						issues.append("no JE Account line for old account+party")
				else:
					actual_account = matched[0].account
					party_db = matched[0].party or party_db
					je_line_names = [l.name for l in matched]
					sd = sum(money(l.debit) for l in matched)
					sc = sum(money(l.credit) for l in matched)
					if (r["debit"] or r["credit"]) and (
						abs(sd - r["debit"]) > Decimal("1") or abs(sc - r["credit"]) > Decimal("1")
					):
						# informational only if lines exist; keep VALID when lines match old account
						issues.append(f"amount_note summed={sd}/{sc} excel={r['debit']}/{r['credit']}")
				if src.docstatus == 2:
					primary = "CANCELLED_DOCUMENT"
				elif src.docstatus != 1:
					primary = "REQUIRES_MANUAL_REVIEW"

		if new_acc and doc_company and new_acc.company != doc_company:
			primary = "COMPANY_MISMATCH"
			issues.append(f"new_account_company={new_acc.company} doc_company={doc_company}")
		if company and doc_company and company != doc_company:
			primary = "COMPANY_MISMATCH"

		active_gl = [g for g in (gl_by_voucher.get(doc) or []) if not g.is_cancelled]
		gl_old = [
			g
			for g in active_gl
			if codes_match(r["old_account_code"], g.account)
			and (not r["party"] or g.party == r["party"] or not g.party)
		]
		gl_new = [
			g
			for g in active_gl
			if codes_match(r["new_account_code"], g.account)
			and (not r["party"] or g.party == r["party"] or not g.party)
		]
		if already and gl_new and not gl_old:
			primary = "ALREADY_MIGRATED"
		elif already and primary == "VALID":
			# source already new but GL may still be old — still needs RAL
			issues.append("source_already_new_account")

		pac = party_accounts.get(r["party"]) or []
		pac_codes = [account_code(p.account) for p in pac]
		needs_party_master = bool(
			r["party"]
			and r["old_account_code"] in pac_codes
			and r["new_account_code"] not in pac_codes
			and new_name
		)
		if needs_party_master:
			key = (r["party"], doc_company or company or "", r["old_account_code"], r["new_account_code"])
			party_master_targets[key] = {
				"supplier": r["party"],
				"company": doc_company or company,
				"old_account_code": r["old_account_code"],
				"new_account_code": r["new_account_code"],
				"old_account": old_name,
				"new_account": new_name,
			}

		if primary == "VALID" and voucher_row_counts[doc] > 1:
			issues.append("multi_row_voucher")

		status_counts[primary] += 1
		fin[primary]["count"] += 1
		fin[primary]["debit"] += r["debit"]
		fin[primary]["credit"] += r["credit"]

		validated_rows.append(
			{
				**{k: (str(v) if isinstance(v, Decimal) else v) for k, v in r.items()},
				"validation_status": primary,
				"identified_issue": "; ".join(issues),
				"actual_account": actual_account,
				"actual_account_code": account_code(actual_account),
				"old_account_name": old_name,
				"new_account_name": new_name,
				"party_db": party_db,
				"docstatus": docstatus,
				"company": doc_company,
				"outstanding": str(outstanding) if outstanding is not None else "",
				"gl_entry_count": len(active_gl),
				"gl_old_count": len(gl_old),
				"gl_new_count": len(gl_new),
				"already_migrated": primary == "ALREADY_MIGRATED",
				"needs_party_master_update": needs_party_master,
				"je_line_names": je_line_names,
				"migratable": primary in ("VALID", "ALREADY_MIGRATED")
				or (primary == "VALID"),
			}
		)

	# Unique vouchers for RAL — migratable only
	migratable = [
		r
		for r in validated_rows
		if r["validation_status"] in ("VALID",) or (
			r["validation_status"] == "ALREADY_MIGRATED" and r.get("gl_old_count", 0) > 0
		)
	]
	# Also include ALREADY_MIGRATED with source new but old GL remaining
	for r in validated_rows:
		if r["validation_status"] == "ALREADY_MIGRATED" and r.get("gl_old_count", 0) > 0:
			if r not in migratable:
				migratable.append(r)

	unique_vouchers = []
	seen = set()
	# dependency-aware order: PI, PE, JE
	order = {"Purchase Invoice": 0, "Payment Entry": 1, "Journal Entry": 2}
	for r in sorted(validated_rows, key=lambda x: (order.get(x["doctype"], 9), x["document_number"], x["excel_row"])):
		if r["validation_status"] not in ("VALID", "ALREADY_MIGRATED"):
			continue
		# skip pure already-migrated with no old GL
		if r["validation_status"] == "ALREADY_MIGRATED" and not r.get("gl_old_count"):
			continue
		key = (r["doctype"], r["document_number"])
		if key in seen:
			continue
		seen.add(key)
		unique_vouchers.append({"voucher_type": r["doctype"], "voucher_no": r["document_number"]})

	batches = [
		unique_vouchers[i : i + MAX_VOUCHERS_PER_RAL]
		for i in range(0, len(unique_vouchers), MAX_VOUCHERS_PER_RAL)
	]

	return {
		"total_rows": len(rows),
		"unique_documents": len({r["document_number"] for r in rows}),
		"unique_vouchers_to_repost": len(unique_vouchers),
		"status_counts": dict(status_counts),
		"financial_by_status": {
			k: {"count": v["count"], "debit": str(v["debit"]), "credit": str(v["credit"])} for k, v in fin.items()
		},
		"doctype_counts": dict(Counter(r["doctype"] for r in rows)),
		"valid_rows": status_counts.get("VALID", 0),
		"invalid_rows": sum(c for s, c in status_counts.items() if s not in ("VALID", "ALREADY_MIGRATED")),
		"already_migrated_rows": status_counts.get("ALREADY_MIGRATED", 0),
		"duplicate_rows": status_counts.get("DUPLICATE_MAPPING", 0),
		"manual_review_rows": status_counts.get("REQUIRES_MANUAL_REVIEW", 0),
		"estimated_ral_batches": len(batches),
		"ral_batches": batches,
		"unique_vouchers": unique_vouchers,
		# Informational only — Supplier Party Account masters are out of migration scope.
		"party_master_updates": list(party_master_targets.values()),
		"party_master_updates_out_of_scope": True,
		"rows": validated_rows,
		"open_purchase_invoices": sum(
			1
			for r in validated_rows
			if r["doctype"] == "Purchase Invoice" and r.get("outstanding") and Decimal(r["outstanding"] or 0) != 0
		),
	}


def _fetch_map(doctype: str, names: list[str], fields: str) -> dict:
	out = {}
	names = list({n for n in names if n})
	for i in range(0, len(names), 500):
		chunk = names[i : i + 500]
		if not chunk:
			continue
		for row in frappe.get_all(doctype, filters={"name": ["in", chunk]}, fields=fields.split(", ")):
			out[row.name] = row
	return out


def _fetch_je_lines(names: list[str]) -> dict[str, list]:
	out = defaultdict(list)
	names = list({n for n in names if n})
	for i in range(0, len(names), 500):
		chunk = names[i : i + 500]
		if not chunk:
			continue
		for row in frappe.get_all(
			"Journal Entry Account",
			filters={"parent": ["in", chunk]},
			fields=["name", "parent", "account", "party_type", "party", "debit", "credit", "idx"],
		):
			out[row.parent].append(row)
	return out


def _fetch_gl(names: list[str]) -> dict[str, list]:
	out = defaultdict(list)
	names = list({n for n in names if n})
	for i in range(0, len(names), 400):
		chunk = names[i : i + 400]
		if not chunk:
			continue
		for row in frappe.get_all(
			"GL Entry",
			filters={"voucher_no": ["in", chunk]},
			fields=["name", "voucher_no", "account", "party", "debit", "credit", "is_cancelled"],
		):
			out[row.voucher_no].append(row)
	return out


def _fetch_party_accounts(parties: list[str]) -> dict[str, list]:
	out = defaultdict(list)
	for i in range(0, len(parties), 500):
		chunk = parties[i : i + 500]
		if not chunk:
			continue
		for row in frappe.get_all(
			"Party Account",
			filters={"parenttype": "Supplier", "parent": ["in", chunk]},
			fields=["name", "parent", "company", "account"],
		):
			out[row.parent].append(row)
	return out
