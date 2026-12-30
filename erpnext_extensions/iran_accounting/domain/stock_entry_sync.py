# Copyright (c) 2026, ERPNext Extensions contributors
"""Stock Entry: capitalization-aware row.amount is the source for SLE movement (IRR).

Architectural boundary
----------------------
* Approved manufacturing purposes (Manufacture / Repack / Material Consumption
  for Manufacture): document row economics remain authoritative — Iran contracts
  allocate FG / secondary / scrap / residual amounts, then SLE mirrors SED.
* Ordinary stock movements (Material Issue / Transfer / …): ERPNext native
  valuation (BatchNoValuation / SABB / moving average) remains authoritative.
  Iran only applies IRR monetary rounding and, when SED drifted from native
  SLE, realigns SED to the native movement so SED/SABB/SLE/GL stay consistent.

Never replace a correct native batch/MA movement with an unrelated SED.amount.
"""

from __future__ import annotations

import frappe
from frappe.utils import cint, flt

from erpnext_extensions.iran_accounting.domain.currency import (
	get_company_currency,
	is_irr_company,
	round_currency,
	round_monetary_rate,
	round_row_amount_financial,
)
from erpnext_extensions.iran_accounting.domain.riv_lookup_cache import riv_read_cache
from erpnext_extensions.iran_accounting.domain.riv_rate_guard import (
	is_valued_source_zero_outgoing,
)
from erpnext_extensions.iran_accounting.domain.riv_valuation_guard import (
	assert_non_negative_magnitude,
	enforce_zero_qty_terminal_stock_value,
)
from erpnext_extensions.iran_accounting.domain.transfer_additional_cost import outgoing_leg_additional_cost

# Purposes where ERPNext Core stock valuation (MA / batch / SABB) owns the
# outgoing movement. Document SED must not override that movement unless the
# row is explicitly manual or allow-zero.
NATIVE_OUTGOING_STOCK_VALUATION_PURPOSES = frozenset(
	{
		"Material Issue",
		"Material Transfer",
		"Material Transfer for Manufacture",
		"Send to Subcontractor",
	}
)

# Purposes that keep SED → SLE mirroring (approved manufacturing contracts).
DOCUMENT_AMOUNT_AUTHORITY_PURPOSES = frozenset(
	{
		"Manufacture",
		"Repack",
		"Material Consumption for Manufacture",
	}
)


def stock_entry_row_amount(row, company: str) -> float:
	"""Capitalization-aware row amount for SLE/GL mirroring.

	Prefer stored ``amount`` (already ERPNext composition after align).
	If missing, recompose: basic_amount + additional_cost + landed_cost_voucher_amount,
	with basic_amount from transfer_qty × integer basic_rate when needed.
	"""
	ccy = get_company_currency(company)
	if row.get("amount") not in (None, ""):
		return float(round_currency(row.amount, ccy))

	transfer_qty = flt(
		row.get("transfer_qty") if row.get("transfer_qty") not in (None, "") else row.get("qty")
	)
	basic_amount = row.get("basic_amount")
	if basic_amount in (None, "") and transfer_qty and row.get("basic_rate") not in (None, ""):
		basic_amount = round_row_amount_financial(transfer_qty, row.basic_rate, ccy)
	composed = (
		flt(basic_amount)
		+ flt(row.get("additional_cost"))
		+ flt(row.get("landed_cost_voucher_amount"))
	)
	if composed:
		return float(round_currency(composed, ccy))
	return 0.0


def signed_movement_from_row_amount(magnitude: float, actual_qty: float, **context) -> float:
	"""row.amount is a non-negative magnitude; direction comes from actual_qty.

	Do not abs()-repair a negative incoming amount into a positive SVD.
	"""
	assert_non_negative_magnitude(magnitude, actual_qty, **context)
	if actual_qty < 0:
		return -float(magnitude)
	if actual_qty > 0:
		return float(magnitude)
	return 0.0


def _sle_rate_from_row(row, ccy: str) -> float:
	"""Prefer integer valuation_rate; fall back to integer basic_rate."""
	if row.get("valuation_rate") not in (None, ""):
		return float(round_monetary_rate(row.valuation_rate, ccy))
	if row.get("basic_rate") not in (None, ""):
		return float(round_monetary_rate(row.basic_rate, ccy))
	return 0.0


def enforce_irr_sle_unit_rates_integer(sle, ccy: str) -> None:
	"""Fail-safe: IRR SLE unit rates must be ROUND_HALF_UP integers.

	Preserves ``stock_value_difference`` (amount authority). Used to catch
	SVD/qty float stamps (PO-JOB shape) after other sync branches.
	"""
	if not ccy:
		return
	aq = flt(sle.actual_qty) if hasattr(sle, "actual_qty") else flt(sle.get("actual_qty"))
	ir = flt(sle.incoming_rate) if hasattr(sle, "incoming_rate") else flt(sle.get("incoming_rate"))
	orate = flt(sle.outgoing_rate) if hasattr(sle, "outgoing_rate") else flt(sle.get("outgoing_rate"))
	vr = flt(sle.valuation_rate) if hasattr(sle, "valuation_rate") else flt(sle.get("valuation_rate"))
	if aq > 0 and ir:
		sle.incoming_rate = float(round_monetary_rate(ir, ccy))
	if aq < 0 and orate:
		sle.outgoing_rate = float(round_monetary_rate(orate, ccy))
	if vr:
		sle.valuation_rate = float(round_monetary_rate(vr, ccy))
	elif aq > 0:
		sle.valuation_rate = float(round_monetary_rate(ir or 0, ccy))
	elif aq < 0:
		sle.valuation_rate = float(round_monetary_rate(orate or 0, ccy))


def should_preserve_native_outgoing_valuation(sle, row, purpose: str | None) -> bool:
	"""True when vanilla SLE movement must not be replaced by SED.amount."""
	if str(purpose or "") not in NATIVE_OUTGOING_STOCK_VALUATION_PURPOSES:
		return False
	if str(purpose or "") in DOCUMENT_AMOUNT_AUTHORITY_PURPOSES:
		return False
	if flt(sle.actual_qty) >= 0:
		# Inward legs keep document/incoming rate semantics.
		return False
	if cint(row.get("set_basic_rate_manually")):
		return False
	# Explicit free issue: document zero is intentional.
	if cint(row.get("allow_zero_valuation_rate")) and abs(flt(row.get("basic_rate") or 0)) <= 1e-9:
		return False
	return True


def _outward_leg_stock_value_difference(sle) -> float | None:
	"""Source-warehouse SLE movement for the same Stock Entry Detail row."""
	voucher_type = sle.get("voucher_type") if hasattr(sle, "get") else getattr(sle, "voucher_type", None)
	voucher_no = sle.get("voucher_no") if hasattr(sle, "get") else getattr(sle, "voucher_no", None)
	detail_no = (
		sle.get("voucher_detail_no") if hasattr(sle, "get") else getattr(sle, "voucher_detail_no", None)
	)
	item_code = sle.get("item_code") if hasattr(sle, "get") else getattr(sle, "item_code", None)
	if not (voucher_type and voucher_no and detail_no and item_code):
		return None
	return frappe.db.get_value(
		"Stock Ledger Entry",
		{
			"voucher_type": voucher_type,
			"voucher_no": voucher_no,
			"voucher_detail_no": detail_no,
			"item_code": item_code,
			"actual_qty": ("<", 0),
			"is_cancelled": 0,
		},
		"stock_value_difference",
	)


