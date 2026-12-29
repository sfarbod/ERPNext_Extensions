# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Real documents through the semi-finished flow. Needs a test site with ERPNext's test records."""

from __future__ import annotations

import copy
from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.account.test_account import create_account
from erpnext.controllers.tests.test_subcontracting_controller import (
	get_rm_items,
	get_subcontracting_order,
	make_bom_for_subcontracted_items,
	make_raw_materials,
	make_service_items,
	make_stock_in_entry,
	make_stock_transfer_entry,
	make_subcontracted_items,
	set_backflush_based_on,
)
from erpnext.manufacturing.doctype.job_card.job_card import make_stock_entry as make_transfer
from erpnext.manufacturing.doctype.job_card.job_card import make_stock_return_entry
from erpnext.manufacturing.doctype.operation.test_operation import make_operation
from erpnext.manufacturing.doctype.work_order.test_work_order import make_wo_order_test_record
from erpnext.manufacturing.doctype.workstation.test_workstation import make_workstation
from erpnext.stock.doctype.batch.batch import get_batch_qty
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.stock.doctype.stock_entry.test_stock_entry import make_stock_entry
from erpnext.subcontracting.doctype.subcontracting_order.subcontracting_order import (
	make_subcontracting_receipt,
)
from erpnext.tests.utils import ERPNextTestSuite
from frappe.utils import add_days, flt, now_datetime, nowdate

from erpnext_extensions.iran_accounting import manufacture_stage_costing as stage_costing
from erpnext_extensions.iran_accounting.integration import bootstrap
from erpnext_extensions.manufacturing_extension import custom_fields, cutover
from erpnext_extensions.manufacturing_extension.corrective import api as corrective
from erpnext_extensions.manufacturing_extension.corrective.required_items import apply_patch
from erpnext_extensions.manufacturing_extension.disassembly import api as disassembly
from erpnext_extensions.manufacturing_extension.registry import FEATURES, SETTINGS
from erpnext_extensions.manufacturing_extension.returns import api as returns
from erpnext_extensions.manufacturing_extension.returns import components
from erpnext_extensions.manufacturing_extension.tools import (
	batch_change,
	batch_naming,
	consolidated_voucher,
	date_change,
	job_card_edit,
	job_card_split,
	job_card_sync,
	stock_entry_repack,
)
from erpnext_extensions.stock_extensions.job_card_alternative_transfer.attribution import (
	materials_fully_transferred,
)

COMPANY = "_Test Company"
STORES, WIP = "Stores - _TC", "Work In Progress - _TC"
BATCHED = {"is_stock_item": 1, "has_batch_no": 1, "create_new_batch": 1, "batch_number_series": "MFX-.#####"}


class ManufacturingFlow(ERPNextTestSuite):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for feature in FEATURES:
			custom_fields.ensure(feature.key)
		bootstrap.apply()
		apply_patch()

	def setUp(self):
		self.enable(*(feature.key for feature in FEATURES))
		frappe.db.set_single_value(
			"Manufacturing Settings",
			{
				"backflush_raw_materials_based_on": "Material Transferred for Manufacture",
				"job_card_excess_transfer": 1,
				"transfer_extra_materials_percentage": 100,
				"material_consumption": 1,
				"add_corrective_operation_cost_in_finished_good_valuation": 1,
			},
		)
		# as entries made in the desk do: the batch stands on the row
		frappe.db.set_single_value("Stock Settings", "use_serial_batch_fields", 1)
		self.make_work_order()

	def set_hour_rate(self, rate):
		"""Charged to one account: the test company names no operating cost account."""
		workstation = frappe.get_doc("Workstation", "_Test Workstation A")
		workstation.db_set("hour_rate", rate)
		frappe.db.delete("Workstation Cost", {"parent": workstation.name})
		frappe.db.set_value(
			"Company", COMPANY, "default_operating_cost_account", "Expenses Included In Valuation - _TC"
		)
		frappe.clear_cache()

	def enable(self, *keys):
		for feature in FEATURES:
			frappe.db.set_single_value(SETTINGS, feature.fieldname, int(feature.key in keys))
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def make_work_order(self, qty=10):
		prefix = f"MFX {frappe.generate_hash(length=5)}"
		self.rm = make_item(f"{prefix} RM", dict(BATCHED)).name
		self.sfg = make_item(f"{prefix} SFG", {"is_stock_item": 1}).name
		self.fg = make_item(f"{prefix} FG", {"is_stock_item": 1}).name

		sfg_bom = frappe.new_doc("BOM", company=COMPANY, item=self.sfg, quantity=1)
		sfg_bom.append("items", {"item_code": self.rm, "qty": 1})
		sfg_bom.insert().submit()

		bom = frappe.new_doc("BOM", company=COMPANY, item=self.fg, quantity=1)
		bom.update({"with_operations": 1, "track_semi_finished_goods": 1})
		for number, values in enumerate(
			(
				{"finished_good": self.sfg, "bom_no": sfg_bom.name},
				{"finished_good": self.fg, "is_final_finished_good": 1},
			),
			1,
		):
			operation = {
				"operation": f"{prefix} Op {number}",
				"workstation": "_Test Workstation A",
				"finished_good_qty": 1,
				"sequence_id": number,
				"time_in_mins": 60,
				"source_warehouse": STORES,
				"wip_warehouse": WIP,
				"fg_warehouse": STORES,
				**values,
			}
			make_workstation(operation)
			make_operation(operation)
			bom.append("operations", operation)
		bom.append("items", {"item_code": self.sfg, "qty": 1, "operation_row_id": 2})
		bom.insert().submit()

		self.rework = f"{prefix} Rework"
		make_operation({"operation": self.rework, "workstation": "_Test Workstation A"})
		frappe.db.set_value("Operation", self.rework, "is_corrective_operation", 1)

		self.batch = self.make_batch()
		make_stock_entry(
			item_code=self.rm,
			target=STORES,
			qty=qty * 5,
			basic_rate=100,
			batch_no=self.batch,
			use_serial_batch_fields=1,
		)
		self.work_order = make_wo_order_test_record(
			item=self.fg,
			qty=qty,
			bom_no=bom.name,
			source_warehouse=STORES,
			wip_warehouse=WIP,
			fg_warehouse=STORES,
			skip_transfer=0,
		)

	def make_batch(self):
		batch_id = f"MFX-{frappe.generate_hash(length=8)}"
		return frappe.get_doc({"doctype": "Batch", "item": self.rm, "batch_id": batch_id}).insert().name

	def set_batches(self, entry):
		for row in entry.items:
			if row.item_code == self.rm:
				row.update(
					{"use_serial_batch_fields": 1, "batch_no": self.batch, "serial_and_batch_bundle": None}
				)

	def card(self, number=1):
		name = frappe.db.get_value(
			"Job Card",
			{
				"work_order": self.work_order.name,
				"operation_id": self.work_order.operations[number - 1].name,
				"is_corrective_job_card": 0,
			},
		)
		return frappe.get_doc("Job Card", name)

	def transfer(self, card, qty=None, fg_qty=None):
		entry = make_transfer(card.name)
		if qty:
			for row in entry.items:
				row.qty = qty
			entry.fg_completed_qty = fg_qty or qty
		self.set_batches(entry)
		entry.insert()
		entry.submit()
		card.reload()
		return entry

	def complete(self, card, qty, scrap=0, day=1):
		card.append(
			"time_logs",
			{
				"from_time": f"2024-01-0{day} 08:00:00",
				"to_time": f"2024-01-0{day} 09:00:00",
				"completed_qty": qty,
			},
		)
		card.process_loss_qty = flt(card.for_quantity) - qty
		if scrap:
			card.append(
				"secondary_items",
				{"item_code": card.finished_good, "secondary_item_type": "Scrap", "stock_qty": scrap},
			)
		card.submit()
		card.reload()

	def draft_manufacture(self, card):
		entry = frappe.get_doc(card.make_stock_entry_for_semi_fg_item())
		self.set_batches(entry)
		entry.save()
		return entry

	def manufacture(self, card):
		entry = self.draft_manufacture(card)
		entry.submit()
		card.reload()
		return entry

	def produce_first_operation(self):
		card = self.card()
		self.transfer(card)
		self.complete(card, 10)
		return card, self.manufacture(card)


