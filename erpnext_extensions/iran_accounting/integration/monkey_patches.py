# Copyright (c) 2026, ERPNext Extensions contributors

from __future__ import annotations

import inspect

import erpnext
import frappe
from frappe.model.meta import get_field_precision
from frappe.utils import cint, flt

import erpnext_extensions.iran_accounting.zero_value_transfer as zvt
from erpnext_extensions.iran_accounting.domain.currency import get_currency_precision
from erpnext_extensions.iran_accounting.domain.ledger_rounding import round_gl_entry_amounts

_PATCHED = False


def apply_monkey_patches():
	"""Install all patches; a concurrent caller waits until they are complete.

	``_PATCHED`` is set before the patches run, so without the lock a second
	request thread would skip them and continue on half-patched ERPNext.
	"""
	from erpnext_extensions.iran_accounting.worker.guard import RUNTIME_LOCK

	with RUNTIME_LOCK:
		_apply_monkey_patches()


def _apply_monkey_patches():
	global _PATCHED
	from erpnext_extensions.iran_accounting.worker.guard import ensure_runtime_ready

	ensure_runtime_ready()
	if not _PATCHED:
		_PATCHED = True
		_patch_stock_controller()
		_patch_stock_entry()
		_patch_stock_entry_mr_alternative()
		_patch_stock_entry_jc_component_return()
		_patch_job_card_alternative_transfer()
		_patch_bom_operations_cost()
		_patch_erpnext_compat_v1660()
		_patch_subcontracting_receipt_get_gl_entries()
		_patch_general_ledger()
		_patch_accounts_controller()
		_patch_stock_ledger_report()
		_patch_accounting_ledger_preview()
		_patch_stock_reconciliation()
		_patch_repost_compatibility()
		_patch_buying_regional_valuation_rate()
		_patch_standalone_return_foc_valuation()
	# Idempotent: SCR get_gl_entries must return Iran-normalized clearing for RIV compare.
	_patch_subcontracting_receipt_get_gl_entries()
	# Always (re)ensure stock-ledger engine patches — idempotent + fail-closed upgrade guard.
	_patch_stock_ledger_engine()
	# Idempotent: standalone FOC return must not post zero incoming_rate when warehouse VR exists.
	_patch_standalone_return_foc_valuation()
	# Idempotent: UVR regional hook must stay bound even if apply is re-entered.
	_patch_buying_regional_valuation_rate()
	# Idempotent: Pattern A must not post ERPNext product-first precision-loss Round Off.
	_patch_pattern_a_precision_loss()
	# Idempotent: late Product Reject / stage bridge before Core rate lookup.
	_patch_stock_entry_pre_core_bridge()
	# Idempotent: Job Card component return while WO In Process (v5.4.2).
	_patch_stock_entry_jc_component_return()
	# Idempotent: Job Card original+substitute material fulfillment (v5.7.52).
	_patch_job_card_alternative_transfer()
	# Idempotent: ERPNext #68700 / PR #68701 — semi-FG corrective cost ZeroDivision.
	_patch_bom_operations_cost()
	# TEMPORARY ERPNext COMPATIBILITY FIX (v5.8.12)
	# Upstream issues: ERPNext #70027 (PR #70192), #69519 (PR #69885)
	# Target ERPNext version: 16.60.x
	# REMOVE once installed ERPNext includes both official fixes.
	_patch_erpnext_compat_v1660()
	# Idempotent: ERPNext #59476 compat — PR Additional Discount × PI landed cost.
	_patch_pr_pi_landed_cost_compat()
	# Idempotent: FA PR GL debit includes amount_difference_with_purchase_invoice.
	_patch_fa_pr_gl_amount_difference()
	# Idempotent: Core get_reposting_data must not JSONDecodeError on empty/shared files.
	_patch_reposting_data_json_safety()
	# Idempotent: GL make_entry must forward from_reversal (ERPNext 16.54+ / 16.60–16.64).
	# Rebind on every apply so long-lived workers pick up the corrective wrapper.
	_patch_general_ledger()
	# Idempotent: sum duplicate batch qty in get_batches_from_bundle (v5.8.29).
	# Rebind on every apply so direct imports cannot keep the last-wins helper.
	_patch_get_batches_from_bundle()
	# TEMPORARY ERPNext FIX (upstream issue #72799): a leftover draft outward bundle must not zero a transfer's
	# inward bundle during a repost. Skips itself once Core filters the drafts.
	_patch_transfer_bundle_draft_rate()
	# RIV bootstrap: do NOT wrap execute_reposting_entry with a nested function.
	# pickle-safe module-level ``riv_execute_guard.execute_reposting_entry`` already
	# calls ``_ensure_iran_runtime_for_riv`` → ``bootstrap.apply`` on every public
	# and private RIV executor path (RQ workers, enqueue, campaign, execute_job).


def _patch_reposting_data_json_safety():
	"""Harden Core get_reposting_data against empty gzip / content-hash URL collisions.

	ERPNext v16.37.0 looks up File by file_url alone. Frappe File deduplicates
	identical progress JSON by content_hash, so many RIVs share one URL. When
	get_content() returns empty bytes, gzip.decompress yields b'' and
	json.loads('') raises — aborting GL repost after SLE already ran.

	Patch behaviour:
	- Try every File row for that URL (newest first) until valid JSON is read.
	- Valid JSON (including the empty skeleton Core writes) is returned as-is —
	  never replaced with a synthetic empty dict when parse succeeds.
	- Only when every candidate is missing/unreadable/empty/invalid do we return
	  ``{}``, matching Core's existing gzip-failure path (not a silent hide of
	  successfully-parsed accounting data).
	- Empty fallback is logged once per call via ``frappe.logger``.
	"""
	import gzip
	import json

	import erpnext.stock.stock_ledger as sl
	from frappe.utils import parse_json

	if getattr(sl, "_iran_patched_get_reposting_data", None):
		return

	_orig = sl.get_reposting_data
	sl._iran_original_get_reposting_data = _orig

	def _try_parse_file_content(content) -> dict | None:
		if isinstance(content, str):
			content = content.encode("utf-8")
		if not content:
			return None
		try:
			data = gzip.decompress(content)
		except Exception:
			return None
		if not data:
			return None
		try:
			parsed = json.loads(data.decode("utf-8"))
		except Exception:
			return None
		# Successfully parsed JSON — including empty skeleton — is authoritative.
		if parsed is None:
			return None
		return parse_json(parsed)

	def get_reposting_data(file_path) -> dict:
		if not file_path:
			return frappe._dict()

		# Content-hash collisions create many File rows for one URL. Probe all
		# (newest first) so an empty/broken row cannot mask a readable sibling.
		file_names = frappe.get_all(
			"File",
			filters={"file_url": file_path, "attached_to_field": "reposting_data_file"},
			pluck="name",
			order_by="modified desc",
			limit_page_length=50,
		)
		if not file_names:
			return frappe._dict()

		last_err = None
		for file_name in file_names:
			try:
				attached_file = frappe.get_doc("File", file_name)
				content = attached_file.get_content()
			except Exception as e:
				last_err = e
				continue
			parsed = _try_parse_file_content(content)
			if parsed is not None:
				return parsed

		# Same outcome as Core gzip-failure path — GL continues via
		# directly_dependent vouchers. Do not raise: that left SLE done / GL Failed.
		frappe.logger("iran_accounting").warning(
			"get_reposting_data: no readable payload for %s (%s candidates); "
			"returning empty dict (Core gzip-failure equivalent). last_err=%s",
			file_path,
			len(file_names),
			last_err,
		)
		return frappe._dict()

	sl.get_reposting_data = get_reposting_data
	sl._iran_patched_get_reposting_data = True


def _patch_pr_pi_landed_cost_compat():
	"""Docker-safe backport of ERPNext #59476 (no Core image required)."""
	from erpnext_extensions.iran_accounting.integration.pr_pi_landed_cost_compat import (
		install_pr_pi_landed_cost_compat_patch,
	)

	install_pr_pi_landed_cost_compat_patch()


def _patch_fa_pr_gl_amount_difference():
	"""FA PR GL: include PI amount_difference on asset debit (ERPNext 16.53 gap)."""
	from erpnext_extensions.iran_accounting.integration.fa_pr_gl_amount_difference import (
		install_fa_pr_gl_amount_difference_patch,
	)

	install_fa_pr_gl_amount_difference_patch()


def _patch_buying_regional_valuation_rate():
	"""Bind IRR align to ERPNext update_regional_item_valuation_rate (end of UVR).

	This is the single valuation integerization pipeline for PR / LCV / RIV / PI
	update-stock — not an LCV-specific workaround. Reuses
	align_purchase_receipt_item_amounts (no duplicated rounding).

	Fail-closed + idempotent (5.1.3):
	- Never store an ``erpnext_extensions`` callable as the upstream original.
	- HEALTHY → no-op; FLAG_LOST → restore flag only; CLEAN → install.
	- POISONED / LIVE_IRAN_NO_SAVED / UNKNOWN → fail closed unless a separately
	  proven vanilla ERPNext callable is resolved first.
	"""
	import erpnext.controllers.buying_controller as buying_controller

	from erpnext_extensions.iran_accounting.domain.uvr_regional_guard import (
		UVRPatchState,
		assert_erpnext_uvr_regional_patch_supported,
		classify_uvr_patch_state,
		ensure_uvr_regional_patch_markers,
		resolve_vanilla_uvr_regional_original,
	)
	from erpnext_extensions.iran_accounting.buying_selling import (
		update_regional_item_valuation_rate as iran_update_regional_item_valuation_rate,
	)

	# Fail-closed upgrade guard (versions + vanilla fingerprints). Resolves a
	# proven erpnext.* original and refuses to fingerprint the Iran override.
	assert_erpnext_uvr_regional_patch_supported()

	state = classify_uvr_patch_state(buying_controller)
	if state == UVRPatchState.HEALTHY:
		return

	vanilla = resolve_vanilla_uvr_regional_original(buying_controller)
	ensure_uvr_regional_patch_markers(
		buying_controller,
		vanilla=vanilla,
		iran_fn=iran_update_regional_item_valuation_rate,
	)

def _patch_stock_entry_mr_alternative():
	from erpnext_extensions.stock_extensions.mr_alternative_item import apply_patch

	apply_patch()


def _patch_stock_entry_jc_component_return():
	from erpnext_extensions.stock_extensions.job_card_component_return.patch import apply_patch

	apply_patch()


def _patch_job_card_alternative_transfer():
	from erpnext_extensions.stock_extensions.job_card_alternative_transfer.patch import apply_patch

	apply_patch()


def _patch_bom_operations_cost():
	from erpnext_extensions.stock_extensions.bom_operations_cost.patch import apply_patch

	apply_patch()


def _patch_erpnext_compat_v1660():
	# TEMPORARY ERPNext COMPATIBILITY FIX
	# Upstream issues: ERPNext #70027 / PR #70192 and #69519 / PR #69885
	# Target ERPNext version: 16.60.x
	# REMOVE this compatibility code once the installed ERPNext release
	# includes the official fixes and regression tests confirm equivalent behavior.
	from erpnext_extensions.stock_extensions.erpnext_compat_v1660 import apply_all

	apply_all()


def _run_irr_pipeline_after_ral(account_repost_doc: str) -> None:
	"""After RAL engine work finishes, re-assert IRR deterministic truth for stock vouchers."""
	from erpnext_extensions.iran_accounting.domain.currency import is_irr_company
	from erpnext_extensions.iran_accounting.domain.repost_determinism import (
		run_post_repost_deterministic_pipeline,
	)

	try:
		repost_doc = frappe.get_doc("Repost Accounting Ledger", account_repost_doc)
	except Exception:
		return

	for row in repost_doc.get("vouchers") or []:
		# ERPNext 16.31.1+ tracks per-voucher status; skip non-success rows when present.
		row_status = getattr(row, "status", None)
		if row_status in ("Failed", "Skipped"):
			continue
		company = frappe.db.get_value(row.voucher_type, row.voucher_no, "company")
		if not company or not is_irr_company(company):
			continue
		if row.voucher_type not in ("Stock Reconciliation", "Stock Entry"):
			continue
		try:
			doc = frappe.get_doc(row.voucher_type, row.voucher_no)
			run_post_repost_deterministic_pipeline(doc, raise_on_fail=False)
		except Exception:
			frappe.log_error(
				title="IRR accounting repost reconcile failed",
				message=frappe.get_traceback(),
			)


