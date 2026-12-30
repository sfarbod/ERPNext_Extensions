# Copyright (c) 2026, ERPNext Extensions contributors
"""Manufacture / SLE valuation integrity guards (fail-closed, pre-persist).

Negative incoming Manufacture valuation is not a rounding residual. These
assertions must run before Stock Entry row or SLE persistence. Do not repair
invalid signs with abs() or clamp-to-zero.
"""

from __future__ import annotations

from typing import Any

import frappe
from frappe import _
from frappe.utils import flt

from erpnext_extensions.iran_accounting.domain.currency import (
	get_company_currency,
	get_currency_precision,
	is_irr_company,
	round_currency,
)
from erpnext_extensions.iran_accounting.domain.riv_lookup_cache import riv_read_cache


class ValuationIntegrityError(frappe.ValidationError):
	"""Invalid stock valuation blocked before persistence (not rounding)."""


def _entry_get(obj, field, default=None):
	if obj is None:
		return default
	if hasattr(obj, "get"):
		value = obj.get(field)
		return default if value is None else value
	return getattr(obj, field, default)


def _quantum(company: str | None) -> float:
	currency = get_company_currency(company) if company else "IRR"
	precision = get_currency_precision(currency)
	return 1.0 if precision == 0 else (1.0 / (10**precision))


def _current_riv_name() -> str | None:
	try:
		if not frappe.flags.get("through_repost_item_valuation"):
			return None
	except Exception:
		return None
	try:
		return frappe.db.get_value(
			"Repost Item Valuation",
			{"status": "In Progress"},
			"name",
			order_by="modified desc",
		)
	except Exception:
		return None


def format_valuation_integrity_message(payload: dict[str, Any]) -> str:
	"""Human-readable diagnostic; payload keys omitted when unset."""
	invariant = payload.get("invariant") or "unknown"
	lines = [
		_("Stock valuation integrity ({0}).").format(invariant),
		_("This is not a rounding residual."),
		_("Invalid valuation was blocked before persistence."),
	]
	order = (
		"invariant",
		"riv_name",
		"voucher_type",
		"voucher_no",
		"voucher_detail_no",
		"row_idx",
		"item_code",
		"warehouse",
		"purpose",
		"secondary_item_type",
		"valuation_type",
		"is_finished_item",
		"actual_qty",
		"transfer_qty",
		"qty_after_transaction",
		"incoming_rate",
		"outgoing_rate",
		"valuation_rate",
		"basic_rate",
		"amount",
		"basic_amount",
		"additional_cost",
		"landed_cost_voucher_amount",
		"stock_value_difference",
		"stock_value",
		"outgoing_pool",
		"other_incoming",
		"fg_amount",
		"issued_scrap_rate",
		"warehouse_scrap_rate",
		"detail",
	)
	for key in order:
		if key == "invariant":
			continue
		value = payload.get(key)
		if value in (None, ""):
			continue
		lines.append(f"{key}={value}")
	return "\n".join(lines)


def throw_valuation_integrity(
	invariant: str,
	*,
	detail: str | None = None,
	sle=None,
	row=None,
	doc=None,
	**extra: Any,
) -> None:
	payload: dict[str, Any] = {"invariant": invariant}
	if sle is not None:
		payload.update(
			{
				"voucher_type": _entry_get(sle, "voucher_type"),
				"voucher_no": _entry_get(sle, "voucher_no"),
				"voucher_detail_no": _entry_get(sle, "voucher_detail_no"),
				"item_code": _entry_get(sle, "item_code"),
				"warehouse": _entry_get(sle, "warehouse"),
				"actual_qty": _entry_get(sle, "actual_qty"),
				"qty_after_transaction": _entry_get(sle, "qty_after_transaction"),
				"incoming_rate": _entry_get(sle, "incoming_rate"),
				"outgoing_rate": _entry_get(sle, "outgoing_rate"),
				"valuation_rate": _entry_get(sle, "valuation_rate"),
				"stock_value_difference": _entry_get(sle, "stock_value_difference"),
				"stock_value": _entry_get(sle, "stock_value"),
			}
		)
	if doc is not None:
		payload.setdefault("voucher_type", _entry_get(doc, "doctype"))
		payload.setdefault("voucher_no", _entry_get(doc, "name"))
		payload.setdefault("purpose", _entry_get(doc, "purpose"))
	if row is not None:
		payload.setdefault("voucher_detail_no", _entry_get(row, "name"))
		payload.setdefault("row_idx", _entry_get(row, "idx"))
		payload.setdefault("item_code", _entry_get(row, "item_code"))
		payload.setdefault("warehouse", _entry_get(row, "t_warehouse") or _entry_get(row, "s_warehouse"))
		payload.setdefault("transfer_qty", _entry_get(row, "transfer_qty") or _entry_get(row, "qty"))
		payload.setdefault("incoming_rate", _entry_get(row, "valuation_rate"))
		payload.setdefault("valuation_rate", _entry_get(row, "valuation_rate"))
		payload.setdefault("basic_rate", _entry_get(row, "basic_rate"))
		payload.setdefault("amount", _entry_get(row, "amount"))
		payload.setdefault("basic_amount", _entry_get(row, "basic_amount"))
		payload.setdefault("additional_cost", _entry_get(row, "additional_cost"))
		payload.setdefault("landed_cost_voucher_amount", _entry_get(row, "landed_cost_voucher_amount"))
		payload.setdefault(
			"secondary_item_type", _entry_get(row, "secondary_item_type") or _entry_get(row, "type")
		)
		payload.setdefault("valuation_type", _entry_get(row, "valuation_type"))
		payload.setdefault("is_finished_item", _entry_get(row, "is_finished_item"))
		payload.setdefault("purpose", payload.get("purpose") or (doc and _entry_get(doc, "purpose")))
	payload["riv_name"] = extra.pop("riv_name", None) or _current_riv_name()
	if detail:
		payload["detail"] = detail
	payload.update({k: v for k, v in extra.items() if v is not None})
	frappe.throw(
		format_valuation_integrity_message(payload),
		exc=ValuationIntegrityError,
		title=_("Stock valuation integrity"),
	)


