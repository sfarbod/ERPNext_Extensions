# Copyright (c) 2026, ERPNext Extensions contributors
"""v5.3.3 equivalent-unit Stage Output costing for Manufacture.

Component Scrap is priced elsewhere (issued rate). This module allocates the
remaining material pool and operating cost across MAIN_FG, MAIN_PRODUCT_REJECT,
CO_PRODUCT and CO_PRODUCT_REJECT using a common equivalent unit.

v5.5.43: zero MAIN_FG is allowed when stage-participating outputs exist. The
allocation residual share lands on the highest equivalent-qty participant
(stable-key tie-break). Multiple MAIN_FG still fails closed. Independent
(finance-excluded) secondaries never absorb the stage pool.

Rate-authoritative IRR composition (v5.5.43 correction): each stage row sets
``basic_rate = ROUND_HALF_UP(allocated_material / qty)`` and
``basic_amount = qty × basic_rate``. Pool leftover after composition posts as
native Stock Entry ``value_difference`` → Stock Adjustment (TYPE C). Hidden R2
amount residuals are not allowed on STAGE_CO outputs.
"""

from __future__ import annotations

from collections import Counter, defaultdict

import frappe
from frappe import _
from frappe.utils import cint, flt

from erpnext_extensions.iran_accounting.domain.currency import (
	integer_valuation_rate_from_amount,
	round_monetary_rate,
	round_row_amount_financial,
)
from erpnext_extensions.iran_accounting.rounding import (
	get_company_currency,
	is_irr_company,
	round_currency,
)
from erpnext_extensions.iran_accounting.scrap_costing import (
	CLASS_BULK_SCRAP,
	CLASS_CO_PRODUCT,
	CLASS_CO_PRODUCT_REJECT,
	CLASS_COMPONENT_SCRAP,
	CLASS_MAIN_FG,
	CLASS_MAIN_PRODUCT_REJECT,
	CLASS_OTHER_OUTPUT,
	LEGACY_MANUFACTURE_COSTING_CONTRACT_VERSION,
	MANUFACTURE_COSTING_CONTRACT_VERSION,
	STAGE_SECONDARY_TYPES,
	_capitalized,
	_is_incoming,
	_is_source_only,
	_row_label,
	_restore_finished_good_as_residual,
	_row_qty,
	classify_manufacture_outputs,
	secondary_item_type_of,
)

CONTRACT_VERSION_FIELD = "custom_manufacturing_costing_contract_version"
OUTPUT_CLASS_FIELD = "custom_output_class"
PHYSICAL_CONV_FIELD = "custom_physical_conversion"
EQUIV_FACTOR_FIELD = "custom_output_equivalent_factor"
EQUIV_QTY_FIELD = "custom_equivalent_qty"
COMMON_UOM_FIELD = "custom_common_uom"
PARENT_CO_PRODUCT_FIELD = "custom_parent_co_product"
# In-memory only: marks a row that before_validate bridged past Core Valuation Rate.
STAGE_EQUIV_BRIDGE_FLAG = "_iran_stage_equivalent_bridge"


def uses_v533_contract(doc) -> bool:
	"""Drafts adopt current manufacture contract; submitted historical need a stamp.

	Accepts legacy ``5.3.3`` and every later manufacture stamp (``5.3.34``,
	``5.3.35``, …) so RIV of older stamped vouchers still runs the contract.
	"""
	from erpnext_extensions.iran_accounting.domain.manufacture_irr_residual import (
		_version_at_least,
	)

	version = str(doc.get(CONTRACT_VERSION_FIELD) or "").strip()
	if version:
		if version == LEGACY_MANUFACTURE_COSTING_CONTRACT_VERSION:
			return True
		return _version_at_least(version, LEGACY_MANUFACTURE_COSTING_CONTRACT_VERSION)
	if cint(doc.get("docstatus")) >= 1 and not version:
		return False
	return True


def stamp_contract_version(doc) -> None:
	"""Stamp the current manufacture costing contract on drafts only.

	Submitted documents keep their existing stamp so historical RIV remains
	era-deterministic (5.3.3 leftover-in-ac vs 5.3.34+ TYPE C → SA).

	Uses persisted DB docstatus because submit sets in-memory docstatus=1 early.
	"""
	from erpnext_extensions.iran_accounting.domain.manufacture_irr_residual import (
		_persisted_docstatus,
	)

	if _persisted_docstatus(doc) == 1:
		return
	_set_field(doc, CONTRACT_VERSION_FIELD, MANUFACTURE_COSTING_CONTRACT_VERSION)


