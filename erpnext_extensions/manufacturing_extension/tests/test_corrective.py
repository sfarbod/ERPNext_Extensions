# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Corrective Job Cards: material protection, sequence limit, cost limit and entry checks."""

from __future__ import annotations

import sys
import unittest
from datetime import date, time
from types import ModuleType
from unittest.mock import MagicMock, patch

import frappe

from erpnext_extensions.manufacturing_extension.corrective import (
	cards,
	costs,
	entries,
	events,
	movements,
	previous_operations,
	required_items,
)

MODULE = "erpnext_extensions.manufacturing_extension.corrective"


class Row(frappe._dict):
	"""A child row or document with only the attributes a test needs."""

	@property
	def items(self):
		return self["items"]

	@property
	def meta(self):
		return MagicMock(has_field=lambda _fieldname: True)

	def set(self, key, value):
		self[key] = value

	def precision(self, _fieldname):
		return 2


def _throw(message, *_args, **_kwargs):
	raise frappe.ValidationError(message)


class CorrectiveTestCase(unittest.TestCase):
	def setUp(self):
		self.start(patch.object(frappe, "throw", side_effect=_throw))
		self.start(patch.object(cards, "is_whole_number_uom", return_value=False))

	def start(self, patcher):
		mocked = patcher.start()
		self.addCleanup(patcher.stop)
		return mocked


def _card(**values):
	card = Row(
		name="CARD",
		docstatus=1,
		work_order="WO",
		company="COMPANY",
		is_corrective_job_card=1,
		custom_disassembly_job_card=0,
		for_job_card="SOURCE",
		finished_good="SEMI",
		for_quantity=10,
		pending_qty=0,
		total_completed_qty=10,
		process_loss_qty=0,
		wip_warehouse="WIP",
		target_warehouse="DONE",
		track_semi_finished_goods=1,
		secondary_items=[],
	)
	card["items"] = [
		Row(name="R1", item_code="SEMI", required_qty=10),
		Row(name="R2", item_code="GLUE", required_qty=2),
	]
	card.update(values)
	return card


class TestRequiredItems(CorrectiveTestCase):
	def _patched_class(self):
		calls = []

		class JobCard:
			def set_required_items(self):
				calls.append("items")

			def get_previous_operations(self):
				return [frappe._dict(name="OP1", manufactured_qty=5)]

		module = ModuleType("erpnext.manufacturing.doctype.job_card.job_card")
		module.JobCard = JobCard
		names = module.__name__.split(".")
		parents = {".".join(names[:i]): ModuleType(".".join(names[:i])) for i in range(1, len(names))}
		with patch.dict(sys.modules, {**parents, module.__name__: module}):
			required_items.apply_patch()
			first = JobCard.set_required_items
			required_items.apply_patch()
		self.assertIs(JobCard.set_required_items, first)
		return JobCard, calls

	def _run(self, card, enabled):
		job_card, calls = self._patched_class()
		with (
			patch.object(required_items, "is_enabled", side_effect=lambda key: key in enabled),
			patch.object(cards, "operation_outputs", return_value={"SEMI"}),
		):
			job_card.set_required_items(card)
		return calls

	def test_corrective_card_keeps_its_rows(self):
		card = _card(for_quantity=4)
		self.assertEqual(self._run(card, {"corrective"}), [])
		self.assertEqual([(r.item_code, r.required_qty) for r in card.items], [("SEMI", 4), ("GLUE", 2)])

	def test_disassembly_card_is_left_untouched(self):
		card = _card(custom_disassembly_job_card=1, for_quantity=4)
		self.assertEqual(self._run(card, {"disassembly"}), [])
		self.assertEqual(card.items[0].required_qty, 10)

	def test_core_runs_for_other_cards_and_disabled_features(self):
		everything = {"corrective", "disassembly"}
		self.assertEqual(self._run(_card(is_corrective_job_card=0), everything), ["items"])
		self.assertEqual(self._run(_card(for_job_card=None), everything), ["items"])
		self.assertEqual(self._run(_card(finished_good=None), everything), ["items"])
		self.assertEqual(self._run(_card(), {"disassembly"}), ["items"])
		self.assertEqual(self._run(_card(custom_disassembly_job_card=1), {"corrective"}), ["items"])

	def test_rework_is_added_only_for_normal_cards(self):
		job_card, _calls = self._patched_class()
		add = self.start(patch.object(previous_operations, "add_rework_output"))
		with patch.object(required_items, "is_enabled", return_value=True):
			job_card.get_previous_operations(_card())
			add.assert_not_called()
			job_card.get_previous_operations(_card(is_corrective_job_card=0))
			add.assert_called_once()
		with patch.object(required_items, "is_enabled", return_value=False):
			job_card.get_previous_operations(_card(is_corrective_job_card=0))
			add.assert_called_once()


