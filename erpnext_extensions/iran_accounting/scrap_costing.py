# Copyright (c) 2026, ERPNext Extensions contributors
"""Absorbed-cost valuation for manufacturing scrap.

A unit rejected at an operation consumed exactly the same materials and the
same operations as a good one, so its cost per unit is identical. Stock
ERPNext gives scrap either a fixed BOM percentage — correct only when actual
scrap equals the plan — or, when the BOM defines no secondary items at all,
nothing whatsoever. In the latter case 100% of the cost pool lands on the good
units: the finished good is overstated and the scrap enters stock as a
worthless asset.

Why this lives in application code rather than a Server Script
--------------------------------------------------------------
The absorbed rate can only be computed once ERPNext has priced the consumed
rows, which happens inside ``StockEntry.validate()`` →
``calculate_rate_and_amount()``. But ERPNext *also* raises

    Valuation Rate for the Item ..., is required to do accounting entries

from inside that same ``validate()`` whenever an outgoing row has no rate and
no valuation history in the target warehouse. A Server Script bound to
``before_submit`` therefore never executes on exactly the documents that need
it, and one bound to ``before_validate`` runs too early to see any prices.

Three application hooks close that gap:

``before_validate`` / pre-Core ``StockEntry.validate`` wrap
    :func:`permit_scrap_zero_valuation` marks *unpriced* scrap rows so ERPNext's
    own check lets the document through. :func:`permit_component_scrap_zero_valuation`
    additionally bridges already-priced ``COMPONENT_SCRAP`` rows on re-save /
    Target Warehouse change (same Temporary Zero-Valuation Bridge pattern as
    stage-equivalent outputs). Nothing is economically valued here.

``validate``
    :func:`apply_iran_manufacture_output_contract` (via
    :func:`apply_component_scrap_issued_rates` / absorbed-cost allocators) runs
    after the controller's ``validate()``, so consumed rows carry real amounts.
    It applies issued rates and clears the temporary allow-zero flag;
    :func:`assert_bridged_component_scrap_priced` fails closed if a bridged row
    would still reach the ledger unpriced.

What absorbs the product's cost
-------------------------------
Only a reject that is a unit of the operation's OWN output — same item code as
the finished good, or a legacy ``Z`` form of it. A Job Card's scrap table also
carries rejected COMPONENTS (5 broken stoppers beside 100 rejected syringes),
and those are material coming back out of WIP: they keep the rate they were
issued at on the same document. Pricing a stopper at the product's absorbed
rate overstated it roughly fivefold and took the difference out of the
finished good.

Scope
-----
Only rate/amount fields on the *output* rows are written. Quantities, batch
allocation, substitutions, ``fg_completed_qty``, ``process_loss_qty``,
``process_loss_percentage``, transferred/consumed quantities and Job Card
identity are all left strictly alone.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, flt

from erpnext_extensions.iran_accounting.domain.currency import (
	integer_valuation_rate_from_amount,
	round_monetary_rate,
	round_row_amount,
)
from erpnext_extensions.iran_accounting.domain.riv_lookup_cache import riv_read_cache
from erpnext_extensions.iran_accounting.rounding import (
	get_company_currency,
	get_currency_precision,
	is_irr_company,
	round_currency,
)

SCRAP_ROW_TYPE = "Scrap"
STAGE_SECONDARY_TYPES = frozenset({"Co-Product", "By-Product", "Additional Finished Good"})
CLASS_MAIN_FG = "MAIN_FG"
CLASS_MAIN_PRODUCT_REJECT = "MAIN_PRODUCT_REJECT"
CLASS_CO_PRODUCT = "CO_PRODUCT"
CLASS_CO_PRODUCT_REJECT = "CO_PRODUCT_REJECT"
CLASS_COMPONENT_SCRAP = "COMPONENT_SCRAP"
CLASS_BULK_SCRAP = "BULK_SCRAP"
CLASS_OTHER_OUTPUT = "OTHER_OUTPUT"
OUTPUT_CLASSES = (
	CLASS_MAIN_FG,
	CLASS_MAIN_PRODUCT_REJECT,
	CLASS_CO_PRODUCT,
	CLASS_CO_PRODUCT_REJECT,
	CLASS_COMPONENT_SCRAP,
	CLASS_BULK_SCRAP,
	CLASS_OTHER_OUTPUT,
)
ISSUED_RATE_TOLERANCE = 1.0
# Legacy stamp: leftover absorbed into additional_cost (pre-TYPE-C SA policy).
LEGACY_MANUFACTURE_COSTING_CONTRACT_VERSION = "5.3.3"
# Current stamp: Bulk Scrap intentional-zero class (v5.3.43).
# Prior eras: Product Reject bridge (5.3.37), stage-equivalent (5.3.35),
# TYPE C → SA (≥5.3.34).
MANUFACTURE_COSTING_CONTRACT_VERSION = "5.3.43"
# In-memory only: marks a Product Reject row bridged past Core Valuation Rate.
PRODUCT_REJECT_BRIDGE_FLAG = "_iran_product_reject_bridge"
# In-memory only: marks COMPONENT_SCRAP bridged past Core t_warehouse VR lookup.
COMPONENT_SCRAP_BRIDGE_FLAG = "_iran_component_scrap_bridge"


def _is_incoming(row) -> bool:
	return bool(row.get("t_warehouse")) and not row.get("s_warehouse")


def secondary_item_type_of(row) -> str | None:
	"""ERPNext 16.33+ ``secondary_item_type``, with legacy ``type`` fallback.

	Prefer the renamed field when set; otherwise use legacy ``type`` so pre-16.33
	rows and unit stubs keep working. A non-empty non-scrap secondary type wins
	over a stale legacy ``type`` value.
	"""
	if row is None:
		return None
	secondary = row.get("secondary_item_type")
	if secondary:
		return secondary
	legacy = row.get("type")
	return legacy or None


def is_scrap_row(row) -> bool:
	"""A rejected-output row, by explicit type or by the site's Z-code convention."""
	if row.get("is_finished_item"):
		return False
	if not _is_incoming(row):
		return False
	if secondary_item_type_of(row) == SCRAP_ROW_TYPE:
		return True
	if row.get("is_legacy_scrap_item"):
		return True
	item_code = row.get("item_code")
	if not item_code:
		return False
	# Scrap items on this site are independent items carrying the code of the
	# material they came from (13100018 -> Z13100018).
	return bool(frappe.db.get_value("Item", item_code, "custom_main_item_code", **riv_read_cache()))


def _is_source_only(row) -> bool:
	return bool(row.get("s_warehouse")) and not row.get("t_warehouse")


def _item_main_code(item_code: str | None) -> str | None:
	if not item_code:
		return None
	return frappe.db.get_value("Item", item_code, "custom_main_item_code", **riv_read_cache())


def _consumed_item_codes(doc) -> set[str]:
	codes: set[str] = set()
	for row in doc.get("items") or []:
		if not _is_source_only(row):
			continue
		item_code = row.get("item_code")
		if item_code:
			codes.add(item_code)
	return codes


def _component_family_consumed(doc, row, consumed: set[str]) -> bool:
	item_code = row.get("item_code")
	if item_code and item_code in consumed:
		return True
	main = _item_main_code(item_code)
	return bool(main and main in consumed)


def _resolved_finished_item(doc, fg_rows) -> str | None:
	if len(fg_rows) == 1:
		return fg_rows[0].get("item_code")
	if doc.get("job_card"):
		finished = frappe.db.get_value("Job Card", doc.job_card, "finished_good")
		if finished:
			return finished
	if doc.get("work_order"):
		production = frappe.db.get_value("Work Order", doc.work_order, "production_item")
		if production:
			return production
	return fg_rows[0].get("item_code") if fg_rows else None


