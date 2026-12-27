# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Correction tools: balance walk, reposts, date and batch change, Job Card split and edit."""

from __future__ import annotations

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe

from erpnext_extensions.manufacturing_extension.tools import (
	batch_change,
	batch_naming,
	date_change,
	job_card_edit,
	job_card_split,
	ledger,
	stock_entry_repack,
	stock_entry_returns,
)

DAY_1, DAY_2, DAY_3 = (datetime(2026, 1, day, 8) for day in (1, 2, 3))


class Refused(Exception):
	pass


class Row(SimpleNamespace):
	def __getattr__(self, name):
		if name.startswith("__"):
			raise AttributeError(name)
		return None

	def get(self, name, default=None):
		value = getattr(self, name)
		return default if value is None else value

	def update(self, values):
		self.__dict__.update(values)

	def set(self, name, value):
		setattr(self, name, value)

	def precision(self, _fieldname):
		return 3


def refuse(message, *args, **kwargs):
	raise Refused(message)


def movement(qty, at, voucher="SE", **values):
	return frappe._dict(
		{"qty": qty, "posting_datetime": at, "creation": at, "voucher_no": voucher, "name": voucher, **values}
	)


class ToolTest(unittest.TestCase):
	def stub(self, module, translate=True, **names):
		"""Replace the module's ``frappe`` by one that holds ``names``; returns it."""
		fake = SimpleNamespace(**{"throw": refuse, "_dict": frappe._dict, "msgprint": MagicMock(), **names})
		patches = {"frappe": fake}
		if translate and hasattr(module, "_"):
			patches["_"] = lambda text: text
		if hasattr(module, "require"):
			patches["require"] = MagicMock()
		for name, value in patches.items():
			patcher = patch.object(module, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)
		return fake


class TestLedger(ToolTest):
	def test_shortfall_is_found_in_ledger_order(self):
		rows = [movement(-5, DAY_2, "OUT"), movement(5, DAY_1, "IN")]
		self.assertIsNone(ledger.find_shortfall(rows))
		rows = [movement(-5, DAY_1, "OUT"), movement(5, DAY_2, "IN")]
		self.assertEqual(ledger.find_shortfall(rows).voucher_no, "OUT")
		self.assertIsNone(ledger.find_shortfall(rows, opening=5))

	def test_float_noise_is_not_a_shortfall(self):
		rows = [movement(0.3, DAY_1), movement(-0.1, DAY_2), movement(-0.2, DAY_3)]
		self.assertIsNone(ledger.find_shortfall(rows))

	def test_one_repost_per_item_and_warehouse_from_its_own_start(self):
		reposts = []

		def new_doc(_doctype):
			doc = Row(name=f"RIV-{len(reposts) + 1}", flags=frappe._dict(), submit=MagicMock())
			reposts.append(doc)
			return doc

		after_commit = MagicMock()
		self.stub(ledger, new_doc=new_doc, db=SimpleNamespace(after_commit=after_commit))
		names = ledger.queue_reposts({("ITEM", "A"): DAY_1, ("ITEM", "B"): DAY_2}, "Company")
		self.assertEqual(names, ["RIV-1", "RIV-2"])
		self.assertEqual([doc.posting_date for doc in reposts], ["2026-01-01", "2026-01-02"])
		self.assertEqual({doc.based_on for doc in reposts}, {"Item and Warehouse"})
		after_commit.add.assert_called_once_with(ledger.start_reposting)