def assert_non_negative_magnitude(magnitude: float, actual_qty: float, **context) -> None:
	"""row.amount is a non-negative magnitude. Never abs()-repair a negative."""
	if flt(magnitude) < 0:
		throw_valuation_integrity(
			"I2",
			detail="row.amount / movement magnitude is negative",
			actual_qty=actual_qty,
			amount=magnitude,
			**context,
		)


def assert_incoming_rate_not_negative(sle, **context) -> None:
	"""I1: incoming qty > 0 must not carry a negative incoming_rate."""
	actual_qty = flt(_entry_get(sle, "actual_qty"))
	incoming_rate = flt(_entry_get(sle, "incoming_rate"))
	if actual_qty > 0 and incoming_rate < 0:
		throw_valuation_integrity(
			"I1",
			detail="incoming_rate is negative on an incoming movement",
			sle=sle,
			**context,
		)


def assert_svd_direction(sle, **context) -> None:
	"""I3: SVD sign follows qty, never a possibly-negative valuation rate."""
	actual_qty = flt(_entry_get(sle, "actual_qty"))
	svd = flt(_entry_get(sle, "stock_value_difference"))
	if actual_qty == 0 or svd == 0:
		return
	company = _entry_get(sle, "company") or context.get("company")
	if abs(svd) <= _quantum(company):
		return
	if actual_qty > 0 and svd < 0:
		throw_valuation_integrity(
			"I3",
			detail="incoming qty has negative stock_value_difference",
			sle=sle,
			**context,
		)
	if actual_qty < 0 and svd > 0:
		throw_valuation_integrity(
			"I3",
			detail="outgoing qty has positive stock_value_difference",
			sle=sle,
			**context,
		)


_RUNNING_BALANCE_PROCESSED_ATTR = "_iran_running_balance_processed"


def mark_sle_running_balance_processed(sle) -> None:
	"""Record that vanilla ``process_sle`` copied the warehouse running balance onto this SLE."""
	if sle is None:
		return
	if isinstance(sle, dict):
		sle[_RUNNING_BALANCE_PROCESSED_ATTR] = True
		return
	try:
		setattr(sle, _RUNNING_BALANCE_PROCESSED_ATTR, True)
	except Exception:
		if hasattr(sle, "__dict__"):
			sle.__dict__[_RUNNING_BALANCE_PROCESSED_ATTR] = True


def sle_running_balance_is_processed(sle) -> bool:
	if sle is None:
		return False
	if _entry_get(sle, _RUNNING_BALANCE_PROCESSED_ATTR):
		return True
	return bool(getattr(sle, _RUNNING_BALANCE_PROCESSED_ATTR, False))


def vanilla_process_sle_assigned_running_balance(engine, sle) -> bool:
	"""True after ERPNext ``process_sle`` stores this SLE as the warehouse running state.

	Vanilla success copies ``wh_data`` onto the SLE (qty_after, stock_value, SVD) then
	does ``prev_sle_dict[(item, warehouse)] = sle``. Early negative-stock return mutates
	``wh_data`` qty and returns without that assignment, leaving insert-default
	``qty_after_transaction = 0`` on the in-memory object.
	"""
	if engine is None or sle is None:
		return False
	item_code = _entry_get(sle, "item_code")
	warehouse = _entry_get(sle, "warehouse")
	if not item_code or not warehouse:
		return False
	prev = getattr(engine, "prev_sle_dict", None) or {}
	return prev.get((item_code, warehouse)) is sle