def reassert_transfer_inward_conservation_sle(sle, *, engine=None) -> bool:
	"""Restore transfer destination SLE from the outward leg after SABE qty×rate.

	``sync_irr_sle_from_stock_entry_row`` already conserves Material Transfer /
	Material Transfer for Manufacture inward movements to the source SLE. Later
	SABE integer alignment stamps ``qty × ROUND_HALF_UP(rate)`` onto the
	destination SLE and breaks transfer net-zero (PO-JOB12112 +1 IRR,
	MAT-STE-2026-43659 −281 IRR). Re-apply conservation idempotently.
	"""
	if sle is None:
		return False
	company = sle.get("company") if hasattr(sle, "get") else getattr(sle, "company", None)
	if not company or not is_irr_company(company):
		return False
	actual_qty = flt(
		sle.get("actual_qty") if hasattr(sle, "get") else getattr(sle, "actual_qty", 0)
	)
	if actual_qty <= 0:
		return False
	voucher_type = sle.get("voucher_type") if hasattr(sle, "get") else getattr(sle, "voucher_type", None)
	voucher_no = sle.get("voucher_no") if hasattr(sle, "get") else getattr(sle, "voucher_no", None)
	detail_no = (
		sle.get("voucher_detail_no") if hasattr(sle, "get") else getattr(sle, "voucher_detail_no", None)
	)
	if voucher_type != "Stock Entry" or not voucher_no or not detail_no:
		return False
	if cint(sle.get("is_cancelled") if hasattr(sle, "get") else getattr(sle, "is_cancelled", 0)):
		return False
	purpose = frappe.db.get_value("Stock Entry", voucher_no, "purpose", **riv_read_cache())
	if str(purpose or "") not in NATIVE_OUTGOING_STOCK_VALUATION_PURPOSES:
		return False
	if str(purpose or "") in DOCUMENT_AMOUNT_AUTHORITY_PURPOSES:
		return False
	row = frappe.db.get_value(
		"Stock Entry Detail",
		detail_no,
		[
			"qty",
			"transfer_qty",
			"basic_rate",
			"basic_amount",
			"additional_cost",
			"landed_cost_voucher_amount",
			"valuation_rate",
			"amount",
			"allow_zero_valuation_rate",
			"set_basic_rate_manually",
			"s_warehouse",
			"t_warehouse",
			"parent",
		],
		as_dict=True,
	)
	if not row:
		return False
	ccy = get_company_currency(company)
	prev = flt(
		sle.get("stock_value_difference")
		if hasattr(sle, "get")
		else getattr(sle, "stock_value_difference", 0)
	)
	applied = conserve_transfer_inward_from_outward_sle(sle, row, purpose, ccy)
	if not applied:
		return False
	changed = abs(
		flt(
			sle.get("stock_value_difference")
			if hasattr(sle, "get")
			else getattr(sle, "stock_value_difference", 0)
		)
		- prev
	) > 0.5
	if changed and engine is not None and getattr(engine, "wh_data", None) is not None:
		engine.wh_data.stock_value = flt(sle.stock_value)
		engine.wh_data.valuation_rate = flt(sle.valuation_rate)
		engine.wh_data.prev_stock_value = flt(sle.stock_value)
	return changed or applied


def conserve_transfer_inward_from_outward_sle(sle, row, purpose: str | None, ccy: str) -> bool:
	"""Keep Material Transfer destination movement equal to the source SLE amount.

	After a native-outgoing source leg realigns SED to an amount-preserving
	movement (e.g. 200 × 26_900_333.5 = 5_380_066_700), Core's
	``recalculate_amounts_in_stock_entry`` on the inward leg rewrites SED as
	integer ``valuation_rate × qty`` (5_380_066_800) and invents inventory.

	Destination SLE must use the outward ``stock_value_difference`` magnitude
	(+ additional_cost). Representational rates stay integer; the amount is
	authoritative. Returns True when conservation was applied.
	"""
	if str(purpose or "") not in NATIVE_OUTGOING_STOCK_VALUATION_PURPOSES:
		return False
	if str(purpose or "") in DOCUMENT_AMOUNT_AUTHORITY_PURPOSES:
		return False
	aq = flt(sle.get("actual_qty") if hasattr(sle, "get") else getattr(sle, "actual_qty", 0))
	if aq <= 0:
		return False

	def _row_get(key, default=None):
		if row is None:
			return default
		if hasattr(row, "get"):
			return row.get(key, default)
		return getattr(row, key, default)

	if not (_row_get("s_warehouse") and _row_get("t_warehouse")):
		return False
	if cint(_row_get("set_basic_rate_manually")):
		return False

	outward = _outward_leg_stock_value_difference(sle)
	if outward is None:
		return False

	magnitude = float(
		round_currency(abs(flt(outward)) + flt(_row_get("additional_cost") or 0), ccy)
	)
	if magnitude <= 0:
		return False

	movement = float(magnitude)
	qty = abs(aq)
	rate = float(round_monetary_rate(magnitude / qty, ccy)) if qty > 1e-9 else 0.0

	svd = flt(
		sle.get("stock_value_difference")
		if hasattr(sle, "get")
		else getattr(sle, "stock_value_difference", 0)
	)
	value_after = flt(
		sle.get("stock_value") if hasattr(sle, "get") else getattr(sle, "stock_value", 0)
	)
	value_before = value_after - svd
	sle.stock_value_difference = movement
	sle.stock_value = float(round_currency(value_before + movement, ccy))
	sle.incoming_rate = rate
	sle.valuation_rate = rate
	orate = flt(
		sle.get("outgoing_rate") if hasattr(sle, "get") else getattr(sle, "outgoing_rate", 0)
	)
	sle.outgoing_rate = float(round_monetary_rate(orate or 0, ccy))

	detail_no = (
		sle.get("voucher_detail_no") if hasattr(sle, "get") else getattr(sle, "voucher_detail_no", None)
	)
	# Restore SED amount that Core recalculate_amounts inflated via rate×qty.
	# align_sed adds additional_cost itself, so pass the outward (basic) value.
	if detail_no and abs(flt(_row_get("amount") or 0) - magnitude) > 0.5:
		basic_value = float(round_currency(abs(flt(outward)), ccy))
		basic_rate = float(round_monetary_rate(basic_value / qty, ccy)) if qty > 1e-9 else 0.0
		align_sed_from_native_outgoing_sle(sle, row, basic_rate, basic_value, ccy)
	return True


def _clear_sle_outgoing_rate(sle) -> None:
	if hasattr(sle, "outgoing_rate"):
		sle.outgoing_rate = 0
	elif hasattr(sle, "__setitem__"):
		sle["outgoing_rate"] = 0


def clear_sticky_native_outgoing_rate_for_riv(sle) -> bool:
	"""Clear DB-sticky SLE.outgoing_rate so Core MA uses warehouse valuation_rate.

	During Item+WH RIV, Core skips ``get_dynamic_incoming_outgoing_rate`` when
	``sle_id`` is set and keeps the persisted SLE.outgoing_rate. For Material
	Issue / Transfer that rate may be a poisoned SED stamp (e.g. 1,581,633 vs
	MA 1,500,000). ``get_moving_average_values`` then mixes it into wh_data and
	can drive stock_value negative → I3 when qty hits zero.

	Native-outgoing purposes must let MA own the rate; Iran then realigns SED
	via :func:`_preserve_native_outgoing_and_align_sed`. Manual / free-issue
	rows are left unchanged.
	"""
	if flt(getattr(sle, "actual_qty", 0) if not hasattr(sle, "get") else sle.get("actual_qty")) >= 0:
		return False
	voucher_type = sle.get("voucher_type") if hasattr(sle, "get") else getattr(sle, "voucher_type", None)
	if voucher_type != "Stock Entry":
		return False
	voucher_no = sle.get("voucher_no") if hasattr(sle, "get") else getattr(sle, "voucher_no", None)
	detail_no = (
		sle.get("voucher_detail_no") if hasattr(sle, "get") else getattr(sle, "voucher_detail_no", None)
	)
	if not voucher_no:
		return False
	purpose = frappe.db.get_value("Stock Entry", voucher_no, "purpose", **riv_read_cache())
	if str(purpose or "") not in NATIVE_OUTGOING_STOCK_VALUATION_PURPOSES:
		return False
	if str(purpose or "") in DOCUMENT_AMOUNT_AUTHORITY_PURPOSES:
		return False
	row = None
	if detail_no:
		row = frappe.db.get_value(
			"Stock Entry Detail",
			detail_no,
			["set_basic_rate_manually", "allow_zero_valuation_rate", "basic_rate"],
			as_dict=True,
		)
	if row and cint(row.get("set_basic_rate_manually")):
		return False
	if (
		row
		and cint(row.get("allow_zero_valuation_rate"))
		and abs(flt(row.get("basic_rate") or 0)) <= 1e-9
	):
		return False
	# Only clear when a sticky non-zero rate is present (avoid noop churn).
	cur = flt(sle.get("outgoing_rate") if hasattr(sle, "get") else getattr(sle, "outgoing_rate", 0))
	if abs(cur) <= 1e-9:
		return False
	_clear_sle_outgoing_rate(sle)
	return True


