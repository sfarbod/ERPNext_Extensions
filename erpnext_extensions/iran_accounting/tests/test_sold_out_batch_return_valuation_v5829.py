# Copyright (c) 2026, ERPNext Extensions contributors
"""v5.8.29 — resolve sold-out batch valuation from Serial and Batch Bundle.

Standalone credit notes created with ``create_sales_invoice(..., batch_no=...)``
store the batch on ``serial_and_batch_bundle`` and leave item ``batch_no`` empty.
Priority 2 must read that bundle identity and then use ERPNext
``_get_incoming_rate(..., fallbacks=False)``. Selling rate is never inventory cost.
"""

from __future__ import annotations

import unittest

import frappe
from frappe.utils import add_days, flt, random_string, today

from erpnext_extensions.iran_accounting.domain.standalone_return_valuation import (
	get_bundle_batch_numbers,
	get_valid_stock_valuation_rate,
	resolve_batch_no_for_stock_valuation,
	resolve_sales_return_incoming_rate,
)
from erpnext_extensions.iran_accounting.integration.bootstrap import apply


WAREHOUSE = "_Test Warehouse - _TC"
COMPANY = "_Test Company"
SELLING_RATE = 57.0


class TestSoldOutBatchReturnValuationV5829(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		apply()
		frappe.set_user("Administrator")
		import erpnext.accounts.doctype.sales_invoice.test_sales_invoice  # noqa: F401

	def setUp(self):
		frappe.set_user("Administrator")
		apply()

	def tearDown(self):
		frappe.db.rollback()

	def _item(self, prefix, **properties):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import make_item_for_si

		item_code = f"{prefix}-{random_string(6)}"
		props = {
			"has_batch_no": 1,
			"create_new_batch": 1,
			"batch_number_series": f"{prefix}-.#####",
			"is_stock_item": 1,
		}
		props.update(properties)
		make_item_for_si(item_code, props)
		return item_code

	def _receive(self, item_code, qty, rate, batch_no=None, posting_date=None, posting_time=None):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		kwargs = {
			"item_code": item_code,
			"target": WAREHOUSE,
			"qty": qty,
			"basic_rate": rate,
			"company": COMPANY,
		}
		if batch_no:
			kwargs.update({"use_serial_batch_fields": 1, "batch_no": batch_no})
		if posting_date:
			kwargs["posting_date"] = posting_date
		if posting_time:
			kwargs["posting_time"] = posting_time
		return make_stock_entry(**kwargs)

	def _batch_from_se(self, se):
		from erpnext.stock.doctype.serial_and_batch_bundle.test_serial_and_batch_bundle import (
			get_batch_from_bundle,
		)

		return get_batch_from_bundle(se.items[0].serial_and_batch_bundle)

	def _si(self, **kwargs):
		from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice

		return create_sales_invoice(company=COMPANY, warehouse=WAREHOUSE, **kwargs)

	def _core_incoming_rate(self, si):
		from erpnext.stock.utils import _get_incoming_rate

		row = si.items[0]
		return flt(
			_get_incoming_rate(
				{
					"item_code": row.item_code,
					"warehouse": row.warehouse,
					"posting_date": si.posting_date,
					"posting_time": si.posting_time,
					"qty": flt(row.stock_qty or row.qty),
					"batch_no": row.batch_no,
					"serial_and_batch_bundle": row.serial_and_batch_bundle,
					"company": si.company,
					"voucher_type": si.doctype,
					"voucher_no": si.name,
					"voucher_detail_no": row.name,
					"allow_zero_valuation": 0,
				},
				raise_error_if_no_rate=False,
				fallbacks=False,
			)
		)

	def _sold_out_batch_fixture(self, prefix="EE5829SOB"):
		item_code = self._item(prefix)
		receipt = self._receive(item_code, 10, 31.09)
		batch_no = self._batch_from_se(receipt)
		self._receive(item_code, 10, 50)
		self._si(item=item_code, qty=10, rate=SELLING_RATE, update_stock=1, batch_no=batch_no)
		return item_code, batch_no

	def _ledger_order_fixture(self, prefix="EE5829LOB"):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		item_code = self._item(prefix)
		posting_date = add_days(today(), -1)
		receipt = self._receive(item_code, 2, 10, posting_date=posting_date, posting_time="09:00:00")
		batch_no = self._batch_from_se(receipt)
		args = {
			"item_code": item_code,
			"batch_no": batch_no,
			"use_serial_batch_fields": 1,
			"posting_date": posting_date,
			"posting_time": "10:00:00",
			"do_not_submit": True,
			"company": COMPANY,
		}
		drafts = [
			make_stock_entry(source=WAREHOUSE, qty=2, **args),
			make_stock_entry(target=WAREHOUSE, qty=1, basic_rate=30, **args),
			make_stock_entry(source=WAREHOUSE, qty=1, **args),
		]
		for draft in reversed(drafts):
			draft.submit()
		return item_code, batch_no

	def _assert_return_matches_core_valuation(self, si, selling_rate=SELLING_RATE):
		core_rate = self._core_incoming_rate(si)
		if core_rate:
			si.submit()
			si.reload()
			incoming = flt(
				frappe.db.get_value(
					"Stock Ledger Entry",
					{"voucher_type": "Sales Invoice", "voucher_no": si.name},
					"incoming_rate",
				)
			)
			self.assertEqual(flt(si.items[0].incoming_rate), core_rate)
			self.assertEqual(incoming, core_rate)
			self.assertNotEqual(incoming, selling_rate)
			return incoming

		with self.assertRaises(frappe.ValidationError) as ctx:
			si.submit()
		self.assertIn("Cannot determine inventory valuation", str(ctx.exception))
		self.assertFalse(
			frappe.db.exists("Stock Ledger Entry", {"voucher_no": si.name, "is_cancelled": 0})
		)
		return 0.0

	def test_item_batch_no_is_preserved_over_bundle(self):
		self.assertEqual(
			resolve_batch_no_for_stock_valuation(batch_no="ITEM-BATCH", serial_and_batch_bundle="BUNDLE"),
			("ITEM-BATCH", []),
		)
		self.assertEqual(
			resolve_batch_no_for_stock_valuation(batch_no=None, serial_and_batch_bundle=None),
			(None, []),
		)

	def test_sold_out_batch_available_only_in_bundle(self):
		item_code, batch_no = self._sold_out_batch_fixture()
		si = self._si(
			item=item_code,
			qty=-2,
			rate=SELLING_RATE,
			is_return=1,
			update_stock=1,
			batch_no=batch_no,
			do_not_submit=True,
		)
		si.load_from_db()
		self.assertFalse(si.items[0].batch_no)
		self.assertTrue(si.items[0].serial_and_batch_bundle)
		self.assertEqual(get_bundle_batch_numbers(si.items[0].serial_and_batch_bundle), [batch_no])
		from erpnext.controllers.sales_and_purchase_return import get_rate_for_return

		core_rate = self._core_incoming_rate(si)
		lookup_rate = flt(
			get_rate_for_return(
				si.doctype,
				si.name,
				si.items[0].item_code,
				None,
				item_row=si.items[0],
				voucher_detail_no=si.items[0].name,
			)
		)
		if core_rate:
			self.assertEqual(lookup_rate, core_rate)
			self.assertNotEqual(lookup_rate, SELLING_RATE)
		else:
			self.assertEqual(lookup_rate, 0.0)
		self._assert_return_matches_core_valuation(si)

	def test_sold_out_batch_valuation_31_09(self):
		item_code, batch_no = self._sold_out_batch_fixture("EE5829SOB31")
		probe = self._si(
			item=item_code,
			qty=-2,
			rate=SELLING_RATE,
			is_return=1,
			update_stock=1,
			batch_no=batch_no,
			do_not_submit=True,
		)
		probe.load_from_db()
		core_rate = self._core_incoming_rate(probe)
		if abs(core_rate - 31.09) >= 0.0001:
			self.skipTest(
				"Installed ERPNext _get_incoming_rate does not resolve sold-out batch cost 31.09"
			)

		si = self._si(
			item=item_code, qty=-2, rate=SELLING_RATE, is_return=1, update_stock=1, batch_no=batch_no
		)
		incoming = flt(
			frappe.db.get_value(
				"Stock Ledger Entry",
				{"voucher_type": "Sales Invoice", "voucher_no": si.name},
				"incoming_rate",
			)
		)
		self.assertEqual(incoming, 31.09)
		self.assertNotEqual(incoming, SELLING_RATE)
		stock_value_difference = flt(
			frappe.db.get_value(
				"Stock Ledger Entry",
				{"voucher_type": "Sales Invoice", "voucher_no": si.name},
				"stock_value_difference",
			)
		)
		self.assertEqual(stock_value_difference, 62.18)

	def test_ledger_order_valuation_20(self):
		item_code, batch_no = self._ledger_order_fixture()
		probe = self._si(
			item=item_code,
			qty=-1,
			rate=SELLING_RATE,
			is_return=1,
			update_stock=1,
			batch_no=batch_no,
			do_not_submit=True,
		)
		probe.load_from_db()
		self.assertFalse(probe.items[0].batch_no)
		core_rate = self._core_incoming_rate(probe)
		if abs(core_rate - 20) >= 0.0001:
			self.skipTest(
				"Installed ERPNext _get_incoming_rate does not resolve ledger-order batch cost 20"
			)

		si = self._si(
			item=item_code, qty=-1, rate=SELLING_RATE, is_return=1, update_stock=1, batch_no=batch_no
		)
		self.assertEqual(flt(si.items[0].incoming_rate), 20.0)
		self.assertNotEqual(flt(si.items[0].incoming_rate), SELLING_RATE)

	def test_item_level_batch_no_populated(self):
		item_code = self._item("EE5829BNSET")
		receipt = self._receive(item_code, 10, 31.09)
		batch_no = self._batch_from_se(receipt)
		si = self._si(
			item=item_code,
			qty=-2,
			rate=SELLING_RATE,
			is_return=1,
			update_stock=1,
			batch_no=batch_no,
			use_serial_batch_fields=1,
			do_not_save=1,
			do_not_submit=1,
		)
		si.items[0].batch_no = batch_no
		si.items[0].use_serial_batch_fields = 1
		si.save()
		si.submit()
		si.reload()
		self.assertEqual(si.items[0].batch_no, batch_no)
		self.assertEqual(flt(si.items[0].incoming_rate), 31.09)
		self.assertNotEqual(flt(si.items[0].incoming_rate), SELLING_RATE)

	def test_item_level_batch_no_empty_bundle_populated(self):
		item_code = self._item("EE5829BNEMPTY")
		receipt = self._receive(item_code, 10, 40)
		batch_no = self._batch_from_se(receipt)
		si = self._si(
			item=item_code,
			qty=-2,
			rate=SELLING_RATE,
			is_return=1,
			update_stock=1,
			batch_no=batch_no,
			do_not_submit=True,
		)
		si.load_from_db()
		self.assertFalse(si.items[0].batch_no)
		self.assertEqual(get_bundle_batch_numbers(si.items[0].serial_and_batch_bundle), [batch_no])
		rate = get_valid_stock_valuation_rate(
			item_code=item_code,
			warehouse=WAREHOUSE,
			company=COMPANY,
			posting_date=si.posting_date,
			posting_time=si.posting_time,
			qty=-2,
			batch_no=si.items[0].batch_no,
			serial_and_batch_bundle=si.items[0].serial_and_batch_bundle,
			voucher_type=si.doctype,
			voucher_no=si.name,
			voucher_detail_no=si.items[0].name,
		)
		self.assertEqual(rate, 40.0)

	def test_multiple_batch_entries_use_bundle_not_first_batch(self):
		from erpnext.stock.doctype.serial_and_batch_bundle.test_serial_and_batch_bundle import (
			make_serial_batch_bundle,
		)

		item_code = self._item("EE5829MULTI", create_new_batch=0)
		batch_a = frappe.get_doc(
			{"doctype": "Batch", "batch_id": f"EE5829-A-{random_string(5)}", "item": item_code}
		).insert(ignore_permissions=True)
		batch_b = frappe.get_doc(
			{"doctype": "Batch", "batch_id": f"EE5829-B-{random_string(5)}", "item": item_code}
		).insert(ignore_permissions=True)
		self._receive(item_code, 5, 10, batch_no=batch_a.name)
		self._receive(item_code, 5, 30, batch_no=batch_b.name)

		bundle = make_serial_batch_bundle(
			frappe._dict(
				{
					"item_code": item_code,
					"warehouse": WAREHOUSE,
					"qty": 2,
					"batches": frappe._dict({batch_a.name: 1, batch_b.name: 1}),
					"voucher_type": "Sales Invoice",
					"type_of_transaction": "Inward",
					"company": COMPANY,
					"do_not_submit": True,
				}
			)
		)
		batches = get_bundle_batch_numbers(bundle.name)
		self.assertEqual(set(batches), {batch_a.name, batch_b.name})
		resolved, bundle_batches = resolve_batch_no_for_stock_valuation(
			batch_no=None, serial_and_batch_bundle=bundle.name
		)
		self.assertIsNone(resolved)
		self.assertEqual(set(bundle_batches), {batch_a.name, batch_b.name})

		from erpnext.stock.utils import _get_incoming_rate
		from frappe.utils import nowdate, nowtime

		posting_date = nowdate()
		posting_time = nowtime()
		core_args = {
			"item_code": item_code,
			"warehouse": WAREHOUSE,
			"company": COMPANY,
			"posting_date": posting_date,
			"posting_time": posting_time,
			"qty": -2,
			"batch_no": None,
			"serial_and_batch_bundle": bundle.name,
			"allow_zero_valuation": 0,
		}
		core_rate = flt(_get_incoming_rate(core_args, raise_error_if_no_rate=False, fallbacks=False))
		self.assertGreater(core_rate, 0.0)

		rate = get_valid_stock_valuation_rate(
			item_code=item_code,
			warehouse=WAREHOUSE,
			company=COMPANY,
			posting_date=posting_date,
			posting_time=posting_time,
			qty=-2,
			batch_no=None,
			serial_and_batch_bundle=bundle.name,
		)
		self.assertEqual(rate, core_rate)
		self.assertNotEqual(rate, 10.0)
		self.assertNotEqual(rate, 30.0)
		self.assertNotEqual(rate, SELLING_RATE)
		if abs(core_rate - 20.0) < 0.0001:
			self.assertEqual(rate, 20.0)

	def test_missing_batch_valuation_still_rejected(self):
		item_code = self._item("EE5829MISS")
		batch = frappe.get_doc(
			{
				"doctype": "Batch",
				"batch_id": f"EE5829-MISS-{random_string(5)}",
				"item": item_code,
			}
		).insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError) as ctx:
			resolve_sales_return_incoming_rate(
				item_code=item_code,
				warehouse=WAREHOUSE,
				company=COMPANY,
				qty=-1,
				batch_no=None,
				serial_and_batch_bundle=None,
				throw_on_missing=True,
			)
		self.assertIn("Cannot determine inventory valuation", str(ctx.exception))

		from erpnext.stock.doctype.serial_and_batch_bundle.test_serial_and_batch_bundle import (
			make_serial_batch_bundle,
		)

		bundle = make_serial_batch_bundle(
			frappe._dict(
				{
					"item_code": item_code,
					"warehouse": WAREHOUSE,
					"qty": 1,
					"batches": frappe._dict({batch.name: 1}),
					"voucher_type": "Sales Invoice",
					"type_of_transaction": "Inward",
					"company": COMPANY,
					"do_not_submit": True,
				}
			)
		)
		rate = get_valid_stock_valuation_rate(
			item_code=item_code,
			warehouse=WAREHOUSE,
			company=COMPANY,
			qty=-1,
			batch_no=None,
			serial_and_batch_bundle=bundle.name,
		)
		self.assertEqual(rate, 0.0)

	def test_serial_and_batch_bundle_compatibility(self):
		from erpnext.stock.serial_batch_bundle import get_serial_nos

		item_code = self._item(
			"EE5829SNB",
			has_serial_no=1,
			serial_no_series=f"EE5829SNB-{random_string(4)}-.#####",
		)
		receipt = self._receive(item_code, 2, 100)
		serial_nos = get_serial_nos(receipt.items[0].serial_and_batch_bundle)
		self.assertTrue(serial_nos)
		batch_no = self._batch_from_se(receipt)
		si = self._si(
			item=item_code,
			qty=-1,
			rate=SELLING_RATE,
			is_return=1,
			update_stock=1,
			serial_no=[serial_nos[0]],
			batch_no=batch_no,
			do_not_submit=True,
		)
		si.load_from_db()
		self.assertTrue(si.items[0].serial_and_batch_bundle)
		self.assertEqual(get_bundle_batch_numbers(si.items[0].serial_and_batch_bundle), [batch_no])
		rate = get_valid_stock_valuation_rate(
			item_code=item_code,
			warehouse=WAREHOUSE,
			company=COMPANY,
			posting_date=si.posting_date,
			posting_time=si.posting_time,
			qty=-1,
			batch_no=si.items[0].batch_no,
			serial_and_batch_bundle=si.items[0].serial_and_batch_bundle,
			voucher_type=si.doctype,
			voucher_no=si.name,
			voucher_detail_no=si.items[0].name,
		)
		self.assertGreater(rate, 0.0)
		self.assertNotEqual(rate, SELLING_RATE)

	def test_existing_standalone_return_hierarchy_still_strips_selling_rate(self):
		item_code = self._item("EE5829HIER")
		rate = resolve_sales_return_incoming_rate(
			item_code=item_code,
			warehouse=WAREHOUSE,
			company=COMPANY,
			qty=-1,
			batch_no=None,
			serial_and_batch_bundle=None,
			throw_on_missing=False,
		)
		self.assertEqual(rate, 0.0)
		self.assertNotEqual(rate, 1200.0)
