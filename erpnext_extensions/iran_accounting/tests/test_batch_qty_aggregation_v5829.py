# Copyright (c) 2026, ERPNext Extensions contributors
"""v5.8.29 — aggregate duplicate batch quantities in get_batches_from_bundle."""

from __future__ import annotations

import inspect
import unittest
from unittest.mock import patch

import frappe
from frappe.model.workflow import apply_workflow, get_workflow_name
from frappe.utils import flt, nowdate, nowtime, random_string

from erpnext_extensions import __version__
from erpnext_extensions.iran_accounting.domain.batch_qty_aggregation import (
	PATCH_FLAG,
	aggregate_batch_qty,
)
from erpnext_extensions.iran_accounting.e2e_bootstrap import (
	apply_stock_entry_site_defaults,
	get_cost_center,
	get_department,
	get_warehouse,
)
from erpnext_extensions.iran_accounting.integration.bootstrap import apply
from erpnext_extensions.iran_accounting.integration.monkey_patches import apply_monkey_patches

INCIDENT_BUNDLE = "ced4d586fb6875f89f56"
INCIDENT_BATCH = "9258-20100043-SO262033T121"
INCIDENT_DN = "MAT-DN-2026-00387"
INCIDENT_RETURN = "MAT-DN-2026-00454"
INCIDENT_ROW = "neuotv5kbv"
INCIDENT_RETURN_ROW = "07kfanpa5i"
PREFERRED_WAREHOUSE = "انبار آماده فروش -میلان پارس"


def _fill_required(doc):
	meta = frappe.get_meta(doc.doctype)
	for df in meta.fields:
		if not df.reqd or doc.get(df.fieldname) not in (None, ""):
			continue
		if df.fieldtype in ("Int", "Float", "Currency", "Percent"):
			doc.set(df.fieldname, 1)
		elif df.fieldtype in ("Data", "Small Text", "Text", "Long Text"):
			doc.set(df.fieldname, f"BQA29-{random_string(4)}")
	for table in meta.get_table_fields():
		child_meta = frappe.get_meta(table.options)
		for row in doc.get(table.fieldname) or []:
			for df in child_meta.fields:
				if not df.reqd or row.get(df.fieldname) not in (None, ""):
					continue
				if df.fieldtype in ("Int", "Float", "Currency", "Percent"):
					row.set(df.fieldname, 1)
				elif df.fieldtype in ("Data", "Small Text", "Text", "Long Text"):
					row.set(df.fieldname, f"BQA29-{random_string(4)}")


def _submit(doc):
	"""Submit, following site workflow actions when a workflow is active."""
	workflow = get_workflow_name(doc.doctype)
	if not workflow:
		doc.submit()
		doc.reload()
		return doc

	chains = {
		"Stock Entry": (
			("Submit",),
			("Send to Accounts", "Submit"),
		),
		"Delivery Note": (
			("Submit",),
			("Send for Approval", "Submit"),
		),
		"Sales Invoice": (
			("Send for Approval", "Approve", "Approve", "Approved by CEO"),
			(
				"Add Batch No",
				"Batch Review",
				"Approve",
				"Send for Approval",
				"Approve",
				"Approve",
				"Approved by CEO",
			),
		),
	}
	last_error = None
	for chain in chains.get(doc.doctype, (("Submit",),)):
		try:
			for action in chain:
				doc.reload()
				if doc.docstatus == 1:
					return doc
				doc = apply_workflow(doc, action)
			doc.reload()
			if doc.docstatus == 1:
				return doc
		except Exception as exc:
			last_error = exc
	doc.reload()
	if doc.docstatus == 1:
		return doc
	raise last_error or frappe.ValidationError(f"Could not submit {doc.doctype} {doc.name}")


def _cancel(doc):
	workflow = get_workflow_name(doc.doctype)
	if workflow:
		try:
			doc = apply_workflow(doc, "Cancel")
		except Exception:
			doc.reload()
			if doc.docstatus != 2:
				doc.cancel()
	else:
		doc.cancel()
	doc.reload()
	return doc