def clear_manufacture_overclaim_outgoing_rate_for_riv(sle, engine=None) -> bool:
	"""Clear Manufacture sticky outgoing_rate when it overclaims the warehouse layer.

	CASE E (MAT-STE-2026-36178-1 / 30100298): SED stamps outgoing_rate≈1.49e12 so
	Core writes SVD≈−35.9T while previous stock_value is 0. Document-authority
	sync then mis-classifies ghost via ``sv−svd`` fiction. Clearing the sticky
	rate lets MA use wh_data; Iran sync caps SED overclaim to the available layer.
	"""
	from erpnext_extensions.iran_accounting.domain.historical_valuation_residual import (
		MANUFACTURE_AUTO_SA_MAX,
	)

	aq = flt(sle.get("actual_qty") if hasattr(sle, "get") else getattr(sle, "actual_qty", 0))
	if aq >= 0:
		return False
	voucher_type = sle.get("voucher_type") if hasattr(sle, "get") else getattr(sle, "voucher_type", None)
	if voucher_type != "Stock Entry":
		return False
	voucher_no = sle.get("voucher_no") if hasattr(sle, "get") else getattr(sle, "voucher_no", None)
	if not voucher_no:
		return False
	purpose = frappe.db.get_value("Stock Entry", voucher_no, "purpose", **riv_read_cache())
	if str(purpose or "") not in DOCUMENT_AMOUNT_AUTHORITY_PURPOSES:
		return False
	cur = flt(sle.get("outgoing_rate") if hasattr(sle, "get") else getattr(sle, "outgoing_rate", 0))
	if abs(cur) <= 1e-9:
		return False
	claimed = abs(cur) * abs(aq)
	wh = getattr(engine, "wh_data", None) if engine is not None else None
	available = flt(getattr(wh, "stock_value", 0)) if wh is not None else None
	if available is None:
		prev = _lookup_previous_stock_value(sle)
		available = flt(prev) if prev is not None else 0.0
	available = max(flt(available), 0.0)
	# Overclaim: sticky movement exceeds available layer by more than the
	# Manufacture auto-SA ceiling (same bound as residual classifier).
	if claimed <= available + MANUFACTURE_AUTO_SA_MAX:
		return False
	_clear_sle_outgoing_rate(sle)
	return True


def _native_movement_rate(sle, ccy: str) -> tuple[float, float]:
	"""IRR-round the vanilla SLE movement; derive per-unit rate from it."""
	value_after = flt(sle.stock_value)
	value_before = value_after - flt(sle.stock_value_difference)
	movement = flt(round_currency(flt(sle.stock_value_difference), ccy))
	sle.stock_value_difference = movement
	sle.stock_value = flt(round_currency(value_before + movement, ccy))

	qty = abs(flt(sle.actual_qty))
	if qty > 1e-9:
		rate = flt(round_monetary_rate(abs(movement) / qty, ccy))
	else:
		rate = flt(
			round_monetary_rate(
				flt(sle.outgoing_rate) or flt(sle.incoming_rate) or flt(sle.valuation_rate),
				ccy,
			)
		)
	return movement, rate


def _apply_native_rates_to_sle(sle, rate: float, ccy: str) -> None:
	sle.valuation_rate = rate
	if flt(sle.actual_qty) > 0:
		sle.incoming_rate = rate
		sle.outgoing_rate = float(round_monetary_rate(sle.outgoing_rate or 0, ccy))
	elif flt(sle.actual_qty) < 0:
		sle.outgoing_rate = rate
		sle.incoming_rate = float(round_monetary_rate(sle.incoming_rate or 0, ccy))
	else:
		sle.incoming_rate = float(round_monetary_rate(sle.incoming_rate or 0, ccy))
		sle.outgoing_rate = float(round_monetary_rate(sle.outgoing_rate or 0, ccy))


def align_sed_from_native_outgoing_sle(sle, row, rate: float, movement: float, ccy: str) -> None:
	"""Realign SED basic/valuation amounts to native SLE movement (IRR).

	Preserves additional_cost / landed_cost_voucher_amount. Does not clear
	manual-rate flags (caller already excluded manual rows).
	"""
	if not sle.voucher_detail_no:
		return

	basic_amount = float(round_currency(abs(flt(movement)), ccy))
	amount = float(
		round_currency(
			basic_amount + flt(row.get("additional_cost")) + flt(row.get("landed_cost_voucher_amount")),
			ccy,
		)
	)
	# Source-warehouse outward: valuation_rate matches basic_rate (no addl on source).
	valuation_rate = rate
	if flt(row.get("additional_cost")) or flt(row.get("landed_cost_voucher_amount")):
		qty = abs(flt(sle.actual_qty)) or abs(
			flt(row.get("transfer_qty") if row.get("transfer_qty") not in (None, "") else row.get("qty"))
		)
		if qty > 1e-9:
			valuation_rate = float(round_monetary_rate(amount / qty, ccy))

	frappe.db.set_value(
		"Stock Entry Detail",
		sle.voucher_detail_no,
		{
			"basic_rate": rate,
			"valuation_rate": valuation_rate,
			"basic_amount": basic_amount,
			"amount": amount,
		},
		update_modified=False,
	)


def _preserve_native_outgoing_and_align_sed(sle, row, ccy: str) -> None:
	movement, rate = _native_movement_rate(sle, ccy)
	_apply_native_rates_to_sle(sle, rate, ccy)

	# Only rewrite SED when it disagrees with native movement (poison / stale MA).
	sed_mag = abs(flt(stock_entry_row_amount(row, sle.company)))
	if abs(sed_mag - abs(flt(movement))) > 0.5 or abs(
		flt(_sle_rate_from_row(row, ccy)) - rate
	) > 0.5:
		align_sed_from_native_outgoing_sle(sle, row, rate, movement, ccy)
	# Empty warehouse must not keep a residual layer after IRR rounding.
	enforce_zero_qty_terminal_stock_value(sle)
	# If Core/SABB emptied qty but SVD did not clear the previous layer
	# (historical sticky residual vs rate×qty), absorb into movement so the
	# value remains capitalized on transfer / expensed on issue — not ghosted.
	_absorb_native_zero_qty_historical_residual(sle, row, ccy)
	# Sticky outgoing / batch rate overshoot can leave qty>0 with sv<0.
	reconstruct_nonnegative_remaining_layer(sle, ccy=ccy, row=row)