class TestDateChange(ToolTest):
	def apply(self, new):
		voucher = MagicMock(doctype="Stock Entry", company="Company", docstatus=1)
		voucher.name = "SE-1"
		voucher.posting_date, voucher.posting_time = DAY_2.date(), DAY_2.time()
		change = MagicMock(
			voucher_type="Stock Entry",
			voucher_no="SE-1",
			status="Pending",
			ignore_negative_stock_check=0,
			new_posting_date=new.date(),
			new_posting_time=new.time(),
		)
		self.stub(
			date_change,
			only_for=MagicMock(),
			get_doc=MagicMock(side_effect=[change, voucher]),
			db=SimpleNamespace(get_single_value=lambda *args: None),
		)
		entries = [
			frappe._dict(name="1", item_code="ITEM", warehouse="A"),
			frappe._dict(name="2", item_code="ITEM", warehouse="B"),
		]
		counts = dict.fromkeys(("sle_count", "gle_count", "bundle_count", "bundle_entry_count"), 0)
		with (
			patch.object(date_change, "get_ledger_entries", return_value=entries),
			patch.object(date_change, "find_negative_stock", return_value=[]),
			patch.object(date_change, "redate", return_value=counts),
			patch.object(date_change, "record_result"),
			patch.object(ledger, "check_freeze") as freeze,
			patch.object(ledger, "check_no_pending_repost"),
			patch.object(ledger, "queue_reposts", return_value=["RIV-1", "RIV-2"]) as queue,
		):
			result = date_change.apply("CHANGE-1")
		self.assertTrue(result["ok"])
		self.assertEqual(freeze.call_args.args[1], [DAY_2, new])
		return queue.call_args.args[0]

	def test_repost_starts_at_the_earlier_datetime_in_both_directions(self):
		for new, start in ((DAY_3, DAY_2), (DAY_1, DAY_1)):
			self.assertEqual(self.apply(new), {("ITEM", "A"): start, ("ITEM", "B"): start})

	def test_moving_a_receipt_later_leaves_a_shortage(self):
		rows = [
			movement(5, DAY_1, "OWN", item_code="ITEM", warehouse="A"),
			movement(-5, DAY_2, "OUT", item_code="ITEM", warehouse="A"),
		]
		errors = date_change.check_balances({}, rows, {"OWN"}, DAY_3, "{0} @ {1}")
		self.assertEqual(len(errors), 1)
		self.assertIn("ITEM @ A", errors[0])
		self.assertIn("OUT", errors[0])

	def test_same_and_future_datetimes_are_refused(self):
		self.stub(date_change)
		voucher = Row(posting_date=DAY_2.date(), posting_time=DAY_2.time())
		with patch.object(date_change, "now_datetime", return_value=DAY_2):
			for date in (DAY_2, DAY_3):
				with self.assertRaises(Refused):
					date_change.get_datetimes(voucher, Row(new_posting_date=date.date()))


class TestBatchChange(ToolTest):
	def test_moved_rows_count_for_the_new_batch_only(self):
		used = movement(-5, DAY_2, "SE-1", warehouse="A")
		history = {
			("OLD", "A"): [movement(5, DAY_1, "IN-1"), used],
			("NEW", "A"): [movement(4, DAY_1, "IN-2")],
		}
		self.assertEqual(batch_change.find_problems("OLD", ["A"], history, remove={"SE-1"}), [])
		problems = batch_change.find_problems("NEW", ["A"], history, add=[used])
		self.assertEqual(len(problems), 1)
		self.assertIn("NEW @ A", problems[0])

	def test_history_reads_bundles_and_legacy_rows(self):
		sql = MagicMock(return_value=[movement(1, DAY_1, batch_no="B", warehouse="A")])
		self.stub(batch_change, db=SimpleNamespace(sql=sql))
		self.assertEqual(list(batch_change.get_history(["B"], ["A"])), [("B", "A")])
		query, params = sql.call_args.args
		self.assertIn("tabSerial and Batch Entry", query)
		self.assertIn("ifnull(sle.serial_and_batch_bundle, '') = ''", query)
		self.assertEqual(params, {"batches": ("B",), "warehouses": ("A",)})


