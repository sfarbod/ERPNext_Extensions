# Copyright (c) 2026, ERPNext Extensions contributors
"""v5.8.37: the Physical Two-Slice pool holds only the stock posted before the issue.

The queries run on an in-memory SQLite database, so no site is needed.
"""

from __future__ import annotations

import sqlite3
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from erpnext_extensions.iran_accounting.domain import physical_two_slice_bundle as tsb
from erpnext_extensions.iran_accounting.domain.physical_two_slice import AllocationError

ITEM, BATCH, WH = "ITEM-A", "BATCH-A", "WH-A"


class FakeDB:
	def __init__(self):
		self.con = sqlite3.connect(":memory:")
		self.con.row_factory = sqlite3.Row
		self.con.executescript(
			"""
			create table `tabSerial and Batch Entry` (parent, item_code, batch_no, warehouse, qty,
				stock_value_difference, voucher_type, voucher_detail_no, type_of_transaction,
				posting_datetime, docstatus, is_cancelled);
			create table `tabStock Ledger Entry` (serial_and_batch_bundle, creation, is_cancelled);
			"""
		)

	def sql(self, query, values=(), as_dict=False):
		rows = self.con.execute(query.replace("%s", "?"), [str(v) for v in values]).fetchall()
		return [frappe._dict(dict(r)) for r in rows]

	def get_value(self, _doctype, filters, _field):
		row = self.con.execute(
			"select creation from `tabStock Ledger Entry` where serial_and_batch_bundle=? and is_cancelled=0",
			[filters["serial_and_batch_bundle"]],
		).fetchone()
		return row[0] if row else None

	def move(self, bundle, qty, value, posted, created, voucher_type="Stock Entry"):
		self.con.execute(
			"insert into `tabSerial and Batch Entry` values (?,?,?,?,?,?,?,?,?,?,1,0)",
			[bundle, ITEM, BATCH, WH, qty, value, voucher_type, f"row-{bundle}",
			 "Inward" if qty > 0 else "Outward", posted],
		)
		self.con.execute("insert into `tabStock Ledger Entry` values (?,?,0)", [bundle, created])


def sle(bundle, posted, created, qty=-10):
	return frappe._dict(
		name=f"sle-{bundle}",
		company="Co",
		voucher_type="Delivery Note",
		voucher_no=bundle,
		voucher_detail_no=f"row-{bundle}",
		serial_and_batch_bundle=bundle,
		posting_datetime=posted,
		creation=created,
		actual_qty=qty,
		item_code=ITEM,
		warehouse=WH,
	)


class TestBatchPoolPostingDate(unittest.TestCase):
	def setUp(self):
		self.db = FakeDB()
		self.set_local("db", self.db)
		self.set_local("flags", frappe._dict())

	def set_local(self, name, value):
		"""Bind frappe.local.<name> for one test, then restore it (or unbind it again)."""
		if hasattr(frappe.local, name):
			self.addCleanup(setattr, frappe.local, name, getattr(frappe.local, name))
		else:
			self.addCleanup(delattr, frappe.local, name)
		setattr(frappe.local, name, value)

	def pool(self, entry):
		return tsb.read_batch_pool(
			ITEM, BATCH, WH, exclude_voucher_detail_no=entry.voucher_detail_no, before_sle=entry
		)

	def rewrite(self, entry, through_riv):
		frappe.local.flags.through_repost_item_valuation = through_riv
		row = frappe._dict(name="e", batch_no=BATCH, qty=entry.actual_qty, warehouse=WH, item_code=ITEM)
		with (
			patch("erpnext_extensions.iran_accounting.domain.currency.is_irr_company", return_value=True),
			patch.object(tsb.frappe, "get_all", return_value=[row]),
			patch.object(tsb, "apply_plan_to_bundle"),
			patch(
				"erpnext_extensions.iran_accounting.domain.historical_fractional_sabe_repair"
				".log_riv_short_pool_event"
			),
		):
			return tsb.rewrite_outgoing_bundle_after_core(SimpleNamespace(company="Co"), entry, None)

	def test_later_return_does_not_change_an_earlier_delivery(self):
		self.db.move("IN", 100, 100000, "2026-01-01 10:00:00", "2026-01-01 10:00:00")
		self.db.move("DN", -100, -100000, "2026-02-01 10:00:00", "2026-02-01 10:00:00", "Delivery Note")
		self.db.move("RET", 20, 60000, "2026-03-01 10:00:00", "2026-03-01 10:00:00", "Sales Invoice")
		entry = sle("DN", "2026-02-01 10:00:00", "2026-02-01 10:00:00", -100)
		self.assertEqual(self.pool(entry), (Decimal(100), Decimal(100000)))
		plan = self.rewrite(entry, through_riv=True)
		self.assertEqual([s.rate for s in plan.slices], [1000])

	def test_same_datetime_uses_ledger_creation(self):
		posted = "2026-01-01 10:00:00"
		self.db.move("IN", 10, 10000, posted, "2026-01-05 08:00:00")
		self.db.move("DN", -10, -10000, posted, "2026-01-05 09:00:00", "Delivery Note")
		self.db.move("LATE", 10, 90000, posted, "2026-01-05 10:00:00")
		self.assertEqual(self.pool(sle("DN", posted, "2026-01-05 09:00:00")), (Decimal(10), Decimal(10000)))

	def test_entry_without_name_reads_creation_from_ledger(self):
		posted = "2026-01-01 10:00:00"
		self.db.move("DN", -10, -10000, posted, "2026-01-05 09:00:00", "Delivery Note")
		self.db.move("LATE", 10, 90000, posted, "2026-01-05 10:00:00")
		entry = sle("DN", posted, None)
		entry.name = None
		self.assertEqual(self.pool(entry), (Decimal(0), Decimal(0)))

	def test_missing_posting_datetime_fails(self):
		with self.assertRaises(AllocationError):
			self.pool(sle("DN", None, None))

	def test_repost_with_only_later_stock_keeps_core_rate(self):
		self.db.move("LATE", 50, 90000, "2026-03-01 10:00:00", "2026-03-01 10:00:00")
		self.assertIsNone(self.rewrite(sle("DN", "2026-02-01 10:00:00", "2026-02-01 10:00:00"), True))

	def test_backdated_submit_still_blocks_when_later_issues_used_the_stock(self):
		self.db.move("IN", 10, 10000, "2026-01-01 10:00:00", "2026-01-01 10:00:00")
		self.db.move("DN2", -10, -10000, "2026-03-01 10:00:00", "2026-03-01 10:00:00", "Delivery Note")
		with self.assertRaises(AllocationError):
			self.rewrite(sle("DN", "2026-02-01 10:00:00", "2026-04-01 10:00:00"), False)

	def test_undated_pool_is_still_the_current_balance(self):
		self.db.move("IN", 10, 10000, "2026-01-01 10:00:00", "2026-01-01 10:00:00")
		self.db.move("RET", 5, 9000, "2026-03-01 10:00:00", "2026-03-01 10:00:00")
		self.assertEqual(tsb.read_batch_pool(ITEM, BATCH, WH), (Decimal(15), Decimal(19000)))


if __name__ == "__main__":
	unittest.main()
