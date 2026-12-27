# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Rules of the manufacturing extension, with the database stubbed."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe

from erpnext_extensions.manufacturing_extension.rules import (
	item_alternative,
	job_card_flow,
	stock_accounts,
	work_order_batch,
)

TRANSFER = "Material Transfer for Manufacture"


class Row(SimpleNamespace):
	def __getattr__(self, name):
		if name.startswith("__"):
			raise AttributeError(name)
		return None

	def get(self, name, default=None):
		value = getattr(self, name)
		return default if value is None else value

	def set(self, name, value):
		setattr(self, name, value)


def entry(items=(), **values):
	doc = Row(items=[Row(idx=i, **row) for i, row in enumerate(items, 1)], flags=frappe._dict(), **values)
	return doc


def raise_message(message, *args, **kwargs):
	raise frappe.ValidationError(message)


class RuleTest(unittest.TestCase):
	def setUp(self):
		patcher = patch.object(frappe, "throw", side_effect=raise_message)
		patcher.start()
		self.addCleanup(patcher.stop)

	def stub(self, module, **names):
		for name, value in names.items():
			patcher = patch.object(module, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)


class TestReferenceAndRate(RuleTest):
	def test_manufacturing_reference_shows_the_persian_message(self):
		with self.assertRaisesRegex(frappe.ValidationError, "بدون مرجع تولید"):
			job_card_flow.require_manufacturing_reference(entry(purpose="Manufacture"))
		job_card_flow.require_manufacturing_reference(entry(purpose="Manufacture", work_order="WO"))
		job_card_flow.require_manufacturing_reference(entry(purpose="Material Receipt"))

	def test_zero_rate_is_allowed_for_scrap_only(self):
		scrap = {"item_code": "A", "basic_rate": 0, "secondary_item_type": "Scrap"}
		job_card_flow.block_zero_rate(entry([scrap], purpose="Manufacture"))
		with self.assertRaisesRegex(frappe.ValidationError, "Row 2 - Item B"):
			job_card_flow.block_zero_rate(
				entry([scrap, {"item_code": "B", "basic_rate": 0}], purpose="Manufacture")
			)


class TestProductRejects(RuleTest):
	def setUp(self):
		super().setUp()
		self.stub(job_card_flow, _normal_card=lambda doc: Row(name="JC"))
		meta = MagicMock(has_field=lambda name: True)
		self.stub(frappe, get_meta=lambda doctype: meta)
		self.stub(frappe, get_all=lambda *a, **k: (("FG-REJECT", "FG"), ("PART", None), ("FG", None)))

	def outputs(self, *rows):
		finished = {
			"item_code": "FG",
			"is_finished_item": 1,
			"t_warehouse": "W",
			"batch_no": "B1",
			"conversion_factor": 2,
			"uom": "Box",
		}
		doc = entry([finished, *rows], purpose="Manufacture", job_card="JC")
		job_card_flow.batch_product_rejects(doc)
		return doc.items[1:]

	def test_scrap_of_the_product_gets_its_batch(self):
		(row,) = self.outputs({"item_code": "FG", "t_warehouse": "S", "secondary_item_type": "Scrap"})
		self.assertEqual((row.batch_no, row.t_warehouse), ("B1", "S"))

	def test_reject_code_becomes_the_product(self):
		(row,) = self.outputs({"item_code": "FG-REJECT", "t_warehouse": "S", "qty": 3})
		self.assertEqual(
			(row.item_code, row.secondary_item_type, row.uom, row.transfer_qty), ("FG", "Scrap", "Box", 6)
		)

	def test_other_outputs_keep_their_identity(self):
		part, by_product = self.outputs(
			{"item_code": "PART", "t_warehouse": "S", "secondary_item_type": "Scrap", "batch_no": "P1"},
			{"item_code": "BY", "t_warehouse": "S", "secondary_item_type": "By-Product"},
		)
		self.assertEqual((part.item_code, part.batch_no), ("PART", "P1"))
		self.assertEqual((by_product.secondary_item_type, by_product.batch_no), ("By-Product", None))