class TestBatchNaming(ToolTest):
	def batch(self, batch_id):
		return Row(item="ITEM", custom_batch_no="LOT", batch_id=batch_id)

	def test_counter_replaces_the_previewed_number_and_skips_used_names(self):
		self.stub(
			batch_naming,
			flags=frappe._dict(),
			db=SimpleNamespace(exists=lambda _doctype, name: name == "8-ITEM-LOT"),
		)
		doc = self.batch("3-ITEM-LOT")
		with (
			patch.object(batch_naming, "start_series"),
			patch.object(batch_naming, "getseries", side_effect=["8", "9"]),
		):
			batch_naming.set_batch_id(doc)
		self.assertEqual(doc.batch_id, "9-ITEM-LOT")

	def test_batch_numbers_ignore_higher_imported_ones(self):
		self.stub(batch_naming, db=SimpleNamespace(count=lambda _doctype: 12))
		self.assertEqual(batch_naming.get_first_number(), 12)

	def test_other_ids_are_kept(self):
		self.stub(batch_naming, flags=frappe._dict())
		for batch_id in ("LOT", "X-ITEM-LOT", "3-ITEM-LOT-2", None):
			doc = self.batch(batch_id)
			batch_naming.set_batch_id(doc)
			self.assertEqual(doc.batch_id, batch_id)


class TestJobCardSplit(ToolTest):
	def card(self, **values):
		return Row(**{"name": "JC-1", "docstatus": 0, "has_stock_entry": lambda: False, **values})

	def test_only_untouched_cards_can_be_split(self):
		exists = MagicMock(return_value=None)
		self.stub(job_card_split, db=SimpleNamespace(exists=exists))
		job_card_split.check_untouched(self.card())
		for values in (
			{"docstatus": 1},
			{"is_subcontracted": 1},
			{"time_logs": [1]},
			{"transferred_qty": 1},
			{"requested_qty": 1},
			{"has_stock_entry": lambda: True},
		):
			with self.assertRaises(Refused):
				job_card_split.check_untouched(self.card(**values))
		exists.return_value = "MR-1"
		with self.assertRaisesRegex(Refused, "already requested"):
			job_card_split.check_untouched(self.card())

	def test_remainder_starts_without_progress(self):
		doc = self.card(requested_qty=4, pending_qty=2, items=[1], time_logs=[1], scheduled_time_logs=[1])
		job_card_split.reset_progress(doc)
		self.assertEqual((doc.requested_qty, doc.pending_qty, doc.status), (0, 0, "Open"))
		self.assertEqual((doc.items, doc.time_logs, doc.scheduled_time_logs), ([], [], []))


class TestJobCardEdit(ToolTest):
	def setUp(self):
		self.stub(job_card_edit)
		patcher = patch.object(job_card_edit, "is_whole_number_uom", return_value=True)
		patcher.start()
		self.addCleanup(patcher.stop)

	def payload(self, **values):
		return {"modified": "x", "reason": "wrong count", "time_logs": [], "secondary_items": [], **values}

	def test_payload_outside_the_editor_is_refused(self):
		job_card_edit.read_payload(self.payload())
		for values in (
			{"for_quantity": 5},
			{"reason": "no"},
			{"time_logs": [{"row_name": "1", "from_time": "x"}]},
			{"secondary_items": [{"item_code": "A", "rate": 5}]},
		):
			with self.assertRaises(Refused):
				job_card_edit.read_payload(self.payload(**values))

	def test_time_rows_accept_only_known_rows_and_whole_numbers(self):
		doc = Row(time_logs=[Row(name="1", idx=1, employee="E", completed_qty=5)])
		self.assertEqual(
			job_card_edit.apply_time_rows(doc, [{"row_name": "1", "completed_qty": 4}]), (True, [])
		)
		self.assertEqual(doc.time_logs[0].completed_qty, 4)
		self.assertEqual(doc.time_logs[0].employee, "E")
		for row in (
			{"row_name": "2", "completed_qty": 4},
			{"row_name": "1", "completed_qty": 4.5},
			{"row_name": "1", "completed_qty": -1},
			{"row_name": "1", "completed_qty": "nan"},
			{"row_name": "1", "completed_qty": 4, "employee": ""},
		):
			with self.assertRaises(Refused):
				job_card_edit.apply_time_rows(doc, [row])

	def test_ambiguous_bom_row_must_be_chosen(self):
		bom_rows = [frappe._dict(name=name, item_code="A", secondary_item_type="Scrap") for name in "XY"]
		with self.assertRaises(Refused):
			job_card_edit.find_bom_row({}, None, "A", "Scrap", bom_rows)
		chosen = {"bom_secondary_item": "Y"}
		self.assertEqual(job_card_edit.find_bom_row(chosen, None, "A", "Scrap", bom_rows), "Y")
		self.assertEqual(job_card_edit.find_bom_row({}, None, "A", "Scrap", bom_rows[:1]), "X")

	def test_own_quantities_are_left_out_only_during_the_checks(self):
		class Card:
			name, work_order, operation_id = "JC-1", "WO-1", "OP-1"

			def get_current_operation_data(self):
				return "core"

		get_all = MagicMock(return_value="others")
		self.stub(job_card_edit, get_all=get_all)
		card = Card()
		with job_card_edit.own_submission_excluded(card):
			self.assertEqual(card.get_current_operation_data(), "others")
		self.assertEqual(get_all.call_args.kwargs["filters"]["name"], ("!=", "JC-1"))
		self.assertEqual(card.get_current_operation_data(), "core")


