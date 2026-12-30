# Copyright (c) 2026, ERPNext Extensions contributors

from __future__ import annotations

import frappe
from frappe.utils import cint, flt

from erpnext_extensions.iran_accounting.manufacture_rounding import (
	align_manufacture_finished_good_residual,
	align_manufacture_finished_good_to_outgoing,
)
from erpnext_extensions.iran_accounting.qty_rate_amount import align_stock_entry_item_amounts
from erpnext_extensions.iran_accounting.domain.riv_valuation_guard import (
	assert_stock_entry_valuation_integrity,
)
from erpnext_extensions.iran_accounting.rounding import (
	get_company_currency,
	get_currency_precision,
	is_irr_company,
	round_currency,
	round_stock_entry_totals,
)
from erpnext_extensions.iran_accounting.scrap_costing import (
	apply_iran_manufacture_output_contract,
	permit_component_scrap_zero_valuation,
	permit_product_reject_zero_valuation,
	permit_scrap_zero_valuation,
)
from erpnext_extensions.iran_accounting.zero_value_transfer import ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES


def align_zero_value_transfer_totals(doc) -> None:
	"""For IRR internal transfers, collapse rounding-only incoming/outgoing mismatch."""
	if doc.doctype != "Stock Entry" or not is_irr_company(doc.company):
		return
	if doc.purpose not in ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES:
		return
	company_currency = get_company_currency(doc.company)
	precision = get_currency_precision(company_currency)
	inc = round_currency(doc.total_incoming_value, company_currency)
	out = round_currency(doc.total_outgoing_value, company_currency)
	if inc == out:
		doc.total_incoming_value = inc
		doc.total_outgoing_value = out
		doc.value_difference = 0
		return
	diff = abs(flt(inc) - flt(out))
	max_tol = 1 if precision == 0 else (1.0 / (10**precision))
	if diff <= max_tol:
		aligned = max(inc, out) if precision == 0 else max(inc, out)
		doc.total_incoming_value = aligned
		doc.total_outgoing_value = aligned
		doc.value_difference = 0


def before_validate_stock_entry(doc, method=None):
	from erpnext_extensions.iran_accounting.e2e_bootstrap import apply_stock_entry_site_defaults
	from erpnext_extensions.iran_accounting.stock_posting_order.prevention import (
		apply_production_posting_order,
	)

	apply_stock_entry_site_defaults(doc)
	# Early TVA stamp so validate-time bundle valuation can see fractional allow flags.
	if is_irr_company(doc.company):
		from erpnext_extensions.iran_accounting.domain.temporary_valuation_adjustment import (
			prepare_before_submit_bridge,
		)

		prepare_before_submit_bridge(doc)
	# Proven Job Card / Work Order dependents must post at least 1s after the
	# inbound that supplies them. Not a global Stock Entry timestamp patch.
	apply_production_posting_order(doc)
	# Unpriced scrap is otherwise rejected inside ERPNext's own validate(),
	# before the absorbed cost can be computed at all. See scrap_costing.
	permit_scrap_zero_valuation(doc)
	# COMPONENT_SCRAP with an already-issued rate (re-save / Target Warehouse
	# change): Temporary Zero-Valuation Bridge so Core t_warehouse VR cannot
	# throw before apply_component_scrap_issued_rates. See scrap_costing.
	permit_component_scrap_zero_valuation(doc)
	# Qualifying stage-equivalent Co/By-Product / Additional FG: same pattern —
	# survive Core Valuation Rate Missing so allocate_stage_output_cost can run.
	from erpnext_extensions.iran_accounting.manufacture_stage_costing import (
		permit_stage_equivalent_zero_valuation,
	)

	permit_stage_equivalent_zero_valuation(doc)
	# Narrow MAIN_PRODUCT_REJECT bridge (rows present at this hook). Late-added
	# Scrap from Server Scripts is re-permitted at StockEntry.validate start.
	permit_product_reject_zero_valuation(doc)


def apply_irr_manufacture_economic_finalize(doc) -> None:
	"""Canonical Manufacture/IRR row finalize — order is load-bearing.

	1. Rate-first integer IRR composition (qty × integer rate + capitalization)
	2. Iran Manufacture output contract (component scrap + FG pool residual)
	3. Manufacture FG residual / capitalization polish

	Never run (1) after (2): rate-first rewrite destroys a valid Manufacture
	residual and then the ledger contract rejects the voucher after SLE/GL
	were already posted from the residual amounts (v5.3.30 / MAT-STE-2026-37736).
	"""
	align_stock_entry_item_amounts(doc)
	apply_iran_manufacture_output_contract(doc)
	align_manufacture_finished_good_residual(doc)


