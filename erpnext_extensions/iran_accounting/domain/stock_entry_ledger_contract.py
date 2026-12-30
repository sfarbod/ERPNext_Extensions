# Copyright (c) 2026, ERPNext Extensions contributors
"""Fail-fast ledger contract: verify capitalization-aware Stock Entry row → SLE → GL (IRR)."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt

from erpnext_extensions.iran_accounting.domain.currency import (
	get_company_currency,
	get_currency_precision,
	integer_valuation_rate_from_amount,
	is_irr_company,
	rate_is_fractional,
	round_currency,
	round_row_amount_financial,
)
from erpnext_extensions.iran_accounting.domain.qty_rate_amount import compose_stock_entry_row_amount
from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
	assert_stock_entry_row_sle_mirror,
	stock_entry_row_amount,
	sum_stock_entry_row_amounts,
)
from erpnext_extensions.iran_accounting.domain.transfer_additional_cost import (
	collect_transfer_additional_cost_failures,
	transfer_has_additional_cost,
)
from erpnext_extensions.iran_accounting.validation import (
	assert_no_fractional_irr_gl,
	assert_no_fractional_irr_sle,
	fetch_gl_rows,
	fractional_gl_fields,
	fractional_sle_fields,
	gl_debit_credit_totals,
)
from erpnext_extensions.iran_accounting.zero_value_transfer import (
	ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES,
	expected_balanced_transfer_gl_magnitude,
)


def _assert_type_c_manufacture_residual(doc, sle_sum: float, signed_net: float, company: str) -> list[str]:
	"""Prove TYPE C voucher-level residual matches classifier exactly — no tolerance.

	For TYPE C: expected_net = Σ(incoming capitalization) − residual.
	With no real capitalization this is simply −residual (e.g. MAT-STE-2026-37762).
	"""
	if doc.purpose != "Manufacture":
		return []
	from erpnext_extensions.iran_accounting.domain.manufacture_irr_residual import (
		CLASS_TYPE_C,
		classify_manufacture_irr_residual,
		uses_type_c_sa_residual_policy,
	)

	if not uses_type_c_sa_residual_policy(doc):
		return []

	result = classify_manufacture_irr_residual(doc)
	if result.classification != CLASS_TYPE_C:
		return []

	ccy = get_company_currency(company)
	incoming_cap = sum(
		flt(row.get("additional_cost")) + flt(row.get("landed_cost_voucher_amount"))
		for row in (doc.get("items") or [])
		if row.get("t_warehouse")
	)
	expected_net = round_currency(incoming_cap - result.residual, ccy)
	failures = []
	if flt(signed_net) != flt(expected_net):
		failures.append(
			f"{doc.doctype} {doc.name}: TYPE C signed Σ row.amount {signed_net} "
			f"!= expected {expected_net} (cap {incoming_cap} − residual {result.residual})"
		)
	if flt(sle_sum) != flt(expected_net):
		failures.append(
			f"{doc.doctype} {doc.name}: TYPE C Σ SLE {sle_sum} "
			f"!= expected {expected_net} (cap {incoming_cap} − residual {result.residual})"
		)
	return failures


def _tol(company: str) -> float:
	ccy = get_company_currency(company)
	precision = get_currency_precision(ccy)
	return 1.0 if precision == 0 else (1.0 / (10**precision))


def _fail(doc, row, relationship: str, expected, actual) -> str:
	item = getattr(row, "item_code", None) or row.get("item_code")
	name = getattr(row, "name", None) or row.get("name")
	idx = getattr(row, "idx", None) or row.get("idx")
	return (
		f"{doc.doctype} {doc.name} row {idx} item={item} name={name}: "
		f"{relationship} expected={expected} actual={actual}"
	)


def signed_net_row_amount_sum(doc) -> float:
	"""Σ signed row.amount by warehouse direction (transfer rows excluded from net)."""
	total = 0.0
	for row in doc.get("items") or []:
		amt = stock_entry_row_amount(row, doc.company)
		if row.get("s_warehouse") and row.get("t_warehouse"):
			continue
		if row.get("t_warehouse"):
			total += amt
		elif row.get("s_warehouse"):
			total -= amt
	return total


def expected_header_totals(doc) -> tuple[float, float]:
	"""Incoming/outgoing header = Σ row.amount per leg (no post-sum round)."""
	inc = out = 0.0
	for row in doc.get("items") or []:
		amt = stock_entry_row_amount(row, doc.company)
		if row.get("t_warehouse"):
			inc += amt
		if row.get("s_warehouse"):
			out += amt
	return inc, out


def _gl_stock_account_net(gl_rows: list[dict], company: str) -> float:
	"""Net of Stock-type GL legs, excluding SABE A2 WIP/stock counter-entries.

	Manufacture A2 posts localization to ``621301`` balanced against WIP/Stock.
	Those partner stock legs are not SLE movements; including them would break
	``|GL stock net| == |Σ SLE|`` even when inventory ledgers are coherent.
	"""
	stock_accounts = set(
		frappe.db.sql_list(
			"""
			select name from `tabAccount`
			where company=%s and account_type='Stock' and is_group=0
			""",
			company,
		)
	)
	net = 0.0
	for row in gl_rows:
		if row.get("account") not in stock_accounts:
			continue
		remarks = str(row.get("remarks") or "")
		if "IRR_SABE_A2|" in remarks or "IRR SABE integer localization" in remarks:
			continue
		net += flt(row.get("debit")) - flt(row.get("credit"))
	return net


def _single_manufacture_fg_row(doc, row) -> bool:
	"""True for the sole Manufacture finished-good incoming row (pool residual owner)."""
	if getattr(doc, "purpose", None) != "Manufacture":
		return False
	if not row.get("is_finished_item") or not row.get("t_warehouse"):
		return False
	fg_count = sum(
		1 for r in doc.get("items") or [] if r.get("is_finished_item") and r.get("t_warehouse")
	)
	return fg_count == 1


def _r2_transfer_qty(row) -> float:
	return flt(
		row.get("transfer_qty") if row.get("transfer_qty") not in (None, "") else row.get("qty")
	)


def _r2_residual_within_bound(row, company: str) -> bool:
	"""True when |basic_amount − qty×integer basic_rate| ≤ R2 bound and rate is HALF_UP(amount/qty)."""
	from erpnext_extensions.iran_accounting.domain.currency import (
		amount_is_fractional,
		amount_rate_qty_residual,
		round_monetary_rate,
	)
	from erpnext_extensions.iran_accounting.manufacture_output_contract import (
		r2_representation_bound,
	)

	ccy = get_company_currency(company)
	transfer_qty = _r2_transfer_qty(row)
	if transfer_qty <= 0 or row.get("basic_rate") is None:
		return False
	if amount_is_fractional(row.get("basic_amount"), ccy):
		return False
	if amount_is_fractional(row.get("amount"), ccy):
		return False
	if rate_is_fractional(row.basic_rate, ccy):
		return False
	# Representational rate must match ROUND_HALF_UP(amount / qty).
	expected_rate = round_monetary_rate(flt(row.basic_amount) / transfer_qty, ccy)
	if abs(flt(row.basic_rate) - flt(expected_rate)) > 1e-9:
		return False
	residual = amount_rate_qty_residual(
		flt(row.basic_amount), transfer_qty, flt(row.basic_rate), ccy
	)
	return abs(flt(residual)) <= r2_representation_bound(transfer_qty) + 1e-9


def _manufacture_fg_amount_authoritative(doc, row, company: str) -> bool:
	"""True when Manufacture FG basic_amount may carry an R2 rate residual.

	Single-FG absorbs the pool residual into basic_amount. SAME_ITEM_MULTI_FG
	does the same per owned share (amount authoritative; integer basic_rate is
	representational). Closed-plan stamps are in-memory only and do not survive
	``get_doc`` reload in ``enforce_stock_entry_ledger_contract``, so Multi-FG
	is also recognized by durable topology + R2 bound.
	"""
	if _single_manufacture_fg_row(doc, row):
		return True
	if getattr(doc, "purpose", None) != "Manufacture":
		return False
	if not row.get("is_finished_item") or not row.get("t_warehouse"):
		return False

	from erpnext_extensions.iran_accounting.domain.currency import amount_rate_qty_residual
	from erpnext_extensions.iran_accounting.manufacture_output_contract import (
		r2_representation_bound,
		row_is_allocation_owned,
	)

	if row_is_allocation_owned(doc, row):
		return True

	fg_rows = [
		r
		for r in (doc.get("items") or [])
		if r.get("is_finished_item") and r.get("t_warehouse")
	]
	if len(fg_rows) < 2:
		return False
	item_codes = {(r.get("item_code") or "") for r in fg_rows}
	if len(item_codes) != 1 or "" in item_codes:
		return False
	warehouses = {(r.get("t_warehouse") or "").strip() for r in fg_rows}
	if len(warehouses) < 2 or "" in warehouses:
		return False

	ccy = get_company_currency(company)
	transfer_qty = _r2_transfer_qty(row)
	if transfer_qty <= 0 or row.get("basic_rate") is None:
		return False
	residual = amount_rate_qty_residual(
		flt(row.basic_amount), transfer_qty, flt(row.basic_rate), ccy
	)
	return abs(flt(residual)) <= r2_representation_bound(transfer_qty) + 1e-9


def _manufacture_stage_secondary_amount_authoritative(doc, row, company: str) -> bool:
	"""Removed: STAGE_CO secondaries are rate-authoritative (always False).

	Kept as a named stub so older tests/callers fail closed instead of ImportError.
	Composition leftovers must post as TYPE C Stock Adjustment, not row R2.
	"""
	return False


def _manufacture_output_amount_authoritative(doc, row, company: str) -> bool:
	"""Manufacture amount-authoritative gate (FG residual / SAME_ITEM_MULTI_FG R2 only).

	STAGE_CO documents (participating Co-/By-Product) are fully rate-authoritative
	for FG and secondaries: ``basic_amount`` must equal ``transfer_qty × integer
	basic_rate``. Composition leftovers post as TYPE C Stock Adjustment via
	``value_difference`` — not as hidden row R2 residuals.
	"""
	from erpnext_extensions.iran_accounting.manufacture_stage_costing import (
		has_stage_participating_co_product,
	)

	if has_stage_participating_co_product(doc):
		return False
	return _manufacture_fg_amount_authoritative(doc, row, company)


def _sle_warehouse_clear_absorb_authority(doc, row) -> bool:
	"""True when posted SLE proves genuine full-warehouse ABSORB for this SED.

	HALF_UP-consistent ``(amount, rate, qty)`` alone is not authority — any integer
	amount can satisfy R2. Require the live SLE for this voucher detail to be an
	outgoing consume-to-zero whose movement magnitude matches SED.basic_amount
	(remirror contract). In-memory ``iran_sle_authoritative_amount`` from
	``refresh_sle_authoritative_sed_from_ledger`` is accepted as the same stamp
	before ``enforce`` reloads the doc.
	"""
	flags = getattr(row, "flags", None)
	if flags is not None and getattr(flags, "iran_sle_authoritative_amount", None) is not None:
		return True

	detail_no = row.get("name")
	voucher_no = getattr(doc, "name", None)
	if not detail_no or not voucher_no:
		return False

	sle = frappe.db.get_value(
		"Stock Ledger Entry",
		{
			"voucher_type": "Stock Entry",
			"voucher_no": voucher_no,
			"voucher_detail_no": detail_no,
			"is_cancelled": 0,
		},
		["actual_qty", "qty_after_transaction", "stock_value_difference", "stock_value"],
		as_dict=True,
	)
	if not sle:
		return False
	# Outgoing warehouse clear only.
	if flt(sle.actual_qty) >= 0:
		return False
	if abs(flt(sle.qty_after_transaction)) > 1e-9:
		return False
	if abs(flt(sle.stock_value)) > 0.5:
		return False
	movement = abs(flt(sle.stock_value_difference))
	basic_amount = abs(flt(row.get("basic_amount")))
	return abs(movement - basic_amount) <= 0.5


def _manufacture_consume_absorb_amount_authoritative(doc, row, company: str) -> bool:
	"""True for Manufacture/Repack/MCFM outgoing ABSORB Class A residuals.

	Full-warehouse consume clears Bin.stock_value onto SLE, then
	``refresh_sle_authoritative_sed_from_ledger`` remirrors that magnitude onto
	SED.basic_amount. Integer ``basic_rate`` stays
	``ROUND_HALF_UP(amount / qty)`` and the |amount − qty×rate| gap is a Class A
	representational residual bounded by ``r2_representation_bound(qty)`` — not a
	composition bug.

	R2 bound alone is insufficient (HALF_UP identity). Also require genuine
	ABSORB authority via SLE warehouse-clear match or the remirror stamp.
	STAGE_CO FG/secondaries stay rate-authoritative via the FG gate; this path
	covers outgoing consume legs only.
	"""
	from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
		DOCUMENT_AMOUNT_AUTHORITY_PURPOSES,
	)

	purpose = getattr(doc, "purpose", None) or ""
	if purpose not in DOCUMENT_AMOUNT_AUTHORITY_PURPOSES:
		return False
	# One-sided outgoing consume (not transfer, not FG/incoming).
	if not row.get("s_warehouse") or row.get("t_warehouse"):
		return False
	if row.get("is_finished_item"):
		return False
	if not _r2_residual_within_bound(row, company):
		return False
	# Exact qty×rate already satisfies composition — no ABSORB exemption needed
	# (avoids SLE lookup for identity rows).
	exp_basic = round_row_amount_financial(
		_r2_transfer_qty(row), row.get("basic_rate"), get_company_currency(company)
	)
	if abs(flt(row.get("basic_amount")) - flt(exp_basic)) <= _tol(company):
		return False
	return _sle_warehouse_clear_absorb_authority(doc, row)


def _assert_row_composition(doc, company: str) -> list[str]:
	"""Verify rate-first IRR composition (verifier, not calculator).

	- basic_rate / valuation_rate must be integer (IRR)
	- basic_amount == ROUND_HALF_UP(transfer_qty × integer basic_rate)
	  except Manufacture amount-authoritative FG pool shares:
	  single-FG residual or SAME_ITEM_MULTI_FG R2 (STAGE_CO secondaries excluded);
	  and Manufacture/Repack/MCFM outgoing ABSORB Class A residuals
	  (``_manufacture_consume_absorb_amount_authoritative``)
	- amount == basic_amount + additional_cost + LCV
	- valuation_rate == ROUND_HALF_UP(amount / transfer_qty); amount remains authoritative
	  **except** source-linked consumption returns that keep rate-authoritative
	  identity (``valuation_rate = basic_rate`` and Class A residual == 0). For
	  fractional return qty, no integer amount satisfies
	  ``ROUND_HALF_UP(amount / qty) == source_rate`` while also equaling
	  ``ROUND_HALF_UP(qty × source_rate)``. Inventory movement stays the
	  rate-first amount; SLE mirrors ``row.amount``.
	"""
	from erpnext_extensions.iran_accounting.domain.qty_rate_amount import (
		source_linked_return_keeps_rate_authoritative,
	)

	failures = []
	ccy = get_company_currency(company)
	tol = _tol(company)
	for row in doc.get("items") or []:
		transfer_qty = _r2_transfer_qty(row)
		if row.get("basic_rate") is not None and rate_is_fractional(row.basic_rate, ccy):
			failures.append(
				_fail(doc, row, "basic_rate integer IRR", "ROUND_HALF_UP(basic_rate,0)", row.basic_rate)
			)
		if row.get("valuation_rate") is not None and rate_is_fractional(row.valuation_rate, ccy):
			failures.append(
				_fail(
					doc,
					row,
					"valuation_rate integer IRR",
					"ROUND_HALF_UP(valuation_rate,0)",
					row.valuation_rate,
				)
			)

		if row.get("basic_rate") is not None and transfer_qty:
			exp_basic = round_row_amount_financial(transfer_qty, row.basic_rate, ccy)
			amount_auth = _manufacture_output_amount_authoritative(doc, row, company)
			if not amount_auth:
				from erpnext_extensions.iran_accounting.domain.temporary_valuation_adjustment import (
					native_outgoing_r2_amount_authoritative,
				)

				amount_auth = native_outgoing_r2_amount_authoritative(doc, row, company)
			if not amount_auth:
				amount_auth = _manufacture_consume_absorb_amount_authoritative(doc, row, company)
			if abs(flt(row.basic_amount) - exp_basic) > tol and not amount_auth:
				failures.append(
					_fail(
						doc,
						row,
						"basic_amount == transfer_qty × integer basic_rate",
						exp_basic,
						row.basic_amount,
					)
				)

		exp_amount = compose_stock_entry_row_amount(row, ccy)
		if abs(flt(row.amount) - exp_amount) > tol:
			failures.append(
				_fail(
					doc,
					row,
					"amount ≈ basic_amount + additional_cost + landed_cost_voucher_amount",
					exp_amount,
					row.amount,
				)
			)

		if transfer_qty and flt(row.amount):
			# Narrow exception: source-linked return keeps source outgoing rate.
			# Amount stays ROUND(qty×rate); ROUND(amount/qty) may diverge.
			if source_linked_return_keeps_rate_authoritative(doc, row, ccy):
				continue
			exp_rate = integer_valuation_rate_from_amount(row.amount, transfer_qty, ccy)
			if abs(flt(row.valuation_rate) - exp_rate) > tol:
				failures.append(
					_fail(
						doc,
						row,
						"valuation_rate == ROUND_HALF_UP(amount / transfer_qty)",
						exp_rate,
						row.valuation_rate,
					)
				)
	return failures


def _assert_irr_rate_rounding_residual_gl(doc, gl_rows: list[dict], company: str) -> list[str]:
	"""Inventory Class A residual must post to Stock Adjustment (v5.5.45); not Financial Round Off."""
	from erpnext_extensions.iran_accounting.domain.irr_rounding_residual import (
		expected_round_off_gl_totals,
		is_irr_inventory_valuation_residual_gl,
		is_irr_rate_rounding_residual_gl,
		resolve_company_round_off,
		resolve_company_stock_adjustment_residual,
		uses_stock_adjustment_for_irr_residual,
	)

	failures = []
	exp = expected_round_off_gl_totals(doc)
	use_sa = uses_stock_adjustment_for_irr_residual(doc)
	residual_rows = [r for r in gl_rows if is_irr_rate_rounding_residual_gl(r, company=company)]
	dest_label = "Stock Adjustment" if use_sa else "Round Off"

	if not exp["net_signed_debit"]:
		if residual_rows:
			failures.append(
				f"{doc.doctype} {doc.name}: zero IRR rate residual but {dest_label} residual GL present"
			)
		return failures

	if not residual_rows:
		failures.append(
			f"{doc.doctype} {doc.name}: expected IRR {dest_label} residual GL "
			f"(net_signed_debit={exp['net_signed_debit']}) but none posted "
			f"(partner/config must fail closed)"
		)
		return failures

	if len(residual_rows) != 1:
		failures.append(
			f"{doc.doctype} {doc.name}: expected 1 IRR {dest_label} residual GL row, "
			f"got {len(residual_rows)}"
		)
		return failures

	row = residual_rows[0]
	if use_sa:
		cfg = resolve_company_stock_adjustment_residual(company, require=False)
		# Must not land on Financial Round Off.
		ro_acc = frappe.get_cached_value("Company", company, "round_off_account")
		if ro_acc and row.get("account") == ro_acc:
			failures.append(
				f"{doc.doctype} {doc.name}: inventory valuation residual posted to Financial "
				f"Round Off {ro_acc}; must use Stock Adjustment"
			)
		if not is_irr_inventory_valuation_residual_gl(row, company=company):
			failures.append(
				f"{doc.doctype} {doc.name}: residual GL missing inventory Stock Adjustment marker/remark"
			)
	else:
		cfg = resolve_company_round_off(company, require=False)

	if cfg.get("account") and row.get("account") != cfg["account"]:
		failures.append(
			f"{doc.doctype} {doc.name}: residual {dest_label} account {row.get('account')} "
			f"!= expected {cfg.get('account')}"
		)
	if cfg.get("cost_center") and row.get("cost_center") != cfg["cost_center"]:
		failures.append(
			f"{doc.doctype} {doc.name}: residual {dest_label} cost center {row.get('cost_center')} "
			f"!= expected {cfg.get('cost_center')}"
		)
	if flt(row.get("debit")) != flt(exp["debit"]) or flt(row.get("credit")) != flt(exp["credit"]):
		failures.append(
			f"{doc.doctype} {doc.name}: residual {dest_label} GL debit/credit "
			f"{row.get('debit')}/{row.get('credit')} != expected {exp['debit']}/{exp['credit']}"
		)
	return failures


def _assert_additional_cost_gl(doc, gl_rows: list[dict]) -> list[str]:
	failures = []
	add_accounts = {
		t.expense_account
		for t in doc.get("additional_costs") or []
		if t.expense_account and flt(t.base_amount)
	}
	if not add_accounts:
		return failures
	posted = {r.get("account") for r in gl_rows if flt(r.get("credit")) or flt(r.get("debit"))}
	missing = add_accounts - posted
	for account in sorted(missing):
		failures.append(
			f"{doc.doctype} {doc.name}: Additional Cost GL missing for expense_account={account}"
		)
	return failures


def _assert_lcv_gl(doc, gl_rows: list[dict]) -> list[str]:
	failures = []
	has_lcv = any(flt(r.get("landed_cost_voucher_amount")) for r in doc.get("items") or [])
	if not has_lcv:
		return failures
	# Presence check: remarks or accounts from linked LCV — at minimum GL must be balanced
	# and inventory net should reflect capitalization (covered elsewhere). Detect LCV remarks.
	lcv_remarks = [
		r
		for r in gl_rows
		if "LCV" in (r.get("remarks") or "") or "Landed Cost" in (r.get("remarks") or "")
	]
	if not lcv_remarks:
		# Soft signal: if LCV amount on rows, expect non-transfer SE to have extra credit legs
		# beyond pure stock pairs. Fail explicitly for clarity.
		failures.append(
			f"{doc.doctype} {doc.name}: landed_cost_voucher_amount present on items "
			f"but no LCV-related GL remarks found"
		)
	return failures


def collect_ledger_contract_failures(voucher_no: str, company: str) -> list[str]:
	if not frappe.db.exists("Stock Entry", voucher_no):
		return [f"Stock Entry {voucher_no} not found"]

	doc = frappe.get_doc("Stock Entry", voucher_no)
	failures = list(assert_stock_entry_row_sle_mirror(voucher_no, company))
	failures.extend(_assert_row_composition(doc, company))

	row_gross = sum_stock_entry_row_amounts(doc)
	sle_sum = flt(
		frappe.db.sql(
			"""
			select coalesce(sum(stock_value_difference), 0)
			from `tabStock Ledger Entry`
			where voucher_type='Stock Entry' and voucher_no=%s and is_cancelled=0
			""",
			voucher_no,
		)[0][0]
	)
	sle_pos = flt(
		frappe.db.sql(
			"""
			select coalesce(sum(stock_value_difference), 0)
			from `tabStock Ledger Entry`
			where voucher_type='Stock Entry' and voucher_no=%s and is_cancelled=0
			  and stock_value_difference > 0
			""",
			voucher_no,
		)[0][0]
	)

	signed_net = signed_net_row_amount_sum(doc)
	transfer_with_cost = transfer_has_additional_cost(doc)
	if transfer_with_cost:
		failures.extend(
			collect_transfer_additional_cost_failures(
				doc, fetch_gl_rows("Stock Entry", voucher_no) if doc.docstatus == 1 else None
			)
		)
	elif doc.purpose in ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES and flt(doc.value_difference) == 0:
		if sle_sum != 0:
			failures.append(
				f"{doc.doctype} {doc.name}: transfer Σ SLE movement must be 0, got {sle_sum}"
			)
		if abs(sle_pos - row_gross) != 0:
			failures.append(
				f"{doc.doctype} {doc.name}: transfer |Σ SLE+| {sle_pos} != Σ row.amount {row_gross}"
			)
	else:
		if sle_sum != signed_net:
			failures.append(
				f"{doc.doctype} {doc.name}: Σ SLE {sle_sum} != signed Σ row.amount {signed_net}"
			)
		if abs(sle_sum) != row_gross and doc.purpose in ("Material Receipt", "Material Issue"):
			failures.append(
				f"{doc.doctype} {doc.name}: |Σ SLE| {abs(sle_sum)} != Σ row.amount {row_gross}"
			)
		failures.extend(_assert_type_c_manufacture_residual(doc, sle_sum, signed_net, company))


	exp_inc, exp_out = expected_header_totals(doc)
	if flt(doc.total_incoming_value) != exp_inc:
		failures.append(
			f"{doc.doctype} {doc.name}: header incoming {doc.total_incoming_value} != Σ row.amount in {exp_inc}"
		)
	if flt(doc.total_outgoing_value) != exp_out:
		failures.append(
			f"{doc.doctype} {doc.name}: header outgoing {doc.total_outgoing_value} != Σ row.amount out {exp_out}"
		)

	if doc.docstatus == 1:
		gl_rows = fetch_gl_rows("Stock Entry", voucher_no)
		debit, credit = gl_debit_credit_totals(gl_rows)
		gl_net = debit - credit
		gl_stock_net = _gl_stock_account_net(gl_rows, company)

		if transfer_with_cost:
			pass  # GL already compared account by account above
		elif doc.purpose in ZERO_VALUE_TRANSFER_STOCK_ENTRY_PURPOSES and flt(doc.value_difference) == 0:
			expected_gl_mag = expected_balanced_transfer_gl_magnitude(doc)
			if max(debit, credit) != expected_gl_mag:
				failures.append(
					f"{doc.doctype} {doc.name}: GL magnitude {max(debit, credit)} "
					f"!= expected transfer GL {expected_gl_mag}"
				)
		else:
			if abs(gl_stock_net) != abs(sle_sum):
				failures.append(
					f"{doc.doctype} {doc.name}: |GL stock net| {abs(gl_stock_net)} != |Σ SLE| {abs(sle_sum)}"
				)
			if gl_net != 0:
				failures.append(f"{doc.doctype} {doc.name}: GL debit-credit net must be 0, got {gl_net}")
			failures.extend(_assert_additional_cost_gl(doc, gl_rows))
			failures.extend(_assert_lcv_gl(doc, gl_rows))
			failures.extend(_assert_irr_rate_rounding_residual_gl(doc, gl_rows, company))

		from erpnext_extensions.iran_accounting.domain.temporary_valuation_adjustment import (
			allows_fractional_sabe,
		)

		tva_fractional = allows_fractional_sabe(voucher_no)
		if not assert_no_fractional_irr_gl("Stock Entry", voucher_no, company):
			bad = []
			for row in gl_rows:
				bad.extend(fractional_gl_fields(row, company))
			failures.append(f"{doc.doctype} {doc.name}: fractional IRR in GL: {bad[:3]}")
		if not tva_fractional and not assert_no_fractional_irr_sle("Stock Entry", voucher_no, company):
			from erpnext_extensions.iran_accounting.validation import fetch_sle_rows

			bad = []
			for row in fetch_sle_rows("Stock Entry", voucher_no):
				bad.extend(fractional_sle_fields(row, company))
			failures.append(f"{doc.doctype} {doc.name}: fractional IRR in SLE: {bad[:3]}")

		from erpnext_extensions.iran_accounting.domain.stock_entry_prevention import (
			collect_post_submit_prevention_failures,
		)

		failures.extend(collect_post_submit_prevention_failures(voucher_no, company))

	return failures


def enforce_stock_entry_ledger_contract(
	voucher_no: str,
	company: str | None = None,
	*,
	raise_on_fail: bool = True,
) -> dict:
	company = company or frappe.db.get_value("Stock Entry", voucher_no, "company")
	if not is_irr_company(company):
		return {"status": "SKIP", "voucher_no": voucher_no}

	failures = collect_ledger_contract_failures(voucher_no, company)
	status = "PASS" if not failures else "FAIL"
	out = {
		"status": status,
		"voucher_no": voucher_no,
		"company": company,
		"currency": get_company_currency(company),
		"failures": failures,
	}
	if failures and raise_on_fail:
		frappe.throw(
			_("Stock Entry ledger contract violation ({0}): {1}").format(voucher_no, "; ".join(failures[:5])),
			title=_("IRR Ledger Determinism"),
		)
	return out