def _patch_ral_module_level_repost(ral_mod) -> bool:
	"""Wrap ERPNext 16.31.1+ module-level ``repost`` (actual ledger work / background job)."""
	if getattr(ral_mod, "_iran_patched_ral_repost", None):
		return True
	if not callable(getattr(ral_mod, "repost", None)):
		return False

	_orig_repost = ral_mod.repost

	def repost(repost_doc_name: str, commit: bool = True):
		try:
			return _orig_repost(repost_doc_name, commit=commit)
		finally:
			if repost_doc_name:
				_run_irr_pipeline_after_ral(repost_doc_name)

	ral_mod.repost = repost
	ral_mod._iran_patched_ral_repost = True
	return True


def _patch_ral_module_level_start_repost(ral_mod) -> bool:
	"""Wrap legacy module-level ``start_repost`` (pre-16.31.1 synchronous RAL worker)."""
	if getattr(ral_mod, "_iran_patched_start_repost", None):
		return True
	# Document.method ``start_repost`` is not a module attribute — require a real module function.
	start_fn = getattr(ral_mod, "start_repost", None)
	if not callable(start_fn):
		return False
	# Class methods live on RepostAccountingLedger; skip if this is only the Document API.
	ral_cls = getattr(ral_mod, "RepostAccountingLedger", None)
	if ral_cls is not None and start_fn is getattr(ral_cls, "start_repost", None):
		return False

	_orig_start = start_fn

	def start_repost(account_repost_doc: str | None = None):
		_orig_start(account_repost_doc)
		if account_repost_doc:
			_run_irr_pipeline_after_ral(account_repost_doc)

	ral_mod.start_repost = start_repost
	ral_mod._iran_patched_start_repost = True
	return True


def _patch_repost_compatibility():
	from erpnext_extensions.iran_accounting.domain.currency import is_irr_company

	try:
		import erpnext.stock.doctype.repost_item_valuation.repost_item_valuation as riv_mod
	except ImportError:
		riv_mod = None

	if riv_mod and not getattr(riv_mod, "_iran_patched_repost", None):
		_orig_repost = riv_mod.repost

		def repost(doc):
			# Defense in depth: RIV body must never run without Iran GL/rate patches,
			# even when a caller reached ``repost`` without ``before_job`` bootstrap.
			from erpnext_extensions.iran_accounting.integration.riv_execute_guard import (
				_ensure_iran_runtime_for_riv,
			)

			_ensure_iran_runtime_for_riv()
			voucher_type = getattr(doc, "voucher_type", None)
			voucher_no = getattr(doc, "voucher_no", None)
			company = getattr(doc, "company", None)
			try:
				return _orig_repost(doc)
			finally:
				frappe.flags.through_repost_item_valuation = False
				if voucher_type and voucher_no and company and is_irr_company(company):
					status = frappe.db.get_value("Repost Item Valuation", doc.name, "status")
					if status == "Completed":
						try:
							src_doc = frappe.get_doc(voucher_type, voucher_no)
							from erpnext_extensions.iran_accounting.domain.repost_determinism import (
								run_post_repost_deterministic_pipeline,
							)

							run_post_repost_deterministic_pipeline(src_doc, raise_on_fail=False)
						except Exception:
							frappe.log_error(
								title="IRR repost reconcile failed",
								message=frappe.get_traceback(),
							)

		riv_mod.repost = repost
		riv_mod._iran_patched_repost = True

	# Skip scheduler/worker dual-execution when Historical Repair holds sync/GL locks.
	# Module-level wrapper (RQ/pickle-safe) — see riv_execute_guard.py / v5.5.23.
	if riv_mod:
		from erpnext_extensions.iran_accounting.integration.riv_execute_guard import (
			install_execute_reposting_entry_guard,
		)

		install_execute_reposting_entry_guard(riv_mod)

	try:
		import erpnext.accounts.doctype.repost_accounting_ledger.repost_accounting_ledger as ral_mod
	except ImportError:
		ral_mod = None

	if not ral_mod:
		return

	# Capability detection (no version pins):
	# - ERPNext 16.31.1+: module ``repost`` does the work; Document.start_repost only enqueues.
	# - Older: module ``start_repost`` performed the ledger work synchronously.
	patched = _patch_ral_module_level_repost(ral_mod)
	if not patched:
		patched = _patch_ral_module_level_start_repost(ral_mod)

	if not patched and not getattr(ral_mod, "_iran_ral_hook_unavailable_logged", False):
		frappe.logger("erpnext_extensions.iran_accounting").warning(
			"RAL post-repost IRR hook not installed: neither module-level "
			"`repost` nor legacy `start_repost` is available on "
			"erpnext.accounts.doctype.repost_accounting_ledger.repost_accounting_ledger"
		)
		ral_mod._iran_ral_hook_unavailable_logged = True


def _preview_gl_columns(get_columns, columns, fields, filters, masked_fields=None):
	"""Build GL preview columns across ERPNext 16.29–16.64 signatures.

	16.35 made ``currency`` required on ``get_columns``. Current 16.60 / 16.64
	``stock_controller.get_columns`` also requires ``masked_fields``. Inspect
	the live signature so older minors keep working.
	"""
	params = inspect.signature(get_columns).parameters
	currency = erpnext.get_company_currency(filters.company)
	if "masked_fields" in params:
		if masked_fields is None:
			masked_fields = frappe.get_meta("GL Entry").get_masked_fields()
		return get_columns(columns, fields, currency, masked_fields)
	if len(params) >= 3:
		return get_columns(columns, fields, currency)
	return get_columns(columns, fields)


def _patch_subcontracting_receipt_get_gl_entries():
	"""Normalize SCR GL in get_gl_entries so Transaction RIV compares/posts Iran map.

	``repost_gle_for_stock_vouchers`` builds ``expected_gle`` from ``get_gl_entries``
	and skips repost when it matches existing rows. Without this wrap, RIV compares
	the raw Core map (orphan 111421 / SA debit Δ) against a previously normalized
	voucher and either skips or re-posts the unnormalized map before
	``make_gl_entries`` can repair it.
	"""
	from erpnext.subcontracting.doctype.subcontracting_receipt.subcontracting_receipt import (
		SubcontractingReceipt,
	)

	if getattr(SubcontractingReceipt.get_gl_entries, "_iran_scr_gl_normalize", False):
		return

	original = SubcontractingReceipt.get_gl_entries

	def get_gl_entries(self, inventory_account_map=None):
		gl_entries = original(self, inventory_account_map)
		from erpnext_extensions.iran_accounting.domain.currency import is_irr_company
		from erpnext_extensions.iran_accounting.domain.subcontracting_receipt_gl_balance import (
			normalize_subcontracting_receipt_gl_entries,
			uses_scr_clearing_balance_gl,
		)

		if is_irr_company(self.company) and uses_scr_clearing_balance_gl(self) and gl_entries is not None:
			# Fresh normalize for each get_gl_entries call (RIV compare + posting).
			flags = getattr(self, "flags", None)
			if flags is not None:
				flags.pop("irr_scr_clearing_balanced", None)
			gl_entries = normalize_subcontracting_receipt_gl_entries(self, gl_entries)
		return gl_entries

	get_gl_entries._iran_scr_gl_normalize = True
	SubcontractingReceipt.get_gl_entries = get_gl_entries


def _patch_stock_controller():
	from erpnext.controllers import stock_controller as sc
	from erpnext.controllers.stock_controller import StockController

	if not getattr(StockController, "_iran_original_get_gl_entries", None):
		StockController._iran_original_get_gl_entries = StockController.get_gl_entries
		StockController._iran_original_get_debit_field_precision = StockController.get_debit_field_precision
		StockController._iran_original_make_gl_entries = StockController.make_gl_entries
		StockController._iran_original_get_stock_ledger_details = StockController.get_stock_ledger_details

	for name, func in zvt.STOCK_CONTROLLER_METHODS.items():
		if name == "get_gl_entries":
			# Stock Entry only — see StockEntry.get_gl_entries below. DN/PR/SI must use core SLE-based GL.
			continue
		setattr(StockController, name, func)

	def get_debit_field_precision(self):
		if getattr(self, "company", None):
			return zvt.get_debit_field_precision_for_company(self)
		return self._iran_original_get_debit_field_precision()

	StockController.get_debit_field_precision = get_debit_field_precision

	def make_gl_entries(self, gl_entries=None, from_repost=False, via_landed_cost_voucher=False):
		from erpnext.accounts.general_ledger import make_gl_entries as _make_gl_entries
		from erpnext.accounts.general_ledger import make_reverse_gl_entries

		if self.docstatus == 2:
			make_reverse_gl_entries(voucher_type=self.doctype, voucher_no=self.name)

		provisional_accounting_for_non_stock_items = cint(
			frappe.get_cached_value(
				"Company", self.company, "enable_provisional_accounting_for_non_stock_items"
			)
		)

		is_asset_pr = any(d.get("is_fixed_asset") for d in self.get("items"))
		need_inventory_map = (self.get_stock_items() or self.get("packed_items")) and (
			cint(erpnext.is_perpetual_inventory_enabled(self.company))
		)

		inventory_account_map = frappe._dict()
		if need_inventory_map:
			inventory_account_map = self.get_inventory_account_map()

		if need_inventory_map or provisional_accounting_for_non_stock_items or is_asset_pr:
			if self.docstatus == 1:
				# v5.5.46: process_sle may have realigned SED in DB to native batch/MA
				# movement while in-memory items still hold draft integer rates.
				# Refresh before get_gl_entries so transfer GL matches SLE/SABE.
				if self.doctype == "Stock Entry" and not gl_entries:
					from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
						sync_native_outgoing_sed_into_memory_for_gl,
					)

					sync_native_outgoing_sed_into_memory_for_gl(self)

				if not gl_entries:
					gl_entries = (
						self.get_gl_entries(inventory_account_map, via_landed_cost_voucher)
						if self.doctype == "Purchase Receipt"
						else self.get_gl_entries(inventory_account_map)
					)
				# Iran post-processing: IRR rate×qty residual → Stock Adjustment (inventory)
				# or Round Off (non-inventory). Ordinary get_gl_entries remains ERPNext/ZVT.
				from erpnext_extensions.iran_accounting.domain.currency import is_irr_company
				from erpnext_extensions.iran_accounting.domain.irr_rounding_residual import (
					apply_irr_rate_rounding_residual_gl,
				)

				if is_irr_company(self.company) and gl_entries is not None:
					# SCR: Core divisional_loss mirrors Δ onto expense/clearing while
					# SVD−service already embeds Iran integer Δ → 2Δ clearing imbalance.
					# Normalize clearing to document amounts, rewrite SA residual, then
					# drop net-zero clearing rows (reuse drop_net_zero_merged_gl_rows).
					from erpnext_extensions.iran_accounting.domain.subcontracting_receipt_gl_balance import (
						normalize_subcontracting_receipt_gl_entries,
						uses_scr_clearing_balance_gl,
					)

					if uses_scr_clearing_balance_gl(self):
						gl_entries = normalize_subcontracting_receipt_gl_entries(self, gl_entries)

					apply_irr_rate_rounding_residual_gl(self, gl_entries)
					from erpnext_extensions.iran_accounting.domain.sabe_integer_valuation import (
						apply_sabe_localization_sa_gl,
					)

					apply_sabe_localization_sa_gl(self, gl_entries)
					from erpnext_extensions.iran_accounting.domain.irr_gl_precision_align import (
						align_irr_gl_map_to_currency_precision,
					)

					align_irr_gl_map_to_currency_precision(self, gl_entries)
					# Adjustment-account-only same-side aggregation (SA / round-off).
					# Never rewrite WIP/FG/inventory/other Core accounts here.
					from erpnext_extensions.iran_accounting.domain.stock_adjustment_gl_aggregate import (
						aggregate_adjustment_gl_entries,
					)

					gl_entries = aggregate_adjustment_gl_entries(self, gl_entries)
					# Manufacture / Repack: Stock Adjustment must be residual-only —
					# collapse any post-processor SA debit+credit pairs to one net row,
					# then drop net-zero merged inventory rows (same-account Repack)
					# so Core make_gl_entries never sees len(gl_map)==1.
					from erpnext_extensions.iran_accounting.domain.manufacture_expense_account import (
						finalize_normalized_manufacture_gl_map,
						uses_normalized_manufacture_gl,
					)

					if uses_normalized_manufacture_gl(self):
						gl_entries = finalize_normalized_manufacture_gl_map(self, gl_entries)

				skip_round_off = None
				if self.doctype == "Stock Entry":
					precision = self.get_debit_field_precision()
					if zvt._should_force_balanced_transfer_gl(self, precision):
						skip_round_off = self.name
				try:
					if skip_round_off:
						frappe.flags.skip_round_off_for_zero_value_stock_entry = skip_round_off
					_make_gl_entries(gl_entries, from_repost=from_repost)
				finally:
					frappe.flags.skip_round_off_for_zero_value_stock_entry = None

	StockController.make_gl_entries = make_gl_entries

	def get_stock_ledger_details(self):
		from erpnext.stock.doctype.inventory_dimension.inventory_dimension import get_inventory_dimensions

		stock_ledger = {}

		table = frappe.qb.DocType("Stock Ledger Entry")

		select_fields = [
			table.name,
			table.warehouse,
			table.stock_value_difference,
			table.valuation_rate,
			table.voucher_detail_no,
			table.item_code,
			table.posting_date,
			table.posting_time,
			table.actual_qty,
			table.qty_after_transaction,
			table.project,
		]

		sle_meta = frappe.get_meta("Stock Ledger Entry")
		for dimension in get_inventory_dimensions():
			if sle_meta.has_field(dimension.fieldname):
				select_fields.append(getattr(table, dimension.fieldname))

		stock_ledger_entries = (
			frappe.qb.from_(table)
			.select(*select_fields)
			.where(
				(table.voucher_type == self.doctype)
				& (table.voucher_no == self.name)
				& (table.is_cancelled == 0)
			)
		).run(as_dict=True)

		for sle in stock_ledger_entries:
			stock_ledger.setdefault(sle.voucher_detail_no, []).append(sle)

		return stock_ledger

	StockController.get_stock_ledger_details = get_stock_ledger_details

	# ERPNext 16.64 builds the preview's serial/batch bundles itself and masks restricted fields, so the
	# copy below would only break it (``get_columns`` has a fourth argument there).
	if len(inspect.signature(sc.get_columns).parameters) >= 4:
		return

	if not getattr(sc, "_iran_original_get_accounting_ledger_preview", None):
		sc._iran_original_get_accounting_ledger_preview = sc.get_accounting_ledger_preview

	def get_accounting_ledger_preview(doc, filters):
		# Delegate to the installed ERPNext preview so serial/batch bundles,
		# GL masking, and get_columns(..., masked_fields) stay aligned with Core.
		# make_gl_entries remains the Iran-patched StockController path.
		return sc._iran_original_get_accounting_ledger_preview(doc, filters)

	get_accounting_ledger_preview._iran_gl_preview_delegate = True
	sc.get_accounting_ledger_preview = get_accounting_ledger_preview