class TestPreviousOperations(CorrectiveTestCase):
	def test_change_is_converted_to_the_current_operations_unit(self):
		operations = [frappe._dict(name="OP1", output_qty=1000, manufactured_qty=90.0)]

		def convert(rows, fields):
			for row in rows:
				for fieldname in fields:
					row[fieldname] = row[fieldname] * 100 / row.output_qty

		card = Row(work_order="WO", convert_to_current_operation_qty=convert)
		with patch.object(previous_operations, "net_rework_output", return_value={"OP1": 50.0}):
			previous_operations.add_rework_output(card, operations)
		# 90 is already converted by core; 50 of 1000 is 5 of 100
		self.assertEqual(operations[0].manufactured_qty, 95.0)

	def test_rejects_sent_for_rework_are_not_deducted(self):
		def row(**values):
			return frappe._dict(
				{"job_card": "CARD", "item_code": "SEMI", "is_return": 0, "is_finished_item": 0, **values}
			)

		transfer = "Material Transfer for Manufacture"
		rows = [
			row(purpose=transfer, transfer_qty=6, s_warehouse="GOOD", t_warehouse="WIP"),
			row(purpose=transfer, transfer_qty=1, s_warehouse="WIP", t_warehouse="GOOD", is_return=1),
			row(purpose=transfer, transfer_qty=4, s_warehouse="REJECT", t_warehouse="WIP"),
			row(purpose="Manufacture", transfer_qty=9, s_warehouse="WIP", t_warehouse=None),
			row(purpose="Manufacture", transfer_qty=8, is_finished_item=1, t_warehouse="GOOD"),
			row(purpose=transfer, transfer_qty=3, item_code="GLUE", s_warehouse="GOOD", t_warehouse="WIP"),
		]
		rework = frappe._dict(name="CARD", finished_good="SEMI", operation_id="OP1", source_card="SOURCE")
		with (
			patch.object(previous_operations, "_posted_reworks", return_value={"CARD": rework}),
			patch.object(
				previous_operations, "_reject_warehouses", return_value={("SOURCE", "SEMI", "REJECT")}
			),
			patch.object(previous_operations, "_finished_good_rows", return_value=rows),
		):
			self.assertEqual(previous_operations.net_rework_output("WO", ["OP1"]), {"OP1": 3.0})


class TestCorrectiveCost(CorrectiveTestCase):
	def _limit(self, amounts, unbooked, setting=1):
		rows = [Row(amount=a, base_amount=a, exchange_rate=1, has_corrective_cost=1) for a in amounts]
		other = Row(amount=7, base_amount=7, has_corrective_cost=0)
		entry = Row(work_order="WO", additional_costs=[other, *rows])
		entry.remove = entry.additional_costs.remove
		with (
			patch.object(costs.frappe, "db", MagicMock(get_single_value=MagicMock(return_value=setting))),
			patch.object(costs, "_unbooked_cost", return_value=unbooked),
		):
			costs.limit_to_unbooked_cost(entry)
		return [row.amount for row in entry.additional_costs]

	def test_cost_not_yet_booked_is_kept(self):
		self.assertEqual(self._limit([30, 70], 100), [7, 30, 70])

	def test_rounding_of_the_components_is_not_an_excess(self):
		self.assertEqual(self._limit([33.34, 66.67], 100.006), [7, 33.34, 66.67])

	def test_share_taken_by_a_finished_good_is_not_booked_again(self):
		self.assertEqual(self._limit([30, 70], 40), [7, 12, 28])

	def test_rows_are_dropped_when_all_cost_is_booked(self):
		self.assertEqual(self._limit([30, 70], 0), [7])

	def test_core_does_not_book_it_when_the_setting_is_off(self):
		self.assertEqual(self._limit([30, 70], 0, setting=0), [7, 30, 70])