class TestNormalFlow(ManufacturingFlow):
	def test_transfer_and_manufacture(self):
		card = self.card()
		transfer = self.transfer(card)
		self.assertEqual(transfer.items[0].job_card_item, card.items[0].name)
		self.assertEqual(card.items[0].custom_issued_qty, 10)
		self.assertEqual(card.items[0].custom_returnable_qty, 10)

		self.complete(card, 10)
		entry = self.manufacture(card)
		self.assertEqual(card.manufactured_qty, 10)
		self.assertEqual(card.items[0].custom_returnable_qty, 0)
		account = frappe.get_cached_value("Company", COMPANY, "stock_adjustment_account")
		self.assertEqual({row.expense_account for row in entry.items}, {account})

		self.assertRaisesRegex(frappe.ValidationError, "still depend on it", transfer.reload().cancel)
		entry.cancel()
		card.reload()
		self.assertEqual(card.items[0].custom_returnable_qty, 10)

	def return_with_core(self, card, qty):
		"""Create > Return Components, with the quantity lowered to what goes back."""
		entry = make_stock_return_entry(card.name)
		self.assertEqual(entry.items[0].t_warehouse, STORES)
		entry.items[0].qty = qty
		self.set_batches(entry)
		entry.insert()
		entry.submit()
		card.reload()
		return entry

	def test_surplus_goes_back_before_the_card_is_submitted(self):
		card = self.card()
		self.transfer(card, 12, fg_qty=10)
		entry = self.return_with_core(card, 2)
		self.assertEqual(entry.fg_completed_qty, 0)
		self.assertEqual((card.items[0].transferred_qty, card.items[0].custom_returned_qty), (10, 2))
		self.assertEqual(card.transferred_qty, 10)
		self.complete(card, 10)
		self.manufacture(card)
		self.assertEqual(card.manufactured_qty, 10)

	def test_surplus_moved_for_more_units_lowers_the_card(self):
		card = self.card()
		self.transfer(card, 12)
		self.assertEqual(self.return_with_core(card, 2).fg_completed_qty, 2)
		self.assertEqual(card.transferred_qty, 10)

	def test_full_return_clears_the_card(self):
		card = self.card()
		self.transfer(card)
		entry = self.return_with_core(card, 10)
		self.assertEqual((entry.fg_completed_qty, card.transferred_qty), (10, 0))

	def test_left_over_material_blocks_manufacture(self):
		card = self.card()
		self.transfer(card, 12)
		self.complete(card, 10)
		draft = self.draft_manufacture(card)
		consumed = next(row for row in draft.items if row.s_warehouse)
		consumed.qty = 10
		draft.save()
		self.assertRaisesRegex(frappe.ValidationError, "standing in WIP", draft.submit)

		entry = make_stock_return_entry(card.name)
		self.set_batches(entry)
		self.assertRaisesRegex(frappe.ValidationError, "draft Job Card", entry.insert)

	def test_everything_off_leaves_core_alone(self):
		self.enable()
		card = self.card()
		self.transfer(card, 12)
		self.assertFalse(card.items[0].custom_issued_qty)
		self.complete(card, 10)
		entry = frappe.get_doc(
			{
				**make_transfer(card.name).as_dict(),
				"name": None,
				"is_return": 1,
				"fg_completed_qty": 2,
				"items": [
					{
						"item_code": self.rm,
						"qty": 2,
						"s_warehouse": WIP,
						"t_warehouse": STORES,
						"job_card_item": card.items[0].name,
					}
				],
			}
		)
		self.assertRaisesRegex(frappe.ValidationError, "draft Job Card", entry.insert)