def _patch_stock_reconciliation():
	from erpnext.stock.doctype.stock_reconciliation.stock_reconciliation import StockReconciliation

	from erpnext_extensions.iran_accounting.domain.stock_reconciliation_erpnext import (
		patched_calculate_difference_amount,
		patched_recalculate_difference_amount_from_ledger,
		patched_remove_items_with_no_change,
		patched_set_row_values_from_ledger,
		patched_set_total_qty_and_amount,
	)

	# Idempotent even when header patches were installed on a previous apply().
	# RIV on ERPNext 16.60–16.64 rewrites SR rows via set_row_values_from_ledger
	# before GL rebuild; IRR integer truth must be restored at that point.
	if not getattr(StockReconciliation, "_iran_patched_ledger_row_sync", None):
		if callable(getattr(StockReconciliation, "set_row_values_from_ledger", None)) and callable(
			getattr(StockReconciliation, "recalculate_difference_amount_from_ledger", None)
		):
			StockReconciliation._iran_original_set_row_values_from_ledger = (
				StockReconciliation.set_row_values_from_ledger
			)
			StockReconciliation._iran_original_recalculate_difference_amount_from_ledger = (
				StockReconciliation.recalculate_difference_amount_from_ledger
			)
			StockReconciliation.set_row_values_from_ledger = patched_set_row_values_from_ledger
			StockReconciliation.recalculate_difference_amount_from_ledger = (
				patched_recalculate_difference_amount_from_ledger
			)
			StockReconciliation._iran_patched_ledger_row_sync = True
		else:
			frappe.logger("erpnext_extensions.iran_accounting").warning(
				"IRR SR ledger-row sync skipped: Core set_row_values_from_ledger / "
				"recalculate_difference_amount_from_ledger missing"
			)
			StockReconciliation._iran_patched_ledger_row_sync = True

	if getattr(StockReconciliation, "_iran_patched_set_total", None):
		return

	StockReconciliation._iran_original_set_total_qty_and_amount = StockReconciliation.set_total_qty_and_amount
	StockReconciliation._iran_original_calculate_difference_amount = (
		StockReconciliation.calculate_difference_amount
	)
	StockReconciliation._iran_original_remove_items_with_no_change = (
		StockReconciliation.remove_items_with_no_change
	)
	StockReconciliation.set_total_qty_and_amount = patched_set_total_qty_and_amount
	StockReconciliation.calculate_difference_amount = patched_calculate_difference_amount
	StockReconciliation.remove_items_with_no_change = patched_remove_items_with_no_change
	StockReconciliation._iran_patched_set_total = True


def _patch_stock_entry_pre_core_bridge():
	"""Run Iran pre-Core bridges after Server Scripts, before Core rate lookup.

	Frappe runs DocType Event Server Scripts *after* app ``before_validate``
	hooks. Custom 14 may append MAIN_PRODUCT_REJECT Scrap there — too late for
	``before_validate`` permit. Wrapping ``StockEntry.validate`` is the
	narrowest Core-free point where late rows exist and ``get_valuation_rate``
	has not yet run.
	"""
	from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry

	current = StockEntry.validate
	if getattr(current, "_iran_pre_core_bridge", None):
		return

	def validate(self):
		from erpnext_extensions.iran_accounting.manufacture_stage_costing import (
			permit_stage_equivalent_zero_valuation,
		)
		from erpnext_extensions.iran_accounting.scrap_costing import (
			permit_component_scrap_zero_valuation,
			permit_product_reject_zero_valuation,
		)

		# Late-added Iran-controlled outputs (Server Scripts) need the bridge now.
		permit_product_reject_zero_valuation(self)
		permit_stage_equivalent_zero_valuation(self)
		permit_component_scrap_zero_valuation(self)
		return current(self)

	validate._iran_pre_core_bridge = True
	StockEntry.validate = validate


def _patch_stock_entry():
	from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry

	import erpnext_extensions.iran_accounting.stock_entry as se_hooks

	if getattr(StockEntry, "_iran_patched", None):
		# Idempotent: never re-save wrapper as original.
		# Still ensure the pre-Core bridge wrap is present (upgrade path).
		_patch_stock_entry_pre_core_bridge()
		return

	se_hooks._original_set_total_incoming_outgoing_value = StockEntry.set_total_incoming_outgoing_value
	StockEntry.set_total_incoming_outgoing_value = se_hooks.patched_set_total_incoming_outgoing_value

	if not getattr(StockEntry, "before_gl_preview", None) or not getattr(
		StockEntry.before_gl_preview, "_iran_wrapped", None
	):
		_orig_before = getattr(StockEntry, "before_gl_preview", None)

		def before_gl_preview(self):
			se_hooks.before_gl_preview_stock_entry(self)
			if _orig_before:
				return _orig_before(self)

		before_gl_preview._iran_wrapped = True
		StockEntry.before_gl_preview = before_gl_preview

	current_get_gl = StockEntry.get_gl_entries
	if getattr(current_get_gl, "_iran_stock_entry_gl_wrapper", None):
		# Already wrapped somehow without _iran_patched — refuse circular save.
		frappe.throw(
			"iran_accounting: StockEntry.get_gl_entries already wrapped; refusing duplicate patch",
		)
	StockEntry._iran_original_stock_entry_get_gl_entries = current_get_gl

	def get_gl_entries(
		self, inventory_account_map=None, default_expense_account=None, default_cost_center=None
	):
		return zvt.iran_stock_entry_get_gl_entries(
			self, inventory_account_map, default_expense_account, default_cost_center
		)

	get_gl_entries._iran_stock_entry_gl_wrapper = True
	StockEntry.get_gl_entries = get_gl_entries

	# Whole-rial Additional Cost shares for IRR transfers (Core splits at 2 decimals).
	# ERPNext 16.64+ provides StockEntry.get_additional_cost_split. ERPNext 16.60
	# does not; the 16.60 shim rebuilds the same tuples from Core allocation.
	from erpnext_extensions.iran_accounting.domain.transfer_additional_cost import (
		legacy_additional_cost_split,
		split_additional_cost_in_whole_rials,
	)

	core_cost_split = getattr(StockEntry, "get_additional_cost_split", None) or legacy_additional_cost_split

	def get_additional_cost_split(self):
		return split_additional_cost_in_whole_rials(self, core_cost_split(self))

	StockEntry.get_additional_cost_split = get_additional_cost_split
	StockEntry._iran_patched = True
	_patch_stock_entry_pre_core_bridge()