def is_intentional_bulk_scrap_zero(row) -> bool:
	"""True when a scrap row carries intentional-zero Bulk Scrap authority.

	Business contract: ``BULK_SCRAP`` → rate 0 is legitimate. Distinct from
	``COMPONENT_SCRAP`` (issued-rate) and ``MAIN_PRODUCT_REJECT`` (absorbed FG).

	Authority (any one):
	- ``custom_output_class`` already ``BULK_SCRAP``
	- ``valuation_type == Manual`` with zero rate and document zero-authorization
	  (``allow_zero_valuation_rate`` or ``set_basic_rate_manually``)
	"""
	if str(row.get("custom_output_class") or "").strip() == CLASS_BULK_SCRAP:
		return True
	if (row.get("valuation_type") or "").strip() != "Manual":
		return False
	if flt(row.get("basic_rate")) > 0 or flt(row.get("valuation_rate")) > 0:
		return False
	return bool(cint(row.get("allow_zero_valuation_rate")) or cint(row.get("set_basic_rate_manually")))


def classify_manufacture_outputs(doc) -> dict[str, list]:
	"""Deterministic incoming-row classes. Ambiguous scrap is OTHER_OUTPUT."""
	classified = {name: [] for name in OUTPUT_CLASSES}
	rows = doc.get("items") or []
	fg_rows = [row for row in rows if row.get("is_finished_item") and _is_incoming(row)]
	finished_item = _resolved_finished_item(doc, fg_rows)
	for row in fg_rows:
		classified[CLASS_MAIN_FG].append(row)

	consumed = _consumed_item_codes(doc)
	co_items: set[str] = set()
	for row in rows:
		if row in fg_rows or not _is_incoming(row):
			continue
		if secondary_item_type_of(row) in STAGE_SECONDARY_TYPES:
			classified[CLASS_CO_PRODUCT].append(row)
			if row.get("item_code"):
				co_items.add(row.get("item_code"))

	for row in rows:
		if row in fg_rows or not _is_incoming(row):
			continue
		if row in classified[CLASS_CO_PRODUCT]:
			continue
		if not is_scrap_row(row):
			classified[CLASS_OTHER_OUTPUT].append(row)
			continue
		# Explicit Bulk Scrap stamp wins over family inference.
		if str(row.get("custom_output_class") or "").strip() == CLASS_BULK_SCRAP:
			classified[CLASS_BULK_SCRAP].append(row)
			continue
		item_code = row.get("item_code")
		main = _item_main_code(item_code)
		if is_product_reject(row, finished_item):
			classified[CLASS_MAIN_PRODUCT_REJECT].append(row)
		elif item_code in co_items or (main and main in co_items):
			classified[CLASS_CO_PRODUCT_REJECT].append(row)
		elif _component_family_consumed(doc, row, consumed):
			classified[CLASS_COMPONENT_SCRAP].append(row)
		elif is_intentional_bulk_scrap_zero(row):
			classified[CLASS_BULK_SCRAP].append(row)
		else:
			classified[CLASS_OTHER_OUTPUT].append(row)
	return classified


def _row_label(row) -> str:
	idx = row.get("idx")
	item = row.get("item_code") or _("(no item)")
	if idx:
		return _("Row #{0} {1}").format(idx, item)
	return str(item)


def permit_scrap_zero_valuation(doc, method=None) -> None:
	"""Let an unpriced scrap row survive ERPNext's own valuation check.

	Without this the document dies inside ``validate()`` and the absorbed cost
	is never computed. The flag is removed again by
	:func:`allocate_scrap_absorbed_cost` / :func:`apply_component_scrap_issued_rates`
	once a real rate exists.

	Already-priced ``COMPONENT_SCRAP`` rows are handled by
	:func:`permit_component_scrap_zero_valuation` (re-save / Target Warehouse
	change). This helper stays narrow: rate-empty scrap only.
	"""
	if doc.doctype != "Stock Entry" or doc.purpose != "Manufacture":
		return
	# Core 16.64.1 prices Manufacture scrap from warehouse valuation as of the
	# posting date. The Iran allow-zero bridge must not run on non-IRR companies.
	if not is_irr_company(doc.company):
		return
	for row in doc.get("items") or []:
		if not is_scrap_row(row):
			continue
		if flt(row.get("basic_rate")) or flt(row.get("valuation_rate")):
			continue
		row.allow_zero_valuation_rate = 1


def is_component_scrap_bridge_candidate(doc, row) -> bool:
	"""True when ``row`` classifies as COMPONENT_SCRAP under the Iran contract.

	Eligibility follows :func:`classify_manufacture_outputs` — never idx, item
	code, or warehouse name alone.
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return False
	if not is_irr_company(getattr(doc, "company", None)):
		return False
	if not _is_incoming(row) or _row_qty(row) <= 0:
		return False
	classified = classify_manufacture_outputs(doc)
	return row in classified[CLASS_COMPONENT_SCRAP]


def permit_component_scrap_zero_valuation(doc, method=None) -> None:
	"""Pre-Core Temporary Zero-Valuation Bridge for COMPONENT_SCRAP.

	Mirrors :func:`permit_stage_equivalent_zero_valuation`: set
	``allow_zero_valuation_rate`` even when the Draft already carries an issued
	rate. On re-save / Target Warehouse change, Core ``set_basic_rate`` would
	otherwise call ``get_valuation_rate(t_warehouse)`` and throw (or temporarily
	adopt destination warehouse economics). With allow_zero, Core may zero the
	row; :func:`apply_component_scrap_issued_rates` restores the issued rate and
	:func:`assert_bridged_component_scrap_priced` fails closed if it cannot.

	Does **not** change ``valuation_type`` or ``set_basic_rate_manually``.
	Idempotent.
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return
	if not is_irr_company(doc.company):
		return
	classified = classify_manufacture_outputs(doc)
	for row in classified[CLASS_COMPONENT_SCRAP]:
		setattr(row, COMPONENT_SCRAP_BRIDGE_FLAG, True)
		row.allow_zero_valuation_rate = 1


def assert_bridged_component_scrap_priced(doc) -> None:
	"""Fail closed if the bridge allowed Core through but issued-rate pricing did not.

	Ensures temporary zero valuation cannot reach Stock Ledger / GL. Bridged rows
	must still classify as COMPONENT_SCRAP and match
	:func:`_issued_rate_for_component` within :data:`ISSUED_RATE_TOLERANCE`.
	"""
	bridged = [
		row
		for row in (doc.get("items") or [])
		if getattr(row, COMPONENT_SCRAP_BRIDGE_FLAG, False)
	]
	if not bridged:
		return
	classified = classify_manufacture_outputs(doc)
	component_rows = classified[CLASS_COMPONENT_SCRAP]
	currency = get_company_currency(doc.company)
	through_riv = False
	try:
		through_riv = bool(frappe.flags.get("through_repost_item_valuation"))
	except Exception:
		through_riv = False
	for row in bridged:
		if row not in component_rows:
			frappe.throw(
				_(
					"{0}: Component Scrap bridge was activated but the row is not "
					"classified as COMPONENT_SCRAP; temporary Core bridge value "
					"must not reach the ledger."
				).format(_row_label(row)),
				frappe.ValidationError,
			)
		expected = _issued_rate_for_component(doc, row)
		if expected <= 0:
			# Prefer in-memory / persisted scrap economics mid-RIV only.
			existing = flt(row.get("basic_rate"))
			if existing <= 0:
				existing = _persisted_consume_rate(row)
			if through_riv and existing > 0:
				row.allow_zero_valuation_rate = 0
				continue
			frappe.throw(
				_(
					"{0}: COMPONENT_SCRAP has no matching issued/consumption rate "
					"on this Manufacture; temporary Core bridge value must not "
					"reach the ledger. Destination warehouse valuation is not used."
				).format(_row_label(row)),
				frappe.ValidationError,
			)
		expected = round_monetary_rate(expected, currency)
		if abs(flt(row.get("basic_rate")) - expected) > ISSUED_RATE_TOLERANCE:
			frappe.throw(
				_(
					"{0}: COMPONENT_SCRAP rate {1} does not match issued component "
					"rate {2}; temporary Core / Target Warehouse valuation must not "
					"reach the ledger."
				).format(_row_label(row), flt(row.get("basic_rate")), expected),
				frappe.ValidationError,
			)
		if flt(row.get("basic_rate")) <= 0 or flt(row.get("basic_amount")) <= 0:
			frappe.throw(
				_(
					"{0}: COMPONENT_SCRAP was not priced by Iran issued-rate "
					"allocator; temporary Core bridge value must not reach the ledger."
				).format(_row_label(row)),
				frappe.ValidationError,
			)
		row.allow_zero_valuation_rate = 0