def validate_stock_entry(doc, method=None):
	from erpnext_extensions.iran_accounting.e2e_bootstrap import apply_stock_entry_site_defaults

	apply_stock_entry_site_defaults(doc)
	# Purpose-scoped: Material Transfer and Manufacture only. Runs for every
	# company, and before the IRR early return, so a negative cost row cannot
	# be saved or submitted on those two purposes.
	from erpnext_extensions.iran_accounting.domain.negative_additional_cost import (
		assert_no_negative_additional_cost,
	)

	assert_no_negative_additional_cost(doc)
	# Manufacturing Dimension Uniformity is enforced only in before_submit_stock_entry
	# so Manufacture / MTfM Draft Save can persist for manual dimension correction.
	if not is_irr_company(doc.company):
		return
	# v5.5.45: stamp Temporary Valuation Adjustment eligibility before Core validate
	# may create Serial/Batch bundles (runs before before_submit on submit path).
	from erpnext_extensions.iran_accounting.domain.temporary_valuation_adjustment import (
		prepare_before_submit_bridge,
	)

	prepare_before_submit_bridge(doc)
	# Totals polish sits between rate-first align and Manufacture residual restore
	# so header figures use integer row components before pool absorption.
	align_stock_entry_item_amounts(doc)
	round_stock_entry_totals(doc)
	# Runs after the controller's validate(), so the consumed rows are priced and
	# the cost pool is real. Must precede the residual alignment, which reads the
	# scrap amounts produced here. Same helper as RIV L1.
	apply_iran_manufacture_output_contract(doc)
	align_manufacture_finished_good_residual(doc)
	from erpnext_extensions.iran_accounting.historical_stock.runtime_guard import (
		assert_outgoing_rates_not_silently_zeroed,
	)

	assert_outgoing_rates_not_silently_zeroed(doc)
	assert_stock_entry_valuation_integrity(doc)
	from erpnext_extensions.iran_accounting.domain.irr_rounding_residual import (
		assert_round_off_ready_if_needed,
	)

	assert_round_off_ready_if_needed(doc)
	from erpnext_extensions.iran_accounting.domain.stock_entry_prevention import (
		run_validate_prevention_guards,
	)

	run_validate_prevention_guards(doc)


def before_submit_stock_entry(doc, method=None):
	from erpnext_extensions.iran_accounting.manufacturing_dimension.guard import (
		validate_manufacturing_dimension_uniformity,
	)
	from erpnext_extensions.iran_accounting.stock_posting_order.prevention import (
		apply_production_posting_order,
	)

	# Authoritative manufacturing Department/Cost Center uniformity (MTfM / Manufacture).
	validate_manufacturing_dimension_uniformity(doc)

	# Re-check immediately before write so concurrent dependents cannot share T+1.
	apply_production_posting_order(doc)
	frappe.flags.stock_entry_before_submit = True
	try:
		# validate_stock_entry already rejects a negative Additional Cost row
		# for Material Transfer and Manufacture, including on this submit path.
		validate_stock_entry(doc, method)
		from erpnext_extensions.iran_accounting.historical_stock.runtime_guard import (
			assert_outgoing_rates_not_silently_zeroed,
		)

		assert_outgoing_rates_not_silently_zeroed(doc)
	finally:
		frappe.flags.stock_entry_before_submit = False
	if not is_irr_company(doc.company):
		return
	if hasattr(doc, "set_total_incoming_outgoing_value"):
		doc.set_total_incoming_outgoing_value()
	align_manufacture_finished_good_residual(doc)
	align_zero_value_transfer_totals(doc)
	from erpnext_extensions.iran_accounting.domain.irr_rounding_residual import (
		assert_round_off_ready_if_needed,
	)

	assert_round_off_ready_if_needed(doc)
	from erpnext_extensions.iran_accounting.domain.stock_entry_prevention import (
		run_before_submit_prevention_guards,
	)

	run_before_submit_prevention_guards(doc)