class TestReturns(ManufacturingFlow):
	def rows(self, card, qty):
		return [
			{
				"job_card": card.name,
				"job_card_item": card.items[0].name,
				"item_code": self.rm,
				"batch_no": self.batch,
				"warehouse": WIP,
				"qty": qty,
			}
		]

	def test_selected_return_from_a_draft_card(self):
		card = self.card()
		self.transfer(card, 12, fg_qty=10)
		self.assertRaisesRegex(
			frappe.ValidationError, "returnable", returns.return_selected, self.rows(card, 13), STORES
		)
		bundles = frappe.db.count("Serial and Batch Bundle")
		result = returns.return_selected(self.rows(card, 2), STORES, submit=1)
		self.assertEqual(result["entries"][0]["docstatus"], 1)
		card.reload()
		self.assertEqual((card.items[0].transferred_qty, card.transferred_qty), (10, 10))
		entry = frappe.get_doc("Stock Entry", result["entries"][0]["name"])
		self.assertEqual((entry.items[0].batch_no, entry.fg_completed_qty), (self.batch, 0))
		# one for the transfer itself, none left from the full quantities ERPNext offered
		self.assertLessEqual(frappe.db.count("Serial and Batch Bundle") - bundles, 2)

	def test_batches_kept_in_bundles(self):
		frappe.db.set_single_value("Stock Settings", "use_serial_batch_fields", 0)
		card = self.card()
		self.transfer(card, 12)
		result = returns.return_selected(self.rows(card, 2), STORES, submit=1)
		entry = frappe.get_doc("Stock Entry", result["entries"][0]["name"])
		self.assertEqual((entry.items[0].batch_no, entry.items[0].qty), (self.batch, 2))
		card.reload()
		self.assertEqual(card.items[0].transferred_qty, 10)

	def test_submitted_card_is_refused(self):
		card = self.card()
		self.transfer(card, 12)
		self.complete(card, 10)
		self.assertRaisesRegex(
			frappe.ValidationError, "is submitted", returns.return_selected, self.rows(card, 2), STORES
		)