def _has_explicit_independent_reject_valuation(row) -> bool:
	"""User/business chose an independent Scrap rate — never Product Reject bridge.

	Distinct from Core's empty→``Valuation Rate`` auto-default for bomless Scrap
	(which occurs *after* the pre-Core bridge runs).
	"""
	valuation_type = (row.get("valuation_type") or "").strip()
	if valuation_type in ("Valuation Rate", "Manual", "% of Component Cost"):
		return True
	if cint(row.get("set_basic_rate_manually")):
		return True
	return False


def _finished_item_for_bridge(doc) -> str | None:
	fg_rows = [
		row
		for row in (doc.get("items") or [])
		if row.get("is_finished_item") and _is_incoming(row)
	]
	return _resolved_finished_item(doc, fg_rows)


def is_product_reject_bridge_candidate(doc, row) -> bool:
	"""Fail-closed: row is MAIN_PRODUCT_REJECT awaiting absorbed-cost allocation.

	Does **not** bridge ordinary Scrap, Component Scrap, Co-/By-Product, or
	explicitly independently valued rows. Lifecycle only — economic rate comes
	from :func:`allocate_scrap_absorbed_cost`.
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return False
	if not is_irr_company(doc.company):
		return False
	from erpnext_extensions.iran_accounting.manufacture_stage_costing import uses_v533_contract

	if not uses_v533_contract(doc):
		return False
	if not _is_incoming(row):
		return False
	if _row_qty(row) <= 0:
		return False
	if not is_scrap_row(row):
		return False
	if secondary_item_type_of(row) in STAGE_SECONDARY_TYPES:
		return False
	if _has_explicit_independent_reject_valuation(row):
		return False
	if not _consumed_item_codes(doc):
		return False
	finished_item = _finished_item_for_bridge(doc)
	if not finished_item:
		return False
	if not is_product_reject(row, finished_item):
		return False
	# Component Scrap is same-item-as-consumed, never same-as-FG Product Reject.
	consumed = _consumed_item_codes(doc)
	if _component_family_consumed(doc, row, consumed) and row.get("item_code") != finished_item:
		return False
	return True


def permit_product_reject_zero_valuation(doc, method=None) -> None:
	"""Pre-Core bridge for MAIN_PRODUCT_REJECT (incl. late Server Script appends).

	Must run after all ``before_validate`` Server Scripts and before Core
	``set_bomless_secondary_valuation_types`` / ``get_valuation_rate``. Does
	**not** assign the economic rate — :func:`allocate_scrap_absorbed_cost` does.
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return
	if not is_irr_company(doc.company):
		return
	for row in doc.get("items") or []:
		if not is_product_reject_bridge_candidate(doc, row):
			continue
		setattr(row, PRODUCT_REJECT_BRIDGE_FLAG, True)
		row.allow_zero_valuation_rate = 1


def clear_core_auto_valuation_for_product_reject_bridge(doc) -> None:
	"""Undo Core bomless ``Valuation Rate`` auto-default on bridged Product Reject.

	Core empty→VR must not turn source-side absorbed costing into destination
	warehouse valuation policy.
	"""
	for row in doc.get("items") or []:
		if not getattr(row, PRODUCT_REJECT_BRIDGE_FLAG, False):
			continue
		if (row.get("valuation_type") or "").strip() != "Valuation Rate":
			continue
		if hasattr(row, "set"):
			try:
				row.set("valuation_type", None)
			except Exception:
				row.valuation_type = None
		else:
			row.valuation_type = None
		if cint(row.get("set_basic_rate_manually")):
			if hasattr(row, "set"):
				try:
					row.set("set_basic_rate_manually", 0)
				except Exception:
					row.set_basic_rate_manually = 0
			else:
				row.set_basic_rate_manually = 0


def assert_bridged_product_reject_priced(doc) -> None:
	"""Fail closed if the bridge allowed Core through but absorbed costing did not price."""
	bridged = [
		row
		for row in (doc.get("items") or [])
		if getattr(row, PRODUCT_REJECT_BRIDGE_FLAG, False)
	]
	if not bridged:
		return
	classified = classify_manufacture_outputs(doc)
	rejects = classified[CLASS_MAIN_PRODUCT_REJECT]
	for row in bridged:
		if row not in rejects:
			frappe.throw(
				_(
					"{0}: Product Reject bridge was activated but the row is not "
					"classified as MAIN_PRODUCT_REJECT; temporary Core bridge value "
					"must not reach the ledger."
				).format(_row_label(row)),
				frappe.ValidationError,
			)
		if flt(row.get("basic_rate")) <= 0 or flt(row.get("basic_amount")) <= 0:
			frappe.throw(
				_(
					"{0}: MAIN_PRODUCT_REJECT was not priced by Iran absorbed-cost "
					"allocator; temporary Core bridge value must not reach the ledger."
				).format(_row_label(row)),
				frappe.ValidationError,
			)
		row.allow_zero_valuation_rate = 0


def _integer_rate_pair(pool: float, good_qty: float, scrap_qty: float) -> tuple[float, float, float] | None:
	"""Whole-unit rates for both output rows, nearest to parity.

	The IRR ledger contract compares each row's ``rate x qty`` against its
	amount, so BOTH rates must be whole units — a remainder may never be dumped
	into one row's amount. That makes an exact split of the pool impossible in
	general: with 92 good and 2 scrap, ``92 x rate`` is always even, so an odd
	pool can never be consumed exactly.

	The search therefore minimises the leftover instead of demanding zero. The
	leftover is bounded by ``gcd(good_qty, scrap_qty) / 2`` — a few rial against
	hundreds of millions — and surfaces as the document's ordinary rounding
	residual rather than as a distortion of either rate.

	Returns ``(good_rate, scrap_rate, leftover)``.
	"""
	units = good_qty + scrap_qty
	if units <= 0:
		return None
	parity = pool / units
	target = round(parity)
	best = None
	# One full period of scrap_qty covers every reachable residue.
	span = int(scrap_qty) + 2
	for offset in range(span + 1):
		for candidate in (target,) if offset == 0 else (target - offset, target + offset):
			if candidate <= 0:
				continue
			rest = pool - good_qty * candidate
			if rest <= 0:
				continue
			scrap_rate = round(rest / scrap_qty)
			if scrap_rate <= 0:
				continue
			leftover = pool - good_qty * candidate - scrap_qty * scrap_rate
			if best is None or abs(leftover) < abs(best[2]):
				best = (float(candidate), float(scrap_rate), float(leftover))
			if leftover == 0:
				return best
	return best


def _row_qty(row) -> float:
	value = row.get("transfer_qty")
	if value in (None, ""):
		value = row.get("qty")
	return flt(value)


def _capitalized(row) -> float:
	"""Operating cost and landed cost ERPNext capitalises onto an output row."""
	return flt(row.get("additional_cost")) + flt(row.get("landed_cost_voucher_amount"))


