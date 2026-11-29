# Copyright (c) 2026, ERPNext Extensions contributors
"""Narrow Journal Entry override for MFG Cost expense absorption.

ERPNext core rejects ``voucher_type = "Journal Entry"`` when any row uses an
Account with ``account_type = Depreciation`` (see
``Journal Entry.validate_depr_account_and_depr_entry_voucher_type``). That check
is triggered solely by ``account_type``; it does not require an Asset reference.

Cost absorption Journal Entries credit expense accounts (some of which are
typed Depreciation for chart-of-accounts reasons) and debit Labor/Overhead
control accounts. They must not be forced into ``Depreciation Entry`` and must
not touch Asset depreciation schedules.

This mixin exempts only documents that satisfy
:func:`is_mfg_cost_expense_absorption_je`. Ordinary Journal Entries and real
Asset depreciation postings remain subject to core validation.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt

MONTHLY_FG_COST_CALCULATION = "Monthly FG Cost Calculation"
MFG_COST_EXPENSE_POOL = "MFG Cost Expense Pool"
MFGCC_NAME_PREFIX = "MFGCC-"


def _field(obj, key, default=None):
	"""Read a field from a Document, dict, or simple namespace."""
	if isinstance(obj, dict):
		return obj.get(key, default)
	if hasattr(obj, "get"):
		try:
			return obj.get(key, default)
		except TypeError:
			pass
	return getattr(obj, key, default)


def get_absorption_source_name(doc) -> str:
	"""Return the MFGCC source id referenced on the Journal Entry, if any."""
	for field in ("cheque_no", "bill_no"):
		value = (_field(doc, field) or "").strip()
		if value.startswith(MFGCC_NAME_PREFIX):
			return value
	return ""


def _has_asset_reference(doc) -> bool:
	for row in _field(doc, "accounts") or []:
		if (_field(row, "reference_type") or "") == "Asset":
			return True
	return False


def _control_accounts_for_source(source: str) -> set[str]:
	if not source:
		return set()
	# Guard DocType presence correctly: exists(dt) alone is not a DocType check.
	if not frappe.db.exists("DocType", MFG_COST_EXPENSE_POOL):
		return set()
	rows = frappe.get_all(
		MFG_COST_EXPENSE_POOL,
		filters={"monthly_calculation": source},
		pluck="account_control",
		distinct=True,
	)
	return {name for name in rows if name}


def is_mfg_cost_expense_absorption_je(doc) -> bool:
	"""Return True only for approved Costing expense-absorption Journal Entries.

	All of the following must hold:

	1. ``voucher_type`` is exactly ``Journal Entry`` (not Depreciation Entry).
	2. ``cheque_no`` or ``bill_no`` is an existing Monthly FG Cost Calculation
	   whose name starts with ``MFGCC-``.
	3. No Journal Entry Account row references an Asset.
	4. Every distinct ``account_control`` used by that month's expense pools
	   appears as a Debit account on this Journal Entry (Labor/Overhead clear).
	"""
	if (_field(doc, "voucher_type") or "") != "Journal Entry":
		return False

	if _has_asset_reference(doc):
		return False

	source = get_absorption_source_name(doc)
	if not source:
		return False

	if not frappe.db.exists(MONTHLY_FG_COST_CALCULATION, source):
		return False

	controls = _control_accounts_for_source(source)
	if not controls:
		return False

	debit_accounts = {
		_field(row, "account")
		for row in (_field(doc, "accounts") or [])
		if _field(row, "account") and flt(_field(row, "debit")) > 0
	}
	if not controls.issubset(debit_accounts):
		return False

	return True


class JournalEntryCostAbsorption:
	"""``extend_doctype_class`` mixin for Journal Entry."""

	def validate_depr_account_and_depr_entry_voucher_type(self):
		if is_mfg_cost_expense_absorption_je(self):
			# Preserve the Expense root_type guard from core for Depreciation accounts.
			for d in self.get("accounts") or []:
				account_type = d.account_type or (
					frappe.get_cached_value("Account", d.account, "account_type") if d.account else None
				)
				if account_type == "Depreciation":
					if frappe.get_cached_value("Account", d.account, "root_type") != "Expense":
						frappe.throw(_("Account {0} should be of type Expense").format(d.account))
			return

		return super().validate_depr_account_and_depr_entry_voucher_type()
