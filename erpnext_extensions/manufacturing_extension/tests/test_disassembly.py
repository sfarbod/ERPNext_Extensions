# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Disassembly cards: allowed outputs, transferred quantity, movements and the factor proposal."""

from __future__ import annotations

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from erpnext_extensions.manufacturing_extension.disassembly import core, costing, events

FACTOR = "custom_output_equivalent_factor"
TRANSFER = "Material Transfer for Manufacture"


class Refused(Exception):
	pass


class Doc(SimpleNamespace):
	"""Missing fields read as None, like a document row."""

	def __getattr__(self, name):
		if name.startswith("__"):
			raise AttributeError(name)
		return None

	def __getitem__(self, name):
		return getattr(self, name)

	def get(self, name, default=None):
		value = getattr(self, name)
		return default if value is None else value

	def set(self, name, value):
		setattr(self, name, value)


def _refuse(message, *_args, **_kwargs):
	raise Refused(message)


def fake_frappe(tables=None, **attributes):
	"""``get_all`` answers per DocType from ``tables``; a callable gets the filters."""
	tables = tables or {}

	def get_all(doctype, filters=None, **_kwargs):
		rows = tables.get(doctype, [])
		return rows(filters or {}) if callable(rows) else list(rows)

	return SimpleNamespace(
		get_all=MagicMock(side_effect=get_all),
		get_list=MagicMock(side_effect=get_all),
		throw=_refuse,
		_dict=lambda *args, **values: Doc(**dict(*args, **values)),
		get_meta=lambda _doctype: SimpleNamespace(has_field=lambda name: name == "cost_center"),
		has_permission=MagicMock(),
		db=MagicMock(),
		**attributes,
	)


def make_card(**values):
	card = Doc(
		name="CARD",
		docstatus=0,
		custom_disassembly_job_card=1,
		is_corrective_job_card=1,
		company="COMPANY",
		work_order="WO",
		finished_good="SFG",
		wip_warehouse="WIP",
		for_quantity=100.0,
		total_completed_qty=0,
		process_loss_qty=0,
		pending_qty=0,
		items=[
			Doc(name="M1", item_code="PACKED", required_qty=100.0),
			Doc(name="M2", item_code="GLUE", required_qty=4.0),
		],
		secondary_items=[],
	)
	for name, value in values.items():
		setattr(card, name, value)
	return card


def output(item_code, kind, qty=10.0, factor=None, **values):
	return Doc(
		idx=1,
		name=f"S-{item_code}",
		item_code=item_code,
		item_name=item_code,
		stock_uom="Nos",
		secondary_item_type=kind,
		stock_qty=qty,
		custom_output_equivalent_factor=factor,
		**values,
	)


class TestSecondaryRows(unittest.TestCase):
	def check(self, row, **kwargs):
		with patch.object(costing, "frappe", fake_frappe()):
			costing.check_secondary_rows(make_card(secondary_items=[row]), **kwargs)

	def test_allowed_rows(self):
		self.check(output("SFG", "Scrap"))
		self.check(output("SFG", "Scrap", factor=1))
		self.check(output("CAP", "By-Product"))
		self.check(output("CAP", "By-Product", factor=0.5), require_factors=True)

	def test_rows_that_could_never_be_submitted_are_refused_on_first_save(self):
		for row in (
			output("GLUE", "Scrap"),  # reject of a consumed material
			output("CAP", "Scrap"),
			output("CAP", "Co-Product"),
			output("SFG", "By-Product"),
			output("GLUE", "By-Product"),
			output("SFG", "Scrap", factor=2),
			output(None, "Scrap"),
		):
			with self.subTest(row=row), self.assertRaises(Refused):
				self.check(row)

	def test_factor_is_required_only_for_submit(self):
		for factor in (None, 0, -1, float("nan"), float("inf")):
			with self.subTest(factor=factor), self.assertRaises(Refused):
				self.check(output("CAP", "By-Product", factor=factor), require_factors=True)