def mark_sle_running_balance_processed_after_vanilla(engine, sle) -> None:
	if vanilla_process_sle_assigned_running_balance(engine, sle):
		mark_sle_running_balance_processed(sle)


def previous_running_qty(sle) -> float:
	"""Warehouse qty immediately before this SLE's ``actual_qty`` was applied.

	``prev_qty = qty_after_transaction - actual_qty``. Meaningful only on a final
	processed running-balance SLE. Insert-default ``qty_after_transaction = 0`` is
	not a finished warehouse qty.
	"""
	return flt(_entry_get(sle, "qty_after_transaction")) - flt(_entry_get(sle, "actual_qty"))


def _is_incoming_movement_value_on_uncomputed_qty(sle, company: str | None) -> bool:
	"""Supporting evidence for the Iran-sync insert/transient incoming shape.

	``sync_irr_sle_from_stock_entry_row`` can write ``stock_value = movement`` and
	``stock_value_difference = movement`` while ``qty_after_transaction`` is still the
	insert default 0. That is movement value, not leftover warehouse value after qty
	became zero.

	Do not treat ``stock_value == stock_value_difference`` as a global I4 exemption.
	"""
	if flt(_entry_get(sle, "actual_qty")) <= 0:
		return False
	quantum = _quantum(company)
	stock_value = flt(_entry_get(sle, "stock_value"))
	svd = flt(_entry_get(sle, "stock_value_difference"))
	return abs(stock_value - svd) <= quantum


def is_final_zero_qty_consume_state(sle, **context) -> bool:
	"""Positive stock was consumed to a processed running qty of zero."""
	if _entry_get(sle, "voucher_type") == "Stock Reconciliation":
		return False
	method = _entry_get(sle, "valuation_method")
	if method and method != "Moving Average":
		return False
	qty_after_raw = _entry_get(sle, "qty_after_transaction")
	if qty_after_raw in (None, ""):
		return False
	if flt(qty_after_raw) != 0:
		return False
	if not sle_running_balance_is_processed(sle) and not context.get("running_balance_processed"):
		return False
	company = _entry_get(sle, "company") or context.get("company")
	if _is_incoming_movement_value_on_uncomputed_qty(sle, company):
		return False
	return previous_running_qty(sle) > 0


def should_assert_zero_qty_stock_value(sle, **context) -> bool:
	"""I4 leftover-value rule applies only to a final processed consume-to-zero SLE."""
	if not is_final_zero_qty_consume_state(sle, **context):
		return False
	company = _entry_get(sle, "company") or context.get("company")
	return abs(flt(_entry_get(sle, "stock_value"))) > _quantum(company)


def assert_zero_qty_stock_value(sle, **context) -> None:
	"""I4: final MA qty_after==0 must not keep material leftover value.

	Do not interpret insert-default ``qty_after_transaction = 0`` as a finished
	warehouse balance. Iran sync can store the movement in ``stock_value`` before
	vanilla ``process_sle`` copies running qty from ``wh_data``. That incoming
	transient state (actual_qty > 0, qty_after still 0, stock_value == SVD) is not
	leftover value after quantity became zero, and must not be clamped to 0.
	"""
	if not should_assert_zero_qty_stock_value(sle, **context):
		return
	throw_valuation_integrity(
		"I4",
		detail="qty_after_transaction is 0 but stock_value leftover exceeds ±1 IRR quantum",
		sle=sle,
		**context,
	)


def _align_engine_empty_warehouse_stock_value(cleared: float = 0.0) -> None:
	"""Keep RIV/submit engine warehouse state empty when qty is empty."""
	engine = getattr(frappe.local, "iran_riv_update_entries_after", None)
	wh = getattr(engine, "wh_data", None) if engine is not None else None
	if wh is not None and flt(getattr(wh, "qty_after_transaction", None)) == 0:
		wh.stock_value = cleared


# TODO(HISTORICAL-REBUILD-STRICT-GUARD):
# Empty-warehouse stock_value=0 (this function) and I3/I4 assertions stay
# permanent. The *transitional* tolerance of historical residuals lives in
# ``historical_valuation_residual.ACTIVE_HISTORICAL_VALUATION_GUARD``.
# After Historical Rebuild Campaign verification, flip that policy to
# STRICT_AFTER_HISTORICAL_REBUILD so unexpected residuals fail before
# persistence instead of being absorbed / SA-posted. Do not disable I3/I4.