class TestReturnComponents(ManufacturingFlow):
	"""Create > Return Components as the form calls it."""

	def offer(self, card):
		return components.make_stock_return_entry(card.name)

	def send(self, card, *rows, fg_qty=0):
		"""One transfer with a row per (item, batch, qty, job card row, original item)."""
		entry = make_transfer(card.name)
		template = entry.items[0].as_dict()
		entry.set("items", [])
		for item, batch, qty, job_card_item, original in rows:
			entry.append(
				"items",
				{
					**{f: template.get(f) for f in ("s_warehouse", "t_warehouse", "cost_center")},
					"item_code": item,
					"qty": qty,
					"batch_no": batch,
					"use_serial_batch_fields": 1 if batch else 0,
					"job_card_item": job_card_item,
					"original_item": original,
				},
			)
		entry.fg_completed_qty = fg_qty
		entry.insert()
		entry.submit()
		card.reload()
		return entry

	def second_batch(self, item=None, qty=20):
		batch = frappe.get_doc(
			{"doctype": "Batch", "item": item or self.rm, "batch_id": f"MFX-{frappe.generate_hash(length=8)}"}
		).insert()
		make_stock_entry(
			item_code=item or self.rm,
			target=STORES,
			qty=qty,
			basic_rate=100,
			batch_no=batch.name,
			use_serial_batch_fields=1,
		)
		return batch.name

	def rows_of(self, entry):
		return sorted((r.job_card_item, r.item_code, r.batch_no, r.qty, r.t_warehouse) for r in entry.items)

	def test_batches_stay_apart_and_only_submitted_returns_count(self):
		card, other = self.card(), self.second_batch()
		row = card.items[0].name
		self.send(card, (self.rm, self.batch, 7, row, None), (self.rm, other, 5, row, None), fg_qty=10)
		self.send(card, (self.rm, other, 2, row, None))
		offer = self.offer(card)
		expected = sorted([(row, self.rm, self.batch, 7, STORES), (row, self.rm, other, 7, STORES)])
		self.assertEqual(self.rows_of(offer), expected)

		# a draft return does not lower what the next one offers
		draft = self.offer(card)
		draft.set("items", [r for r in draft.items if r.batch_no == other])
		draft.items[0].qty = 3
		draft.insert()
		self.assertEqual(self.rows_of(self.offer(card)), expected)
		draft.submit()
		card.reload()
		self.assertEqual({r.batch_no: r.qty for r in self.offer(card).items}, {self.batch: 7, other: 4})
		draft.cancel()
		self.assertEqual(self.rows_of(self.offer(card)), expected)

	def test_no_batch_returns_more_than_its_own_balance(self):
		card, other = self.card(), self.second_batch()
		row = card.items[0].name
		self.send(card, (self.rm, self.batch, 7, row, None), (self.rm, other, 5, row, None), fg_qty=10)
		entry = self.offer(card)
		# the total is still what the card has, which is all ERPNext looks at
		for r in entry.items:
			r.qty = 6
		self.assertRaisesRegex(frappe.ValidationError, "5.0 left", entry.insert)

	def test_the_same_return_cannot_be_submitted_twice(self):
		card = self.card()
		self.transfer(card, 12, fg_qty=10)
		drafts = [self.offer(card).insert() for _ in range(2)]
		drafts[0].submit()
		self.assertRaisesRegex(frappe.ValidationError, "only 0.0|0.0 left", drafts[1].submit)

	def test_substitute_goes_back_to_its_own_row(self):
		substitute = make_item(f"{self.rm} ALT", dict(BATCHED)).name
		batch = self.second_batch(substitute)
		for name in (self.rm, substitute):
			frappe.db.set_value("Item", name, "allow_alternative_item", 1)
		frappe.db.set_value("Work Order", self.work_order.name, "allow_alternative_item", 1)
		frappe.db.set_value("Work Order Item", {"parent": self.work_order.name}, "allow_alternative_item", 1)
		frappe.get_doc(
			{"doctype": "Item Alternative", "item_code": self.rm, "alternative_item_code": substitute}
		).insert()
		card = self.card()
		card.save()
		plan = card.items[0].name
		self.send(
			card, (self.rm, self.batch, 4, plan, None), (substitute, batch, 6, plan, self.rm), fg_qty=10
		)
		own = next(r.name for r in card.items if r.item_code == substitute)
		self.assertNotEqual(own, plan)
		offer = self.offer(card)
		self.assertEqual(
			self.rows_of(offer),
			sorted([(plan, self.rm, self.batch, 4, STORES), (own, substitute, batch, 6, STORES)]),
		)

		# a return with ERPNext's own row reference is put right as well
		entry = make_stock_return_entry(card.name)
		wrong = next(r for r in entry.items if r.item_code == substitute)
		self.assertEqual(wrong.job_card_item, plan)
		entry.set("items", [wrong])
		wrong.update(
			{"qty": 1, "batch_no": batch, "use_serial_batch_fields": 1, "serial_and_batch_bundle": None}
		)
		entry.insert()
		entry.submit()
		card.reload()
		self.assertEqual({r.item_code: r.transferred_qty for r in card.items}, {self.rm: 4, substitute: 5})

	def test_department_comes_from_the_transfer(self):
		if not frappe.get_meta("Stock Entry Detail").has_field("department"):
			self.skipTest("no department on this site")
		department = frappe.get_all("Department", filters={"is_group": 0, "company": COMPANY}, pluck="name")[
			0
		]
		card = self.card()
		entry = make_transfer(card.name)
		self.set_batches(entry)
		entry.items[0].department = department
		entry.insert().submit()
		self.assertEqual(self.offer(card).items[0].department, department)

	def test_off_leaves_erpnexts_own_entry(self):
		self.enable("job_card_flow")
		card = self.card()
		self.transfer(card, 12, fg_qty=10)
		core, offer = make_stock_return_entry(card.name), self.offer(card)
		self.assertEqual(
			(offer.items[0].qty, offer.fg_completed_qty), (core.items[0].qty, core.fg_completed_qty)
		)

	def test_card_with_a_returned_unit_can_be_finished(self):
		"""Plan 10, made 9, 1 healthy unit returned, transfer saved without a quantity."""
		card = self.card()
		row = card.items[0].name
		transfer = self.send(card, (self.rm, self.batch, 10, row, None))
		self.assertEqual((transfer.fg_completed_qty, card.transferred_qty), (10, 10))
		card.append(
			"time_logs",
			{"from_time": "2024-01-01 08:00:00", "to_time": "2024-01-01 09:00:00", "completed_qty": 9},
		)
		card.save()
		entry = self.offer(card)
		entry.items[0].qty = 1
		entry.insert().submit()
		card.reload()
		self.assertEqual((card.items[0].required_qty, card.items[0].transferred_qty), (10, 9))
		self.assertEqual(card.transferred_qty, 9)
		self.assertTrue(materials_fully_transferred(card))
		card.submit()
		card.reload()
		self.manufacture(card)
		self.assertEqual((card.manufactured_qty, card.items[0].consumed_qty), (9, 9))

	def test_returning_what_the_made_units_need_is_still_short(self):
		card = self.card()
		self.transfer(card)
		card.append(
			"time_logs",
			{"from_time": "2024-01-01 08:00:00", "to_time": "2024-01-01 09:00:00", "completed_qty": 9},
		)
		card.save()
		entry = self.offer(card)
		entry.items[0].qty = 2
		entry.insert().submit()
		self.assertFalse(materials_fully_transferred(card.reload()))

	def give_back(self, card, qty):
		entry = self.offer(card)
		entry.items[0].qty = qty
		entry.insert().submit()
		card.reload()

	def work(self, card, qty):
		"""Start Job and Complete Job as the form's buttons do; the rest of the plan is loss."""
		day = len(card.time_logs) + 1
		card.start_timer(start_time=f"2024-01-0{day} 08:00:00", employees=[])
		card.reload()
		card.complete_job_card(
			qty=qty,
			for_quantity=card.for_quantity,
			process_loss_qty=card.for_quantity - qty,
			end_time=f"2024-01-0{day} 09:00:00",
		)
		card.reload()

	def log(self, card, qty):
		"""The same typed into the Time Logs table."""
		day = len(card.time_logs) + 1
		card.append(
			"time_logs",
			{
				"from_time": f"2024-01-0{day} 08:00:00",
				"to_time": f"2024-01-0{day} 09:00:00",
				"completed_qty": qty,
			},
		)
		card.save()
		card.reload()

	def test_return_and_time_log_in_any_order(self):
		"""Plan 10, 9 made, 1 healthy unit returned: the same card whichever comes first."""
		orders = {
			"return, buttons": (("give_back", 1), ("work", 9)),
			"buttons, return": (("work", 9), ("give_back", 1)),
			"return, table": (("give_back", 1), ("log", 9)),
			"table, return": (("log", 9), ("give_back", 1)),
			"part, return, part": (("log", 4), ("give_back", 1), ("log", 5)),
		}
		results = {}
		for name, steps in orders.items():
			with self.subTest(name):
				frappe.db.savepoint("entry_order")
				card = self.card()
				self.transfer(card)
				for step, qty in steps:
					getattr(self, step)(card, qty)
					self.assertTrue(materials_fully_transferred(card), f"{step} {qty}")
				card.submit()
				card.reload()
				self.manufacture(card)
				row = card.items[0]
				results[name] = (
					card.transferred_qty,
					card.total_completed_qty,
					card.process_loss_qty,
					card.manufactured_qty,
					row.transferred_qty,
					row.consumed_qty,
					card.status,
				)
				frappe.db.rollback(save_point="entry_order")
		self.assertEqual(set(results.values()), {(9, 9, 1, 9, 9, 9, "Completed")}, results)

	def test_returns_in_parts_around_the_time_log(self):
		"""Plan 10, 8 made, 2 returned one at a time."""
		card = self.card()
		self.transfer(card)
		for step, qty in (("give_back", 1), ("log", 8), ("give_back", 1)):
			getattr(self, step)(card, qty)
			self.assertTrue(materials_fully_transferred(card), f"{step} {qty}")
		card.submit()
		card.reload()
		self.manufacture(card)
		self.assertEqual(
			(card.manufactured_qty, card.items[0].consumed_qty, card.status), (8, 8, "Completed")
		)

	def test_what_is_left_must_cover_the_made_units_in_any_order(self):
		for steps in ((("give_back", 2), ("log", 9)), (("log", 9), ("give_back", 2))):
			frappe.db.savepoint("entry_order")
			card = self.card()
			self.transfer(card)
			for step, qty in steps:
				getattr(self, step)(card, qty)
			self.assertFalse(materials_fully_transferred(card))
			frappe.db.rollback(save_point="entry_order")

	def test_job_cannot_start_when_everything_went_back(self):
		card = self.card()
		self.transfer(card)
		self.give_back(card, 10)
		self.assertFalse(materials_fully_transferred(card))

	def test_job_cannot_start_on_a_part_transfer(self):
		card = self.card()
		self.transfer(card, 6, fg_qty=6)
		self.give_back(card, 1)
		self.assertFalse(materials_fully_transferred(card))

	def test_earlier_transfer_without_a_quantity_is_counted(self):
		card = self.card()
		transfer = self.transfer(card)
		frappe.db.set_value("Stock Entry", transfer.name, "fg_completed_qty", 0)
		frappe.db.set_value("Job Card", card.name, "transferred_qty", 0)
		card.reload()
		self.complete(card, 10)
		self.assertEqual((card.docstatus, card.transferred_qty), (1, 10))