def _set_field(obj, field: str, value) -> None:
	if hasattr(obj, "set"):
		try:
			obj.set(field, value)
			return
		except Exception:
			pass
	setattr(obj, field, value)


def _is_finance_excluded(row) -> bool:
	"""Independent secondaries keep their own rate and never share the stage pool."""
	valuation_type = row.get("valuation_type")
	if valuation_type == "Valuation Rate":
		return True
	if valuation_type == "Manual" and cint(row.get("set_basic_rate_manually")):
		return True
	if valuation_type == "% of Component Cost" and row.get("bom_secondary_item"):
		return True
	return False


def _has_explicit_independent_valuation_policy(row) -> bool:
	"""User/business chose an independent rate path — never bridge or stage-override.

	Distinct from Core's empty→``Valuation Rate`` auto-default for bomless secondaries.
	"""
	valuation_type = (row.get("valuation_type") or "").strip()
	if valuation_type == "Valuation Rate":
		return True
	if valuation_type == "Manual":
		return True
	if valuation_type == "% of Component Cost":
		return True
	if cint(row.get("set_basic_rate_manually")):
		return True
	return False


def normalize_equivalent_factor(raw) -> float | None:
	"""Map stored Float factor to domain semantics.

	Frappe persists unset optional Float fields as ``0.0`` (Custom Field default
	is None; DB/ORM still serialise blank as zero). Site data has zero positive
	factors and thousands of literal ``0.0`` rows — treat ``0`` as UNSET, never
	as an explicit economic multiplier. Non-zero values (including invalid
	negatives) stay explicit so ``equivalent_qty_for_row`` can fail closed.
	"""
	if raw in (None, ""):
		return None
	value = flt(raw)
	if value == 0:
		return None
	return value


def _secondary_originates_from_manufacture(doc, row) -> bool:
	"""Prove the secondary is a Job Card / BOM manufacturing output. Fail closed.

	Historical Repair may set ``doc._iran_historical_stage_repair`` when the SE
	row already carries a stage secondary type and the business equal-rate /
	stage-equivalent contract must run without requiring a live JC pair
	(submitted historical vouchers often diverge from JC secondary tables).

	Once a row already carries a stage ``custom_output_class`` under a stamped
	v5.3.3+ contract, RIV may re-enter the stage pool without re-proving JC
	origin (era-deterministic replay of the snapshotted classification).
	"""
	item = row.get("item_code")
	stype = secondary_item_type_of(row)
	if not item or stype not in STAGE_SECONDARY_TYPES:
		return False
	if getattr(doc, "_iran_historical_stage_repair", False):
		return True
	out_class = str(row.get(OUTPUT_CLASS_FIELD) or "").strip()
	if out_class in (CLASS_CO_PRODUCT, CLASS_CO_PRODUCT_REJECT) and uses_v533_contract(doc):
		return True
	job_card = doc.get("job_card")
	if job_card:
		if frappe.db.exists(
			"Job Card Secondary Item",
			{
				"parent": job_card,
				"item_code": item,
				"secondary_item_type": stype,
			},
		):
			return True
		bom_ref = row.get("bom_secondary_item")
		if bom_ref and frappe.db.exists("BOM Secondary Item", bom_ref):
			bom_type = frappe.db.get_value("BOM Secondary Item", bom_ref, "secondary_item_type")
			return bom_type == stype
		return False
	bom_ref = row.get("bom_secondary_item")
	if not bom_ref:
		return False
	bom_type = frappe.db.get_value("BOM Secondary Item", bom_ref, "secondary_item_type")
	return bom_type == stype