def _apply(row, rate: float, currency: str) -> None:
	"""Set the material valuation, preserving anything capitalised onto the row.

	``basic_amount`` is the material share; ``amount`` additionally carries the
	capitalised operating cost, which keeps the document's economic identity

	    incoming = outgoing + capitalised

	intact. Overwriting ``amount`` with rate x qty would silently discard the
	Work Order's operating cost — on a real product that is tens of millions of
	rial and trips the ledger contract.
	"""
	qty = flt(row.get("transfer_qty") if row.get("transfer_qty") not in (None, "") else row.get("qty"))
	material = round_currency(rate * qty, currency)
	row.basic_rate = rate
	row.valuation_rate = rate
	row.basic_amount = material
	row.amount = round_currency(material + _capitalized(row), currency)
	# A real rate exists now, so the permission granted in before_validate is
	# withdrawn rather than left to mask genuine valuation errors later.
	row.allow_zero_valuation_rate = 0


def is_product_reject(row, finished_item: str | None) -> bool:
	"""A reject that is a unit of THIS operation's own output.

	Only these absorb the product's cost. A Job Card's scrap table also carries
	rejected components — 5 stoppers alongside 100 rejected syringes — and a
	stopper priced at the product's absorbed rate is overstated several fold
	while the finished good is understated by the same amount.
	"""
	if not finished_item:
		return False
	item_code = row.get("item_code")
	if item_code == finished_item:
		return True
	# a legacy Z form of the same product (Z30100023 -> 30100023)
	return frappe.db.get_value("Item", item_code, "custom_main_item_code", **riv_read_cache()) == finished_item


def _consume_rows_for_item(doc, item_code: str) -> list:
	rows = []
	if not item_code:
		return rows
	for row in doc.get("items") or []:
		if not _is_source_only(row):
			continue
		if row.get("item_code") != item_code:
			continue
		rows.append(row)
	return rows


def _persisted_consume_rate(row) -> float:
	"""Recover issued rate when in-memory SED amounts were cleared mid-RIV.

	Order (never invents): persisted SED basic_rate/amount → SLE outgoing rate
	for the same voucher_detail_no. Destination warehouse valuation is never used.
	"""
	name = row.get("name")
	if not name:
		return 0.0
	try:
		sed = frappe.db.get_value(
			"Stock Entry Detail",
			name,
			["basic_rate", "basic_amount", "qty", "transfer_qty"],
			as_dict=True,
		)
	except Exception:
		sed = None
	if sed:
		qty = flt(sed.transfer_qty) if flt(sed.transfer_qty) else flt(sed.qty)
		if flt(sed.basic_amount) > 0 and qty > 0:
			return flt(sed.basic_amount) / qty
		if flt(sed.basic_rate) > 0:
			return flt(sed.basic_rate)
	try:
		sle_rate = frappe.db.sql(
			"""
			select abs(stock_value_difference / nullif(actual_qty, 0)) as rate
			from `tabStock Ledger Entry`
			where voucher_type='Stock Entry'
			  and voucher_detail_no=%s
			  and is_cancelled=0
			  and actual_qty < 0
			order by posting_datetime desc, creation desc
			limit 1
			""",
			name,
		)
		if sle_rate and flt(sle_rate[0][0]) > 0:
			return flt(sle_rate[0][0])
	except Exception:
		pass
	return 0.0


def _weighted_issued_rate(rows) -> float:
	qty = 0.0
	amount = 0.0
	for row in rows:
		q = _row_qty(row)
		qty += q
		amt = flt(row.get("basic_amount"))
		if amt <= 0 and q > 0:
			# Core RIV may clear basic_amount before Iran contract re-prices scrap.
			# Prefer in-memory basic_rate, then persisted SED/SLE for this consume row.
			rate = flt(row.get("basic_rate"))
			if rate <= 0:
				rate = _persisted_consume_rate(row)
			amt = rate * q
		amount += amt
	return (amount / qty) if qty > 0 else 0.0


def _issued_rate(doc, item_code: str, batch_no: str | None = None) -> float:
	"""The rate this material left WIP at on this very document.

	A rejected component is the same material coming back out, so it carries
	the value it was issued at. Nothing is invented: if the document does not
	consume that item, no rate is returned and ERPNext's own figure stands.

	When ``batch_no`` matches consume rows, that batch's weighted rate wins.
	Otherwise the item-family weighted average is used.
	"""
	rows = _consume_rows_for_item(doc, item_code)
	if batch_no:
		matched = [row for row in rows if row.get("batch_no") == batch_no]
		if matched:
			rate = _weighted_issued_rate(matched)
			if rate > 0:
				return rate
	return _weighted_issued_rate(rows)


def _issued_rate_for_component(doc, row) -> float:
	"""Issued rate for component scrap, including Z-code → main item fallback."""
	item_code = row.get("item_code")
	batch_no = row.get("batch_no")
	rate = _issued_rate(doc, item_code, batch_no)
	if rate > 0:
		return rate
	if not item_code:
		return 0.0
	main = _item_main_code(item_code)
	if main and main != item_code:
		return _issued_rate(doc, main, batch_no)
	return 0.0


def apply_bulk_scrap_zero_valuation(doc) -> bool:
	"""Enforce intentional-zero economics on every BULK_SCRAP row.

	Does not invent positive rates, does not enter the FG/stage cost pool, and
	does not use issued/component/warehouse valuation. Zero is the contract.
	"""
	classified = classify_manufacture_outputs(doc)
	applied = False
	for row in classified[CLASS_BULK_SCRAP]:
		row.basic_rate = 0
		row.basic_amount = 0
		row.valuation_rate = 0
		# Preserve any capitalized overhead already on the row; Bulk Scrap itself
		# contributes zero stock value from basic economics.
		row.amount = round_currency(_capitalized(row), get_company_currency(doc.company))
		row.allow_zero_valuation_rate = 1
		if hasattr(row, "set"):
			try:
				row.set("custom_output_class", CLASS_BULK_SCRAP)
			except Exception:
				row.custom_output_class = CLASS_BULK_SCRAP
		else:
			row.custom_output_class = CLASS_BULK_SCRAP
		applied = True
	return applied


def apply_component_scrap_issued_rates(doc) -> bool:
	"""Price every COMPONENT_SCRAP row at this voucher's issued rate.

	Target-warehouse / stale batch valuation is ignored. Unmatched scrap
	does not invent a rate — it fails closed. ``BULK_SCRAP`` is intentional
	zero and is handled by :func:`apply_bulk_scrap_zero_valuation`.
	"""
	classified = classify_manufacture_outputs(doc)
	currency = get_company_currency(doc.company)
	applied = False
	through_riv = False
	try:
		through_riv = bool(frappe.flags.get("through_repost_item_valuation"))
	except Exception:
		through_riv = False
	for row in classified[CLASS_COMPONENT_SCRAP]:
		rate = _issued_rate_for_component(doc, row)
		if rate <= 0:
			# Prefer already-persisted scrap issued rate (same voucher, same row).
			rate = flt(row.get("basic_rate"))
			if rate <= 0:
				rate = _persisted_consume_rate(row)
		if rate <= 0:
			has_consume = bool(_consume_rows_for_item(doc, row.get("item_code")))
			if through_riv and has_consume:
				# Mid-RIV Core may have cleared consume amounts; do not abort the
				# identity walk. Leave existing scrap economics on the row.
				continue
			frappe.throw(
				_(
					"Component Scrap {0} has no matching consumed material on this Manufacture. "
					"The scrap rate must follow the issued/consumption rate of the same item "
					"on this voucher; destination warehouse valuation is not used."
				).format(_row_label(row)),
				frappe.ValidationError,
			)
		_apply(row, round_monetary_rate(rate, currency), currency)
		applied = True
	# Bulk Scrap: preserve / enforce intentional zero (never issued-rate).
	if apply_bulk_scrap_zero_valuation(doc):
		applied = True
	for row in classified[CLASS_OTHER_OUTPUT]:
		if not is_scrap_row(row):
			continue
		frappe.throw(
			_(
				"Scrap {0} cannot be classified as Component Scrap, Main Product Reject, "
				"Co-Product Reject, or Bulk Scrap. Add a matching consumed row, mark "
				"intentional-zero Bulk Scrap (Manual + allow zero), or correct the secondary type."
			).format(_row_label(row)),
			frappe.ValidationError,
		)
	return applied