class TestCardRules(CorrectiveTestCase):
	def test_quantities_must_match_the_input(self):
		cards.check_quantities(_card(), 10, "SEMI")
		cards.check_quantities(_card(total_completed_qty=8, process_loss_qty=2), 10, "SEMI")
		for values, received in (
			({"total_completed_qty": 0, "process_loss_qty": 10}, 10),
			({"total_completed_qty": 8}, 10),
			({"pending_qty": 1}, 10),
			({}, 9),
		):
			with self.subTest(values=values, received=received), self.assertRaises(frappe.ValidationError):
				cards.check_quantities(_card(**values), received, "SEMI")

	def test_rejects_cannot_exceed_the_loss(self):
		scrap = [Row(item_code="SEMI", secondary_item_type="Scrap", stock_qty=3)]
		with self.assertRaises(frappe.ValidationError):
			cards.check_quantities(
				_card(total_completed_qty=8, process_loss_qty=2, secondary_items=scrap), 10, "SEMI"
			)

	def test_quantity_must_be_a_positive_number(self):
		for value in (0, -1, float("nan"), float("inf")):
			with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
				cards.positive_qty(value, "Nos")

	def test_one_operation_output_is_the_main_input(self):
		with patch.object(cards, "operation_outputs", return_value={"SEMI", "OTHER"}):
			self.assertEqual(cards.main_input(_card()), "SEMI")
			with self.assertRaises(frappe.ValidationError):
				cards.main_input(_card(items=[Row(item_code="GLUE")]))

	def test_stale_form_does_not_overwrite_counters(self):
		stored = _card(transferred_qty=10, manufactured_qty=3)
		stored["items"] = [Row(name="R1", transferred_qty=10, consumed_qty=4, custom_issued_qty=11)]
		card = _card(transferred_qty=0, manufactured_qty=0, get_doc_before_save=lambda: stored)
		cards.keep_stored_counters(card)
		self.assertEqual((card.transferred_qty, card.manufactured_qty), (10, 3))
		first, second = card.items
		self.assertEqual((first.transferred_qty, first.consumed_qty, first.custom_issued_qty), (10, 4, 11))
		self.assertEqual(second.transferred_qty, 0)