def _assert_return_rejected(test, builder):
	with test.assertRaises(frappe.ValidationError):
		doc = builder()
		_submit(doc)


class TestBatchQtyAggregationHelpersV5829(unittest.TestCase):
	def test_version(self):
		self.assertEqual(__version__, "5.8.41")

	def test_t1_duplicate_slices_sum_signed(self):
		result = aggregate_batch_qty(
			[
				(INCIDENT_BATCH, -793),
				(INCIDENT_BATCH, -1183),
			]
		)
		self.assertEqual(result, {INCIDENT_BATCH: -1976})
		self.assertEqual(list(result), [INCIDENT_BATCH])

	def test_t7_single_entry_preserved(self):
		self.assertEqual(aggregate_batch_qty([("BATCH-A", -5)]), {"BATCH-A": -5})

	def test_t8_multiple_batches_keep_separate_qty(self):
		result = aggregate_batch_qty([("BATCH-A", -2), ("BATCH-B", -3), ("BATCH-A", -4)])
		self.assertEqual(result["BATCH-A"], -6)
		self.assertEqual(result["BATCH-B"], -3)
		self.assertEqual(list(result), ["BATCH-A", "BATCH-B"])

	def test_t11_inward_and_outward_signs(self):
		self.assertEqual(aggregate_batch_qty([("BATCH-A", -793), ("BATCH-A", -1183)])["BATCH-A"], -1976)
		self.assertEqual(aggregate_batch_qty([("BATCH-A", 793), ("BATCH-A", 1183)])["BATCH-A"], 1976)

	def test_zero_quantity_entries_are_kept(self):
		self.assertEqual(aggregate_batch_qty([("BATCH-A", 0), ("BATCH-A", -5)]), {"BATCH-A": -5})

	def test_empty_batch_numbers_are_ignored(self):
		self.assertEqual(aggregate_batch_qty([("", -5), (None, -2), ("BATCH-A", -1)]), {"BATCH-A": -1})

	def test_signature_matches_core_contract(self):
		apply()
		from erpnext.stock.serial_batch_bundle import get_batches_from_bundle

		params = list(inspect.signature(get_batches_from_bundle).parameters)
		self.assertEqual(params, ["serial_and_batch_bundle", "batches"])