def _component_scrap_matches_issued_rate(doc, currency: str | None = None) -> bool:
	"""False when any Component Scrap rate differs from the issued rate."""
	currency = currency or get_company_currency(doc.company)
	classified = classify_manufacture_outputs(doc)
	for row in classified[CLASS_COMPONENT_SCRAP]:
		expected = _issued_rate_for_component(doc, row)
		if expected <= 0:
			return False
		expected = round_monetary_rate(expected, currency)
		if abs(flt(row.get("basic_rate")) - expected) > ISSUED_RATE_TOLERANCE:
			return False
		if not flt(row.get("basic_rate")):
			return False
	return True


def _restore_finished_good_as_residual(doc, fg_row) -> bool:
	"""Amount-authoritative FG restore after component scrap was repriced.

	ERPNext 16.34 may have already set FG from (RM − poisoned scrap). After
	component scrap is moved to issued rate, FG must consume the remaining
	pool rather than stay negative. Large gaps are not ±1 residuals.

	Negative header ``additional_costs`` reduce FG ``amount`` here. Positive
	header operating already on the row (Core distribute) is preserved.
	"""
	currency_code = get_company_currency(doc.company)
	outgoing_basic = sum(
		flt(row.get("basic_amount"))
		for row in doc.get("items") or []
		if row.get("s_warehouse")
	)
	other_incoming_basic = sum(
		flt(row.get("basic_amount"))
		for row in doc.get("items") or []
		if _is_incoming(row) and row is not fg_row
	)
	material = round_currency(outgoing_basic - other_incoming_basic, currency_code)
	if material < 0:
		return False
	qty = _row_qty(fg_row)
	if qty <= 0:
		return False
	header = _header_operating_cost(doc)
	if header < 0:
		fg_row.additional_cost = round_currency(header, currency_code)
	fg_row.basic_amount = material
	fg_row.basic_rate = round_monetary_rate(material / qty, currency_code)
	fg_row.amount = round_currency(material + _capitalized(fg_row), currency_code)
	fg_row.valuation_rate = integer_valuation_rate_from_amount(fg_row.amount, qty, currency_code)
	if flt(fg_row.amount):
		fg_row.allow_zero_valuation_rate = 0
	return True


def row_is_component_scrap_fg_pool_residual(doc, row) -> bool:
	"""True when this row already holds the single-FG component-scrap pool.

	The Manufacture contract (``_restore_finished_good_as_residual``) writes
	``basic_amount`` as the indivisible material pool and ``basic_rate`` as
	``ROUND_HALF_UP(pool / qty)``. Those two are allowed to differ. A later
	rate-first align must not replace ``basic_amount`` with ``qty × rate``.

	Every condition is required. Purpose alone is not enough:

	- Stock Entry, purpose Manufacture, IRR company, v5.3.3+ contract
	  (drafts, or submitted documents that carry the stamp)
	- this row is the only finished-good incoming row
	- at least one Component Scrap row, priced at the issued rate
	- ``basic_amount`` equals ``round(outgoing basic − other incoming basic)``
	- ``basic_rate`` equals ``round(pool / qty)``
	- ``round(qty × that rate)`` differs from the pool
	"""
	if (
		not doc
		or getattr(doc, "doctype", None) != "Stock Entry"
		or getattr(doc, "purpose", None) != "Manufacture"
	):
		return False
	if not is_irr_company(getattr(doc, "company", None)):
		return False
	from erpnext_extensions.iran_accounting.manufacture_stage_costing import uses_v533_contract

	if not uses_v533_contract(doc):
		return False
	if not (row.get("is_finished_item") and row.get("t_warehouse")):
		return False
	good_rows = [
		item
		for item in (doc.get("items") or [])
		if item.get("is_finished_item") and item.get("t_warehouse")
	]
	if len(good_rows) != 1 or good_rows[0] is not row:
		return False
	scrap_rows = classify_manufacture_outputs(doc).get(CLASS_COMPONENT_SCRAP) or []
	if not scrap_rows or not _component_scrap_matches_issued_rate(doc):
		return False
	currency_code = get_company_currency(doc.company)
	outgoing_basic = sum(
		flt(item.get("basic_amount")) for item in (doc.get("items") or []) if item.get("s_warehouse")
	)
	other_incoming_basic = sum(
		flt(item.get("basic_amount"))
		for item in (doc.get("items") or [])
		if _is_incoming(item) and item is not row
	)
	material = round_currency(outgoing_basic - other_incoming_basic, currency_code)
	qty = _row_qty(row)
	if material < 0 or qty <= 0:
		return False
	if flt(round_currency(flt(row.get("basic_amount")), currency_code)) != flt(material):
		return False
	integer_rate = round_monetary_rate(flt(material) / flt(qty), currency_code)
	if flt(round_monetary_rate(flt(row.get("basic_rate")), currency_code)) != flt(integer_rate):
		return False
	return flt(round_row_amount(qty, integer_rate, currency_code)) != flt(material)


def _spread_operating_cost(
	product_rows,
	currency,
	leftover: float = 0.0,
	*,
	absorb_leftover: bool = True,
	operating_total: float | None = None,
) -> None:
	"""Share capitalised operating cost over every unit that was processed.

	ERPNext's ``distribute_additional_costs`` puts operating cost only on rows
	flagged ``is_finished_item`` and explicitly zeroes it everywhere else, so a
	rejected unit absorbs none of it. But a reject ran through the same
	operation for the same time as a good one — that is the whole basis of
	absorbed costing — so it carries the same operating cost per unit.

	``operating_total`` is the REAL header-derived capitalization to spread.
	When omitted, the sum of current row ``additional_cost`` values is used
	(legacy path).

	``absorb_leftover`` (legacy ≤5.3.3 stamps only): fold the whole-IRR
	multi-output allocation leftover into FG ``additional_cost``. Under the
	v5.3.34 TYPE C policy this must stay False — leftover is a Stock Adjustment
	residual, not operating cost.
	"""
	total = (
		flt(operating_total)
		if operating_total is not None
		else sum(flt(row.get("additional_cost")) for row in product_rows)
	)
	units = sum(_row_qty(row) for row in product_rows)
	if units <= 0:
		return

	if total > 0:
		# The finished good takes the rounding remainder, so the total is
		# preserved to the rial rather than drifting by the number of scrap rows.
		assigned = 0.0
		for row in product_rows[1:]:
			share = round_currency(total * _row_qty(row) / units, currency)
			row.additional_cost = share
			assigned += share
		product_rows[0].additional_cost = round_currency(total - assigned, currency)
	elif total < 0:
		# Negative header operating must reduce inventory value on SED.
		# Positive path keeps per-unit spread across good+reject. Negative
		# follows the residual FG formula used by healthy SLE/GL:
		#   FG = consume + addl − reject/scrap allocations
		# so the entire negative header lands on the finished-good row and
		# reject/scrap keep their material amounts.
		for row in product_rows:
			row.additional_cost = 0
		product_rows[0].additional_cost = round_currency(total, currency)
	else:
		for row in product_rows:
			row.additional_cost = 0

	# Legacy only: absorb integer-rate leftover into additional_cost.
	# TYPE C (v5.3.34+) leaves leftover for native Difference Account / SA.
	if absorb_leftover and leftover:
		absorbed = flt(product_rows[0].get("additional_cost")) + leftover
		if absorbed >= 0:
			product_rows[0].additional_cost = round_currency(absorbed, currency)

	for row in product_rows:
		row.amount = round_currency(
			flt(row.get("basic_amount")) + _capitalized(row), currency
		)
		qty = _row_qty(row)
		if qty:
			row.valuation_rate = integer_valuation_rate_from_amount(row.amount, qty, currency)