class TestTransferredQty(unittest.TestCase):
	def covered(self, *rows):
		return core.output_qty_covered(
			make_card(), [Doc(job_card_item=name, transfer_qty=qty) for name, qty in rows]
		)

	def test_full_delivery_counts_as_for_quantity(self):
		self.assertEqual(self.covered(("M1", 100), ("M2", 4)), 100)

	def test_partial_entries_add_up_and_none_is_zero(self):
		parts = [self.covered(("M1", 100)), self.covered(("M2", 1)), self.covered(("M2", 3))]
		self.assertTrue(all(part > 0 for part in parts))
		self.assertAlmostEqual(sum(parts), 100)

	def test_return_stays_within_what_core_says_its_rows_cover(self):
		transferred = self.covered(("M1", 100), ("M2", 4))
		returned = self.covered(("M1", 25))
		self.assertGreater(returned, 0)
		self.assertLessEqual(returned, transferred * 25 / 100)

	def test_batches_of_one_material_are_added(self):
		self.assertEqual(self.covered(("M2", 1), ("M2", 3)), 50)


class TestMovements(unittest.TestCase):
	def movements(self, rows, *entries, **kwargs):
		tables = {
			"Stock Entry": entries,
			"Stock Entry Detail": rows,
			"Item": [
				Doc(name="PACKED", stock_uom="Nos", is_stock_item=1, has_batch_no=1),
				Doc(name="GLUE", stock_uom="Kg", is_stock_item=1),
			],
			"Batch": [("B1", "PACKED"), ("B2", "PACKED")],
		}
		with patch.object(core, "frappe", fake_frappe(tables)):
			with patch.object(core, "posting_datetime", lambda entry: entry.posting_date):
				return core.get_movements(make_card(), **kwargs)

	@staticmethod
	def entry(name, purpose=TRANSFER, is_return=0, day=1):
		return Doc(name=name, purpose=purpose, is_return=is_return, posting_date=datetime(2026, 1, day))

	@staticmethod
	def row(parent, qty, source="STORE", target="WIP", batch="B1", **values):
		row = Doc(
			parent=parent,
			item_code="PACKED",
			job_card_item="M1",
			s_warehouse=source,
			t_warehouse=target,
			transfer_qty=qty,
			batch_no=batch,
			cost_center="CC",
		)
		for name, value in values.items():
			setattr(row, name, value)
		return row

	def test_balance_nets_returns_and_consumption_per_batch(self):
		state = self.movements(
			[
				self.row("T1", 60),
				self.row("T1", 40, batch="B2"),
				self.row("R1", 10, source="WIP", target="STORE"),
				self.row("MFG", 50, source="WIP", target=None),
			],
			self.entry("T1"),
			self.entry("R1", is_return=1, day=2),
			self.entry("MFG", "Manufacture", day=3),
		)
		self.assertEqual(state.balance[("M1", "PACKED", "WIP", "B1")], 0)
		self.assertEqual(state.balance[("M1", "PACKED", "WIP", "B2")], 40)
		self.assertEqual(state.delivered["M1"], 90)
		self.assertEqual(state.transfers, ["T1"])
		self.assertEqual(state.latest, datetime(2026, 1, 3))
		self.assertEqual(state.dimensions[("M1", "PACKED", "WIP", "B1")], {"cost_center": "CC"})

	def test_excluded_entry_leaves_a_negative_balance(self):
		with self.assertRaises(Refused):
			self.movements(
				[self.row("R1", 10, source="WIP", target="STORE")],
				self.entry("T1"),
				self.entry("R1", is_return=1),
				exclude="T1",
			)

	def test_foreign_batch_wrong_row_and_wrong_warehouse_are_refused(self):
		for row in (
			self.row("T1", 1, batch="OTHER"),
			self.row("T1", 1, batch=None),
			self.row("T1", 1, job_card_item="M2"),
			self.row("T1", 1, target="STORE 2"),
		):
			with self.subTest(row=row), self.assertRaises(Refused):
				self.movements([row], self.entry("T1"))

	def test_one_batch_must_keep_one_set_of_dimensions(self):
		with self.assertRaises(Refused):
			self.movements([self.row("T1", 1), self.row("T1", 1, cost_center="OTHER")], self.entry("T1"))


