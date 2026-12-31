# Copyright (c) 2026, ERPNext Extensions contributors
"""Upgrade-guarded IRR protection for update_rate_on_stock_entry during RIV.

Stock Entry Detail remains the accounting source of truth. This module:
1. Fingerprints the vanilla ERPNext method (signature + normalized AST/source).
2. Fail-closes if ERPNext/Frappe is not on the explicit allow-list.
3. Provides the IRR wrapper that, by default, skips basic_rate ← outgoing_rate
   (rate-first preserve on submit and on idempotent RIV).
4. During RIV, when Core MA legitimately diverges from the document on
   transfer / manufacture / repack dependants, accepts an IRR-rounded
   outgoing_rate, forces recalculate, and applies the Iran manufacture
   contract so sync_irr mirrors UPDATED document economics (v5.5.24 FIX B).
5. FIX B2: that recalculation is atomic. Snapshot complete SE economics,
   mutate, validate (I2/I5 without soft-skip), restore the full snapshot
   on failure so soft-skip never leaves new-consume + negative-FG SE +
   old FG SLE.

No second rounding engine — after ERPNext recalculate, call align_stock_entry_item_amounts.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import re
import textwrap
from typing import Any

import frappe
from frappe import _
from frappe.utils import cint, flt

from erpnext_extensions.iran_accounting.domain.riv_lookup_cache import riv_read_cache

# Manufacture consume only. Leftover-MA reconstruction uses Material Receipt /
# Material Transfer with document-zero by design; writing warehouse MA onto
# those rows exploded leftover value (trillion-scale 16100066).
VALUED_SOURCE_ZERO_OUTGOING_PURPOSES = frozenset(
	{
		"Manufacture",
		"Material Consumption for Manufacture",
	}
)

# Purposes where Core RIV dependant/MA propagation may legitimately move
# document economics. Rate-first still owns submit-time behavior; during RIV
# these may accept a rounded Core outgoing_rate and recalculate amounts.
RIV_PROPAGATED_RATE_PURPOSES = frozenset(
	{
		"Material Transfer",
		"Material Transfer for Manufacture",
		"Send to Subcontractor",
		"Manufacture",
		"Material Consumption for Manufacture",
		"Repack",
	}
)

# IRR quantum: document and Core rates that round to the same integer are equal.
_IRR_RATE_EPS = 0.5


def is_valued_source_zero_outgoing(*, actual_qty, basic_rate, allow_zero_valuation_rate, outgoing_rate, purpose) -> bool:
	"""True when a Manufacture consume has a corrupt document-zero rate but vanilla MA is valued.

	Authority is the RIV-computed outgoing_rate (warehouse moving average),
	not a nearby/future/ABS rate. Legitimate free consumes keep
	allow_zero_valuation_rate=1. Leftover-MA receipt purposes never qualify.
	"""
	if str(purpose or "") not in VALUED_SOURCE_ZERO_OUTGOING_PURPOSES:
		return False
	if flt(actual_qty) >= 0:
		return False
	if cint(allow_zero_valuation_rate):
		return False
	if abs(flt(basic_rate)) > 1e-6:
		return False
	return abs(flt(outgoing_rate)) > 1e-6


def is_through_repost_item_valuation() -> bool:
	"""True while ERPNext ``repost()`` sets ``through_repost_item_valuation``."""
	try:
		return bool(frappe.flags.get("through_repost_item_valuation"))
	except Exception:
		return False


def should_accept_riv_propagated_outgoing_rate(
	*,
	purpose,
	actual_qty,
	basic_rate,
	outgoing_rate,
	through_riv: bool | None = None,
) -> bool:
	"""True when Core RIV MA must update IRR Stock Entry document economics.

	Normal submit / non-RIV paths stay rate-first (document wins).
	Idempotent RIV where Core rate already matches the document stays preserve.
	VALUED_SOURCE_ZERO_OUTGOING is handled separately and must not use this path
	to invent rates onto leftover-MA receipt purposes.
	"""
	if through_riv is None:
		through_riv = is_through_repost_item_valuation()
	if not through_riv:
		return False
	if flt(actual_qty) >= 0:
		return False
	if str(purpose or "") not in RIV_PROPAGATED_RATE_PURPOSES:
		return False
	doc_rate = flt(basic_rate)
	core_rate = flt(outgoing_rate)
	# Compare IRR integers: ignore sub-rial MA noise that must not rewrite docs.
	if abs(round(doc_rate) - round(core_rate)) < 1:
		return False
	if abs(doc_rate - core_rate) <= _IRR_RATE_EPS:
		return False
	return True


def irr_round_outgoing_rate(outgoing_rate) -> float:
	"""Deterministic IRR integer rate for RIV-propagated document writes."""
	return float(round(flt(outgoing_rate)))


# Complete economic fields rewritten by calculate_rate_and_amount / Iran contract.
# Detail list mirrors persist_irr_contract_after_recalculate + Iran scrap/residual
# writers. Header includes totals that stock_entry.db_update() persists during
# recalculate_amounts_in_stock_entry (not only the three value_* fields).
_SE_DETAIL_ECONOMIC_FIELDS = (
	"basic_rate",
	"basic_amount",
	"amount",
	"valuation_rate",
	"additional_cost",
	"landed_cost_voucher_amount",
	# Classification stamps that Iran contract may rewrite during recalculate
	# and that stock_entry Detail.db_update() would otherwise leave behind.
	"valuation_type",
	"custom_output_class",
)
_SE_HEADER_ECONOMIC_FIELDS = (
	"total_incoming_value",
	"total_outgoing_value",
	"value_difference",
	"total_additional_costs",
	"total_amount",
)

# Result tokens for RIV-propagated document economics (FIX B2).
RESULT_ACCEPTED_PROPAGATED_RATE = "ACCEPTED_PROPAGATED_RATE"
RESULT_INVALID_PROPAGATED_ECONOMICS = "INVALID_PROPAGATED_ECONOMICS"


def snapshot_stock_entry_economics(voucher_no: str) -> dict[str, Any]:
	"""Capture complete SE economic state before RIV-propagated recalculation."""
	header = frappe.db.get_value(
		"Stock Entry",
		voucher_no,
		["name", *_SE_HEADER_ECONOMIC_FIELDS],
		as_dict=True,
	)
	if not header or not isinstance(header, dict):
		frappe.throw(
			_("IRR RIV rate guard: Stock Entry {0} missing for economic snapshot").format(voucher_no),
			title=_("IRR Rate Guard"),
		)
	rows = frappe.get_all(
		"Stock Entry Detail",
		filters={"parent": voucher_no},
		fields=["name", "idx", "item_code", *_SE_DETAIL_ECONOMIC_FIELDS],
		order_by="idx",
	)
	return {
		"voucher_no": voucher_no,
		"header": {k: header.get(k) for k in ("name", *_SE_HEADER_ECONOMIC_FIELDS)},
		"items": [
			{k: row.get(k) for k in ("name", "idx", "item_code", *_SE_DETAIL_ECONOMIC_FIELDS)}
			for row in rows
		],
	}


def restore_stock_entry_economics(snapshot: dict[str, Any]) -> None:
	"""Restore complete SE economic snapshot after rejected RIV propagation."""
	if not snapshot:
		return
	for row in snapshot.get("items") or []:
		payload = {
			field: row[field]
			for field in _SE_DETAIL_ECONOMIC_FIELDS
			if field in row
		}
		if payload:
			frappe.db.set_value(
				"Stock Entry Detail",
				row["name"],
				payload,
				update_modified=False,
			)
	header = snapshot.get("header") or {}
	header_payload = {
		field: header[field]
		for field in _SE_HEADER_ECONOMIC_FIELDS
		if field in header
	}
	if header_payload:
		frappe.db.set_value(
			"Stock Entry",
			snapshot["voucher_no"],
			header_payload,
			update_modified=False,
		)


def validate_propagated_stock_entry_economics(voucher_no: str) -> tuple[bool, str]:
	"""Fail-closed voucher validation after RIV-propagated recalculation.

	Uses Manufacture/Repack I2 + I5 asserts WITHOUT out-of-scope soft-skip.
	A negative FG amount must reject the whole voucher mutation, not only the
	later SLE soft-skip.
	"""
	from erpnext_extensions.iran_accounting.domain.riv_valuation_guard import (
		ValuationIntegrityError,
		assert_manufacture_repack_incoming_amounts,
		assert_manufacture_value_pool,
	)

	doc = frappe.get_doc("Stock Entry", voucher_no)
	try:
		assert_manufacture_repack_incoming_amounts(doc)
		assert_manufacture_value_pool(doc)
		for row in doc.get("items") or []:
			if flt(row.get("amount")) < 0:
				return False, f"I2 negative amount on {row.name} item={row.item_code}"
			if row.get("t_warehouse") and flt(row.get("valuation_rate")) < 0:
				return False, f"I1 negative valuation_rate on {row.name}"
		return True, ""
	except ValuationIntegrityError as exc:
		return False, str(exc)


def record_riv_deferred_voucher(voucher_no: str, reason: str) -> None:
	"""Track vouchers whose propagated economics were restored (not silently completed)."""
	try:
		bucket = frappe.flags.setdefault("iran_riv_deferred_vouchers", [])
	except Exception:
		return
	bucket.append(
		{
			"voucher_no": voucher_no,
			"result": RESULT_INVALID_PROPAGATED_ECONOMICS,
			"reason": (reason or "")[:500],
		}
	)


def mark_force_sle_restore_after_rejected_propagation() -> None:
	"""Ask the process_sle wrapper to soft-skip-restore this SLE + wh_data.

	SE snapshot restore alone is not enough: Core already mutated ``wh_data``
	with the rejected rate. Mirroring the restored SE onto the SLE would leave
	warehouse running state on the new economics. Force the existing out-of-scope
	SLE restore path so document + SLE + wh_data stay on the pre-propagation
	historical island together.
	"""
	try:
		frappe.flags.iran_riv_force_sle_restore = True
	except Exception:
		pass


def consume_force_sle_restore_flag() -> bool:
	"""Return and clear the one-shot FIX B2 SLE restore signal."""
	try:
		if frappe.flags.get("iran_riv_force_sle_restore"):
			frappe.flags.iran_riv_force_sle_restore = False
			return True
	except Exception:
		return False
	return False


def _engine_args_get(engine, key, default=None):
	args = getattr(engine, "args", None)
	if args is None:
		return default
	if hasattr(args, "get"):
		return args.get(key, default)
	return getattr(args, key, default)


def vanilla_recalculates_after_update_rate(engine, sle) -> bool:
	"""Mirror Core ``update_rate_on_stock_entry`` recalculate gate.

	Duck-typed across ERPNext generations:

	* 16.29–16.37: ``not dependant or is_manufacture_entry_with_sabb(sle)``
	* brief ``has_bundle_picked_on_submit`` era: same pattern with that helper
	* 16.51+ (``06fbc71``): ``not sle_id and not dependant`` — submit-path only;
	  RIV (``sle_id`` set) never recalculates inside ``update_rate_on_stock_entry``
	"""
	if hasattr(engine, "is_manufacture_entry_with_sabb"):
		return (not sle.dependant_sle_voucher_detail_no) or bool(
			engine.is_manufacture_entry_with_sabb(sle)
		)
	if hasattr(engine, "has_bundle_picked_on_submit"):
		return (not sle.dependant_sle_voucher_detail_no) or bool(
			engine.has_bundle_picked_on_submit(sle)
		)
	return (not _engine_args_get(engine, "sle_id")) and (not sle.dependant_sle_voucher_detail_no)


def apply_riv_rate_and_recalculate_atomically(
	engine,
	sle,
	outgoing_rate,
	*,
	original,
	force_recalculate_when_dependant: bool,
) -> str:
	"""Mutate SE economics under snapshot/validate/restore (FIX B2).

	Returns ``ACCEPTED_PROPAGATED_RATE`` or ``INVALID_PROPAGATED_ECONOMICS``.
	On rejection the complete SE snapshot is restored and the process_sle
	wrapper is signaled to restore this SLE + ``wh_data`` (soft-skip path),
	so we never leave new-consume / negative-FG SE / old-FG-SLE.
	"""
	voucher_no = sle.voucher_no
	snapshot = snapshot_stock_entry_economics(voucher_no)
	try:
		original(engine, sle, outgoing_rate)
		# When Core skipped recalculate (dependant row, or 16.51+ RIV sle_id),
		# run it explicitly so FG/pool economics match the accepted rate before
		# Iran contract persist. ``force_recalculate_when_dependant`` remains the
		# call-site signal that Core's gate would have skipped recalculate.
		if force_recalculate_when_dependant or not vanilla_recalculates_after_update_rate(
			engine, sle
		):
			deferred_before = len(frappe.flags.get("iran_riv_deferred_vouchers") or [])
			engine.recalculate_amounts_in_stock_entry(voucher_no, sle.voucher_detail_no)
			# Recalculate soft-fails (I2/I5) restore to a snapshot taken *after*
			# original() already wrote the propagated rate. Roll back to the
			# pre-propagation snapshot and skip persist so SE stays consistent.
			deferred_after = frappe.flags.get("iran_riv_deferred_vouchers") or []
			if len(deferred_after) > deferred_before and (
				deferred_after[-1] or {}
			).get("voucher_no") == voucher_no:
				restore_stock_entry_economics(snapshot)
				mark_force_sle_restore_after_rejected_propagation()
				return RESULT_INVALID_PROPAGATED_ECONOMICS
		persist_irr_contract_after_recalculate(voucher_no)
		ok, reason = validate_propagated_stock_entry_economics(voucher_no)
		if not ok:
			restore_stock_entry_economics(snapshot)
			record_riv_deferred_voucher(voucher_no, reason)
			mark_force_sle_restore_after_rejected_propagation()
			return RESULT_INVALID_PROPAGATED_ECONOMICS
		return RESULT_ACCEPTED_PROPAGATED_RATE
	except Exception:
		restore_stock_entry_economics(snapshot)
		raise

# ---------------------------------------------------------------------------
# Explicit support allow-list (major.minor). Unknown versions → BLOCK.
# Fingerprints are normalized AST hashes of the unpatched ERPNext methods.
# Re-validate and extend this table before enabling on a new ERPNext build.
# ---------------------------------------------------------------------------

_SUPPORTED_ERPNEXT_MINOR = frozenset(
	{
		"16.29",
		"16.30",
		"16.31",
		"16.32",
		"16.33",
		"16.34",
		"16.35",
		"16.36",
		"16.37",
		"16.51",
		"16.52",
		"16.53",
		"16.54",
		"16.55",
		"16.60",
		"16.61",
		"16.62",
		"16.63",
		"16.64",
	}
)
_SUPPORTED_FRAPPE_MINOR = frozenset(
	{
		"16.29",
		"16.30",
		"16.31",
		"16.32",
		"16.33",
		"16.34",
		"16.35",
		"16.36",
		"16.52",
		"16.53",
		"16.54",
		"16.60",
		"16.61",
		"16.62",
		"16.63",
		"16.64",
		"16.65",
		"16.66",
		"16.67",
		"16.68",
	}
)

# Fingerprints measured on ERPNext 16.30.0 / Frappe 16.29.0 (also valid for
# 16.29.x / 16.31.x / 16.32.x / 16.33.x when the method bodies are identical —
# revalidated on ERPNext 16.32.0 / Frappe 16.31.0 and ERPNext 16.33.0 /
# Frappe 16.32.0). ERPNext 16.34.1 / Frappe 16.33.0: recalculate body gained
# additional-cost redistributed-row persistence; update_rate / sabb unchanged.
# ERPNext 16.35.0 / Frappe 16.34.0: guarded RIV bodies identical to 16.34.x.
# ERPNext 16.36.x–16.37.0 / Frappe 16.35.x–16.36.1: guarded RIV bodies remain
# identical (update_rate / recalculate / sabb fingerprints unchanged).
# ERPNext 16.51.1 / Frappe 16.52.0: ``is_manufacture_entry_with_sabb`` removed;
# update_rate recalculates only when ``not sle_id and not dependant``; recalculate
# sets ``flags.via_repost = True``. Intermediate 16.38–16.50 not allow-listed.
# ERPNext 16.52.x: guarded RIV bodies identical to 16.51.1 (same fingerprints).
# ERPNext 16.53.0 / Frappe 16.54.0: ``recalculated_stock_entries`` once-per-repost
# cache for transfer+additional_costs (``167d6d18``); update_rate discards the
# voucher before writing basic_rate. Iran IRR recalculate wrapper still replaces
# the vanilla body for IRR companies (early-return does not apply on that path).
# ERPNext 16.54.0–16.55.0 / 16.60.0: guarded RIV bodies identical to 16.53.0
# (same fingerprints; revalidated on live 16.60.0). Intermediate Frappe
# 16.55–16.59 not allow-listed.
# ERPNext 16.61–16.63 / Frappe 16.61–16.65: guarded RIV bodies identical to
# 16.60.0 fingerprints (revalidated on live ERPNext 16.63.0 / Frappe 16.65.0).
# ERPNext 16.64.0 / Frappe 16.66–16.67: update_rate / recalculate fingerprints
# identical to 16.60.0 (revalidated on live ERPNext 16.64.0 / Frappe 16.67.1).
# ERPNext 16.64.1 / Frappe 16.68.0: update_rate / recalculate fingerprints
# identical to 16.64.0 / 16.60.0 (revalidated on tagged 16.64.1 sources and
# live ERPNext 16.64.1 / Frappe 16.68.0). ERPNext minor remains 16.64.
# ERPNext 16.64.2 / Frappe 16.68.0: update_rate / recalculate fingerprints
# identical to 16.64.1 (revalidated on tagged 16.64.2 sources and live
# ERPNext 16.64.2 / Frappe 16.68.0). ERPNext minor remains 16.64.
# Frappe 16.69 remains blocked.
_FN_FINGERPRINTS = {
	"update_rate_on_stock_entry": {
		"signature": "(self, sle, outgoing_rate)",
		# ERPNext 16.53.0–16.60.0 — discard from recalculated_stock_entries before rate write
		"source_sha256": "26fc34437cf03df8d4d224966e0ac2b26987022b8a3038461d00c9ce392baabd",
		"source_sha256_alternates": (
			# ERPNext 16.51.1–16.52.x — sle_id gate; no sabb / has_bundle helper
			"8f413ed88adb038edf752774fd9804303d08ceed9eefd0685708332e04b8afcc",
			# ERPNext 16.29–16.37 (dependant or is_manufacture_entry_with_sabb)
			"4665fb8ed4681e52fca822e129105dbc4d9dcac22cc44ba592f0fe0bb3644810",
		),
		"must_contain": ("basic_rate", "recalculate_amounts_in_stock_entry"),
	},
	"recalculate_amounts_in_stock_entry": {
		"signature": "(self, voucher_no, voucher_detail_no)",
		# ERPNext 16.53.0–16.60.0 — once-per-repost cache for transfer+additional_costs
		"source_sha256": "94a9334aa95c733351a31d3366b3f5fbe17e0509369655165eb88f28e6b38bb2",
		"source_sha256_alternates": (
			# ERPNext 16.51.1–16.52.x — flags.via_repost = True before calculate
			"55cae6ec45d66989959be4567640a1e3370cb66c5d342c0a3dacafcb1402070b",
			# ERPNext 16.34.x–16.37 — also db_update incoming rows when additional_costs
			"d54d175ca9c3a170df15362415fe230b63fe6a55f4ca52b0796fddb7a6e00247",
			# ERPNext 16.29–16.33 (only voucher_detail_no / FG-scrap / Manufacture|Repack)
			"62f15a743e48a8ed39d1a004c5c64e23e5a708bb07de82346f14ff39643de0ac",
		),
		"must_contain": ("reset_outgoing_rate=False", "calculate_rate_and_amount"),
	},
}

# Present only on ERPNext ≤16.37. Validated when the attribute exists.
_OPTIONAL_FN_FINGERPRINTS = {
	"is_manufacture_entry_with_sabb": {
		"signature": "(self, sle)",
		"source_sha256": "7b6a23a3726b9f5254bf0dfd7a8c2d3d42bf863c7b08a1e90db108ebb68fe61f",
		"must_contain": ("Manufacture", "Repack"),
	},
}


def major_minor(version: str | None) -> str:
	"""Return 'major.minor' from a version string like '16.30.0'."""
	parts = (version or "").split(".")
	if len(parts) < 2:
		return version or ""
	return f"{parts[0]}.{parts[1]}"


def normalize_callable_signature(fn) -> str:
	"""Signature fingerprint ignoring type hints.

	Compares parameter names, kinds, and defaults only. Return annotations and
	parameter annotations are stripped so ``(doc)``, ``(doc) -> None``, and
	``(doc) -> 'None'`` fingerprint identically. Executable arity / defaults
	mismatches still fail.
	"""
	sig = inspect.signature(fn)
	params = [p.replace(annotation=inspect.Parameter.empty) for p in sig.parameters.values()]
	clean = sig.replace(parameters=params, return_annotation=inspect.Signature.empty)
	return str(clean)


def _strip_type_hints(tree: ast.AST) -> ast.AST:
	"""Drop type hints from an AST while preserving executable structure.

	Strips:
	- function / async function return annotations
	- parameter annotations
	- function type parameters (PEP 695)
	- converts ``AnnAssign`` with a value to plain ``Assign``
	- drops annotation-only ``AnnAssign`` declarations

	Does **not** remove: calls, control flow, SQL/string constants used in calls,
	assignments, or other executable statements.
	"""

	for node in ast.walk(tree):
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
			node.returns = None
			if hasattr(node, "type_comment"):
				node.type_comment = None
			if hasattr(node, "type_params"):
				node.type_params = []
			arg_nodes = [
				*node.args.posonlyargs,
				*node.args.args,
				*node.args.kwonlyargs,
			]
			if node.args.vararg is not None:
				arg_nodes.append(node.args.vararg)
			if node.args.kwarg is not None:
				arg_nodes.append(node.args.kwarg)
			for arg in arg_nodes:
				arg.annotation = None
				if hasattr(arg, "type_comment"):
					arg.type_comment = None

	class _AnnAssignToAssign(ast.NodeTransformer):
		def visit_AnnAssign(self, node: ast.AnnAssign):
			self.generic_visit(node)
			if node.value is None:
				return None
			return ast.copy_location(
				ast.Assign(targets=[node.target], value=node.value),
				node,
			)

	tree = _AnnAssignToAssign().visit(tree)
	ast.fix_missing_locations(tree)
	return tree


def normalize_function_source(fn) -> str:
	"""Dedent + drop docstring + strip type hints + AST-unparse + collapse whitespace.

	Fingerprints executable behavior, not annotations/formatting/comments.
	"""
	src = textwrap.dedent(inspect.getsource(fn))
	tree = ast.parse(src)
	for node in ast.walk(tree):
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
			if (
				node.body
				and isinstance(node.body[0], ast.Expr)
				and isinstance(node.body[0].value, ast.Constant)
				and isinstance(node.body[0].value.value, str)
			):
				node.body = node.body[1:]
	tree = _strip_type_hints(tree)
	out = ast.unparse(tree)
	return re.sub(r"\s+", " ", out).strip()


def source_sha256(fn) -> str:
	return hashlib.sha256(normalize_function_source(fn).encode()).hexdigest()


def _version_pair() -> tuple[str, str]:
	import erpnext

	return major_minor(getattr(erpnext, "__version__", "")), major_minor(
		getattr(frappe, "__version__", "")
	)


def collect_fingerprint_report() -> dict[str, Any]:
	"""Inspect live unpatched (or currently bound) class methods for diagnostics."""
	import erpnext.stock.stock_ledger as sl

	cls = sl.update_entries_after
	# Prefer saved originals when already patched.
	live_recalc = cls.recalculate_amounts_in_stock_entry
	saved_recalc = getattr(cls, "_iran_original_recalculate_amounts_in_stock_entry", None)
	if saved_recalc is None and getattr(live_recalc, "_iran_riv_recalculate_wrapper", None):
		saved_recalc = getattr(live_recalc, "_iran_original", None)
	fns = {
		"update_rate_on_stock_entry": getattr(
			cls, "_iran_original_update_rate_on_stock_entry", None
		)
		or cls.update_rate_on_stock_entry,
		"recalculate_amounts_in_stock_entry": saved_recalc or live_recalc,
	}
	sabb = getattr(cls, "is_manufacture_entry_with_sabb", None)
	if sabb is not None:
		fns["is_manufacture_entry_with_sabb"] = sabb
	erp_mm, fr_mm = _version_pair()
	methods = {}
	for name, fn in fns.items():
		norm = normalize_function_source(fn)
		methods[name] = {
			"signature": normalize_callable_signature(fn),
			"source_sha256": hashlib.sha256(norm.encode()).hexdigest(),
			"normalized_source": norm,
		}
	return {
		"erpnext_major_minor": erp_mm,
		"frappe_major_minor": fr_mm,
		"methods": methods,
	}


def assert_erpnext_riv_rate_patch_supported() -> None:
	"""Fail-closed upgrade guard. Raises if versions/fingerprints are unsupported."""
	import erpnext
	import erpnext.stock.stock_ledger as sl

	erp_ver = getattr(erpnext, "__version__", "")
	fr_ver = getattr(frappe, "__version__", "")
	erp_mm, fr_mm = major_minor(erp_ver), major_minor(fr_ver)

	if erp_mm not in _SUPPORTED_ERPNEXT_MINOR:
		raise RuntimeError(
			_(
				"IRR RIV rate guard: ERPNext {0} is not on the explicit support allow-list "
				"({1}). Wrapper not installed."
			).format(erp_ver, ", ".join(sorted(_SUPPORTED_ERPNEXT_MINOR)))
		)
	if fr_mm not in _SUPPORTED_FRAPPE_MINOR:
		raise RuntimeError(
			_(
				"IRR RIV rate guard: Frappe {0} is not on the explicit support allow-list "
				"({1}). Wrapper not installed."
			).format(fr_ver, ", ".join(sorted(_SUPPORTED_FRAPPE_MINOR)))
		)

	cls = sl.update_entries_after
	live_rate = cls.update_rate_on_stock_entry
	# Prefer true vanilla original (saved on install, or wrapper._iran_original).
	saved = getattr(cls, "_iran_original_update_rate_on_stock_entry", None)
	if saved is None and getattr(live_rate, "_iran_riv_rate_wrapper", None):
		saved = getattr(live_rate, "_iran_original", None)
	live_recalc = cls.recalculate_amounts_in_stock_entry
	saved_recalc = getattr(cls, "_iran_original_recalculate_amounts_in_stock_entry", None)
	if saved_recalc is None and getattr(live_recalc, "_iran_riv_recalculate_wrapper", None):
		saved_recalc = getattr(live_recalc, "_iran_original", None)
	targets = {
		"update_rate_on_stock_entry": saved or live_rate,
		"recalculate_amounts_in_stock_entry": saved_recalc or live_recalc,
	}
	sabb = getattr(cls, "is_manufacture_entry_with_sabb", None)
	if sabb is not None:
		targets["is_manufacture_entry_with_sabb"] = sabb

	errors: list[str] = []

	def _check(name: str, fn, expected: dict[str, Any]) -> None:
		sig = normalize_callable_signature(fn)
		if sig != expected["signature"]:
			errors.append(f"{name}: signature {sig!r} != {expected['signature']!r}")
			return
		norm = normalize_function_source(fn)
		digest = hashlib.sha256(norm.encode()).hexdigest()
		accepted = {expected["source_sha256"], *(expected.get("source_sha256_alternates") or ())}
		if digest not in accepted:
			errors.append(
				f"{name}: source fingerprint {digest} != allow-list {sorted(accepted)}"
			)
		for token in expected.get("must_contain") or ():
			if token not in norm:
				errors.append(f"{name}: normalized source missing required token {token!r}")

	for name, expected in _FN_FINGERPRINTS.items():
		_check(name, targets[name], expected)
	for name, expected in _OPTIONAL_FN_FINGERPRINTS.items():
		fn = targets.get(name)
		if fn is not None:
			_check(name, fn, expected)

	if errors:
		raise RuntimeError(
			"IRR RIV rate guard: ERPNext stock_ledger fingerprint mismatch — "
			"wrapper NOT installed (fail-closed).\n" + "\n".join(errors)
		)


def resolve_company_for_sle(engine, sle) -> str | None:
	company = getattr(engine, "company", None)
	if company:
		return company
	if hasattr(sle, "get"):
		company = sle.get("company")
	else:
		company = getattr(sle, "company", None)
	if company:
		return company
	voucher_no = getattr(sle, "voucher_no", None) or (sle.get("voucher_no") if hasattr(sle, "get") else None)
	if voucher_no:
		return frappe.db.get_value("Stock Entry", voucher_no, "company")
	return None


def persist_irr_contract_after_recalculate(voucher_no: str) -> None:
	"""Re-apply the single IRR contract engine and persist SE rows/header."""
	from erpnext_extensions.iran_accounting.domain.currency import is_irr_company
	from erpnext_extensions.iran_accounting.domain.riv_valuation_guard import (
		apply_irr_stock_entry_contract_after_calculate,
		restore_transfer_rows_from_outgoing_sle,
	)

	doc = frappe.get_doc("Stock Entry", voucher_no)
	if not is_irr_company(doc.company):
		return

	apply_irr_stock_entry_contract_after_calculate(doc)
	restore_transfer_rows_from_outgoing_sle(doc)

	for row in doc.get("items") or []:
		frappe.db.set_value(
			"Stock Entry Detail",
			row.name,
			{
				"basic_rate": row.basic_rate,
				"basic_amount": row.get("basic_amount"),
				"amount": row.amount,
				"valuation_rate": row.valuation_rate,
				"additional_cost": row.get("additional_cost"),
				"landed_cost_voucher_amount": row.get("landed_cost_voucher_amount"),
			},
			update_modified=False,
		)
	doc.db_set(
		{
			"total_incoming_value": doc.total_incoming_value,
			"total_outgoing_value": doc.total_outgoing_value,
			"value_difference": doc.value_difference,
		},
		update_modified=False,
	)


def make_update_rate_on_stock_entry_wrapper(original):
	"""Build the IRR-aware wrapper around vanilla update_rate_on_stock_entry."""
	from erpnext_extensions.iran_accounting.domain.currency import is_irr_company

	def update_rate_on_stock_entry(self, sle, outgoing_rate):
		company = resolve_company_for_sle(self, sle)
		if not company:
			frappe.throw(
				_("IRR RIV rate guard: cannot resolve company — refusing MA basic_rate overwrite"),
				title=_("IRR Rate Guard"),
			)

		if not is_irr_company(company):
			return original(self, sle, outgoing_rate)

		detail_no = getattr(sle, "voucher_detail_no", None)
		if not detail_no:
			frappe.throw(
				_("IRR RIV rate guard: missing voucher_detail_no — refusing MA basic_rate overwrite"),
				title=_("IRR Rate Guard"),
			)

		row = frappe.db.get_value(
			"Stock Entry Detail",
			detail_no,
			["name", "basic_rate", "allow_zero_valuation_rate", "parent"],
			as_dict=True,
		)
		if not row:
			frappe.throw(
				_("IRR RIV rate guard: Stock Entry Detail {0} not found").format(detail_no),
				title=_("IRR Rate Guard"),
			)
		if row.basic_rate in (None, ""):
			frappe.throw(
				_(
					"IRR RIV rate guard: preserved basic_rate missing on {0} — "
					"refusing MA outgoing_rate {1}"
				).format(detail_no, outgoing_rate),
				title=_("IRR Rate Guard"),
			)

		purpose = frappe.db.get_value("Stock Entry", row.parent or sle.voucher_no, "purpose", **riv_read_cache())
		# VALUED_SOURCE_ZERO_OUTGOING: submitted Manufacture basic_rate is 0
		# but vanilla already priced the consume from a valued warehouse layer.
		# Document zero is corrupt, not a free receipt. Authority is this
		# SLE's vanilla outgoing_rate, not a nearby rate.
		# True when Core's update_rate gate would skip recalculate (dependant
		# without sabb/bundle, or 16.51+ RIV with sle_id set).
		force_dependant_recalc = not vanilla_recalculates_after_update_rate(self, sle)

		if is_valued_source_zero_outgoing(
			actual_qty=getattr(sle, "actual_qty", 0),
			basic_rate=row.basic_rate,
			allow_zero_valuation_rate=row.get("allow_zero_valuation_rate"),
			outgoing_rate=outgoing_rate,
			purpose=purpose,
		):
			result = apply_riv_rate_and_recalculate_atomically(
				self,
				sle,
				outgoing_rate,
				original=original,
				force_recalculate_when_dependant=force_dependant_recalc,
			)
			if result == RESULT_ACCEPTED_PROPAGATED_RATE and hasattr(sle, "outgoing_rate"):
				sle.outgoing_rate = flt(outgoing_rate)
			return

		# RIV dependant propagation: Core MA moved because upstream valuation
		# changed. Convert that rate into IRR document economics atomically
		# (FIX B2 snapshot/validate/restore), then let process_sle sync use the
		# accepted-or-restored Stock Entry row.
		if should_accept_riv_propagated_outgoing_rate(
			purpose=purpose,
			actual_qty=getattr(sle, "actual_qty", 0),
			basic_rate=row.basic_rate,
			outgoing_rate=outgoing_rate,
		):
			irr_rate = irr_round_outgoing_rate(outgoing_rate)
			result = apply_riv_rate_and_recalculate_atomically(
				self,
				sle,
				irr_rate,
				original=original,
				force_recalculate_when_dependant=force_dependant_recalc,
			)
			if result == RESULT_ACCEPTED_PROPAGATED_RATE and hasattr(sle, "outgoing_rate"):
				sle.outgoing_rate = irr_rate
			return

		# SKIP vanilla: frappe.db.set_value(..., "basic_rate", outgoing_rate)
		# Keep submitted / contract basic_rate (already integer for IRR).
		# Non-RIV submit paths and idempotent RIV (rates already match) stay here.

		if vanilla_recalculates_after_update_rate(self, sle):
			# Mirror Core 16.53+ discard so a prior transfer+additional_costs
			# once-per-repost cache cannot suppress this document-rate recalculate.
			recalculated = getattr(self, "recalculated_stock_entries", None)
			if isinstance(recalculated, set):
				recalculated.discard(sle.voucher_no)
			self.recalculate_amounts_in_stock_entry(sle.voucher_no, sle.voucher_detail_no)
			persist_irr_contract_after_recalculate(sle.voucher_no)

	update_rate_on_stock_entry._iran_riv_rate_wrapper = True
	update_rate_on_stock_entry._iran_original = original
	return update_rate_on_stock_entry