def enforce_zero_qty_terminal_stock_value(sle) -> bool:
	"""Core empty-warehouse contract: final consume-to-zero ⇒ ``stock_value == 0``.

	Iran ``sync_irr_sle_from_stock_entry_row`` may rebuild
	``stock_value = previous + SED.movement``. When previous already carried a
	historical residual, that rewrite leaves qty_after=0 with nonzero
	``stock_value`` (I4). Clearing ``stock_value`` restores the Core invariant
	without rewriting ``stock_value_difference`` (SED / transfer-pair
	conservation stays intact).

	Returns True when ``stock_value`` was cleared. No-op on unprocessed /
	incoming-transient SLEs (see :func:`is_final_zero_qty_consume_state`).
	Also keeps engine ``wh_data.stock_value`` at 0 when qty is empty so the
	next SLE in the same ``process_sle`` chain cannot inherit a ghost layer.
	"""
	if sle is None:
		return False
	if not is_final_zero_qty_consume_state(sle):
		return False
	# Fast path: already empty — avoid Company currency lookup in unit tests.
	if abs(flt(_entry_get(sle, "stock_value"))) <= 1e-9:
		_align_engine_empty_warehouse_stock_value(0.0)
		return False
	company = _entry_get(sle, "company")
	quantum = _quantum(company)
	if abs(flt(_entry_get(sle, "stock_value"))) <= quantum:
		_align_engine_empty_warehouse_stock_value(0.0)
		return False
	ccy = get_company_currency(company) if company else "IRR"
	cleared = float(round_currency(0, ccy))
	if isinstance(sle, dict):
		sle["stock_value"] = cleared
	else:
		sle.stock_value = cleared
	_align_engine_empty_warehouse_stock_value(cleared)
	return True


def restore_vanilla_zero_qty_terminal_stock_value(sle, vanilla_stock_value, vanilla_qty_after) -> None:
	"""Keep vanilla's empty-warehouse value after Iran Stock Entry sync.

	ERPNext ``process_sle`` (stock_ledger.py) sets ``stock_value = 0`` whenever
	``qty_after_transaction`` is 0. ``sync_irr_sle_from_stock_entry_row`` then
	rebuilds ``stock_value = previous + row.amount``. If the previous warehouse
	value already differed from qty×rate (historical residual), that rewrite
	leaves a terminal leftover (MAT-STE-2026-25734: −534) and I4 fires.

	Restore ``stock_value = 0`` only when vanilla already emptied the warehouse.
	Do not touch ``stock_value_difference`` (row movement / transfer conservation).
	Do not restore when vanilla itself left material leftover — I4 must still fire.
	Do not apply on unprocessed / incoming-transient SLEs.

	Primary prevention now lives in :func:`enforce_zero_qty_terminal_stock_value`
	(called from Iran sync). This restore remains the monkey-patch belt that
	only undoes Iran reintroduction after a clean vanilla empty-warehouse.
	"""
	if sle is None:
		return
	if flt(vanilla_qty_after) != 0:
		return
	company = _entry_get(sle, "company")
	quantum = _quantum(company)
	if abs(flt(vanilla_stock_value)) > quantum:
		return
	enforce_zero_qty_terminal_stock_value(sle)


def _incoming_se_row(row) -> bool:
	return bool(_entry_get(row, "t_warehouse")) and not _entry_get(row, "s_warehouse")


def _row_qty(row) -> float:
	value = _entry_get(row, "transfer_qty")
	if value in (None, ""):
		value = _entry_get(row, "qty")
	return flt(value)


def assert_manufacture_repack_incoming_amounts(doc) -> None:
	"""I2: Manufacture/Repack incoming row.amount must not be negative."""
	purpose = _entry_get(doc, "purpose")
	if purpose not in ("Manufacture", "Repack"):
		return
	for row in doc.get("items") or []:
		if not _incoming_se_row(row):
			continue
		if _row_qty(row) <= 0:
			continue
		amount = flt(_entry_get(row, "amount"))
		if amount < 0:
			throw_valuation_integrity(
				"I2",
				detail="incoming Manufacture/Repack row.amount is negative",
				doc=doc,
				row=row,
			)


