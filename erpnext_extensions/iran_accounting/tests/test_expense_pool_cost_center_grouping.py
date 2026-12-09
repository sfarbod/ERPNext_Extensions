# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Expense Pool aggregation must group by Account × Department × Cost Center."""

from __future__ import annotations

import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from erpnext_extensions.iran_accounting.fg_cost_allocation.gl_extract import (
	ExpensePoolSnapshot,
	GLLineSnapshot,
	RuleSpec,
	assign_gl_lines_to_rules,
	build_pools_from_rule_lines,
	extract_pools_for_rules,
	pool_grouping_key,
)
from erpnext_extensions.iran_accounting.fg_cost_allocation.period import ResolvedPeriod


def _rule(name, account, department="", cost_center="", account_control=""):
	return RuleSpec(
		name=name,
		account=account,
		department=department or "",
		cost_center=cost_center or "",
		enabled=1,
		account_control=account_control or "",
	)


def _gl(name, account, department="", cost_center="", debit="0", credit="0"):
	d = Decimal(debit)
	c = Decimal(credit)
	return GLLineSnapshot(
		gl_entry=name,
		voucher_type="Journal Entry",
		voucher_no="JV-1",
		posting_date="2026-04-01",
		account=account,
		cost_center=cost_center or "",
		department=department or "",
		debit=d,
		credit=c,
		net_amount=d - c,
	)


