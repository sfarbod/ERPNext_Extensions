# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Widen ERPNext transactional Title fields from VARCHAR(140) to VARCHAR(300).

Root cause (Frappe / ERPNext core, not custom code):
  ``frappe.db.VARCHAR_LEN`` is 140. Data fields without an explicit ``length``
  become ``varchar(140)``. Frappe enforces the same limit in:
    - frontend ``ControlData`` maxlength
    - backend ``Document._validate_length`` / ``CharacterLengthExceededError``
    - MariaDB column definition

  Journal Entry and Payment Entry use ``title`` as ``title_field``. Payment Entry
  Internal Transfer sets ``title = paid_from + " - " + paid_to``. Account names
  on this site already produce 136-character titles; two Account.name values at
  the 140-character core limit would need 283 characters.

New limit: 300
  - Covers worst-case Payment Entry Internal Transfer (140 + 3 + 140 = 283)
  - Matches the existing ERPNext ``Common Code.title`` length of 300
  - Stays inside Frappe's Data varchar ceiling of 1000
  - Keeps Data fieldtype, naming, and accounting behaviour unchanged

Existing titles are never truncated. Values longer than 300 still raise the
standard Frappe length error.
"""

from __future__ import annotations

from typing import Any

import frappe
from frappe.utils import cint

from erpnext_extensions.approved_decimal_precision import ensure_length_property_setter

CORE_TITLE_LIMIT = 140
TARGET_TITLE_LENGTH = 300

# Transactional / accounting Title fields. Unrelated LMS / Insights / Wiki titles
# keep the core 140-character default.
TITLE_FIELD_TARGETS: tuple[tuple[str, str], ...] = (
	("Journal Entry", "title"),
	("Payment Entry", "title"),
	("Sales Invoice", "title"),
	("Purchase Invoice", "title"),
	("POS Invoice", "title"),
	("Delivery Note", "title"),
	("Purchase Receipt", "title"),
	("Purchase Order", "title"),
	("Sales Order", "title"),
	("Quotation", "title"),
	("Supplier Quotation", "title"),
	("Request for Quotation", "title"),
	("Material Request", "title"),
	("Subcontracting Order", "title"),
	("Subcontracting Receipt", "title"),
	("Subcontracting Inward Order", "title"),
	("Asset Capitalization", "title"),
	("Timesheet", "title"),
)


def read_varchar_length(table: str, column: str) -> int | None:
	row = frappe.db.sql(
		"""
		SELECT CHARACTER_MAXIMUM_LENGTH
		FROM INFORMATION_SCHEMA.COLUMNS
		WHERE TABLE_SCHEMA = DATABASE()
		  AND TABLE_NAME = %s
		  AND COLUMN_NAME = %s
		""",
		(table, column),
		as_dict=True,
	)
	if not row:
		return None
	value = row[0].get("CHARACTER_MAXIMUM_LENGTH")
	return cint(value) if value is not None else None


def ensure_title_property_setters(logger=None) -> list[dict[str, Any]]:
	logger = logger or frappe.logger("erpnext_extensions.title_field_length_v5832")
	results: list[dict[str, Any]] = []
	for doctype, fieldname in TITLE_FIELD_TARGETS:
		if not frappe.db.exists("DocType", doctype):
			results.append({"doctype": doctype, "fieldname": fieldname, "action": "SKIP_MISSING_DOCTYPE"})
			continue
		if not frappe.get_meta(doctype).has_field(fieldname):
			results.append({"doctype": doctype, "fieldname": fieldname, "action": "SKIP_MISSING_FIELD"})
			continue
		action, length = ensure_length_property_setter(
			doctype, fieldname, TARGET_TITLE_LENGTH, logger
		)
		results.append(
			{"doctype": doctype, "fieldname": fieldname, "action": action, "length": length}
		)
	return results


def alter_title_column(doctype: str, fieldname: str, logger=None) -> str:
	logger = logger or frappe.logger("erpnext_extensions.title_field_length_v5832")
	table = f"tab{doctype}"
	if not frappe.db.table_exists(doctype):
		return "SKIP_MISSING_TABLE"
	current = read_varchar_length(table, fieldname)
	if current is None:
		return "SKIP_MISSING_COLUMN"
	if current >= TARGET_TITLE_LENGTH:
		return "SKIP_ALREADY_WIDE"
	frappe.db.sql_ddl(
		f"ALTER TABLE `{table}` MODIFY `{fieldname}` VARCHAR({TARGET_TITLE_LENGTH})"
	)
	logger.info("Widened %s.%s from varchar(%s) to varchar(%s)", table, fieldname, current, TARGET_TITLE_LENGTH)
	return "ALTER_TO_VARCHAR_300"


def ensure_title_columns(logger=None) -> list[dict[str, Any]]:
	logger = logger or frappe.logger("erpnext_extensions.title_field_length_v5832")
	results: list[dict[str, Any]] = []
	for doctype, fieldname in TITLE_FIELD_TARGETS:
		if not frappe.db.exists("DocType", doctype):
			results.append({"doctype": doctype, "fieldname": fieldname, "action": "SKIP_MISSING_DOCTYPE"})
			continue
		action = alter_title_column(doctype, fieldname, logger)
		results.append({"doctype": doctype, "fieldname": fieldname, "action": action})
	return results


def assert_title_schema(doctype: str, fieldname: str = "title") -> None:
	meta_length = cint(frappe.get_meta(doctype).get_field(fieldname).length) or CORE_TITLE_LIMIT
	if meta_length < TARGET_TITLE_LENGTH:
		raise AssertionError(f"{doctype}.{fieldname} meta length is {meta_length}, expected >= {TARGET_TITLE_LENGTH}")
	column_length = read_varchar_length(f"tab{doctype}", fieldname)
	if column_length is None or column_length < TARGET_TITLE_LENGTH:
		raise AssertionError(
			f"tab{doctype}.{fieldname} column length is {column_length}, expected >= {TARGET_TITLE_LENGTH}"
		)


def ensure_title_field_length(*, logger=None) -> dict[str, Any]:
	logger = logger or frappe.logger("erpnext_extensions.title_field_length_v5832")
	meta = ensure_title_property_setters(logger)
	columns = ensure_title_columns(logger)
	for doctype, fieldname in TITLE_FIELD_TARGETS:
		if frappe.db.exists("DocType", doctype) and frappe.get_meta(doctype).has_field(fieldname):
			assert_title_schema(doctype, fieldname)
	return {"metadata": meta, "columns": columns}


def after_migrate() -> None:
	ensure_title_field_length()