def on_submit_stock_entry(doc, method=None):
	if not is_irr_company(doc.company):
		return
	# ERPNext may rewrite row rates from moving-average floats after before_submit.
	# Re-finalize with the SAME order as validate: rate-first → Manufacture contract
	# → residual. Persist must converge to the residual amounts SLE already used.
	apply_irr_manufacture_economic_finalize(doc)
	# process_sle may have realigned native Material Issue / Transfer SED rates in DB
	# to match BatchNoValuation/SABB. Refresh memory so db_update cannot re-poison.
	# Manufacture/Repack ABSORB: SLE warehouse-clear is authoritative — re-mirror
	# after rate-first finalize so qty×rate cannot overwrite SLE amounts (43536).
	from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
		refresh_native_outgoing_sed_from_db,
		refresh_sle_authoritative_sed_from_ledger,
	)

	refresh_native_outgoing_sed_from_db(doc)
	refresh_sle_authoritative_sed_from_ledger(doc)
	align_zero_value_transfer_totals(doc)
	if hasattr(doc, "set_total_incoming_outgoing_value"):
		doc.set_total_incoming_outgoing_value()
	assert_stock_entry_valuation_integrity(doc)
	for row in doc.get("items") or []:
		row.db_update()
	header_update = {
		"total_incoming_value": doc.total_incoming_value,
		"total_outgoing_value": doc.total_outgoing_value,
		"value_difference": doc.value_difference,
	}
	if doc.get("custom_manufacturing_costing_contract_version"):
		header_update["custom_manufacturing_costing_contract_version"] = doc.get(
			"custom_manufacturing_costing_contract_version"
		)
	doc.db_set(header_update, update_modified=False)
	# v5.5.45/46 Temporary Valuation Bridge + native-transfer GL sync:
	# make_gl_entries already refreshed SED into memory before posting GL (5.5.46).
	# Persist TVA audit rows and enforce ledger contract here.
	from erpnext_extensions.iran_accounting.domain.temporary_valuation_adjustment import (
		apply_on_submit_bridge,
	)

	apply_on_submit_bridge(doc)
	from erpnext_extensions.iran_accounting.domain.stock_entry_ledger_contract import (
		enforce_stock_entry_ledger_contract,
	)

	enforce_stock_entry_ledger_contract(doc.name, doc.company, raise_on_fail=True)


def persist_irr_stock_entry_header_and_rows(doc) -> None:
	"""Persist IRR-aligned row economics and header totals (submit / LCV / RIV)."""
	if not is_irr_company(doc.company):
		return
	if doc.purpose == "Manufacture":
		apply_irr_manufacture_economic_finalize(doc)
	else:
		align_stock_entry_item_amounts(doc)
		if doc.purpose == "Repack":
			align_manufacture_finished_good_residual(doc)
	align_zero_value_transfer_totals(doc)
	if hasattr(doc, "set_total_incoming_outgoing_value"):
		doc.set_total_incoming_outgoing_value()
	for row in doc.get("items") or []:
		row_update = {
			"basic_rate": row.basic_rate,
			"basic_amount": row.get("basic_amount"),
			"amount": row.amount,
			"valuation_rate": row.valuation_rate,
			"additional_cost": row.get("additional_cost"),
			"landed_cost_voucher_amount": row.get("landed_cost_voucher_amount"),
		}
		# Persist valuation policy tokens when Iran cleared a failed Core
		# Valuation Rate auto-default so RIV cannot re-exclude the row.
		row_update["valuation_type"] = row.get("valuation_type") or ""
		row_update["allow_zero_valuation_rate"] = cint(row.get("allow_zero_valuation_rate") or 0)
		row_update["set_basic_rate_manually"] = cint(row.get("set_basic_rate_manually") or 0)
		for field in (
			"custom_output_class",
			"custom_output_equivalent_factor",
			"custom_physical_conversion",
			"custom_equivalent_qty",
			"custom_common_uom",
			"custom_parent_co_product",
		):
			if row.get(field) not in (None, ""):
				row_update[field] = row.get(field)
		frappe.db.set_value(
			"Stock Entry Detail",
			row.name,
			row_update,
			update_modified=False,
		)
	header_update = {
		"total_incoming_value": doc.total_incoming_value,
		"total_outgoing_value": doc.total_outgoing_value,
		"value_difference": doc.value_difference,
	}
	if doc.get("custom_manufacturing_costing_contract_version"):
		header_update["custom_manufacturing_costing_contract_version"] = doc.get(
			"custom_manufacturing_costing_contract_version"
		)
	doc.db_set(header_update, update_modified=False)


