# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Regression: ERPNext #70027 — process loss out of operating-cost qty (16.60.x).

Behavioral reference: upstream ``test_semi_fg_entry_leaves_process_loss_out_of_operating_cost_qty``.

Run::

    bench --site <site> run-tests --module \\
      erpnext_extensions.stock_extensions.erpnext_compat_v1660.tests.test_process_loss_qty_v5812
"""

from __future__ import annotations

import unittest
from unittest import mock

import frappe
from frappe.utils import flt

from erpnext_extensions.stock_extensions.erpnext_compat_v1660.process_loss_qty import (
	_get_operation_cost_and_qty,
	add_operating_cost_component_wise,
	apply_patch,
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
			"erpnext.manufacturing.doctype.bom.bom.get_component_operating_cost",
			return_value=600,
		), mock.patch(
			"frappe.get_precision", return_value=2
		), mock.patch(
			"frappe._", side_effect=lambda s, *a, **k: s.format(*a) if a else s
		):
			added = add_operating_cost_component_wise(se, wo, "Expense - X", job_card=frappe._dict(operation_id="OP-1"))

		self.assertTrue(added)
		self.assertEqual(len(se.additional_costs), 1)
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
			"erpnext.manufacturing.doctype.bom.bom.get_component_operating_cost",
			return_value=600,  # remaining component cost
		), mock.patch(
			"frappe.get_precision", return_value=2
		), mock.patch(
			"frappe._", side_effect=lambda s, *a, **k: s.format(*a) if a else s
		):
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
		), mock.patch(
			"erpnext.manufacturing.doctype.bom.bom.get_component_operating_cost",
			return_value=50,
		):
			added = add_operating_cost_component_wise(se, wo, "Expense - X", job_card=frappe._dict(operation_id="OP-1"))

		self.assertFalse(added)
		self.assertEqual(se.additional_costs, [])

	def test_apply_patch_idempotent(self):
		import erpnext.manufacturing.doctype.bom.bom as bom_mod

		apply_patch()
		first_cw = bom_mod.add_operating_cost_component_wise
		first_gq = bom_mod._get_operation_cost_and_qty
		apply_patch()
		self.assertIs(bom_mod.add_operating_cost_component_wise, first_cw)
		self.assertIs(bom_mod._get_operation_cost_and_qty, first_gq)
		self.assertTrue(getattr(bom_mod, "_ee_compat_70027_component_wise_patched", False))
		self.assertTrue(getattr(bom_mod, "_ee_compat_70027_get_qty_patched", False))


if __name__ == "__main__":
	unittest.main()