def _install_iran_process_debit_credit_difference(gl):
	"""Bind Iran process_debit_credit_difference onto general_ledger.

	Stock-valuation voucher residuals (Stock Entry / RIV, etc.) absorb into
	Company.stock_adjustment_account. Ordinary accounting rounding still uses
	ERPNext ``make_round_off_gle`` / Company.round_off_account.
	"""

	def process_debit_credit_difference(gl_map):
		company = gl_map[0].company
		company_currency = erpnext.get_company_currency(company)
		from erpnext_extensions.iran_accounting.domain.currency import get_currency_precision, is_irr_company
		from erpnext_extensions.iran_accounting.domain.irr_gl_precision_align import (
			absorb_stock_valuation_precision_residual,
			currency_precision_quantum,
			is_stock_valuation_voucher_type,
		)

		if is_irr_company(company):
			precision = get_currency_precision(company_currency)
		else:
			precision = get_field_precision(
				frappe.get_meta("GL Entry").get_field("debit"), currency=company_currency
			)

		voucher_type = gl_map[0].voucher_type
		voucher_no = gl_map[0].voucher_no
		allowance = gl.get_debit_credit_allowance(voucher_type, precision)
		quantum = currency_precision_quantum(precision)
		# Stock valuation vouchers (Stock Entry / RIV, etc.): ERPNext hardcodes
		# Stock Entry allowance at 0.5, so a legitimate one-quantum IRR residual
		# (|diff|==1 at precision 0) never reaches absorption. Raise allowance to
		# one currency quantum ONLY for stock-valuation voucher types, then absorb
		# into Company.stock_adjustment_account — never Company.round_off_account.
		# Larger imbalances still throw. Ordinary JE/PE keep ERPNext Round Off.
		stock_valuation = is_stock_valuation_voucher_type(voucher_type)
		if is_irr_company(company) and stock_valuation:
			allowance = max(flt(allowance), quantum)

		debit_credit_diff, trx_cur_debit_credit_diff = gl.get_debit_credit_difference(gl_map, precision)

		if abs(debit_credit_diff) > allowance:
			if not (
				voucher_type == "Journal Entry"
				and frappe.get_cached_value("Journal Entry", voucher_no, "voucher_type")
				== "Exchange Gain Or Loss"
			):
				gl.raise_debit_credit_not_equal_error(debit_credit_diff, voucher_type, voucher_no)

		elif debit_credit_diff and precision == 0 and abs(debit_credit_diff) < 1:
			zvt.absorb_gl_map_rounding_residual(
				gl_map, precision, debit_credit_diff, trx_cur_debit_credit_diff
			)
		elif abs(debit_credit_diff) >= quantum:
			skip_zvt = False
			try:
				skip_zvt = (
					voucher_type == "Stock Entry"
					and frappe.flags.get("skip_round_off_for_zero_value_stock_entry") == voucher_no
				)
			except Exception:
				skip_zvt = False
			if skip_zvt:
				zvt.absorb_gl_map_rounding_residual(
					gl_map, precision, debit_credit_diff, trx_cur_debit_credit_diff
				)
			elif stock_valuation and is_irr_company(company):
				# Stock valuation precision residual → Stock Adjustment account.
				if not absorb_stock_valuation_precision_residual(
					gl_map,
					debit_credit_diff,
					trx_cur_debit_credit_diff,
					precision,
					company=company,
				):
					gl.raise_debit_credit_not_equal_error(
						debit_credit_diff, voucher_type, voucher_no
					)
			else:
				# Ordinary accounting rounding → ERPNext Round Off account.
				gl.make_round_off_gle(gl_map, debit_credit_diff, trx_cur_debit_credit_diff, precision)

		# Always drop company-currency 0/0 legs after residual absorb (stock SA
		# or Round Off). Previously only the Round Off branch stripped zeros.
		gl_map[:] = [
			e
			for e in gl_map
			if flt(e.get("debit"), precision) != 0 or flt(e.get("credit"), precision) != 0
		]

		debit_credit_diff, trx_cur_debit_credit_diff = gl.get_debit_credit_difference(gl_map, precision)
		if abs(debit_credit_diff) > allowance:
			if not (
				voucher_type == "Journal Entry"
				and frappe.get_cached_value("Journal Entry", voucher_no, "voucher_type")
				== "Exchange Gain Or Loss"
			):
				gl.raise_debit_credit_not_equal_error(debit_credit_diff, voucher_type, voucher_no)

	gl.process_debit_credit_difference = process_debit_credit_difference


def _bind_iran_general_ledger_entry_filters(gl):
	"""Bind merge/save/make_entry zero-value filters (idempotent rebind)."""

	def _is_non_zero_gl_entry(x, precision):
		if (
			x.voucher_type == "Journal Entry"
			and frappe.get_cached_value("Journal Entry", x.voucher_no, "voucher_type")
			== "Exchange Gain Or Loss"
		):
			return True

		if flt(x.debit, precision) != 0 or flt(x.credit, precision) != 0:
			return True

		if (
			x.voucher_type == "Stock Entry"
			and frappe.flags.get("skip_round_off_for_zero_value_stock_entry") == x.voucher_no
		):
			acct_precision = precision
			if x.get("account_currency"):
				acct_precision = get_field_precision(
					frappe.get_meta("GL Entry").get_field("debit_in_account_currency"),
					currency=x.account_currency,
				)
			if flt(x.debit_in_account_currency, acct_precision) != 0:
				return True
			if flt(x.credit_in_account_currency, acct_precision) != 0:
				return True

		return False

	def merge_similar_entries(gl_map, precision=None):
		# Preserve ERPNext Core merge semantics for all accounts. Iran only
		# strips zero-value rows afterward; adjustment aggregation is isolated
		# in aggregate_adjustment_gl_entries (allowlisted accounts only).
		merged = gl._iran_original_merge_similar_entries(gl_map, precision)
		if not merged:
			return merged
		company = merged[0].company if merged else erpnext.get_default_company()
		company_currency = erpnext.get_company_currency(company)
		if not precision:
			precision = get_field_precision(
				frappe.get_meta("GL Entry").get_field("debit"), currency=company_currency
			)
		return list(filter(lambda x: _is_non_zero_gl_entry(x, precision), merged))

	gl.merge_similar_entries = merge_similar_entries

	def _finalize_zero_value_stock_entry_gl_map_before_save(gl_map):
		if not gl_map or gl_map[0].voucher_type != "Stock Entry":
			return gl_map

		voucher_no = gl_map[0].voucher_no
		if frappe.flags.get("skip_round_off_for_zero_value_stock_entry") != voucher_no:
			return gl_map

		from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry

		doc = StockEntry({"doctype": "Stock Entry", "name": voucher_no, "company": gl_map[0].company})
		doc.purpose = frappe.get_cached_value("Stock Entry", voucher_no, "purpose")
		doc.total_incoming_value = frappe.get_cached_value("Stock Entry", voucher_no, "total_incoming_value")
		doc.total_outgoing_value = frappe.get_cached_value("Stock Entry", voucher_no, "total_outgoing_value")
		doc.value_difference = frappe.get_cached_value("Stock Entry", voucher_no, "value_difference")
		return zvt.finalize_zero_value_transfer_gl_map(doc, gl_map)

	def _strip_zero_company_currency_gl_entries(gl_map):
		"""Drop legs where company-currency debit and credit are both zero."""
		if not gl_map:
			return gl_map
		company = gl_map[0].company if hasattr(gl_map[0], "company") else gl_map[0].get("company")
		company_currency = erpnext.get_company_currency(company) if company else None
		from erpnext_extensions.iran_accounting.domain.currency import (
			get_currency_precision,
			is_irr_company,
		)

		if company and is_irr_company(company):
			precision = get_currency_precision(company_currency)
		else:
			precision = get_field_precision(
				frappe.get_meta("GL Entry").get_field("debit"), currency=company_currency
			)
		return [e for e in gl_map if _is_non_zero_gl_entry(e, precision)]

	def save_entries(gl_map, adv_adj, update_outstanding, from_repost=False):
		if not from_repost:
			gl.validate_cwip_accounts(gl_map)

		gl_map = _finalize_zero_value_stock_entry_gl_map_before_save(gl_map)
		gl.process_debit_credit_difference(gl_map)
		gl_map = _finalize_zero_value_stock_entry_gl_map_before_save(gl_map)
		# Invoice / JE round-off legs may appear during process_debit_credit_difference.
		# Aggregate allowlisted adjustment accounts only (never WIP/FG/party/etc.).
		from erpnext_extensions.iran_accounting.domain.currency import is_irr_company
		from erpnext_extensions.iran_accounting.domain.stock_adjustment_gl_aggregate import (
			aggregate_adjustment_gl_entries,
		)

		company = gl_map[0].company if gl_map else None
		if company and is_irr_company(company):
			gl_map = aggregate_adjustment_gl_entries(None, gl_map)
		gl_map = _strip_zero_company_currency_gl_entries(gl_map)

		dimension_filter_map = gl.get_dimension_filter_map()
		if gl_map:
			gl.check_freezing_date(gl_map[0]["posting_date"], gl_map[0]["company"], adv_adj)
			is_opening = any(d.get("is_opening") == "Yes" for d in gl_map)
			if gl_map[0]["voucher_type"] != "Period Closing Voucher":
				gl.validate_against_pcv(is_opening, gl_map[0]["posting_date"], gl_map[0]["company"])

		for entry in gl_map:
			gl.validate_allowed_dimensions(entry, dimension_filter_map)
			gl.make_entry(entry, adv_adj, update_outstanding, from_repost)

	gl.save_entries = save_entries

	def make_entry(args, adv_adj, update_outstanding, from_repost=False, *, from_reversal=False):
		"""Iran zero-value / currency prep + Core make_entry.

		ERPNext 16.54+ adds keyword-only ``from_reversal`` (set on
		``gle.flags.from_reversal`` inside Core). Forward it explicitly; do not
		swallow unknown kwargs. On pre-16.54 Core (no param), only the legacy
		positional call is used — ``from_reversal=True`` then fails closed.
		"""
		round_gl_entry_amounts(args)
		company = args.get("company") if isinstance(args, dict) else getattr(args, "company", None)
		if company:
			company_currency = erpnext.get_company_currency(company)
			from erpnext_extensions.iran_accounting.domain.currency import (
				get_currency_precision,
				is_irr_company,
			)

			precision = (
				get_currency_precision(company_currency)
				if is_irr_company(company)
				else get_field_precision(
					frappe.get_meta("GL Entry").get_field("debit"), currency=company_currency
				)
			)
			debit = flt(args.get("debit") if isinstance(args, dict) else args.debit, precision)
			credit = flt(args.get("credit") if isinstance(args, dict) else args.credit, precision)
			if not debit and not credit:
				return None

			def _get(key, default=0):
				return args.get(key, default) if isinstance(args, dict) else getattr(args, key, default)

			def _set(key, val):
				if isinstance(args, dict):
					args[key] = val
				else:
					setattr(args, key, val)

			acct_cur = _get("account_currency") or company_currency
			if not _get("account_currency"):
				_set("account_currency", acct_cur)
			if debit and not flt(_get("debit_in_account_currency")):
				_set("debit_in_account_currency", debit)
			if credit and not flt(_get("credit_in_account_currency")):
				_set("credit_in_account_currency", credit)
			if debit and not flt(_get("debit_in_transaction_currency")):
				_set("debit_in_transaction_currency", debit)
			if credit and not flt(_get("credit_in_transaction_currency")):
				_set("credit_in_transaction_currency", credit)

		orig = gl._iran_original_make_entry
		if "from_reversal" in inspect.signature(orig).parameters:
			return orig(
				args, adv_adj, update_outstanding, from_repost, from_reversal=from_reversal
			)
		if from_reversal:
			raise TypeError(
				"Iran make_entry: from_reversal=True but Core make_entry has no "
				"from_reversal parameter (pre-16.54). Refusing to drop the flag."
			)
		return orig(args, adv_adj, update_outstanding, from_repost)

	make_entry._iran_make_entry_from_reversal = True
	gl.make_entry = make_entry
	gl._iran_zero_value_filters_bound = True


# Fail-closed fingerprint of vanilla general_ledger.make_entry.
# Primary: ERPNext 16.54.0–16.64.2 (keyword-only from_reversal; body identical
# on 16.60.0, 16.64.0, 16.64.1 and live 16.64.2 — revalidated against tagged sources).
# Alternate: ERPNext ≤16.53.x (no from_reversal) — still allow-listed for
# previously supported minors on the RIV/UVR version table.
_MAKE_ENTRY_FINGERPRINT = {
	"signatures": (
		# ERPNext 16.54.0+ / 16.60.x–16.64.2
		"(args, adv_adj, update_outstanding, from_repost=False, *, from_reversal=False)",
		# ERPNext ≤16.53.x
		"(args, adv_adj, update_outstanding, from_repost=False)",
	),
	# ERPNext 16.54.0–16.64.2 (sets gle.flags.from_reversal)
	"source_sha256": "60cc26d9e2b3905c368fdbc438ae420f4767a0442251ab7efa8e5a92714e078b",
	"source_sha256_alternates": (
		# ERPNext ≤16.53.0 (no from_reversal)
		"7e293a47c497bd709a343eadaed6cd1ba2555a86c0ae8c3d844fe9d11915239e",
	),
	"must_contain": ("GL Entry", "from_repost"),
}


