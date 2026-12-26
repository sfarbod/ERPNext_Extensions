# Copyright (c) 2026, ERPNext Extensions contributors
"""Live Serial and Batch Bundle transfer-rate checks for ERPNext 16.60 / 16.64."""

from __future__ import annotations

import unittest

import frappe
from frappe.utils import flt

from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
	SerialandBatchBundle,
)
from erpnext_extensions.stock_extensions.transfer_bundle_draft_rate import (
	MARKER,
	apply_patch,
	core_handles_drafts,
	get_transfer_added_cost_per_unit,
)

REPORTED_STOCK_ENTRY = "MAT-STE-2026-48820"


class TestTransferBundleDraftRateLive(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		apply_patch()
		cls.has_helper = hasattr(SerialandBatchBundle, "get_transfer_added_cost_per_unit")

	def test_patch_matches_runtime_core(self):
		live = SerialandBatchBundle.get_transfer_rates
		if getattr(live, MARKER, False):
			# Wrapper is installed only when Core itself does not filter drafts.
			self.assertFalse(self.has_helper)
			return
		self.assertTrue(core_handles_drafts(live))

	def test_reported_row_additional_cost_is_preserved(self):
		if not frappe.db.exists("Stock Entry", REPORTED_STOCK_ENTRY):
			self.skipTest("reported Stock Entry is not on this site")

		row = frappe.db.get_value(
			"Stock Entry Detail",
			{"parent": REPORTED_STOCK_ENTRY},
			["name", "item_code", "additional_cost", "transfer_qty"],
			as_dict=True,
		)
		bundle = frappe._dict(voucher_detail_no=row.name)
		if self.has_helper:
			live_bundle = SerialandBatchBundle(
				{
					"doctype": "Serial and Batch Bundle",
					"voucher_type": "Stock Entry",
					"voucher_detail_no": row.name,
					"item_code": row.item_code,
				}
			)
			expected = flt(live_bundle.get_transfer_added_cost_per_unit())
		else:
			expected = flt(row.additional_cost) / flt(row.transfer_qty)

		self.assertEqual(get_transfer_added_cost_per_unit(bundle), expected)
		self.assertEqual(expected, 0.0)

	def test_submitted_inward_rate_ignores_leftover_draft(self):
		if frappe.db.get_value("Stock Entry", REPORTED_STOCK_ENTRY, "docstatus") != 1:
			self.skipTest("reported Stock Entry is not submitted on this site")

		bundles = frappe.get_all(
			"Serial and Batch Bundle",
			filters={"voucher_no": REPORTED_STOCK_ENTRY, "is_cancelled": 0},
			fields=["name", "docstatus", "type_of_transaction", "avg_rate", "total_qty"],
		)
		submitted_out = [b for b in bundles if b.type_of_transaction == "Outward" and b.docstatus == 1]
		draft_out = [b for b in bundles if b.type_of_transaction == "Outward" and b.docstatus == 0]
		inward = [b for b in bundles if b.type_of_transaction == "Inward" and b.docstatus == 1]
		self.assertTrue(submitted_out)
		self.assertTrue(inward)

		out_rate = flt(submitted_out[0].avg_rate)
		in_rate = flt(inward[0].avg_rate)
		self.assertEqual(in_rate, out_rate)
		if draft_out:
			self.assertNotEqual(flt(draft_out[0].avg_rate), 0)

		inward_doc = frappe.get_doc("Serial and Batch Bundle", inward[0].name)
		rates = inward_doc.get_transfer_rates()
		self.assertTrue(rates)
		for rate in rates.values():
			self.assertEqual(flt(rate), out_rate)

	def test_submitted_stock_ledger_quantities_and_rates_balance(self):
		if frappe.db.get_value("Stock Entry", REPORTED_STOCK_ENTRY, "docstatus") != 1:
			self.skipTest("reported Stock Entry is not submitted on this site")

		sles = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_no": REPORTED_STOCK_ENTRY, "is_cancelled": 0},
			fields=["actual_qty", "incoming_rate", "outgoing_rate", "stock_value_difference"],
		)
		self.assertEqual(len(sles), 2)
		qty = sorted(flt(s.actual_qty) for s in sles)
		self.assertEqual(qty, [-532.0, 532.0])
		value = sorted(flt(s.stock_value_difference) for s in sles)
		self.assertEqual(value[0], -value[1])
		inward = next(s for s in sles if flt(s.actual_qty) > 0)
		outward = next(s for s in sles if flt(s.actual_qty) < 0)
		self.assertEqual(flt(inward.incoming_rate), flt(outward.outgoing_rate))
