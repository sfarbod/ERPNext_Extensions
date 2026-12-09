# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Regression: ERPNext #70027 — process loss out of operating-cost qty (16.60 / 16.62).

Behavioral reference: upstream ``test_semi_fg_entry_leaves_process_loss_out_of_operating_cost_qty``.

Run::

    bench --site <site> run-tests --module \\
      erpnext_extensions.stock_extensions.erpnext_compat_v1660.tests.test_process_loss_qty_v5812
"""

from __future__ import annotations

import types
import unittest
from unittest import mock

import frappe
from frappe.utils import flt

from erpnext_extensions.stock_extensions.erpnext_compat_v1660 import process_loss_qty as plq
from erpnext_extensions.stock_extensions.erpnext_compat_v1660.process_loss_qty import (
	_get_operation_cost_and_qty,
	add_operating_cost_component_wise,
	apply_patch,
	core_component_wise_uses_get_qty,
	core_get_qty_handles_job_card_process_loss,
	get_component_operating_cost,
	good_qty_for_operating_cost,
)


class TestGoodQtyHelperV5812(unittest.TestCase):
	def test_without_job_card_keeps_fg_qty(self):
		se = frappe._dict(fg_completed_qty=10, process_loss_qty=2, job_card=None)
		self.assertEqual(good_qty_for_operating_cost(se), 10)

	def test_with_job_card_excludes_process_loss(self):
		se = frappe._dict(fg_completed_qty=3, process_loss_qty=1, job_card="JC-1")
		self.assertEqual(good_qty_for_operating_cost(se), 2)

	def test_job_card_without_process_loss(self):
		se = frappe._dict(fg_completed_qty=5, process_loss_qty=0, job_card="JC-1")
		self.assertEqual(good_qty_for_operating_cost(se), 5)


class TestGetOperationCostAndQtyV5812(unittest.TestCase):
	def test_job_card_caps_qty_at_good_units(self):
		se = frappe._dict(
			fg_completed_qty=3,
			process_loss_qty=1,
			job_card="JC-1",
			bom_no="BOM-1",
			precision=lambda *_: 3,
		)
		wo = frappe._dict(name="WO-1", qty=6)
		op = frappe._dict(
			name="OP-1",
			completed_qty=2,
			actual_operating_cost=600,
			planned_operating_cost=600,
		)
		with mock.patch(
			"erpnext.stock.doctype.stock_entry.stock_entry.get_consumed_operating_cost",
			return_value=[],
		):
			amount, qty = _get_operation_cost_and_qty(se, wo, op)

		self.assertEqual(qty, 2)
		self.assertEqual(flt(amount), 600.0)

	def test_classic_work_order_keeps_fg_qty(self):
		se = frappe._dict(
			fg_completed_qty=3,
			process_loss_qty=1,
			job_card=None,
			bom_no="BOM-1",
			precision=lambda *_: 3,
		)
		wo = frappe._dict(name="WO-1", qty=6)
		op = frappe._dict(
			name="OP-1",
			completed_qty=3,
			actual_operating_cost=900,
			planned_operating_cost=900,
		)
		with mock.patch(
			"erpnext.stock.doctype.stock_entry.stock_entry.get_consumed_operating_cost",
			return_value=[],
		):
			amount, qty = _get_operation_cost_and_qty(se, wo, op)

		self.assertEqual(qty, 3)
		self.assertEqual(flt(amount), 900.0)

	def test_overconsumed_remaining_returns_zero(self):
		se = frappe._dict(
			fg_completed_qty=1,
			process_loss_qty=0,
			job_card="JC-2",
			bom_no="BOM-1",
			precision=lambda *_: 3,
		)
		wo = frappe._dict(name="WO-1", qty=6)
		op = frappe._dict(
			name="OP-1",
			completed_qty=2,
			actual_operating_cost=100,
			planned_operating_cost=100,
		)
		with mock.patch(
			"erpnext.stock.doctype.stock_entry.stock_entry.get_consumed_operating_cost",
			return_value=[frappe._dict(consumed_cost=50, consumed_qty=3)],
		):
			amount, qty = _get_operation_cost_and_qty(se, wo, op)

		self.assertEqual((amount, qty), (0, 0))


class TestLocalComponentOperatingCostV5815(unittest.TestCase):
	def test_proportional_remaining_cost(self):
		wc = frappe._dict(operating_component="Labour", operating_cost=300)
		row = frappe._dict(
			actual_operating_cost=600,
			actual_operation_time=60,
			precision=lambda *_: 2,
		)
		cost = get_component_operating_cost(wc, row, {"consumed_cost": 100}, total_component_rate=600)
		# 600 * 300/600 - 100 = 200
		self.assertEqual(flt(cost), 200.0)

	def test_fallback_when_no_actual_cost(self):
		wc = frappe._dict(operating_component="Labour", operating_cost=120)
		row = frappe._dict(
			actual_operating_cost=0,
			actual_operation_time=60,
			precision=lambda *_: 2,
		)
		cost = get_component_operating_cost(wc, row, {}, total_component_rate=0)
		self.assertEqual(flt(cost), 120.0)


class TestComponentWiseGoodQtyV5812(unittest.TestCase):
	def _stock_entry(self, fg=3, loss=1, job_card="JC-1"):
		se = frappe._dict(
			fg_completed_qty=fg,
			process_loss_qty=loss,
			job_card=job_card,
			bom_no="BOM-1",
			company="_Test Company",
			additional_costs=[],
			precision=lambda *_: 3,
		)
		se.append = lambda child, row: se.additional_costs.append(frappe._dict(row))
		return se

	def test_two_partial_entries_use_good_qty_only(self):
		"""Upstream scenario: each card 2 good + 1 loss → operating cost qty 2."""
		se = self._stock_entry(fg=3, loss=1, job_card="JC-A")
		op = frappe._dict(
			name="OP-1",
			operation="Cut",
			workstation="WS-1",
			completed_qty=2,
			actual_operation_time=60,
			actual_operating_cost=600,
			precision=lambda *_: 2,
		)
		wo = frappe._dict(name="WO-1", operations=[op])
		wc = [frappe._dict(operating_component="Labour", operating_cost=600)]

		with mock.patch(
			"frappe.get_all", return_value=wc
		), mock.patch(
			"erpnext.stock.doctype.stock_entry.stock_entry.get_consumed_operating_cost",
			return_value=[],
		), mock.patch(
			"erpnext.manufacturing.doctype.bom.bom.get_component_account",
			return_value="Expense - X",
		), mock.patch(
			"frappe.get_precision", return_value=2
		), mock.patch(
			"frappe._", side_effect=lambda s, *a, **k: s.format(*a) if a else s
		):
			# Relies on local get_component_operating_cost adapter (Core helper gone on 16.62).
			added = add_operating_cost_component_wise(se, wo, "Expense - X", job_card=frappe._dict(operation_id="OP-1"))

		self.assertTrue(added)
		self.assertEqual(len(se.additional_costs), 1)
		self.assertEqual(flt(se.additional_costs[0].qty), 2)
		self.assertEqual(flt(se.additional_costs[0].amount), 600.0)

	def test_uses_local_adapter_when_core_helper_missing(self):
		"""16.62 regression: Core removed get_component_operating_cost — local adapter must work."""
		se = self._stock_entry(fg=3, loss=1, job_card="JC-A")
		op = frappe._dict(
			name="OP-1",
			operation="Cut",
			workstation="WS-1",
			completed_qty=2,
			actual_operation_time=60,
			actual_operating_cost=600,
			precision=lambda *_: 2,
		)
		wo = frappe._dict(name="WO-1", operations=[op])
		wc = [frappe._dict(operating_component="Labour", operating_cost=600)]

		import erpnext.manufacturing.doctype.bom.bom as bom_mod

		had_helper = hasattr(bom_mod, "get_component_operating_cost")
		helper = getattr(bom_mod, "get_component_operating_cost", None)
		if had_helper:
			delattr(bom_mod, "get_component_operating_cost")

		try:
			with mock.patch(
				"frappe.get_all", return_value=wc
			), mock.patch(
				"erpnext.stock.doctype.stock_entry.stock_entry.get_consumed_operating_cost",
				return_value=[],
			), mock.patch(
				"erpnext.manufacturing.doctype.bom.bom.get_component_account",
				return_value="Expense - X",
			), mock.patch(
				"frappe.get_precision", return_value=2
			), mock.patch(
				"frappe._", side_effect=lambda s, *a, **k: s.format(*a) if a else s
			):
				added = add_operating_cost_component_wise(
					se, wo, "Expense - X", job_card=frappe._dict(operation_id="OP-1")
				)
		finally:
			if had_helper and helper is not None:
				bom_mod.get_component_operating_cost = helper

		self.assertTrue(added)
		self.assertEqual(flt(se.additional_costs[0].qty), 2)
		self.assertEqual(flt(se.additional_costs[0].amount), 600.0)

	def test_second_entry_after_first_good_qty_consumption(self):
		se = self._stock_entry(fg=3, loss=1, job_card="JC-B")
		op = frappe._dict(
			name="OP-1",
			operation="Cut",
			workstation="WS-1",
			completed_qty=4,  # both cards completed
			actual_operation_time=120,
			actual_operating_cost=1200,
			precision=lambda *_: 2,
		)
		wo = frappe._dict(name="WO-1", operations=[op])
		wc = [frappe._dict(operating_component="Labour", operating_cost=600)]

		with mock.patch(
			"frappe.get_all", return_value=wc
		), mock.patch(
			"erpnext.stock.doctype.stock_entry.stock_entry.get_consumed_operating_cost",
			return_value=[
				frappe._dict(operating_component="Labour", consumed_cost=600, consumed_qty=2)
			],
		), mock.patch(
			"erpnext.manufacturing.doctype.bom.bom.get_component_account",
			return_value="Expense - X",
		), mock.patch(
			"frappe.get_precision", return_value=2
		), mock.patch(
			"frappe._", side_effect=lambda s, *a, **k: s.format(*a) if a else s
		):
			# Local adapter: 1200 * 600/600 - 600 consumed = 600 remaining
			added = add_operating_cost_component_wise(se, wo, "Expense - X", job_card=frappe._dict(operation_id="OP-1"))

		self.assertTrue(added)
		self.assertEqual(flt(se.additional_costs[0].qty), 2)
		# remaining_qty=2, remaining cost 600 → full 600 on 2 good units
		self.assertEqual(flt(se.additional_costs[0].amount), 600.0)

	def test_overconsumed_history_skips_negative_qty(self):
		se = self._stock_entry(fg=1, loss=0, job_card="JC-C")
		op = frappe._dict(
			name="OP-1",
			operation="Cut",
			workstation="WS-1",
			completed_qty=2,
			actual_operation_time=60,
			actual_operating_cost=100,
			precision=lambda *_: 2,
		)
		wo = frappe._dict(name="WO-1", operations=[op])
		wc = [frappe._dict(operating_component="Labour", operating_cost=100)]

		with mock.patch(
			"frappe.get_all", return_value=wc
		), mock.patch(
			"erpnext.stock.doctype.stock_entry.stock_entry.get_consumed_operating_cost",
			return_value=[
				frappe._dict(operating_component="Labour", consumed_cost=100, consumed_qty=3)
			],
		):
			added = add_operating_cost_component_wise(se, wo, "Expense - X", job_card=frappe._dict(operation_id="OP-1"))

		self.assertFalse(added)
		self.assertEqual(se.additional_costs, [])


class TestCapabilityDetectionV5815(unittest.TestCase):
	def test_detects_1662_style_component_wise(self):
		def modern_cw(*_a, **_k):
			"""uses _get_operation_cost_and_qty and _split_by_component_rate"""
			return False

		bom = types.SimpleNamespace(add_operating_cost_component_wise=modern_cw)
		self.assertTrue(core_component_wise_uses_get_qty(bom))

	def test_detects_1660_style_component_wise(self):
		def legacy_cw(*_a, **_k):
			"""uses get_component_operating_cost and fg_completed_qty inline"""
			return False

		bom = types.SimpleNamespace(add_operating_cost_component_wise=legacy_cw)
		self.assertFalse(core_component_wise_uses_get_qty(bom))

	def test_detects_process_loss_in_get_qty(self):
		def modern_gq(stock_entry, work_order, operation):
			if stock_entry.job_card:
				qty = stock_entry.fg_completed_qty - stock_entry.process_loss_qty
			return 0, 0

		bom = types.SimpleNamespace(_get_operation_cost_and_qty=modern_gq)
		self.assertTrue(core_get_qty_handles_job_card_process_loss(bom))

	def test_detects_missing_process_loss_in_get_qty(self):
		def legacy_gq(stock_entry, work_order, operation):
			qty = stock_entry.fg_completed_qty
			return qty, qty

		bom = types.SimpleNamespace(_get_operation_cost_and_qty=legacy_gq)
		self.assertFalse(core_get_qty_handles_job_card_process_loss(bom))


class TestApplyPatchLegacyPathV5815(unittest.TestCase):
	def test_apply_patch_installs_wrappers_when_core_is_1660_style(self):
		"""Simulated 16.60: install both wrappers and ensure helper is present."""
		import erpnext.manufacturing.doctype.bom.bom as bom_mod

		core_cw = bom_mod.add_operating_cost_component_wise
		core_gq = bom_mod._get_operation_cost_and_qty
		# Clear prior skip/patch markers from live 16.62 apply_patch runs.
		for attr in (
			plq._ATTR_FLAG_CW,
			plq._ATTR_ORIG_CW,
			plq._ATTR_SKIP_CW,
			plq._ATTR_FLAG_GQ,
			plq._ATTR_ORIG_GQ,
			plq._ATTR_SKIP_GQ,
		):
			if hasattr(bom_mod, attr):
				delattr(bom_mod, attr)

		with mock.patch.object(plq, "core_component_wise_uses_get_qty", return_value=False), mock.patch.object(
			plq, "core_get_qty_handles_job_card_process_loss", return_value=False
		):
			apply_patch()
			self.assertTrue(getattr(bom_mod, plq._ATTR_FLAG_CW))
			self.assertTrue(getattr(bom_mod, plq._ATTR_FLAG_GQ))
			self.assertIs(bom_mod.add_operating_cost_component_wise, add_operating_cost_component_wise)
			self.assertIs(bom_mod._get_operation_cost_and_qty, _get_operation_cost_and_qty)
			self.assertTrue(hasattr(bom_mod, "get_component_operating_cost"))
			apply_patch()  # idempotent under forced legacy detection

		# Restore live Core callables and re-apply real capability detection.
		bom_mod.add_operating_cost_component_wise = core_cw
		bom_mod._get_operation_cost_and_qty = core_gq
		for attr in (
			plq._ATTR_FLAG_CW,
			plq._ATTR_ORIG_CW,
			plq._ATTR_SKIP_CW,
			plq._ATTR_FLAG_GQ,
			plq._ATTR_ORIG_GQ,
			plq._ATTR_SKIP_GQ,
		):
			if hasattr(bom_mod, attr):
				delattr(bom_mod, attr)
		if getattr(bom_mod.get_component_operating_cost, "__module__", "").startswith(
			"erpnext_extensions"
		):
			delattr(bom_mod, "get_component_operating_cost")
		apply_patch()


class TestApplyPatchLiveV5815(unittest.TestCase):
	def test_apply_patch_idempotent_and_safe_on_live_core(self):
		import erpnext.manufacturing.doctype.bom.bom as bom_mod

		apply_patch()
		cw_after_first = bom_mod.add_operating_cost_component_wise
		gq_after_first = bom_mod._get_operation_cost_and_qty
		apply_patch()
		self.assertIs(bom_mod.add_operating_cost_component_wise, cw_after_first)
		self.assertIs(bom_mod._get_operation_cost_and_qty, gq_after_first)

		uses_modern_cw = core_component_wise_uses_get_qty(bom_mod)
		handles_loss = core_get_qty_handles_job_card_process_loss(bom_mod)

		if uses_modern_cw:
			# ERPNext 16.62+: must keep Core component-wise (no missing-helper path)
			self.assertTrue(getattr(bom_mod, plq._ATTR_SKIP_CW, False))
			self.assertFalse(getattr(bom_mod, plq._ATTR_FLAG_CW, False))
			self.assertIsNot(cw_after_first, add_operating_cost_component_wise)
			# Calling Core CW must not require get_component_operating_cost
			self.assertNotIn(
				"get_component_operating_cost",
				plq._callable_source(cw_after_first),
			)
		else:
			self.assertTrue(getattr(bom_mod, plq._ATTR_FLAG_CW, False))
			self.assertIs(cw_after_first, add_operating_cost_component_wise)
			self.assertTrue(hasattr(bom_mod, "get_component_operating_cost"))

		if handles_loss and uses_modern_cw:
			# Full upstream fix present — qty helper left alone
			self.assertTrue(getattr(bom_mod, plq._ATTR_SKIP_GQ, False))
			self.assertFalse(getattr(bom_mod, plq._ATTR_FLAG_GQ, False))
		elif not handles_loss:
			self.assertTrue(getattr(bom_mod, plq._ATTR_FLAG_GQ, False))
			self.assertIs(gq_after_first, _get_operation_cost_and_qty)

	def test_record_output_chain_imports_without_attribute_error(self):
		"""Smoke: Job Card Record Output helpers resolve on this ERPNext build."""
		import erpnext.manufacturing.doctype.bom.bom as bom_mod
		from erpnext_extensions.stock_extensions.erpnext_compat_v1660 import apply_all

		apply_all()
		self.assertTrue(callable(bom_mod.add_operating_cost_component_wise))
		self.assertTrue(callable(bom_mod._get_operation_cost_and_qty))
		self.assertTrue(callable(bom_mod.add_operations_cost))
		self.assertTrue(callable(bom_mod.add_additional_cost))

		# The failure mode from production: our old CW body calling missing symbol.
		# After apply_all on 16.62, Core CW must not reference it.
		if core_component_wise_uses_get_qty(bom_mod):
			src = plq._callable_source(bom_mod.add_operating_cost_component_wise)
			self.assertIn("_get_operation_cost_and_qty", src)
			self.assertNotIn("get_component_operating_cost", src)


if __name__ == "__main__":
	unittest.main()