def _absorb_native_zero_qty_historical_residual(sle, row, ccy: str) -> None:
	from erpnext_extensions.iran_accounting.domain.eto_scr_repost_scope import (
		should_align_empty_warehouse_sle_from_batch_sabe,
	)
	from erpnext_extensions.iran_accounting.domain.historical_valuation_residual import (
		ABSORB_INTO_MOVEMENT,
		apply_zero_qty_movement_contract,
		classify_zero_qty_ghost,
	)
	from erpnext_extensions.iran_accounting.domain.riv_valuation_guard import (
		is_final_zero_qty_consume_state,
	)

	# v5.8.3: ETO batch empty-warehouse — leave SLE for SABE align, do not absorb MA residual.
	if should_align_empty_warehouse_sle_from_batch_sabe(sle):
		return
	if not is_final_zero_qty_consume_state(sle):
		return
	# Shared resolver: chronological previous wins over sv−svd fiction when
	# Core already emptied stock_value (CASE A / 30100298 continuity).
	value_before = _resolve_consume_to_zero_previous_stock_value(sle)
	movement = flt(sle.stock_value_difference)
	purpose = frappe.db.get_value("Stock Entry", sle.voucher_no, "purpose", **riv_read_cache())
	# Temporarily present value_before via synthetic svd reset for classifier.
	classification = classify_zero_qty_ghost(
		sle=sle,
		purpose=purpose,
		value_before=value_before,
		movement=movement,
		company=sle.company,
	)
	if classification.get("disposition") != ABSORB_INTO_MOVEMENT:
		return
	if abs(flt(classification.get("ghost_amount"))) <= 0.5:
		return
	# Reset stock_value_difference reference so apply sees value_before correctly.
	sle.stock_value = float(round_currency(value_before, ccy))
	sle.stock_value_difference = 0.0
	apply_zero_qty_movement_contract(
		sle,
		movement=movement,
		rate=flt(sle.outgoing_rate) or flt(sle.valuation_rate),
		ccy=ccy,
		purpose=purpose,
		row=row,
	)
	enforce_zero_qty_terminal_stock_value(sle)


def _repair_empty_warehouse_valuation_continuity(
	sle, *, row=None, ccy: str, purpose: str | None = None
) -> bool:
	"""Cap consume-to-zero SVD to the chronological previous layer when discontinuous.

	Final safety net for CASE E: after Core / document paths, ``stock_value=0``
	with ``|SVD|`` ≫ previous SLE stock_value breaks VALUATION_CONTINUITY.
	Clears only the available layer; realigns SED; never fabricates coverage.
	"""
	from erpnext_extensions.iran_accounting.domain.historical_valuation_residual import (
		MANUFACTURE_AUTO_SA_MAX,
		apply_zero_qty_movement_contract,
	)
	from erpnext_extensions.iran_accounting.domain.riv_valuation_guard import (
		mark_sle_running_balance_processed,
	)

	if flt(sle.actual_qty) >= 0:
		return False
	if abs(flt(sle.qty_after_transaction)) > 1e-9:
		return False
	if abs(flt(sle.stock_value)) > 1.0:
		return False
	from erpnext_extensions.iran_accounting.domain.eto_scr_repost_scope import (
		should_align_empty_warehouse_sle_from_batch_sabe,
	)

	# v5.8.3: do not cap ETO batch outward SLE to understated warehouse residual.
	if should_align_empty_warehouse_sle_from_batch_sabe(sle):
		return False
	true_prev = _resolve_consume_to_zero_previous_stock_value(sle)
	expected_sv = flt(true_prev) + flt(sle.stock_value_difference)
	# Continuity target at empty warehouse is stock_value == 0.
	if abs(expected_sv - flt(sle.stock_value)) <= 1.0:
		return False
	# Only auto-cap when the true previous layer is within the Manufacture ceiling.
	if abs(flt(true_prev)) > MANUFACTURE_AUTO_SA_MAX:
		return False
	mark_sle_running_balance_processed(sle)
	movement = flt(sle.stock_value_difference)
	rate = flt(sle.outgoing_rate) or flt(sle.valuation_rate)
	sle.stock_value = float(round_currency(true_prev, ccy))
	sle.stock_value_difference = 0.0
	apply_zero_qty_movement_contract(
		sle,
		movement=movement,
		rate=rate,
		ccy=ccy,
		purpose=purpose,
		row=row,
	)
	enforce_zero_qty_terminal_stock_value(sle)
	return True


def _resolve_consume_to_zero_previous_stock_value(sle) -> float:
	"""True previous warehouse layer at final consume-to-zero.

	Prefer the chronological previous SLE (same-voucher prior rows included).
	When Core already forced ``stock_value=0`` while keeping a rate×qty SVD,
	``stock_value − stock_value_difference`` invents ``−svd`` as the previous
	layer — that fiction must not feed ghost classification.

	Negative DB previous on an outbound consume is rejected (CASE A / I3):
	absorbing it would flip SVD positive.
	"""
	reconstructed = flt(sle.stock_value) - flt(sle.stock_value_difference)
	true_prev = _lookup_previous_stock_value(sle)
	if true_prev is None:
		return max(reconstructed, 0.0) if flt(sle.actual_qty) < 0 and reconstructed < 0 else reconstructed
	# Prefer DB previous when it is the authoritative layer.
	if abs(true_prev) + 0.5 > abs(reconstructed) or abs(flt(sle.stock_value)) <= 0.5:
		if flt(sle.actual_qty) < 0 and flt(true_prev) < 0:
			return max(reconstructed, 0.0)
		return float(true_prev)
	if flt(sle.actual_qty) < 0 and reconstructed < 0:
		return 0.0
	return reconstructed


def _lookup_previous_stock_value(sle) -> float | None:
	"""Stock value of the chronologically previous SLE on the same identity.

	Must include same-voucher prior rows. Excluding the whole voucher (old
	behaviour) made multi-row Material Transfer consume-to-zero absorb against
	the pre-voucher balance (e.g. MAT-STE-2026-25926 / item 13100028),
	re-poisoning a correct BatchNoValuation SVD with a stale layer.
	"""
	item_code = sle.get("item_code") if hasattr(sle, "get") else getattr(sle, "item_code", None)
	warehouse = sle.get("warehouse") if hasattr(sle, "get") else getattr(sle, "warehouse", None)
	if not item_code or not warehouse:
		return None
	# After Core emptied, wh_data.stock_value is 0; prev_stock_value was overwritten.
	# Prefer the latest prior SLE on this identity (same voucher allowed).
	posting_datetime = (
		sle.get("posting_datetime") if hasattr(sle, "get") else getattr(sle, "posting_datetime", None)
	)
	creation = sle.get("creation") if hasattr(sle, "get") else getattr(sle, "creation", None)
	name = sle.get("name") if hasattr(sle, "get") else getattr(sle, "name", None)
	params: list = [item_code, warehouse]
	clauses = ["item_code=%s", "warehouse=%s", "is_cancelled=0"]
	if name:
		clauses.append("name != %s")
		params.append(name)
	if posting_datetime:
		clauses.append(
			"(posting_datetime < %s or (posting_datetime = %s and creation < %s))"
		)
		params.extend([posting_datetime, posting_datetime, creation or posting_datetime])
	elif creation:
		# In-memory SLE may lack posting_datetime; still order by creation.
		clauses.append("creation < %s")
		params.append(creation)
	row = frappe.db.sql(
		f"""
		select stock_value from `tabStock Ledger Entry`
		where {' and '.join(clauses)}
		order by posting_datetime desc, creation desc
		limit 1
		""",
		tuple(params),
	)
	if not row:
		return None
	return flt(row[0][0])


def reconstruct_nonnegative_remaining_layer(sle, *, ccy: str, row=None) -> bool:
	"""Reconstruct SLE when qty_after > 0 but stock_value is negative.

	CASE D (item 30100023 / MAT-STE-2026-24815): Manufacture SED rate 608892
	vs prior Material Transfer incoming 608890 → overshoot 2060×2 = 4120 and
	leave qty=32 with stock_value=-4120 (NEGATIVE_STOCK_VALUE).

	Reconstruction (not an arbitrary clamp):
	* previous layer value = stock_value − stock_value_difference
	* outbound may expense at most that available layer
	* remaining positive qty keeps stock_value = 0 (same pattern as clean
	  sibling STE-24813 which left qty=32 / sv=0)
	* SED is realigned to the reconstructed movement

	Returns True when the SLE was rewritten.
	"""
	qty_after = flt(sle.qty_after_transaction)
	if qty_after <= 1e-9:
		return False
	if flt(sle.actual_qty) >= 0:
		return False
	if flt(sle.stock_value) >= -0.5:
		return False

	value_before = flt(sle.stock_value) - flt(sle.stock_value_difference)
	available = max(value_before, 0.0)
	movement = float(round_currency(-available, ccy))
	if movement > 0.5:
		# Would flip SVD positive on outbound (I3) — refuse.
		return False

	sle.stock_value_difference = movement
	sle.stock_value = float(round_currency(0, ccy))
	qty = abs(flt(sle.actual_qty))
	rate = 0.0
	if qty > 1e-9:
		rate = float(round_monetary_rate(abs(movement) / qty, ccy))
	sle.outgoing_rate = rate
	sle.valuation_rate = rate
	if row is not None and getattr(sle, "voucher_detail_no", None):
		align_sed_from_native_outgoing_sle(sle, row, rate, movement, ccy)
	return True