def _header_operating_cost(doc) -> float:
	"""Capitalised operating cost from the STE Additional Costs child table only.

	Work Order planned/actual operating cost is **not** invented here — Core
	must already have placed eligible amounts on ``additional_costs``. Mixing
	WO fields would double-count or invent cost that never hit this voucher.
	"""
	return sum(
		flt(t.get("base_amount") if t.get("base_amount") not in (None, "") else t.get("amount"))
		for t in (doc.get("additional_costs") or [])
	)


def _apply_absorbed_product_rates(
	doc,
	*,
	good_row,
	scrap_rows: list,
	pool: float,
	currency: str,
) -> bool:
	"""Price MAIN_FG (optional) + MAIN_PRODUCT_REJECT from the material pool.

	Shared model for Main+Reject (CASE F) and Reject-only:

	- Material share → ``basic_rate`` / ``basic_amount`` (IRR integer policy).
	- Header ``additional_costs`` → ``_spread_operating_cost`` onto product rows.
	- Integer composition leftover → TYPE C Stock Adjustment (not Round Off / WIP).
	"""
	from erpnext_extensions.iran_accounting.domain.manufacture_irr_residual import (
		uses_type_c_sa_residual_policy,
	)

	def _qty(row) -> float:
		value = row.get("transfer_qty")
		if value in (None, ""):
			value = row.get("qty")
		return flt(value)

	scrap_qty = sum(_qty(row) for row in scrap_rows)
	if scrap_qty <= 0:
		return False

	good_qty = _qty(good_row) if good_row is not None else 0.0
	if good_row is not None and good_qty <= 0:
		return False

	precision = get_currency_precision(currency)
	type_c = uses_type_c_sa_residual_policy(doc)
	product_rows = ([good_row] if good_row is not None else []) + list(scrap_rows)
	header_operating = _header_operating_cost(doc)
	if type_c:
		for row in product_rows:
			row.additional_cost = 0
		operating_total = header_operating
	else:
		operating_total = None

	# Reject-only: one ROUND_HALF_UP rate over all reject qty (same identity as
	# compose_shared_integer_rate_family). Main+Reject keeps CASE F pairing.
	if good_row is None:
		rate = round_monetary_rate(pool / scrap_qty, currency)
		if rate <= 0:
			return False
		for row in scrap_rows:
			_apply(row, rate, currency)
		leftover = pool - sum(flt(row.get("basic_amount")) for row in scrap_rows)
		_spread_operating_cost(
			product_rows,
			currency,
			leftover,
			absorb_leftover=not type_c,
			operating_total=operating_total if type_c else None,
		)
		return True

	units = good_qty + scrap_qty
	if precision != 0:
		rate = round_monetary_rate(pool / units, currency)
		_apply(good_row, rate, currency)
		for row in scrap_rows:
			_apply(row, rate, currency)
		_spread_operating_cost(
			product_rows,
			currency,
			operating_total=operating_total if type_c else None,
		)
		return True

	pair = _integer_rate_pair(pool, good_qty, scrap_qty)
	if pair is None:
		return False
	good_rate, scrap_rate, leftover = pair
	_apply(good_row, good_rate, currency)
	for row in scrap_rows:
		_apply(row, scrap_rate, currency)
	_spread_operating_cost(
		product_rows,
		currency,
		leftover,
		absorb_leftover=not type_c,
		operating_total=operating_total if type_c else None,
	)
	return True


def allocate_scrap_absorbed_cost(doc, method=None) -> bool:
	"""Split the manufacturing cost pool across MAIN_FG and/or MAIN_PRODUCT_REJECT.

	Returns ``True`` when an allocation was applied, so callers can tell an
	untouched document from a costed one.

	Supported shapes (shared allocator):

	- **Main + Reject** — CASE F: material pool shared; header additional costs
	  spread per unit across good and reject.
	- **Reject-only** — no MAIN_FG: the same material pool and header additional
	  costs are capitalised onto MAIN_PRODUCT_REJECT (approved reject-only policy).

	Process loss takes no share: only units that physically exist at the end of
	the operation receive cost. Multi-MAIN_FG remains a different question and
	is left to STAGE_CO / same-item Multi-FG strategies.
	"""
	if doc.doctype != "Stock Entry" or doc.purpose != "Manufacture":
		return False
	if not is_irr_company(doc.company):
		return False

	rows = doc.get("items") or []
	rejects = [row for row in rows if is_scrap_row(row)]
	if not rejects:
		return False

	good_rows = [row for row in rows if row.get("is_finished_item") and row.get("t_warehouse")]
	if len(good_rows) > 1:
		# Multi-FG output is a different allocation question (co-products carry
		# their own basis); leave ERPNext's own numbers alone.
		return False

	classified = classify_manufacture_outputs(doc)
	scrap_rows = list(classified[CLASS_MAIN_PRODUCT_REJECT])
	# Bulk Scrap stays at intentional zero — never issued-rate, never absorbed.
	apply_bulk_scrap_zero_valuation(doc)
	bulk_rows = list(classified[CLASS_BULK_SCRAP])
	component_rows = [
		row
		for row in classified[CLASS_COMPONENT_SCRAP]
		if row not in scrap_rows and row not in bulk_rows
	]

	# A rejected component is material coming back out of WIP, so it keeps the
	# value it was issued at rather than a share of the product's cost. Priced
	# here so it is removed from the pool below like any other incoming row.
	currency_code = get_company_currency(doc.company)
	for row in component_rows:
		rate = _issued_rate_for_component(doc, row)
		if rate > 0:
			_apply(row, round_monetary_rate(rate, currency_code), currency_code)

	if not scrap_rows:
		# Component rejects only: they keep issued cost. FG must consume the
		# remaining pool — ERPNext 16.34 may already have set a negative FG
		# from live warehouse/batch scrap valuation.
		if len(good_rows) != 1:
			return bool(component_rows)
		restored = _restore_finished_good_as_residual(doc, good_rows[0])
		return bool(component_rows) or restored

	# The material pool. Capitalised operating cost is not mixed in here — it
	# keeps ERPNext's own semantics of riding on `amount` rather than
	# `basic_amount` — but it IS shared across the processed units afterwards
	# by _spread_operating_cost.
	outgoing = sum(flt(row.get("basic_amount")) for row in rows if row.get("s_warehouse"))
	# Co-Product / By-Product / Additional Finished Good and rejected components
	# keep their own allocation and are removed from the pool before it is split.
	good_row = good_rows[0] if good_rows else None
	other_incoming = sum(
		flt(row.get("basic_amount"))
		for row in rows
		if _is_incoming(row) and row not in scrap_rows and row is not good_row
	)
	pool = outgoing - other_incoming
	if pool <= 0:
		return False

	return _apply_absorbed_product_rates(
		doc,
		good_row=good_row,
		scrap_rows=scrap_rows,
		pool=pool,
		currency=currency_code,
	)


def _has_product_reject(doc) -> bool:
	rows = doc.get("items") or []
	good_rows = [row for row in rows if row.get("is_finished_item") and row.get("t_warehouse")]
	if len(good_rows) != 1:
		return False
	finished_item = good_rows[0].get("item_code")
	return any(is_scrap_row(row) and is_product_reject(row, finished_item) for row in rows)


def _has_reject_only(doc) -> bool:
	"""True when MAIN_PRODUCT_REJECT exists and no MAIN_FG row is present."""
	classified = classify_manufacture_outputs(doc)
	if classified.get(CLASS_MAIN_FG):
		return False
	return bool(classified.get(CLASS_MAIN_PRODUCT_REJECT))


