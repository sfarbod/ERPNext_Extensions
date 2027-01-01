# Copyright (c) 2026, ERPNext Extensions contributors
"""v5.9.7 — ERPNext 16.64.2-only compatibility and fail-closed guards."""

from __future__ import annotations

import inspect
import unittest
from unittest import mock

import erpnext
import frappe
import hrms

from erpnext_extensions import __version__
from erpnext_extensions.iran_accounting.domain.riv_rate_guard import (
	SUPPORTED_ERPNEXT_VERSION,
	SUPPORTED_FRAPPE_VERSION,
	SUPPORTED_HRMS_VERSION,
	_SUPPORTED_ERPNEXT_VERSIONS,
	_SUPPORTED_FRAPPE_VERSIONS,
	_SUPPORTED_HRMS_VERSIONS,
	assert_erpnext_riv_rate_patch_supported,
	assert_supported_runtime_versions,
	source_sha256,
)
from erpnext_extensions.iran_accounting.domain.uvr_regional_guard import (
	assert_erpnext_uvr_regional_patch_supported,
)
from erpnext_extensions.iran_accounting.integration.monkey_patches import (
	assert_make_entry_patch_supported,
)
from erpnext_extensions.stock_extensions.job_card_component_return.patch import (
	_DRAFT_RETURN_SHA256,
	_LEGACY_SHA256,
	bypass_enabled,
)


_GUARDED_16_64 = {
	"update_rate_on_stock_entry": "26fc34437cf03df8d4d224966e0ac2b26987022b8a3038461d00c9ce392baabd",
	"recalculate_amounts_in_stock_entry": "94a9334aa95c733351a31d3366b3f5fbe17e0509369655165eb88f28e6b38bb2",
	"update_valuation_rate": "d7f82c31e181a4bf62068a8ac76e1f8f6715acce4b3ab15c8a6f878c8f4ff88a",
	"update_regional_item_valuation_rate": "0148e05ecb21260fd810be4fd884e83947cc1df9899ced741c6b979acac065e4",
	"make_entry": "60cc26d9e2b3905c368fdbc438ae420f4767a0442251ab7efa8e5a92714e078b",
	"make_reverse_gl_entries": "73502100f3b3cfa54a06027009fc9345ddba21d90784e0e5d7ee433fe561068e",
	"set_row_values_from_ledger": "119522b367c4a061d6e932336c7ca58e3da862696b683a28b31f0e401c24aa87",
	"recalculate_difference_amount_from_ledger": "ec4ed61f278861b8e0976c12d96b4802cb10595b4549ab75ad9d791b603b0c02",
	"validate_work_order_status_for_return": _DRAFT_RETURN_SHA256,
	"get_transfer_rates": "3575611ed400ccdd73ac19bd23e0d1da90ef2d08ade646e47b79b2e19187c0d1",
}

_REJECTED_ERPNEXT = (
	"16.60.0",
	"16.64.0",
	"16.64.1",
	"16.65.0",
	"16.65.1",
	"16.65.2",
	"0.0.0",
	"not-a-version",
)


