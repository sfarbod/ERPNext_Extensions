# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Seven-stage consolidated accounting voucher of a Work Order, for its print format.

A stage follows from the stock movement; amounts always end up equal to the general ledger:

1  materials to WIP (or returned)          4  semi-finished goods to WIP (or returned)
2  operating cost of semi-finished output  5  operating cost of finished output
3  semi-finished output                    6  finished output
7  any other movement or entry type

Warehouse types come from the account of the warehouse and the account numbers in the settings.
ERPNext adds operating costs straight to the product's value; that share is split off the product row
and shown in stage 2 or 5. Where the stock rows of an account differ from the ledger of the same
entry, the difference becomes a ``gl_diff`` row, so the voucher always agrees with the ledger.
"""

from __future__ import annotations

import re

import frappe
from frappe.utils import cstr, flt

from erpnext_extensions.manufacturing_extension.common import TRANSFER
from erpnext_extensions.manufacturing_extension.registry import is_enabled, require, setting
from erpnext_extensions.manufacturing_extension.returns.api import run_site_api

STAGES = range(1, 8)
KIND_ORDER = {
	kind: index
	for index, kind in enumerate(
		(
			"issue",
			"return",
			"absorb_dr",
			"absorb",
			"output",
			"reject",
			"retain",
			"scrap",
			"byproduct",
			"consume",
			"consume_direct",
			"adjust",
			"expense",
			"gl_diff",
		)
	)
}


@frappe.whitelist()
def get_voucher(work_order: str) -> dict:
	require("work_order_tools")
	frappe.has_permission("Work Order", "read", doc=work_order, throw=True)
	# It returns ledger amounts, so reading the Work Order is not enough.
	frappe.has_permission("GL Entry", "read", throw=True)
	return ConsolidatedVoucher(work_order).build()


@frappe.whitelist()
def get_voucher_for_print_format(work_order: str) -> dict:
	"""Override of the API method an existing print format calls, in the shape it expects."""
	if not is_enabled("work_order_tools"):
		return run_site_api("espad_wo_accounting_voucher")
	return {"espad_wo_accounting_voucher": get_voucher(work_order)}


def get_account_numbers(fieldname: str) -> tuple[str, ...]:
	return tuple(part for part in re.split(r"[\s,،]+", cstr(setting(fieldname))) if part)


def signed(line) -> float:
	return line["amount"] if line["side"] == "debit" else -line["amount"]


class ConsolidatedVoucher:
	def __init__(self, work_order: str):
		self.work_order = frappe.db.get_value(
			"Work Order", work_order, ["name", "production_item", "wip_warehouse", "company"], as_dict=True
		)
		self.lines = []
		self.gl_diffs = []
		self.load()
		self.load_warehouses()

	# reading

	def load(self) -> None:
		self.entries = frappe.get_all(
			"Stock Entry",
			filters={"work_order": self.work_order.name, "docstatus": 1},
			fields=[
				"name",
				"stock_entry_type",
				"purpose",
				"is_return",
				"posting_date",
				"posting_time",
				"job_card",
			],
			order_by="posting_date asc, posting_time asc, name asc",
		)
		names = [entry.name for entry in self.entries]
		self.stock_rows, self.gl_rows, self.details, self.finished, self.costs = {}, {}, {}, {}, {}
		if not names:
			return

		of_entries = {"voucher_type": "Stock Entry", "voucher_no": ("in", names), "is_cancelled": 0}
		for row in frappe.get_all(
			"Stock Ledger Entry",
			filters={**of_entries, "stock_value_difference": ("!=", 0)},
			fields=["name", "voucher_no", "voucher_detail_no", "warehouse", "stock_value_difference"],
		):
			self.stock_rows.setdefault(row.voucher_no, []).append(row)
		for row in frappe.get_all(
			"GL Entry", filters=of_entries, fields=["voucher_no", "account", "debit", "credit"]
		):
			row.debit, row.credit = flt(row.debit), flt(row.credit)
			self.gl_rows.setdefault(row.voucher_no, []).append(row)
		for row in frappe.get_all(
			"Stock Entry Detail",
			filters={"parent": ("in", names)},
			fields=["name", "parent", "item_code", "t_warehouse", "is_finished_item", "secondary_item_type"],
		):
			self.details[row.name] = row
			if row.is_finished_item:
				current = self.finished.get(row.parent)
				product = self.work_order.production_item
				if not current or (row.item_code == product and current.item_code != product):
					self.finished[row.parent] = row
		for row in frappe.get_all(
			"Landed Cost Taxes and Charges",
			filters={"parenttype": "Stock Entry", "parent": ("in", names)},
			fields=["parent", "expense_account", "operating_component", "description"],
		):
			labels = self.costs.setdefault(row.parent, {}).setdefault(row.expense_account, [])
			label = row.operating_component or row.description
			if label and label not in labels:
				labels.append(label)

	def load_warehouses(self) -> None:
		from erpnext.stock import get_warehouse_account_map

		used = {row.warehouse for rows in self.stock_rows.values() for row in rows}
		if self.work_order.wip_warehouse:
			used.add(self.work_order.wip_warehouse)
		account_map = get_warehouse_account_map(self.work_order.company)
		self.warehouse_account = {
			warehouse: (account_map.get(warehouse) or {}).get("account") for warehouse in used
		}

		accounts = {row.account for rows in self.gl_rows.values() for row in rows}
		accounts.update(account for account in self.warehouse_account.values() if account)
		self.accounts = {}
		if accounts:
			self.accounts = {
				row.name: row
				for row in frappe.get_all(
					"Account",
					filters={"name": ("in", list(accounts))},
					fields=["name", "account_number", "account_name", "account_type"],
				)
			}

		self.wip_account = self.warehouse_account.get(self.work_order.wip_warehouse)
		self.wip_prefixes = get_account_numbers("voucher_wip_account_prefixes")
		by_number = {
			number: category
			for category, fieldname in (
				("scrap", "voucher_scrap_account_numbers"),
				("fg", "voucher_finished_account_numbers"),
				("semi", "voucher_semi_finished_account_numbers"),
			)
			for number in get_account_numbers(fieldname)
		}
		self.category = {
			warehouse: "wip"
			if warehouse == self.work_order.wip_warehouse or self.is_wip(account)
			else by_number.get(self.get_number(account), "store")
			for warehouse, account in self.warehouse_account.items()
		}

	def get_number(self, account) -> str:
		return cstr((self.accounts.get(account) or {}).get("account_number"))

	def get_name(self, account) -> str:
		return (self.accounts.get(account) or {}).get("account_name") or account

	def is_wip(self, account) -> bool:
		if account and account == self.wip_account:
			return True
		return bool(self.wip_prefixes) and self.get_number(account).startswith(self.wip_prefixes)

	# lines of one entry

	def add_entry(self, entry) -> None:
		self.current = []
		if entry.purpose == TRANSFER:
			main_stage = self.add_transfer(entry)
			cost_stage = main_stage
		elif entry.purpose == "Manufacture":
			main_stage, cost_stage = self.add_manufacture(entry)
		else:
			main_stage = cost_stage = 7
			for row in self.stock_rows.get(entry.name, ()):
				self.add_stock_line(7, row, f"move:{entry.stock_entry_type or entry.purpose or ''}")
		self.add_ledger_lines(entry, main_stage, cost_stage)
		for line in self.current:
			line["voucher"] = entry.name
		self.lines += self.current

	def add_line(self, stage, side, account, kind, amount, warehouse=None, notes=()) -> None:
		self.current.append(
			{
				"stage": stage,
				"side": side,
				"account": account,
				"kind": kind,
				"warehouse": warehouse,
				"amount": amount,
				"notes": list(notes),
			}
		)

	def add_stock_line(self, stage, row, kind, amount=None) -> None:
		value = row.stock_value_difference
		self.add_line(
			stage,
			"debit" if value > 0 else "credit",
			self.warehouse_account.get(row.warehouse),
			kind,
			abs(value) if amount is None else amount,
			row.warehouse,
		)

	def add_transfer(self, entry) -> int:
		pairs = {}
		for row in self.stock_rows.get(entry.name, ()):
			pairs.setdefault(row.voucher_detail_no or row.name, []).append(row)
		amounts = {1: 0, 4: 0, 7: 0}
		for rows in pairs.values():
			stage, kind = self.classify_transfer(entry, rows)
			for row in rows:
				self.add_stock_line(stage, row, kind)
				amounts[stage] += abs(row.stock_value_difference)
		if amounts[7] > max(amounts[1], amounts[4]):
			return 7
		return 4 if amounts[4] > amounts[1] else 1

	def classify_transfer(self, entry, rows):
		source = next((row for row in rows if row.stock_value_difference < 0), None)
		target = next((row for row in rows if row.stock_value_difference > 0), None)
		source_type = source and self.category.get(source.warehouse)
		target_type = target and self.category.get(target.warehouse)

		def stage_of(category):
			return 4 if category in ("semi", "fg") else 1

		if target_type == "wip" and source_type != "wip":
			return stage_of(source_type), "issue"
		if source_type == "wip" and target_type != "wip":
			return stage_of(target_type), "return"
		if not source or not target:
			return stage_of(source_type or target_type), "return" if entry.is_return else "issue"
		return 7, f"move:{entry.stock_entry_type or entry.purpose}"

	def add_manufacture(self, entry):
		rows = self.stock_rows.get(entry.name, ())
		finished = self.finished.get(entry.name)
		category = self.category.get(finished.t_warehouse) if finished else None
		if category in ("fg", "semi"):
			is_final = category == "fg"
		else:
			is_final = not finished or finished.item_code == self.work_order.production_item
		main_stage, cost_stage = (6, 5) if is_final else (3, 2)

		costs = self.costs.get(entry.name, {})
		cost_left = sum(
			row.credit - row.debit for row in self.gl_rows.get(entry.name, ()) if row.account in costs
		)
		incoming = [row for row in rows if row.stock_value_difference > 0]
		main_row = next(
			(row for row in incoming if finished and row.voucher_detail_no == finished.name), None
		)
		if not main_row and incoming:
			main_row = max(incoming, key=lambda row: row.stock_value_difference)

		for row in rows:
			amount = abs(row.stock_value_difference)
			if row is main_row and cost_left > 0:
				share = min(cost_left, amount)
				self.add_stock_line(cost_stage, row, "absorb_dr", share)
				amount -= share
			if amount:
				self.add_stock_line(main_stage, row, self.get_output_kind(row), amount)
		return main_stage, cost_stage

	def get_output_kind(self, row) -> str:
		category = self.category.get(row.warehouse)
		if row.stock_value_difference < 0:
			return "consume" if category == "wip" else "consume_direct"
		detail = self.details.get(row.voucher_detail_no) or {}
		warehouse = cstr(row.warehouse).lower()
		if "reject" in warehouse:
			return "reject"
		if detail.get("is_finished_item"):
			return "output"
		if "retain" in warehouse:
			return "retain"
		if category == "scrap" or detail.get("secondary_item_type") == "Scrap":
			return "scrap"
		return "byproduct"

	def add_ledger_lines(self, entry, main_stage, cost_stage) -> None:
		"""Other accounts come from the ledger; stock accounts only get their difference to it."""
		stock_net, ledger_net = {}, {}
		for line in self.current:
			if line["account"]:
				stock_net[line["account"]] = stock_net.get(line["account"], 0) + signed(line)

		costs = self.costs.get(entry.name, {})
		check = dict.fromkeys(stock_net)
		for row in self.gl_rows.get(entry.name, ()):
			ledger_net[row.account] = ledger_net.get(row.account, 0) + row.debit - row.credit
			account_type = (self.accounts.get(row.account) or {}).get("account_type")
			if account_type == "Stock" or row.account in stock_net:
				check[row.account] = None
				continue
			stage, kind = main_stage, "expense"
			if entry.purpose == "Manufacture" and row.account in costs:
				stage, kind = cost_stage, "absorb"
			elif account_type == "Stock Adjustment":
				kind = "adjust"
			for side in ("debit", "credit"):
				if row[side]:
					self.add_line(stage, side, row.account, kind, row[side], notes=costs.get(row.account, ()))

		for account in check:
			diff = ledger_net.get(account, 0) - stock_net.get(account, 0)
			if not diff:
				continue
			# less than one unit of currency is rounding, not a difference to report
			is_real = abs(diff) >= 1
			self.add_line(
				main_stage,
				"debit" if diff > 0 else "credit",
				account,
				"gl_diff" if is_real else "adjust",
				abs(diff),
			)
			if is_real:
				self.gl_diffs.append(
					{
						"voucher": entry.name,
						"account": account,
						"account_number": self.get_number(account),
						"account_name": self.get_name(account),
						"amount": diff,
					}
				)

	# result

	def merge(self, lines) -> list[dict]:
		merged = {}
		for line in lines:
			is_diff = line["kind"] == "gl_diff"
			key = (
				line["stage"],
				line["kind"],
				"net" if is_diff else line["side"],
				line["account"],
				line["warehouse"],
			)
			row = merged.get(key)
			if not row:
				row = merged[key] = {
					**line,
					"account_number": self.get_number(line["account"]),
					"account_name": self.get_name(line["account"]),
					"amount": 0,
					"notes": [],
					"vouchers": set(),
				}
				row.pop("voucher")
			row["amount"] += signed(line) if is_diff else line["amount"]
			row["vouchers"].add(line["voucher"])
			row["notes"] += [note for note in line["notes"] if note not in row["notes"]]

		rows = []
		for row in merged.values():
			if abs(row["amount"]) < 0.005:
				continue
			if row["kind"] == "gl_diff":
				row["side"] = "debit" if row["amount"] > 0 else "credit"
			row["amount"] = flt(abs(row["amount"]), 2)
			row["vouchers"] = len(row["vouchers"])
			rows.append(row)
		return sorted(rows, key=self.get_sort_key)

	@staticmethod
	def get_sort_key(row):
		return (
			row["stage"],
			KIND_ORDER.get(row["kind"].split(":")[0], len(KIND_ORDER)),
			row["kind"],
			row["side"] == "credit",
			row["account_number"] or "~",
			cstr(row["warehouse"]),
		)

	def build(self) -> dict:
		for entry in self.entries:
			self.add_entry(entry)

		stages = self.get_stages()
		accounts = self.get_ledger_accounts()
		entries = self.get_entry_vouchers()
		return {
			"work_order": self.work_order.name,
			"stages": stages,
			"stage_summary": [self.get_stage_summary(stage) for stage in stages],
			"accounts": sorted(accounts.values(), key=lambda row: row["account_number"] or "~"),
			"gl_debit": sum(row["debit"] for row in accounts.values()),
			"gl_credit": sum(row["credit"] for row in accounts.values()),
			"stage_debit": sum(stage["debit"] for stage in stages),
			"stage_credit": sum(stage["credit"] for stage in stages),
			"reconciled": self.is_reconciled(stages, accounts),
			"gl_diffs": self.gl_diffs,
			"cost": self.get_cost(stages),
			"se_rows": self.get_entry_rows(entries),
			"job_cards": self.get_job_cards(entries),
			"se_count": len(self.entries),
			"gl_count": sum(len(rows) for rows in self.gl_rows.values()),
			"wip_account_number": self.get_number(self.wip_account),
			"wip_account_name": self.get_name(self.wip_account) or "",
		}

	def get_stages(self) -> list[dict]:
		stages = {
			number: {"no": number, "lines": [], "debit": 0, "credit": 0, "vouchers": 0} for number in STAGES
		}
		vouchers = {}
		for line in self.lines:
			vouchers.setdefault(line["stage"], set()).add(line["voucher"])
		for row in self.merge(self.lines):
			stage = stages[row["stage"]]
			stage["lines"].append(row)
			stage[row["side"]] += row["amount"]
		for number, names in vouchers.items():
			stages[number]["vouchers"] = len(names)
		return list(stages.values())

	def get_stage_summary(self, stage) -> dict:
		rows = {}
		for line in stage["lines"]:
			row = rows.setdefault(line["account"], self.get_account_row(line["account"]))
			row[line["side"]] += line["amount"]
		return {
			"no": stage["no"],
			"rows": sorted(
				rows.values(), key=lambda row: (row["debit"] < row["credit"], row["account_number"] or "~")
			),
			"debit": stage["debit"],
			"credit": stage["credit"],
			"vouchers": stage["vouchers"],
		}

	def get_account_row(self, account) -> dict:
		return {
			"account": account,
			"account_number": self.get_number(account),
			"account_name": self.get_name(account),
			"debit": 0,
			"credit": 0,
		}

	def get_ledger_accounts(self) -> dict:
		accounts = {}
		for rows in self.gl_rows.values():
			for row in rows:
				total = accounts.setdefault(row.account, self.get_account_row(row.account))
				total["debit"] += row.debit
				total["credit"] += row.credit
		return accounts

	@staticmethod
	def is_reconciled(stages, accounts) -> bool:
		net = {account: row["credit"] - row["debit"] for account, row in accounts.items()}
		for stage in stages:
			for line in stage["lines"]:
				net[line["account"]] = net.get(line["account"], 0) + signed(line)
		return all(abs(value) < 1 for value in net.values())

	def get_entry_vouchers(self) -> dict:
		lines = {}
		for line in self.lines:
			lines.setdefault(line["voucher"], []).append(line)
		with_diff = {row["voucher"] for row in self.gl_diffs}
		result = {}
		for entry in self.entries:
			rows = self.merge(lines.get(entry.name, ()))
			result[entry.name] = {
				"name": entry.name,
				"stock_entry_type": entry.stock_entry_type,
				"purpose": entry.purpose,
				"is_return": entry.is_return,
				"posting_date": str(entry.posting_date),
				"job_card": entry.job_card,
				"lines": rows,
				"debit": sum(row["amount"] for row in rows if row["side"] == "debit"),
				"credit": sum(row["amount"] for row in rows if row["side"] == "credit"),
				"stages": sorted({line["stage"] for line in lines.get(entry.name, ())}),
				"has_diff": entry.name in with_diff,
				"has_gl": bool(self.gl_rows.get(entry.name)),
			}
		return result

	def get_entry_rows(self, entries) -> list[dict]:
		fields = (
			"name",
			"stock_entry_type",
			"purpose",
			"is_return",
			"posting_date",
			"stages",
			"has_gl",
			"has_diff",
		)
		return [
			{
				**{field: entry[field] for field in fields},
				"amount": sum(row.debit for row in self.gl_rows.get(name, ())),
			}
			for name, entry in entries.items()
		]

	def get_job_cards(self, entries) -> list[dict]:
		"""Entries per Job Card, in routing order, then by the card's first entry; no card comes last."""
		names = {entry.job_card for entry in self.entries if entry.job_card}
		info = {}
		if names:
			info = {
				row.name: row
				for row in frappe.get_all(
					"Job Card",
					filters={"name": ("in", list(names))},
					fields=[
						"name",
						"operation",
						"workstation",
						"sequence_id",
						"finished_good",
						"status",
						"for_quantity",
						"total_completed_qty",
					],
				)
			}
		cards = {}
		for entry in self.entries:
			voucher = entries[entry.name]
			key = entry.job_card or ""
			card = cards.get(key)
			if not card:
				card = cards[key] = {
					**(info.get(key) or {}),
					"name": entry.job_card,
					"entries": [],
					"debit": 0,
					"credit": 0,
					"first_date": voucher["posting_date"],
				}
			card["entries"].append(voucher)
			card["debit"] += voucher["debit"]
			card["credit"] += voucher["credit"]
			card["last_date"] = voucher["posting_date"]
		# cards were met in posting order, which a stable sort keeps within the same sequence
		return sorted(
			cards.values(), key=lambda card: (not card["name"], card.get("sequence_id") or float("inf"))
		)

	def get_cost(self, stages) -> dict:
		cost = dict.fromkeys(("raw", "semi_in", "labor", "semi_out", "fg", "losses", "wip"), 0)
		for stage in stages:
			number = stage["no"]
			for line in stage["lines"]:
				value, kind = signed(line), line["kind"]
				if self.is_wip(line["account"]):
					cost["wip"] += value
					if number == 1:
						cost["raw"] += value
					elif number == 4:
						cost["semi_in"] += value
				if number in (2, 5) and kind == "absorb":
					cost["labor"] -= value
				if line["side"] != "debit":
					continue
				if kind in ("absorb_dr", "output") and number in (2, 3):
					cost["semi_out"] += line["amount"]
				elif kind in ("absorb_dr", "output") and number in (5, 6):
					cost["fg"] += line["amount"]
				elif kind in ("reject", "retain", "scrap", "byproduct") and number in (3, 6):
					cost["losses"] += line["amount"]
		return cost