class TestOutputUnits(ManufacturingFlow):
	def setUp(self):
		super().setUp()
		self.bulk = make_item(f"{self.rm} BULK", {"is_stock_item": 1, "stock_uom": "Litre"}).name
		patcher = patch("erpnext_extensions.iran_accounting.rounding.is_irr_company", return_value=True)
		patcher.start()
		self.addCleanup(patcher.stop)

	def finish(self, factor=0):
		card = self.card()
		self.transfer(card)
		card.append(
			"secondary_items",
			{
				"item_code": self.bulk,
				"secondary_item_type": "By-Product",
				"stock_qty": 3,
				"stock_uom": "Litre",
				"custom_output_equivalent_factor": factor,
			},
		)
		self.complete(card, 9)
		return card

	def add_conversion(self, factor=0.5):
		item = frappe.get_doc("Item", self.bulk)
		item.append(
			"uoms", {"uom": frappe.db.get_value("Item", self.sfg, "stock_uom"), "conversion_factor": factor}
		)
		item.save()

	def warnings(self):
		return [m for m in frappe.get_message_log() if "no conversion to" in str(m)]

	def test_missing_conversion_warns_and_does_not_stop_the_card(self):
		frappe.clear_messages()
		self.assertEqual(self.finish().docstatus, 1)
		self.assertEqual(len(self.warnings()), 1)

	def test_conversion_needs_no_factor(self):
		self.add_conversion()
		frappe.clear_messages()
		self.assertEqual(self.finish().docstatus, 1)
		self.assertFalse(self.warnings())

	def test_factor_beside_a_conversion_is_dropped(self):
		self.add_conversion()
		self.assertEqual(self.finish(factor=0.5).secondary_items[0].custom_output_equivalent_factor, 0)

	def test_factor_without_a_conversion_is_kept(self):
		self.assertEqual(self.finish(factor=0.5).secondary_items[0].custom_output_equivalent_factor, 0.5)

	def test_card_submitted_with_a_factor_is_shared_by_the_conversion(self):
		"""9 units and 3 litres at half a unit each: 1.5 of 10.5, not 0.75 of 9.75."""
		self.add_conversion()
		card = self.finish()
		frappe.db.set_value(
			"Job Card Secondary Item", card.secondary_items[0].name, "custom_output_equivalent_factor", 0.5
		)
		entry = frappe.get_doc(card.reload().make_stock_entry_for_semi_fg_item(auto_submit=False))
		entry.save()
		row = next(r for r in entry.items if r.item_code == self.bulk)
		self.assertEqual(row.custom_output_equivalent_factor, 1)
		stage = [r for r in entry.items if r.t_warehouse and not r.s_warehouse]
		unit = stage_costing.resolve_common_uom(stage)
		shares = {
			r.item_code: stage_costing.equivalent_qty_for_row(r, unit, require_physical=True)[0]
			for r in stage
		}
		self.assertEqual(shares[self.bulk], 1.5)