def assert_make_entry_patch_supported(original_fn) -> None:
	"""Fail-closed: only wrap a known ERPNext general_ledger.make_entry body."""
	from erpnext_extensions.iran_accounting.domain.riv_rate_guard import (
		_SUPPORTED_ERPNEXT_MINOR,
		_SUPPORTED_FRAPPE_MINOR,
		major_minor,
		normalize_callable_signature,
		normalize_function_source,
		source_sha256,
	)

	erp_ver = getattr(erpnext, "__version__", "")
	fr_ver = getattr(frappe, "__version__", "")
	erp_mm, fr_mm = major_minor(erp_ver), major_minor(fr_ver)
	if erp_mm not in _SUPPORTED_ERPNEXT_MINOR:
		raise RuntimeError(
			f"GL make_entry guard: ERPNext {erp_ver} is not on the explicit support "
			f"allow-list ({', '.join(sorted(_SUPPORTED_ERPNEXT_MINOR))}). "
			"Wrapper not installed."
		)
	if fr_mm not in _SUPPORTED_FRAPPE_MINOR:
		raise RuntimeError(
			f"GL make_entry guard: Frappe {fr_ver} is not on the explicit support "
			f"allow-list ({', '.join(sorted(_SUPPORTED_FRAPPE_MINOR))}). "
			"Wrapper not installed."
		)

	sig = normalize_callable_signature(original_fn)
	accepted_sigs = set(_MAKE_ENTRY_FINGERPRINT["signatures"])
	if sig not in accepted_sigs:
		raise RuntimeError(
			"GL make_entry guard: signature "
			f"{sig!r} is not in allow-list {sorted(accepted_sigs)}. "
			"Incompatible Core parameter set — wrapper not installed (fail-closed)."
		)
	digest = source_sha256(original_fn)
	accepted = {
		_MAKE_ENTRY_FINGERPRINT["source_sha256"],
		*(_MAKE_ENTRY_FINGERPRINT.get("source_sha256_alternates") or ()),
	}
	if digest not in accepted:
		raise RuntimeError(
			"GL make_entry guard: source fingerprint "
			f"{digest} != allow-list {sorted(accepted)}. "
			"Wrapper not installed (fail-closed)."
		)
	norm = normalize_function_source(original_fn)
	for token in _MAKE_ENTRY_FINGERPRINT["must_contain"]:
		if token not in norm:
			raise RuntimeError(
				"GL make_entry guard: normalized source missing required token "
				f"{token!r}. Wrapper not installed."
			)
	# 16.54+ bodies must expose from_reversal end-to-end.
	if "from_reversal" in sig and "from_reversal" not in norm:
		raise RuntimeError(
			"GL make_entry guard: signature declares from_reversal but normalized "
			"source does not reference it. Wrapper not installed."
		)


def _patch_general_ledger():
	import erpnext.accounts.general_ledger as gl

	if getattr(gl, "_iran_patched", None):
		# Upgrade path: rebind debit/credit + zero-value filters so workers pick
		# up A2 account-currency / 0/0 strip / from_reversal forwarding without
		# requiring a full restart.
		_install_iran_process_debit_credit_difference(gl)
		_bind_iran_general_ledger_entry_filters(gl)
		return

	# Fingerprint vanilla Core before wrapping (fail-closed).
	assert_make_entry_patch_supported(gl.make_entry)

	gl._iran_original_merge_similar_entries = gl.merge_similar_entries
	gl._iran_original_save_entries = gl.save_entries
	gl._iran_original_process_debit_credit_difference = gl.process_debit_credit_difference
	gl._iran_original_make_entry = gl.make_entry
	gl._iran_original_get_debit_credit_difference = gl.get_debit_credit_difference

	gl.absorb_gl_map_rounding_residual = zvt.absorb_gl_map_rounding_residual

	gl._iran_original_distribute_cc = gl.distribute_gl_based_on_cost_center_allocation

	def distribute_gl_based_on_cost_center_allocation(gl_map, precision=None, from_repost=False):
		from erpnext_extensions.iran_accounting.domain.gl_cost_center_allocation import (
			distribute_gl_based_on_cost_center_allocation_irr,
		)

		return distribute_gl_based_on_cost_center_allocation_irr(
			gl_map, precision=precision, from_repost=from_repost
		)

	gl.distribute_gl_based_on_cost_center_allocation = distribute_gl_based_on_cost_center_allocation

	_bind_iran_general_ledger_entry_filters(gl)
	_install_iran_process_debit_credit_difference(gl)

	def get_debit_credit_difference(gl_map, precision):
		for entry in gl_map:
			round_gl_entry_amounts(entry)
		return gl._iran_original_get_debit_credit_difference(gl_map, precision)

	gl.get_debit_credit_difference = get_debit_credit_difference
	gl._iran_patched = True


def _patch_accounts_controller():
	from erpnext.controllers import accounts_controller as ac

	if not getattr(ac, "_iran_patched_set_balance", None):
		_orig = ac.set_balance_in_account_currency

		def set_balance_in_account_currency(
			gl_dict, account_currency=None, conversion_rate=None, company_currency=None
		):
			_orig(gl_dict, account_currency, conversion_rate, company_currency)
			if not company_currency and gl_dict.get("company"):
				company_currency = erpnext.get_company_currency(gl_dict.company)
			if not account_currency:
				account_currency = gl_dict.get("account_currency") or company_currency
			acct_precision = get_currency_precision(account_currency)

			if flt(gl_dict.debit) and not flt(gl_dict.debit_in_account_currency):
				gl_dict.debit_in_account_currency = (
					gl_dict.debit
					if account_currency == company_currency
					else flt(gl_dict.debit / conversion_rate, acct_precision)
				)

			if flt(gl_dict.credit) and not flt(gl_dict.credit_in_account_currency):
				gl_dict.credit_in_account_currency = (
					gl_dict.credit
					if account_currency == company_currency
					else flt(gl_dict.credit / conversion_rate, acct_precision)
				)

		ac.set_balance_in_account_currency = set_balance_in_account_currency
		ac._iran_patched_set_balance = True


# Fingerprint of vanilla AccountsController.make_precision_loss_gl_entry on
# ERPNext 16.35.0–16.37.0 (normalized AST hash via riv_rate_guard helpers).
# Fail-closed if the upstream method changes — do not silently wrap an unknown body.
_PRECISION_LOSS_FINGERPRINT = {
	"signature": "(self, gl_entries)",
	"source_sha256": "4ed33c31cb63e100de245a6c2a7d44c72baf4c541cd0a877164b5c98d5aa345f",
	"must_contain": ("precision_loss", "base_net_total", "conversion_rate"),
}


def assert_pattern_a_precision_loss_patch_supported(original_fn) -> None:
	"""Fail-closed: only wrap a known ERPNext make_precision_loss_gl_entry body."""
	from erpnext_extensions.iran_accounting.domain.riv_rate_guard import (
		_SUPPORTED_ERPNEXT_MINOR,
		_SUPPORTED_FRAPPE_MINOR,
		major_minor,
		normalize_callable_signature,
		normalize_function_source,
		source_sha256,
	)

	erp_ver = getattr(erpnext, "__version__", "")
	fr_ver = getattr(frappe, "__version__", "")
	erp_mm, fr_mm = major_minor(erp_ver), major_minor(fr_ver)
	if erp_mm not in _SUPPORTED_ERPNEXT_MINOR:
		raise RuntimeError(
			f"Pattern A precision-loss guard: ERPNext {erp_ver} is not on the "
			f"explicit support allow-list ({', '.join(sorted(_SUPPORTED_ERPNEXT_MINOR))}). "
			"Wrapper not installed."
		)
	if fr_mm not in _SUPPORTED_FRAPPE_MINOR:
		raise RuntimeError(
			f"Pattern A precision-loss guard: Frappe {fr_ver} is not on the "
			f"explicit support allow-list ({', '.join(sorted(_SUPPORTED_FRAPPE_MINOR))}). "
			"Wrapper not installed."
		)

	sig = normalize_callable_signature(original_fn)
	if sig != _PRECISION_LOSS_FINGERPRINT["signature"]:
		raise RuntimeError(
			"Pattern A precision-loss guard: make_precision_loss_gl_entry signature "
			f"{sig!r} != {_PRECISION_LOSS_FINGERPRINT['signature']!r}. Wrapper not installed."
		)
	digest = source_sha256(original_fn)
	if digest != _PRECISION_LOSS_FINGERPRINT["source_sha256"]:
		raise RuntimeError(
			"Pattern A precision-loss guard: make_precision_loss_gl_entry fingerprint "
			f"{digest} != allow-list {_PRECISION_LOSS_FINGERPRINT['source_sha256']}. "
			"Wrapper not installed (fail-closed)."
		)
	norm = normalize_function_source(original_fn)
	for token in _PRECISION_LOSS_FINGERPRINT["must_contain"]:
		if token not in norm:
			raise RuntimeError(
				"Pattern A precision-loss guard: make_precision_loss_gl_entry missing "
				f"required token {token!r}. Wrapper not installed."
			)


def _patch_pattern_a_precision_loss():
	"""Skip ERPNext product-first precision-loss GLE for RATE-FIRST Pattern A PI/SI.

	ERPNext posts Round Off when base_net_total != net_total × conversion_rate.
	Under Pattern A that difference is the composition policy, not a precision loss.

	Fail-closed: skip only after RATE-FIRST invariants hold. Invalid Pattern A
	throws — never delegates to vanilla (vanilla would glue the hybrid residual).
	"""
	from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import PurchaseInvoice
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import SalesInvoice
	from erpnext.controllers.accounts_controller import AccountsController

	from erpnext_extensions.iran_accounting.domain.qty_rate_amount import (
		is_pattern_a_fx_invoice,
		validate_pattern_a_rate_first_invariants,
	)

	# Already on the fail-closed wrapper covering PI+SI — idempotent no-op.
	if getattr(AccountsController.make_precision_loss_gl_entry, "_iran_pattern_a_fail_closed_v5745", False):
		return

	_orig = AccountsController.make_precision_loss_gl_entry
	# Unwrap any prior Pattern A skip (identity-only 5.2.24 / PI-only 5.2.x) to the true original.
	if getattr(_orig, "_iran_pattern_a_skip", False):
		_orig = getattr(AccountsController, "_iran_original_precision_loss", _orig)

	assert_pattern_a_precision_loss_patch_supported(_orig)

	def make_precision_loss_gl_entry(self, gl_entries):
		if not is_pattern_a_fx_invoice(self):
			return AccountsController._iran_original_precision_loss(self, gl_entries)
		validate_pattern_a_rate_first_invariants(self)
		return

	make_precision_loss_gl_entry._iran_pattern_a_skip = True
	make_precision_loss_gl_entry._iran_pattern_a_fail_closed = True
	make_precision_loss_gl_entry._iran_pattern_a_fail_closed_v5745 = True
	AccountsController._iran_original_precision_loss = _orig
	AccountsController.make_precision_loss_gl_entry = make_precision_loss_gl_entry
	PurchaseInvoice.make_precision_loss_gl_entry = make_precision_loss_gl_entry
	SalesInvoice.make_precision_loss_gl_entry = make_precision_loss_gl_entry
	AccountsController._iran_patched_precision_loss = True
	PurchaseInvoice._iran_patched_precision_loss = True
	SalesInvoice._iran_patched_precision_loss = True


