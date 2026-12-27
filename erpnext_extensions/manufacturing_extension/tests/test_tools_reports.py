# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Workbook, consolidated voucher and material sync, on small in-memory documents."""

from __future__ import annotations

import base64
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from erpnext_extensions.manufacturing_extension.tools import (
	consolidated_voucher,
	job_card_sync,
	stock_entry_export,
)

PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


class TestWorkbook(unittest.TestCase):
	def build(self, **sheet):
		from openpyxl import load_workbook

		content = stock_entry_export.build_workbook([{"name": "Sheet", "cells": [], **sheet}])
		return load_workbook(BytesIO(content), rich_text=True).worksheets[0]

	def cell(self, **values):
		return {"r": 1, "c": 1, "r2": 1, "c2": 1, "h_align": "right", "v_align": "center", **values}

	def test_text_is_never_a_formula(self):
		sheet = self.build(cells=[self.cell(text="=1+1\x01")])
		self.assertEqual((sheet["A1"].value, sheet["A1"].data_type), ("=1+1", "s"))

	def test_numbers_and_rich_text(self):
		rich = [{"text": "a", "font": {"bold": True}}, {"text": "b", "font": {"color": "FFFF0000"}}]
		sheet = self.build(
			cells=[
				self.cell(number=1234.5, num_format="#,##0.0"),
				self.cell(r=2, r2=2, rich=rich),
			]
		)
		self.assertEqual((sheet["A1"].value, sheet["A1"].number_format), (1234.5, "#,##0.0"))
		self.assertEqual(str(sheet["A2"].value), "ab")

	def test_merged_cells_keep_their_outer_border(self):
		from openpyxl import Workbook

		side = {"style": "thin", "color": "FF000000"}
		border = dict.fromkeys(("top", "bottom", "left", "right"), side)
		# not read back from a file: openpyxl's reader rewrites the borders of merged cells
		sheet = Workbook().active
		stock_entry_export.write_cell(sheet, self.cell(r2=2, c2=2, text="x", border=border))
		self.assertEqual([str(area) for area in sheet.merged_cells.ranges], ["A1:B2"])
		# right to left: column A is the right edge
		self.assertEqual(sheet["A1"].border.right.style, "thin")
		self.assertEqual(sheet["B2"].border.left.style, "thin")
		self.assertEqual(sheet["B2"].border.bottom.style, "thin")

	def test_page_setup_sizes_and_image(self):
		image = {"base64": PIXEL, "col": 1, "row": 1, "width": 10, "height": 10}
		sheet = self.build(widths=[12], heights=[None, 30], title_rows=[1, 2], images=[image])
		self.assertTrue(sheet.sheet_view.rightToLeft)
		self.assertEqual(sheet.page_setup.orientation, "landscape")
		self.assertTrue(sheet.sheet_properties.pageSetUpPr.fitToPage)
		self.assertEqual(sheet.print_title_rows, "$1:$2")
		self.assertEqual(sheet.row_dimensions[2].height, 30)
		self.assertEqual(len(sheet._images), 1)

	def test_a_broken_image_is_left_out(self):
		broken = {"base64": base64.b64encode(b"none").decode(), "col": 1, "row": 1, "width": 1, "height": 1}
		self.assertEqual(self.build(images=[broken])._images, [])


def make_voucher(entry, stock_rows, gl_rows, finished=None, costs=None):
	voucher = object.__new__(consolidated_voucher.ConsolidatedVoucher)
	voucher.work_order = frappe._dict(name="WO", production_item="FG", wip_warehouse="WIP")
	voucher.lines, voucher.gl_diffs = [], []
	voucher.entries = [frappe._dict(entry, name="SE", posting_date="2026-01-01")]
	voucher.stock_rows = {"SE": [frappe._dict(row) for row in stock_rows]}
	voucher.gl_rows = {"SE": [frappe._dict(row) for row in gl_rows]}
	voucher.details = {"FG-ROW": finished} if finished else {}
	voucher.finished = {"SE": finished} if finished else {}
	voucher.costs = {"SE": costs} if costs else {}
	voucher.warehouse_account = {"Stores": "Raw", "WIP": "Wip", "Finished": "Finished"}
	voucher.category = {"Stores": "store", "WIP": "wip", "Finished": "fg"}
	voucher.accounts = {
		name: frappe._dict(account_number=number, account_name=name, account_type=account_type)
		for name, number, account_type in (
			("Raw", "1", "Stock"),
			("Wip", "2", "Stock"),
			("Finished", "3", "Stock"),
			("Labour", "4", "Expense Account"),
		)
	}
	voucher.wip_account, voucher.wip_prefixes = "Wip", ()
	return voucher


def gl(account, debit=0, credit=0):
	return {"account": account, "debit": debit, "credit": credit}


def stock_row(name, warehouse, detail, value):
	return {
		"name": name,
		"warehouse": warehouse,
		"voucher_detail_no": detail,
		"stock_value_difference": value,
	}