class TestReferenceFactor(ManufacturingFlow):
	def test_finished_good_is_the_unit_of_the_factors(self):
		def rows(factor):
			return [
				frappe._dict(item_code="FG", is_finished_item=1),
				frappe._dict(item_code="FG", secondary_item_type="Scrap"),
				frappe._dict(item_code="BULK", custom_output_equivalent_factor=factor),
			]

		stage = rows(0.8333)
		stage_costing.set_reference_factor(stage, {"FG"})
		self.assertEqual([r.custom_output_equivalent_factor for r in stage], [1, 1, 0.8333])
		stage = rows(0)
		stage_costing.set_reference_factor(stage, {"FG"})
		self.assertEqual([r.custom_output_equivalent_factor for r in stage], [None, None, 0])

	def test_cost_is_shared_by_the_factor_alone(self):
		"""90 units and 10 of a bulk output worth 1 unit each; nothing converts between them."""

		class Row(frappe._dict):
			def set(self, name, value):
				self[name] = value

		finished = Row(item_code=self.sfg, qty=90, transfer_qty=90, is_finished_item=1, t_warehouse=STORES)
		bulk = Row(
			item_code=self.rm,
			stock_uom="Litre",
			qty=10,
			transfer_qty=10,
			secondary_item_type="By-Product",
			t_warehouse=STORES,
			custom_output_equivalent_factor=1,
		)
		used = Row(item_code=self.fg, qty=1, transfer_qty=1, s_warehouse=WIP, basic_amount=1000)
		doc = Row(
			doctype="Stock Entry",
			purpose="Manufacture",
			company=COMPANY,
			items=[used, finished, bulk],
			total_additional_costs=500,
		)
		names = (
			"MAIN_FG",
			"MAIN_PRODUCT_REJECT",
			"CO_PRODUCT",
			"CO_PRODUCT_REJECT",
			"COMPONENT_SCRAP",
			"BULK_SCRAP",
			"OTHER_OUTPUT",
		)
		classified = {**{name: [] for name in names}, "MAIN_FG": [finished], "CO_PRODUCT": [bulk]}
		with patch.object(stage_costing, "snapshot_output_classification", return_value=classified):
			self.assertTrue(stage_costing.allocate_stage_output_cost(doc))
		self.assertEqual((finished.basic_rate, bulk.basic_rate), (10, 10))
		self.assertEqual((finished.additional_cost, bulk.additional_cost), (450, 50))


class TestCorrective(ManufacturingFlow):
	def test_overhead_when_the_card_was_saved_without_a_rate(self):
		self.set_hour_rate(600)
		source, _entry = self.produce_first_operation()
		card = self.make_corrective(source)
		frappe.db.set_value("Job Card", card.name, "hour_rate", 0)
		card.reload()
		self.transfer(card)
		self.assertEqual(card.reload().hour_rate, 0)
		self.complete(card, 4, day=2)
		self.assertEqual(card.hour_rate, 600)
		name = corrective.make_manufacture_entry(card.name, submit=1)["name"]
		entry = frappe.get_doc("Stock Entry", name)
		self.assertEqual((entry.total_additional_costs, flt(entry.value_difference, 2)), (600, 600))

	def test_correction_as_a_normal_card_is_refused(self):
		source, _entry = self.produce_first_operation()
		card = frappe.copy_doc(source)
		card.update({"operation": self.rework, "operation_id": None, "operation_row_id": 0, "time_logs": []})
		self.assertRaisesRegex(frappe.ValidationError, "سربار", card.insert)

	def make_corrective(self, source, qty=4):
		name = corrective.create_corrective_card(source.name, self.rework, qty)["job_card"]
		return frappe.get_doc("Job Card", name)

	def test_full_corrective_cycle_and_reverse_cancel(self):
		source, _entry = self.produce_first_operation()
		card = self.make_corrective(source)
		self.assertEqual([(row.item_code, row.required_qty) for row in card.items], [(self.sfg, 4)])

		transfer = self.transfer(card)
		self.assertEqual((card.transferred_qty, card.items[0].custom_returnable_qty), (4, 4))
		self.complete(card, 4, day=2)
		name = corrective.make_manufacture_entry(card.name, submit=1)["name"]
		entry = frappe.get_doc("Stock Entry", name)
		self.assertEqual(entry.docstatus, 1)
		card.reload()
		self.assertEqual((card.manufactured_qty, card.items[0].custom_returnable_qty), (4, 0))

		entry.cancel()
		card.reload()
		self.assertRaisesRegex(frappe.ValidationError, transfer.name, card.cancel)
		transfer.reload().cancel()
		card.reload().cancel()
		self.assertEqual(card.docstatus, 2)

	def test_changing_for_quantity_keeps_the_cards_own_materials(self):
		source, _entry = self.produce_first_operation()
		card = self.make_corrective(source)
		# the form asks for the materials again when the quantity changes
		card.for_quantity = 3
		card.run_method("get_required_items")
		self.assertEqual([(row.item_code, row.required_qty) for row in card.items], [(self.sfg, 3)])
		card.save()
		self.assertEqual([(row.item_code, row.required_qty) for row in card.items], [(self.sfg, 3)])