def clear_core_vr_auto_default_for_zero_byproduct(doc, row) -> bool:
	"""Clear Core ``Valuation Rate`` auto-default on a zero-rate stage By-Product.

	A zero ``basic_rate`` after Core VR lookup proves the independent path did
	not resolve an economic rate. Clearing VR lets the stage pool price the row
	at the same equivalent-unit rate as MAIN_FG (v5.3.35 contract).

	Allowed when:
	- historical-stage repair flag is set, or
	- the row already carries a stage bridge mark, or
	- the row already has a snapshotted stage ``custom_output_class`` under a
	  stamped v5.3.3+ contract (RIV replay must not re-exclude the row).
	"""
	vt = (row.get("valuation_type") or "").strip()
	if vt != "Valuation Rate" or flt(row.get("basic_rate")) > 0:
		return False
	out_class = str(row.get(OUTPUT_CLASS_FIELD) or "").strip()
	# Product Reject / Component Scrap must never be stage-bridged. Historical
	# repair sets ``_iran_historical_stage_repair`` for the whole voucher; that
	# flag alone must not steal Scrap rows into STAGE_EQUIV_BRIDGE_FLAG.
	from erpnext_extensions.iran_accounting.scrap_costing import (
		CLASS_BULK_SCRAP,
		CLASS_COMPONENT_SCRAP,
		CLASS_MAIN_PRODUCT_REJECT,
		is_product_reject_bridge_candidate,
		secondary_item_type_of,
	)

	if out_class in (CLASS_MAIN_PRODUCT_REJECT, CLASS_COMPONENT_SCRAP, CLASS_BULK_SCRAP):
		return False
	if secondary_item_type_of(row) == "Scrap":
		return False
	if is_product_reject_bridge_candidate(doc, row):
		return False
	allowed = (
		getattr(doc, "_iran_historical_stage_repair", False)
		or getattr(row, STAGE_EQUIV_BRIDGE_FLAG, False)
		or (
			out_class in (CLASS_CO_PRODUCT, CLASS_CO_PRODUCT_REJECT)
			and uses_v533_contract(doc)
		)
	)
	if not allowed:
		return False
	# Historical repair may clear Core VR on stage secondaries only.
	if getattr(doc, "_iran_historical_stage_repair", False) and not (
		getattr(row, STAGE_EQUIV_BRIDGE_FLAG, False)
		or out_class in (CLASS_CO_PRODUCT, CLASS_CO_PRODUCT_REJECT)
		or secondary_item_type_of(row) in STAGE_SECONDARY_TYPES
	):
		return False
	_set_field(row, "valuation_type", None)
	if cint(row.get("set_basic_rate_manually")):
		_set_field(row, "set_basic_rate_manually", 0)
	row.allow_zero_valuation_rate = 1
	setattr(row, STAGE_EQUIV_BRIDGE_FLAG, True)
	return True


def is_stage_equivalent_output_candidate(doc, row) -> bool:
	"""Fail-closed predicate: row is intended for Iran equivalent-output stage costing.

	Does **not** mean every By-Product is equivalent FG output. Requires Manufacture
	purpose, IRR contract, stage secondary type, manufacturing origin, valid qty,
	and no explicit independent valuation policy. Equivalence economics themselves
	are still proven later by :func:`allocate_stage_output_cost`.
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return False
	if not is_irr_company(doc.company):
		return False
	if not uses_v533_contract(doc):
		return False
	if not _is_incoming(row):
		return False
	if _row_qty(row) <= 0:
		return False
	if secondary_item_type_of(row) not in STAGE_SECONDARY_TYPES:
		return False
	if _has_explicit_independent_valuation_policy(row):
		return False
	if not _secondary_originates_from_manufacture(doc, row):
		return False
	return True


def permit_stage_equivalent_zero_valuation(doc, method=None) -> None:
	"""before_validate bridge: let qualifying stage outputs survive Core VR check.

	Does **not** assign the economic rate. Marks the row so Core's bomless
	``Valuation Rate`` default can be cleared before
	:func:`allocate_stage_output_cost` runs.

	``allow_zero_valuation_rate`` is set even when a prior Draft already carries a
	stage rate: on re-save/submit Core ``set_bomless`` re-defaults empty→VR and
	``is_costed_out_of_finished_item`` would otherwise call ``get_valuation_rate``
	and throw. With allow_zero, Core may temporarily zero the row; Iran allocation
	restores the real rate and :func:`assert_bridged_stage_outputs_priced` fails
	closed if it cannot.
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return
	if not is_irr_company(doc.company):
		return
	for row in doc.get("items") or []:
		# Replay path: clear failed Core VR on already-classified stage outputs
		# before the candidate predicate so RIV can re-enter the stage pool.
		clear_core_vr_auto_default_for_zero_byproduct(doc, row)
		if not is_stage_equivalent_output_candidate(doc, row):
			continue
		setattr(row, STAGE_EQUIV_BRIDGE_FLAG, True)
		row.allow_zero_valuation_rate = 1


def clear_core_auto_valuation_for_stage_bridge(doc) -> None:
	"""Undo Core bomless ``Valuation Rate`` auto-default on bridged stage rows.

	Must run after Core ``validate`` and before finance-exclusion / allocation so
	Core's empty→VR fallback cannot steal a qualifying output from the stage pool.
	"""
	for row in doc.get("items") or []:
		clear_core_vr_auto_default_for_zero_byproduct(doc, row)
		if not getattr(row, STAGE_EQUIV_BRIDGE_FLAG, False):
			continue
		if (row.get("valuation_type") or "").strip() == "Valuation Rate":
			_set_field(row, "valuation_type", None)
			if cint(row.get("set_basic_rate_manually")):
				_set_field(row, "set_basic_rate_manually", 0)