class TestIntegrity(RuleTest):
	def setUp(self):
		super().setUp()
		self.card = Row(name="JC", work_order="WO", docstatus=1, is_corrective_job_card=0)
		self.materials = [
			Row(name="R1", item_code="A", required_qty=10, transferred_qty=10, consumed_qty=0, stock_uom="Kg")
		]
		self.others = []
		self.stub(job_card_flow, job_card_header=lambda doc: self.card)
		self.stub(frappe, get_all=lambda dt, **k: self.materials if dt == "Job Card Item" else self.others)

	def manufacture(self, qty, **row):
		values = {
			"item_code": "A",
			"job_card_item": "R1",
			"s_warehouse": "WIP",
			"qty": qty,
			"transfer_qty": qty,
			**row,
		}
		return entry([values], purpose="Manufacture", job_card="JC", work_order="WO", name="SE")

	def test_balanced_manufacture_passes(self):
		job_card_flow.validate_integrity(self.manufacture(10))

	def test_quantities_are_compared_in_stock_uom(self):
		job_card_flow.validate_integrity(self.manufacture(1, conversion_factor=10, transfer_qty=10))

	def test_left_over_material_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, r"standing in WIP: A \(4"):
			job_card_flow.validate_integrity(self.manufacture(6))

	def test_consuming_more_than_transferred_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Consuming 11"):
			job_card_flow.validate_integrity(self.manufacture(11))

	def test_second_manufacture_is_refused(self):
		self.others = ["SE-1"]
		with self.assertRaisesRegex(frappe.ValidationError, "already has a submitted Manufacture"):
			job_card_flow.validate_integrity(self.manufacture(10))

	def test_row_must_belong_to_the_card(self):
		for row, message in (
			({"job_card_item": None}, "has no Job Card Item"),
			({"job_card_item": "X"}, "does not belong"),
			({"item_code": "B"}, "is attached to a Job Card row for A"),
		):
			with self.subTest(message), self.assertRaisesRegex(frappe.ValidationError, message):
				job_card_flow.validate_integrity(self.manufacture(10, **row))

	def test_work_order_must_match(self):
		doc = self.manufacture(10)
		doc.work_order = "OTHER"
		with self.assertRaisesRegex(frappe.ValidationError, "Work Order mismatch"):
			job_card_flow.validate_integrity(doc)


class TestPosting(RuleTest):
	def follow(self, transfers, date="2026-01-10", time="10:00:00", **flags):
		self.stub(frappe, get_meta=lambda dt: MagicMock(has_field=lambda name: True))
		self.stub(frappe, get_all=lambda *a, **k: [Row(name="T", **row) for row in transfers])
		doc = entry(purpose="Manufacture", job_card="JC", posting_date=date, posting_time=time)
		doc.flags.update(flags)
		job_card_flow.follow_transfer_posting(doc)
		return doc.posting_date, doc.posting_time

	def test_moves_after_a_later_transfer_across_midnight(self):
		last = [{"posting_date": "2026-01-10", "posting_time": "23:59:59.500000"}]
		self.assertEqual(self.follow(last), ("2026-01-11", "00:00:00"))

	def test_keeps_a_later_posting_and_ignores_cancelled_states(self):
		early = {"posting_date": "2026-01-09", "posting_time": "09:00:00"}
		late = {"posting_date": "2026-01-12", "posting_time": "09:00:00", "workflow_state": "Cancelled"}
		self.assertEqual(self.follow([late, early]), ("2026-01-10", "10:00:00"))

	def test_repair_keeps_its_own_posting(self):
		late = [{"posting_date": "2026-01-12", "posting_time": "09:00:00"}]
		self.assertEqual(self.follow(late, jc_manufacture_repair=True), ("2026-01-10", "10:00:00"))


class TestLinkRows(RuleTest):
	def test_valid_link_is_kept_and_missing_link_filled(self):
		self.stub(job_card_flow, _normal_card=lambda doc: Row(name="JC", docstatus=0))
		self.stub(job_card_flow, _job_card_rows=lambda name: {"A": ["R1", "R2"]})
		doc = entry(
			[
				{"item_code": "A", "t_warehouse": "W", "job_card_item": "R2"},
				{"item_code": "A", "t_warehouse": "W"},
			],
			purpose=TRANSFER,
			job_card="JC",
		)
		job_card_flow.link_transfer_rows(doc)
		self.assertEqual([row.job_card_item for row in doc.items], ["R2", "R1"])

	def test_substitute_is_refused_on_a_submitted_card(self):
		self.stub(job_card_flow, _normal_card=lambda doc: Row(name="JC", docstatus=1))
		self.stub(job_card_flow, _job_card_rows=lambda name: {})
		doc = entry([{"item_code": "B", "t_warehouse": "W"}], purpose=TRANSFER, job_card="JC")
		with self.assertRaisesRegex(frappe.ValidationError, "already submitted"):
			job_card_flow.link_transfer_rows(doc)