def _apply_document_authority_movement(
	sle, movement: float, rate: float, ccy: str, *, purpose: str | None = None, row=None
) -> None:
	"""Stamp SED movement onto SLE while preserving Core empty-warehouse value.

	While qty remains positive, ``stock_value = previous + movement``.
	At final consume-to-zero, never persist nonzero ``stock_value`` (I4).
	Historical residuals are classified (v5.5.51):

	* Transfer/Issue — absorb residual into SVD (inventory stays capitalized /
	  correctly expensed); SED realigned; TVA TRACE for campaign discovery.
	* Manufacture/Repack — keep SED SVD; queue controlled Stock Adjustment when
	  the ghost is a proven historical residual; fail closed when undetermined.
	"""
	from erpnext_extensions.iran_accounting.domain.historical_valuation_residual import (
		MANUFACTURE_AUTO_SA_MAX,
		apply_zero_qty_movement_contract,
	)
	from erpnext_extensions.iran_accounting.domain.riv_valuation_guard import (
		is_final_zero_qty_consume_state,
		mark_sle_running_balance_processed,
		previous_running_qty,
	)

	# Consume-to-zero gate: include the unmarked case where vanilla re-processed
	# an already-empty SLE (qty_after=0, sv=0) without assigning prev_sle_dict.
	# Without this, document stamping + restore_vanilla_zero_qty leaves
	# VALUATION_CONTINUITY (MAT-STE-2026-36178-1 / 30100298): svd=SED, sv=0.
	consume_to_zero = is_final_zero_qty_consume_state(sle)

	if not consume_to_zero and flt(sle.actual_qty) < 0 and abs(flt(sle.qty_after_transaction)) <= 1e-9:
		if abs(flt(sle.stock_value)) <= 1.0 and previous_running_qty(sle) > 1e-9:
			mark_sle_running_balance_processed(sle)
			consume_to_zero = True

	if consume_to_zero:
		# Core empty-warehouse write often sets stock_value=0 while keeping
		# rate×qty SVD (document poison). ``sv − svd`` then invents a fictional
		# previous equal to −svd, ghost≈0, and NOOP leaves VALUATION_CONTINUITY
		# (MAT-STE-2026-36178-1 / 30100298). Prefer the chronological previous
		# SLE — same contract as native absorb — then let the zero-qty policy
		# cap SED overclaim to the available layer.
		value_before = _resolve_consume_to_zero_previous_stock_value(sle)
		sle.stock_value = float(round_currency(value_before, ccy))
		sle.stock_value_difference = 0.0
		apply_zero_qty_movement_contract(
			sle,
			movement=movement,
			rate=rate,
			ccy=ccy,
			purpose=purpose,
			row=row,
		)
		enforce_zero_qty_terminal_stock_value(sle)
		return

	# Last-resort continuity repair for Manufacture SED overclaim when the
	# zero-qty processed flag was unavailable above: if Core left qty_after=0
	# with |svd| far beyond the chronological previous layer, cap SVD now.
	if (
		flt(sle.actual_qty) < 0
		and abs(flt(sle.qty_after_transaction)) <= 1e-9
		and abs(flt(sle.stock_value)) <= 1.0
		and abs(flt(movement)) > 1.0
	):
		true_prev = _resolve_consume_to_zero_previous_stock_value(sle)
		if abs(flt(true_prev)) <= MANUFACTURE_AUTO_SA_MAX and abs(flt(movement)) > abs(
			flt(true_prev)
		) + 1.0:
			mark_sle_running_balance_processed(sle)
			sle.stock_value = float(round_currency(true_prev, ccy))
			sle.stock_value_difference = 0.0
			apply_zero_qty_movement_contract(
				sle,
				movement=movement,
				rate=rate,
				ccy=ccy,
				purpose=purpose,
				row=row,
			)
			enforce_zero_qty_terminal_stock_value(sle)
			return

	value_after = flt(sle.stock_value)
	value_before = value_after - flt(sle.stock_value_difference)
	qty_after = flt(sle.qty_after_transaction)
	projected = value_before + flt(movement)
	# Manufacture/Repack SED rate can exceed the capitalized prior layer by a
	# few IRR/unit (30100023: transfer 608890 vs consume 608892). Stamping the
	# full SED then leaves qty>0 with negative stock_value. Reconstruct by
	# expensing only the available layer and leaving remaining qty at 0 value.
	if qty_after > 1e-9 and projected < -0.5 and flt(sle.actual_qty) < 0:
		available = max(value_before, 0.0)
		movement = float(round_currency(-available, ccy))
		qty = abs(flt(sle.actual_qty))
		rate = float(round_monetary_rate(abs(movement) / qty, ccy)) if qty > 1e-9 else rate
		sle.stock_value_difference = movement
		sle.stock_value = float(round_currency(0, ccy))
		sle.outgoing_rate = rate
		sle.valuation_rate = rate
		if row is not None and sle.voucher_detail_no:
			align_sed_from_native_outgoing_sle(sle, row, rate, movement, ccy)
		return

	sle.stock_value_difference = movement
	# Insert/transient qty_after=0 still uses movement as stock_value so the
	# engine can copy running balance later — do not clamp that shape.
	sle.stock_value = round_currency(value_before + movement, ccy)

	sle.valuation_rate = rate
	if flt(sle.actual_qty) > 0:
		sle.incoming_rate = rate
		sle.outgoing_rate = round_monetary_rate(sle.outgoing_rate or 0, ccy)
	elif flt(sle.actual_qty) < 0:
		sle.outgoing_rate = rate
		sle.incoming_rate = round_monetary_rate(sle.incoming_rate or 0, ccy)
	else:
		sle.incoming_rate = round_monetary_rate(sle.incoming_rate or 0, ccy)
		sle.outgoing_rate = round_monetary_rate(sle.outgoing_rate or 0, ccy)