def assert_manufacture_value_pool(doc) -> None:
	"""I5: single-FG Manufacture secondary incoming must not force FG negative."""
	if _entry_get(doc, "doctype") != "Stock Entry":
		return
	if _entry_get(doc, "purpose") != "Manufacture":
		return
	rows = doc.get("items") or []
	fg_rows = [row for row in rows if row.get("is_finished_item") and row.get("t_warehouse")]
	if len(fg_rows) != 1:
		return
	fg = fg_rows[0]
	fg_amount = flt(fg.get("amount"))
	company = _entry_get(doc, "company")
	quantum = _quantum(company)
	outgoing = sum(flt(row.get("amount")) for row in rows if row.get("s_warehouse"))
	other_incoming = sum(flt(row.get("amount")) for row in rows if _incoming_se_row(row) and row is not fg)
	incoming_capitalized = sum(
		flt(row.get("additional_cost")) + flt(row.get("landed_cost_voucher_amount"))
		for row in rows
		if row.get("t_warehouse")
	)
	available = outgoing + incoming_capitalized
	if fg_amount < 0 or other_incoming > available + quantum:
		issued = None
		warehouse_rate = None
		for row in rows:
			if not _incoming_se_row(row) or row is fg:
				continue
			warehouse_rate = flt(row.get("valuation_rate"))
			break
		throw_valuation_integrity(
			"I5",
			detail="secondary incoming value exceeds the manufacturing pool (FG would be negative)",
			doc=doc,
			row=fg,
			outgoing_pool=outgoing,
			other_incoming=other_incoming,
			fg_amount=fg_amount,
			warehouse_scrap_rate=warehouse_rate,
			issued_scrap_rate=issued,
		)


def assert_stock_entry_valuation_integrity(doc, engine=None) -> bool:
	"""SE-level I2 + I5. Transfer/MTfM skip Manufacture pool rules.

	During Item-scoped RIV, integrity failures on Stock Entries that do not
	contain any declared target item are logged and non-blocking (soft-skip).

	Returns:
	  True  — asserts passed; caller may persist SE economics.
	  False — out-of-scope soft anomaly; caller must NOT persist poisoned SE rows.
	Raises ValuationIntegrityError when the failure is in blocking RIV scope.
	"""
	if not doc or _entry_get(doc, "doctype") != "Stock Entry":
		return True
	company = _entry_get(doc, "company")
	if not company or not is_irr_company(company):
		return True

	def _run():
		assert_manufacture_repack_incoming_amounts(doc)
		assert_manufacture_value_pool(doc)

	if engine is None:
		engine = getattr(frappe.local, "iran_riv_update_entries_after", None)

	if engine is None:
		_run()
		return True

	from erpnext_extensions.iran_accounting.domain.riv_valuation_scope import (
		run_integrity_assert_in_riv_scope,
	)

	return bool(run_integrity_assert_in_riv_scope(engine, sle=None, assert_fn=_run, doc=doc))


def assert_sle_valuation_integrity_before_vanilla(engine, sle) -> bool:
	"""L2: knowable invalid state must not enter vanilla process_sle.

	Returns True when vanilla may proceed. Returns False for out-of-scope soft
	anomalies (caller must skip process_sle to preserve historical SLE).
	Raises ValuationIntegrityError for in-scope poison.
	"""
	if not sle:
		return True
	company = getattr(engine, "company", None) or _entry_get(sle, "company")
	if company and not is_irr_company(company):
		return True

	def _run():
		assert_incoming_rate_not_negative(sle)
		if _entry_get(sle, "voucher_type") != "Stock Entry":
			return
		detail_no = _entry_get(sle, "voucher_detail_no")
		if not detail_no:
			return
		row = frappe.db.get_value(
			"Stock Entry Detail",
			detail_no,
			[
				"name",
				"idx",
				"item_code",
				"qty",
				"transfer_qty",
				"amount",
				"basic_amount",
				"basic_rate",
				"valuation_rate",
				"additional_cost",
				"landed_cost_voucher_amount",
				"t_warehouse",
				"s_warehouse",
				"is_finished_item",
				"secondary_item_type",
				"valuation_type",
				"parent",
			],
			as_dict=True,
		)
		if not row:
			return
		purpose = frappe.db.get_value("Stock Entry", row.parent, "purpose", **riv_read_cache())
		if purpose in ("Manufacture", "Repack") and _incoming_se_row(row) and _row_qty(row) > 0:
			if flt(row.amount) < 0:
				throw_valuation_integrity(
					"I2",
					detail="incoming Stock Entry row.amount is negative before SLE write",
					sle=sle,
					row=row,
					purpose=purpose,
				)
			if flt(row.valuation_rate) < 0 and flt(_entry_get(sle, "actual_qty")) > 0:
				throw_valuation_integrity(
					"I1",
					detail="incoming Stock Entry valuation_rate is negative before SLE write",
					sle=sle,
					row=row,
					purpose=purpose,
				)

	from erpnext_extensions.iran_accounting.domain.riv_valuation_scope import (
		run_integrity_assert_in_riv_scope,
	)

	return run_integrity_assert_in_riv_scope(engine, sle, _run)