def _patch_stock_ledger_engine():
	import erpnext.stock.stock_ledger as sl

	from erpnext_extensions.iran_accounting.domain.currency import is_irr_company
	from erpnext_extensions.iran_accounting.domain.ledger_rounding import round_sle_monetary_fields
	from erpnext_extensions.iran_accounting.domain.negative_stock_healing import (
		make_validate_negative_stock_wrapper,
	)
	from erpnext_extensions.iran_accounting.domain.riv_rate_guard import (
		assert_erpnext_riv_rate_patch_supported,
		make_update_rate_on_stock_entry_wrapper,
	)
	from erpnext_extensions.iran_accounting.domain.riv_valuation_guard import (
		assert_sle_valuation_integrity_after_sync,
		assert_sle_valuation_integrity_before_vanilla,
		make_recalculate_amounts_wrapper,
		mark_sle_running_balance_processed_after_vanilla,
		restore_vanilla_zero_qty_terminal_stock_value,
	)
	from erpnext_extensions.iran_accounting.domain.sle_persistence import (
		persist_processed_sle_if_possible,
		restore_out_of_scope_sle_ledger_state,
		snapshot_sle_ledger_state,
	)
	from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
		sync_irr_sle_from_stock_entry_row,
	)
	from erpnext_extensions.iran_accounting.domain.stock_reconciliation_sync import (
		sync_irr_sle_from_stock_reconciliation_row,
	)

	# Fail-closed upgrade guard before (re)installing the rate wrapper.
	assert_erpnext_riv_rate_patch_supported()

	# Reject-only Manufacture: Core get_produced_row_rate keeps historical SLE
	# incoming_rate when no is_finished_item absorber exists. Surface corrected
	# SED valuation so bundle update_bundle_rate + SLE SVD follow document cost.
	if not getattr(sl.update_entries_after, "_iran_reject_only_produced_rate", None):
		_orig_produced = sl.update_entries_after.get_produced_row_rate

		def get_produced_row_rate(self, sle):
			from erpnext_extensions.iran_accounting.domain.reject_only_riv_rate import (
				get_iran_reject_only_produced_rate,
			)

			iran_rate = get_iran_reject_only_produced_rate(sle)
			if iran_rate is not None:
				return iran_rate
			return _orig_produced(self, sle)

		sl.update_entries_after.get_produced_row_rate = get_produced_row_rate
		sl.update_entries_after._iran_reject_only_produced_rate = True
		sl.update_entries_after._iran_original_get_produced_row_rate = _orig_produced

	# PENDING_PURCHASE_INVOICE_VALUATION: honor document-zero PR until PI posts.
	if not getattr(sl.update_entries_after, "_iran_pending_pi_allow_zero", None):
		_orig_allow_zero = sl.update_entries_after.check_if_allow_zero_valuation_rate

		def check_if_allow_zero_valuation_rate(self, voucher_type, voucher_detail_no):
			flag = _orig_allow_zero(self, voucher_type, voucher_detail_no)
			if flag:
				return flag
			try:
				from erpnext_extensions.iran_accounting.domain.pending_purchase_invoice_valuation import (
					honor_zero_inbound_for_pending_pi,
				)

				if honor_zero_inbound_for_pending_pi(voucher_type, voucher_detail_no):
					return 1
			except Exception:
				pass
			return flag

		sl.update_entries_after.check_if_allow_zero_valuation_rate = check_if_allow_zero_valuation_rate
		sl.update_entries_after._iran_pending_pi_allow_zero = True
		sl.update_entries_after._iran_original_check_if_allow_zero_valuation_rate = _orig_allow_zero

	# After ERPNext dynamic rate (incl. set_landed_cost_based_on_purchase_invoice_rate),
	# re-assert document-zero for PENDING_PURCHASE_INVOICE_VALUATION so MA keeps svd=0.
	if not getattr(sl.update_entries_after, "_iran_pending_pi_dynamic_rate", None):
		_orig_dynamic = sl.update_entries_after.get_dynamic_incoming_outgoing_rate

		def get_dynamic_incoming_outgoing_rate(self, sle):
			_orig_dynamic(self, sle)
			try:
				from erpnext_extensions.iran_accounting.domain.pending_purchase_invoice_valuation import (
					align_pending_pi_sle_incoming_to_document_zero,
				)

				align_pending_pi_sle_incoming_to_document_zero(sle)
			except Exception:
				pass

		sl.update_entries_after.get_dynamic_incoming_outgoing_rate = get_dynamic_incoming_outgoing_rate
		sl.update_entries_after._iran_pending_pi_dynamic_rate = True
		sl.update_entries_after._iran_original_get_dynamic_incoming_outgoing_rate = _orig_dynamic

	# Pending-PI MA v2: preserve warehouse stock_value (do not drop leftover via qty*rate).
	# Reinstall even when v1 align-only MA wrap was previously installed in-process.
	if not getattr(sl.update_entries_after, "_iran_pending_pi_ma_v2", None):
		_orig_ma = getattr(
			sl.update_entries_after,
			"_iran_original_get_moving_average_values",
			None,
		) or sl.update_entries_after.get_moving_average_values
		# Unwrap prior pending-PI MA wrap if present.
		if getattr(sl.update_entries_after, "_iran_pending_pi_ma", None) and getattr(
			sl.update_entries_after, "_iran_original_get_moving_average_values", None
		):
			_orig_ma = sl.update_entries_after._iran_original_get_moving_average_values

		def get_moving_average_values(self, sle):
			try:
				from erpnext_extensions.iran_accounting.domain.pending_purchase_invoice_valuation import (
					apply_pending_pi_moving_average,
				)

				if apply_pending_pi_moving_average(self, sle):
					return
			except Exception:
				pass
			from erpnext_extensions.iran_accounting.domain.stock_ledger_deterministic import (
				carry_stock_value_into_moving_average,
			)

			carry_stock_value_into_moving_average(self, sle)
			return _orig_ma(self, sle)

		sl.update_entries_after.get_moving_average_values = get_moving_average_values
		sl.update_entries_after._iran_pending_pi_ma = True
		sl.update_entries_after._iran_pending_pi_ma_v2 = True
		sl.update_entries_after._iran_original_get_moving_average_values = _orig_ma

	if not getattr(sl, "_iran_patched_update_entries_after", None):
		_orig_set_precision = sl.update_entries_after.set_precision
		_orig_process_sle = sl.update_entries_after.process_sle

		def set_precision(self):
			_orig_set_precision(self)
			company_currency = erpnext.get_company_currency(self.company)
			self.currency_precision = get_currency_precision(company_currency)

		sl.update_entries_after.set_precision = set_precision

		def process_sle(self, sle):
			company = getattr(self, "company", None) or (
				sle.get("company") if hasattr(sle, "get") else None
			)
			frappe.local.iran_riv_update_entries_after = self
			try:
				pre = None
				if company and is_irr_company(company):
					# Pending-PI: clear stale SLE incoming_rate to document PR rate 0
					# before vanilla MA so RIV does not invent negative incoming SVD.
					from erpnext_extensions.iran_accounting.domain.pending_purchase_invoice_valuation import (
						align_pending_pi_sle_incoming_to_document_zero,
					)

					align_pending_pi_sle_incoming_to_document_zero(sle)
					from erpnext_extensions.iran_accounting.domain.stock_ledger_deterministic import (
						apply_authoritative_acquisition_incoming_rate,
					)

					apply_authoritative_acquisition_incoming_rate(sle, company)
					# Native-outgoing Material Issue/Transfer: drop DB-sticky
					# SLE.outgoing_rate so Core MA uses wh_data.valuation_rate
					# (poisoned SED stamps otherwise drive I3 on consume-to-zero).
					from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
						clear_manufacture_overclaim_outgoing_rate_for_riv,
						clear_sticky_native_outgoing_rate_for_riv,
					)

					clear_sticky_native_outgoing_rate_for_riv(sle)
					# CASE E: Manufacture SED overclaim sticky rate (30100298 /
					# MAT-STE-2026-36178-1) — clear before Core MA so SVD is not
					# rate×qty poison while previous layer is empty.
					clear_manufacture_overclaim_outgoing_rate_for_riv(sle, engine=self)
					# CASE A: consume-to-zero with desynced wh_data (future balance)
					# yields positive SVD / I3. Reseed from chronological previous.
					from erpnext_extensions.iran_accounting.domain.sle_persistence import (
						reseed_wh_data_from_chronological_previous,
					)

					reseed_wh_data_from_chronological_previous(self, sle)
					# Out-of-scope soft-skip: do not rewrite unrelated historical SLE.
					# Still advance wh_data from the existing SLE so chronology continues.
					if assert_sle_valuation_integrity_before_vanilla(self, sle) is False:
						pre = snapshot_sle_ledger_state(sle)
						restore_out_of_scope_sle_ledger_state(self, sle, pre)
						return
					pre = snapshot_sle_ledger_state(sle)
				_orig_process_sle(self, sle)
				if company and is_irr_company(company):
					# I4 leftover-value is only valid after vanilla copied running qty.
					# Early return / insert-default qty_after=0 is not a final warehouse balance.
					mark_sle_running_balance_processed_after_vanilla(self, sle)
					from erpnext_extensions.iran_accounting.domain.riv_rate_guard import (
						consume_force_sle_restore_flag,
					)

					# FIX B2: rejected Manufacture/Repack propagation already restored
					# the SE snapshot. Restore this SLE + wh_data *before* Iran sync.
					# Otherwise zero-qty residual absorb (align_sed_from_native_outgoing_sle)
					# rewrites SED from the rejected SLE rates and undoes SE restore.
					if consume_force_sle_restore_flag():
						restore_out_of_scope_sle_ledger_state(self, sle, pre)
						persist_processed_sle_if_possible(sle)
						return

					vanilla_qty_after = flt(
						sle.get("qty_after_transaction") if hasattr(sle, "get") else sle.qty_after_transaction
					)
					vanilla_stock_value = flt(
						sle.get("stock_value") if hasattr(sle, "get") else sle.stock_value
					)
					sync_irr_sle_from_stock_reconciliation_row(sle)
					sync_irr_sle_from_stock_entry_row(sle)
					round_sle_monetary_fields(sle, company)
					sync_irr_sle_from_stock_entry_row(sle)
					# Pending-PI: re-assert document-zero after IRR deterministic may invent
					# incoming_rate from prev_value/prev_qty; recover svd=0 if MA dropped leftover.
					from erpnext_extensions.iran_accounting.domain.pending_purchase_invoice_valuation import (
						apply_pending_pi_post_vanilla_economics,
					)

					apply_pending_pi_post_vanilla_economics(sle, engine=self)
					from erpnext_extensions.iran_accounting.domain.stock_ledger_deterministic import (
						align_authoritative_acquisition_movement,
					)

					align_authoritative_acquisition_movement(sle, company, engine=self)
					restore_vanilla_zero_qty_terminal_stock_value(
						sle, vanilla_stock_value, vanilla_qty_after
					)
					# CASE E: restore_vanilla only clears stock_value; if Core /
					# SED left a discontinuous SVD at qty=0, repair continuity.
					if (
						flt(
							sle.get("qty_after_transaction")
							if hasattr(sle, "get")
							else sle.qty_after_transaction
						)
						== 0
						and flt(
							sle.get("actual_qty") if hasattr(sle, "get") else sle.actual_qty
						)
						< 0
					):
						from erpnext_extensions.iran_accounting.domain.currency import (
							get_company_currency,
						)
						from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
							_repair_empty_warehouse_valuation_continuity,
						)

						_repair_empty_warehouse_valuation_continuity(
							sle,
							ccy=get_company_currency(company),
							purpose=frappe.db.get_value(
								"Stock Entry",
								sle.get("voucher_no")
								if hasattr(sle, "get")
								else getattr(sle, "voucher_no", None),
								"purpose",
							),
						)
					# Integer SABE policy after Core selection + warehouse clear:
					# localize SABE rates/SVD; at consume-to-zero leave WH SLE SVD
					# (Case B) and queue A2 localization to Stock Adjustment.
					from erpnext_extensions.iran_accounting.domain.sabe_integer_valuation import (
						apply_integer_sabe_policy_to_sle,
					)
					from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
						reassert_document_amount_authority_sle,
					)

					apply_integer_sabe_policy_to_sle(sle, engine=self)
					# Manufacture/Repack: keep SED.amount on SLE even when SABE
					# qty×rate or a no-bundle Core path drifted (43598/43604/43606).
					reassert_document_amount_authority_sle(sle)
					# Case D safety net for no-bundle / post-reassert paths:
					# SABE align already guards inside apply_integer_sabe_policy_to_sle;
					# reassert or Core-only rows still need the reconstruct.
					from erpnext_extensions.iran_accounting.domain.currency import (
						get_company_currency as _get_ccy_case_d,
					)
					from erpnext_extensions.iran_accounting.domain.sabe_integer_valuation import (
						_apply_case_d_after_sabe_align,
					)

					_apply_case_d_after_sabe_align(
						sle, engine=self, ccy=_get_ccy_case_d(company)
					)
					# Transfer inward: SABE qty×rate must not break outward conservation
					# (PO-JOB12112 +1 / MAT-STE-2026-43659 −281).
					from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
						reassert_transfer_inward_conservation_sle,
					)

					reassert_transfer_inward_conservation_sle(sle, engine=self)
					if assert_sle_valuation_integrity_after_sync(sle, engine=self) is False:
						# Vanilla already wrote; restore pre-RIV economics so target
						# RIV does not create new I1 on unrelated FG cascades.
						restore_out_of_scope_sle_ledger_state(self, sle, pre)
						persist_processed_sle_if_possible(sle)
						return
					persist_processed_sle_if_possible(sle)
			finally:
				frappe.local.iran_riv_update_entries_after = None

		process_sle._iran_sabe_integer_policy = True
		sl.update_entries_after.process_sle = process_sle
		sl._iran_patched_update_entries_after = True

	# Ensure pending-PI incoming alignment + post-vanilla economics even when
	# process_sle was patched earlier in this process without those calls.
	if not getattr(sl.update_entries_after.process_sle, "_iran_pending_pi_align", None):
		_live_process = sl.update_entries_after.process_sle

		def process_sle_with_pending_pi_align(self, sle):
			company = getattr(self, "company", None) or (
				sle.get("company") if hasattr(sle, "get") else None
			)
			if company and is_irr_company(company):
				from erpnext_extensions.iran_accounting.domain.pending_purchase_invoice_valuation import (
					align_pending_pi_sle_incoming_to_document_zero,
					apply_pending_pi_post_vanilla_economics,
				)

				align_pending_pi_sle_incoming_to_document_zero(sle)
				result = _live_process(self, sle)
				apply_pending_pi_post_vanilla_economics(sle, engine=self)
				return result
			return _live_process(self, sle)

		process_sle_with_pending_pi_align._iran_pending_pi_align = True
		process_sle_with_pending_pi_align._iran_pending_pi_post_econ = True
		process_sle_with_pending_pi_align._iran_sabe_integer_policy = getattr(
			_live_process, "_iran_sabe_integer_policy", None
		)
		process_sle_with_pending_pi_align._iran_original = _live_process
		sl.update_entries_after.process_sle = process_sle_with_pending_pi_align
	elif not getattr(sl.update_entries_after.process_sle, "_iran_pending_pi_post_econ", None):
		# Hot-upgrade: align wrap exists but lacks post-vanilla economics.
		_live_process = sl.update_entries_after.process_sle

		def process_sle_with_pending_pi_post_econ(self, sle):
			result = _live_process(self, sle)
			try:
				company = getattr(self, "company", None) or (
					sle.get("company") if hasattr(sle, "get") else None
				)
				if company and is_irr_company(company):
					from erpnext_extensions.iran_accounting.domain.pending_purchase_invoice_valuation import (
						apply_pending_pi_post_vanilla_economics,
					)

					apply_pending_pi_post_vanilla_economics(sle, engine=self)
			except Exception:
				pass
			return result

		process_sle_with_pending_pi_post_econ._iran_pending_pi_align = True
		process_sle_with_pending_pi_post_econ._iran_pending_pi_post_econ = True
		process_sle_with_pending_pi_post_econ._iran_sabe_integer_policy = getattr(
			_live_process, "_iran_sabe_integer_policy", None
		)
		process_sle_with_pending_pi_post_econ._iran_original = _live_process
		sl.update_entries_after.process_sle = process_sle_with_pending_pi_post_econ

	# Hot-upgrade: integer SABE policy after Core when older process_sle lacks it.
	if not getattr(sl.update_entries_after.process_sle, "_iran_sabe_integer_policy", None):
		_live_sabe = sl.update_entries_after.process_sle

		def process_sle_with_sabe_integer(self, sle):
			result = _live_sabe(self, sle)
			try:
				company = getattr(self, "company", None) or (
					sle.get("company") if hasattr(sle, "get") else None
				)
				if company and is_irr_company(company):
					from erpnext_extensions.iran_accounting.domain.sabe_integer_valuation import (
						apply_integer_sabe_policy_to_sle,
					)
					from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
						reassert_document_amount_authority_sle,
					)

					apply_integer_sabe_policy_to_sle(sle, engine=self)
					reassert_document_amount_authority_sle(sle)
					from erpnext_extensions.iran_accounting.domain.currency import (
						get_company_currency as _get_ccy_case_d_hot,
					)
					from erpnext_extensions.iran_accounting.domain.sabe_integer_valuation import (
						_apply_case_d_after_sabe_align,
					)

					_apply_case_d_after_sabe_align(
						sle, engine=self, ccy=_get_ccy_case_d_hot(company)
					)
					from erpnext_extensions.iran_accounting.domain.stock_entry_sync import (
						reassert_transfer_inward_conservation_sle as _reassert_xfer_hot,
					)

					_reassert_xfer_hot(sle, engine=self)
					persist_processed_sle_if_possible(sle)
			except Exception:
				pass
			return result

		process_sle_with_sabe_integer._iran_sabe_integer_policy = True
		process_sle_with_sabe_integer._iran_pending_pi_align = getattr(
			_live_sabe, "_iran_pending_pi_align", None
		)
		process_sle_with_sabe_integer._iran_pending_pi_post_econ = getattr(
			_live_sabe, "_iran_pending_pi_post_econ", None
		)
		process_sle_with_sabe_integer._iran_original = _live_sabe
		sl.update_entries_after.process_sle = process_sle_with_sabe_integer

	# Incoming healing: allow receipts that reduce an already-negative running qty.
	# Installed independently so a process_sle-only older patch still gets this wrap.
	live_neg = sl.update_entries_after.validate_negative_stock
	if not getattr(live_neg, "_iran_negative_stock_healing", None):
		sl.update_entries_after._iran_original_validate_negative_stock = live_neg
		sl.update_entries_after.validate_negative_stock = make_validate_negative_stock_wrapper(live_neg)

	_patch_serial_and_batch_bundle_negative_healing()
	_patch_serial_and_batch_bundle_two_slice_duplicate()
	_patch_serial_batch_irr_integer_guard(sl)

	# Idempotent install of rate-first RIV wrapper (may run after older process_sle-only patch).
	if not getattr(sl, "_iran_patched_update_rate_on_stock_entry", None):
		live = sl.update_entries_after.update_rate_on_stock_entry
		if getattr(live, "_iran_riv_rate_wrapper", None):
			_orig_update_rate_on_stock_entry = live._iran_original
		else:
			_orig_update_rate_on_stock_entry = live
		sl.update_entries_after._iran_original_update_rate_on_stock_entry = (
			_orig_update_rate_on_stock_entry
		)
		sl.update_entries_after.update_rate_on_stock_entry = make_update_rate_on_stock_entry_wrapper(
			_orig_update_rate_on_stock_entry
		)
		sl._iran_patched_update_rate_on_stock_entry = True

	if not getattr(sl, "_iran_patched_recalculate_amounts", None):
		live_recalc = sl.update_entries_after.recalculate_amounts_in_stock_entry
		if getattr(live_recalc, "_iran_riv_recalculate_wrapper", None):
			_orig_recalculate = live_recalc._iran_original
		else:
			_orig_recalculate = live_recalc
		sl.update_entries_after._iran_original_recalculate_amounts_in_stock_entry = _orig_recalculate
		sl.update_entries_after.recalculate_amounts_in_stock_entry = make_recalculate_amounts_wrapper(
			_orig_recalculate
		)
		sl._iran_patched_recalculate_amounts = True