def sync_irr_sle_from_stock_entry_row(sle) -> None:
	"""Apply Iran SLE economics after vanilla process_sle.

	* Manufacturing purposes: SLE movement mirrors signed SED.amount (contracts).
	* Native outgoing stock purposes: keep vanilla SLE movement (SABB/MA), IRR-round,
	  and realign SED when it conflicts — never stamp a poisoned SED onto SLE.
	* Consume-to-zero: never persist nonzero ``stock_value`` after Core emptied
	  the warehouse (see :func:`enforce_zero_qty_terminal_stock_value`).

	During Item-scoped RIV, out-of-scope legacy poison (different item_code than the
	declared RIV target) must not abort the target repost — log and skip the Iran
	mirror so vanilla SLE economics for that unrelated row are left alone.
	"""
	if not sle.company or not is_irr_company(sle.company):
		return
	if sle.voucher_type != "Stock Entry" or not sle.voucher_detail_no:
		return
	if cint(sle.get("is_cancelled")):
		return

	row = frappe.db.get_value(
		"Stock Entry Detail",
		sle.voucher_detail_no,
		[
			"qty",
			"transfer_qty",
			"basic_rate",
			"basic_amount",
			"additional_cost",
			"landed_cost_voucher_amount",
			"valuation_rate",
			"amount",
			"allow_zero_valuation_rate",
			"set_basic_rate_manually",
			"parent",
			"serial_and_batch_bundle",
			"s_warehouse",
			"t_warehouse",
		],
		as_dict=True,
	)
	if not row:
		return

	from erpnext_extensions.iran_accounting.domain.riv_valuation_guard import (
		ValuationIntegrityError,
		throw_valuation_integrity,
	)

	ccy = get_company_currency(sle.company)
	purpose = frappe.db.get_value("Stock Entry", row.parent or sle.voucher_no, "purpose", **riv_read_cache())

	# Native outgoing stock valuation: preserve vanilla SLE; do not SED-stamp.
	if should_preserve_native_outgoing_valuation(sle, row, purpose):
		_preserve_native_outgoing_and_align_sed(sle, row, ccy)
		_repair_empty_warehouse_valuation_continuity(sle, row=row, ccy=ccy, purpose=purpose)
		enforce_irr_sle_unit_rates_integer(sle, ccy)
		return

	# Transfer inward: Core recalculate_amounts may have inflated SED via
	# integer rate×qty; restore amount from the outward SLE movement.
	if conserve_transfer_inward_from_outward_sle(sle, row, purpose, ccy):
		_repair_empty_warehouse_valuation_continuity(sle, row=row, ccy=ccy, purpose=purpose)
		enforce_irr_sle_unit_rates_integer(sle, ccy)
		return

	try:
		magnitude = stock_entry_row_amount(row, sle.company)
		# VALUED_SOURCE_ZERO_OUTGOING: document basic_rate/amount is 0 but
		# vanilla moving-average already priced a Manufacture consume from a
		# valued warehouse layer. Stamping the document zero would wipe
		# provenance. Leftover-MA Material Transfer/Receipt stays excluded.
		if is_valued_source_zero_outgoing(
			actual_qty=sle.actual_qty,
			basic_rate=row.basic_rate,
			allow_zero_valuation_rate=row.get("allow_zero_valuation_rate"),
			outgoing_rate=(
				sle.outgoing_rate
				if abs(flt(sle.outgoing_rate)) > 1e-6
				else (
					float(
						round_monetary_rate(
							abs(flt(sle.stock_value_difference)) / abs(flt(sle.actual_qty)),
							ccy,
						)
					)
					if abs(flt(sle.actual_qty)) > 1e-9 and abs(flt(sle.stock_value_difference)) > 1e-6
					else 0
				)
			),
			purpose=purpose,
		):
			if abs(flt(sle.outgoing_rate)) <= 1e-6 and abs(flt(sle.actual_qty)) > 1e-9:
				# 5.7.18: never persist SVD/qty float as IRR outgoing_rate.
				sle.outgoing_rate = float(
					round_monetary_rate(
						abs(flt(sle.stock_value_difference)) / abs(flt(sle.actual_qty)),
						ccy,
					)
				)
			enforce_zero_qty_terminal_stock_value(sle)
			reconstruct_nonnegative_remaining_layer(sle, ccy=ccy, row=row)
			_repair_empty_warehouse_valuation_continuity(sle, row=row, ccy=ccy, purpose=purpose)
			enforce_irr_sle_unit_rates_integer(sle, ccy)
			return
		source_leg_cost = outgoing_leg_additional_cost(row, sle.actual_qty, purpose)
		movement = round_currency(
			signed_movement_from_row_amount(
				magnitude - source_leg_cost,
				flt(sle.actual_qty),
				sle=sle,
				row=row,
			),
			ccy,
		)
		rate = _sle_rate_from_row(row, ccy)
		if source_leg_cost:
			rate = float(round_monetary_rate(row.basic_rate or 0, ccy))
		if flt(sle.actual_qty) > 0 and rate < 0:
			throw_valuation_integrity(
				"I1",
				detail="incoming Stock Entry valuation_rate is negative",
				sle=sle,
				row=row,
			)
		# Document-authority apply (incl. zero-qty FAIL_CLOSED) must soft-skip
		# out-of-scope cascade rows during Item+WH RIV — otherwise an unrelated
		# Manufacture residual aborts the target identity (13100057 → 30100298).
		_apply_document_authority_movement(
			sle, movement, rate, ccy, purpose=purpose, row=row
		)
		reconstruct_nonnegative_remaining_layer(sle, ccy=ccy, row=row)
		_repair_empty_warehouse_valuation_continuity(sle, row=row, ccy=ccy, purpose=purpose)
		enforce_irr_sle_unit_rates_integer(sle, ccy)
	except ValuationIntegrityError as exc:
		engine = getattr(frappe.local, "iran_riv_update_entries_after", None)
		if engine is None:
			raise
		from erpnext_extensions.iran_accounting.domain.riv_valuation_scope import (
			is_sle_in_riv_blocking_scope,
			log_out_of_scope_integrity_anomaly,
		)

		if is_sle_in_riv_blocking_scope(engine, sle):
			raise
		log_out_of_scope_integrity_anomaly(engine, sle=sle, exc=exc)
		return


def gl_movement_from_row_only(item_row, sle, company: str) -> float:
	"""GL debit/credit leg from row.amount + SLE sign (actual_qty); no SLE magnitude fallback."""
	magnitude = stock_entry_row_amount(item_row, company)
	return signed_movement_from_row_amount(magnitude, flt(sle.actual_qty))


def sum_stock_entry_row_amounts(doc) -> float:
	"""Σ positive row.amount (gross); for transfers compare to incoming leg."""
	total = 0.0
	for row in doc.get("items") or []:
		total += stock_entry_row_amount(row, doc.company)
	return total


def assert_stock_entry_row_sle_mirror(voucher_no: str, company: str) -> list[str]:
	"""Each SLE equals signed row.amount.

	The outgoing leg of a transfer row excludes the row's additional cost, which
	is added to inventory at the target warehouse only.
	"""
	failures = []
	purpose = frappe.db.get_value("Stock Entry", voucher_no, "purpose")
	sles = frappe.get_all(
		"Stock Ledger Entry",
		filters={"voucher_type": "Stock Entry", "voucher_no": voucher_no, "is_cancelled": 0},
		fields=["name", "voucher_detail_no", "actual_qty", "stock_value_difference"],
	)
	for sle in sles:
		if not sle.voucher_detail_no:
			continue
		row = frappe.db.get_value(
			"Stock Entry Detail",
			sle.voucher_detail_no,
			[
				"qty",
				"transfer_qty",
				"basic_rate",
				"basic_amount",
				"additional_cost",
				"landed_cost_voucher_amount",
				"valuation_rate",
				"amount",
				"s_warehouse",
				"t_warehouse",
			],
			as_dict=True,
		)
		if not row:
			continue
		mag = stock_entry_row_amount(row, company)
		mag -= outgoing_leg_additional_cost(row, sle.actual_qty, purpose)
		expected = signed_movement_from_row_amount(mag, flt(sle.actual_qty))
		if flt(sle.stock_value_difference) != expected:
			failures.append(f"SLE {sle.name}: movement {sle.stock_value_difference} != row mirror {expected}")
	return failures


def refresh_native_outgoing_sed_from_db(doc) -> None:
	"""Reload SED rates from DB into ``doc.items`` after process_sle alignment.

	Iran ``on_submit`` otherwise ``db_update``s stale in-memory rates and can
	re-poison rows that ``sync_irr_sle_from_stock_entry_row`` already corrected.

	Also required before ``get_gl_entries`` / balanced-transfer GL: process_sle
	writes authoritative native amounts to DB while in-memory SED may still hold
	pre-submit integer document rates (v5.5.46).
	"""
	if not doc or getattr(doc, "doctype", None) != "Stock Entry":
		return
	if str(doc.purpose or "") not in NATIVE_OUTGOING_STOCK_VALUATION_PURPOSES:
		return
	for row in doc.get("items") or []:
		if not row.get("name") or not row.get("s_warehouse"):
			continue
		if cint(row.get("set_basic_rate_manually")):
			continue
		live = frappe.db.get_value(
			"Stock Entry Detail",
			row.name,
			["basic_rate", "valuation_rate", "basic_amount", "amount"],
			as_dict=True,
		)
		if not live:
			continue
		row.basic_rate = live.basic_rate
		row.valuation_rate = live.valuation_rate
		row.basic_amount = live.basic_amount
		row.amount = live.amount