def assert_sle_valuation_integrity_after_sync(sle, engine=None) -> bool:
	"""L3: after Iran SLE sync, before persist_processed_sle.

	Returns True when persist may proceed. Returns False for out-of-scope soft
	anomalies (caller must restore pre-vanilla ledger state — do not persist
	newly computed negative rates on unrelated items).
	"""
	if not sle:
		return True
	company = _entry_get(sle, "company")
	if not company or not is_irr_company(company):
		return True

	def _run():
		assert_incoming_rate_not_negative(sle)
		assert_svd_direction(sle)
		assert_zero_qty_stock_value(sle)

	if engine is None:
		engine = getattr(frappe.local, "iran_riv_update_entries_after", None)

	if engine is None:
		_run()
		return True

	from erpnext_extensions.iran_accounting.domain.riv_valuation_scope import (
		run_integrity_assert_in_riv_scope,
	)

	return run_integrity_assert_in_riv_scope(engine, sle, _run)


def apply_irr_stock_entry_contract_after_calculate(doc) -> None:
	"""Canonical post-calculate Iran contract for IRR Stock Entries (submit + RIV).

	Order:
	  Core calculate → exploded-scrap correction → rate-first align →
	  Iran Manufacture contract (last writer of a legitimate FG pool) →
	  TYPE C / capitalization residual polish →
	  SAME_ITEM_MULTI_FG last-writer re-assert →
	  closed-plan polish → SLE/GL.

	Rate-first must not run after the Manufacture contract. Recomposing
	``basic_amount = qty × integer basic_rate`` drops an indivisible FG pool
	(25333: 157725 → 157720) and the in-submit repost then posts that
	truncated amount to the SLE while Stock Adjustment absorbs the difference.

	Closed-plan ownership stamps are in-memory only and do not survive
	``get_lazy_doc`` reload during RIV. A final SAME_ITEM_MULTI_FG re-assert
	after the contract prevents Core double-pool economics from being
	persisted when an earlier apply was skipped or stamps were lost.
	STAGE_CO / Product Reject / By-Product paths stay eligibility gated.
	"""
	from erpnext_extensions.iran_accounting.domain.qty_rate_amount import (
		align_stock_entry_item_amounts,
	)
	from erpnext_extensions.iran_accounting.manufacture_output_contract import (
		apply_same_item_multi_fg,
		detect_same_item_multi_fg_eligibility,
		is_allocation_closed,
		polish_closed_plan_after_align,
	)
	from erpnext_extensions.iran_accounting.manufacture_rounding import (
		align_manufacture_finished_good_residual,
		correct_exploded_same_item_scrap_for_riv,
	)
	from erpnext_extensions.iran_accounting.scrap_costing import (
		apply_iran_manufacture_output_contract,
	)

	if not doc or not is_irr_company(doc.company):
		return
	if doc.purpose == "Manufacture":
		# Warehouse-MA scrap from calculate_rate_and_amount can explode
		# same-item scrap before the contract reprices it at the issued rate.
		correct_exploded_same_item_scrap_for_riv(doc)
	# Rate-first first. The Manufacture contract below is the last writer of
	# a legitimate single-FG component-scrap pool. Do not align again after it.
	align_stock_entry_item_amounts(doc)
	apply_iran_manufacture_output_contract(doc)
	if doc.purpose == "Manufacture":
		align_manufacture_finished_good_residual(doc)
	# Last writer: Multi-FG must win after aligners on submit and RIV recalculate.
	if doc.purpose == "Manufacture":
		eligible, _reason = detect_same_item_multi_fg_eligibility(doc)
		if eligible:
			apply_same_item_multi_fg(doc)
	if is_allocation_closed(doc):
		polish_closed_plan_after_align(doc)
	if hasattr(doc, "set_total_incoming_outgoing_value"):
		doc.set_total_incoming_outgoing_value()
	engine = getattr(frappe.local, "iran_riv_update_entries_after", None)
	assert_stock_entry_valuation_integrity(doc, engine=engine)