class TestBatchQtyAggregationRuntimeV5829(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		apply()
		frappe.set_user("Administrator")
		cls.company = frappe.db.get_single_value("Global Defaults", "default_company") or frappe.db.get_value(
			"Company", {}, "name"
		)
		if not cls.company:
			raise unittest.SkipTest("Company is missing")
		if frappe.db.exists("Warehouse", PREFERRED_WAREHOUSE):
			cls.warehouse = PREFERRED_WAREHOUSE
		else:
			cls.warehouse = get_warehouse(cls.company)
		cls.customer = frappe.db.get_value("Customer", {"disabled": 0}, "name")
		if not cls.customer:
			raise unittest.SkipTest("Customer is missing")

	def setUp(self):
		frappe.set_user("Administrator")
		apply_monkey_patches()
		apply_monkey_patches()
		self._orig_serial_batch = frappe.db.get_single_value(
			"Stock Settings", "enable_serial_and_batch_no_for_item"
		)
		self._orig_so_required = frappe.db.get_single_value("Selling Settings", "so_required")
		if not self._orig_serial_batch:
			frappe.db.set_single_value("Stock Settings", "enable_serial_and_batch_no_for_item", 1)
		if self._orig_so_required == "Yes":
			frappe.db.set_single_value("Selling Settings", "so_required", "No")
		# This site's Item naming series is behind existing item_code values.
		self._orig_item_naming = frappe.db.get_default("item_naming_by")
		frappe.db.set_default("item_naming_by", "Item Code")
		frappe.clear_cache()

	def tearDown(self):
		frappe.db.rollback()
		frappe.clear_cache()

	def _patched_helper(self):
		from erpnext.stock import serial_batch_bundle as sbb

		return sbb.get_batches_from_bundle

	def _make_item(self, *, serial=False, batch=True):
		item_code = f"BQA29-{random_string(8)}"
		item_group = "Products" if frappe.db.exists("Item Group", "Products") else frappe.db.get_value(
			"Item Group", {"is_group": 0}, "name"
		)
		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": item_code,
				"item_name": item_code,
				"item_group": item_group,
				"stock_uom": "Nos",
				"is_stock_item": 1,
				"is_sales_item": 1,
				"valuation_method": "Moving Average",
				"has_batch_no": 1 if batch else 0,
				"create_new_batch": 0,
				"has_serial_no": 1 if serial else 0,
			}
		)
		if serial:
			item.serial_no_series = f"{item_code}-SN-.#####"
		income = frappe.db.get_value("Company", self.company, "default_income_account") or frappe.db.get_value(
			"Account", {"company": self.company, "account_type": "Income Account", "is_group": 0}, "name"
		)
		expense = frappe.db.get_value(
			"Account",
			{"company": self.company, "account_type": "Cost of Goods Sold", "is_group": 0},
			"name",
		) or frappe.db.get_value("Company", self.company, "default_expense_account")
		item.append(
			"item_defaults",
			{
				"company": self.company,
				"default_warehouse": self.warehouse,
				"income_account": income,
				"expense_account": expense,
			},
		)
		_fill_required(item)
		item.insert(ignore_permissions=True)
		return item.name

	def _make_batch(self, item_code):
		ident = f"BQA29-{random_string(6)}"
		batch = frappe.new_doc("Batch")
		batch.item = item_code
		batch.batch_id = ident
		if batch.meta.has_field("custom_batch_no"):
			batch.custom_batch_no = ident
		_fill_required(batch)
		batch.insert(ignore_permissions=True)
		return batch.name

	def _receive(self, item_code, qty, batch_no=None, serial_nos=None):
		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		se = make_stock_entry(
			item_code=item_code,
			qty=qty,
			rate=100,
			target=self.warehouse,
			company=self.company,
			purpose="Material Receipt",
			do_not_save=True,
			do_not_submit=True,
		)
		for row in se.items:
			row.use_serial_batch_fields = 1
			row.basic_rate = 100
			row.allow_zero_valuation_rate = 0
			if batch_no:
				row.batch_no = batch_no
			if serial_nos:
				row.serial_no = "\n".join(serial_nos)
		frappe.flags.iran_gate_defaults = True
		apply_stock_entry_site_defaults(se)
		_fill_required(se)
		se.insert(ignore_permissions=True)
		return _submit(se)

	def _selling_row(self, doctype, item_code, qty, batch_no=None, serial_nos=None):
		row = {
			"item_code": item_code,
			"qty": qty,
			"rate": 200,
			"warehouse": self.warehouse,
			"uom": "Nos",
			"conversion_factor": 1,
			"use_serial_batch_fields": 1,
			"allow_zero_valuation_rate": 1,
			"cost_center": get_cost_center(self.company),
		}
		if batch_no:
			row["batch_no"] = batch_no
		if serial_nos:
			row["serial_no"] = "\n".join(serial_nos)
		dept = get_department(self.company)
		if dept and frappe.get_meta(f"{doctype} Item").has_field("department"):
			row["department"] = dept
		expense = frappe.db.get_value(
			"Item Default",
			{"parent": item_code, "company": self.company},
			"expense_account",
		) or frappe.db.get_value(
			"Account",
			{"company": self.company, "account_type": "Cost of Goods Sold", "is_group": 0},
			"name",
		)
		if expense:
			row["expense_account"] = expense
		income = frappe.db.get_value(
			"Item Default",
			{"parent": item_code, "company": self.company},
			"income_account",
		)
		if income and frappe.get_meta(f"{doctype} Item").has_field("income_account"):
			row["income_account"] = income
		return row

	def _deliver(self, item_code, qty, batch_no=None, serial_nos=None):
		dn = frappe.new_doc("Delivery Note")
		dn.company = self.company
		dn.customer = self.customer
		dn.posting_date = nowdate()
		dn.posting_time = nowtime()
		dn.set_posting_time = 1
		dept = get_department(self.company)
		if dept and dn.meta.has_field("department"):
			dn.department = dept
		dn.append("items", self._selling_row("Delivery Note", item_code, qty, batch_no, serial_nos))
		_fill_required(dn)
		dn.insert(ignore_permissions=True)
		return _submit(dn)

	def _invoice(self, item_code, qty, batch_no):
		si = frappe.new_doc("Sales Invoice")
		si.company = self.company
		si.customer = self.customer
		si.update_stock = 1
		si.posting_date = nowdate()
		si.set_posting_time = 1
		dept = get_department(self.company)
		if dept and si.meta.has_field("department"):
			si.department = dept
		si.append("items", self._selling_row("Sales Invoice", item_code, qty, batch_no))
		_fill_required(si)
		si.insert(ignore_permissions=True)
		return _submit(si)

	def _force_two_slice(self, bundle, batch_no, first_qty, second_qty):
		entries = frappe.get_all(
			"Serial and Batch Entry",
			fields=["name", "qty", "warehouse", "item_code", "incoming_rate", "voucher_type", "voucher_no"],
			filters={"parent": bundle},
			order_by="idx",
		)
		self.assertTrue(entries)
		template = entries[0]
		frappe.db.set_value(
			"Serial and Batch Entry",
			template.name,
			{"qty": first_qty, "batch_no": batch_no, "is_outward": 1 if first_qty < 0 else 0},
			update_modified=False,
		)
		if len(entries) == 1:
			child = frappe.get_doc(
				{
					"doctype": "Serial and Batch Entry",
					"parent": bundle,
					"parenttype": "Serial and Batch Bundle",
					"parentfield": "entries",
					"idx": 2,
					"batch_no": batch_no,
					"qty": second_qty,
					"warehouse": template.warehouse,
					"item_code": template.item_code,
					"incoming_rate": flt(template.incoming_rate) or 100,
					"voucher_type": template.voucher_type,
					"voucher_no": template.voucher_no,
					"type_of_transaction": "Outward" if second_qty < 0 else "Inward",
					"docstatus": 1,
				}
			)
			child.flags.ignore_links = True
			child.flags.ignore_validate = True
			child.insert(ignore_permissions=True)
			frappe.db.set_value("Serial and Batch Entry", child.name, "docstatus", 1, update_modified=False)
		else:
			frappe.db.set_value(
				"Serial and Batch Entry",
				entries[1].name,
				{"qty": second_qty, "batch_no": batch_no},
				update_modified=False,
			)
			for extra in entries[2:]:
				frappe.db.set_value("Serial and Batch Entry", extra.name, "qty", 0, update_modified=False)
		frappe.db.set_value(
			"Serial and Batch Bundle",
			bundle,
			"total_qty",
			first_qty + second_qty,
			update_modified=False,
		)

	def _return_dn(self, original, qty, batch_no=None, serial_nos=None):
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return

		ret = make_sales_return(original.name)
		ret.items[0].qty = -abs(qty)
		ret.items[0].serial_and_batch_bundle = None
		ret.items[0].use_serial_batch_fields = 1
		ret.items[0].allow_zero_valuation_rate = 1
		if batch_no:
			ret.items[0].batch_no = batch_no
		if serial_nos:
			ret.items[0].serial_no = "\n".join(serial_nos)
		_fill_required(ret)
		ret.insert(ignore_permissions=True)
		changed = False
		if batch_no and ret.items[0].batch_no != batch_no:
			ret.items[0].batch_no = batch_no
			ret.items[0].use_serial_batch_fields = 1
			changed = True
		if serial_nos and not ret.items[0].serial_no:
			ret.items[0].serial_no = "\n".join(serial_nos)
			changed = True
		if changed:
			ret.save(ignore_permissions=True)
		return ret

	def test_patch_installed_and_idempotent(self):
		helper = self._patched_helper()
		self.assertTrue(getattr(helper, PATCH_FLAG, False))
		first = helper
		apply_monkey_patches()
		self.assertIs(self._patched_helper(), first)

	def test_direct_and_module_imports_see_patch(self):
		import erpnext.controllers.sales_and_purchase_return as spr
		import erpnext.stock.doctype.pick_list.pick_list as pick_list
		import erpnext.stock.doctype.purchase_receipt.purchase_receipt as pr
		import erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle as sabb
		import erpnext.stock.doctype.stock_entry.stock_entry as se
		import erpnext.stock.serial_batch_bundle as sbb
		from erpnext.stock.serial_batch_bundle import get_batches_from_bundle as imported

		self.assertTrue(getattr(sbb.get_batches_from_bundle, PATCH_FLAG, False))
		self.assertIs(imported, sbb.get_batches_from_bundle)
		for mod in (spr, pick_list, pr, sabb, se):
			if not hasattr(mod, "get_batches_from_bundle"):
				continue
			self.assertIs(mod.get_batches_from_bundle, sbb.get_batches_from_bundle, mod.__name__)

	def test_empty_bundle_name_returns_empty_list(self):
		helper = self._patched_helper()
		self.assertEqual(helper(None), [])
		self.assertEqual(helper(""), [])
		self.assertEqual(helper([]), [])

	def test_t1_t11_db_duplicate_and_signs(self):
		item = self._make_item()
		batch = self._make_batch(item)
		receipt = self._receive(item, 10, batch)
		inward = receipt.items[0].serial_and_batch_bundle
		self._force_two_slice(inward, batch, 4, 6)
		self.assertEqual(self._patched_helper()(inward), {batch: 10})

		# Use a fresh receipt so inward two-slice mutation cannot disturb later stock.
		item = self._make_item()
		batch = self._make_batch(item)
		self._receive(item, 10, batch)
		dn = self._deliver(item, 5, batch)
		bundle = dn.items[0].serial_and_batch_bundle
		self._force_two_slice(bundle, batch, -2, -3)
		helper = self._patched_helper()
		self.assertEqual(helper(bundle), {batch: -5})
		self.assertEqual(helper(bundle)[batch], -5)

	def test_multiple_bundles_and_duplicates_across_bundles(self):
		item = self._make_item()
		batch = self._make_batch(item)
		self._receive(item, 20, batch)
		dn1 = self._deliver(item, 4, batch)
		dn2 = self._deliver(item, 6, batch)
		self._force_two_slice(dn1.items[0].serial_and_batch_bundle, batch, -1, -3)
		self._force_two_slice(dn2.items[0].serial_and_batch_bundle, batch, -2, -4)
		result = self._patched_helper()(
			[dn1.items[0].serial_and_batch_bundle, dn2.items[0].serial_and_batch_bundle]
		)
		self.assertEqual(result, {batch: -10})

	def test_empty_entries_return_empty_dict(self):
		helper = self._patched_helper()
		with patch.object(frappe, "get_all", return_value=[]):
			self.assertEqual(helper("NONEXISTENT-BUNDLE"), {})

	def test_batches_filter_is_preserved(self):
		item = self._make_item()
		batch = self._make_batch(item)
		self._receive(item, 8, batch)
		dn = self._deliver(item, 5, batch)
		bundle = dn.items[0].serial_and_batch_bundle
		self._force_two_slice(bundle, batch, -2, -3)
		helper = self._patched_helper()
		self.assertEqual(helper(bundle, batches=[batch]), {batch: -5})
		self.assertEqual(helper(bundle, batches=["OTHER-BATCH"]), {})

	def test_t12_key_only_consumers(self):
		item = self._make_item()
		batch = self._make_batch(item)
		self._receive(item, 8, batch)
		dn = self._deliver(item, 5, batch)
		bundle = dn.items[0].serial_and_batch_bundle
		self._force_two_slice(bundle, batch, -2, -3)
		helper = self._patched_helper()
		self.assertEqual(set(helper(bundle)), {batch})
		self.assertEqual(list(helper(bundle).keys()), [batch])

	def test_pick_list_qty_uses_aggregated_abs_qty(self):
		item = self._make_item()
		batch = self._make_batch(item)
		self._receive(item, 8, batch)
		dn = self._deliver(item, 5, batch)
		bundle = dn.items[0].serial_and_batch_bundle
		self._force_two_slice(bundle, batch, -2, -3)
		picked = 0
		for _batch_no, batch_qty in self._patched_helper()(bundle).items():
			picked += abs(batch_qty)
		self.assertEqual(picked, 5)

	def _prepare_two_slice_delivery(self, qty=1976, first=-793, second=-1183):
		item = self._make_item()
		batch = self._make_batch(item)
		self._receive(item, qty + 5000, batch)
		dn = self._deliver(item, qty, batch)
		self._force_two_slice(dn.items[0].serial_and_batch_bundle, batch, first, second)
		self.assertEqual(self._patched_helper()(dn.items[0].serial_and_batch_bundle)[batch], first + second)
		return item, batch, dn

	def test_t2_full_return_of_1976_passes(self):
		_item, batch, dn = self._prepare_two_slice_delivery()
		ret = self._return_dn(dn, 1976, batch)
		_submit(ret)
		ret.reload()
		self.assertEqual(ret.docstatus, 1)

	def test_t3_over_return_of_1977_fails(self):
		_item, batch, dn = self._prepare_two_slice_delivery()
		_assert_return_rejected(self, lambda: self._return_dn(dn, 1977, batch))

	def test_t4_previous_return_500_then_1476_passes(self):
		_item, batch, dn = self._prepare_two_slice_delivery()
		first = self._return_dn(dn, 500, batch)
		_submit(first)
		second = self._return_dn(dn, 1476, batch)
		_submit(second)
		second.reload()
		self.assertEqual(second.docstatus, 1)

	def test_t5_previous_return_500_then_1477_fails(self):
		_item, batch, dn = self._prepare_two_slice_delivery()
		first = self._return_dn(dn, 500, batch)
		_submit(first)
		_assert_return_rejected(self, lambda: self._return_dn(dn, 1477, batch))

	def test_t6_cancelled_return_does_not_reduce_remaining(self):
		_item, batch, dn = self._prepare_two_slice_delivery()
		first = self._return_dn(dn, 1976, batch)
		_submit(first)
		first.reload()
		_cancel(first)
		second = self._return_dn(dn, 1976, batch)
		_submit(second)
		second.reload()
		self.assertEqual(second.docstatus, 1)

	def test_t7_single_entry_return_behavior(self):
		item = self._make_item()
		batch = self._make_batch(item)
		self._receive(item, 10, batch)
		dn = self._deliver(item, 5, batch)
		helper = self._patched_helper()
		self.assertEqual(helper(dn.items[0].serial_and_batch_bundle)[batch], -5)
		ok = self._return_dn(dn, 5, batch)
		_submit(ok)
		_assert_return_rejected(self, lambda: self._return_dn(dn, 1, batch))

	def test_t9_sales_invoice_return_with_duplicate_batches(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		item = self._make_item()
		batch = self._make_batch(item)
		self._receive(item, 20, batch)
		si = self._invoice(item, 5, batch)
		self._force_two_slice(si.items[0].serial_and_batch_bundle, batch, -2, -3)
		self.assertEqual(self._patched_helper()(si.items[0].serial_and_batch_bundle)[batch], -5)

		ret = make_sales_return(si.name)
		ret.items[0].qty = -5
		ret.items[0].serial_and_batch_bundle = None
		ret.items[0].use_serial_batch_fields = 1
		ret.items[0].allow_zero_valuation_rate = 1
		ret.items[0].batch_no = batch
		_fill_required(ret)
		ret.insert(ignore_permissions=True)
		_submit(ret)
		ret.reload()
		self.assertEqual(ret.docstatus, 1)

		def _over_return():
			over = make_sales_return(si.name)
			over.items[0].qty = -1
			over.items[0].serial_and_batch_bundle = None
			over.items[0].use_serial_batch_fields = 1
			over.items[0].allow_zero_valuation_rate = 1
			over.items[0].batch_no = batch
			_fill_required(over)
			over.insert(ignore_permissions=True)
			return over

		_assert_return_rejected(self, _over_return)

	def test_t10_serialized_item_return_unchanged(self):
		item = self._make_item(serial=True, batch=False)
		serials = [f"{item}-S{i}" for i in range(1, 4)]
		self._receive(item, 3, serial_nos=serials)
		dn = self._deliver(item, 2, serial_nos=serials[:2])
		ret = self._return_dn(dn, 2, serial_nos=serials[:2])
		_submit(ret)
		ret.reload()
		self.assertEqual(ret.docstatus, 1)

		_assert_return_rejected(self, lambda: self._return_dn(dn, 1, serial_nos=[serials[2]]))

	def test_original_incident_bundle_aggregates_to_1976(self):
		if not frappe.db.exists("Serial and Batch Bundle", INCIDENT_BUNDLE):
			self.skipTest("Original incident bundle is not on this site")

		before_bundle = frappe.db.get_value(
			"Serial and Batch Bundle", INCIDENT_BUNDLE, ["total_qty", "modified", "docstatus"], as_dict=True
		)
		before_rows = frappe.db.sql(
			"""
			select name, idx, batch_no, qty, modified
			from `tabSerial and Batch Entry`
			where parent=%s order by idx
			""",
			INCIDENT_BUNDLE,
			as_dict=True,
		)
		self.assertEqual([flt(r.qty) for r in before_rows], [-793.0, -1183.0])
		helper = self._patched_helper()
		self.assertEqual(helper(INCIDENT_BUNDLE), {INCIDENT_BATCH: -1976.0})

		bundle = frappe.new_doc("Serial and Batch Bundle")
		bundle.voucher_type = "Delivery Note"
		bundle.voucher_detail_no = (
			INCIDENT_RETURN_ROW
			if frappe.db.exists("Delivery Note Item", INCIDENT_RETURN_ROW)
			else frappe.db.get_value(
				"Delivery Note Item", {"parent": INCIDENT_RETURN, "dn_detail": INCIDENT_ROW}, "name"
			)
		)
		bundle.type_of_transaction = "Inward"
		bundle.has_batch_no = 1
		bundle.has_serial_no = 0
		available = bundle.get_batch_qty_left_to_return(
			"Delivery Note Item", "dn_detail", INCIDENT_ROW
		)
		self.assertEqual(flt(available.get(INCIDENT_BATCH)), 1976.0)

		bundle.append("entries", {"batch_no": INCIDENT_BATCH, "qty": 1976, "warehouse": self.warehouse})
		bundle.validate_returned_batch_qty()

		over = frappe.copy_doc(bundle)
		over.entries[0].qty = 1977
		with self.assertRaises(frappe.ValidationError):
			over.validate_returned_batch_qty()

		self.assertEqual(
			flt(frappe.db.get_value("Delivery Note Item", {"parent": INCIDENT_DN, "name": INCIDENT_ROW}, "qty")),
			1976.0,
		)
		self.assertEqual(
			frappe.db.count(
				"Delivery Note",
				{"return_against": INCIDENT_DN, "docstatus": 1, "is_return": 1},
			),
			0,
		)
		after_bundle = frappe.db.get_value(
			"Serial and Batch Bundle", INCIDENT_BUNDLE, ["total_qty", "modified", "docstatus"], as_dict=True
		)
		after_rows = frappe.db.sql(
			"""
			select name, idx, batch_no, qty, modified
			from `tabSerial and Batch Entry`
			where parent=%s order by idx
			""",
			INCIDENT_BUNDLE,
			as_dict=True,
		)
		self.assertEqual(before_bundle, after_bundle)
		self.assertEqual(before_rows, after_rows)
		self.assertEqual(frappe.db.get_value("Delivery Note", INCIDENT_RETURN, "docstatus"), 0)