class TestManufactureCosting(unittest.TestCase):
	def setUp(self):
		self.card = make_card(
			docstatus=1,
			secondary_items=[output("SFG", "Scrap"), output("CAP", "By-Product", factor=0.25)],
		)

	def rows(self, **by_product):
		row = Doc(idx=3, item_code="CAP", t_warehouse="FG", secondary_item_type="By-Product")
		for name, value in by_product.items():
			setattr(row, name, value)
		return [
			Doc(idx=1, item_code="PACKED", s_warehouse="WIP", valuation_type=None),
			Doc(idx=2, item_code="SFG", t_warehouse="FG", is_finished_item=1),
			row,
			Doc(idx=4, item_code="SFG", t_warehouse="REJECT", secondary_item_type="Scrap"),
		]

	def copy(self, rows):
		with patch.object(costing, "frappe", fake_frappe()):
			costing.copy_factors(Doc(items=rows), self.card)
		return rows

	def test_factors_are_copied(self):
		rows = self.copy(self.rows())
		self.assertEqual([row.get(FACTOR) for row in rows], [None, 1.0, 0.25, 1.0])

	def test_bom_valuation_is_dropped_so_one_method_applies(self):
		for valuation_type in ("Valuation Rate", "% of Component Cost", "Manual"):
			row = self.copy(
				self.rows(
					bom_secondary_item="BOM-ROW", valuation_type=valuation_type, set_basic_rate_manually=1
				)
			)[2]
			self.assertFalse(row.bom_secondary_item or row.valuation_type or row.set_basic_rate_manually)

	def test_valuation_chosen_by_the_user_is_refused(self):
		for values in ({"valuation_type": "Manual"}, {"set_basic_rate_manually": 1}):
			with self.subTest(values=values), self.assertRaises(Refused):
				self.copy(self.rows(**values))

	def test_unknown_output_is_refused(self):
		with self.assertRaises(Refused):
			self.copy(self.rows(item_code="OTHER"))

	def test_posting_needs_current_factors_and_priced_rejects(self):
		rows = self.copy(self.rows())
		entry = Doc(items=rows)
		with patch.object(costing, "frappe", fake_frappe()):
			with self.assertRaises(Refused):
				costing.check_costing(entry, self.card)
			rows[3].custom_output_class = "MAIN_PRODUCT_REJECT"
			rows[3].basic_rate = rows[3].basic_amount = 5
			costing.check_costing(entry, self.card)
			rows[2].valuation_type = "Valuation Rate"
			with self.assertRaises(Refused):
				costing.check_costing(entry, self.card)
			rows[2].valuation_type = None
			rows[2].set(FACTOR, 0.3)
			with self.assertRaises(Refused):
				costing.check_costing(entry, self.card)


class TestSubmittedFactors(unittest.TestCase):
	def guard(self, new_factor, *, is_disassembly=1, has_manufacture=False):
		def card(factor):
			return make_card(
				custom_disassembly_job_card=is_disassembly,
				secondary_items=[output("CAP", "By-Product", factor=factor)],
			)

		doc = card(new_factor)
		doc.get_doc_before_save = lambda: card(0.5)
		fake = fake_frappe()
		fake.db.exists.return_value = has_manufacture
		with patch.object(costing, "frappe", fake):
			costing.guard_submitted_factors(doc)

	def test_factor_may_change_until_manufacture(self):
		self.guard(0.7)
		self.guard(0.5, has_manufacture=True)
		self.guard(0.5, is_disassembly=0)
		for kwargs in ({"has_manufacture": True}, {"is_disassembly": 0}):
			with self.subTest(kwargs=kwargs), self.assertRaises(Refused):
				self.guard(0.7, **kwargs)
		with self.assertRaises(Refused):
			self.guard(0)