def restore_transfer_rows_from_outgoing_sle(doc) -> None:
	"""Keep IRR transfer rows equal to the stock that actually left the source.

	Repost recalculates ``basic_amount`` as quantity times the integer rate.
	A moving-average value that does not divide evenly is then one rial away
	from the outgoing Stock Ledger Entry, and the header totals follow that
	product. The outgoing ledger is already updated when this runs; the
	incoming ledger is not, so the row is rebuilt from the outgoing value
	plus the additional cost allocated on the restored basic amounts.
	"""
	from erpnext_extensions.iran_accounting.domain.currency import (
		integer_valuation_rate_from_amount,
	)
	from erpnext_extensions.iran_accounting.domain.qty_rate_amount import (
		compose_stock_entry_row_amount,
	)
	from erpnext_extensions.iran_accounting.zero_value_transfer import (
		ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES,
	)

	if not doc or doc.purpose not in ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES:
		return
	if not is_irr_company(doc.company):
		return

	currency = get_company_currency(doc.company)
	restored = False
	for row in doc.get("items") or []:
		if not (row.get("s_warehouse") and row.get("t_warehouse") and row.get("name")):
			continue
		outgoing = frappe.db.get_value(
			"Stock Ledger Entry",
			{
				"voucher_type": doc.doctype,
				"voucher_no": doc.name,
				"voucher_detail_no": row.name,
				"warehouse": row.s_warehouse,
				"is_cancelled": 0,
				"actual_qty": ("<", 0),
			},
			"stock_value_difference",
		)
		if outgoing is None:
			continue
		row.basic_amount = abs(flt(outgoing))
		restored = True
	if not restored:
		return

	doc.distribute_additional_costs()
	for row in doc.get("items") or []:
		if not (row.get("s_warehouse") and row.get("t_warehouse")):
			continue
		if row.get("additional_cost") not in (None, ""):
			row.additional_cost = round_currency(row.additional_cost, currency)
		if row.get("landed_cost_voucher_amount") not in (None, ""):
			row.landed_cost_voucher_amount = round_currency(row.landed_cost_voucher_amount, currency)
		row.amount = compose_stock_entry_row_amount(row, currency)
		qty = flt(row.get("transfer_qty") if row.get("transfer_qty") not in (None, "") else row.get("qty"))
		if qty and flt(row.amount):
			row.valuation_rate = integer_valuation_rate_from_amount(row.amount, qty, currency)
	if hasattr(doc, "set_total_incoming_outgoing_value"):
		doc.set_total_incoming_outgoing_value()


def persist_stock_entry_after_recalculate(stock_entry, voucher_detail_no) -> None:
	"""Preserve ERPNext 16.34.2 recalculate persist rules after Iran contract."""
	stock_entry.db_update()
	update_additional_cost_rows = bool(stock_entry.get("additional_costs"))
	from erpnext_extensions.iran_accounting.zero_value_transfer import (
		ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES,
	)

	transfer = stock_entry.purpose in ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES
	for row in stock_entry.items:
		if (
			row.name == voucher_detail_no
			or (not row.s_warehouse and row.t_warehouse)
			or stock_entry.purpose in ["Manufacture", "Repack"]
			or (update_additional_cost_rows and row.t_warehouse)
			or (transfer and row.s_warehouse and row.t_warehouse)
		):
			row.db_update()


def is_iran_riv_recalculate_wrapper_active() -> bool:
	"""True when stock_ledger.update_entries_after recalculate is Iran-wrapped."""
	try:
		from erpnext.stock import stock_ledger as sl

		fn = sl.update_entries_after.recalculate_amounts_in_stock_entry
		return bool(getattr(fn, "_iran_riv_recalculate_wrapper", False))
	except Exception:
		return False


def ensure_iran_riv_recalculate_wrapper_active(*, bootstrap: bool = True) -> None:
	"""Fail closed: IRR Manufacture RIV must not run on Core-only recalculate.

	``before_request`` / ``before_job`` normally install the wrapper via
	``integration.bootstrap.apply``. Ad-hoc ``bench execute``, console, and
	direct ``from erpnext... import execute_reposting_entry`` callers can skip
	those hooks. After optional bootstrap, refuse to continue if the wrapper
	is still absent — silent Core Multi-FG double-pool is not allowed.
	"""
	if bootstrap:
		from erpnext_extensions.iran_accounting.integration.bootstrap import (
			apply as bootstrap_apply,
		)

		bootstrap_apply()
	if is_iran_riv_recalculate_wrapper_active():
		return
	frappe.throw(
		frappe._(
			"IRAN_RIV_WRAPPER_INACTIVE: Iran recalculate_amounts_in_stock_entry "
			"wrapper is not installed. Refusing Manufacture / Stock Entry RIV "
			"recalculation to prevent Core-only Multi-FG double-pool corruption. "
			"Call erpnext_extensions.iran_accounting.integration.bootstrap.apply "
			"or run via RQ before_job / before_request."
		),
		title=frappe._("Iran RIV Wrapper Required"),
	)


