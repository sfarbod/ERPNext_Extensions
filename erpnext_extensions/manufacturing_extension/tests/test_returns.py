# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Component returns: what is left in WIP, who may return it, and the header quantity."""

from __future__ import annotations

import sys
import unittest
from datetime import date, datetime, time
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe

from erpnext_extensions.manufacturing_extension.returns import api, header, standing

TRANSFER = "Material Transfer for Manufacture"


def _posted(**values):
	return frappe._dict(
		{
			"job_card": "CARD",
			"purpose": TRANSFER,
			"is_return": 0,
			"posting_date": date(2026, 1, 1),
			"posting_time": time(8, 0),
			"job_card_item": "R1",
			"item_code": "ITEM",
			"transfer_qty": 10,
			"stock_uom": "Kg",
			"s_warehouse": "STORE",
			"t_warehouse": "WIP",
			"batch_no": "B1",
			**values,
		}
	)


def _used(**values):
	return _posted(**{"purpose": "Manufacture", "s_warehouse": "WIP", "t_warehouse": None, **values})


def _throw(message, *_args, **_kwargs):
	raise frappe.ValidationError(message)


class TestStanding(unittest.TestCase):
	def _standing(self, rows, bundles=None):
		with (
			patch.object(standing, "_posted_rows", return_value=rows),
			patch.object(standing, "load_bundles", return_value=bundles or {}),
		):
			return {(s.job_card_item, s.batch_no): s.qty for s in standing.standing_in_wip(["CARD"])}

	def test_issue_less_return_and_consumption(self):
		rows = [
			_posted(),
			_posted(is_return=1, transfer_qty=2, s_warehouse="WIP", t_warehouse="STORE"),
			_used(transfer_qty=5),
		]
		self.assertEqual(self._standing(rows), {("R1", "B1"): 3})

	def test_consumption_is_taken_from_its_own_batch(self):
		rows = [_posted(), _posted(batch_no="B2"), _used(batch_no="B2")]
		self.assertEqual(self._standing(rows), {("R1", "B1"): 10})

	def test_batches_named_only_in_a_bundle(self):
		bundles = {
			"BUNDLE": {"rows": [frappe._dict(batch_no="B1", qty=-4), frappe._dict(batch_no="B2", qty=-3)]}
		}
		rows = [_posted(), _posted(batch_no="B2"), _used(batch_no=None, serial_and_batch_bundle="BUNDLE")]
		self.assertEqual(self._standing(rows, bundles), {("R1", "B1"): 6, ("R1", "B2"): 7})

	def test_consumption_without_a_row_link_still_counts(self):
		rows = [_posted(), _used(job_card_item=None, batch_no=None, transfer_qty=4)]
		self.assertEqual(self._standing(rows), {("R1", "B1"): 6})

	def test_latest_issue_time_is_kept(self):
		rows = [_posted(posting_time=time(9, 0)), _posted()]
		with (
			patch.object(standing, "_posted_rows", return_value=rows),
			patch.object(standing, "load_bundles", return_value={}),
		):
			(left,) = standing.standing_in_wip(["CARD"])
		self.assertEqual((left.qty, left.issued_on), (20, datetime(2026, 1, 1, 9, 0)))


class TestHeader(unittest.TestCase):
	def _qty(self, rows, returned, **values):
		card = SimpleNamespace(
			**{
				"transferred_qty": 100,
				"for_quantity": 100,
				"manufactured_qty": 0,
				"get_consumed_process_loss": lambda: 0,
				"items": [
					frappe._dict(name=name, transferred_qty=transferred, required_qty=required)
					for name, transferred, required in rows
				],
				**values,
			}
		)
		with patch.object(header.frappe, "get_precision", return_value=3):
			return header.returned_fg_qty(card, returned)

	def test_full_return_clears_the_header(self):
		self.assertEqual(self._qty([("R1", 50, 50), ("R2", 10, 10)], {"R1": 50, "R2": 10}), 100)

	def test_surplus_return_keeps_the_header(self):
		self.assertEqual(self._qty([("R1", 60, 50)], {"R1": 10}), 0)

	def test_one_missing_component_uncovers_its_share(self):
		self.assertEqual(self._qty([("R1", 50, 50), ("R2", 10, 10)], {"R2": 4}), 40)

	def test_units_already_made_are_never_given_back(self):
		rows = [("R1", 50, 50)]
		self.assertEqual(self._qty(rows, {"R1": 5}, manufactured_qty=100), 0)
		self.assertEqual(self._qty(rows, {"R1": 20}, manufactured_qty=60), 40)
		self.assertEqual(self._qty(rows, {"R1": 20}, manufactured_qty=70), 30)

	def test_never_more_than_core_allows(self):
		# core: transferred header × returned ÷ transferred of the row
		self.assertEqual(self._qty([("R1", 50, 100)], {"R1": 25}), 50)

	def test_substitute_without_a_plan(self):
		rows = [("PLAN", 0, 50), ("SUBSTITUTE", 50, 0)]
		self.assertEqual(self._qty(rows, {"SUBSTITUTE": 25}), 50)