class TestExpensePoolCostCenterGrouping(unittest.TestCase):
	def test_same_account_dept_cc_one_pool(self):
		rule = _rule("R1", "611028", department="Dept A", cost_center="")
		lines = [
			_gl("1", "611028", department="Dept A", cost_center="1200", debit="100"),
			_gl("2", "611028", department="Dept A", cost_center="1200", debit="50"),
		]
		pools = build_pools_from_rule_lines(rule, lines)
		self.assertEqual(len(pools), 1)
		self.assertEqual(pools[0].cost_center, "1200")
		self.assertEqual(pools[0].department, "Dept A")
		self.assertEqual(pools[0].monthly_debit, Decimal("150"))
		self.assertEqual(pools[0].monthly_credit, Decimal("0"))
		self.assertEqual(pools[0].monthly_net_expense, Decimal("150"))
		self.assertEqual(pools[0].gl_entry_count, 2)

	def test_same_account_dept_different_cc_separate_pools(self):
		rule = _rule("R1", "611028", department="Dept A", cost_center="")
		lines = [
			_gl("1", "611028", department="Dept A", cost_center="1200", debit="100"),
			_gl("2", "611028", department="Dept A", cost_center="3000", debit="50"),
		]
		pools = build_pools_from_rule_lines(rule, lines)
		self.assertEqual(len(pools), 2)
		by_cc = {p.cost_center: p for p in pools}
		self.assertEqual(by_cc["1200"].monthly_net_expense, Decimal("100"))
		self.assertEqual(by_cc["3000"].monthly_net_expense, Decimal("50"))
		self.assertEqual(
			sum(p.monthly_net_expense for p in pools),
			Decimal("150"),
		)

	def test_same_account_cc_different_dept_separate_pools(self):
		rule = _rule("R1", "611028", department="", cost_center="")
		lines = [
			_gl("1", "611028", department="Dept A", cost_center="1200", debit="10"),
			_gl("2", "611028", department="Dept B", cost_center="1200", debit="20"),
		]
		pools = build_pools_from_rule_lines(rule, lines)
		self.assertEqual(len(pools), 2)
		depts = {p.department for p in pools}
		self.assertEqual(depts, {"Dept A", "Dept B"})

	def test_debit_credit_net_formulas(self):
		rule = _rule("R1", "611028", department="Dept A", cost_center="")
		lines = [
			_gl("1", "611028", department="Dept A", cost_center="1200", debit="200", credit="50"),
			_gl("2", "611028", department="Dept A", cost_center="1200", debit="10", credit="5"),
		]
		pools = build_pools_from_rule_lines(rule, lines)
		self.assertEqual(len(pools), 1)
		p = pools[0]
		self.assertEqual(p.monthly_debit, Decimal("210"))
		self.assertEqual(p.monthly_credit, Decimal("55"))
		self.assertEqual(p.monthly_net_expense, Decimal("155"))

	def test_negative_net_does_not_create_pool(self):
		rule = _rule("R1", "611028", department="Dept A", cost_center="")
		lines = [
			_gl("1", "611028", department="Dept A", cost_center="1200", debit="100", credit="250"),
		]
		pools = build_pools_from_rule_lines(rule, lines)
		self.assertEqual(pools, [])

	def test_credits_offset_debits_within_dimension_only(self):
		rule = _rule("R1", "611028", department="Dept A", cost_center="")
		lines = [
			_gl("1", "611028", department="Dept A", cost_center="1200", debit="200", credit="50"),
			_gl("2", "611028", department="Dept A", cost_center="3000", debit="10", credit="0"),
		]
		pools = build_pools_from_rule_lines(rule, lines)
		by_cc = {p.cost_center: p for p in pools}
		self.assertEqual(by_cc["1200"].monthly_debit, Decimal("200"))
		self.assertEqual(by_cc["1200"].monthly_credit, Decimal("50"))
		self.assertEqual(by_cc["1200"].monthly_net_expense, Decimal("150"))
		self.assertEqual(by_cc["3000"].monthly_net_expense, Decimal("10"))

	def test_cancelled_gl_excluded_by_extract_sql_contract(self):
		"""extract_pools_for_rules SQL filters is_cancelled=0; unit-check assignment path."""
		rules = [_rule("R1", "611028", department="Dept A", cost_center="")]
		# Only non-cancelled lines are passed into assign/build (SQL already filtered).
		live = [_gl("live", "611028", department="Dept A", cost_center="1200", debit="80")]
		by_rule, overlaps, matched, unmatched = assign_gl_lines_to_rules(rules, live)
		self.assertEqual(overlaps, [])
		self.assertEqual(matched, Decimal("80"))
		self.assertEqual(unmatched, Decimal("0"))
		pools = build_pools_from_rule_lines(rules[0], by_rule["R1"])
		self.assertEqual(pools[0].monthly_net_expense, Decimal("80"))

	def test_account_filter_keeps_all_cost_centers(self):
		rule = _rule("R1", "611028", department="", cost_center="")
		lines = [
			_gl("1", "611028", department="Dept A", cost_center="1200", debit="10"),
			_gl("2", "611028", department="Dept A", cost_center="3000", debit="20"),
			_gl("3", "611999", department="Dept A", cost_center="1200", debit="99"),
		]
		by_rule, _, _, _ = assign_gl_lines_to_rules([rule], lines)
		pools = build_pools_from_rule_lines(rule, by_rule["R1"])
		self.assertEqual({p.cost_center for p in pools}, {"1200", "3000"})
		self.assertEqual(sum(p.monthly_net_expense for p in pools), Decimal("30"))

	def test_department_filter_keeps_all_cost_centers(self):
		rule = _rule("R1", "611028", department="Dept A", cost_center="")
		lines = [
			_gl("1", "611028", department="Dept A", cost_center="1200", debit="40"),
			_gl("2", "611028", department="Dept A", cost_center="3000", debit="60"),
			_gl("3", "611028", department="Dept B", cost_center="1200", debit="999"),
		]
		by_rule, _, matched, unmatched = assign_gl_lines_to_rules([rule], lines)
		self.assertEqual(matched, Decimal("100"))
		self.assertEqual(unmatched, Decimal("999"))
		pools = build_pools_from_rule_lines(rule, by_rule["R1"])
		self.assertEqual(len(pools), 2)
		self.assertEqual(sum(p.monthly_debit for p in pools), Decimal("100"))

	def test_combined_account_department_filter_preserves_cc_split(self):
		"""Highlighted case: Account + Department filter must not merge Cost Centers."""
		rule = _rule("R1", "611028", department="دپارتمان فنی و مهندسی - E", cost_center="")
		lines = [
			_gl(
				"1",
				"611028",
				department="دپارتمان فنی و مهندسی - E",
				cost_center="1200 - سربار تولید - E",
				debit="2008889352",
			),
			_gl(
				"2",
				"611028",
				department="دپارتمان فنی و مهندسی - E",
				cost_center="3000 - اداری و ستاد - E",
				debit="421467350",
			),
		]
		pools = build_pools_from_rule_lines(rule, lines)
		self.assertEqual(len(pools), 2)
		total = sum(p.monthly_net_expense for p in pools)
		self.assertEqual(total, Decimal("2430356702"))
		by_cc = {p.cost_center: p.monthly_net_expense for p in pools}
		self.assertEqual(by_cc["1200 - سربار تولید - E"], Decimal("2008889352"))
		self.assertEqual(by_cc["3000 - اداری و ستاد - E"], Decimal("421467350"))

	def test_account_control_copied_to_each_split_pool(self):
		rule = _rule("R1", "611028", department="Dept A", cost_center="", account_control="211237")
		lines = [
			_gl("1", "611028", department="Dept A", cost_center="1200", debit="1"),
			_gl("2", "611028", department="Dept A", cost_center="3000", debit="2"),
		]
		pools = build_pools_from_rule_lines(rule, lines)
		self.assertEqual({p.account_control for p in pools}, {"211237"})

	def test_pool_grouping_key(self):
		line = _gl("1", "611028", department="Dept A", cost_center="1200", debit="1")
		self.assertEqual(pool_grouping_key(line), ("611028", "Dept A", "1200"))

	def test_extract_pools_for_rules_splits_cost_centers(self):
		rules = [_rule("R1", "611028", department="Dept A", cost_center="")]
		period = ResolvedPeriod(
			company="Co",
			persian_year=1405,
			persian_month=1,
			persian_month_name="Farvardin",
			period_key="1405-01",
			start_date=date(2026, 3, 21),
			end_date=date(2026, 4, 20),
			calendar_system="persian",
		)
		import frappe

		fake_rows = [
			frappe._dict(
				{
					"gl_entry": "G1",
					"voucher_type": "Journal Entry",
					"voucher_no": "JV",
					"posting_date": "2026-04-01",
					"account": "611028",
					"cost_center": "1200",
					"department": "Dept A",
					"debit": 100,
					"credit": 0,
					"remarks": "",
				}
			),
			frappe._dict(
				{
					"gl_entry": "G2",
					"voucher_type": "Journal Entry",
					"voucher_no": "JV",
					"posting_date": "2026-04-01",
					"account": "611028",
					"cost_center": "3000",
					"department": "Dept A",
					"debit": 40,
					"credit": 0,
					"remarks": "",
				}
			),
			frappe._dict(
				{
					"gl_entry": "G3",
					"voucher_type": "Journal Entry",
					"voucher_no": "JV",
					"posting_date": "2026-04-01",
					"account": "611028",
					"cost_center": "1200",
					"department": "Dept A",
					"debit": 0,
					"credit": 10,
					"remarks": "",
				}
			),
		]
		with patch(
			"erpnext_extensions.iran_accounting.fg_cost_allocation.gl_extract.frappe.db.sql",
			return_value=fake_rows,
		):
			result = extract_pools_for_rules("Co", period, rules)
		self.assertEqual(len(result.pools), 2)
		by_cc = {p.cost_center: p for p in result.pools}
		self.assertEqual(by_cc["1200"].monthly_debit, Decimal("100"))
		self.assertEqual(by_cc["1200"].monthly_credit, Decimal("10"))
		self.assertEqual(by_cc["1200"].monthly_net_expense, Decimal("90"))
		self.assertEqual(by_cc["3000"].monthly_net_expense, Decimal("40"))
		self.assertEqual(result.matched_net, Decimal("130"))

	def test_no_duplicate_pools_for_identical_dimension_group(self):
		rule = _rule("R1", "611028", department="Dept A", cost_center="")
		lines = [
			_gl("1", "611028", department="Dept A", cost_center="1200", debit="5"),
			_gl("2", "611028", department="Dept A", cost_center="1200", debit="7"),
			_gl("3", "611028", department="Dept A", cost_center="1200", credit="1"),
		]
		pools = build_pools_from_rule_lines(rule, lines)
		self.assertEqual(len(pools), 1)
		self.assertEqual(pools[0].gl_entry_count, 3)
		self.assertEqual(pools[0].monthly_net_expense, Decimal("11"))


class TestExpensePoolSnapshotIdentity(unittest.TestCase):
	def test_snapshot_fields_carry_gl_dimensions(self):
		pool = ExpensePoolSnapshot(
			settings_rule="R1",
			account="611028",
			cost_center="1200",
			department="Dept A",
			monthly_debit=Decimal("10"),
			monthly_credit=Decimal("3"),
			monthly_net_expense=Decimal("7"),
		)
		self.assertEqual(pool.cost_center, "1200")
		self.assertEqual(pool.department, "Dept A")


if __name__ == "__main__":
	unittest.main()
