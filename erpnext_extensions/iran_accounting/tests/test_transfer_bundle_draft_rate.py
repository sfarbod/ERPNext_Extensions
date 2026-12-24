# Copyright (c) 2026, ERPNext Extensions contributors
"""A leftover draft outward bundle must not change the rate of a transfer's inward leg."""

from __future__ import annotations

import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

from erpnext_extensions.stock_extensions import transfer_bundle_draft_rate as compat

CORE_MODULE = "erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle"


def _row(**values):
	return SimpleNamespace(**values)


def _bundle():
	return SimpleNamespace(
		voucher_type="Stock Entry",
		voucher_detail_no="ROW",
		item_code="ITEM",
		get_transfer_added_cost_per_unit=lambda: 5.0,
	)


def _call(core_rates, bundles, entries=()):
	get_all = MagicMock(side_effect=[list(bundles), list(entries)])
	with patch.object(compat, "frappe", SimpleNamespace(get_all=get_all)):
		return compat.make_get_transfer_rates_wrapper(lambda self: core_rates)(_bundle()), get_all


class TestTransferBundleDraftRate(unittest.TestCase):
	def test_leftover_draft_does_not_replace_the_submitted_rate(self):
		rates, get_all = _call(
			{(None, "B1"): 5.0},
			[_row(name="SUBMITTED", docstatus=1), _row(name="DRAFT", docstatus=0)],
			[_row(serial_no=None, batch_no="B1", incoming_rate=100.0)],
		)
		self.assertEqual(rates, {(None, "B1"): 105.0})
		self.assertEqual(get_all.call_args.kwargs["filters"], {"parent": ("in", ["SUBMITTED"])})

	def test_core_result_is_kept_without_a_mix_of_draft_and_submitted(self):
		core = {(None, "B1"): 105.0}
		for docstatus in (0, 1):
			rates, get_all = _call(core, [_row(name="A", docstatus=docstatus)])
			self.assertIs(rates, core)
			self.assertEqual(get_all.call_count, 1)

	def test_empty_core_result_needs_no_query(self):
		rates, get_all = _call({}, [])
		self.assertEqual(rates, {})
		get_all.assert_not_called()

	def _apply(self, cls):
		module = ModuleType(CORE_MODULE)
		module.SerialandBatchBundle = cls
		with patch.dict(sys.modules, {CORE_MODULE: module}):
			return compat.apply_patch()

	def test_patch_is_installed_once(self):
		class Bundle:
			def get_transfer_rates(self):
				return {}

		self.assertTrue(self._apply(Bundle))
		first = Bundle.get_transfer_rates
		self.assertTrue(self._apply(Bundle))
		self.assertIs(Bundle.get_transfer_rates, first)

	def test_patch_is_skipped_when_core_is_fixed_or_has_no_such_method(self):
		class Fixed:
			def get_transfer_rates(self):
				return {"docstatus": 1}

		class Old:
			pass

		fixed = Fixed.get_transfer_rates
		self.assertFalse(self._apply(Fixed))
		self.assertIs(Fixed.get_transfer_rates, fixed)
		self.assertFalse(self._apply(Old))