def _patch_get_batches_from_bundle():
	"""Aggregate duplicate batch quantities in the shared Serial and Batch helper."""
	from erpnext_extensions.iran_accounting.domain.batch_qty_aggregation import (
		patch_get_batches_from_bundle,
	)

	patch_get_batches_from_bundle()


def _patch_transfer_bundle_draft_rate():
	"""Value a transfer's inward bundle from submitted outward bundles only."""
	from erpnext_extensions.stock_extensions.transfer_bundle_draft_rate import apply_patch

	apply_patch()


def _patch_serial_and_batch_bundle_negative_healing():
	"""Inward-only batch healing. Outward BatchNegativeStockError is unchanged."""
	from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
		SerialandBatchBundle,
	)

	from erpnext_extensions.iran_accounting.domain.negative_stock_healing import (
		make_validate_batch_inventory_wrapper,
		make_validate_negative_batch_wrapper,
	)

	live = SerialandBatchBundle.validate_negative_batch
	if not getattr(live, "_iran_negative_stock_healing", None):
		SerialandBatchBundle._iran_original_validate_negative_batch = live
		SerialandBatchBundle.validate_negative_batch = make_validate_negative_batch_wrapper(live)

	live_inv = SerialandBatchBundle.validate_batch_inventory
	if not getattr(live_inv, "_iran_negative_stock_healing", None):
		SerialandBatchBundle._iran_original_validate_batch_inventory = live_inv
		SerialandBatchBundle.validate_batch_inventory = make_validate_batch_inventory_wrapper(live_inv)


def _patch_serial_and_batch_bundle_two_slice_duplicate():
	"""Scoped Physical Two-Slice duplicate-batch exception (v5.6.10). Idempotent."""
	from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
		SerialandBatchBundle,
	)

	from erpnext_extensions.iran_accounting.domain.physical_two_slice_bundle import (
		make_validate_duplicate_wrapper,
	)

	live = SerialandBatchBundle.validate_duplicate_serial_and_batch_no
	if getattr(live, "_iran_physical_two_slice", None):
		return
	SerialandBatchBundle._iran_original_validate_duplicate_serial_and_batch_no = live
	SerialandBatchBundle.validate_duplicate_serial_and_batch_no = make_validate_duplicate_wrapper(
		live
	)