def assert_bridged_stage_outputs_priced(doc) -> None:
	"""Fail closed if the bridge allowed Core through but stage allocation did not price."""
	for row in doc.get("items") or []:
		if not getattr(row, STAGE_EQUIV_BRIDGE_FLAG, False):
			continue
		if flt(row.get("basic_rate")) <= 0 or flt(row.get("basic_amount")) <= 0:
			frappe.throw(
				_(
					"{0}: stage-equivalent output was not priced by Iran stage "
					"allocator; temporary Core bridge value must not reach the ledger."
				).format(_row_label(row)),
				frappe.ValidationError,
			)
		row.allow_zero_valuation_rate = 0


def _class_of(row, classified) -> str:
	for name in (
		CLASS_MAIN_FG,
		CLASS_MAIN_PRODUCT_REJECT,
		CLASS_CO_PRODUCT,
		CLASS_CO_PRODUCT_REJECT,
		CLASS_COMPONENT_SCRAP,
		CLASS_BULK_SCRAP,
		CLASS_OTHER_OUTPUT,
	):
		if row in classified[name]:
			return name
	return CLASS_OTHER_OUTPUT


def snapshot_output_classification(doc, classified=None) -> dict:
	classified = classified or classify_manufacture_outputs(doc)
	for name, rows in classified.items():
		for row in rows:
			_set_field(row, OUTPUT_CLASS_FIELD, name)
	return classified


def snapshot_equivalent_factors_from_sources(doc) -> None:
	"""Copy JC / BOM equivalent factors onto SE rows when the row has none."""
	if cint(doc.get("docstatus")) >= 1:
		return
	by_item: dict[tuple[str | None, str | None], float] = {}
	job_card = doc.get("job_card")
	if job_card:
		for row in frappe.get_all(
			"Job Card Secondary Item",
			filters={"parent": job_card},
			fields=["item_code", "secondary_item_type", EQUIV_FACTOR_FIELD],
		):
			factor = row.get(EQUIV_FACTOR_FIELD)
			if factor not in (None, "") and flt(factor) > 0:
				by_item[(row.secondary_item_type, row.item_code)] = flt(factor)

	for row in doc.get("items") or []:
		if not _is_incoming(row):
			continue
		if _explicit_factor(row) is not None:
			continue
		key = (secondary_item_type_of(row), row.get("item_code"))
		if key in by_item:
			_set_field(row, EQUIV_FACTOR_FIELD, by_item[key])
			continue
		bom_ref = row.get("bom_secondary_item")
		if not bom_ref:
			continue
		factor = frappe.db.get_value("BOM Secondary Item", bom_ref, EQUIV_FACTOR_FIELD)
		if factor not in (None, "") and flt(factor) > 0:
			_set_field(row, EQUIV_FACTOR_FIELD, flt(factor))


def validate_job_card_secondary_match(doc) -> None:
	"""Job Card Co/By-Product / Additional FG must match the Manufacture rows."""
	if doc.doctype != "Stock Entry" or doc.purpose != "Manufacture":
		return
	if cint(doc.get("docstatus")) >= 1:
		return
	job_card = doc.get("job_card")
	if not job_card:
		return

	jc_rows = frappe.get_all(
		"Job Card Secondary Item",
		filters={"parent": job_card},
		fields=["item_code", "secondary_item_type", "idx"],
		order_by="idx",
	)
	jc_pairs = [
		(row.secondary_item_type, row.item_code)
		for row in jc_rows
		if row.secondary_item_type in STAGE_SECONDARY_TYPES and row.item_code
	]
	se_pairs = []
	se_rows = []
	for row in doc.get("items") or []:
		stype = secondary_item_type_of(row)
		if stype in STAGE_SECONDARY_TYPES and _is_incoming(row):
			se_pairs.append((stype, row.get("item_code")))
			se_rows.append(row)

	if not jc_pairs and not se_pairs:
		return
	if Counter(jc_pairs) == Counter(se_pairs):
		return

	jc_items_by_type = defaultdict(list)
	jc_type_by_item = {}
	for stype, item in jc_pairs:
		jc_items_by_type[stype].append(item)
		jc_type_by_item[item] = stype

	for row in se_rows:
		stype = secondary_item_type_of(row)
		item = row.get("item_code")
		if (stype, item) in jc_pairs:
			continue
		if item in jc_type_by_item and jc_type_by_item[item] != stype:
			frappe.throw(
				_(
					"Job Card {0} defines {1} {2}, but Manufacture Stock Entry {3} "
					"contains {2} as {4}. Correct the Job Card / Stock Entry secondary "
					"output before submission."
				).format(job_card, jc_type_by_item[item], item, _row_label(row), stype),
				frappe.ValidationError,
			)
		expected_item = jc_items_by_type[stype][0] if jc_items_by_type[stype] else _("(none)")
		frappe.throw(
			_(
				"Job Card {0} defines {1} {2}, but Manufacture Stock Entry {3} contains {4}. "
				"Correct the Job Card / Stock Entry secondary output before submission."
			).format(job_card, stype or _("secondary item"), expected_item, _row_label(row), item),
			frappe.ValidationError,
		)

	expected = ", ".join(f"{stype} {item}" for stype, item in jc_pairs) or _("(none)")
	actual = ", ".join(f"{stype} {item}" for stype, item in se_pairs) or _("(none)")
	frappe.throw(
		_(
			"Job Card {0} defines {1}, but this Manufacture Stock Entry has {2}. "
			"Correct the Job Card / Stock Entry secondary output before submission."
		).format(job_card, expected, actual),
		frappe.ValidationError,
	)


