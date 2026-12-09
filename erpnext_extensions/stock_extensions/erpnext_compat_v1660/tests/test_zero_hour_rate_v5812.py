# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Regression: ERPNext #69519 — cost Job Cards without a stored hour rate (16.60.x).

Behavioral reference: upstream PR #69885 / tests
``test_operation_cost_of_job_card_without_hour_rate*``.

Run::

    bench --site <site> run-tests --module \\
      erpnext_extensions.stock_extensions.erpnext_compat_v1660.tests.test_zero_hour_rate_v5812
"""

from __future__ import annotations

import unittest
from unittest import mock

import frappe
from frappe.utils import flt

from erpnext_extensions.stock_extensions.erpnext_compat_v1660 import zero_hour_rate as zhr
from erpnext_extensions.stock_extensions.erpnext_compat_v1660.zero_hour_rate import (
	add_additional_cost,
	apply_patch,
	core_wo_handles_zero_hour_rate,
	get_job_card_operating_costs,
	resolve_job_card_hour_rate,
)


class TestResolveJobCardHourRateV5812(unittest.TestCase):
	def test_nonzero_rate_kept(self):
		self.assertEqual(
			resolve_job_card_hour_rate(600, "WS-A", "WS-A", 600, 600),
			600,
		)

	def test_zero_rate_same_workstation_uses_operation_rate(self):
		# Upstream: first card hour_rate=0 on operation WS → operation rate 600
		self.assertEqual(
			resolve_job_card_hour_rate(0, "WS-A", "WS-A", 600, 600),
			600,
		)

	def test_zero_rate_alternate_workstation_uses_workstation_rate(self):
		# Upstream: alternate WS rate 300 with hour_rate 0 → 300
		self.assertEqual(
			resolve_job_card_hour_rate(0, "WS-B", "WS-A", 600, 300),
			300,
		)

	def test_zero_rate_on_zero_rate_alternate_workstation_stays_zero(self):
		# Upstream: real zero-rate alternate WS → 0
		self.assertEqual(
			resolve_job_card_hour_rate(0, "WS-Z", "WS-A", 600, 0),
			0,
		)

	def test_mixed_cards_aggregate_like_upstream(self):
		# same WS: 0-rate card at op rate 600 + second card 600 = 1200
		first = resolve_job_card_hour_rate(0, "WS-A", "WS-A", 600, 600)
		second = resolve_job_card_hour_rate(600, "WS-A", "WS-A", 600, 600)
		self.assertEqual(first * 1 + second * 1, 1200)

		# alternate 300 + op 600 = 900
		first = resolve_job_card_hour_rate(0, "WS-B", "WS-A", 600, 300)
		second = resolve_job_card_hour_rate(600, "WS-A", "WS-A", 600, 600)
		self.assertEqual(first + second, 900)

		# zero alternate + op 600 = 600
		first = resolve_job_card_hour_rate(600, "WS-A", "WS-A", 600, 600)
		second = resolve_job_card_hour_rate(0, "WS-Z", "WS-A", 600, 0)
		self.assertEqual(first + second, 600)


class TestAddAdditionalCostRecalcV5812(unittest.TestCase):
	def test_recalculates_before_original_when_job_card_present(self):
		calls = []

		def fake_original(stock_entry, work_order, job_card=None):
			calls.append(("original", getattr(work_order, "actual_operating_cost", None)))

		wo = frappe._dict(name="WO-X", actual_operating_cost=0)

		def fake_calc():
			calls.append(("recalc",))
			wo.actual_operating_cost = 2400

		wo.calculate_operating_cost = fake_calc
		se = frappe._dict()
		jc = frappe._dict(name="JC-1")

		import erpnext.manufacturing.doctype.bom.bom as bom_mod

		with mock.patch.object(
			bom_mod, "_ee_compat_69519_add_additional_cost_orig", fake_original, create=True
		):
			add_additional_cost(se, wo, jc)

		self.assertEqual(calls[0], ("recalc",))
		self.assertEqual(calls[1], ("original", 2400))

	def test_without_job_card_skips_recalc(self):
		calls = []

		def fake_original(stock_entry, work_order, job_card=None):
			calls.append("original")

		wo = frappe._dict(name="WO-Y")
		wo.calculate_operating_cost = lambda: calls.append("recalc")
		se = frappe._dict()

		import erpnext.manufacturing.doctype.bom.bom as bom_mod

		with mock.patch.object(
			bom_mod, "_ee_compat_69519_add_additional_cost_orig", fake_original, create=True
		):
			add_additional_cost(se, wo, job_card=None)

		self.assertEqual(calls, ["original"])

	def test_remaining_cost_after_recalc_is_not_negative(self):
		"""After zero-rate cards are costed, remaining vs booked stays non-negative."""
		booked_on_first_manufacture = 1800
		actual_after_fix = (
			resolve_job_card_hour_rate(0, "WS-A", "WS-A", 600, 600) * 3  # 3h first card
			+ resolve_job_card_hour_rate(600, "WS-A", "WS-A", 600, 600) * 1  # 1h second
		)
		remaining = actual_after_fix - booked_on_first_manufacture
		self.assertEqual(actual_after_fix, 2400)
		self.assertEqual(remaining, 600)
		self.assertGreater(remaining, 0)


class TestCapabilityDetectionV5815(unittest.TestCase):
	def test_detects_legacy_rate_in_core_method(self):
		class FakeWO:
			def get_job_card_operating_costs(self):
				"""legacy_rate = Case().when(...).else_(IfNull(workstation.hour_rate, 0))"""
				return {}

		self.assertTrue(core_wo_handles_zero_hour_rate(FakeWO))

	def test_detects_missing_legacy_rate(self):
		class FakeWO:
			def get_job_card_operating_costs(self):
				"""Sum(job_card.total_time_in_mins * job_card.hour_rate / 60.0)"""
				return {}

		self.assertFalse(core_wo_handles_zero_hour_rate(FakeWO))


class TestApplyPatchV5812(unittest.TestCase):
	def test_apply_patch_idempotent_and_rebinds_importers(self):
		import erpnext.manufacturing.doctype.bom.bom as bom_mod
		import erpnext.manufacturing.doctype.job_card.job_card as job_card_mod
		import erpnext.stock.doctype.stock_entry.stock_entry as stock_entry_mod
		from erpnext.manufacturing.doctype.work_order.work_order import WorkOrder

		apply_patch()
		first_aac = bom_mod.add_additional_cost
		first_wo = WorkOrder.get_job_card_operating_costs
		apply_patch()
		self.assertIs(bom_mod.add_additional_cost, first_aac)
		self.assertIs(WorkOrder.get_job_card_operating_costs, first_wo)

		if core_wo_handles_zero_hour_rate(WorkOrder):
			# ERPNext 16.62+: wrappers skipped; Core methods remain bound.
			self.assertTrue(getattr(WorkOrder, zhr._ATTR_SKIP_WO, False))
			self.assertTrue(getattr(bom_mod, zhr._ATTR_SKIP_AAC, False))
			self.assertFalse(getattr(WorkOrder, zhr._ATTR_FLAG_WO, False))
			self.assertFalse(getattr(bom_mod, zhr._ATTR_FLAG_AAC, False))
			self.assertIsNot(first_wo, get_job_card_operating_costs)
			self.assertIsNot(first_aac, add_additional_cost)
		else:
			self.assertIs(job_card_mod.add_additional_cost, first_aac)
			self.assertIs(stock_entry_mod.add_additional_cost, first_aac)
			self.assertIs(first_wo, get_job_card_operating_costs)
			self.assertTrue(getattr(WorkOrder, zhr._ATTR_FLAG_WO, False))
			self.assertTrue(getattr(bom_mod, zhr._ATTR_FLAG_AAC, False))

	def test_apply_patch_installs_when_core_lacks_zero_hour_fix(self):
		import erpnext.manufacturing.doctype.bom.bom as bom_mod
		import erpnext.manufacturing.doctype.job_card.job_card as job_card_mod
		import erpnext.stock.doctype.stock_entry.stock_entry as stock_entry_mod
		from erpnext.manufacturing.doctype.work_order.work_order import WorkOrder

		core_wo = WorkOrder.get_job_card_operating_costs
		core_aac = getattr(bom_mod, zhr._ATTR_ORIG_AAC, None) or bom_mod.add_additional_cost
		# Clear prior skip/patch markers.
		for obj, attrs in (
			(WorkOrder, (zhr._ATTR_FLAG_WO, zhr._ATTR_ORIG_WO, zhr._ATTR_SKIP_WO)),
			(bom_mod, (zhr._ATTR_FLAG_AAC, zhr._ATTR_ORIG_AAC, zhr._ATTR_SKIP_AAC)),
		):
			for attr in attrs:
				if hasattr(obj, attr):
					delattr(obj, attr)

		with mock.patch.object(zhr, "core_wo_handles_zero_hour_rate", return_value=False):
			apply_patch()
			self.assertTrue(getattr(WorkOrder, zhr._ATTR_FLAG_WO))
			self.assertTrue(getattr(bom_mod, zhr._ATTR_FLAG_AAC))
			self.assertIs(WorkOrder.get_job_card_operating_costs, get_job_card_operating_costs)
			self.assertIs(bom_mod.add_additional_cost, add_additional_cost)
			self.assertIs(job_card_mod.add_additional_cost, add_additional_cost)
			self.assertIs(stock_entry_mod.add_additional_cost, add_additional_cost)

		# Restore live Core bindings and re-apply real capability detection.
		WorkOrder.get_job_card_operating_costs = core_wo
		bom_mod.add_additional_cost = core_aac
		job_card_mod.add_additional_cost = core_aac
		stock_entry_mod.add_additional_cost = core_aac
		for obj, attrs in (
			(WorkOrder, (zhr._ATTR_FLAG_WO, zhr._ATTR_ORIG_WO, zhr._ATTR_SKIP_WO)),
			(bom_mod, (zhr._ATTR_FLAG_AAC, zhr._ATTR_ORIG_AAC, zhr._ATTR_SKIP_AAC)),
		):
			for attr in attrs:
				if hasattr(obj, attr):
					delattr(obj, attr)
		apply_patch()

	def test_draft_work_order_returns_empty(self):
		wo = frappe._dict(name="WO-D", docstatus=0, operations=[frappe._dict(name="OP-1")])
		wo.get = lambda key, default=None: wo.operations if key == "operations" else getattr(wo, key, default)
		self.assertEqual(get_job_card_operating_costs(wo), {})


if __name__ == "__main__":
	unittest.main()