def _erpnext_manufacture_state_is_valid(doc) -> bool:
	"""True when ERPNext numbers already satisfy FG ≥ 0, the output pool,
	and Component Scrap already matches this voucher's issued rate.

	Zero or stale destination-warehouse scrap is never healthy merely because
	the finished good is non-negative.
	"""
	rows = doc.get("items") or []
	fg_rows = [row for row in rows if row.get("is_finished_item") and row.get("t_warehouse")]
	if len(fg_rows) != 1:
		return False
	fg = fg_rows[0]
	if flt(fg.get("amount")) < 0 or flt(fg.get("valuation_rate")) < 0:
		return False
	if any(flt(row.get("amount")) < 0 for row in rows if _is_incoming(row)):
		return False
	if not _component_scrap_matches_issued_rate(doc):
		return False
	outgoing = sum(flt(row.get("amount")) for row in rows if row.get("s_warehouse"))
	other_incoming = sum(
		flt(row.get("amount")) for row in rows if _is_incoming(row) and row is not fg
	)
	incoming_capitalized = sum(
		flt(row.get("additional_cost")) + flt(row.get("landed_cost_voucher_amount"))
		for row in rows
		if row.get("t_warehouse")
	)
	precision = get_currency_precision(get_company_currency(doc.company))
	quantum = 1.0 if precision == 0 else (1.0 / (10**precision))
	return other_incoming <= outgoing + incoming_capitalized + quantum


def historical_zero_product_reject_needs_repair(doc) -> bool:
	"""True when a submitted Manufacture has MAIN_PRODUCT_REJECT at rate 0.

	``allow_zero_valuation_rate`` must be unset: intentional bulk/zero scrap is
	not repaired. Same-item product reject with qty>0 and zero basic/valuation
	rate is a historical defect (e.g. MAT-STE-2026-27800 row 3).
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return False
	if cint(doc.get("docstatus")) != 1:
		return False
	if not is_irr_company(doc.get("company")):
		return False
	classified = classify_manufacture_outputs(doc)
	rejects = classified.get(CLASS_MAIN_PRODUCT_REJECT) or []
	if not rejects:
		return False
	fg_rows = classified.get(CLASS_MAIN_FG) or []
	if len(fg_rows) != 1:
		return False
	for row in rejects:
		if _row_qty(row) <= 0:
			continue
		if cint(row.get("allow_zero_valuation_rate")):
			continue
		if abs(flt(row.get("basic_rate"))) <= 1e-9 and abs(flt(row.get("valuation_rate"))) <= 1e-9:
			return True
	return False


def repair_historical_zero_product_reject(doc) -> bool:
	"""Apply absorbed-cost allocation to historical zero MAIN_PRODUCT_REJECT.

	Does not stamp a v5.3.x contract version. Uses the existing
	:func:`allocate_scrap_absorbed_cost` pool split (shared integer rate when
	currency precision is 0). Returns True when rates were applied.
	"""
	if not historical_zero_product_reject_needs_repair(doc):
		return False
	applied = allocate_scrap_absorbed_cost(doc)
	if applied:
		from erpnext_extensions.iran_accounting.manufacture_output_contract import (
			claim_product_reject_ownership,
		)

		claim_product_reject_ownership(doc)
	return bool(applied)


def historical_zero_reject_only_needs_repair(doc) -> bool:
	"""True when Manufacture has zero MAIN_FG and illegal zero MAIN_PRODUCT_REJECT.

	SFG-stage Manufactures may record the entire completed qty as Scrap → Reject
	warehouse with no MAIN_FG Quarantine row (e.g. MAT-STE-2026-27570). Job Card
	``finished_good`` remains the stage SFG item — Reject is STE disposition, not
	a different JC finished item. CASE F
	(:func:`historical_zero_product_reject_needs_repair`) requires MAIN_FG and
	therefore does not run; valued consume posts fully to Stock Adjustment until
	the shared absorbed-cost allocator prices Reject. Intentional zero
	(``allow_zero_valuation_rate``) is excluded.
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return False
	if cint(doc.get("docstatus")) != 1:
		return False
	if not is_irr_company(doc.get("company")):
		return False
	classified = classify_manufacture_outputs(doc)
	if classified.get(CLASS_MAIN_FG):
		return False
	rejects = classified.get(CLASS_MAIN_PRODUCT_REJECT) or []
	if not rejects:
		return False
	consume_amt = sum(flt(row.get("basic_amount")) for row in (doc.get("items") or []) if row.get("s_warehouse"))
	if consume_amt <= 0.5:
		return False
	for row in rejects:
		if _row_qty(row) <= 0:
			continue
		if cint(row.get("allow_zero_valuation_rate")):
			continue
		if abs(flt(row.get("basic_rate"))) <= 1e-9 and abs(flt(row.get("valuation_rate"))) <= 1e-9:
			return True
	return False


def allocate_reject_only_absorbed_cost(doc) -> bool:
	"""Allocate eligible manufacture cost onto MAIN_PRODUCT_REJECT when no MAIN_FG.

	Delegates to :func:`allocate_scrap_absorbed_cost` (shared Main+Reject /
	Reject-only model). Material pool → integer ``basic_rate``; header
	``additional_costs`` → row ``additional_cost`` via ``_spread_operating_cost``.
	Composition leftover remains native TYPE C Stock Adjustment.
	"""
	if doc.doctype != "Stock Entry" or doc.purpose != "Manufacture":
		return False
	if not is_irr_company(doc.company):
		return False
	if not _has_reject_only(doc):
		return False
	return allocate_scrap_absorbed_cost(doc)


def repair_historical_zero_reject_only(doc) -> bool:
	"""Price illegal zero MAIN_PRODUCT_REJECT on reject-only historical Manufacture."""
	if not historical_zero_reject_only_needs_repair(doc):
		return False
	applied = allocate_reject_only_absorbed_cost(doc)
	if applied:
		from erpnext_extensions.iran_accounting.manufacture_output_contract import (
			claim_product_reject_ownership,
		)

		claim_product_reject_ownership(doc)
	return bool(applied)