def _item_stock_uom(row) -> str | None:
	return row.get("stock_uom") or (
		frappe.db.get_value("Item", row.get("item_code"), "stock_uom") if row.get("item_code") else None
	)


def _item_uom_factor(item_code: str, uom: str) -> float | None:
	if not item_code or not uom:
		return None
	factor = frappe.db.get_value(
		"UOM Conversion Detail",
		{"parent": item_code, "parenttype": "Item", "uom": uom},
		"conversion_factor",
	)
	if factor in (None, ""):
		return None
	return flt(factor)


def _reachable_uoms(item_code: str, stock_uom: str | None) -> set[str]:
	uoms: set[str] = set()
	if stock_uom:
		uoms.add(stock_uom)
	if not item_code:
		return uoms
	for uom in frappe.get_all(
		"UOM Conversion Detail",
		filters={"parent": item_code, "parenttype": "Item"},
		pluck="uom",
	):
		if uom:
			uoms.add(uom)
	return uoms


def resolve_common_uom(stage_rows) -> str | None:
	sets: list[set[str]] = []
	for row in stage_rows:
		stock_uom = _item_stock_uom(row)
		reachable = _reachable_uoms(row.get("item_code"), stock_uom)
		if not reachable:
			return None
		sets.append(reachable)
	if not sets:
		return None
	common = set.intersection(*sets)
	if not common:
		return None
	non_fg_stock = {
		_item_stock_uom(row)
		for row in stage_rows
		if not row.get("is_finished_item") and _item_stock_uom(row) in common
	}
	if len(non_fg_stock) == 1:
		return next(iter(non_fg_stock))
	if non_fg_stock:
		return sorted(uom for uom in non_fg_stock if uom)[0]
	return sorted(common)[0]


def physical_conversion_to_common(row, common_uom: str | None) -> float | None:
	if not common_uom:
		return None
	stock_uom = _item_stock_uom(row)
	if stock_uom == common_uom:
		return 1.0
	factor = _item_uom_factor(row.get("item_code"), common_uom)
	if factor and factor > 0:
		# Approved site convention: conversion_factor on the common UOM is
		# common units per 1 stock UOM (1 BOX(2pfs) → 2 سرنگ).
		return factor
	return None


def _explicit_factor(row) -> float | None:
	return normalize_equivalent_factor(row.get(EQUIV_FACTOR_FIELD))


def _snapshotted_physical(row) -> float | None:
	raw = row.get(PHYSICAL_CONV_FIELD)
	if raw in (None, ""):
		return None
	value = flt(raw)
	return value if value > 0 else None


def set_reference_factor(stage_rows, reference_items) -> None:
	"""Without a common UOM the finished good is the unit the other factors are stated in, so it is 1.

	Only when every other output has its own factor: one that has none is still refused.
	"""
	reference = [row for row in stage_rows if row.get("item_code") in reference_items]
	others = [row for row in stage_rows if row.get("item_code") not in reference_items]
	if not reference or not others or any(_explicit_factor(row) is None for row in others):
		return
	for row in reference:
		if _explicit_factor(row) is None:
			_set_field(row, EQUIV_FACTOR_FIELD, 1.0)