def is_iran_riv_gl_handlers_active() -> bool:
	"""True when Iran Stock Adjustment GL balance handlers are bound.

	Without these, Core Stock Entry allowance 0.5 throws on a legitimate
	one-quantum IRR residual (MAT-STE-2026-42067 Difference is -1.0).
	"""
	try:
		import erpnext.accounts.general_ledger as gl
		from erpnext.controllers.stock_controller import StockController

		dcd = gl.process_debit_credit_difference
		mge = StockController.make_gl_entries
		dcd_mod = getattr(dcd, "__module__", "") or ""
		mge_mod = getattr(mge, "__module__", "") or ""
		return (
			"erpnext_extensions.iran_accounting" in dcd_mod or bool(getattr(gl, "_iran_patched", None))
		) and (
			"erpnext_extensions.iran_accounting" in mge_mod
			or bool(getattr(StockController, "_iran_original_make_gl_entries", None))
		)
	except Exception:
		return False


def ensure_iran_riv_gl_handlers_active(*, bootstrap: bool = True) -> None:
	"""Fail closed: RIV must not remake GL on vanilla debit/credit allowance."""
	if bootstrap:
		from erpnext_extensions.iran_accounting.integration.bootstrap import (
			apply as bootstrap_apply,
		)

		bootstrap_apply()
	if is_iran_riv_gl_handlers_active():
		return
	frappe.throw(
		frappe._(
			"IRAN_RIV_GL_HANDLERS_INACTIVE: Iran process_debit_credit_difference / "
			"StockController.make_gl_entries are not installed. Refusing RIV GL "
			"remake — Core Stock Entry allowance 0.5 cannot absorb a 1 IRR "
			"stock-valuation residual into Company.stock_adjustment_account. "
			"Call bootstrap.apply or riv_execute_guard.execute_reposting_entry "
			"(never import-time Core execute_reposting_entry)."
		),
		title=frappe._("Iran RIV GL Handlers Required"),
	)


def make_recalculate_amounts_wrapper(original):
	"""L1: apply Iran contract + integrity asserts before any SE row db_update.

	ERPNext 16.51+ sets ``flags.via_repost = True`` on the vanilla path so
	manufacture ``cost_left`` is floored at zero during RIV. Mirror that flag
	on the Iran IRR path so Multi-FG / By-Product costing matches Core.

	Persist gate (FIX B2 / 16.51): Core may call this from
	``get_incoming_outgoing_rate_from_transaction`` *after* update_rate's atomic
	restore. Item-scoped RIV soft-skip must not re-persist I2/I5-poisoned
	economics (via_repost can zero FG while By-Product@VR still exceeds the
	pool). Snapshot → mutate → hard I2/I5 → restore-without-persist on failure.
	"""

	def recalculate_amounts_in_stock_entry(self, voucher_no, voucher_detail_no):
		company = frappe.db.get_value("Stock Entry", voucher_no, "company")
		if not company or not is_irr_company(company):
			return original(self, voucher_no, voucher_detail_no)

		from erpnext_extensions.iran_accounting.domain.riv_rate_guard import (
			record_riv_deferred_voucher,
			restore_stock_entry_economics,
			snapshot_stock_entry_economics,
		)

		stock_entry = frappe.get_lazy_doc("Stock Entry", voucher_no, for_update=True)
		try:
			snapshot = snapshot_stock_entry_economics(voucher_no)
		except Exception:
			# Unit fixtures / missing DB row: still refuse persist on I2/I5.
			snapshot = None
		if not hasattr(stock_entry, "flags") or stock_entry.flags is None:
			stock_entry.flags = frappe._dict()
		stock_entry.flags.via_repost = True
		try:
			stock_entry.calculate_rate_and_amount(reset_outgoing_rate=False, raise_error_if_no_rate=False)
			apply_irr_stock_entry_contract_after_calculate(stock_entry)
			# Hard I2/I5 for persist — ignore RIV soft-skip. Soft-skip means
			# "do not invent SLE poison"; it must never mean "write SE poison".
			assert_manufacture_repack_incoming_amounts(stock_entry)
			assert_manufacture_value_pool(stock_entry)
			restore_transfer_rows_from_outgoing_sle(stock_entry)
		except ValuationIntegrityError as exc:
			if snapshot:
				restore_stock_entry_economics(snapshot)
			record_riv_deferred_voucher(voucher_no, str(exc))
			return

		persist_stock_entry_after_recalculate(stock_entry, voucher_detail_no)

	recalculate_amounts_in_stock_entry._iran_riv_recalculate_wrapper = True
	recalculate_amounts_in_stock_entry._iran_original = original
	return recalculate_amounts_in_stock_entry


def round_currency_safe(value, company: str | None):
	return round_currency(value, get_company_currency(company) if company else "IRR")