def historical_zero_component_scrap_needs_repair(doc) -> bool:
	"""True when submitted Manufacture has illegal zero COMPONENT_SCRAP.

	SFG / input-material scrap of a consumed item must keep the issued rate.
	``allow_zero_valuation_rate`` intentional bulk zero is excluded. Distinct
	from MAIN_PRODUCT_REJECT zero repair (same-as-FG absorbed cost).
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return False
	if cint(doc.get("docstatus")) != 1:
		return False
	if not is_irr_company(doc.get("company")):
		return False
	classified = classify_manufacture_outputs(doc)
	currency = get_company_currency(doc.company)
	for row in classified.get(CLASS_COMPONENT_SCRAP) or []:
		if _row_qty(row) <= 0:
			continue
		if cint(row.get("allow_zero_valuation_rate")):
			continue
		if is_intentional_bulk_scrap_zero(row):
			continue
		issued = _issued_rate_for_component(doc, row)
		if issued <= 0:
			continue
		issued = round_monetary_rate(issued, currency)
		if abs(flt(row.get("basic_rate"))) <= 1e-9 and abs(flt(row.get("valuation_rate"))) <= 1e-9:
			return True
		if abs(flt(row.get("basic_rate")) - issued) > ISSUED_RATE_TOLERANCE:
			return True
	return False


def repair_historical_zero_component_scrap(doc) -> bool:
	"""Price illegal zero COMPONENT_SCRAP and restore FG residual pool."""
	if not historical_zero_component_scrap_needs_repair(doc):
		return False
	applied = apply_component_scrap_issued_rates(doc)
	good_rows = [
		row
		for row in (doc.get("items") or [])
		if row.get("is_finished_item") and row.get("t_warehouse")
	]
	if applied and len(good_rows) == 1:
		_restore_finished_good_as_residual(doc, good_rows[0])
	return bool(applied)


def historical_negative_additional_cost_needs_repair(doc) -> bool:
	"""True when negative header additional cost is missing from FG SED amount.

	Healthy SLE/GL already absorb the negative operating into FG stock value.
	Stale SED that keeps material-only ``amount`` (additional_cost cleared) must
	be corrected so SED ↔ SLE do not drift and SLE←SED sync cannot destroy GL.
	"""
	if getattr(doc, "doctype", None) != "Stock Entry" or doc.get("purpose") != "Manufacture":
		return False
	if cint(doc.get("docstatus")) != 1:
		return False
	if not is_irr_company(doc.get("company")):
		return False
	header = _header_operating_cost(doc)
	if header >= -0.5:
		return False
	good_rows = [
		row
		for row in (doc.get("items") or [])
		if row.get("is_finished_item") and row.get("t_warehouse")
	]
	if len(good_rows) != 1:
		return False
	fg = good_rows[0]
	currency = get_company_currency(doc.company)
	outgoing = sum(
		flt(row.get("basic_amount")) for row in (doc.get("items") or []) if row.get("s_warehouse")
	)
	other_incoming = sum(
		flt(row.get("basic_amount"))
		for row in (doc.get("items") or [])
		if _is_incoming(row) and row is not fg
	)
	expected_amount = round_currency(outgoing + header - other_incoming, currency)
	if expected_amount < 0:
		return False
	return abs(flt(fg.get("amount")) - flt(expected_amount)) > 1.0


def repair_historical_negative_additional_cost(doc) -> bool:
	"""Persist negative header operating onto FG SED amount / valuation_rate."""
	if not historical_negative_additional_cost_needs_repair(doc):
		return False
	currency = get_company_currency(doc.company)
	header = _header_operating_cost(doc)
	good_rows = [
		row
		for row in (doc.get("items") or [])
		if row.get("is_finished_item") and row.get("t_warehouse")
	]
	fg = good_rows[0]
	classified = classify_manufacture_outputs(doc)
	product_rows = [fg] + list(classified.get(CLASS_MAIN_PRODUCT_REJECT) or [])
	# Reject/scrap keep material amounts; entire negative header on FG.
	for row in product_rows[1:]:
		row.additional_cost = 0
		qty = _row_qty(row)
		row.amount = round_currency(flt(row.get("basic_amount")) + _capitalized(row), currency)
		if qty:
			row.valuation_rate = integer_valuation_rate_from_amount(row.amount, qty, currency)
	fg.additional_cost = round_currency(header, currency)
	qty = _row_qty(fg)
	fg.amount = round_currency(flt(fg.get("basic_amount")) + _capitalized(fg), currency)
	if qty:
		fg.valuation_rate = integer_valuation_rate_from_amount(fg.amount, qty, currency)
	if flt(fg.amount):
		fg.allow_zero_valuation_rate = 0
	return True


def apply_iran_manufacture_output_contract(doc, method=None) -> bool:
	"""Canonical Iran Manufacture output contract (submit and RIV).

	v5.3.3 drafts and stamped documents: Component Scrap at issued rate, then
	equivalent-unit Stage Output allocation when Co-Products participate.

	Unstamped submitted historical documents run only the explicit illegal-zero /
	negative-addl repair lane:

	- MAIN_PRODUCT_REJECT zero (Main+Reject and Reject-only)
	- COMPONENT_SCRAP zero / issued-rate mismatch (``allow_zero`` unset)
	- Negative header Additional Costs missing from FG SED amount
	"""
	if doc.doctype != "Stock Entry" or doc.purpose != "Manufacture":
		return False
	if not is_irr_company(doc.company):
		return False

	from erpnext_extensions.iran_accounting.manufacture_output_contract import (
		apply_same_item_multi_fg,
		apply_same_item_output_family,
		assert_multi_fg_fail_closed,
		claim_product_reject_ownership,
		claim_stage_co_ownership,
		same_item_output_family_supported,
	)
	from erpnext_extensions.iran_accounting.manufacture_stage_costing import (
		allocate_stage_output_cost,
		assert_bridged_stage_outputs_priced,
		clear_core_auto_valuation_for_stage_bridge,
		has_stage_participating_co_product,
		snapshot_equivalent_factors_from_sources,
		stamp_contract_version,
		uses_v533_contract,
		validate_job_card_secondary_match,
	)

	if not uses_v533_contract(doc):
		# Unstamped submitted historical: only explicit illegal-zero / negative-addl
		# repairs run. Full v5.3.3+ contract remains draft/stamped-era deterministic.
		applied = False
		if repair_historical_zero_product_reject(doc):
			applied = True
		elif repair_historical_zero_reject_only(doc):
			applied = True
		elif repair_historical_zero_component_scrap(doc):
			applied = True
		if repair_historical_negative_additional_cost(doc):
			applied = True
		return applied

	stamp_contract_version(doc)
	clear_core_auto_valuation_for_stage_bridge(doc)
	clear_core_auto_valuation_for_product_reject_bridge(doc)
	validate_job_card_secondary_match(doc)
	snapshot_equivalent_factors_from_sources(doc)

	component_applied = apply_component_scrap_issued_rates(doc)
	# Priority 1: STAGE_CO (existing equivalent-factor allocator).
	if allocate_stage_output_cost(doc):
		# Only claim when participating Co-Products actually own the pool.
		# (allocate_stage_output_cost may also restore FG for finance-excluded By.)
		if has_stage_participating_co_product(doc):
			claim_stage_co_ownership(doc)
		assert_bridged_stage_outputs_priced(doc)
		assert_bridged_product_reject_priced(doc)
		assert_bridged_component_scrap_priced(doc)
		return True
	assert_bridged_stage_outputs_priced(doc)
	# Priority 2a: same-item multi-FG + same-item product reject (retain sample stays FG).
	if same_item_output_family_supported(doc):
		applied = apply_same_item_output_family(doc) or component_applied
		assert_bridged_product_reject_priced(doc)
		assert_bridged_component_scrap_priced(doc)
		return applied
	# Priority 2: Product Reject (Main + Reject absorbed-cost path).
	if _has_product_reject(doc):
		# Multi-FG + Product Reject is unsupported — fail closed before inventing economics.
		assert_multi_fg_fail_closed(doc)
		applied = allocate_scrap_absorbed_cost(doc, method) or component_applied
		if applied:
			claim_product_reject_ownership(doc)
		assert_bridged_product_reject_priced(doc)
		assert_bridged_component_scrap_priced(doc)
		return applied
	# Priority 2b: Reject-only — same allocator, no MAIN_FG (v5.7.0 policy).
	if _has_reject_only(doc):
		applied = allocate_scrap_absorbed_cost(doc, method) or component_applied
		if applied:
			claim_product_reject_ownership(doc)
		assert_bridged_product_reject_priced(doc)
		assert_bridged_component_scrap_priced(doc)
		return applied
	# Priority 3: SAME_ITEM_MULTI_FG (unified contract Phase 1).
	if apply_same_item_multi_fg(doc):
		assert_bridged_product_reject_priced(doc)
		assert_bridged_component_scrap_priced(doc)
		return True
	# Ambiguous Multi-FG that no strategy claimed → BLOCK.
	assert_multi_fg_fail_closed(doc)
	# Priority 4: existing single-FG / component-scrap residual paths.
	if component_applied:
		good_rows = [
			row
			for row in (doc.get("items") or [])
			if row.get("is_finished_item") and row.get("t_warehouse")
		]
		if len(good_rows) == 1:
			_restore_finished_good_as_residual(doc, good_rows[0])
		assert_bridged_product_reject_priced(doc)
		assert_bridged_component_scrap_priced(doc)
		return True
	if _erpnext_manufacture_state_is_valid(doc):
		assert_bridged_product_reject_priced(doc)
		assert_bridged_component_scrap_priced(doc)
		return False
	applied = allocate_scrap_absorbed_cost(doc, method)
	assert_bridged_product_reject_priced(doc)
	assert_bridged_component_scrap_priced(doc)
	return applied