def _patch_serial_batch_irr_integer_guard(sl):
	"""Integerize IRR outgoing DN/SI SABE via Physical Two-Slice, then guard fractions.

	Order (v5.6.10):
	1. Core Moving Average valuation
	2. Physical Two-Slice rewrite for Delivery Note / Sales Invoice outward
	3. Existing fractional SABE guard (TVA exceptions unchanged)

	Rewrite also runs during Repost Item Valuation so Core MA cannot reintroduce
	fractional SABE rates on DN/SI. Historical non-DN/SI RIV still skips the
	hard guard so era data is not reinterpreted mid-campaign.
	"""
	from erpnext_extensions.iran_accounting.domain.currency import is_irr_company

	live = sl.update_entries_after.update_serial_batch_no_valuation
	if getattr(live, "_iran_physical_two_slice_guard", None):
		return

	# Prefer deepest pre-Iran Core method when a prior Iran guard already stored it.
	_orig = getattr(
		sl.update_entries_after,
		"_iran_original_update_serial_batch_no_valuation",
		None,
	)
	if _orig is None:
		_orig = live
		sl.update_entries_after._iran_original_update_serial_batch_no_valuation = _orig

	def update_serial_batch_no_valuation(self, sle, doc, prev_sle=None):
		_orig(self, sle, doc, prev_sle=prev_sle)
		company = getattr(self, "company", None) or (
			sle.get("company") if hasattr(sle, "get") else None
		)
		if not company or not is_irr_company(company):
			return

		from erpnext_extensions.iran_accounting.domain.physical_two_slice_bundle import (
			rewrite_outgoing_bundle_after_core,
		)

		# Fail closed on AllocationError / unexpected errors so DN/SI submit rolls back.
		plan = rewrite_outgoing_bundle_after_core(self, sle, doc)
		rewritten = plan is not None

		through_riv = False
		try:
			through_riv = bool(frappe.flags.get("through_repost_item_valuation"))
		except Exception:
			through_riv = False

		bundle = sle.get("serial_and_batch_bundle") if hasattr(sle, "get") else None
		if not bundle:
			return

		# Live + RIV: after Core (and optional DN/SI two-slice), integerize SABE
		# from Core raw rates so A2 = integerized − ROUND(raw) is measurable.
		# Do NOT call integerize_bundle_sabe alone during RIV — that erased raw
		# rates before A2 could be queued and left SLE/Bin/GL unrepaired.
		#
		# align_sle=False here: warehouse qty_after / ABSORB is not final yet
		# inside update_serial_batch_no_valuation. Final SLE alignment runs at
		# the end of the Iran process_sle wrapper (align_sle=True).
		if not rewritten:
			from erpnext_extensions.iran_accounting.domain.sabe_integer_valuation import (
				apply_integer_sabe_policy_to_sle,
			)

			apply_integer_sabe_policy_to_sle(sle, engine=self, align_sle=False)
			rows = frappe.get_all(
				"Serial and Batch Entry",
				filters={"parent": bundle},
				fields=["qty", "stock_value_difference"],
			)
			tq = sum(flt(r.qty) for r in rows)
			ta = sum(flt(r.stock_value_difference) for r in rows)
			avg = abs(ta / tq) if tq else 0.0
			if doc is not None and hasattr(doc, "update"):
				doc.update({"total_qty": tq, "total_amount": ta, "avg_rate": avg})
			# Fall through to fractional guard — SABE should now be integer.
			# During RIV still return early after integerize so era TVA exceptions
			# are not required mid-campaign (guard would otherwise re-scan).
			if through_riv:
				return
		from frappe import _

		from erpnext_extensions.iran_accounting.domain.currency import (
			amount_is_fractional,
			get_company_currency,
			rate_is_fractional,
		)
		from erpnext_extensions.iran_accounting.domain.stock_entry_prevention import (
			StockEntryPreventionError,
		)
		from erpnext_extensions.iran_accounting.domain.temporary_valuation_adjustment import (
			allows_fractional_sabe,
		)

		# v5.5.45: Temporary Stock Adjustment Bridge may authorize fractional SABE
		# for stamped indivisible-MA / historical batch cases only.
		voucher_no = sle.get("voucher_no") if hasattr(sle, "get") else getattr(sle, "voucher_no", None)

		def _tva_allows() -> bool:
			flags = getattr(frappe.local, "iran_tva_fractional_vouchers", None) or set()
			if voucher_no and voucher_no in flags:
				return True
			active = getattr(frappe.local, "iran_tva_active_stock_entry", None)
			if active is not None and allows_fractional_sabe(active):
				return True
			if voucher_no and allows_fractional_sabe(voucher_no):
				return True
			# Late classify: validate may hit this guard before before_submit stamps.
			if voucher_no and frappe.db.exists("Stock Entry", voucher_no):
				try:
					from erpnext_extensions.iran_accounting.domain.temporary_valuation_adjustment import (
						mark_fractional_allowed,
						pending_adjustments,
						prepare_before_submit_bridge,
					)

					se = frappe.get_doc("Stock Entry", voucher_no)
					prepare_before_submit_bridge(se)
					if pending_adjustments(se) and allows_fractional_sabe(se):
						mark_fractional_allowed(se)
						return True
				except Exception:
					pass
			return False

		if _tva_allows():
			return

		ccy = get_company_currency(company)
		rows = frappe.get_all(
			"Serial and Batch Entry",
			filters={"parent": bundle},
			fields=["name", "batch_no", "incoming_rate", "stock_value_difference"],
		)
		for row in rows:
			if rate_is_fractional(row.incoming_rate, ccy) or amount_is_fractional(
				row.stock_value_difference, ccy
			):
				# Re-check after row scan in case flags were stamped concurrently.
				if _tva_allows():
					return
				# Last resort: resolve voucher from bundle / SLE fields and reclassify.
				resolved = voucher_no
				if not resolved and hasattr(sle, "get"):
					resolved = sle.get("voucher_no") or sle.get("voucher_detail_no")
				if not resolved:
					resolved = frappe.db.get_value(
						"Serial and Batch Bundle", bundle, "voucher_no"
					)
				if resolved and frappe.db.exists("Stock Entry", resolved):
					try:
						from erpnext_extensions.iran_accounting.domain.temporary_valuation_adjustment import (
							mark_fractional_allowed,
							pending_adjustments,
							prepare_before_submit_bridge,
						)

						se = frappe.get_doc("Stock Entry", resolved)
						prepare_before_submit_bridge(se)
						if pending_adjustments(se):
							mark_fractional_allowed(se)
							return
					except Exception:
						pass
				frappe.throw(
					_(
						"Serial and Batch Entry {0} (batch {1}) has a fractional IRR rate "
						"({2}) or amount ({3}). New documents must not persist fractional "
						"batch valuation. Indivisible Moving Average remainders require an "
						"approved accounting treatment before submit."
					).format(
						row.name,
						row.batch_no,
						row.incoming_rate,
						row.stock_value_difference,
					),
					exc=StockEntryPreventionError,
					title=_("Integer IRR Batch Valuation"),
				)

	update_serial_batch_no_valuation._iran_sabe_irr_integer_guard = True
	update_serial_batch_no_valuation._iran_physical_two_slice_guard = True
	sl.update_entries_after.update_serial_batch_no_valuation = update_serial_batch_no_valuation
	sl.update_entries_after._iran_sabe_irr_integer_guard = True
	sl.update_entries_after._iran_physical_two_slice_guard = True
	if not getattr(
		sl.update_entries_after, "_iran_original_update_serial_batch_no_valuation", None
	):
		sl.update_entries_after._iran_original_update_serial_batch_no_valuation = _orig


def _patch_stock_ledger_report():
	import erpnext.stock.report.stock_ledger.stock_ledger as sl_report

	from erpnext_extensions.iran_accounting.reports import sanitize_stock_ledger_report

	if getattr(sl_report, "_iran_patched_execute", None):
		return
	sl_report._iran_original_execute = sl_report.execute

	def execute(filters):
		columns, data = sl_report._iran_original_execute(filters)
		filters = frappe._dict(filters)
		return sanitize_stock_ledger_report(columns, data, filters.get("company"), filters)

	sl_report.execute = execute
	sl_report._iran_patched_execute = True


def _patch_accounting_ledger_preview():
	# Applied inside _patch_stock_controller on stock_controller module
	pass


def _patch_standalone_return_foc_valuation():
	"""Sales-return valuation hierarchy (opening stock; never selling rate).

	After Core ``set_incoming_rate`` / ``get_rate_for_return``, re-resolve
	standalone (and still-unvalued linked) return rows via
	``standalone_return_valuation``:

	1. original ``return_against`` rate
	2. valid batch / stock ledger rate
	3. earliest Opening Stock valuation
	4. allow_zero / validation error

	Core's silent fallback to ``item.rate`` is stripped for inventory cost.
	"""
	from erpnext.controllers.selling_controller import SellingController
	from erpnext.controllers import sales_and_purchase_return as spr
	from erpnext_extensions.iran_accounting.domain.standalone_return_valuation import (
		apply_sales_return_valuation_hierarchy,
		resolve_sales_return_incoming_rate,
	)

	# Rebind even if an older 5.7.22 patch wrapper is present.
	_orig_set = getattr(
		SellingController.set_incoming_rate, "_iran_original", SellingController.set_incoming_rate
	)
	if not getattr(_orig_set, "_iran_raw_set_incoming_rate", False):
		_orig_set._iran_raw_set_incoming_rate = True

	def set_incoming_rate(self):
		_orig_set(self)
		# Throw only on submit so draft editing can still resolve rates.
		throw = getattr(self, "_action", None) == "submit"
		apply_sales_return_valuation_hierarchy(self, throw_on_missing=throw)

	set_incoming_rate._iran_standalone_foc_vr = True
	set_incoming_rate._iran_opening_stock_vr = True
	set_incoming_rate._iran_original = _orig_set
	SellingController.set_incoming_rate = set_incoming_rate

	_orig_rate = getattr(spr.get_rate_for_return, "_iran_original", spr.get_rate_for_return)

	def get_rate_for_return(
		voucher_type,
		voucher_no,
		item_code,
		return_against=None,
		item_row=None,
		voucher_detail_no=None,
		sle=None,
	):
		if voucher_type not in ("Sales Invoice", "Delivery Note", "POS Invoice"):
			return _orig_rate(
				voucher_type,
				voucher_no,
				item_code,
				return_against=return_against,
				item_row=item_row,
				voucher_detail_no=voucher_detail_no,
				sle=sle,
			)

		if not return_against:
			return_against = frappe.get_cached_value(voucher_type, voucher_no, "return_against")

		core_rate = flt(
			_orig_rate(
				voucher_type,
				voucher_no,
				item_code,
				return_against=return_against,
				item_row=item_row,
				voucher_detail_no=voucher_detail_no,
				sle=sle,
			)
		)

		# Linked return with a usable original rate → Priority 1.
		if return_against and core_rate:
			return core_rate

		allow_zero = 0
		warehouse = None
		batch_no = None
		serial_and_batch_bundle = None
		qty = None
		company = None
		sales_rate = None
		if item_row:
			allow_zero = cint(item_row.get("allow_zero_valuation_rate"))
			warehouse = item_row.get("warehouse")
			batch_no = item_row.get("batch_no")
			serial_and_batch_bundle = item_row.get("serial_and_batch_bundle")
			qty = item_row.get("stock_qty") or item_row.get("qty")
			sales_rate = item_row.get("rate")
		elif voucher_detail_no:
			row = frappe.db.get_value(
				f"{voucher_type} Item",
				voucher_detail_no,
				[
					"allow_zero_valuation_rate",
					"warehouse",
					"batch_no",
					"serial_and_batch_bundle",
					"stock_qty",
					"qty",
					"rate",
				],
				as_dict=1,
			)
			if row:
				allow_zero = cint(row.allow_zero_valuation_rate)
				warehouse = row.warehouse
				batch_no = row.batch_no
				serial_and_batch_bundle = row.serial_and_batch_bundle
				qty = row.stock_qty or row.qty
				sales_rate = row.rate
		if sle:
			warehouse = warehouse or sle.get("warehouse")
			company = sle.get("company")
			qty = qty if qty is not None else sle.get("actual_qty")
			batch_no = batch_no or sle.get("batch_no")
			serial_and_batch_bundle = serial_and_batch_bundle or sle.get("serial_and_batch_bundle")

		company = company or frappe.get_cached_value(voucher_type, voucher_no, "company")
		posting_date = None
		posting_time = None
		if sle:
			posting_date = sle.get("posting_date")
			posting_time = sle.get("posting_time")
		else:
			posting_date, posting_time = frappe.db.get_value(
				voucher_type, voucher_no, ["posting_date", "posting_time"]
			) or (None, None)

		# If Core only echoed the selling rate, treat it as missing stock cost.
		original_rate = core_rate
		if not return_against and sales_rate is not None and flt(core_rate) == flt(sales_rate):
			original_rate = 0.0

		return resolve_sales_return_incoming_rate(
			item_code=item_code,
			warehouse=warehouse,
			company=company,
			posting_date=posting_date,
			posting_time=posting_time,
			qty=qty,
			batch_no=batch_no,
			serial_and_batch_bundle=serial_and_batch_bundle,
			voucher_type=voucher_type,
			voucher_no=voucher_no,
			voucher_detail_no=voucher_detail_no,
			return_against=return_against,
			original_rate=original_rate if return_against else None,
			allow_zero_valuation_rate=allow_zero,
			throw_on_missing=False,
		)

	get_rate_for_return._iran_standalone_foc_vr = True
	get_rate_for_return._iran_opening_stock_vr = True
	get_rate_for_return._iran_original = _orig_rate
	spr.get_rate_for_return = get_rate_for_return
