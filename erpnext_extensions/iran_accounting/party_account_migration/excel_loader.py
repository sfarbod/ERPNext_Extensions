# Copyright (c) 2026, ERPNext Extensions contributors
from __future__ import annotations

import hashlib
import json
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

import frappe


def money(v) -> Decimal:
	if v is None or v == "":
		return Decimal("0")
	return Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def infer_doctype(name: str) -> str | None:
	if not name:
		return None
	if name.startswith("ACC-PINV-"):
		return "Purchase Invoice"
	if name.startswith("ACC-PAY-"):
		return "Payment Entry"
	if name.startswith("ACC-JV-"):
		return "Journal Entry"
	return None


def account_code(name: str | None) -> str:
	if not name:
		return ""
	return str(name).split(" - ")[0].strip()


def codes_match(excel_code: str, account_name: str | None) -> bool:
	if not excel_code or not account_name:
		return False
	if account_name == excel_code:
		return True
	return account_code(account_name) == excel_code or str(account_name).startswith(excel_code + " ")


def _site_path(rel: str) -> Path:
	return Path(frappe.get_site_path(rel))


def load_mapping_rows(
	excel_path: str | None = None,
	mapping_json: list | dict | str | None = None,
) -> tuple[list[dict[str, Any]], str, str]:
	"""Load mapping rows from Excel or JSON. Returns (rows, source_label, content_hash)."""
	if mapping_json is not None:
		if isinstance(mapping_json, str):
			payload = json.loads(mapping_json)
		else:
			payload = mapping_json
		if isinstance(payload, dict) and "rows" in payload:
			payload = payload["rows"]
		rows = []
		for i, r in enumerate(payload, start=1):
			rows.append(_normalize_row(r, i))
		blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
		return rows, "json_payload", hashlib.sha256(blob.encode()).hexdigest()

	from erpnext_extensions.iran_accounting.party_account_migration import DEFAULT_EXCEL_PATH

	rel = excel_path or DEFAULT_EXCEL_PATH
	path = Path(rel)
	if not path.is_absolute():
		path = _site_path(rel)
	if not path.exists():
		# common locations
		for candidate in (
			_site_path("private/changeaccount.xlsx"),
			Path(frappe.get_site_path()) / "private" / "changeaccount.xlsx",
		):
			if candidate.exists():
				path = candidate
				break
	if not path.exists():
		frappe.throw(f"Mapping Excel not found: {rel}")

	import openpyxl

	wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
	ws = wb["ERP"] if "ERP" in wb.sheetnames else wb[wb.sheetnames[0]]
	rows = []
	for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
		if i == 1 or not r or r[0] is None:
			continue
		rows.append(
			_normalize_row(
				{
					"document_number": r[0],
					"new_account_code": r[1],
					"old_account_code": r[2],
					"date_excel": r[3],
					"debit": r[4],
					"credit": r[5],
					"party": r[6],
					"party_name": r[7],
				},
				i,
			)
		)
	wb.close()
	digest = hashlib.sha256(path.read_bytes()).hexdigest()
	return rows, str(path), digest


def _normalize_row(r: dict, excel_row: int) -> dict[str, Any]:
	doc = str(r.get("document_number") or r.get("doc") or "").strip()
	return {
		"excel_row": int(r.get("excel_row") or excel_row),
		"document_number": doc,
		"doctype": infer_doctype(doc) or r.get("doctype"),
		"new_account_code": str(r.get("new_account_code") or r.get("new_code") or r.get("new") or "").strip(),
		"old_account_code": str(r.get("old_account_code") or r.get("old_code") or r.get("old") or "").strip(),
		"date_excel": str(r.get("date_excel") or r.get("date") or ""),
		"debit": money(r.get("debit")),
		"credit": money(r.get("credit")),
		"party": str(r.get("party") or r.get("party_id") or "").strip(),
		"party_name": str(r.get("party_name") or "").strip(),
	}
