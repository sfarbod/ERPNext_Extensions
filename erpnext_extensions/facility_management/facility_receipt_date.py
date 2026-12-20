# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Authoritative Facility receipt date for reporting.

Confirmed receipt date is the actual disbursement/receiving event:

- Non-opening Facilities: posting date of the submitted Facility Receipt
  Journal Entry. ``Facility.receive_date`` is the business input used when
  that Journal Entry is created, but confirmation requires the submitted JE.
- Opening / Migrated Facilities: ``Facility.receive_date``. These Facilities
  were received before ERP go-live and intentionally have no receipt JE.

``creation``, ``modified``, ``contract_date``, activation date, and
``maturity_date`` are not used as a silent substitute when the confirmed
receipt date is missing.
"""

from __future__ import annotations

from typing import Any

import frappe
from frappe.utils import getdate


def _get(fac, key, default=None):
	if hasattr(fac, "get"):
		val = fac.get(key)
		if val is not None:
			return val
	return getattr(fac, key, default)


def receipt_date_in_period(receipt_date, from_date, to_date) -> bool:
	"""Inclusive receipt-date inclusion. Missing receipt date is never treated as received."""
	if not receipt_date:
		return False
	receipt_date = getdate(receipt_date)
	if from_date and receipt_date < getdate(from_date):
		return False
	if to_date and receipt_date > getdate(to_date):
		return False
	return True


def confirmed_receipt_date_from_parts(
	*,
	is_opening_facility: int | bool | None,
	receive_date,
	receipt_journal_entry: str | None,
	je_posting_date=None,
	je_docstatus: int | None = None,
	je_company: str | None = None,
	facility_company: str | None = None,
):
	"""Return the confirmed receipt date or None."""
	je_name = (receipt_journal_entry or "").strip()
	if je_name and int(je_docstatus or 0) == 1 and je_posting_date:
		if facility_company and je_company and je_company != facility_company:
			return None
		return getdate(je_posting_date)

	if int(is_opening_facility or 0) and receive_date:
		return getdate(receive_date)

	return None


def batch_confirmed_receipt_dates(facilities: list[Any]) -> dict[str, Any]:
	"""Map Facility name → confirmed receipt date (or None)."""
	if not facilities:
		return {}

	je_names = []
	seen = set()
	for fac in facilities:
		je_name = (_get(fac, "receipt_journal_entry") or "").strip()
		if je_name and je_name not in seen:
			seen.add(je_name)
			je_names.append(je_name)

	je_map: dict[str, Any] = {}
	if je_names:
		for row in frappe.db.sql(
			"""
			SELECT name, posting_date, docstatus, company
			FROM `tabJournal Entry`
			WHERE name IN %s
			""",
			(tuple(je_names),),
			as_dict=True,
		):
			je_map[row.name] = row

	out: dict[str, Any] = {}
	for fac in facilities:
		name = _get(fac, "name")
		je_name = (_get(fac, "receipt_journal_entry") or "").strip()
		je = je_map.get(je_name) if je_name else None
		out[name] = confirmed_receipt_date_from_parts(
			is_opening_facility=_get(fac, "is_opening_facility"),
			receive_date=_get(fac, "receive_date"),
			receipt_journal_entry=je_name,
			je_posting_date=je.posting_date if je else None,
			je_docstatus=je.docstatus if je else None,
			je_company=je.company if je else None,
			facility_company=_get(fac, "company"),
		)
	return out


def confirmed_receipt_date_for_doc(fac) -> Any:
	"""Confirmed receipt date for a Facility document or dict-like row."""
	name = _get(fac, "name")
	return batch_confirmed_receipt_dates([fac]).get(name)