class TestErpnext16642CompatV596(unittest.TestCase):
	def test_version(self):
		self.assertEqual(__version__, "5.9.7")

	def test_exact_version_policy(self):
		self.assertEqual(SUPPORTED_ERPNEXT_VERSION, "16.64.2")
		self.assertEqual(SUPPORTED_FRAPPE_VERSION, "16.69.1")
		self.assertEqual(SUPPORTED_HRMS_VERSION, "16.62.0")
		self.assertEqual(_SUPPORTED_ERPNEXT_VERSIONS, frozenset({"16.64.2"}))
		self.assertEqual(_SUPPORTED_FRAPPE_VERSIONS, frozenset({"16.69.1"}))
		self.assertEqual(_SUPPORTED_HRMS_VERSIONS, frozenset({"16.62.0"}))
		self.assertNotIn("16.60.0", _SUPPORTED_ERPNEXT_VERSIONS)
		self.assertNotIn("16.64.0", _SUPPORTED_ERPNEXT_VERSIONS)
		self.assertNotIn("16.64.1", _SUPPORTED_ERPNEXT_VERSIONS)
		self.assertNotIn("16.65.0", _SUPPORTED_ERPNEXT_VERSIONS)
		self.assertNotIn("16.68.0", _SUPPORTED_FRAPPE_VERSIONS)
		self.assertNotIn("16.69.0", _SUPPORTED_FRAPPE_VERSIONS)
		self.assertNotIn("16.60.3", _SUPPORTED_HRMS_VERSIONS)
		self.assertNotIn("16.60", _SUPPORTED_ERPNEXT_VERSIONS)
		self.assertNotIn("16.64", _SUPPORTED_ERPNEXT_VERSIONS)

	def test_live_runtime_is_the_verified_stack(self):
		self.assertEqual(erpnext.__version__, "16.64.2")
		self.assertEqual(frappe.__version__, "16.69.1")
		self.assertEqual(hrms.__version__, "16.62.0")
		assert_supported_runtime_versions("compat test")
		assert_erpnext_riv_rate_patch_supported()
		assert_erpnext_uvr_regional_patch_supported()

	def test_unsupported_erpnext_versions_are_rejected_by_runtime_guards(self):
		for erp_ver in _REJECTED_ERPNEXT:
			with self.subTest(erpnext=erp_ver):
				with mock.patch.object(erpnext, "__version__", erp_ver), mock.patch.object(
					frappe, "__version__", "16.69.1"
				):
					with self.assertRaises(RuntimeError) as ctx:
						assert_supported_runtime_versions("compat test")
					self.assertIn(erp_ver, str(ctx.exception))
					with self.assertRaises(RuntimeError):
						assert_erpnext_riv_rate_patch_supported()
					with self.assertRaises(RuntimeError):
						assert_erpnext_uvr_regional_patch_supported()
					with self.assertRaises(RuntimeError):
						assert_make_entry_patch_supported(mock.Mock())

	def test_unsupported_frappe_and_hrms_are_rejected_by_runtime_guards(self):
		with mock.patch.object(erpnext, "__version__", "16.64.2"), mock.patch.object(
			frappe, "__version__", "16.68.0"
		):
			with self.assertRaises(RuntimeError) as ctx:
				assert_supported_runtime_versions("compat test")
			self.assertIn("16.68.0", str(ctx.exception))
			with self.assertRaises(RuntimeError):
				assert_erpnext_riv_rate_patch_supported()
			with self.assertRaises(RuntimeError):
				assert_erpnext_uvr_regional_patch_supported()
		with mock.patch.object(hrms, "__version__", "16.60.0"):
			with self.assertRaises(RuntimeError) as ctx:
				assert_supported_runtime_versions("compat test")
			self.assertIn("16.60.0", str(ctx.exception))

	def test_bootstrap_rejects_unsupported_runtime_before_patches(self):
		from erpnext_extensions.iran_accounting.integration.monkey_patches import (
			apply_monkey_patches,
		)

		with mock.patch.object(erpnext, "__version__", "16.60.0"):
			with self.assertRaises(RuntimeError) as ctx:
				apply_monkey_patches()
			self.assertIn("16.60.0", str(ctx.exception))
		with mock.patch.object(erpnext, "__version__", "16.64.1"):
			with self.assertRaises(RuntimeError) as ctx:
				apply_monkey_patches()
			self.assertIn("16.64.1", str(ctx.exception))
		with mock.patch.object(frappe, "__version__", "16.69.0"):
			with self.assertRaises(RuntimeError) as ctx:
				apply_monkey_patches()
			self.assertIn("16.69.0", str(ctx.exception))

	def test_mismatched_riv_fingerprint_is_rejected(self):
		with mock.patch(
			"erpnext_extensions.iran_accounting.domain.riv_rate_guard._FN_FINGERPRINTS",
			{
				"update_rate_on_stock_entry": {
					"signature": "(self, sle, outgoing_rate)",
					"source_sha256": "0" * 64,
					"must_contain": ("basic_rate",),
				},
				"recalculate_amounts_in_stock_entry": {
					"signature": "(self, voucher_no, voucher_detail_no)",
					"source_sha256": "94a9334aa95c733351a31d3366b3f5fbe17e0509369655165eb88f28e6b38bb2",
					"must_contain": ("reset_outgoing_rate=False", "calculate_rate_and_amount"),
				},
			},
		):
			with self.assertRaises(RuntimeError) as ctx:
				assert_erpnext_riv_rate_patch_supported()
			self.assertIn("fingerprint mismatch", str(ctx.exception).lower())

	def test_live_16_64_guarded_fingerprints(self):
		self.assertEqual(erpnext.__version__, "16.64.2")

		from erpnext.accounts import general_ledger as gl
		from erpnext.controllers import buying_controller as bc
		from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
			SerialandBatchBundle,
		)
		from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry
		from erpnext.stock.doctype.stock_reconciliation.stock_reconciliation import (
			StockReconciliation,
		)
		from erpnext.stock.stock_ledger import update_entries_after
		from erpnext_extensions.iran_accounting.integration.bootstrap import apply

		apply()
		live = {
			"update_rate_on_stock_entry": getattr(
				update_entries_after,
				"_iran_original_update_rate_on_stock_entry",
				update_entries_after.update_rate_on_stock_entry,
			),
			"recalculate_amounts_in_stock_entry": getattr(
				update_entries_after,
				"_iran_original_recalculate_amounts_in_stock_entry",
				update_entries_after.recalculate_amounts_in_stock_entry,
			),
			"update_valuation_rate": getattr(
				bc.BuyingController,
				"_iran_original_update_valuation_rate",
				bc.BuyingController.update_valuation_rate,
			),
			"update_regional_item_valuation_rate": getattr(
				bc, "_iran_original_regional_valuation_rate", bc.update_regional_item_valuation_rate
			),
			"make_entry": getattr(gl, "_iran_original_make_entry", None) or gl.make_entry,
			"make_reverse_gl_entries": gl.make_reverse_gl_entries,
			"set_row_values_from_ledger": getattr(
				StockReconciliation,
				"_iran_original_set_row_values_from_ledger",
				StockReconciliation.set_row_values_from_ledger,
			),
			"recalculate_difference_amount_from_ledger": getattr(
				StockReconciliation,
				"_iran_original_recalculate_difference_amount_from_ledger",
				StockReconciliation.recalculate_difference_amount_from_ledger,
			),
			"validate_work_order_status_for_return": (
				getattr(StockEntry, "_ee_jc_component_return_original", None)
				or StockEntry.validate_work_order_status_for_return
			),
			"get_transfer_rates": SerialandBatchBundle.get_transfer_rates,
		}
		for name, expected in _GUARDED_16_64.items():
			self.assertEqual(source_sha256(live[name]), expected, name)

		sig = inspect.signature(live["make_entry"])
		self.assertIn("from_reversal", sig.parameters)
		self.assertEqual(sig.parameters["from_reversal"].kind, inspect.Parameter.KEYWORD_ONLY)
		assert_make_entry_patch_supported(live["make_entry"])

	def test_live_wrappers_install_or_skip_as_intended(self):
		from erpnext.accounts import general_ledger as gl
		from erpnext.controllers import buying_controller as bc
		from erpnext.manufacturing.doctype.work_order.work_order import WorkOrder
		from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
			SerialandBatchBundle,
		)
		from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry
		from erpnext.stock.stock_ledger import update_entries_after
		from erpnext_extensions.iran_accounting.domain.transfer_additional_cost import (
			core_has_native_additional_cost_split,
		)
		from erpnext_extensions.iran_accounting.integration.bootstrap import apply
		from erpnext_extensions.stock_extensions.erpnext_compat_v1660 import process_loss_qty as plq
		from erpnext_extensions.stock_extensions.erpnext_compat_v1660 import zero_hour_rate as zhr
		from erpnext_extensions.stock_extensions.transfer_bundle_draft_rate import (
			MARKER,
			apply_patch as apply_transfer_bundle_patch,
			core_handles_drafts,
		)

		import erpnext.manufacturing.doctype.bom.bom as bom_mod

		apply()
		self.assertTrue(getattr(gl.make_entry, "_iran_make_entry_from_reversal", False))
		self.assertTrue(
			getattr(update_entries_after.update_rate_on_stock_entry, "_iran_riv_rate_wrapper", False)
		)
		self.assertTrue(getattr(bc, "_iran_patched_regional_valuation_rate", False))
		self.assertTrue(callable(getattr(bc, "update_regional_item_valuation_rate", None)))
		self.assertFalse(bypass_enabled())
		self.assertTrue(getattr(StockEntry, "_ee_jc_component_return_core_allows_draft", False))
		self.assertFalse(getattr(WorkOrder, zhr._ATTR_FLAG_WO, False))
		self.assertFalse(getattr(bom_mod, zhr._ATTR_FLAG_AAC, False))
		self.assertTrue(getattr(WorkOrder, zhr._ATTR_SKIP_WO, False))
		self.assertTrue(getattr(bom_mod, plq._ATTR_SKIP_CW, False))
		self.assertTrue(getattr(bom_mod, plq._ATTR_SKIP_GQ, False))
		self.assertFalse(getattr(bom_mod, plq._ATTR_FLAG_CW, False))
		self.assertFalse(getattr(bom_mod, plq._ATTR_FLAG_GQ, False))
		self.assertFalse(apply_transfer_bundle_patch())
		self.assertFalse(getattr(SerialandBatchBundle.get_transfer_rates, MARKER, False))
		self.assertTrue(core_handles_drafts(SerialandBatchBundle.get_transfer_rates))
		self.assertTrue(core_has_native_additional_cost_split())
		self.assertTrue(callable(getattr(StockEntry, "get_additional_cost_split", None)))

	def test_16_64_2_stock_entry_restores_work_order_reservation(self):
		self.assertEqual(erpnext.__version__, "16.64.2")

		from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry

		src = inspect.getsource(StockEntry.on_submit)
		self.assertIn("self.restore_work_order_reservation()", src)
		self.assertLess(
			src.index("self.make_stock_reserve_for_wip_and_fg()"),
			src.index("self.restore_work_order_reservation()"),
		)
		self.assertLess(
			src.index("self.restore_work_order_reservation()"),
			src.index("self.make_gl_entries()"),
		)
		self.assertFalse(getattr(StockEntry.on_submit, "_iran_stock_entry_gl_wrapper", False))

	def test_job_card_16_60_digest_is_not_the_16_64_digest(self):
		self.assertNotEqual(_LEGACY_SHA256, _DRAFT_RETURN_SHA256)

	def test_additional_cost_uses_native_core_split(self):
		from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry
		from erpnext_extensions.iran_accounting.domain import transfer_additional_cost as tac
		from erpnext_extensions.iran_accounting.domain.transfer_additional_cost import (
			core_has_native_additional_cost_split,
			split_by_weights,
		)
		from erpnext_extensions.iran_accounting.integration.bootstrap import apply

		apply()
		self.assertFalse(hasattr(tac, "legacy_additional_cost_split"))
		self.assertTrue(callable(getattr(StockEntry, "get_additional_cost_split", None)))
		self.assertEqual([int(v) for v in split_by_weights(200, [1 / 3, 1 / 3, 1 / 3], 0)], [67, 66, 67])
		self.assertTrue(core_has_native_additional_cost_split())
		self.assertEqual(erpnext.__version__, "16.64.2")