class TestProposal(unittest.TestCase):
	def propose(self, consumed, choices=None):
		card = make_card(
			secondary_items=[output("CAP", "By-Product")], items=[make_card().items[0]], modified="M"
		)
		day = datetime(2026, 1, 1)
		tables = {
			"Stock Entry": [
				Doc(name="MADE", purpose="Manufacture", job_card="SOURCE", posting_date=day),
				Doc(name="SENT", purpose=TRANSFER, job_card="CARD", posting_date=day),
			],
			"Job Card": ["SOURCE"],
			"Item": [
				Doc(name=code, item_name=code, stock_uom="Nos", is_stock_item=1, has_batch_no=0)
				for code in ("SFG", "CAP", "PACKED")
			],
			"Stock Entry Detail": [
				Doc(
					name="R1",
					parent="MADE",
					item_code="SFG",
					t_warehouse="FG",
					is_finished_item=1,
					transfer_qty=100,
					basic_amount=2000,
				),
				Doc(
					name="R2",
					parent="SENT",
					item_code="PACKED",
					job_card_item="M1",
					s_warehouse="STORE",
					t_warehouse="WIP",
					transfer_qty=100,
					basic_amount=3000,
				),
				*(
					Doc(
						name=f"C-{batch}",
						parent="MADE",
						item_code="CAP",
						s_warehouse="WIP",
						batch_no=batch,
						transfer_qty=qty,
						basic_amount=amount,
					)
					for batch, qty, amount in consumed
				),
			],
		}
		fake = fake_frappe(tables)
		with (
			patch.object(core, "frappe", fake),
			patch.object(costing, "frappe", fake),
			patch.object(costing, "posting_datetime", lambda entry: entry.posting_date),
			patch.object(costing, "resolve_common_uom", lambda _rows: "Nos"),
			patch.object(costing, "physical_conversion_to_common", lambda _row, _uom: 1.0),
			patch.object(costing, "rounded", lambda value, digits, rounding_method: round(value, digits)),
		):
			return costing.build_proposal(card, choices or {}, {})

	def test_factor_is_the_rate_ratio_of_the_largest_batch(self):
		proposal = self.propose([("B1", 80, 400), ("B2", 20, 400)])
		self.assertTrue(proposal["can_apply"], proposal["errors"])
		self.assertEqual(proposal["rows"][0]["suggested_factor"], 0.25)  # 5 / 20
		self.assertEqual(proposal["reference_choices"], {"SFG": "NO_BATCH", "CAP": "B1"})

	def test_same_sources_give_the_same_fingerprint(self):
		first = self.propose([("B1", 80, 400)])
		self.assertEqual(first["fingerprint"], self.propose([("B1", 80, 400)])["fingerprint"])
		self.assertNotEqual(first["fingerprint"], self.propose([("B1", 80, 401)])["fingerprint"])

	def test_approved_choices_reproduce_the_proposal(self):
		consumed = [("B1", 80, 400), ("B2", 20, 400)]
		first = self.propose(consumed)
		again = self.propose(consumed, first["reference_choices"])
		self.assertEqual(first["fingerprint"], again["fingerprint"])

	def test_missing_or_tied_reference_stops_the_proposal(self):
		for consumed in ([], [("B1", 50, 400), ("B2", 50, 500)]):
			proposal = self.propose(consumed)
			self.assertFalse(proposal["can_apply"])
			self.assertEqual(len(proposal["errors"]), 1)


class TestEvents(unittest.TestCase):
	def test_return_never_counts_for_more_than_the_card_shows(self):
		card = make_card(transferred_qty=10.0)
		for is_return, expected in ((1, 10.0), (0, 50.0)):
			entry = Doc(
				purpose=TRANSFER,
				is_return=is_return,
				job_card="CARD",
				items=[Doc(job_card_item="M1", transfer_qty=100)],
				get_doc_before_save=lambda: None,
				set_transfer_qty=lambda: None,
			)
			with patch.object(events, "_load_card", lambda _doc: card):
				events.stock_entry_before_validate(entry)
			self.assertEqual(entry.fg_completed_qty, expected)

	def test_entry_is_checked_once_per_save_and_once_per_submit(self):
		for action, expected in (("save", 1), ("submit", 1)):
			entry = Doc(
				_action=action, purpose=TRANSFER, job_card="CARD", flags=Doc(disassembly_card=make_card())
			)
			with (
				patch.object(events, "_is_disassembly", lambda _doc: True),
				patch.object(core, "check_entry") as check,
			):
				events.stock_entry_validate(entry)
				if action == "submit":
					events.stock_entry_before_submit(entry)
			self.assertEqual(check.call_count, expected)

	def test_only_cards_with_uncounted_transfers_are_repaired(self):
		for transferred, expected in ((100.0, 0), (0.0, 1)):
			with patch.object(core, "restore_transferred_qty") as restore:
				events.job_card_on_submit(make_card(transferred_qty=transferred))
			self.assertEqual(restore.call_count, expected)

	def test_other_documents_are_left_alone(self):
		card = make_card(custom_disassembly_job_card=0, get_doc_before_save=lambda: None)
		with patch.object(core, "check_card") as check:
			events.job_card_before_validate(card)
			events.job_card_validate(card)
			events.job_card_before_submit(card)
			events.job_card_on_submit(card)
		check.assert_not_called()


if __name__ == "__main__":
	unittest.main()