def refresh_sle_authoritative_sed_from_ledger(doc) -> int:
	"""Mirror final SLE movements onto SED for SLE-authoritative rows.

	Manufacture / Repack:
	* Consume-to-zero ABSORB makes SLE the warehouse-clear authority.
	* Incoming FG / by-product / scrap SLE may be SABE-integer aligned after
	  ``process_sle``; SED must follow that SLE or the SLE↔SED mirror fails
	  (MAT-STE-2026-43536 FG +461).

	Incoming Manufacture legs: SLE already carries the full document amount
	(including ``additional_cost`` / LCV). Do **not** add those again onto
	``amount`` (MAT-STE-2026-43598 / 43604 / 43606).

	``apply_irr_manufacture_economic_finalize`` rate-first must not win over
	these SLE amounts before ``db_update``.

	Also used before ``get_gl_entries`` so inventory GL consumes ABSORB /
	SABE-aligned amounts rather than stale draft SED figures.

	Returns the number of SED rows rewritten.
	"""
	if not doc or getattr(doc, "doctype", None) != "Stock Entry":
		return 0
	from erpnext_extensions.iran_accounting.domain.currency import is_irr_company

	if not is_irr_company(doc.company):
		return 0

	purpose = str(doc.purpose or "")
	refresh_incoming = purpose in DOCUMENT_AMOUNT_AUTHORITY_PURPOSES
	ccy = get_company_currency(doc.company)
	changed = 0
	for row in doc.get("items") or []:
		if not row.get("name"):
			continue
		if cint(row.get("set_basic_rate_manually")):
			continue
		is_outgoing = bool(row.get("s_warehouse")) and not (
			row.get("s_warehouse") and row.get("t_warehouse")
		)
		is_incoming = bool(row.get("t_warehouse")) and not (
			row.get("s_warehouse") and row.get("t_warehouse")
		)
		# Pure transfer rows keep other paths; Manufacture legs are one-sided.
		if row.get("s_warehouse") and row.get("t_warehouse"):
			continue
		if is_outgoing:
			pass
		elif is_incoming and refresh_incoming:
			pass
		else:
			continue

		sle = frappe.db.get_value(
			"Stock Ledger Entry",
			{
				"voucher_type": "Stock Entry",
				"voucher_no": doc.name,
				"voucher_detail_no": row.name,
				"is_cancelled": 0,
			},
			[
				"name",
				"actual_qty",
				"stock_value_difference",
				"qty_after_transaction",
				"stock_value",
				"outgoing_rate",
				"incoming_rate",
				"valuation_rate",
			],
			as_dict=True,
		)
		if not sle:
			continue
		if is_outgoing and flt(sle.actual_qty) >= 0:
			continue
		if is_incoming and flt(sle.actual_qty) <= 0:
			continue

		movement = flt(sle.stock_value_difference)
		magnitude = float(round_currency(abs(movement), ccy))
		qty = abs(
			flt(row.get("transfer_qty") if row.get("transfer_qty") not in (None, "") else row.get("qty"))
		) or abs(flt(sle.actual_qty))
		addl = flt(row.get("additional_cost"))
		lcv = flt(row.get("landed_cost_voucher_amount"))

		if is_incoming and refresh_incoming:
			# SLE movement already equals capitalization-aware SED.amount.
			amount = magnitude
			basic_amount = float(round_currency(magnitude - addl - lcv, ccy))
		else:
			# Outgoing ABSORB: SLE is pure stock clear; addl/LCV stay on SED.
			basic_amount = magnitude
			amount = float(round_currency(basic_amount + addl + lcv, ccy))

		rate = float(round_monetary_rate(magnitude / qty, ccy)) if qty > 1e-9 else 0.0
		# Prefer SLE rates when already integerized by the ledger path.
		sle_rate = (
			flt(sle.outgoing_rate)
			if is_outgoing
			else (flt(sle.incoming_rate) or flt(sle.valuation_rate))
		) or flt(sle.valuation_rate)
		if sle_rate and abs(sle_rate - rate) <= 0.5:
			rate = float(round_monetary_rate(sle_rate, ccy))

		valuation_rate = rate
		if (addl or lcv) and qty > 1e-9:
			valuation_rate = float(round_monetary_rate(amount / qty, ccy))
		basic_rate = rate
		if is_incoming and refresh_incoming and qty > 1e-9 and abs(basic_amount) > 0.5:
			basic_rate = float(round_monetary_rate(basic_amount / qty, ccy))

		if (
			abs(flt(row.get("basic_amount")) - basic_amount) > 0.5
			or abs(flt(row.get("amount")) - amount) > 0.5
			or abs(flt(row.get("basic_rate")) - basic_rate) > 0.5
		):
			changed += 1

		row.basic_rate = basic_rate
		row.valuation_rate = valuation_rate
		row.basic_amount = basic_amount
		row.amount = amount
		# Durable marker so a later rate-first pass can skip this row if needed.
		row.flags = getattr(row, "flags", None) or frappe._dict()
		row.flags.iran_sle_authoritative_amount = magnitude

		frappe.db.set_value(
			"Stock Entry Detail",
			row.name,
			{
				"basic_rate": basic_rate,
				"valuation_rate": valuation_rate,
				"basic_amount": basic_amount,
				"amount": amount,
			},
			update_modified=False,
		)
	if changed:
		# Outgoing ABSORB remirror can change the manufacture material pool.
		# Re-close FG SED then push document amounts onto incoming SLEs so
		# SLE↔SED holds (MAT-STE-2026-43765 Class A +2228).
		reconcile_manufacture_pool_after_absorb_remirror(doc)
	return changed


def _persist_stock_entry_detail_economics(row) -> None:
	"""Write in-memory SED monetary fields without bumping modified."""
	if not row or not row.get("name"):
		return
	frappe.db.set_value(
		"Stock Entry Detail",
		row.name,
		{
			"basic_rate": row.get("basic_rate"),
			"valuation_rate": row.get("valuation_rate"),
			"basic_amount": row.get("basic_amount"),
			"amount": row.get("amount"),
			"additional_cost": row.get("additional_cost"),
		},
		update_modified=False,
	)


def _adjust_bin_stock_value_for_sle_delta(sle, delta: float) -> None:
	"""Keep Bin.stock_value coherent when an already-posted SLE SVD is rewritten."""
	if abs(flt(delta)) <= 0.5:
		return
	item_code = sle.get("item_code") if hasattr(sle, "get") else getattr(sle, "item_code", None)
	warehouse = sle.get("warehouse") if hasattr(sle, "get") else getattr(sle, "warehouse", None)
	if not item_code or not warehouse:
		return
	bin_name = frappe.db.get_value(
		"Bin", {"item_code": item_code, "warehouse": warehouse}, "name"
	)
	if not bin_name:
		return
	company = sle.get("company") if hasattr(sle, "get") else getattr(sle, "company", None)
	ccy = get_company_currency(company) if company else "IRR"
	current = flt(frappe.db.get_value("Bin", bin_name, "stock_value"))
	qty = flt(frappe.db.get_value("Bin", bin_name, "actual_qty"))
	new_sv = float(round_currency(current + flt(delta), ccy))
	payload = {"stock_value": new_sv}
	if abs(qty) > 1e-9:
		payload["valuation_rate"] = float(round_monetary_rate(new_sv / qty, ccy))
	elif abs(new_sv) <= 0.5:
		payload["valuation_rate"] = 0.0
	frappe.db.set_value("Bin", bin_name, payload, update_modified=False)


