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


def _bundle(*, added_cost=5.0, with_helper=True):
	bundle = SimpleNamespace(
		voucher_type="Stock Entry",
		voucher_detail_no="ROW",
		item_code="ITEM",
	)
	if with_helper:
		bundle.get_transfer_added_cost_per_unit = lambda: added_cost
	return bundle


def _call(core_rates, bundles, entries=(), *, bundle=None, additional_cost=0.0, transfer_qty=1.0):
	get_all = MagicMock(side_effect=[list(bundles), list(entries)])
	get_value = MagicMock(return_value=(additional_cost, transfer_qty))
	fake_frappe = SimpleNamespace(get_all=get_all, db=SimpleNamespace(get_value=get_value))
	with patch.object(compat, "frappe", fake_frappe):
		return (
			compat.make_get_transfer_rates_wrapper(lambda self: core_rates)(bundle or _bundle()),
			get_all,
			get_value,
		)


class TestTransferBundleDraftRate(unittest.TestCase):
	def test_leftover_draft_does_not_replace_the_submitted_rate(self):
		rates, get_all, _get_value = _call(
			{(None, "B1"): 5.0},
			[_row(name="SUBMITTED", docstatus=1), _row(name="DRAFT", docstatus=0)],
			[_row(serial_no=None, batch_no="B1", incoming_rate=100.0)],
		)
		self.assertEqual(rates, {(None, "B1"): 105.0})
		self.assertEqual(get_all.call_args.kwargs["filters"], {"parent": ("in", ["SUBMITTED"])})

	def test_core_result_is_kept_without_a_mix_of_draft_and_submitted(self):
		core = {(None, "B1"): 105.0}
		for docstatus in (0, 1):
			rates, get_all, _get_value = _call(core, [_row(name="A", docstatus=docstatus)])
			self.assertIs(rates, core)
			self.assertEqual(get_all.call_count, 1)

	def test_empty_core_result_needs_no_query(self):
		rates, get_all, get_value = _call({}, [])
		self.assertEqual(rates, {})
		get_all.assert_not_called()
		get_value.assert_not_called()

	def test_core_helper_is_used_when_present(self):
		rates, _get_all, get_value = _call(
			{(None, "B1"): 5.0},
			[_row(name="SUBMITTED", docstatus=1), _row(name="DRAFT", docstatus=0)],
			[_row(serial_no=None, batch_no="B1", incoming_rate=100.0)],
			bundle=_bundle(added_cost=7.0),
		)
		self.assertEqual(rates, {(None, "B1"): 107.0})
		get_value.assert_not_called()

	def test_missing_core_helper_uses_stock_entry_additional_cost(self):
		"""ERPNext 16.60 has no get_transfer_added_cost_per_unit; keep additional_cost / qty."""
		rates, get_all, get_value = _call(
			{(None, "B1"): 5.0},
			[_row(name="SUBMITTED", docstatus=1), _row(name="DRAFT", docstatus=0)],
			[_row(serial_no=None, batch_no="B1", incoming_rate=100.0)],
			bundle=_bundle(with_helper=False),
			additional_cost=50.0,
			transfer_qty=10.0,
		)
		self.assertEqual(rates, {(None, "B1"): 105.0})
		self.assertEqual(get_all.call_args.kwargs["filters"], {"parent": ("in", ["SUBMITTED"])})
		get_value.assert_called_once_with(
			"Stock Entry Detail",
			"ROW",
			["additional_cost", "transfer_qty"],
		)

	def test_missing_core_helper_with_zero_additional_cost_keeps_incoming_rate(self):
		rates, _get_all, get_value = _call(
			{(None, "B1"): 5.0},
			[_row(name="SUBMITTED", docstatus=1), _row(name="DRAFT", docstatus=0)],
			[_row(serial_no=None, batch_no="B1", incoming_rate=100.0)],
			bundle=_bundle(with_helper=False),
			additional_cost=0.0,
			transfer_qty=532.0,
		)
		self.assertEqual(rates, {(None, "B1"): 100.0})
		get_value.assert_called_once()

	def test_reported_missing_method_does_not_raise(self):
		bundle = _bundle(with_helper=False)
		self.assertFalse(hasattr(bundle, "get_transfer_added_cost_per_unit"))
		rates, _get_all, _get_value = _call(
			{(None, "B1"): 0.0},
			[_row(name="SUBMITTED", docstatus=1), _row(name="DRAFT", docstatus=0)],
			[_row(serial_no=None, batch_no="B1", incoming_rate=3146164.0)],
			bundle=bundle,
			additional_cost=0.0,
			transfer_qty=532.0,
		)
		self.assertEqual(rates, {(None, "B1"): 3146164.0})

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

	def test_patch_is_installed_when_core_has_no_added_cost_helper(self):
		class Bundle1660:
			def get_transfer_rates(self):
				return {}

		self.assertFalse(hasattr(Bundle1660, "get_transfer_added_cost_per_unit"))
		self.assertTrue(self._apply(Bundle1660))
		self.assertTrue(getattr(Bundle1660.get_transfer_rates, compat.MARKER, False))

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