def _has_complete_equivalence_snapshot(stage_rows) -> bool:
	return all(_snapshotted_physical(row) is not None and _explicit_factor(row) is not None for row in stage_rows)


def equivalent_qty_for_row(
	row, common_uom: str | None, *, require_physical: bool
) -> tuple[float, float, float]:
	"""Return (equivalent_qty, physical_conversion, explicit_factor)."""
	stock_qty = _row_qty(row)
	physical = _snapshotted_physical(row)
	if physical is None:
		physical = physical_conversion_to_common(row, common_uom) if common_uom else None
	explicit = _explicit_factor(row)
	if physical is None:
		if require_physical or explicit is None:
			frappe.throw(
				_(
					"{0}: cannot convert {1} ({2}) to a common equivalent unit. "
					"Add a UOM conversion or a positive output equivalent factor. "
					"1:1 is not assumed."
				).format(
					_row_label(row),
					row.get("item_code") or "",
					_item_stock_uom(row) or _("unknown UOM"),
				),
				frappe.ValidationError,
			)
		physical = 1.0
	if explicit is None:
		explicit = 1.0
	if explicit <= 0:
		frappe.throw(
			_("{0}: output equivalent factor must be greater than zero.").format(_row_label(row)),
			frappe.ValidationError,
		)
	return stock_qty * physical * explicit, physical, explicit


def resolve_parent_co_product_item(row, co_items: set[str]) -> str | None:
	item = row.get("item_code")
	main = frappe.db.get_value("Item", item, "custom_main_item_code") if item else None
	candidates: set[str] = set()
	if item in co_items:
		candidates.add(item)
	if main and main in co_items:
		candidates.add(main)
	if len(candidates) == 1:
		return next(iter(candidates))
	return None


def _consumed_material(doc) -> float:
	return sum(flt(row.get("basic_amount")) for row in doc.get("items") or [] if _is_source_only(row))


def _operating_pool(doc, stage_rows, excluded_rows) -> float:
	header = flt(doc.get("total_additional_costs"))
	if header:
		excluded_oh = sum(flt(row.get("additional_cost")) for row in excluded_rows)
		return max(header - excluded_oh, 0.0)
	return sum(flt(row.get("additional_cost")) for row in stage_rows)