class TestBalance(CorrectiveTestCase):
	def _row(self, **values):
		return frappe._dict(
			{
				"stock_entry": "STE",
				"purpose": "Material Transfer for Manufacture",
				"is_return": 0,
				"posting_date": date(2026, 1, 1),
				"posting_time": time(8, 0),
				"job_card_item": "R1",
				"item_code": "SEMI",
				"transfer_qty": 10,
				"stock_uom": "Nos",
				"s_warehouse": "STORE",
				"t_warehouse": "WIP",
				"batch_no": "B1",
				**values,
			}
		)

	def _balance(self, rows):
		with (
			patch.object(movements, "posted_rows", return_value=rows),
			patch.object(movements, "load_bundles", return_value={}),
		):
			return movements.material_balance(_card())

	def test_transfers_returns_and_consumption_are_netted(self):
		back = {"is_return": 1, "s_warehouse": "WIP", "t_warehouse": "STORE", "transfer_qty": 3}
		used = {"purpose": "Manufacture", "s_warehouse": "WIP", "t_warehouse": None, "transfer_qty": 5}
		output = {"purpose": "Manufacture", "s_warehouse": None, "t_warehouse": "DONE", "job_card_item": None}
		balance = self._balance(
			[self._row(), self._row(**back), self._row(**used), self._row(**output, posting_time=time(9, 0))]
		)
		self.assertEqual(balance.remaining(), {("R1", "SEMI", "B1"): 2})
		self.assertEqual(balance.of_item("SEMI"), 2)
		self.assertEqual(balance.latest.hour, 9)

	def test_foreign_rows_and_negative_balances_are_refused(self):
		back = {"is_return": 1, "s_warehouse": "WIP", "t_warehouse": "STORE", "transfer_qty": 11}
		for rows in ([self._row(job_card_item="R2")], [self._row(), self._row(**back)]):
			with self.assertRaises(frappe.ValidationError):
				self._balance(rows)

	def test_direction_rules(self):
		self.assertEqual(movements._direction(self._row(), "WIP"), 1)
		self.assertEqual(
			movements._direction(self._row(is_return=1, s_warehouse="WIP", t_warehouse="STORE"), "WIP"), -1
		)
		self.assertEqual(
			movements._direction(
				self._row(purpose="Manufacture", s_warehouse="WIP", t_warehouse=None), "WIP"
			),
			-1,
		)
		with self.assertRaises(frappe.ValidationError):
			movements._direction(self._row(t_warehouse="OTHER"), "WIP")

	def test_bundle_must_match_the_row(self):
		bundle = {
			"BUNDLE": frappe._dict(
				item_code="SEMI",
				is_cancelled=0,
				rows=[frappe._dict(batch_no="B1", qty=-4), frappe._dict(batch_no="B2", qty=-6)],
			)
		}
		row = self._row(batch_no=None, serial_and_batch_bundle="BUNDLE")
		self.assertEqual(movements.split_batches(row, bundle), [("B1", 4.0), ("B2", 6.0)])
		with self.assertRaises(frappe.ValidationError):
			movements.split_batches(self._row(serial_and_batch_bundle="BUNDLE"), bundle)
		with self.assertRaises(frappe.ValidationError):
			movements.split_batches(self._row(batch_no=None, serial_and_batch_bundle="GONE"), bundle)


class TestEvents(CorrectiveTestCase):
	def test_quality_rule_link_is_removed_when_inspection_fails(self):
		card = _card(validate_inspection=MagicMock(side_effect=frappe.ValidationError))
		with (
			patch.object(events, "main_input", return_value="SEMI"),
			patch.object(events, "material_balance"),
			patch.object(events, "check_quantities"),
			patch.object(events.frappe, "db", MagicMock(get_value=MagicMock(return_value="OP1"))),
			self.assertRaises(frappe.ValidationError),
		):
			events.job_card_before_submit(card)
		self.assertIsNone(card.operation_id)

	def test_entry_is_checked_once_per_action(self):
		card = _card()
		check = self.start(patch.object(events, "validate_entry"))
		self.start(patch.object(events, "card_of_entry", return_value=card))
		draft, submitted = frappe._dict(docstatus=0), frappe._dict(docstatus=1)
		events.stock_entry_validate(draft)
		check.assert_called_once_with(draft, card, submitting=False)
		check.reset_mock()
		events.stock_entry_validate(submitted)
		events.stock_entry_before_submit(submitted)
		check.assert_called_once_with(submitted, card, submitting=True)

	def test_balance_is_written_for_corrective_cards_only(self):
		write = self.start(patch.object(events, "write_material_balance"))
		entry = frappe._dict(purpose="Manufacture", job_card="CARD")
		for header, calls in ((_card(custom_disassembly_job_card=1), 0), (None, 0), (_card(), 1)):
			with patch.object(events, "job_card_header", return_value=header):
				events.stock_entry_on_submit(entry)
			self.assertEqual(write.call_count, calls)

	def test_scrap_may_carry_the_input_or_the_new_batch(self):
		card, items = _card(), {"SEMI": frappe._dict(has_batch_no=1)}
		requested = {("R1", "SEMI", "OLD"): 10}
		good = (Row(item_code="SEMI", is_finished_item=1), [("NEW", 8)])

		def check(scrap_batch):
			scrap = (Row(item_code="SEMI", secondary_item_type="Scrap"), [(scrap_batch, 2)])
			with patch.object(entries, "find_output_batch", return_value="OLD"):
				entries._check_output_batches(card, "SEMI", items, requested, [good, scrap])

		check("OLD")
		check("NEW")
		with self.assertRaises(frappe.ValidationError):
			check("UNKNOWN")


if __name__ == "__main__":
	unittest.main()