class TestReturnSelected(unittest.TestCase):
	def setUp(self):
		patcher = patch.object(frappe, "throw", side_effect=_throw)
		patcher.start()
		self.addCleanup(patcher.stop)

	def _standing(self, card, qty, hour):
		return standing.Standing(
			job_card=card,
			job_card_item=f"{card}-R1",
			item_code="ITEM",
			batch_no="B1",
			warehouse="WIP",
			qty=qty,
			issued_on=datetime(2026, 1, 1, hour),
		)

	def test_stock_belongs_to_the_latest_issue_first(self):
		early, late = self._standing("EARLY", 10, 8), self._standing("LATE", 6, 9)
		key = ("ITEM", "B1", "WIP")
		with patch.object(api, "_physical_qty", return_value=8):
			available, physical = api._allocate_physical_stock([early, late], {key})
		self.assertEqual((available[late.key], available[early.key], physical[key]), (6, 2, 8))
		api._check_available(early.key, 2, early, available, physical)
		with self.assertRaises(frappe.ValidationError):
			api._check_available(early.key, 3, early, available, physical)

	def test_unknown_row_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			api._check_available(("CARD", "R1", "ITEM", "B1", "WIP"), 1, None, {}, {})

	def test_repeated_rows_are_added_up(self):
		row = {"job_card": "C", "job_card_item": "R", "item_code": "I", "warehouse": "W", "qty": 2}
		with patch.object(api.frappe, "parse_json", side_effect=lambda rows: rows):
			wanted = api._wanted_quantities([row, {**row, "qty": 3}])
			self.assertEqual(dict(wanted), {("C", "R", "I", "", "W"): 5})
			with self.assertRaises(frappe.ValidationError):
				api._wanted_quantities([{**row, "job_card": None}])

	def test_posting_never_precedes_the_issue(self):
		picks = [(self._standing("CARD", 1, 9), 1)]
		card = frappe._dict(name="CARD", actual_end_date=datetime(2026, 1, 1, 7))
		self.assertEqual(api._posting_time(card, picks, "job_card", None), datetime(2026, 1, 1, 9))
		card.actual_end_date = datetime(2026, 1, 1, 12)
		self.assertEqual(api._posting_time(card, picks, "job_card", None), datetime(2026, 1, 1, 12))
		with self.assertRaises(frappe.ValidationError):
			api._posting_time(card, picks, "manual", "2026-01-01 08:00:00")

	def test_only_cards_core_accepts(self):
		card = frappe._dict(name="CARD", work_order="WO", docstatus=0)
		for docstatus, status, accepted in (
			(0, "In Process", True),
			(0, "Stopped", False),
			(1, "In Process", False),
			(1, "Completed", True),
			(1, "Closed", True),
			(2, "In Process", False),
		):
			card.docstatus = docstatus
			with self.subTest(docstatus=docstatus, status=status):
				with patch.object(api.frappe, "db", SimpleNamespace(get_value=lambda *_a, s=status: s)):
					if accepted:
						api._check_card(card)
					else:
						self.assertRaises(frappe.ValidationError, api._check_card, card)

	def test_creating_needs_permission(self):
		with (
			patch.object(api, "require"),
			patch.object(api.frappe, "has_permission", side_effect=frappe.PermissionError) as check,
			patch.object(api, "standing_in_wip") as read,
			self.assertRaises(frappe.PermissionError),
		):
			api.return_selected(rows=[], target_warehouse="STORE")
		check.assert_called_once_with("Stock Entry", "create", throw=True)
		read.assert_not_called()


class TestOverride(unittest.TestCase):
	def test_feature_on_uses_the_app(self):
		with (
			patch.object(api, "is_enabled", return_value=True),
			patch.object(api, "return_selected", return_value={"entries": []}) as run,
			patch.object(api, "run_site_api") as site,
		):
			self.assertEqual(api.wip_return_selected([{}], "STORE", 1), {"entries": []})
		self.assertEqual(run.call_args.kwargs["posting_mode"], "job_card")
		site.assert_not_called()

	def test_feature_off_runs_the_site_script(self):
		utils = ModuleType("frappe.core.doctype.server_script.server_script_utils")
		utils.get_server_script_map = lambda: {"_api": {"wip_return_selected": "A Script"}}
		handler = ModuleType("frappe.handler")
		handler.run_server_script = MagicMock(return_value="done")
		with (
			patch.dict(sys.modules, {utils.__name__: utils, handler.__name__: handler}),
			patch.object(api, "is_enabled", return_value=False),
		):
			self.assertEqual(api.wip_return_selected(), "done")
			handler.run_server_script.assert_called_once_with("A Script")
			utils.get_server_script_map = lambda: {}
			with (
				patch.object(frappe, "throw", side_effect=_throw),
				self.assertRaises(frappe.ValidationError),
			):
				api.wip_return_selected()


if __name__ == "__main__":
	unittest.main()