def stage_participating_co_product_rows(doc) -> list:
	"""CO_PRODUCT / CO_PRODUCT_REJECT rows that join the equivalent-unit stage pool.

	Finance-excluded independent secondaries (Valuation Rate / Manual / %) are
	omitted — they never share the stage material or operating-cost pool.
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return []
	if not is_irr_company(doc.company):
		return []
	if not uses_v533_contract(doc):
		return []
	classified = snapshot_output_classification(doc)
	finance_excluded = {
		id(row)
		for row in classified[CLASS_CO_PRODUCT] + classified[CLASS_CO_PRODUCT_REJECT]
		if _is_finance_excluded(row)
	}
	participating = [
		row
		for row in classified[CLASS_CO_PRODUCT] + classified[CLASS_CO_PRODUCT_REJECT]
		if id(row) not in finance_excluded
	]
	return participating


def has_stage_participating_co_product(doc) -> bool:
	"""True when stage-equivalent allocation owns at least one Co-Product row."""
	return bool(stage_participating_co_product_rows(doc))


def _stable_row_key(row) -> tuple:
	"""Deterministic tie-break key — prefer persisted name, then idx, then identity."""
	name = row.get("name")
	if name not in (None, ""):
		return (0, str(name))
	idx = row.get("idx")
	if idx not in (None, ""):
		try:
			return (1, int(idx))
		except (TypeError, ValueError):
			return (1, str(idx))
	return (2, id(row))


def _select_zero_fg_residual_owner(stage_rows, eq_map: dict) -> object:
	"""Zero-FG residual sink: highest equivalent qty, then stable row key ascending."""
	return sorted(
		stage_rows,
		key=lambda row: (-flt(eq_map[id(row)][0]), _stable_row_key(row)),
	)[0]


def allocate_stage_output_cost(doc) -> bool:
	"""Allocate material + operating cost across equivalent stage outputs.

	Allocation-share ownership (before rate composition):
	- Exactly one MAIN_FG → MAIN_FG always receives the leftover share.
	- Zero MAIN_FG → highest equivalent-qty participant (stable-key tie-break).
	- Multiple MAIN_FG → fail closed (unchanged STAGE_CO contract).

	After shares are assigned, every stage row is rate-composed
	(``amount = qty × ROUND_HALF_UP(share / qty)``). Any pool leftover becomes
	header ``value_difference`` for native Stock Adjustment — not an embedded
	row amount residual and not Additional Cost.
	"""
	classified = snapshot_output_classification(doc)
	finance_excluded = [
		row
		for row in classified[CLASS_CO_PRODUCT] + classified[CLASS_CO_PRODUCT_REJECT]
		if _is_finance_excluded(row)
	]
	participating_co = [row for row in classified[CLASS_CO_PRODUCT] if row not in finance_excluded]
	participating_reject = [
		row for row in classified[CLASS_CO_PRODUCT_REJECT] if row not in finance_excluded
	]
	main_fg = list(classified[CLASS_MAIN_FG])
	main_product_reject = list(classified[CLASS_MAIN_PRODUCT_REJECT])
	stage = main_fg + main_product_reject + participating_co + participating_reject
	fg_count = len(main_fg)

	if not participating_co and not participating_reject:
		# Independently valued By-Product / Co-Product (Valuation Rate, Manual, %)
		# is not a stage-equivalent output. Restore FG as the residual so I5 can
		# fail closed when that independent value exceeds the manufacturing pool.
		if finance_excluded and fg_count == 1:
			return _restore_finished_good_as_residual(doc, main_fg[0])
		# Zero FG with only finance-excluded secondaries: nothing may absorb the pool.
		if fg_count == 0 and finance_excluded and not main_product_reject:
			frappe.throw(
				_("Manufacturing has no eligible output to receive the production cost."),
				frappe.ValidationError,
			)
		# Leave Product Reject / SAME_ITEM_MULTI_FG / single-FG residual paths alone.
		return False

	if fg_count > 1:
		frappe.throw(
			_("Equivalent-unit Manufacture costing requires exactly one finished good."),
			frappe.ValidationError,
		)
	if fg_count == 0 and not stage:
		frappe.throw(
			_("Manufacturing has no eligible output to receive the production cost."),
			frappe.ValidationError,
		)
	if not stage:
		return False

	co_items = {row.get("item_code") for row in classified[CLASS_CO_PRODUCT] if row.get("item_code")}
	for row in classified[CLASS_CO_PRODUCT_REJECT]:
		parent = resolve_parent_co_product_item(row, co_items)
		if not parent:
			frappe.throw(
				_(
					"{0} is Co-Product scrap but its parent Co-Product cannot be determined. "
					"It is not treated as Component Scrap."
				).format(_row_label(row)),
				frappe.ValidationError,
			)
		_set_field(row, PARENT_CO_PRODUCT_FIELD, parent)
		parent_row = next(
			(candidate for candidate in classified[CLASS_CO_PRODUCT] if candidate.get("item_code") == parent),
			None,
		)
		if parent_row and _explicit_factor(row) is None and _explicit_factor(parent_row) is not None:
			_set_field(row, EQUIV_FACTOR_FIELD, _explicit_factor(parent_row))

	if _has_complete_equivalence_snapshot(stage):
		common_uom = next((row.get(COMMON_UOM_FIELD) for row in stage if row.get(COMMON_UOM_FIELD)), None)
		require_physical = False
	else:
		common_uom = resolve_common_uom(stage)
		require_physical = bool(common_uom)
	if not common_uom and not _has_complete_equivalence_snapshot(stage):
		set_reference_factor(stage, {row.get("item_code") for row in main_fg or main_product_reject})
		missing_factor = [row for row in stage if _explicit_factor(row) is None]
		if missing_factor:
			frappe.throw(
				_(
					"Stage outputs {0} do not share a common UOM conversion and have no "
					"output equivalent factor. 1:1 is not assumed."
				).format(", ".join(_row_label(row) for row in missing_factor)),
				frappe.ValidationError,
			)

	eq_map: dict[int, tuple[float, float, float]] = {}
	total_eq = 0.0
	for row in stage:
		eq_qty, physical, factor = equivalent_qty_for_row(
			row, common_uom, require_physical=require_physical
		)
		if eq_qty <= 0:
			frappe.throw(
				_("{0}: equivalent quantity must be greater than zero.").format(_row_label(row)),
				frappe.ValidationError,
			)
		eq_map[id(row)] = (eq_qty, physical, factor)
		total_eq += eq_qty
		_set_field(row, PHYSICAL_CONV_FIELD, physical)
		_set_field(row, EQUIV_FACTOR_FIELD, factor)
		_set_field(row, EQUIV_QTY_FIELD, eq_qty)
		if common_uom:
			_set_field(row, COMMON_UOM_FIELD, common_uom)

	currency = get_company_currency(doc.company)
	component_value = sum(flt(row.get("basic_amount")) for row in classified[CLASS_COMPONENT_SCRAP])
	# Bulk Scrap is intentional zero and must never share the stage pool.
	bulk_value = sum(flt(row.get("basic_amount")) for row in classified.get(CLASS_BULK_SCRAP, []))
	excluded_value = sum(flt(row.get("basic_amount")) for row in finance_excluded)
	material_pool = round_currency(
		_consumed_material(doc) - component_value - bulk_value - excluded_value, currency
	)
	operating_pool = round_currency(_operating_pool(doc, stage, finance_excluded), currency)
	if material_pool < 0:
		if excluded_value > 0:
			# Independent secondary already exceeds the pool — do not invent
			# equivalent-unit rates. I5 fails closed on the residual check.
			return False
		frappe.throw(
			_("Stage material pool is negative after deducting Component Scrap."),
			frappe.ValidationError,
		)

	if fg_count == 1:
		residual_owner = main_fg[0]
	else:
		residual_owner = _select_zero_fg_residual_owner(stage, eq_map)

	others = [row for row in stage if row is not residual_owner]
	assigned_mat = 0.0
	assigned_oh = 0.0
	for row in others:
		eq_qty, _physical, _factor = eq_map[id(row)]
		mat = round_currency(material_pool * eq_qty / total_eq, currency) if total_eq else 0.0
		oh = round_currency(operating_pool * eq_qty / total_eq, currency) if total_eq else 0.0
		_apply_stage_row(row, mat, oh, currency)
		assigned_mat += mat
		assigned_oh += oh
	_apply_stage_row(
		residual_owner,
		round_currency(material_pool - assigned_mat, currency),
		round_currency(operating_pool - assigned_oh, currency),
		currency,
	)

	for row in classified[CLASS_COMPONENT_SCRAP]:
		row.additional_cost = 0
		row.amount = round_currency(flt(row.get("basic_amount")) + _capitalized(row), currency)
	for row in classified.get(CLASS_BULK_SCRAP, []):
		row.basic_rate = 0
		row.basic_amount = 0
		row.additional_cost = 0
		row.amount = 0
		row.valuation_rate = 0
		row.allow_zero_valuation_rate = 1
		_set_field(row, OUTPUT_CLASS_FIELD, CLASS_BULK_SCRAP)

	# Expose composition leftover as Stock Entry value_difference (Stock Adjustment).
	_refresh_stage_header_totals(doc)
	return True


def _refresh_stage_header_totals(doc) -> None:
	inc = sum(flt(d.amount) for d in doc.get("items") or [] if d.get("t_warehouse"))
	out = sum(flt(d.amount) for d in doc.get("items") or [] if d.get("s_warehouse"))
	doc.total_incoming_value = inc
	doc.total_outgoing_value = out
	doc.value_difference = flt(inc) - flt(out)


def _apply_stage_row(row, material: float, operating: float, currency: str) -> None:
	"""Rate-authoritative stage row: amount = qty × ROUND_HALF_UP(material / qty).

	``material`` is the equivalent-unit allocation share. The integer rate is
	derived with ROUND_HALF_UP; ``basic_amount`` is recomposed as qty × rate so
	no hidden R2 residual remains on the row. Share − amount contributes to the
	document value_difference (Stock Adjustment), never Additional Cost.
	"""
	qty = _row_qty(row)
	if operating < 0:
		operating = 0.0
	rate = round_monetary_rate(material / qty, currency) if qty else 0.0
	basic_amount = round_row_amount_financial(qty, rate, currency) if qty else 0.0
	row.basic_rate = rate
	row.basic_amount = basic_amount
	row.additional_cost = operating
	row.amount = round_currency(basic_amount + _capitalized(row), currency)
	row.valuation_rate = integer_valuation_rate_from_amount(row.amount, qty, currency)
	if flt(row.amount):
		row.allow_zero_valuation_rate = 0


def apply_stage_output_contract(doc) -> bool:
	if doc.doctype != "Stock Entry" or doc.purpose != "Manufacture":
		return False
	if not is_irr_company(doc.company):
		return False
	if not uses_v533_contract(doc):
		return False
	stamp_contract_version(doc)
	clear_core_auto_valuation_for_stage_bridge(doc)
	validate_job_card_secondary_match(doc)
	snapshot_equivalent_factors_from_sources(doc)
	applied = allocate_stage_output_cost(doc)
	assert_bridged_stage_outputs_priced(doc)
	return applied