class TestConsolidatedVoucher(unittest.TestCase):
	def amounts(self, result):
		return {
			(stage["no"], line["kind"], line["side"], line["account"]): line["amount"]
			for stage in result["stages"]
			for line in stage["lines"]
		}

	def test_issue_to_wip_is_stage_one(self):
		result = make_voucher(
			{"purpose": "Material Transfer for Manufacture"},
			[
				stock_row("1", "Stores", "R", -100),
				stock_row("2", "WIP", "R", 100),
			],
			[gl("Raw", credit=100), gl("Wip", debit=100)],
		).build()
		self.assertEqual(
			self.amounts(result), {(1, "issue", "credit", "Raw"): 100, (1, "issue", "debit", "Wip"): 100}
		)
		self.assertTrue(result["reconciled"])
		self.assertEqual(result["cost"]["raw"], 100)

	def test_operating_cost_is_split_off_the_finished_product(self):
		result = make_voucher(
			{"purpose": "Manufacture"},
			[
				stock_row("1", "WIP", "R", -100),
				stock_row("2", "Finished", "FG-ROW", 130),
			],
			[gl("Wip", credit=100), gl("Finished", debit=130), gl("Labour", credit=30)],
			finished=frappe._dict(name="FG-ROW", item_code="FG", t_warehouse="Finished", is_finished_item=1),
			costs={"Labour": ["Labour cost"]},
		).build()
		amounts = self.amounts(result)
		self.assertEqual(amounts[(5, "absorb_dr", "debit", "Finished")], 30)
		self.assertEqual(amounts[(5, "absorb", "credit", "Labour")], 30)
		self.assertEqual(amounts[(6, "output", "debit", "Finished")], 100)
		self.assertTrue(result["reconciled"])
		self.assertEqual((result["cost"]["fg"], result["cost"]["labor"]), (130, 30))

	def test_ledger_difference_is_reported_and_still_reconciles(self):
		result = make_voucher(
			{"purpose": "Material Transfer for Manufacture"},
			[
				stock_row("1", "Stores", "R", -100),
				stock_row("2", "WIP", "R", 100),
			],
			[gl("Raw", credit=90), gl("Wip", debit=90)],
		).build()
		diffs = {row["account"]: row["amount"] for row in result["gl_diffs"]}
		self.assertEqual(diffs, {"Raw": 10, "Wip": -10})
		self.assertTrue(result["reconciled"])


class TestJobCardSync(unittest.TestCase):
	def sync(self, entries, details, items=None, header_qty=0):
		sync = object.__new__(job_card_sync.JobCardSync)

		def load(self, _name):
			self.job_card = frappe._dict(
				name="JC", company="C", work_order="WO", wip_warehouse="WIP", transferred_qty=header_qty
			)
			fields = dict.fromkeys(job_card_sync.QTY_FIELDS, 0)
			self.items = [
				frappe._dict(
					{
						**fields,
						"name": "I1",
						"parenttype": "Job Card",
						"parentfield": "items",
						"item_code": "A",
						"stock_uom": "Nos",
						"required_qty": 10,
						**(items or {}),
					}
				)
			]
			self.items_by_name = {row.name: row for row in self.items}
			self.entries = [frappe._dict({"company": "C", "work_order": "WO", **row}) for row in entries]
			self.entries_by_name = {row.name: row for row in self.entries}
			self.details = [
				frappe._dict(
					{
						"item_code": "A",
						"uom": "Nos",
						"stock_uom": "Nos",
						"conversion_factor": 1,
						"transfer_qty": row["qty"],
						"job_card_item": "I1",
						**row,
					}
				)
				for row in details
			]
			self.item_info = {"A": frappe._dict(stock_uom="Nos")}
			self.batches, self.bundles, self.bundle_parts, self.outside = {}, {}, {}, []

		with patch.object(job_card_sync.JobCardSync, "load", load):
			sync.__init__("JC")
		return sync

	ISSUE = {"name": "S1", "purpose": "Material Transfer for Manufacture", "fg_completed_qty": 5}
	ISSUE_ROW = {"name": "D1", "parent": "S1", "qty": 10, "s_warehouse": "Stores", "t_warehouse": "WIP"}

	def test_quantities_links_and_header_are_rebuilt(self):
		consumption = {"name": "S2", "purpose": "Manufacture"}
		consumed = {"name": "D2", "parent": "S2", "qty": 4, "s_warehouse": "WIP", "job_card_item": None}
		sync = self.sync([self.ISSUE, consumption], [self.ISSUE_ROW, consumed])
		self.assertEqual(sync.blockers, [])
		self.assertEqual(
			{(row["name"], row["field"]): row["new"] for row in sync.changes},
			{
				("D2", "job_card_item"): "I1",
				("I1", "transferred_qty"): 10,
				("I1", "consumed_qty"): 4,
				("I1", "custom_issued_qty"): 10,
				("I1", "custom_returnable_qty"): 6,
				("JC", "transferred_qty"): 5,
			},
		)

	def test_unclear_movements_block_the_repair(self):
		self.assertTrue(self.sync([], []).blockers)
		foreign = {**self.ISSUE_ROW, "t_warehouse": "Stores 2"}
		self.assertTrue(self.sync([self.ISSUE], [foreign]).blockers)
		consumption = {"name": "S2", "purpose": "Manufacture"}
		too_much = {"name": "D2", "parent": "S2", "qty": 11, "s_warehouse": "WIP"}
		self.assertTrue(self.sync([self.ISSUE, consumption], [self.ISSUE_ROW, too_much]).blockers)

	def test_existing_consumption_without_evidence_is_not_cleared(self):
		self.assertTrue(self.sync([self.ISSUE], [self.ISSUE_ROW], items={"consumed_qty": 3}).blockers)

	def test_preview_token_follows_the_data(self):
		session = SimpleNamespace(session=SimpleNamespace(user="u"), as_json=repr)
		with patch.object(job_card_sync, "frappe", session):
			first = self.token(self.ISSUE_ROW)
			self.assertEqual(first, self.token(self.ISSUE_ROW))
			self.assertNotEqual(first, self.token({**self.ISSUE_ROW, "qty": 9}))

	def token(self, row):
		with patch.object(job_card_sync, "frappe", frappe):
			sync = self.sync([self.ISSUE], [row])
		return sync.get_token()


if __name__ == "__main__":
	unittest.main()