class TestReturns(ToolTest):
	def get_rows(self, returned):
		issued = [
			Row(item_code="A", s_warehouse="W", batch_no="B", transfer_qty=10, conversion_factor=5),
			Row(item_code="A", s_warehouse="W", batch_no="B", transfer_qty=10, conversion_factor=5),
			Row(item_code="A", t_warehouse="W", batch_no="B", transfer_qty=10, conversion_factor=1),
		]
		doc = MagicMock(docstatus=1, items=issued)
		self.stub(stock_entry_returns, get_doc=lambda *args: doc)
		with (
			patch.object(stock_entry_returns, "get_returned_qty", return_value=returned),
			patch.object(stock_entry_returns, "get_copied_fields", return_value=["item_code", "uom"]),
		):
			return stock_entry_returns.get_returnable_rows("SE-1")

	def test_only_the_remainder_is_offered_in_the_row_uom(self):
		rows = self.get_rows({("A", "B"): 15})
		self.assertEqual([(row["qty"], row["transfer_qty"]) for row in rows], [(1, 5)])
		self.assertEqual(rows[0]["t_warehouse"], "W")
		self.assertEqual(len(self.get_rows({})), 2)
		self.assertEqual(self.get_rows({("A", "B"): 20}), [])

	def test_batches_come_from_the_bundle_when_the_row_has_none(self):
		row = Row(serial_and_batch_bundle="SBB", transfer_qty=7)
		batches = {"SBB": {"B1": 3, "B2": 4}}
		self.assertEqual(stock_entry_returns.split_by_batch(row, batches), [("B1", 3), ("B2", 4)])


class TestRepack(ToolTest):
	def add(self, **values):
		items = []
		repack = SimpleNamespace(append=lambda _table, row: items.append(row))
		row = {"item_code": "A", "warehouse": "W", "from_batch": "B1", "to_batch": "B2", "qty": 2, **values}
		self.stub(stock_entry_repack, get_cached_value=lambda *args: "Nos")
		stock_entry_repack.add_rows(repack, frappe._dict(row), "D", 1)
		return items

	def test_stock_moves_from_one_batch_to_the_other(self):
		outgoing, incoming = self.add()
		self.assertEqual((outgoing["s_warehouse"], outgoing["batch_no"]), ("W", "B1"))
		self.assertEqual((incoming["t_warehouse"], incoming["batch_no"]), ("W", "B2"))
		self.assertEqual(incoming["is_finished_item"], 1)
		for values in ({"qty": 0}, {"from_batch": "B2"}, {"from_batch": None}):
			with self.assertRaises(Refused):
				self.add(**values)


if __name__ == "__main__":
	unittest.main()