def on_cancel_stock_entry(doc, method=None):
	"""Mark Temporary Valuation Adjustment rows cancelled (Phase 1 does not reverse SA history)."""
	if not is_irr_company(doc.company):
		return
	from erpnext_extensions.iran_accounting.domain.temporary_valuation_adjustment import (
		mark_adjustments_cancelled,
	)

	mark_adjustments_cancelled(doc.name)


def on_submit_landed_cost_voucher(doc, method=None):
	"""After LCV capitalizes into Stock Entry rows, refresh IRR header totals.

	ERPNext updates Stock Entry Detail amounts/LCV fields but may leave
	total_incoming_value / value_difference stale until a later RIV.
	"""
	for row in doc.get("purchase_receipts") or []:
		if row.receipt_document_type != "Stock Entry" or not row.receipt_document:
			continue
		company = frappe.db.get_value("Stock Entry", row.receipt_document, "company")
		if not company or not is_irr_company(company):
			continue
		se = frappe.get_doc("Stock Entry", row.receipt_document)
		persist_irr_stock_entry_header_and_rows(se)


def before_gl_preview_stock_entry(doc, method=None):
	if doc.doctype != "Stock Entry":
		return
	if hasattr(doc, "calculate_rate_and_amount"):
		doc.calculate_rate_and_amount(reset_outgoing_rate=False, raise_error_if_no_rate=False)
	if is_irr_company(doc.company) and hasattr(doc, "set_total_incoming_outgoing_value"):
		doc.set_total_incoming_outgoing_value()
	round_stock_entry_totals(doc)
	align_manufacture_finished_good_residual(doc)
	align_zero_value_transfer_totals(doc)


def _restore_closed_manufacture_contract_after_core_rates(doc) -> None:
	"""Re-apply Iran manufacture allocation after Core ``set_basic_rate``.

	On submit, ``StockEntry.validate`` → ``calculate_rate_and_amount`` rewrites
	every finished row as ``outgoing / row_qty`` (Core multi-FG double
	capitalization). That destroys a previously closed SAME_ITEM_MULTI_FG /
	STAGE_CO / OUTPUT_FAMILY plan. Restore contract economics before residual
	polish / header totals so R1 does not fire on the corrupted Core amounts.
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return
	from erpnext_extensions.iran_accounting.manufacture_output_contract import (
		STRATEGY_SAME_ITEM_MULTI_FG,
		STRATEGY_SAME_ITEM_OUTPUT_FAMILY,
		STRATEGY_STAGE_CO,
		get_allocation_owner,
		is_allocation_closed,
	)

	if not is_allocation_closed(doc):
		return
	owner = get_allocation_owner(doc)
	if owner not in (
		STRATEGY_SAME_ITEM_MULTI_FG,
		STRATEGY_SAME_ITEM_OUTPUT_FAMILY,
		STRATEGY_STAGE_CO,
	):
		return
	apply_iran_manufacture_output_contract(doc)


def _stock_entry_sle_already_posted(doc) -> bool:
	"""True once Stock Ledger Entries exist for this voucher (post update_stock_ledger)."""
	if not doc or not doc.get("name"):
		return False
	return bool(
		frappe.db.exists(
			"Stock Ledger Entry",
			{
				"voucher_type": "Stock Entry",
				"voucher_no": doc.name,
				"is_cancelled": 0,
			},
		)
	)


def patched_set_total_incoming_outgoing_value(self):
	"""IRR-aware totals; bound to Stock Entry when monkey patches apply.

	After SLE is posted, only refresh header sums from current row amounts.
	Re-running STAGE_CO restore / FG residual here rewrites SED away from the
	SLE↔SED mirror (MAT-STE-2026-44477: FG amount −981 after ABSORB remirror).
	"""
	if not is_irr_company(self.company):
		if _original_set_total_incoming_outgoing_value:
			return _original_set_total_incoming_outgoing_value(self)
		return

	sle_posted = _stock_entry_sle_already_posted(self)
	if not sle_posted:
		_restore_closed_manufacture_contract_after_core_rates(self)

	self.total_incoming_value = self.total_outgoing_value = 0.0
	for d in self.get("items"):
		if d.t_warehouse:
			self.total_incoming_value += flt(d.amount)
		if d.s_warehouse:
			self.total_outgoing_value += flt(d.amount)

	# Do not round summed totals — rows are already IRR integers.
	self.value_difference = flt(self.total_incoming_value) - flt(self.total_outgoing_value)
	if not sle_posted:
		align_manufacture_finished_good_residual(self)
		align_zero_value_transfer_totals(self)


_original_set_total_incoming_outgoing_value = None