def reconcile_manufacture_pool_after_absorb_remirror(doc) -> int:
	"""After SLE→SED ABSORB remirror: close FG pool and reassert incoming SLEs.

	Full-warehouse Manufacture consume posts SLE from Bin.stock_value (Class A may
	differ from qty×integer rate). Remirroring that magnitude onto SED changes the
	outgoing pool; ``align_manufacture_finished_good_residual`` absorbs the delta
	into FG SED. FG SLE was posted from the pre-remirror pool and must be
	rewritten from SED.amount (document amount authority) with Bin follow-through.

	Returns the number of SLE rows rewritten.
	"""
	if not doc or getattr(doc, "doctype", None) != "Stock Entry":
		return 0
	if str(doc.purpose or "") not in DOCUMENT_AMOUNT_AUTHORITY_PURPOSES:
		return 0
	if not is_irr_company(doc.company):
		return 0

	from erpnext_extensions.iran_accounting.manufacture_rounding import (
		align_manufacture_finished_good_residual,
	)

	# Close the (possibly remirrored) outgoing pool into FG SED. Callers that
	# invoke patched ``set_total_incoming_outgoing_value`` will align again
	# idempotently afterward.
	align_manufacture_finished_good_residual(doc)

	for row in doc.get("items") or []:
		_persist_stock_entry_detail_economics(row)

	rewritten = 0
	sles = frappe.get_all(
		"Stock Ledger Entry",
		filters={
			"voucher_type": "Stock Entry",
			"voucher_no": doc.name,
			"is_cancelled": 0,
		},
		fields=[
			"name",
			"item_code",
			"warehouse",
			"company",
			"actual_qty",
			"stock_value_difference",
			"stock_value",
			"qty_after_transaction",
			"incoming_rate",
			"outgoing_rate",
			"valuation_rate",
			"voucher_detail_no",
			"voucher_type",
			"voucher_no",
			"is_cancelled",
			"batch_no",
			"serial_and_batch_bundle",
		],
	)
	for sle_row in sles:
		sle = frappe._dict(sle_row)
		prev = flt(sle.stock_value_difference)
		if not reassert_document_amount_authority_sle(sle):
			continue
		delta = flt(sle.stock_value_difference) - prev
		# Monetary-only write — never db_update an incomplete SLE mapping
		# (that cleared batch_no / serial_and_batch_bundle on 43765).
		frappe.db.set_value(
			"Stock Ledger Entry",
			sle.name,
			{
				"stock_value_difference": sle.stock_value_difference,
				"stock_value": sle.stock_value,
				"valuation_rate": sle.valuation_rate,
				"incoming_rate": sle.incoming_rate,
				"outgoing_rate": sle.outgoing_rate,
			},
			update_modified=False,
		)
		_adjust_bin_stock_value_for_sle_delta(sle, delta)
		rewritten += 1
	return rewritten


def reassert_document_amount_authority_sle(sle) -> bool:
	"""Restore Manufacture/Repack SLE movement from SED.amount after SABE qty×rate.

	Integer SABE localization sets ``SVD = qty × ROUND_HALF_UP(rate)``, which
	diverges from capitalization-aware ``SED.amount`` (additional_cost / LCV /
	intentional amount−rate×qty residual). The ledger contract requires
	``SLE.stock_value_difference == signed SED.amount``. Returns True when SLE
	was rewritten.
	"""
	if sle is None:
		return False
	company = sle.get("company") if hasattr(sle, "get") else getattr(sle, "company", None)
	if not company or not is_irr_company(company):
		return False
	voucher_type = sle.get("voucher_type") if hasattr(sle, "get") else getattr(sle, "voucher_type", None)
	voucher_no = sle.get("voucher_no") if hasattr(sle, "get") else getattr(sle, "voucher_no", None)
	detail_no = (
		sle.get("voucher_detail_no") if hasattr(sle, "get") else getattr(sle, "voucher_detail_no", None)
	)
	if voucher_type != "Stock Entry" or not voucher_no or not detail_no:
		return False
	if cint(sle.get("is_cancelled") if hasattr(sle, "get") else getattr(sle, "is_cancelled", 0)):
		return False
	purpose = frappe.db.get_value("Stock Entry", voucher_no, "purpose", **riv_read_cache())
	if str(purpose or "") not in DOCUMENT_AMOUNT_AUTHORITY_PURPOSES:
		return False

	row = frappe.db.get_value(
		"Stock Entry Detail",
		detail_no,
		[
			"qty",
			"transfer_qty",
			"basic_rate",
			"basic_amount",
			"additional_cost",
			"landed_cost_voucher_amount",
			"valuation_rate",
			"amount",
			"allow_zero_valuation_rate",
			"set_basic_rate_manually",
			"parent",
		],
		as_dict=True,
	)
	if not row:
		return False

	ccy = get_company_currency(company)
	actual_qty = flt(sle.get("actual_qty") if hasattr(sle, "get") else getattr(sle, "actual_qty", 0))
	magnitude = stock_entry_row_amount(row, company)
	movement = float(
		round_currency(
			signed_movement_from_row_amount(magnitude, actual_qty, sle=sle, row=row),
			ccy,
		)
	)
	prev = flt(
		sle.get("stock_value_difference")
		if hasattr(sle, "get")
		else getattr(sle, "stock_value_difference", 0)
	)
	if abs(prev - movement) <= 0.5:
		return False

	value_after = flt(sle.get("stock_value") if hasattr(sle, "get") else getattr(sle, "stock_value", 0))
	value_before = value_after - prev
	sle.stock_value_difference = movement
	sle.stock_value = float(round_currency(value_before + movement, ccy))
	qty = abs(actual_qty)
	rate = float(round_monetary_rate(abs(movement) / qty, ccy)) if qty > 1e-9 else 0.0
	sle.valuation_rate = rate
	if actual_qty > 0:
		sle.incoming_rate = rate
	elif actual_qty < 0:
		sle.outgoing_rate = rate
	qty_after = flt(
		sle.get("qty_after_transaction")
		if hasattr(sle, "get")
		else getattr(sle, "qty_after_transaction", 0)
	)
	if qty_after > 1e-9:
		sle.valuation_rate = float(
			round_monetary_rate(flt(sle.stock_value) / qty_after, ccy)
		)
	return True


def sync_native_outgoing_sed_into_memory_for_gl(doc) -> bool:
	"""Refresh in-memory SED (+ header totals) before Stock Entry inventory GL.

	Returns True when a native-outgoing Stock Entry was refreshed. Callers must
	invoke this before ``get_gl_entries`` so transfer / issue GL consumes the
	authoritative BatchNoValuation / SABB movement already persisted by
	``sync_irr_sle_from_stock_entry_row``, not stale draft SED amounts.

	Does not reverse or remake GL; does not invent Stock Adjustment.
	"""
	if not doc or getattr(doc, "doctype", None) != "Stock Entry":
		return False
	from erpnext_extensions.iran_accounting.domain.currency import is_irr_company

	if not is_irr_company(doc.company):
		return False

	refreshed = False
	if str(doc.purpose or "") in NATIVE_OUTGOING_STOCK_VALUATION_PURPOSES:
		refresh_native_outgoing_sed_from_db(doc)
		refreshed = True
	# Manufacture / Repack: SLE ABSORB may have rewritten DB SED while memory
	# still holds rate-first draft amounts — mirror SLE before inventory GL.
	if str(doc.purpose or "") in DOCUMENT_AMOUNT_AUTHORITY_PURPOSES:
		if refresh_sle_authoritative_sed_from_ledger(doc):
			refreshed = True

	if not refreshed:
		return False

	# Keep ZVT / balanced-transfer header gates coherent with refreshed rows.
	from erpnext_extensions.iran_accounting.stock_entry import align_zero_value_transfer_totals

	align_zero_value_transfer_totals(doc)
	if hasattr(doc, "set_total_incoming_outgoing_value"):
		doc.set_total_incoming_outgoing_value()
	return True


# Backward-compatible alias
irr_gl_movement_amount = gl_movement_from_row_only