class TestRounding(RuleTest):
	def test_whole_units_round_up_once(self):
		whole = lambda uom: uom == "Nos"  # noqa: E731
		self.stub(job_card_flow, is_whole_number_uom=whole)
		self.stub(work_order_batch, is_whole_number_uom=whole)
		rows = [("Nos", 3.2, 4), ("Nos", 104.00000000001, 104.00000000001), ("Kg", 3.2, 3.2)]
		for function, field in (
			(job_card_flow.round_required_qty, "items"),
			(work_order_batch.round_required_qty, "required_items"),
		):
			doc = Row(docstatus=0, **{field: [Row(stock_uom=u, required_qty=q) for u, q, _ in rows]})
			function(doc)
			self.assertEqual([row.required_qty for row in doc.get(field)], [e for _, _, e in rows])


class TestSecondaryTypes(RuleTest):
	def check(self, item_code, kind):
		self.stub(job_card_flow, throw_rtl=raise_message)
		job_card_flow.validate_secondary_types(
			Row(
				finished_good="FG",
				items=[Row(item_code="A")],
				secondary_items=[Row(idx=1, item_code=item_code, secondary_item_type=kind)],
			)
		)

	def test_type_follows_the_role_of_the_item(self):
		for item_code, kind in (
			("FG", "Scrap"),
			("FG", "Additional Finished Good"),
			("A", "Scrap"),
			("X", "By-Product"),
			("X", "Co-Product"),
		):
			self.check(item_code, kind)
		for item_code, kind in (("FG", "By-Product"), ("A", "Co-Product"), ("X", "Scrap"), ("X", None)):
			with self.subTest(item_code=item_code, kind=kind), self.assertRaises(frappe.ValidationError):
				self.check(item_code, kind)


class TestItemAlternative(RuleTest):
	def restrictions(self, records, allowed, pairs):
		def get_all(doctype, **kwargs):
			return [Row(**row) for row in (records if doctype == "Item Alternative" else allowed)]

		self.stub(frappe, get_all=get_all, db=MagicMock())
		return item_alternative.get_restrictions(pairs)

	def test_list_restricts_both_directions_only_when_two_way(self):
		one = {"name": "1", "item_code": "A", "alternative_item_code": "B", "two_way": 0}
		allowed = [{"parent": "1", "finished_product": "FG"}]
		pairs = {("A", "B"), ("B", "A")}
		self.assertEqual(self.restrictions([one], allowed, pairs), {("A", "B"): {"FG"}})
		self.assertEqual(
			self.restrictions([{**one, "two_way": 1}], allowed, pairs),
			{("A", "B"): {"FG"}, ("B", "A"): {"FG"}},
		)

	def test_an_open_record_lifts_the_restriction(self):
		records = [
			{"name": "1", "item_code": "A", "alternative_item_code": "B", "two_way": 0},
			{"name": "2", "item_code": "B", "alternative_item_code": "A", "two_way": 1},
		]
		allowed = [{"parent": "1", "finished_product": "FG"}]
		self.assertEqual(self.restrictions(records, allowed, {("A", "B")}), {})


class TestStockAccounts(RuleTest):
	def test_department_account_falls_back_to_the_group_default(self):
		defaults = [
			Row(parent="G", department=None, expense_account="GENERAL"),
			Row(parent="G", department="QC", expense_account="QC-ACC"),
		]
		self.stub(
			frappe,
			get_meta=lambda dt: MagicMock(has_field=lambda name: True),
			get_all=lambda dt, **k: (("A", "G"), ("B", "H")) if dt == "Item" else defaults,
		)
		doc = entry(
			[
				{"item_code": "A", "department": "QC"},
				{"item_code": "A", "department": "Other"},
				{"item_code": "B", "expense_account": "KEEP"},
			],
			stock_entry_type="Material Issue",
			company="C",
		)
		stock_accounts.set_stock_entry_accounts(doc)
		self.assertEqual([row.expense_account for row in doc.items], ["QC-ACC", "GENERAL", "KEEP"])

	def test_header_department_comes_from_the_first_row(self):
		doc = entry([{"department": "QC"}, {"department": "Other"}])
		doc.meta = MagicMock(has_field=lambda name: True)
		stock_accounts.set_header_department(doc)
		self.assertEqual(doc.department, "QC")
		doc.department = "Set"
		stock_accounts.set_header_department(doc)
		self.assertEqual(doc.department, "Set")


if __name__ == "__main__":
	unittest.main()