class TestTools(ManufacturingFlow):
	def test_split_keeps_the_total(self):
		card = self.card()
		name = job_card_split.split(card.name, 4)["new_job_card"]
		card.reload()
		other = frappe.get_doc("Job Card", name)
		self.assertEqual((card.for_quantity, other.for_quantity), (4, 6))
		self.assertEqual((card.items[0].required_qty, other.items[0].required_qty), (4, 6))

	def test_sync_finds_nothing_on_a_healthy_card(self):
		card, _entry = self.produce_first_operation()
		before = card.as_dict()
		preview = job_card_sync.preview(card.name)
		self.assertEqual((preview["blockers"], preview["changes"]), ([], []))
		job_card_sync.apply(card.name, preview["preview_token"])
		card.reload()
		for fieldname in ("transferred_qty", "manufactured_qty", "status"):
			self.assertEqual(card.get(fieldname), before[fieldname])

	def test_sync_repairs_a_wrong_quantity(self):
		card, _entry = self.produce_first_operation()
		card.items[0].db_set("consumed_qty", 7)
		preview = job_card_sync.preview(card.name)
		self.assertEqual([row["field"] for row in preview["changes"]], ["consumed_qty"])
		job_card_sync.apply(card.name, preview["preview_token"])
		self.assertEqual(self.card().items[0].consumed_qty, 10)

	def test_edit_a_submitted_card_blocks_the_old_draft(self):
		card = self.card()
		self.transfer(card)
		self.complete(card, 10)
		draft = self.draft_manufacture(card)
		form = job_card_edit.load(card.name)
		self.assertTrue(form["allowed"], form["blocked"])
		result = job_card_edit.apply(
			card.name,
			{
				"modified": form["modified"],
				"reason": "counted again",
				"time_logs": [{"row_name": form["time_logs"][0]["row_name"], "completed_qty": 9}],
				"secondary_items": [],
			},
		)
		self.assertEqual((result["total_completed_qty"], result["process_loss_qty"]), (9, 1))
		self.assertEqual(result["draft_manufactures"], [draft.name])
		self.assertRaises(frappe.ValidationError, frappe.get_doc("Stock Entry", draft.name).submit)

	def test_repack_moves_stock_between_batches(self):
		source = make_stock_entry(
			item_code=self.rm,
			target=STORES,
			qty=1,
			basic_rate=100,
			batch_no=self.batch,
			use_serial_batch_fields=1,
		)
		other = self.make_batch()
		row = {
			"item_code": self.rm,
			"warehouse": STORES,
			"qty": 3,
			"from_batch": self.batch,
			"to_batch": other,
		}
		name = stock_entry_repack.create_repack(source.name, str(now_datetime()), None, [row])
		repack = frappe.get_doc("Stock Entry", name)
		repack.submit()
		self.assertEqual(get_batch_qty(other, STORES), 3)
		self.assertEqual(repack.total_incoming_value, repack.total_outgoing_value)

	def test_change_batch_of_a_work_order(self):
		card, entry = self.produce_first_operation()
		other = self.make_batch()
		result = batch_change.apply(self.work_order.name, self.rm, self.batch, other)
		self.assertFalse(result["ok"])
		make_stock_entry(
			item_code=self.rm,
			target=STORES,
			qty=20,
			basic_rate=100,
			batch_no=other,
			use_serial_batch_fields=1,
			posting_date=add_days(nowdate(), -2),
		)
		result = batch_change.apply(self.work_order.name, self.rm, self.batch, other, "wrong label")
		self.assertTrue(result["ok"], result)
		consumed = next(row for row in entry.reload().items if row.s_warehouse)
		self.assertEqual(consumed.batch_no, other)
		self.assertEqual((get_batch_qty(self.batch, STORES), get_batch_qty(other, STORES)), (50, 10))
		self.assertEqual(card.reload().items[0].consumed_qty, 10)

	def test_voucher_balances(self):
		self.produce_first_operation()
		voucher = consolidated_voucher.get_voucher(self.work_order.name)
		self.assertEqual(flt(voucher["gl_debit"], 2), flt(voucher["gl_credit"], 2))
		alias = consolidated_voucher.get_voucher_for_print_format(self.work_order.name)
		self.assertEqual(alias["espad_wo_accounting_voucher"]["gl_debit"], voucher["gl_debit"])

	def test_print_format_call_works_before_and_after_the_switch(self):
		template = "{{ frappe.call('espad_wo_accounting_voucher', work_order=name).espad_wo_accounting_voucher.se_count }}"
		self.produce_first_operation()
		self.assertEqual(frappe.render_template(template, {"name": self.work_order.name}), "2")
		self.enable()
		site_api = "erpnext_extensions.manufacturing_extension.tools.consolidated_voucher.run_site_api"
		with patch(site_api, return_value={"espad_wo_accounting_voucher": {"se_count": "site"}}) as run:
			result = frappe.render_template(template, {"name": self.work_order.name})
		self.assertEqual((result, run.call_count), ("site", 1))

	def test_batch_number_preview(self):
		if frappe.get_meta("Batch").has_field("custom_batch_no"):
			self.assertRegex(batch_naming.preview_batch_id(self.fg, "B"), r"^\d+-")


