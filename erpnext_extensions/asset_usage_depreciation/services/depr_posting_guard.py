# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Idempotent depreciation JE creation guard (Asset + schedule_date identity).

ERPNext ≥16.54 removed ``sch_start_idx`` / ``sch_end_idx`` from
``_make_journal_entry_for_depreciation`` (double-posting fix). This guard
adapts to both the legacy (≤16.53) and current (≥16.54) core signatures via
``inspect`` so supported minors keep working without unconditional overrides.
"""

from __future__ import annotations

import inspect

import frappe
from frappe import _
from frappe.utils import getdate

from erpnext_extensions.asset_usage_depreciation.services.accounting_amounts import to_depr_amount

_PATCHED = False
_core_make_journal_entry_for_depreciation = None
_ORIGINAL_CORE = None  # first captured Core fn; survives test resets
_CORE_USES_SCH_IDX: bool | None = None


def find_submitted_depreciation_jes(
	asset_name: str, schedule_date, company: str | None = None
) -> list[str]:
	"""Return submitted Depreciation Entry names for Asset + schedule_date."""
	schedule_date = getdate(schedule_date)
	sql = """
		select distinct je.name
		from `tabJournal Entry` je
		inner join `tabJournal Entry Account` jea on jea.parent = je.name
		where je.voucher_type = 'Depreciation Entry'
		  and je.docstatus = 1
		  and je.posting_date = %s
		  and jea.reference_type = 'Asset'
		  and jea.reference_name = %s
		  and jea.debit > 0
	"""
	params: list = [schedule_date, asset_name]
	if company:
		sql += " and je.company = %s"
		params.append(company)
	sql += " order by je.creation asc"
	return [r[0] for r in frappe.db.sql(sql, params)]


def link_schedule_row_to_je(schedule_row_name: str, je_name: str) -> None:
	frappe.db.set_value("Depreciation Schedule", schedule_row_name, "journal_entry", je_name)


def resolve_existing_je_for_row(asset_name: str, schedule_row, company: str | None = None) -> str | None:
	"""Return JE to use for this ADS row, or None if a new JE may be created.

	Raises if multiple submitted JEs already exist for the logical period.
	"""
	if schedule_row.journal_entry:
		ds = frappe.db.get_value("Journal Entry", schedule_row.journal_entry, "docstatus")
		if _cint_safe(ds) == 1:
			return schedule_row.journal_entry
		frappe.db.set_value("Depreciation Schedule", schedule_row.name, "journal_entry", None)

	existing = find_submitted_depreciation_jes(asset_name, schedule_row.schedule_date, company)
	if not existing:
		return None
	if len(existing) > 1:
		frappe.throw(
			_(
				"Asset {0} has {1} submitted Depreciation Entries for schedule date {2}: {3}. "
				"Resolve duplicates before posting."
			).format(asset_name, len(existing), schedule_row.schedule_date, ", ".join(existing))
		)
	je_name = existing[0]
	parent = getattr(schedule_row, "parent", None)
	if parent and frappe.db.exists(
		"Depreciation Schedule",
		{"parent": parent, "journal_entry": je_name, "name": ["!=", schedule_row.name]},
	):
		# Another row on this schedule already represents the posted JE.
		# Do not attach the same Journal Entry to a second inconsistent row.
		return je_name
	link_schedule_row_to_je(schedule_row.name, je_name)
	return je_name


def core_uses_sch_idx(core_fn=None) -> bool:
	"""True when Core ``_make_journal_entry_for_depreciation`` still takes sch indices."""
	fn = core_fn or _core_make_journal_entry_for_depreciation
	if fn is None:
		import erpnext.assets.doctype.asset.depreciation as depr_mod

		fn = depr_mod._make_journal_entry_for_depreciation
		if getattr(fn, "_is_depr_posting_guard", False):
			# Already patched; fall back to stored core or assume current (≥16.54)
			fn = _core_make_journal_entry_for_depreciation
			if fn is None:
				return False
	return "sch_start_idx" in inspect.signature(fn).parameters


def _ensure_core_binding() -> None:
	"""Lazy-bind Core fn + signature flag when install() has not run yet."""
	global _core_make_journal_entry_for_depreciation, _CORE_USES_SCH_IDX
	if _core_make_journal_entry_for_depreciation is not None and _CORE_USES_SCH_IDX is not None:
		return
	import erpnext.assets.doctype.asset.depreciation as depr_mod

	current = depr_mod._make_journal_entry_for_depreciation
	if getattr(current, "_is_depr_posting_guard", False):
		return
	_core_make_journal_entry_for_depreciation = current
	_CORE_USES_SCH_IDX = "sch_start_idx" in inspect.signature(current).parameters


def _is_asset_claimed(asset_name: str) -> bool:
	try:
		from erpnext_extensions.asset_usage_depreciation.services.depr_reset_rebuild_campaign import (
			is_asset_claimed_by_active_campaign,
		)

		if is_asset_claimed_by_active_campaign(asset_name):
			frappe.logger("asset_depr_idempotency").info(
				"Skip depreciation posting for Asset %s — claimed by active repair campaign",
				asset_name,
			)
			return True
	except Exception:
		# DocTypes may not be migrated yet; never block posting on import/schema errors
		pass
	return False


def _warn_amount_mismatch(existing: str, depr_schedule, asset) -> None:
	je_debit = frappe.db.sql(
		"""
		select jea.debit
		from `tabJournal Entry Account` jea
		inner join `tabAccount` acc on acc.name = jea.account
		where jea.parent = %s and jea.reference_type = 'Asset'
		  and jea.reference_name = %s and jea.debit > 0 and acc.root_type = 'Expense'
		limit 1
		""",
		(existing, asset.name),
	)
	if not je_debit:
		return
	expected = to_depr_amount(depr_schedule.depreciation_amount)
	actual = to_depr_amount(je_debit[0][0])
	if expected and actual and expected != actual:
		frappe.logger("asset_depr_idempotency").warning(
			"Depreciation JE %s amount %s differs from ADS %s expected %s for Asset %s",
			existing,
			actual,
			depr_schedule.schedule_date,
			expected,
			asset.name,
		)


def _call_core(
	depr_schedule_doc,
	asset,
	date,
	depr_schedule,
	depr_cost_center,
	depr_series,
	credit_account,
	debit_account,
	accounting_dimensions,
	sch_start_idx=None,
	sch_end_idx=None,
):
	_ensure_core_binding()
	if _CORE_USES_SCH_IDX:
		return _core_make_journal_entry_for_depreciation(
			depr_schedule_doc,
			asset,
			date,
			depr_schedule,
			sch_start_idx,
			sch_end_idx,
			depr_cost_center,
			depr_series,
			credit_account,
			debit_account,
			accounting_dimensions,
		)
	return _core_make_journal_entry_for_depreciation(
		depr_schedule_doc,
		asset,
		date,
		depr_schedule,
		depr_cost_center,
		depr_series,
		credit_account,
		debit_account,
		accounting_dimensions,
	)


def _run_idempotent_post(
	depr_schedule_doc,
	asset,
	date,
	depr_schedule,
	depr_cost_center,
	depr_series,
	credit_account,
	debit_account,
	accounting_dimensions,
	sch_start_idx=None,
	sch_end_idx=None,
):
	"""Shared body: skip future / link existing JE / forward to Core."""
	# Future rows are never posted (same as Core ≥16.54; safer than legacy index bypass)
	if getdate(depr_schedule.schedule_date) > getdate(date):
		return

	if _is_asset_claimed(asset.name):
		return

	existing = resolve_existing_je_for_row(asset.name, depr_schedule, asset.company)
	if existing:
		_warn_amount_mismatch(existing, depr_schedule, asset)
		return

	return _call_core(
		depr_schedule_doc,
		asset,
		date,
		depr_schedule,
		depr_cost_center,
		depr_series,
		credit_account,
		debit_account,
		accounting_dimensions,
		sch_start_idx=sch_start_idx,
		sch_end_idx=sch_end_idx,
	)


def _unpack_trailing_args(args, kwargs):
	"""Normalize Core call conventions into named values.

	Current Core (≥16.54): ``cost_center, series, credit, debit, dimensions``
	Legacy Core (≤16.53): ``sch_start_idx, sch_end_idx, cost_center, series, credit, debit, dimensions``
	"""
	_ensure_core_binding()
	uses_sch = bool(_CORE_USES_SCH_IDX)

	sch_start_idx = kwargs.pop("sch_start_idx", None)
	sch_end_idx = kwargs.pop("sch_end_idx", None)
	depr_cost_center = kwargs.pop("depr_cost_center", None)
	depr_series = kwargs.pop("depr_series", None)
	credit_account = kwargs.pop("credit_account", None)
	debit_account = kwargs.pop("debit_account", None)
	accounting_dimensions = kwargs.pop("accounting_dimensions", None)

	if uses_sch:
		if len(args) >= 7:
			(
				sch_start_idx,
				sch_end_idx,
				depr_cost_center,
				depr_series,
				credit_account,
				debit_account,
				accounting_dimensions,
			) = args[:7]
		elif len(args) >= 5:
			(
				depr_cost_center,
				depr_series,
				credit_account,
				debit_account,
				accounting_dimensions,
			) = args[:5]
	else:
		if len(args) >= 5 and len(args) < 7:
			(
				depr_cost_center,
				depr_series,
				credit_account,
				debit_account,
				accounting_dimensions,
			) = args[:5]
		elif len(args) >= 7:
			# Legacy-style positional call against new Core — drop sch indices
			(
				sch_start_idx,
				sch_end_idx,
				depr_cost_center,
				depr_series,
				credit_account,
				debit_account,
				accounting_dimensions,
			) = args[:7]

	return (
		sch_start_idx,
		sch_end_idx,
		depr_cost_center,
		depr_series,
		credit_account,
		debit_account,
		accounting_dimensions if accounting_dimensions is not None else [],
	)


def guarded_make_journal_entry_for_depreciation(
	depr_schedule_doc,
	asset,
	date,
	depr_schedule,
	*args,
	**kwargs,
):
	"""Wrapper matching whichever Core signature is installed at runtime."""
	(
		sch_start_idx,
		sch_end_idx,
		depr_cost_center,
		depr_series,
		credit_account,
		debit_account,
		accounting_dimensions,
	) = _unpack_trailing_args(args, kwargs)

	return _run_idempotent_post(
		depr_schedule_doc,
		asset,
		date,
		depr_schedule,
		depr_cost_center,
		depr_series,
		credit_account,
		debit_account,
		accounting_dimensions,
		sch_start_idx=sch_start_idx,
		sch_end_idx=sch_end_idx,
	)


guarded_make_journal_entry_for_depreciation._is_depr_posting_guard = True  # type: ignore[attr-defined]


def install_depreciation_idempotency_patch() -> None:
	"""Monkey-patch core ``_make_journal_entry_for_depreciation`` (idempotent)."""
	global _PATCHED, _core_make_journal_entry_for_depreciation, _CORE_USES_SCH_IDX, _ORIGINAL_CORE
	import erpnext.assets.doctype.asset.depreciation as depr_mod

	current = getattr(depr_mod, "_make_journal_entry_for_depreciation", None)
	if current is guarded_make_journal_entry_for_depreciation or getattr(
		current, "_is_depr_posting_guard", False
	):
		# Re-bind Core if a test cleared the forward target while leaving the patch.
		if _core_make_journal_entry_for_depreciation is None and _ORIGINAL_CORE is not None:
			_core_make_journal_entry_for_depreciation = _ORIGINAL_CORE
			_CORE_USES_SCH_IDX = "sch_start_idx" in inspect.signature(_ORIGINAL_CORE).parameters
		_PATCHED = True
		return

	# Capture the live Core implementation before replacing it
	_ORIGINAL_CORE = current
	_core_make_journal_entry_for_depreciation = current
	_CORE_USES_SCH_IDX = "sch_start_idx" in inspect.signature(current).parameters
	depr_mod._make_journal_entry_for_depreciation = guarded_make_journal_entry_for_depreciation
	_PATCHED = True


def _cint_safe(value) -> int:
	try:
		return int(value or 0)
	except (TypeError, ValueError):
		return 0