class TestDisassembly(ManufacturingFlow):
	def test_take_a_finished_good_apart(self):
		self.produce_first_operation()
		source = self.card(2)
		self.transfer(source)
		self.complete(source, 10, day=2)
		self.manufacture(source)

		card = frappe.get_doc(disassembly.create_card(source.name, self.rework))
		card.update({"finished_good": self.sfg, "for_quantity": 2, "target_warehouse": STORES})
		card.workstation = "_Test Workstation A"
		self.set_hour_rate(600)
		card.append("items", {"item_code": self.fg, "required_qty": 2, "source_warehouse": STORES})
		card.insert()
		self.assertEqual([(row.item_code, row.required_qty) for row in card.items], [(self.fg, 2)])

		transfer = self.transfer(card)
		self.assertEqual(card.items[0].transferred_qty, 2)
		self.complete(card, 2, day=3)
		entry = frappe.get_doc(disassembly.make_manufacture(card.name)["doc"]).insert()
		entry.submit()
		card.reload()
		self.assertEqual((card.manufactured_qty, card.items[0].consumed_qty), (2, 2))
		# one hour of the workstation, and only the value of the input besides
		self.assertEqual((entry.total_additional_costs, flt(entry.value_difference, 2)), (600, 600))
		self.assertTrue(all(row.has_corrective_cost for row in entry.additional_costs))
		self.assertEqual(self.work_order.reload().produced_qty, 10)
		self.assertRaises(frappe.ValidationError, source.reload().cancel)

		entry.cancel()
		transfer.reload().cancel()
		card.reload().cancel()


class TestCutover(ManufacturingFlow):
	def script(self, name, enabled=1):
		if not frappe.db.exists("Client Script", name):
			frappe.get_doc(
				{
					"doctype": "Client Script",
					"name": name,
					"dt": "Job Card",
					"enabled": enabled,
					"script": "//",
				}
			).insert(set_name=name)

	def test_apply_and_rollback_touch_only_live_scripts(self):
		self.enable()
		feature = next(row for row in FEATURES if len(row.client_scripts) > 1)
		live, off = feature.client_scripts[:2]
		self.script(live)
		self.script(off, enabled=0)

		result = cutover.apply([feature.key])
		row = next(row for row in result["features"] if row["key"] == feature.key)
		self.assertEqual((row["enabled"], row["live_scripts"]), (True, []))
		self.assertEqual(frappe.db.get_value("Client Script", live, "enabled"), 0)

		cutover.rollback([feature.key])
		self.assertEqual(frappe.db.get_value("Client Script", live, "enabled"), 1)
		self.assertEqual(frappe.db.get_value("Client Script", off, "enabled"), 0)
		self.assertRaises(frappe.ValidationError, cutover.apply, ["no_such_feature"])

	def test_only_system_manager(self):
		with self.set_user("Guest"):
			self.assertRaises(frappe.PermissionError, cutover.preview)


class TestSubcontractingAccounts(ManufacturingFlow):
	def test_receipt_takes_the_accounts_from_the_settings(self):
		make_subcontracted_items()
		make_raw_materials()
		make_service_items()
		make_bom_for_subcontracted_items()
		set_backflush_based_on("BOM")
		clearing, service = (
			create_account(
				account_name=f"MFX {name}", parent_account="Direct Expenses - _TC", company=COMPANY
			)
			for name in ("Clearing", "Service")
		)
		settings = frappe.get_doc(SETTINGS)
		settings.append(
			"subcontracting_accounts",
			{"company": COMPANY, "clearing_account": clearing, "service_account": service},
		)
		settings.save()

		order = get_subcontracting_order()
		materials = get_rm_items(order.supplied_items)
		details = make_stock_in_entry(rm_items=materials)
		make_stock_transfer_entry(
			sco_no=order.name, rm_items=materials, itemwise_details=copy.deepcopy(details)
		)
		receipt = make_subcontracting_receipt(order.name)
		receipt.save()
		receipt.submit()
		self.assertEqual({row.expense_account for row in receipt.items}, {clearing})
		self.assertEqual({row.service_expense_account for row in receipt.items}, {service})
		self.assertEqual({row.expense_account for row in receipt.supplied_items}, {clearing})


class TestDateChange(ManufacturingFlow):
	def setUp(self):
		if not frappe.db.exists("DocType", date_change.DOCTYPE):
			self.skipTest("The site has no Stock Transaction Date Change")
		super().setUp()

	def change(self, entry, days):
		return frappe.get_doc(
			{
				"doctype": date_change.DOCTYPE,
				"voucher_type": "Stock Entry",
				"voucher_no": entry.name,
				"new_posting_date": add_days(nowdate(), days),
				"reason": "wrong day",
			}
		).insert()

	def receive(self, item, qty):
		return make_stock_entry(item_code=item, target=STORES, qty=qty, basic_rate=100)

	def test_ledgers_follow_the_new_date(self):
		entry = self.receive(self.sfg, 5)
		change = self.change(entry, -3)
		self.assertEqual(str(change.current_posting_date), nowdate())
		result = date_change.apply(change.name)
		self.assertTrue(result["ok"], result)
		new_date = add_days(nowdate(), -3)
		self.assertEqual(str(entry.reload().posting_date), new_date)
		dates = frappe.get_all("Stock Ledger Entry", filters={"voucher_no": entry.name}, pluck="posting_date")
		self.assertEqual({str(value) for value in dates}, {new_date})
		self.assertEqual(change.reload().status, "Completed")
		self.assertRaises(frappe.ValidationError, date_change.apply, change.name)

	def test_a_change_that_leaves_negative_stock_is_refused(self):
		self.receive(self.sfg, 5)
		issue = make_stock_entry(item_code=self.sfg, source=STORES, qty=5)
		change = self.change(issue, -3)
		result = date_change.apply(change.name)
		self.assertFalse(result["ok"])
		self.assertEqual(str(issue.reload().posting_date), nowdate())
		self.assertEqual(change.reload().status, "Failed")
